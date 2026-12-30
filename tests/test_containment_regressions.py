"""Consolidated workspace containment, symlink guard, SQLite cache chokepoint, and glob security regression tests."""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
import typer

import eidos.core.index.graph.graph_index as graph_index_mod
import eidos.core.index.graph.storage as storage_mod
from eidos.cli._workspace import resolve_cli_eidos_dir, resolve_cli_workspace
from eidos.cli.main import app
from eidos.core.index.context.globs import _expand_context_file_pattern, _has_escaping_leading_prefix
from eidos.core.index.eval_harness import _open_readonly_connection
from eidos.core.index.graph.graph_index import ArchitecturalIndex, get_architectural_index
from eidos.core.index.graph.storage import (
    EMBEDDING_SCHEMA_VERSION,
    INACTIVE_ENTITY_STATUSES,
    SCHEMA_VERSION,
    ValidatedCacheDb,
    _advisory_db_lock,
    _is_schema_current,
    _open_readonly_cache_connection,
    _unlink_cache_files,
    _validate_cache_db_path,
    ensure_cache_schema,
    get_cached_spec_document,
    has_active_entity_views,
    is_conn_read_only,
    open_cache_connection,
    open_validated_cache_connection,
    validate_cache_db,
)
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.lifecycle.scaffolder import list_specs
from eidos.core.workspace.config import (
    CONFIG_FILENAME,
    _find_symlink_parent_for_config,
    _has_symlink_loop_local,
    _is_symlink_or_junction,
    init_config_file,
    load_repo_config_with_errors,
    parse_config_yaml_text,
)
from eidos.core.workspace.project_git import resolve_git_dirs
from eidos.core.workspace.project_globs import _glob_fragment_to_regex, match_path_pattern
from eidos.core.workspace.project_paths import RepoFileFilter, _has_symlink_loop
from eidos.core.workspace.safe_fs import safe_mkdir, safe_rmtree, safe_write_bytes, safe_write_text
from eidos.core.workspace.workspace_context import (
    ContainedPath,
    find_repo_root,
    resolve_contained_path,
    resolve_spec_and_repo_roots,
    resolve_workspace_context,
    validate_contained_path,
)
from eidos.portal.builder import build_static_portal
from eidos.vcs.drift import detect_drift
from eidos.vcs.snapshot import (
    _collect_snapshot_spec_aliases,
    _load_head_commit_config,
    _materialize_head_snapshot,
    _verify_delta_at_apply_commit,
)
from tests._helpers import commit_all, init_git_repo, inv_id, write_minimal_eidos, write_text

_POSIX_ONLY = pytest.mark.skipif(os.name == "nt", reason="POSIX symlink/path test")
_NON_ROOT_POSIX = pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="Requires non-root POSIX permissions enforcement",
)


def _write_system_spec(eidos_dir: Path, sys_id: str = "SYS-DEMO", title: str = "Demo System") -> Path:
    """Write a minimal ``system.md`` directly into ``eidos_dir`` (reusing ``write_minimal_eidos`` for ``eidos/``)."""
    if eidos_dir.name == "eidos":
        return write_minimal_eidos(eidos_dir, system_id=sys_id, title=title, include_arch=False)
    write_text(
        eidos_dir / "system.md",
        f"---\ntype: product/system\nid: {sys_id}\ntitle: {title}\nstatus: active\narchetypes:\n  - cli\n---\n"
        f"# System: {title}\n",
    )
    return eidos_dir


# ---------------------------------------------------------------------------
# ContainedPath Capability, Mount Preservation & Symlink Chokepoints
# ---------------------------------------------------------------------------


