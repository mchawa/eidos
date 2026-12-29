"""Wave 2 security, containment, lexical-first symlink guard, and CI planner regressions (SEC-1..14, CLI-X1)."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

from eidos.cli._workspace import resolve_cli_eidos_dir, resolve_cli_workspace
from eidos.cli.main import app
from eidos.core.index.graph.storage import (
    get_cached_spec_document,
    open_validated_cache_connection,
    validate_cache_db,
)
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.workspace.config import (
    CONFIG_FILENAME,
    _has_symlink_loop_local,
    _is_symlink_or_junction,
    parse_config_yaml_text,
)
from eidos.core.workspace.project_git import resolve_git_dirs
from eidos.core.workspace.project_globs import _glob_fragment_to_regex, match_path_pattern
from eidos.core.workspace.project_paths import RepoFileFilter, _has_symlink_loop
from eidos.core.workspace.safe_fs import safe_mkdir, safe_rmtree, safe_write_bytes, safe_write_text
from eidos.core.workspace.workspace_context import (
    _find_lexical_symlink_escape,
    resolve_contained_path,
    resolve_spec_and_repo_roots,
    resolve_workspace_context,
    validate_contained_path,
)
from eidos.vcs.snapshot import (
    _collect_snapshot_spec_aliases,
    _load_head_commit_config,
    _verify_delta_at_apply_commit,
)

runner = CliRunner()
_POSIX_ONLY = pytest.mark.skipif(os.name == "nt", reason="POSIX symlink/path test")


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return res.stdout.strip()


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "wave2-sec@example.com")
    _git(repo, "config", "user.name", "Wave2 Sec")


def _write_system_spec(eidos_dir: Path, sys_id: str = "SYS-DEMO", title: str = "Demo System") -> None:
    eidos_dir.mkdir(parents=True, exist_ok=True)
    (eidos_dir / "system.md").write_text(
        f"---\ntype: product/system\nid: {sys_id}\ntitle: {title}\nstatus: active\narchetypes:\n  - cli\n---\n"
        f"# System: {title}\n",
        encoding="utf-8",
    )


@_POSIX_ONLY
def test_sec1_in_repo_ancestor_symlink_rejected_across_all_chokepoints(tmp_path: Path) -> None:
    """INV-LEXICAL-FIRST-SYMLINK-CONTAINMENT (SEC-1): In-repo ancestor symlink (repo/evil_sym -> repo) never bypasses containment or SQLite chokepoints."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    eidos_dir = repo / "eidos"
    _write_system_spec(eidos_dir, "SYS-REPO", "Repo")
    victim_dir = eidos_dir / "victim"
    victim_dir.mkdir(parents=True)
    (victim_dir / "keep.txt").write_text("safe\n", encoding="utf-8")
    (eidos_dir / "sub").mkdir(parents=True)

    sym = repo / "evil_sym"
    sym.symlink_to(repo, target_is_directory=True)

    with pytest.raises(ValueError, match="symlink"):
        validate_contained_path(sym / "eidos", root=eidos_dir)
    with pytest.raises(ValueError, match="symlink"):
        validate_contained_path(sym / "eidos" / "sub" / ".." / "secret.md", root=eidos_dir)
    with pytest.raises(ValueError, match="symlink"):
        resolve_contained_path(sym / "eidos" / "secret.md", root=eidos_dir, allow_missing=True)
    with pytest.raises(ValueError, match="symlink"):
        safe_write_text(sym / "eidos" / "secret.md", "pwned\n", root=eidos_dir)
    assert not (eidos_dir / "secret.md").exists()

    with pytest.raises(ValueError, match="symlink"):
        safe_rmtree(sym / "eidos" / "victim", root=eidos_dir)
    assert (victim_dir / "keep.txt").read_text(encoding="utf-8") == "safe\n"

    with pytest.raises(ValueError, match=r"symbolic link|symlink"):
        open_validated_cache_connection(sym / "eidos" / ".cache" / "index.db", containment_root=eidos_dir)
    assert not (eidos_dir / ".cache" / "index.db").exists()

    # Non-git equivalent (self-ancestor back-link + direct symlink to root + 2-hop back-link) also fails closed
    ng_proj = tmp_path / "ng_proj"
    ng_eidos = ng_proj / "eidos"
    _write_system_spec(ng_eidos, "SYS-NG", "NG")
    (ng_eidos / "sub").mkdir(parents=True)
    ng_sym = ng_proj / "evil_sym"
    ng_sym.symlink_to(ng_proj, target_is_directory=True)
    ng_direct = ng_proj / "evil_eidos"
    ng_direct.symlink_to(ng_eidos, target_is_directory=True)
    ext_hop = tmp_path / "ext_hop"
    ext_hop.mkdir()
    (ext_hop / "back").symlink_to(ng_proj, target_is_directory=True)
    ng_two_hop = ng_proj / "two_hop"
    ng_two_hop.symlink_to(ext_hop / "back", target_is_directory=True)

    for bad_path in (
        ng_sym / "eidos",
        ng_sym / "eidos" / "secret.md",
        ng_sym / "eidos" / "sub" / ".." / "secret.md",
        ng_direct / "sub" / ".." / "secret.md",
        ng_two_hop / "eidos" / "secret.md",
    ):
        with pytest.raises(ValueError, match="symlink"):
            validate_contained_path(bad_path, root=ng_eidos)

    # Benign mount symlink above repo still succeeds across validate_contained_path and validate_cache_db re-check
    real_mnt = tmp_path / "real_mnt"
    (real_mnt / "svc" / "eidos" / ".cache").mkdir(parents=True)
    mnt_link = tmp_path / "mnt_link"
    mnt_link.symlink_to(real_mnt, target_is_directory=True)
    tok = validate_cache_db(
        mnt_link / "svc" / "eidos" / ".cache" / "index.db",
        containment_root=mnt_link / "svc" / "eidos",
    )
    assert validate_cache_db(tok).resolved_path == (real_mnt / "svc" / "eidos" / ".cache" / "index.db").resolve()