def test_contained_path_capability_and_workspace_context(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """ContainedPath immutability, allow_missing semantics, symlink/escape rejection, and WorkspaceContext wiring."""
    repo = init_git_repo(tmp_path / "repo")
    init_repository(repo, title="Phase1 ContainedPath")
    existing = write_text(repo / "src" / "app.py", "print('ok')\n")

    # 1. Existing path succeeds with allow_missing=False and returns frozen ContainedPath
    cp = resolve_contained_path(existing, root=repo)
    assert isinstance(cp, ContainedPath)
    assert cp.raw == existing
    assert cp.resolved == existing.resolve()
    assert cp.root == repo.resolve()
    with pytest.raises(dataclasses.FrozenInstanceError):
        cast(Any, cp).resolved = tmp_path

    # 2. Missing path fails closed with FileNotFoundError unless allow_missing=True
    missing = repo / "src" / "not_yet_created.py"
    with pytest.raises(FileNotFoundError, match="does not exist"):
        resolve_contained_path(missing, root=repo, allow_missing=False)
    cp_missing = resolve_contained_path(missing, root=repo, allow_missing=True)
    assert cp_missing.raw == missing
    assert cp_missing.resolved == missing.resolve()
    assert cp_missing.root == repo.resolve()

    # 3. root=None returns root=None and still respects containment/existence
    cp_no_root = resolve_contained_path(existing, root=None)
    assert cp_no_root.root is None
    assert cp_no_root.resolved == existing.resolve()

    # 4. Relative root and WorkspaceContext.resolve_contained_path delegate cleanly
    with monkeypatch.context() as mp:
        mp.chdir(repo)
        mp.setenv("PWD", str(repo))
        cp_rel = resolve_contained_path(Path("src/app.py"), root=Path("."))
        assert cp_rel.resolved == existing.resolve()
        assert cp_rel.root == repo.resolve()

    ws = resolve_workspace_context(repo_root=repo)
    ws_cp = ws.resolve_contained_path(existing)
    assert ws_cp.resolved == existing.resolve()
    assert ws_cp.root == repo.resolve()

    # 5. Containment escape and custom error_cls fail closed
    outside_file = write_text(tmp_path / "outside.txt", "secret\n")
    with pytest.raises(ValueError, match="escapes"):
        resolve_contained_path(outside_file, root=repo, allow_missing=True)
    with pytest.raises(RuntimeError, match="escapes"):
        resolve_contained_path(repo / ".." / "outside.txt", root=repo, allow_missing=True, error_cls=RuntimeError)

    # 6. OSError during existence probe (e.g. ENAMETOOLONG) raises error_cls cleanly
    overlong = repo / ("A" * 300)
    with pytest.raises(ValueError, match="could not be inspected safely"):
        resolve_contained_path(overlong, root=repo, allow_missing=False)


@_POSIX_ONLY
def test_contained_path_dangling_symlinks_loops_and_benign_mount(tmp_path: Path) -> None:
    """Dangling symlinks and symlink loops fail with ValueError while benign host mounts work."""
    repo = init_git_repo(tmp_path / "repo")
    outside = tmp_path / "outside"
    outside.mkdir()

    # Dangling symlink must raise ValueError (never FileNotFoundError), even with allow_missing=False
    dangling = repo / "dangling_link"
    dangling.symlink_to(outside / "nonexistent")
    with pytest.raises(ValueError, match="symlink"):
        resolve_contained_path(dangling, root=repo, allow_missing=False)
    with pytest.raises(ValueError, match="symlink"):
        resolve_contained_path(dangling, root=repo, allow_missing=True)

    # Symlink loop rejected
    loop_a = repo / "loop_a"
    loop_b = repo / "loop_b"
    loop_a.symlink_to(loop_b)
    loop_b.symlink_to(loop_a)
    with pytest.raises(ValueError, match="symlink"):
        resolve_contained_path(loop_a / "child", root=repo, allow_missing=True)

    # Benign host mount symlink above repo remains permitted
    real_mount = tmp_path / "real_mount"
    mounted_repo = init_git_repo(real_mount / "svc")
    write_text(mounted_repo / "ok.txt", "mounted\n")
    mnt_link = tmp_path / "mnt_link"
    mnt_link.symlink_to(real_mount, target_is_directory=True)
    cp_mnt = resolve_contained_path(mnt_link / "svc" / "ok.txt", root=mnt_link / "svc")
    assert cp_mnt.resolved == (mounted_repo / "ok.txt").resolve()
    assert cp_mnt.root == mounted_repo.resolve()


@_POSIX_ONLY
def test_benign_host_mount_symlinks_above_repo_preserved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Benign host/mount symlinks above a git or non-git repo remain allowed, while in-repo symlinks fail."""
    real_mount = tmp_path / "real_mount"
    git_repo = init_git_repo(real_mount / "git_service")
    _write_system_spec(git_repo / "eidos", "SYS-MNT-GIT", "Mounted Git")
    (git_repo / "src").mkdir()

    nongit_proj = real_mount / "nongit_service"
    _write_system_spec(nongit_proj / "eidos", "SYS-MNT-NG", "Mounted NonGit")

    outside = tmp_path / "outside"
    outside.mkdir()
    (git_repo / "evil_in_repo").symlink_to(outside)

    mnt_link = tmp_path / "mnt_link"
    mnt_link.symlink_to(real_mount)

    # 1. Git repo under benign mount symlink (from repo root and from nested src/ subdir)
    for workdir_rel in (Path("git_service"), Path("git_service") / "src"):
        with monkeypatch.context() as mp:
            mp.chdir(real_mount / workdir_rel)

            cfg_file = init_config_file(mnt_link / "git_service" / "eidos", force=True)
            assert cfg_file.is_file()
            cfg, errs = load_repo_config_with_errors(
                eidos_dir=mnt_link / "git_service" / "eidos", repo_root=None, env={}
            )
            assert errs == []
            assert cfg.version == 1

            ok_out = safe_write_text(mnt_link / "git_service" / "src" / "ok.txt", "ok\n", root=None)
            assert ok_out.read_text(encoding="utf-8") == "ok\n"
            ok_dotdot = safe_write_text(mnt_link / "git_service" / "src" / ".." / "ok2.txt", "ok2\n", root=None)
            assert ok_dotdot.read_text(encoding="utf-8") == "ok2\n"

            with pytest.raises(ValueError, match="symlink"):
                safe_write_text(mnt_link / "git_service" / "evil_in_repo" / "bad.txt", "NO\n", root=None)
            assert not (outside / "bad.txt").exists()

    # 2. Non-git project under benign mount symlink
    with monkeypatch.context() as mp:
        mp.chdir(nongit_proj)
        cfg_ng = init_config_file(mnt_link / "nongit_service" / "eidos", force=True)
        assert cfg_ng.is_file()
        _, errs_ng = load_repo_config_with_errors(
            eidos_dir=mnt_link / "nongit_service" / "eidos", repo_root=None, env={}
        )
        assert errs_ng == []
        ok_ng = safe_write_text(mnt_link / "nongit_service" / "note.txt", "ok\n", root=None)
        assert ok_ng.is_file()

    # 3. Overlong path (>255-byte segment) does not raise ENAMETOOLONG in _find_symlink_parent_for_config
    assert _find_symlink_parent_for_config(tmp_path / ("A" * 300) / CONFIG_FILENAME) is None


@_POSIX_ONLY
def test_in_repo_ancestor_symlink_rejected_across_containment_chokepoints(tmp_path: Path) -> None:
    """In-repo ancestor symlinks and outside-repo symlink escapes fail closed across containment and SQLite chokepoints."""
    repo = init_git_repo(tmp_path / "repo")
    eidos_dir = _write_system_spec(repo / "eidos", "SYS-REPO", "Repo")
    victim_dir = eidos_dir / "victim"
    write_text(victim_dir / "keep.txt", "safe\n")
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

    outside_escape = tmp_path / "outside_sec1"
    (outside_escape / "eidos" / ".cache").mkdir(parents=True)
    escape_sym = repo / "escape_sym"
    escape_sym.symlink_to(outside_escape, target_is_directory=True)
    with pytest.raises(ValueError, match=r"escapes|symbolic link|symlink"):
        open_validated_cache_connection(escape_sym / "eidos" / ".cache" / "index.db", containment_root=eidos_dir)
    assert not (outside_escape / "eidos" / ".cache" / "index.db").exists()

    # Non-git equivalent (self-ancestor back-link + direct symlink to root + 2-hop back-link) also fails closed
    ng_proj = tmp_path / "ng_proj"
    ng_eidos = _write_system_spec(ng_proj / "eidos", "SYS-NG", "NG")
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


@_POSIX_ONLY
def test_cli_lexical_first_symlink_guard_before_dereference(tmp_path: Path, cli_runner: Any) -> None:
    """resolve_cli_eidos_dir/workspace/validate/portal build catch ancestor escape symlinks before dereferencing."""
    repo = init_git_repo(tmp_path / "repo")
    _write_system_spec(repo / "eidos", "SYS-IN", "Inside")

    outside = tmp_path / "outside"
    _write_system_spec(outside / "eidos", "SYS-OUT", "Outside")
    write_text(outside / "eidos" / CONFIG_FILENAME, "version: 1\ndrift:\n  strict: true\n")
    (outside / "src").mkdir(parents=True)

    escape_link = repo / "escape_link"
    escape_link.symlink_to(outside, target_is_directory=True)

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

    out_site = tmp_path / "portal_out"
    res_portal = cli_runner.invoke(app, ["portal", "build", "--path", str(escape_link / "src"), "--out", str(out_site)])
    assert res_portal.exit_code == 1, res_portal.output
    assert "symbolic link" in res_portal.output.lower()
    assert not out_site.exists()

    res_val = cli_runner.invoke(app, ["validate", str(escape_link / "src"), "--json"])
    assert res_val.exit_code == 1, res_val.output
    assert "symbolic link" in str(json.loads(res_val.stdout).get("error", "")).lower()

    # Arbitrary-subdir variant targeting external monorepo subproject
    other_mono = init_git_repo(tmp_path / "other_mono")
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

    # Benign host mount symlink above git and non-git repos stays permitted
    real_mnt = tmp_path / "real_mnt_cli"
    mnt_git = init_git_repo(real_mnt / "git_svc")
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
def test_resolve_workspace_context_start_dir_lexical_guard(tmp_path: Path) -> None:
    """resolve_workspace_context(start_dir=...) detects in-repo symlinks before find_repo_root dereferences."""
    repo = init_git_repo(tmp_path / "repo")
    _write_system_spec(repo / "eidos", "SYS-REPO", "Repo")

    outside = tmp_path / "outside"
    _write_system_spec(outside / "eidos", "SYS-OUT", "Outside")
    write_text(outside / "eidos" / CONFIG_FILENAME, "version: 1\ndrift:\n  strict: true\n")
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

    # Symlinked repo/eidos passed directly as start_dir
    repo2 = init_git_repo(tmp_path / "repo2")
    (repo2 / "eidos").symlink_to(outside / "eidos", target_is_directory=True)
    ws_ed_start = resolve_workspace_context(start_dir=repo2 / "eidos")
    assert ws_ed_start.is_symlink_or_escape is True
    assert ws_ed_start.raw_eidos_dir == repo2 / "eidos"
    assert ws_ed_start.repo_config.drift.strict is False


@_POSIX_ONLY
def test_resolve_spec_and_repo_roots_preserves_symlinked_eidos(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """resolve_spec_and_repo_roots never follows repo/eidos -> outside_specs into an external directory."""
    outside_specs = _write_system_spec(tmp_path / "outside_specs", "SYS-OUT", "Outside")

    repo = init_git_repo(tmp_path / "repo")
    (repo / "src").mkdir()
    (repo / ".agents" / "skills" / "eidos").mkdir(parents=True)
    (repo / "eidos").symlink_to(outside_specs, target_is_directory=True)

    spec_root, repo_root = resolve_spec_and_repo_roots(repo)
    assert repo_root == repo.resolve()
    assert spec_root == repo.resolve() / "eidos"
    assert spec_root.is_relative_to(repo_root)
    assert spec_root.is_symlink()

    src_spec, src_repo = resolve_spec_and_repo_roots(repo / "src")
    assert src_repo == repo.resolve()
    assert src_spec == repo.resolve() / "eidos"

    plug_spec, plug_repo = resolve_spec_and_repo_roots(repo / ".agents" / "skills" / "eidos")
    assert plug_repo == repo.resolve()
    assert plug_spec == repo.resolve() / "eidos"

    with monkeypatch.context() as mp:
        mp.chdir(repo)
        cwd_spec, cwd_repo = resolve_spec_and_repo_roots()
        assert cwd_repo == repo.resolve()
        assert cwd_spec == repo.resolve() / "eidos"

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


@_POSIX_ONLY
def test_safe_mkdir_under_benign_mount_and_ambient_tmpdir_symlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_create_missing_chain honors validated explicit roots and ambient mount symlinks while rejecting bad symlinks."""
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

    # (d) Symlink pointing to a regular file, broken symlink, or in-repo symlink still fails closed
    regular_file = write_text(tmp_path / "a_file.txt", "file\n")
    sym_to_file = tmp_path / "sym_to_file"
    sym_to_file.symlink_to(regular_file)
    with pytest.raises(ValueError, match=r"not a directory|symlink"):
        safe_mkdir(sym_to_file / "child", root=sym_to_file / "child")

    broken_mnt = tmp_path / "broken_mnt"
    broken_mnt.symlink_to(tmp_path / "missing_target")
    with pytest.raises(ValueError, match="symlink"):
        safe_mkdir(broken_mnt / "child", root=broken_mnt / "child")

    repo = init_git_repo(tmp_path / "git_repo")
    (repo / "evil").symlink_to(real_mnt, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        safe_mkdir(repo / "evil" / "new_sub", root=repo / "evil" / "new_sub")


@_POSIX_ONLY
def test_containment_dotdot_escape_and_config_symlink_regressions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify workspace_context and config_validation containment regressions across '..' traversals and symlink roots."""
    repo = init_git_repo(tmp_path / "repo")
    _write_system_spec(repo / "subproj" / "eidos", "SYS-SUB", "Subproject")
    (repo / "sub").mkdir()

    outside = tmp_path / "outside"
    (outside / "sub").mkdir(parents=True)
    _write_system_spec(outside / "deep" / "eidos", "SYS-OUT", "Outside Deep")
    (repo / "sym_out").symlink_to(outside, target_is_directory=True)
    (tmp_path / "other").mkdir()

    # Vector A: monorepo relative ../../repo/sym_out/portal_out via build_static_portal
    with monkeypatch.context() as mp:
        mp.chdir(repo / "subproj")
        with pytest.raises(ValueError, match="symlink"):
            build_static_portal(repo / "subproj" / "eidos", Path("../../repo/sym_out/portal_out"))
    assert not (outside / "portal_out").exists()

    # Vector B: relative ../sym_out/... and absolute other/../repo/sym_out/... with root=None
    with monkeypatch.context() as mp:
        mp.chdir(repo / "sub")
        with pytest.raises(ValueError, match="symlink"):
            validate_contained_path(Path("../sym_out/pwn.txt"), root=None, require_contained=False)
        with pytest.raises(ValueError, match="symlink"):
            safe_write_text(Path("../sym_out/pwn.txt"), "boom", root=None)
    abs_pre_root = tmp_path / "other" / ".." / "repo" / "sym_out" / "pwn.txt"
    with pytest.raises(ValueError, match="symlink"):
        validate_contained_path(abs_pre_root, root=None, require_contained=False)
    with pytest.raises(ValueError, match="symlink"):
        safe_write_text(abs_pre_root, "boom", root=None)
    assert not (outside / "pwn.txt").exists()

    # Vector C: symlink ancestor of root/stop_at strictly below .git
    with pytest.raises(ValueError, match="symlink"):
        safe_write_text(repo / "sym_out" / "sub" / "pwn.txt", "boom", root=repo / "sym_out" / "sub")
    assert not (outside / "sub" / "pwn.txt").exists()

    # <symlink>/.. with non-None stop_at/root and stop_at leave/re-enter
    (repo / "sym_out_sub").symlink_to(outside / "sub", target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        build_static_portal(repo / "subproj" / "eidos", repo / "sym_out_sub" / ".." / "subproj" / "site")
    assert not (outside / "subproj").exists()

    with pytest.raises(ValueError, match="symlink"):
        safe_write_text(repo / "sym_out_sub" / ".." / "pwn2.txt", "boom", root=repo / "sym_out_sub" / "..")
    assert not (outside / "pwn2.txt").exists()

    with pytest.raises(ValueError, match="symlink"):
        validate_contained_path(
            repo / "sym_out_sub" / ".." / "eidos" / "file.md",
            root=None,
            stop_at=repo / "eidos",
            require_contained=False,
        )
    with pytest.raises(ValueError, match="symlink"):
        validate_contained_path(
            repo / "sub" / ".." / ".." / "repo" / "sym_out" / "pwn.txt",
            root=None,
            stop_at=repo / "sub",
            require_contained=False,
        )

    # Pre-root '..' in _find_symlink_parent_for_config, resolve_cli_workspace, and resolve_workspace_context
    evil_eidos = tmp_path / "other" / ".." / "repo" / "sym_out" / "deep" / "eidos"
    assert _find_symlink_parent_for_config(evil_eidos / "eidos.yaml", repo_root=repo) == repo / "sym_out"
    with pytest.raises(typer.Exit):
        resolve_cli_workspace(evil_eidos, explicit_target=True, reject_symlinks=True, json_output=True)
    ws_evil = resolve_workspace_context(repo_root=repo, eidos_dir=evil_eidos)
    assert ws_evil.is_symlink_or_escape is True
    assert ws_evil.containment_error is not None

    sym_other = tmp_path / "sym_other"
    sym_other.symlink_to(outside, target_is_directory=True)
    assert (
        _find_symlink_parent_for_config(sym_other / ".." / "repo" / "eidos" / "eidos.yaml", repo_root=repo) == sym_other
    )

    # Positive controls: benign host mount symlink above repo/.git continues passing across all entrypoints
    real_mnt = tmp_path / "real_mnt_w3"
    mnt_repo = init_git_repo(real_mnt / "svc")
    _write_system_spec(mnt_repo / "eidos", "SYS-MNTW3", "Mounted W3")
    (mnt_repo / "sub").mkdir()
    mnt_link = tmp_path / "mnt_link_w3"
    mnt_link.symlink_to(real_mnt, target_is_directory=True)

    assert _find_symlink_parent_for_config(mnt_link / "svc" / "eidos" / "eidos.yaml", repo_root=mnt_repo) is None
    ws_mnt = resolve_workspace_context(repo_root=mnt_link / "svc", eidos_dir=mnt_link / "svc" / "eidos")
    assert ws_mnt.is_symlink_or_escape is False
    cli_ws_mnt = resolve_cli_workspace(mnt_link / "svc" / "eidos", explicit_target=True, reject_symlinks=True)
    assert cli_ws_mnt.eidos_dir == (mnt_repo / "eidos").resolve()
    safe_write_text(mnt_link / "svc" / "sub" / "ok.txt", "ok", root=mnt_link / "svc" / "sub")
    assert (mnt_repo / "sub" / "ok.txt").read_text(encoding="utf-8") == "ok"
    assert (
        validate_contained_path(
            mnt_link / "svc" / "sub" / ".." / "eidos" / "system.md",
            root=None,
            stop_at=mnt_link / "svc" / "eidos",
            require_contained=False,
        )
        == (mnt_repo / "eidos" / "system.md").resolve()
    )


# ---------------------------------------------------------------------------
# ValidatedCacheDb, SQLite Cache Chokepoints, Read-Only Mounts & Active Views
# ---------------------------------------------------------------------------


@_POSIX_ONLY
def test_index_db_and_sidecar_symlinks_rejected(tmp_path: Path, cli_runner: Any) -> None:
    """Direct symlinks and loops on index.db, .cache, and eidos/ are rejected before connect."""
    assert _validate_cache_db_path(Path(":memory:")) == Path(":memory:")

    repo = init_git_repo(tmp_path / "repo")
    eidos_dir = _write_system_spec(repo / "eidos", "SYS-A2", "A2 System")
    cache_dir = eidos_dir / ".cache"
    cache_dir.mkdir(parents=True)

    outside_db = tmp_path / "outside.db"
    db_link = cache_dir / "index.db"
    db_link.symlink_to(outside_db)

    # 1. Symlinked index.db blocked across storage, ArchitecturalIndex, singleton factory, and CLI
    with pytest.raises(ValueError, match="symbolic link"):
        _validate_cache_db_path(db_link, containment_root=eidos_dir)
    with pytest.raises(ValueError, match="symbolic link"):
        open_cache_connection(db_link)
    with pytest.raises(ValueError, match="symbolic link"):
        ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    with pytest.raises(ValueError, match="symbolic link"):
        get_architectural_index(repo_root=repo, eidos_dir=eidos_dir, force_new=True)
    res_sync = cli_runner.invoke(app, ["index", "sync", "-p", str(eidos_dir), "--json"])
    assert res_sync.exit_code == 1
    assert "symbolic link" in json.loads(res_sync.stdout)["error"].lower()
    assert not outside_db.exists()
    db_link.unlink()

    # 2. Symlinked .cache directory rejected
    outside_cache = tmp_path / "outside_cache"
    outside_cache.mkdir()
    cache_dir.rmdir()
    cache_dir.symlink_to(outside_cache)
    with pytest.raises(ValueError, match="symbolic link"):
        open_cache_connection(db_link)
    with pytest.raises(ValueError, match="symbolic link"):
        ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    assert list(outside_cache.iterdir()) == []
    cache_dir.unlink()

    # 3. Symlink loop on .cache or nested ancestor rejected
    loop_a = eidos_dir / "loop_a"
    loop_b = eidos_dir / "loop_b"
    loop_a.symlink_to(loop_b)
    loop_b.symlink_to(loop_a)
    with pytest.raises(ValueError, match="symbolic link"):
        open_cache_connection(loop_a / "index.db")
    with pytest.raises(ValueError, match="symbolic link loop"):
        open_cache_connection(loop_a / "nested" / "index.db")

    # 4. In-repo symlinked eidos dir passed directly to open_cache_connection rejected
    ext_eidos = tmp_path / "ext_eidos"
    (ext_eidos / ".cache").mkdir(parents=True)
    sym_eidos = repo / "sym_eidos"
    sym_eidos.symlink_to(ext_eidos)
    with pytest.raises(ValueError, match="symbolic link"):
        open_cache_connection(sym_eidos / ".cache" / "index.db")
    assert not (ext_eidos / ".cache" / "index.db").exists()

    # 5. Mid-process swap of index.db to symlink invalidates cached handle and fails closed
    cache_dir.mkdir()
    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        assert idx._db_file_identity() is not None
        db_link.unlink()
        db_link.symlink_to(outside_db)
        assert idx._db_file_identity() is None
        with pytest.raises(ValueError, match="symbolic link"):
            idx._get_connection()
        assert not outside_db.exists()
    finally:
        idx.close()

    # 6. _unlink_cache_files never removes symlinked targets
    ext_target = write_text(tmp_path / "keep_me.db", "KEEP")
    db_link.unlink()
    db_link.symlink_to(ext_target)
    _unlink_cache_files(db_link)
    assert db_link.is_symlink()
    assert ext_target.read_text(encoding="utf-8") == "KEEP"


@_POSIX_ONLY
def test_symlinked_repo_eidos_and_snapshot_cache_seeding_blocked(tmp_path: Path) -> None:
    """Symlinked repo/eidos, repo/eidos_link, non-Git eidos_link, and eidos/.cache -> outside fail closed before mkdir/connect."""
    repo = init_git_repo(tmp_path / "repo_a2_wf")
    outside_eidos = _write_system_spec(tmp_path / "outside_eidos", sys_id="SYS-EXT", title="Ext")
    outside_eidos2 = _write_system_spec(tmp_path / "outside_eidos2", sys_id="SYS-EXT2", title="Ext2")

    (repo / "eidos").symlink_to(outside_eidos, target_is_directory=True)
    (repo / "eidos_link").symlink_to(outside_eidos2, target_is_directory=True)

    with pytest.raises(ValueError, match="symlink"):
        ArchitecturalIndex(repo_root=repo)
    assert not (outside_eidos / ".cache").exists()

    with pytest.raises(ValueError, match="symlink"):
        ArchitecturalIndex(eidos_dir=repo / "eidos_link")
    assert not (outside_eidos2 / ".cache").exists()

    with pytest.raises(ValueError, match="symlink"):
        ArchitecturalIndex(eidos_dir=repo)
    assert not (outside_eidos / ".cache").exists()

    # Non-Git explicit symlinked eidos_dir also fails closed before creating ext/.cache
    nongit = tmp_path / "nongit_a2"
    nongit.mkdir()
    (nongit / "eidos_link").symlink_to(outside_eidos2, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        ArchitecturalIndex(eidos_dir=nongit / "eidos_link")
    assert not (outside_eidos2 / ".cache").exists()

    # Snapshot seeding skips symlinked .cache directory instead of opening external SQLite DB
    snap_repo = init_git_repo(tmp_path / "snap_repo_a2")
    _write_system_spec(snap_repo / "eidos", sys_id="SYS-SNAP", title="Snap")
    commit_all(snap_repo, "init")

    ext_cache = tmp_path / "ext_cache"
    ext_cache.mkdir()
    ext_db = ext_cache / "index.db"
    with contextlib.closing(sqlite3.connect(ext_db)) as ext_conn:
        ext_conn.execute("CREATE TABLE indexed_files (rel_path TEXT, mtime REAL);")
        ext_conn.execute("INSERT INTO indexed_files VALUES ('poisoned.py', 1.0);")
        ext_conn.commit()

    (snap_repo / "eidos" / ".cache").symlink_to(ext_cache, target_is_directory=True)
    td = _materialize_head_snapshot(snap_repo, snap_repo, snap_repo / "eidos", "eidos", "HEAD", fail_loudly=True)
    assert td is not None
    try:
        assert not (Path(td.name) / "eidos" / ".cache" / "index.db").exists()
    finally:
        td.cleanup()


def test_validated_cache_db_and_open_chokepoint_modes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """ValidatedCacheDb capability token, re-validation, read-only, temp destination, and ArchitecturalIndex parity."""
    for sym in (
        "INACTIVE_ENTITY_STATUSES",
        "ValidatedCacheDb",
        "has_active_entity_views",
        "open_validated_cache_connection",
        "validate_cache_db",
    ):
        assert getattr(graph_index_mod, sym) is getattr(storage_mod, sym)

    # 1. In-memory token behavior
    mem_tok = validate_cache_db(Path(":memory:"))
    assert isinstance(mem_tok, ValidatedCacheDb)
    assert mem_tok.is_memory is True
    assert validate_cache_db(mem_tok) is mem_tok
    with pytest.raises(dataclasses.FrozenInstanceError):
        cast(Any, mem_tok).resolved_path = tmp_path
    with pytest.raises(ValueError, match="Cannot combine read_only=True with allow_temp_destination=True"):
        open_validated_cache_connection(mem_tok, read_only=True, allow_temp_destination=True)
    with pytest.raises(sqlite3.OperationalError, match="in-memory"):
        open_validated_cache_connection(mem_tok, read_only=True)
    with pytest.raises(sqlite3.OperationalError, match="in-memory"):
        open_validated_cache_connection(mem_tok, allow_ddl=False)
    with contextlib.closing(open_validated_cache_connection(mem_tok, allow_temp_destination=True)) as mem_tmp:
        mem_tmp.execute("CREATE TABLE t (x INTEGER);")
        assert mem_tmp.execute("SELECT COUNT(*) FROM t;").fetchone()[0] == 0

    corrupt_ro_db = tmp_path / "corrupt_ro.db"
    corrupt_ro_db.write_bytes(b"NOT A VALID SQLITE FILE" * 16)
    with pytest.raises(sqlite3.DatabaseError):
        open_validated_cache_connection(corrupt_ro_db, read_only=True)

    # 2. Relative raw_path re-validation works even after chdir
    repo = init_git_repo(tmp_path / "repo")
    eidos_dir = repo / "eidos"
    eidos_dir.mkdir(parents=True)
    with monkeypatch.context() as mp:
        mp.chdir(repo)
        mp.setenv("PWD", str(repo))
        rel_tok = validate_cache_db(Path("eidos/.cache/index.db"), containment_root=Path("eidos"))
    assert rel_tok.raw_path == Path("eidos/.cache/index.db")
    assert rel_tok.resolved_path == (eidos_dir / ".cache" / "index.db").resolve()
    assert rel_tok.containment_root == eidos_dir.resolve()
    assert rel_tok.is_memory is False

    with monkeypatch.context() as mp:
        mp.chdir(tmp_path)
        mp.setenv("PWD", str(tmp_path))
        with contextlib.closing(open_validated_cache_connection(rel_tok)) as rw_conn:
            assert has_active_entity_views(rw_conn) is True
            assert rw_conn.execute("SELECT value FROM metadata WHERE key = 'schema_version';").fetchone()[0] == "2.28.0"

    # 3. Read-only mode: default require_current_schema=False accepts minimal DB; require_current_schema=True rejects it
    minimal_db = tmp_path / "minimal.db"
    with contextlib.closing(open_validated_cache_connection(minimal_db, allow_temp_destination=True)) as init_conn:
        init_conn.execute("CREATE TABLE sample (k TEXT);")
        init_conn.execute("INSERT INTO sample VALUES ('ok');")
        init_conn.commit()

    with contextlib.closing(open_validated_cache_connection(minimal_db, read_only=True)) as ro_min:
        assert is_conn_read_only(ro_min) is True
        assert ro_min.execute("SELECT k FROM sample;").fetchone()[0] == "ok"
    with pytest.raises(sqlite3.OperationalError, match="not initialized or outdated"):
        open_validated_cache_connection(minimal_db, read_only=True, require_current_schema=True)
    with pytest.raises(sqlite3.OperationalError, match="does not exist yet"):
        open_validated_cache_connection(tmp_path / "missing.db", read_only=True)

    # 4. allow_temp_destination supports SQLite .backup() without running Eidos DDL first
    backup_dst = tmp_path / "snap_stage" / ".cache" / "index.db"
    with (
        contextlib.closing(open_validated_cache_connection(minimal_db, read_only=True)) as src_c,
        contextlib.closing(
            open_validated_cache_connection(
                backup_dst, containment_root=tmp_path / "snap_stage", allow_temp_destination=True
            )
        ) as dst_c,
    ):
        src_c.backup(dst_c)
        assert dst_c.execute("SELECT k FROM sample;").fetchone()[0] == "ok"
        assert has_active_entity_views(dst_c) is False

    # 5. ArchitecturalIndex stores ValidatedCacheDb and opens through open_validated_cache_connection
    init_repository(repo, title="Index ValidatedDb")
    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    try:
        assert isinstance(idx._validated_db, ValidatedCacheDb)
        assert idx.db_path == idx._validated_db.resolved_path
        idx.sync(force=True)
        assert has_active_entity_views(idx._get_connection()) is True
    finally:
        idx.close()

    # 6. Direct eidos/ symlink and repo-root escapes fail closed while benign host mounts remain allowed
    if os.name != "nt":
        outside = tmp_path / "outside_non_git"
        (outside / "eidos" / ".cache").mkdir(parents=True)
        proj = tmp_path / "non_git_proj"
        proj.mkdir()
        (proj / "eidos").symlink_to(outside / "eidos", target_is_directory=True)
        with pytest.raises(ValueError, match="symlink"):
            validate_cache_db(proj / "eidos" / ".cache" / "index.db")
        with pytest.raises(ValueError, match="symlink"):
            open_validated_cache_connection(proj / "eidos" / ".cache" / "index.db")

        (proj / "sub").symlink_to(outside, target_is_directory=True)
        with pytest.raises(ValueError, match=r"escapes|symlink"):
            validate_cache_db(proj / "sub" / "eidos" / ".cache" / "index.db", containment_root=proj)
        with pytest.raises(ValueError, match=r"escapes|symlink"):
            ArchitecturalIndex(repo_root=proj, eidos_dir=proj / "sub" / "eidos")

        real_mount = tmp_path / "real_mount_ng"
        (real_mount / "svc" / "eidos" / ".cache").mkdir(parents=True)
        mnt_link = tmp_path / "mnt_link_ng"
        mnt_link.symlink_to(real_mount, target_is_directory=True)
        mnt_tok = validate_cache_db(mnt_link / "svc" / "eidos" / ".cache" / "index.db")
        assert mnt_tok.resolved_path == (real_mount / "svc" / "eidos" / ".cache" / "index.db").resolve()


@_POSIX_ONLY
def test_validated_cache_db_toctou_and_temp_destination_symlink_rejection(tmp_path: Path) -> None:
    """TOCTOU symlink swap on cached ValidatedCacheDb, containment escape, and symlinked temp dest all fail closed."""
    repo = init_git_repo(tmp_path / "toctou_repo")
    outside = tmp_path / "outside"
    outside.mkdir()
    eidos_dir = repo / "eidos"
    (eidos_dir / ".cache").mkdir(parents=True)
    db_file = eidos_dir / ".cache" / "index.db"

    tok = validate_cache_db(db_file, containment_root=eidos_dir)
    with contextlib.closing(open_validated_cache_connection(tok)) as conn:
        assert conn.execute("SELECT 1;").fetchone()[0] == 1

    # Swap index.db for a symlink AFTER token creation; re-opening via the token MUST still reject
    db_file.unlink()
    outside_db = outside / "hijacked.db"
    db_file.symlink_to(outside_db)
    with pytest.raises(ValueError, match="symbolic link"):
        open_validated_cache_connection(tok)
    with pytest.raises(ValueError, match="symbolic link"):
        _open_readonly_connection(db_file)
    assert not outside_db.exists()
    db_file.unlink()

    # Temp destination inside symlinked parent fails BEFORE mkdir/connect
    sym_stage = tmp_path / "sym_stage"
    sym_stage.mkdir()
    (sym_stage / ".cache").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="symbolic link"):
        open_validated_cache_connection(
            sym_stage / ".cache" / "index.db",
            containment_root=sym_stage,
            allow_temp_destination=True,
        )
    assert not (outside / "index.db").exists()

    # Benign host mount above containment_root stays valid across re-validation
    real_mnt = tmp_path / "real_mnt"
    (real_mnt / "proj" / "eidos" / ".cache").mkdir(parents=True)
    mnt_link = tmp_path / "mnt_link_db"
    mnt_link.symlink_to(real_mnt, target_is_directory=True)
    mnt_tok = validate_cache_db(
        mnt_link / "proj" / "eidos" / ".cache" / "index.db",
        containment_root=mnt_link / "proj" / "eidos",
    )
    revalidated = validate_cache_db(mnt_tok)
    assert revalidated.resolved_path == (real_mnt / "proj" / "eidos" / ".cache" / "index.db").resolve()


@_NON_ROOT_POSIX
def test_readonly_cache_db_fallback_and_write_errors(tmp_path: Path) -> None:
    """Pre-synced read-only index.db works cleanly via read-only URI fallback; writes/missing/outdated fail cleanly."""
    repo = init_git_repo(tmp_path / "ro_repo")
    init_repository(repo, title="ReadOnly Repo")
    eidos_dir = repo / "eidos"
    commit_all(repo, "init")

    idx = get_architectural_index(repo_root=repo, eidos_dir=eidos_dir, force_new=True)
    idx.sync(force=True)
    db_path = idx.db_path
    idx.close()

    for sidecar in (Path(f"{db_path}-shm"), Path(f"{db_path}-wal")):
        if sidecar.exists():
            sidecar.unlink()

    # 1. Full read-only mount (chmod 444 index.db + lock + chmod 555 .cache eidos)
    lock_file = Path(f"{db_path}.lock")
    os.chmod(db_path, 0o444)
    if lock_file.exists():
        os.chmod(lock_file, 0o444)
    os.chmod(db_path.parent, 0o555)
    os.chmod(eidos_dir, 0o555)
    try:
        with contextlib.closing(open_cache_connection(db_path, allow_ddl=True)) as conn_ro:
            assert is_conn_read_only(conn_ro) is True
            assert conn_ro.execute("SELECT COUNT(*) FROM entities;").fetchone()[0] >= 1

        with contextlib.closing(open_cache_connection(db_path, allow_ddl=False)) as conn_ro_noddl:
            assert is_conn_read_only(conn_ro_noddl) is True
            assert conn_ro_noddl.execute("SELECT COUNT(*) FROM entities;").fetchone()[0] >= 1

        with _advisory_db_lock(db_path, non_blocking=True) as got_nb:
            assert got_nb is False
        with pytest.raises(PermissionError), _advisory_db_lock(db_path, non_blocking=False):
            pass  # pragma: no cover

        specs = list_specs(eidos_dir)
        assert any(s["type"] == "product/system" for s in specs)

        drift_res = detect_drift(repo, uncommitted=True)
        assert drift_res.is_clean is True

        built = build_static_portal(eidos_dir, tmp_path / "portal_site")
        assert (built / "index.html").is_file()

        ro_idx = get_architectural_index(repo_root=repo, eidos_dir=eidos_dir, force_new=True)
        with pytest.raises((PermissionError, sqlite3.OperationalError)):
            ro_idx.sync(force=True)
        ro_idx.close()
    finally:
        os.chmod(eidos_dir, 0o755)
        os.chmod(db_path.parent, 0o755)
        if lock_file.exists():
            os.chmod(lock_file, 0o644)
        os.chmod(db_path, 0o644)

    # 2. File-only read-only (chmod 444 index.db, writable .cache)
    os.chmod(db_path, 0o444)
    try:
        with contextlib.closing(open_cache_connection(db_path, allow_ddl=True)) as conn_file_ro:
            assert is_conn_read_only(conn_file_ro) is True
            assert conn_file_ro.execute("SELECT COUNT(*) FROM entities;").fetchone()[0] >= 1
    finally:
        os.chmod(db_path, 0o644)

    # 3. Outdated/uninitialized read-only DB raises sqlite3.OperationalError (cannot run DDL)
    old_cache = tmp_path / "old_ro" / ".cache"
    old_cache.mkdir(parents=True)
    old_db = old_cache / "index.db"
    with contextlib.closing(sqlite3.connect(str(old_db))) as c_old:
        c_old.execute("CREATE TABLE legacy (id INTEGER);")
        c_old.commit()
    os.chmod(old_db, 0o444)
    os.chmod(old_cache, 0o555)
    try:
        with pytest.raises(sqlite3.OperationalError, match="not initialized or outdated"):
            open_cache_connection(old_db, allow_ddl=True)
    finally:
        os.chmod(old_cache, 0o755)
        os.chmod(old_db, 0o644)

    # 4. Corrupt read-only DB fails fast with DatabaseError
    corrupt_cache = tmp_path / "corrupt_ro" / ".cache"
    corrupt_cache.mkdir(parents=True)
    corrupt_db = corrupt_cache / "index.db"
    corrupt_db.write_bytes(b"NOT A VALID SQLITE DATABASE" * 32)
    os.chmod(corrupt_db, 0o444)
    os.chmod(corrupt_cache, 0o555)
    try:
        with pytest.raises(sqlite3.DatabaseError):
            open_cache_connection(corrupt_db, allow_ddl=True)
    finally:
        os.chmod(corrupt_cache, 0o755)
        os.chmod(corrupt_db, 0o644)

    # 5. Missing DB in read-only parent raises PermissionError / OperationalError
    missing_ro_dir = tmp_path / "missing_ro_eidos"
    missing_ro_dir.mkdir()
    os.chmod(missing_ro_dir, 0o555)
    try:
        missing_db = missing_ro_dir / ".cache" / "index.db"
        with pytest.raises(PermissionError):
            open_cache_connection(missing_db, allow_ddl=True)
        with pytest.raises(sqlite3.OperationalError):
            open_cache_connection(missing_db, allow_ddl=False)
        with pytest.raises(sqlite3.OperationalError):
            _open_readonly_cache_connection(missing_db, sqlite_timeout=0.5)
    finally:
        os.chmod(missing_ro_dir, 0o755)

    # 6. chmod 000 eidos/ and custom architecture/ dirs never raise unhandled PermissionError in workspace_context
    locked_repo = init_git_repo(tmp_path / "locked_repo")
    locked_eidos = _write_system_spec(locked_repo / "eidos", "SYS-LOCKED", "Locked")
    custom_specs = locked_repo / "custom_specs"
    (custom_specs / "architecture").mkdir(parents=True)
    os.chmod(locked_eidos, 0o000)
    os.chmod(custom_specs / "architecture", 0o000)
    try:
        assert find_repo_root(locked_repo) == locked_repo.resolve()
        spec_r, repo_r = resolve_spec_and_repo_roots(locked_eidos)
        assert spec_r == locked_eidos.resolve()
        assert repo_r == locked_repo.resolve()
        c_spec, c_repo = resolve_spec_and_repo_roots(custom_specs)
        assert c_spec == custom_specs.resolve()
        assert c_repo == locked_repo.resolve()
    finally:
        os.chmod(custom_specs / "architecture", 0o755)
        os.chmod(locked_eidos, 0o755)


@_NON_ROOT_POSIX
def test_readonly_mount_chokepoint_eval_harness_and_snapshot_fallback(tmp_path: Path) -> None:
    """Read-only WAL mount (?mode=ro -> immutable=1), allow_readonly_fallback=False, eval_harness, and snapshot."""
    repo = init_git_repo(tmp_path / "ro_mount_repo")
    init_repository(repo, title="RO Chokepoint Repo")
    eidos_dir = repo / "eidos"
    commit_all(repo, "chore: init")

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    idx.sync(force=True)
    db_path = idx.db_path
    idx.close()

    for sidecar in (Path(f"{db_path}-shm"), Path(f"{db_path}-wal")):
        if sidecar.exists():
            sidecar.unlink()

    lock_file = Path(f"{db_path}.lock")
    os.chmod(db_path, 0o444)
    if lock_file.exists():
        os.chmod(lock_file, 0o444)
    os.chmod(db_path.parent, 0o555)
    try:
        with contextlib.closing(open_validated_cache_connection(db_path, read_only=True)) as ro_conn:
            assert is_conn_read_only(ro_conn) is True
            assert ro_conn.execute("SELECT COUNT(*) FROM active_entities;").fetchone()[0] >= 1

        with contextlib.closing(_open_readonly_connection(db_path)) as eval_ro:
            assert is_conn_read_only(eval_ro) is True
            assert eval_ro.execute("SELECT COUNT(*) FROM entities;").fetchone()[0] >= 1

        with pytest.raises((PermissionError, sqlite3.OperationalError)):
            open_validated_cache_connection(db_path, read_only=False, allow_readonly_fallback=False)

        td = _materialize_head_snapshot(repo, repo, eidos_dir, "eidos", "HEAD", fail_loudly=True)
        assert td is not None
        try:
            seeded_db = Path(td.name) / "eidos" / ".cache" / "index.db"
            assert seeded_db.is_file()
            with contextlib.closing(open_validated_cache_connection(seeded_db, read_only=True)) as snap_ro:
                mtimes = {r[0] for r in snap_ro.execute("SELECT mtime FROM indexed_files;").fetchall()}
                assert mtimes and mtimes == {-1.0}
        finally:
            td.cleanup()
    finally:
        os.chmod(db_path.parent, 0o755)
        if lock_file.exists():
            os.chmod(lock_file, 0o644)
        os.chmod(db_path, 0o644)


def test_active_entity_and_invariant_views_lifecycle_and_migration(tmp_path: Path) -> None:
    """active_entities/active_invariants SQLite views, parent status inheritance, healing, and 2.27->2.28 migration."""
    assert INACTIVE_ENTITY_STATUSES == ("deprecated", "retired", "archived", "superseded", "rejected")
    assert SCHEMA_VERSION == "2.28.0"
    assert EMBEDDING_SCHEMA_VERSION == "1"

    # 1. Minimal raw DB without init_schema reports has_active_entity_views == False cleanly
    raw_db = tmp_path / "raw_minimal.db"
    with contextlib.closing(open_validated_cache_connection(raw_db, allow_temp_destination=True)) as raw_conn:
        raw_conn.execute("CREATE TABLE entities (id TEXT PRIMARY KEY, type TEXT, status TEXT);")
        assert has_active_entity_views(raw_conn) is False
        raw_conn.execute("CREATE VIEW active_entities AS SELECT * FROM entities;")
        assert has_active_entity_views(raw_conn) is False

    closed_conn = open_validated_cache_connection(Path(":memory:"), allow_temp_destination=True)
    closed_conn.close()
    assert has_active_entity_views(closed_conn) is False

    # 2. Full schema DB creates both views and filters inactive entities & parent-inherited invariants
    inv_active = inv_id("SYNTH-ACTIVE-01")
    inv_null = inv_id("SYNTH-NULL-02")
    inv_orphan = inv_id("SYNTH-ORPHAN-03")
    inv_badjson = inv_id("SYNTH-BADJSON-04")
    inv_own_dep = inv_id("SYNTH-OWN-DEP-05")
    inv_parent_file = inv_id("SYNTH-PARENT-FILE-06")
    inv_parent_null = inv_id("SYNTH-PARENT-FILE-NULL-07")
    inv_parent_srcid = inv_id("SYNTH-PARENT-SRCID-08")

    db_path = tmp_path / "views.db"
    with contextlib.closing(open_validated_cache_connection(db_path)) as conn:
        assert has_active_entity_views(conn) is True
        assert _is_schema_current(conn) is True

        rows = [
            ("CMP-ACTIVE", "tech/component", "Active Comp", "active", "DOM-CORE", "eidos/c/active.md", "{}"),
            ("CMP-DRAFT", "tech/component", "Draft Comp", "draft", "DOM-CORE", "eidos/c/draft.md", "{}"),
            ("CMP-NULL", "tech/component", "Null Status", None, "DOM-CORE", "eidos/c/null.md", "{}"),
            ("CMP-BLANK", "tech/component", "Blank Status", "   ", "DOM-CORE", "eidos/c/blank.md", "{}"),
            ("CMP-DEP", "tech/component", "Deprecated", "DEPRECATED", "DOM-CORE", "eidos/c/dep.md", "{}"),
            ("CAP-RET", "product/capability", "Retired Cap", " retired ", "DOM-CORE", "eidos/c/ret.md", "{}"),
            ("POL-ARC", "product/policy", "Archived Pol", "Archived", "DOM-CORE", "eidos/c/arc.md", "{}"),
            ("CMP-SUP", "tech/component", "Superseded", "superseded", "DOM-CORE", "eidos/c/sup.md", "{}"),
            ("CAP-REJ", "product/capability", "Rejected Cap", "REJECTED", "DOM-CORE", "", "{}"),
            (
                inv_active,
                "invariant",
                "Active Inv",
                "active",
                "DOM-CORE",
                "eidos/c/active.md",
                '{"source_id": "CMP-ACTIVE"}',
            ),
            (
                inv_null,
                "invariant",
                "Null Status Inv",
                None,
                "DOM-CORE",
                "eidos/c/active.md",
                '{"source_id": "CMP-ACTIVE"}',
            ),
            (inv_orphan, "invariant", "Orphan Empty Path", "active", "DOM-CORE", "", "{}"),
            (
                inv_badjson,
                "invariant",
                "Malformed JSON Guard",
                "active",
                "DOM-CORE",
                "eidos/c/active.md",
                "{not-valid-json",
            ),
            (
                inv_own_dep,
                "invariant",
                "Own Deprecated",
                "deprecated",
                "DOM-CORE",
                "eidos/c/active.md",
                '{"source_id": "CMP-ACTIVE"}',
            ),
            (
                inv_parent_file,
                "invariant",
                "Stale Active Under Retired File",
                "active",
                "DOM-CORE",
                "eidos/c/ret.md",
                "{}",
            ),
            (inv_parent_null, "invariant", "Null Under Archived File", None, "DOM-CORE", "eidos/c/arc.md", "{}"),
            (
                inv_parent_srcid,
                "invariant",
                "Active Under Rejected source_id",
                "active",
                "DOM-CORE",
                "",
                '{"source_id": "CAP-REJ"}',
            ),
        ]
        conn.executemany(
            "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) VALUES (?, ?, ?, ?, ?, ?, ?);",
            rows,
        )
        conn.commit()

        active_ent_ids = {r[0] for r in conn.execute("SELECT id FROM active_entities;").fetchall()}
        assert {"CMP-ACTIVE", "CMP-DRAFT", "CMP-NULL", "CMP-BLANK"} <= active_ent_ids
        assert not ({"CMP-DEP", "CAP-RET", "POL-ARC", "CMP-SUP", "CAP-REJ"} & active_ent_ids)
        assert inv_own_dep not in active_ent_ids

        active_inv_ids = {r[0] for r in conn.execute("SELECT id FROM active_invariants;").fetchall()}
        assert active_inv_ids == {inv_active, inv_null, inv_orphan, inv_badjson}

        # 3. Dropping a view on current SCHEMA_VERSION is healed in-place without wiping entities
        conn.execute("DROP VIEW active_invariants;")
        conn.commit()
        assert has_active_entity_views(conn) is False
        assert _is_schema_current(conn) is False

        ensure_cache_schema(conn, db_path=db_path)
        assert has_active_entity_views(conn) is True
        assert _is_schema_current(conn) is True
        assert conn.execute("SELECT COUNT(*) FROM entities;").fetchone()[0] == len(rows)

        # 4. Schema migration 2.27.0 -> 2.28.0 recreates views, drops stale views, and preserves spec_embeddings
        conn.execute("CREATE VIEW stale_legacy_view AS SELECT 1;")
        conn.execute("UPDATE metadata SET value = '2.27.0' WHERE key = 'schema_version';")
        conn.execute(
            "INSERT INTO spec_embeddings (entity_id, content_sha256, model_id, embedding) VALUES (?, ?, ?, ?);",
            ("CMP-ACTIVE", "deadbeef", "harrier", b"\x01\x02\x03\x04"),
        )
        conn.commit()

        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT value FROM metadata WHERE key = 'schema_version';").fetchone()[0] == "2.28.0"
        assert has_active_entity_views(conn) is True
        views_after = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'view';").fetchall()}
        assert views_after == {"active_entities", "active_invariants"}
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings WHERE entity_id = 'CMP-ACTIVE';").fetchone()[0] == 1


# ---------------------------------------------------------------------------
# Globs, Path Filters, Snapshots, Env Bounds & Edge-Case Guards
# ---------------------------------------------------------------------------


@_POSIX_ONLY
def test_context_glob_suppresses_escaping_symlink_synthesis(tmp_path: Path) -> None:
    """_expand_context_file_pattern never synthesizes Stage-2/Stage-3 planned paths under escaping symlinks."""
    repo = init_git_repo(tmp_path / "repo")
    outside = tmp_path / "outside"
    write_text(outside / "secret.py", "SECRET = 1\n")

    eidos_dir = _write_system_spec(repo / "eidos", "SYS-A13", "A13 System")
    write_text(
        eidos_dir / "architecture" / "containers" / "core.md",
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\ncontainer_type: library\n"
        "status: active\nsource_path: src/\n---\n# Container: Core\n",
    )
    write_text(
        eidos_dir / "architecture" / "components" / "core-mod.md",
        "---\ntype: tech/component\nid: CMP-CORE\ntitle: CoreMod\ncontainer: CNT-CORE\n"
        "status: active\nsource_path:\n  - src/**\n---\n# Component: CoreMod\n",
    )

    write_text(repo / "src" / "real_sub" / "mod.py", "def ok() -> int:\n    return 1\n")
    (repo / "src" / "escape_dir").symlink_to(outside)
    (repo / "src" / "escape_broken").symlink_to(outside / "nonexistent_dir")
    (repo / "src" / "escape_file.py").symlink_to(outside / "secret.py")
    (repo / "src" / "loop_a").symlink_to(repo / "src" / "loop_b")
    (repo / "src" / "loop_b").symlink_to(repo / "src" / "loop_a")
    (repo / "src" / "contained_dir").symlink_to(repo / "src" / "real_sub")

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    idx.sync(force=True)
    conn = idx._get_connection()
    conn.execute(
        "INSERT OR IGNORE INTO symbol_mappings (symbol, entity_id, kind) VALUES (?, ?, ?);",
        ("src/escape_dir/**", "CMP-CORE", "source_path"),
    )
    conn.execute(
        "INSERT OR IGNORE INTO symbol_mappings (symbol, entity_id, kind) VALUES (?, ?, ?);",
        ("src/escape_dir/ghost.py", "CMP-CORE", "owned_path"),
    )
    conn.commit()

    try:
        for escaping_pattern in (
            "src/escape_dir/*.py",
            "src/escape_dir/new_mod.py",
            "src/escape_dir/ghost.py",
            "src/escape_broken/*.py",
            "src/escape_file.py",
            "src/loop_a/*.py",
        ):
            assert _expand_context_file_pattern(repo, conn, escaping_pattern) == [], (
                f"Expected [] for escaping pattern {escaping_pattern!r}"
            )

        for wild_pat in ("*/escape_dir/*.py", "src/escape_*/*.py"):
            wild_dir_matches = _expand_context_file_pattern(repo, conn, wild_pat)
            assert all(not m.startswith("src/escape_dir/") for m in wild_dir_matches), (wild_pat, wild_dir_matches)
        assert "src/escape_file.py" not in _expand_context_file_pattern(repo, conn, "*/escape_file.py")

        assert _expand_context_file_pattern(repo, conn, "src/planned_new_dir/*.py") == [
            "src/planned_new_dir/_planned.py"
        ]
        assert _expand_context_file_pattern(repo, conn, "src/contained_dir/*.py") == ["src/contained_dir/mod.py"]
        assert _expand_context_file_pattern(repo, None, "src/planned_new_dir/*.py") == [
            "src/planned_new_dir/_planned.py"
        ]
        assert _has_escaping_leading_prefix(repo.resolve(), ("", ".", "src", "escape_dir")) is True
        assert _has_escaping_leading_prefix(repo.resolve(), ("", ".", "src", "planned_new_dir")) is False
    finally:
        idx.close()


def test_project_globs_redos_collapsed_linear_time() -> None:
    """Consecutive **/ and /**/ segments collapse to linear-time regexes without exponential backtracking."""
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

    assert match_path_pattern("z", "**/**/**/z") > 0
    assert match_path_pattern("a/b/c/z", "**/**/**/z") > 0
    assert match_path_pattern("a/z", "a/**/**/z") > 0
    assert match_path_pattern("a/b/c/z", "a/**/**/z") > 0
    assert match_path_pattern("a/b/c", "a/**/**") > 0
    assert match_path_pattern("any/path.py", "**/**") > 0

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
def test_load_head_commit_config_checks_symlink_with_env_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_load_head_commit_config still enforces _head_tree_has_symlink when EIDOS_* env vars have errors."""
    repo = init_git_repo(tmp_path / "snap_cfg_repo")
    _write_system_spec(repo / "eidos", "SYS-SNAP", "Snap")
    (repo / "evil_sym").symlink_to(tmp_path)
    write_text(repo / "eidos" / CONFIG_FILENAME, "version: 1\nportal:\n  build:\n    out_dir: evil_sym\n")
    commit_all(repo, "commit symlink out_dir")

    assert _load_head_commit_config(repo, repo, "eidos", "HEAD").portal.build.out_dir == "site"

    monkeypatch.setenv("EIDOS_DRIFT_STRICT", "not-a-bool")
    assert _load_head_commit_config(repo, repo, "eidos", "HEAD").portal.build.out_dir == "site"

    (repo / "docs_site").mkdir()
    write_text(repo / "eidos" / CONFIG_FILENAME, "version: 1\nportal:\n  build:\n    out_dir: docs_site\n")
    commit_all(repo, "commit safe out_dir")
    assert _load_head_commit_config(repo, repo, "eidos", "HEAD").portal.build.out_dir == "docs_site"


def test_repo_file_filter_abs_paths_nested_alignment_and_pathspec_magics(tmp_path: Path) -> None:
    """RepoFileFilter normalizes abs Paths, aligns auto vs explicit nested check, and preserves Git pathspec magics."""
    repo = init_git_repo(tmp_path / "repo_flt")
    _write_system_spec(repo / "eidos", "SYS-ROOT", "Root")
    write_text(repo / "eidos" / CONFIG_FILENAME, "version: 1\nworkspace:\n  exclude:\n    - gen/**\n")
    write_text(repo / ".gitattributes", "src/auto.gen.py linguist-generated=true\n")

    write_text(repo / "submod" / ".git", "gitdir: ../.git/modules/submod\n")
    write_text(repo / "submod" / "a.py", "A = 1\n")

    _write_system_spec(repo / "nested" / "eidos", "SYS-NEST", "Nested")
    write_text(repo / "nested" / "b.py", "B = 1\n")

    write_text(repo / "src" / "auto.gen.py", "G = 1\n")
    write_text(repo / "gen" / "c.py", "C = 1\n")

    outside = tmp_path / "outside"
    write_text(outside / "ext.py", "E = 1\n")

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


def test_get_cached_spec_document_cyclic_symlink_and_nul_byte(tmp_path: Path) -> None:
    """get_cached_spec_document returns (None, '', 0) on cyclic symlinks and NUL bytes."""
    assert get_cached_spec_document(tmp_path / "a\x00.md") == (None, "", 0)
    if os.name != "nt":
        a = tmp_path / "loop_a.md"
        b = tmp_path / "loop_b.md"
        a.symlink_to(b)
        b.symlink_to(a)
        assert get_cached_spec_document(a) == (None, "", 0)


def test_snapshot_non_utf8_markdown_skipped_cleanly(tmp_path: Path) -> None:
    """_collect_snapshot_spec_aliases and _verify_delta_at_apply_commit skip non-UTF-8 .md files cleanly."""
    snap = tmp_path / "snap"
    eidos_dir = _write_system_spec(snap / "eidos", "SYS-VALID", "Valid")
    (eidos_dir / "broken.md").write_bytes(b"\xff\xfe invalid utf8")

    canon_map, _child_owner = _collect_snapshot_spec_aliases(eidos_dir, snap, "eidos")
    assert canon_map.get("SYS-VALID") == "SYS-VALID"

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


def test_env_max_inline_refresh_bounds_and_4300_digit_guard() -> None:
    """EIDOS_SEMANTIC_MAX_INLINE_REFRESH rejects >4300-digit and >9007199254740991 values without crashing."""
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


def test_resolve_git_dirs_nul_bytes_and_symlink_loops(tmp_path: Path) -> None:
    """resolve_git_dirs returns None cleanly on NUL bytes and symlink loops in gitdir/commondir."""
    wt_nul = tmp_path / "wt_nul"
    write_text(wt_nul / ".git", "gitdir: /tmp/foo\x00bar\n")
    assert resolve_git_dirs(wt_nul) is None

    real_gd = tmp_path / "real_gd"
    write_text(real_gd / "commondir", "../bad\x00dir\n")
    wt_bad_common = tmp_path / "wt_bad_common"
    write_text(wt_bad_common / ".git", f"gitdir: {real_gd}\n")
    assert resolve_git_dirs(wt_bad_common) is None

    if os.name != "nt":
        loop_a = tmp_path / "git_loop_a"
        loop_b = tmp_path / "git_loop_b"
        loop_a.symlink_to(loop_b)
        loop_b.symlink_to(loop_a)

        wt_loop = tmp_path / "wt_loop"
        write_text(wt_loop / ".git", f"gitdir: {loop_a}\n")
        assert resolve_git_dirs(wt_loop) is None

        real_gd2 = tmp_path / "real_gd2"
        write_text(real_gd2 / "commondir", f"{loop_a}\n")
        wt_common_loop = tmp_path / "wt_common_loop"
        write_text(wt_common_loop / ".git", f"gitdir: {real_gd2}\n")
        assert resolve_git_dirs(wt_common_loop) is None


def test_nul_byte_custom_error_cls_and_long_filename_safe_write(tmp_path: Path) -> None:
    """Embedded NUL bytes raise error_cls consistently and safe_write_bytes handles 236-255 byte filenames."""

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

    clean = tmp_path / "clean_init"
    clean.mkdir()
    with contextlib.suppress(OSError):
        init_repository(clean, title="Clean")
    assert (clean / "eidos" / "system.md").is_file()