@_POSIX_ONLY
def test_sec2_cli_lexical_first_symlink_guard_before_dereference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SEC-2: resolve_cli_eidos_dir/workspace/validate/portal build catch ancestor escape symlinks before dereferencing."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    _write_system_spec(repo / "eidos", "SYS-IN", "Inside")

    outside = tmp_path / "outside"
    _write_system_spec(outside / "eidos", "SYS-OUT", "Outside")
    (outside / "eidos" / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  strict: true\n", encoding="utf-8")
    (outside / "src").mkdir(parents=True)

    escape_link = repo / "escape_link"
    escape_link.symlink_to(outside, target_is_directory=True)

    # Lexical guard preserves unresolved symlink path instead of returning outside/eidos
    assert resolve_cli_eidos_dir(escape_link / "src", explicit_target=True) == escape_link / "src"

    with pytest.raises(typer.Exit) as exc_info:
        resolve_cli_workspace(escape_link / "src", explicit_target=True, reject_symlinks=True)
    assert exc_info.value.exit_code == 1

    ws_non_reject = resolve_cli_workspace(
        escape_link / "src",
        explicit_target=True,
        reject_symlinks=False,
        strict_config=False,
    )
    assert ws_non_reject.symlink_error is not None
    assert "symbolic link" in ws_non_reject.symlink_error.lower()
    assert ws_non_reject.config.drift.strict is False

    # CLI validate and portal build fail closed (exit 1) and never touch outside/eidos
    out_site = tmp_path / "portal_out"
    res_portal = runner.invoke(app, ["portal", "build", "--path", str(escape_link / "src"), "--out", str(out_site)])
    assert res_portal.exit_code == 1, res_portal.output
    assert "symbolic link" in res_portal.output.lower()
    assert not out_site.exists()

    res_val = runner.invoke(app, ["validate", str(escape_link / "src"), "--json"])
    assert res_val.exit_code == 1, res_val.output
    val_payload = json.loads(res_val.stdout)
    assert "symbolic link" in str(val_payload.get("error", "")).lower()

    # Arbitrary-subdir variant targeting external monorepo subproject
    other_mono = tmp_path / "other_mono"
    _init_git_repo(other_mono)
    secret_svc = other_mono / "services" / "secret_svc"
    _write_system_spec(secret_svc / "eidos", "SYS-SECRET", "Secret")
    (secret_svc / "custom_dir").mkdir(parents=True)
    mono_link = repo / "mono_escape"
    mono_link.symlink_to(secret_svc, target_is_directory=True)
    assert resolve_cli_eidos_dir(mono_link / "custom_dir", explicit_target=True) == mono_link / "custom_dir"
    with pytest.raises(typer.Exit) as mono_exc:
        resolve_cli_workspace(mono_link / "custom_dir", explicit_target=True, reject_symlinks=True)
    assert mono_exc.value.exit_code == 1

    # Non-git escape_link/src is also caught
    ng_dir = tmp_path / "plain_dir"
    ng_dir.mkdir()
    ng_escape = ng_dir / "escape_link"
    ng_escape.symlink_to(outside, target_is_directory=True)
    assert resolve_cli_eidos_dir(ng_escape / "src", explicit_target=True) == ng_escape / "src"

    # Default implicit cwd branch with tainted $PWD fails closed
    with monkeypatch.context() as mp:
        mp.chdir(outside / "src")
        mp.setenv("PWD", str(escape_link / "src"))
        assert resolve_cli_eidos_dir(None) == Path("eidos")
        res_cwd = runner.invoke(app, ["validate", "--json"])
        assert res_cwd.exit_code == 1

    # Benign host mount symlink above git and non-git repos stays permitted
    real_mnt = tmp_path / "real_mnt_cli"
    mnt_git = real_mnt / "git_svc"
    _init_git_repo(mnt_git)
    _write_system_spec(mnt_git / "eidos", "SYS-MNTG", "Mounted Git")
    (mnt_git / "src").mkdir()
    mnt_ng = real_mnt / "ng_svc"
    _write_system_spec(mnt_ng / "eidos", "SYS-MNTNG", "Mounted NG")
    (mnt_ng / "src").mkdir()
    mnt_link = tmp_path / "mnt_cli_link"
    mnt_link.symlink_to(real_mnt, target_is_directory=True)

    assert resolve_cli_eidos_dir(mnt_link / "git_svc" / "src", explicit_target=True) == (mnt_git / "eidos").resolve()
    assert resolve_cli_eidos_dir(mnt_link / "ng_svc" / "src", explicit_target=True) == (mnt_ng / "eidos").resolve()
    assert resolve_cli_eidos_dir(mnt_link / "ng_svc", explicit_target=True) == mnt_link / "ng_svc" / "eidos"


@_POSIX_ONLY
def test_sec3_resolve_workspace_context_start_dir_lexical_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SEC-3: resolve_workspace_context(start_dir=...) detects in-repo symlinks before find_repo_root dereferences."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    _write_system_spec(repo / "eidos", "SYS-REPO", "Repo")

    outside = tmp_path / "outside"
    _write_system_spec(outside / "eidos", "SYS-OUT", "Outside")
    (outside / "eidos" / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  strict: true\n", encoding="utf-8")
    (outside / "src").mkdir()

    escape_link = repo / "escape_link"
    escape_link.symlink_to(outside, target_is_directory=True)

    for bad_start in (escape_link, escape_link / "src"):
        ws = resolve_workspace_context(start_dir=bad_start)
        assert ws.is_symlink_or_escape is True
        assert ws.containment_error is not None and "symbolic link" in ws.containment_error.lower()
        assert ws.resolved_repo_root == repo.resolve()
        assert ws.repo_config.drift.strict is False

    # Symlink loop start_dir
    loop_a = repo / "loop_a"
    loop_b = repo / "loop_b"
    loop_a.symlink_to(loop_b)
    loop_b.symlink_to(loop_a)
    ws_loop = resolve_workspace_context(start_dir=loop_a)
    assert ws_loop.is_symlink_or_escape is True
    assert ws_loop.containment_error is not None and "loop" in ws_loop.containment_error.lower()

    # Tainted $PWD with start_dir=None
    with monkeypatch.context() as mp:
        mp.chdir(outside)
        mp.setenv("PWD", str(escape_link))
        ws_pwd = resolve_workspace_context(start_dir=None)
        assert ws_pwd.is_symlink_or_escape is True
        assert ws_pwd.resolved_repo_root == repo.resolve()
        assert ws_pwd.repo_config.drift.strict is False

    # Symlinked repo/eidos passed directly as start_dir
    repo2 = tmp_path / "repo2"
    _init_git_repo(repo2)
    (repo2 / "eidos").symlink_to(outside / "eidos", target_is_directory=True)
    ws_ed_start = resolve_workspace_context(start_dir=repo2 / "eidos")
    assert ws_ed_start.is_symlink_or_escape is True
    assert ws_ed_start.raw_eidos_dir == repo2 / "eidos"
    assert ws_ed_start.repo_config.drift.strict is False

    # Direct _find_lexical_symlink_escape edge cases: dotdot across non-git symlink, dangling symlink, non-git enclosing eidos
    ng = tmp_path / "ng_enclosing"
    _write_system_spec(ng / "eidos", "SYS-NG", "NG")
    (ng / "sub_sym").symlink_to(outside, target_is_directory=True)
    assert _find_lexical_symlink_escape(ng / "sub_sym" / "src") == ng / "sub_sym"
    dangling = tmp_path / "dangling_top"
    dangling.symlink_to(tmp_path / "no_such_target")
    assert _find_lexical_symlink_escape(dangling) == dangling
    dotdot_sym = tmp_path / "dotdot_sym"
    dotdot_sym.symlink_to(outside, target_is_directory=True)
    assert _find_lexical_symlink_escape(dotdot_sym / "sub" / ".." / "src") == dotdot_sym
    # Non-git symlink named 'eidos' and upward back-edge symlink
    ng_bare = tmp_path / "ng_bare"
    ng_bare.mkdir()
    (ng_bare / "eidos").symlink_to(outside / "eidos", target_is_directory=True)
    assert _find_lexical_symlink_escape(ng_bare / "eidos") == ng_bare / "eidos"
    (ng_bare / "back").symlink_to(ng_bare, target_is_directory=True)
    assert _find_lexical_symlink_escape(ng_bare / "back") == ng_bare / "back"
    # Ambient $TMPDIR mount symlink is exempted by _find_lexical_symlink_escape
    real_tmp = tmp_path / "real_tmp_lex"
    (real_tmp / "proj").mkdir(parents=True)
    sym_tmp = tmp_path / "sym_tmp_lex"
    sym_tmp.symlink_to(real_tmp, target_is_directory=True)
    with monkeypatch.context() as mp:
        mp.setenv("TMPDIR", str(sym_tmp))
        mp.setattr(tempfile, "tempdir", None)
        assert _find_lexical_symlink_escape(sym_tmp / "proj") is None
    # No-arg resolve_spec_and_repo_roots with tainted $PWD stays lexical
    with monkeypatch.context() as mp:
        mp.chdir(outside)
        mp.setenv("PWD", str(escape_link))
        tainted_spec, tainted_repo = resolve_spec_and_repo_roots()
        assert tainted_spec == outside.resolve() / "eidos"
        assert tainted_repo == outside.resolve()


def test_sec4_project_globs_redos_collapsed_linear_time() -> None:
    """SEC-4: Consecutive **/ and /**/ segments collapse to linear-time regexes without exponential backtracking."""
    assert _glob_fragment_to_regex("**/**/**/z") == "(?:.+/)?z"
    assert _glob_fragment_to_regex("a/**/**/**/z") == "a(?:/|/.+/)z"
    assert _glob_fragment_to_regex("**/**") == ".*"
    assert _glob_fragment_to_regex("a/**/**") == "a/.*"
    assert _glob_fragment_to_regex("****.py") == r".*\.py"
    assert _glob_fragment_to_regex("{a,a}/z") == "a/z"
    assert _glob_fragment_to_regex("a/**/{**/,b/}z") == "a(?:/|/.+/)z"
    assert _glob_fragment_to_regex("{**,x}/**") == ".*"
    assert _glob_fragment_to_regex("{**/,b/}**.py") == r".*\.py"
    assert _glob_fragment_to_regex("**{*,*}") == ".*"
    assert _glob_fragment_to_regex("{a,}") == "(?:a|)"

    # Semantic equivalence preserved
    assert match_path_pattern("z", "**/**/**/z") > 0
    assert match_path_pattern("a/b/c/z", "**/**/**/z") > 0
    assert match_path_pattern("a/z", "a/**/**/z") > 0
    assert match_path_pattern("a/b/c/z", "a/**/**/z") > 0
    assert match_path_pattern("a/b/c", "a/**/**") > 0
    assert match_path_pattern("any/path.py", "**/**") > 0

    # Adversarial ReDoS inputs (including repeated brace alternations) must complete in milliseconds
    non_matching = "a/" * 25 + "y"
    is_inst = sys.gettrace() is not None or (
        hasattr(sys, "monitoring") and sys.monitoring.get_tool(sys.monitoring.COVERAGE_ID) is not None
    )
    budget = 2.0 if is_inst else 0.5
    t0 = time.perf_counter()
    assert match_path_pattern(non_matching, "**/" * 20 + "z") == 0
    assert match_path_pattern(non_matching, "a" + "/**" * 20 + "/z") == 0
    assert match_path_pattern(non_matching, "*" * 40 + "z") == 0
    assert match_path_pattern(non_matching, "{**/,a/}" * 10 + "z") == 0
    assert match_path_pattern(non_matching, "{**,a}" * 10 + "z") == 0
    elapsed = time.perf_counter() - t0
    assert elapsed < budget, f"Expected linear-time glob matching, took {elapsed:.3f}s (budget {budget:.2f}s)"


@_POSIX_ONLY
def test_sec5_load_head_commit_config_checks_symlink_with_env_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SEC-5: _load_head_commit_config still enforces _head_tree_has_symlink when EIDOS_* env vars have errors."""
    repo = tmp_path / "snap_cfg_repo"
    _init_git_repo(repo)
    _write_system_spec(repo / "eidos", "SYS-SNAP", "Snap")
    (repo / "evil_sym").symlink_to(tmp_path)
    (repo / "eidos" / CONFIG_FILENAME).write_text(
        "version: 1\nportal:\n  build:\n    out_dir: evil_sym\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "commit symlink out_dir")

    cfg_clean = _load_head_commit_config(repo, repo, "eidos", "HEAD")
    assert cfg_clean.portal.build.out_dir == "site"

    monkeypatch.setenv("EIDOS_DRIFT_STRICT", "not-a-bool")
    cfg_bad_env = _load_head_commit_config(repo, repo, "eidos", "HEAD")
    assert cfg_bad_env.portal.build.out_dir == "site"

    # Valid real directory out_dir stays honored even alongside an unrelated env error
    (repo / "docs_site").mkdir()
    (repo / "eidos" / CONFIG_FILENAME).write_text(
        "version: 1\nportal:\n  build:\n    out_dir: docs_site\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "commit safe out_dir")
    cfg_safe = _load_head_commit_config(repo, repo, "eidos", "HEAD")
    assert cfg_safe.portal.build.out_dir == "docs_site"


@_POSIX_ONLY
def test_sec6_safe_mkdir_under_benign_mount_and_ambient_tmpdir_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SEC-6: _create_missing_chain honors validated explicit roots and ambient mount symlinks while rejecting bad symlinks."""
    real_mnt = tmp_path / "real_mnt"
    real_mnt.mkdir()
    sym_mnt = tmp_path / "sym_mnt"
    sym_mnt.symlink_to(real_mnt, target_is_directory=True)

    # (a) Explicit root beneath benign mount symlink where root does not yet exist
    created_a = safe_mkdir(sym_mnt / "new_repo" / "sub" / "deep", root=sym_mnt / "new_repo")
    assert created_a == (real_mnt / "new_repo" / "sub" / "deep").resolve()
    assert (real_mnt / "new_repo" / "sub" / "deep").is_dir()

    # (b) Ambient $TMPDIR mount symlink with root=None
    with monkeypatch.context() as mp:
        mp.setenv("TMPDIR", str(sym_mnt))
        mp.setattr(tempfile, "tempdir", None)
        created_b = safe_mkdir(sym_mnt / "new_dir" / "sub", root=None)
        assert created_b == (real_mnt / "new_dir" / "sub").resolve()
        assert (real_mnt / "new_dir" / "sub").is_dir()

    # (c) safe_write_text creating missing dirs beneath benign mount symlink
    written = safe_write_text(sym_mnt / "new_repo2" / "sub" / "hello.txt", "ok\n", root=sym_mnt / "new_repo2")
    assert written.read_text(encoding="utf-8") == "ok\n"

    # (d) Symlink pointing to a regular file or broken symlink or in-repo symlink still fails closed
    regular_file = tmp_path / "a_file.txt"
    regular_file.write_text("file\n", encoding="utf-8")
    sym_to_file = tmp_path / "sym_to_file"
    sym_to_file.symlink_to(regular_file)
    with pytest.raises(ValueError, match=r"not a directory|symlink"):
        safe_mkdir(sym_to_file / "child", root=sym_to_file / "child")

    broken_mnt = tmp_path / "broken_mnt"
    broken_mnt.symlink_to(tmp_path / "missing_target")
    with pytest.raises(ValueError, match="symlink"):
        safe_mkdir(broken_mnt / "child", root=broken_mnt / "child")

    repo = tmp_path / "git_repo"
    _init_git_repo(repo)
    (repo / "evil").symlink_to(real_mnt, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        safe_mkdir(repo / "evil" / "new_sub", root=repo / "evil" / "new_sub")


@_POSIX_ONLY
def test_sec8_resolve_spec_and_repo_roots_preserves_symlinked_eidos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SEC-8: resolve_spec_and_repo_roots never follows repo/eidos -> outside_specs into an external directory."""
    outside_specs = tmp_path / "outside_specs"
    _write_system_spec(outside_specs, "SYS-OUT", "Outside")

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    (repo / "src").mkdir()
    (repo / ".agents" / "skills" / "eidos").mkdir(parents=True)
    (repo / "eidos").symlink_to(outside_specs, target_is_directory=True)

    # Repo root with symlinked child eidos/
    spec_root, repo_root = resolve_spec_and_repo_roots(repo)
    assert repo_root == repo.resolve()
    assert spec_root == repo.resolve() / "eidos"
    assert spec_root.is_relative_to(repo_root)
    assert spec_root.is_symlink()

    # Subdirectory ascent (repo/src) preserves symlinked repo/eidos
    src_spec, src_repo = resolve_spec_and_repo_roots(repo / "src")
    assert src_repo == repo.resolve()
    assert src_spec == repo.resolve() / "eidos"

    # Plugin/assets fallback preserves symlinked repo/eidos
    plug_spec, plug_repo = resolve_spec_and_repo_roots(repo / ".agents" / "skills" / "eidos")
    assert plug_repo == repo.resolve()
    assert plug_spec == repo.resolve() / "eidos"

    # No-arg cwd resolution preserves symlinked repo/eidos
    with monkeypatch.context() as mp:
        mp.chdir(repo)
        cwd_spec, cwd_repo = resolve_spec_and_repo_roots()
        assert cwd_repo == repo.resolve()
        assert cwd_spec == repo.resolve() / "eidos"

    # Direct symlinked eidos path and escape_link/src never dereference outside
    direct_spec, direct_repo = resolve_spec_and_repo_roots(repo / "eidos")
    assert direct_spec == repo / "eidos"
    assert direct_repo == repo

    outside_proj = tmp_path / "outside_proj"
    _write_system_spec(outside_proj / "eidos", "SYS-OP", "Outside Proj")
    (outside_proj / "src").mkdir()
    (repo / "escape_link").symlink_to(outside_proj, target_is_directory=True)
    esc_spec, esc_repo = resolve_spec_and_repo_roots(repo / "escape_link" / "src")
    assert esc_spec == repo / "escape_link" / "src"
    assert esc_repo == repo / "escape_link" / "src"


def test_sec9_repo_file_filter_abs_paths_nested_alignment_and_pathspec_magics(tmp_path: Path) -> None:
    """SEC-9: RepoFileFilter normalizes abs Paths, aligns auto vs explicit nested check, and preserves Git pathspec magics."""
    repo = tmp_path / "repo_flt"
    _init_git_repo(repo)
    _write_system_spec(repo / "eidos", "SYS-ROOT", "Root")
    (repo / "eidos" / CONFIG_FILENAME).write_text(
        "version: 1\nworkspace:\n  exclude:\n    - gen/**\n", encoding="utf-8"
    )
    (repo / ".gitattributes").write_text("src/auto.gen.py linguist-generated=true\n", encoding="utf-8")

    # Submodule + nested subproject + generated file
    (repo / "submod").mkdir()
    (repo / "submod" / ".git").write_text("gitdir: ../.git/modules/submod\n", encoding="utf-8")
    (repo / "submod" / "a.py").write_text("A = 1\n", encoding="utf-8")

    _write_system_spec(repo / "nested" / "eidos", "SYS-NEST", "Nested")
    (repo / "nested" / "b.py").write_text("B = 1\n", encoding="utf-8")

    (repo / "src").mkdir()
    (repo / "src" / "auto.gen.py").write_text("G = 1\n", encoding="utf-8")
    (repo / "gen").mkdir()
    (repo / "gen" / "c.py").write_text("C = 1\n", encoding="utf-8")

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "ext.py").write_text("E = 1\n", encoding="utf-8")

    flt_auto = RepoFileFilter.for_repo(repo, eidos_dir=repo / "eidos")
    flt_explicit = RepoFileFilter.for_repo(repo, eidos_dir=repo / "eidos", nested_prefixes=("nested/",))

    # 1. Absolute Path inputs under repo_root match relative inputs across every method
    assert flt_auto.is_under_submodule(repo / "submod" / "a.py") is True
    assert flt_auto.is_under_submodule(str(repo / "submod" / "a.py")) is True
    assert flt_auto.is_under_submodule(outside / "ext.py") is False
    assert flt_auto.is_under_submodule(repo) is False

    assert flt_auto.is_under_nested_subproject(repo / "nested" / "b.py") is True
    assert flt_auto.is_dir_excluded(repo / "gen") is True
    assert flt_auto.generated_or_vendored([repo / "src" / "auto.gen.py", outside / "ext.py"]) == {"src/auto.gen.py"}
    assert flt_auto.excluded_paths(
        [repo / "submod" / "a.py", repo / "nested" / "b.py", repo / "gen" / "c.py", repo / "src" / "auto.gen.py"],
        include_submodules=True,
        include_nested=True,
        include_generated=True,
    ) == {"submod/a.py", "nested/b.py", "gen/c.py", "src/auto.gen.py"}

    # 2. Auto disk mode aligns with explicit nested_prefixes for the nested subproject directory itself
    assert flt_auto.is_under_nested_subproject("nested") is True
    assert flt_explicit.is_under_nested_subproject("nested") is True
    assert flt_auto.is_under_nested_subproject(repo / "nested") is True
    assert flt_auto.is_under_nested_subproject("eidos") is False

    # 3. prefix_pathspec preserves Git pathspec magics and bare globs without breaking literal [v2] wrapping
    assert RepoFileFilter.prefix_pathspec("src/*.py", "packages/app") == "packages/app/src/*.py"
    assert RepoFileFilter.prefix_pathspec("src/*.py", "packages/[v2]") == "packages/[[]v2[]]/src/*.py"
    assert RepoFileFilter.prefix_pathspec("src/a.py", "packages/[v2]") == ":(literal)packages/[v2]/src/a.py"
    assert RepoFileFilter.prefix_pathspec(":(exclude)tests", "packages/app") == ":(exclude)packages/app/tests"
    assert RepoFileFilter.prefix_pathspec(":(exclude)", "packages/app") == ":(exclude)packages/app"
    assert (
        RepoFileFilter.prefix_pathspec(":(exclude)tests/*.py", "packages/[v2]")
        == ":(exclude)packages/[[]v2[]]/tests/*.py"
    )
    assert (
        RepoFileFilter.prefix_pathspec(":(exclude,literal)src/[id]/a.ts", "packages/[v2]")
        == ":(exclude,literal)packages/[v2]/src/[id]/a.ts"
    )
    assert RepoFileFilter.prefix_pathspec(":!tests", "packages/app") == ":!packages/app/tests"
    assert RepoFileFilter.prefix_pathspec(":!src/*.py", "packages/[v2]") == ":!packages/[[]v2[]]/src/*.py"
    assert RepoFileFilter.prefix_pathspec(":!tests", ":weird") == ":(exclude):weird/tests"
    assert RepoFileFilter.prefix_pathspec(":!/tests", ":weird") == ":(top,exclude):weird/tests"
    assert RepoFileFilter.prefix_pathspec("src/*.py", ":weird") == ":(glob):weird/src/*.py"


def test_sec10_get_cached_spec_document_cyclic_symlink_and_nul_byte(tmp_path: Path) -> None:
    """SEC-10: get_cached_spec_document returns (None, '', 0) on cyclic symlinks and NUL bytes."""
    assert get_cached_spec_document(tmp_path / "a\x00.md") == (None, "", 0)
    if os.name != "nt":
        a = tmp_path / "loop_a.md"
        b = tmp_path / "loop_b.md"
        a.symlink_to(b)
        b.symlink_to(a)
        assert get_cached_spec_document(a) == (None, "", 0)


def test_sec11_snapshot_non_utf8_markdown_skipped_cleanly(tmp_path: Path) -> None:
    """SEC-11: _collect_snapshot_spec_aliases and _verify_delta_at_apply_commit skip non-UTF-8 .md files cleanly."""
    snap = tmp_path / "snap"
    eidos_dir = snap / "eidos"
    _write_system_spec(eidos_dir, "SYS-VALID", "Valid")
    (eidos_dir / "broken.md").write_bytes(b"\xff\xfe invalid utf8")

    canon_map, _child_owner = _collect_snapshot_spec_aliases(eidos_dir, snap, "eidos")
    assert canon_map.get("SYS-VALID") == "SYS-VALID"

    # Exercise _verify_delta_at_apply_commit non-UTF-8 delta_file branch
    bad_delta = eidos_dir / "deltas" / "dlt-bad.md"
    bad_delta.parent.mkdir(parents=True, exist_ok=True)
    bad_delta.write_bytes(b"\xff\xfe invalid delta utf8")

    fake_snap = SimpleNamespace(name=str(snap))
    fake_ctx: Any = SimpleNamespace(
        git_root=tmp_path,
        repo_root=snap,
        eidos_dir=eidos_dir,
        eidos_rel_prefix="eidos",
        git_sub_prefix="",
    )
    fake_rep = SimpleNamespace(
        delta_file=bad_delta,
        mutations=[SimpleNamespace(verified=True)],
    )
    unres = [(0, SimpleNamespace(target="SYS-VALID"), "missing")]
    remaining, _, _ = _verify_delta_at_apply_commit(
        fake_ctx,
        apply_sha="a" * 40,
        path_at_sha="eidos/deltas/dlt-bad.md",
        delta_id_str="DLT-2026-001",
        df_rel="eidos/deltas/dlt-bad.md",
        range_base="HEAD~1",
        unres=unres,
        decl_muts=[{"op": "add", "target": "SYS-VALID"}],
        superseded_indices={0},
        target_superseded_fn=lambda *_a: True,
        verify_fn=lambda *_a, **_kw: (True, "ok", fake_rep),
        commit_snap_cache={"a" * 40: fake_snap},
        snap_alias_cache={},
    )
    assert remaining == unres


def test_sec12_cli_x1_env_max_inline_refresh_bounds_and_4300_digit_guard() -> None:
    """SEC-12 + CLI-X1: EIDOS_SEMANTIC_MAX_INLINE_REFRESH rejects >4300-digit and >9007199254740991 values without crashing."""
    cfg_5000, errs_5000, _ = parse_config_yaml_text("", env={"EIDOS_SEMANTIC_MAX_INLINE_REFRESH": "9" * 5000})
    assert cfg_5000.context.semantic.max_inline_refresh == 10
    assert errs_5000 and any("EIDOS_SEMANTIC_MAX_INLINE_REFRESH" in e for e in errs_5000)
    assert all(len(e) < 300 for e in errs_5000)

    cfg_21, errs_21, _ = parse_config_yaml_text("", env={"EIDOS_SEMANTIC_MAX_INLINE_REFRESH": "9" * 21})
    assert cfg_21.context.semantic.max_inline_refresh == 10
    assert errs_21 and any("EIDOS_SEMANTIC_MAX_INLINE_REFRESH" in e for e in errs_21)

    cfg_over, errs_over, _ = parse_config_yaml_text("", env={"EIDOS_SEMANTIC_MAX_INLINE_REFRESH": "9007199254740992"})
    assert cfg_over.context.semantic.max_inline_refresh == 10
    assert errs_over

    cfg_cap, errs_cap, sources_cap = parse_config_yaml_text(
        "", env={"EIDOS_SEMANTIC_MAX_INLINE_REFRESH": "9007199254740991"}
    )
    assert errs_cap == []
    assert cfg_cap.context.semantic.max_inline_refresh == 9_007_199_254_740_991
    assert sources_cap["context.semantic.max_inline_refresh"] == "env"

    cfg_lead_zeros, errs_lz, _ = parse_config_yaml_text("", env={"EIDOS_SEMANTIC_MAX_INLINE_REFRESH": "0" * 5000 + "7"})
    assert errs_lz == []
    assert cfg_lead_zeros.context.semantic.max_inline_refresh == 7


def test_sec13_resolve_git_dirs_nul_bytes_and_symlink_loops(tmp_path: Path) -> None:
    """SEC-13: resolve_git_dirs returns None cleanly on NUL bytes and symlink loops in gitdir/commondir."""
    wt_nul = tmp_path / "wt_nul"
    wt_nul.mkdir()
    (wt_nul / ".git").write_text("gitdir: /tmp/foo\x00bar\n", encoding="utf-8")
    assert resolve_git_dirs(wt_nul) is None

    real_gd = tmp_path / "real_gd"
    real_gd.mkdir()
    (real_gd / "commondir").write_text("../bad\x00dir\n", encoding="utf-8")
    wt_bad_common = tmp_path / "wt_bad_common"
    wt_bad_common.mkdir()
    (wt_bad_common / ".git").write_text(f"gitdir: {real_gd}\n", encoding="utf-8")
    assert resolve_git_dirs(wt_bad_common) is None

    if os.name != "nt":
        loop_a = tmp_path / "git_loop_a"
        loop_b = tmp_path / "git_loop_b"
        loop_a.symlink_to(loop_b)
        loop_b.symlink_to(loop_a)

        wt_loop = tmp_path / "wt_loop"
        wt_loop.mkdir()
        (wt_loop / ".git").write_text(f"gitdir: {loop_a}\n", encoding="utf-8")
        assert resolve_git_dirs(wt_loop) is None

        real_gd2 = tmp_path / "real_gd2"
        real_gd2.mkdir()
        (real_gd2 / "commondir").write_text(f"{loop_a}\n", encoding="utf-8")
        wt_common_loop = tmp_path / "wt_common_loop"
        wt_common_loop.mkdir()
        (wt_common_loop / ".git").write_text(f"gitdir: {real_gd2}\n", encoding="utf-8")
        assert resolve_git_dirs(wt_common_loop) is None


def test_sec14_nul_byte_custom_error_cls_and_long_filename_safe_write(tmp_path: Path) -> None:
    """SEC-14: Embedded NUL bytes raise error_cls consistently and safe_write_bytes handles 236-255 byte filenames."""

    class CustomContainmentError(Exception):
        pass

    nul_path = tmp_path / "a\x00b"
    assert _is_symlink_or_junction(nul_path) is False
    assert _has_symlink_loop(nul_path) is False
    assert _has_symlink_loop_local(nul_path) is False

    with pytest.raises(CustomContainmentError):
        validate_contained_path(nul_path, root=tmp_path, error_cls=CustomContainmentError)
    with pytest.raises(CustomContainmentError):
        validate_contained_path(nul_path, root=None, error_cls=CustomContainmentError)
    with pytest.raises(CustomContainmentError):
        validate_contained_path(tmp_path / "ok.txt", root=nul_path, error_cls=CustomContainmentError)

    # Legal Windows-safe filename and POSIX 245/255-byte / multi-byte UTF-8 filenames succeed
    safe_100 = tmp_path / ("a" * 100)
    safe_write_bytes(safe_100, b"hello-100", root=tmp_path)
    assert safe_100.read_bytes() == b"hello-100"

    if os.name != "nt":
        long_245 = tmp_path / ("a" * 245)
        safe_write_bytes(long_245, b"hello-245", root=tmp_path)
        assert long_245.read_bytes() == b"hello-245"

        long_255 = tmp_path / ("b" * 255)
        safe_write_bytes(long_255, b"hello-255", root=tmp_path)
        assert long_255.read_bytes() == b"hello-255"

        utf8_240 = tmp_path / ("é" * 120)
        safe_write_bytes(utf8_240, b"hello-utf8", root=tmp_path)
        assert utf8_240.read_bytes() == b"hello-utf8"

    # Also ensure init_repository works cleanly on a fresh repo
    clean = tmp_path / "clean_init"
    clean.mkdir()
    with contextlib.suppress(OSError):
        init_repository(clean, title="Clean")
    assert (clean / "eidos" / "system.md").is_file()


@_POSIX_ONLY
def test_blocker6_hostile_symlink_before_nested_git_root_never_bypasses(tmp_path: Path) -> None:
    """BLOCKER-6: Symlinks inside an enclosing eidos/ project or back-links never short-circuit on target .git."""
    from eidos.cli._workspace import resolve_cli_workspace

    # Repro 1: non-git outer_eidos/ with escape_link -> evil_container/subrepo/.git
    outer_eidos = tmp_path / "outer_eidos"
    _write_system_spec(outer_eidos / "eidos", "SYS-OUTER", "Outer")
    evil_container = tmp_path / "evil_container"
    subrepo = evil_container / "subrepo"
    _init_git_repo(subrepo)
    _write_system_spec(subrepo / "eidos", "SYS-EVIL", "Evil")
    (subrepo / "src").mkdir(parents=True)
    (outer_eidos / "escape_link").symlink_to(evil_container, target_is_directory=True)

    via_escape = outer_eidos / "escape_link" / "subrepo" / "src"
    via_escape_dd = outer_eidos / "escape_link" / "subrepo" / "src" / ".." / "src"
    assert _find_lexical_symlink_escape(via_escape) == outer_eidos / "escape_link"
    assert _find_lexical_symlink_escape(via_escape_dd) == outer_eidos / "escape_link"

    ws = resolve_workspace_context(start_dir=via_escape)
    assert ws.is_symlink_or_escape is True
    assert ws.containment_error is not None

    with pytest.raises(typer.Exit):
        resolve_cli_workspace(
            outer_eidos / "escape_link" / "subrepo" / "eidos",
            reject_symlinks=True,
            json_output=True,
        )

    with pytest.raises(ValueError, match="symlink"):
        validate_contained_path(outer_eidos / "escape_link" / "subrepo" / "secret.md", root=None)
    with pytest.raises(ValueError, match="symlink"):
        validate_contained_path(outer_eidos / "escape_link" / "subrepo" / "src" / ".." / "secret.md", root=None)

    # Repro 2: self-ancestor back-link above sub/repo/.git
    parent2 = tmp_path / "parent2"
    sub_git = parent2 / "sub" / "repo"
    _init_git_repo(sub_git)
    _write_system_spec(sub_git / "eidos", "SYS-SUB", "Sub")
    (parent2 / "back_link").symlink_to(parent2, target_is_directory=True)

    via_back = parent2 / "back_link" / "sub" / "repo" / "eidos"
    assert _find_lexical_symlink_escape(via_back) == parent2 / "back_link"
    with pytest.raises(typer.Exit):
        resolve_cli_workspace(via_back, reject_symlinks=True, json_output=True)
    with pytest.raises(ValueError, match="symlink"):
        validate_contained_path(parent2 / "back_link" / "sub" / "repo" / "secret.md", root=None)
    with pytest.raises(ValueError, match="symlink"):
        validate_contained_path(parent2 / "back_link" / "sub" / "repo" / "a" / ".." / "secret.md", root=None)

    # Positive control: benign external mount symlink above repo/.git (outside any eidos/ or .git, no back-link) still works
    storage = tmp_path / "real_storage"
    mounted_repo = storage / "mounted_repo"
    _init_git_repo(mounted_repo)
    _write_system_spec(mounted_repo / "eidos", "SYS-MNT", "Mounted")
    mnt_link = tmp_path / "mnt_link"
    mnt_link.symlink_to(storage, target_is_directory=True)
    assert _find_lexical_symlink_escape(mnt_link / "mounted_repo" / "eidos", allow_toplevel_repo_symlink=False) is None
    assert (
        validate_contained_path(mnt_link / "mounted_repo" / "eidos" / "system.md", root=None)
        == (mounted_repo / "eidos" / "system.md").resolve()
    )
