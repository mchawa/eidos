"""WorkspaceContext single-choke-point and containment invariant tests (INV-WORKSPACE-CONTEXT-BOUNDARY)."""

from __future__ import annotations

import ast
import os
import subprocess
from pathlib import Path

import pytest

from eidos.core.lifecycle.initializer import init_repository
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace import project as project_mod
from eidos.core.workspace import workspace_context as ws_mod
from eidos.core.workspace.project import (
    WorkspaceContext,
    check_not_symlink,
    find_symlink_ancestor,
    resolve_workspace_context,
    validate_contained_path,
)
from eidos.vcs.drift import detect_drift


def _init_git_repo(repo: Path) -> None:
    subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ci@example.com"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "CI"], cwd=str(repo), check=True, capture_output=True)
    init_repository(repo)
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)


def test_inv_workspace_context_single_choke_point(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify INV-WORKSPACE-CONTEXT-BOUNDARY: WorkspaceContext construction, containment, nested_prefixes, and threading."""
    # 1. Acyclicity: workspace_context.py must live in CNT-EIDOS-CORE with zero eidos.vcs.* imports.
    ws_file = Path(ws_mod.__file__)
    ws_tree = ast.parse(ws_file.read_text(encoding="utf-8"))
    for node in ast.walk(ws_tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("eidos.vcs"), f"Forbidden eidos.vcs import: {node.module}"
            assert node.module != "eidos.core.workspace.project", "Submodule must not import back from project facade"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("eidos.vcs"), f"Forbidden eidos.vcs import: {alias.name}"

    # Exact identity re-exports on project facade
    assert project_mod.WorkspaceContext is WorkspaceContext
    assert project_mod.resolve_workspace_context is resolve_workspace_context
    assert project_mod.validate_contained_path is validate_contained_path
    assert project_mod.find_symlink_ancestor is find_symlink_ancestor

    # 2. Construct WorkspaceContext on a real Git repo with a nested monorepo sub-project
    repo = tmp_path / "monorepo"
    repo.mkdir()
    _init_git_repo(repo)
    nested = repo / "packages" / "billing"
    nested.mkdir(parents=True)
    init_repository(nested)

    ws = resolve_workspace_context(
        repo_root=repo,
        eidos_dir=Path("eidos"),
        head_ref="HEAD",
        base_ref="HEAD",
    )
    assert isinstance(ws, WorkspaceContext)
    assert ws.resolved_repo_root == repo.resolve()
    assert ws.resolved_eidos_dir == (repo / "eidos").resolve()
    assert ws.git_root == repo.resolve()
    assert ws.eidos_rel_prefix == "eidos"
    assert ws.head_ref == "HEAD"
    assert ws.base_ref == "HEAD"
    assert ws.is_symlink_or_escape is False
    assert ws.containment_error is None
    assert "packages/billing/" in ws.nested_prefixes

    # Contained path passes; escape fails closed
    inside_file = repo / "eidos" / "system.adoc"
    assert ws.validate_path(inside_file) == inside_file.resolve()
    outside = tmp_path / "outside_secret.adoc"
    outside.write_text("secret", encoding="utf-8")
    with pytest.raises(ValueError, match="escapes repository root"):
        ws.validate_path(outside)
    with pytest.raises(ValueError, match="escapes repository root"):
        ws.validate_path(repo / "eidos" / ".." / ".." / "outside_secret.adoc")

    # 3. Thread WorkspaceContext directly into SpecValidator.validate_directory and detect_drift
    val_report = SpecValidator().validate_directory(ws.resolved_eidos_dir, workspace=ws)
    assert val_report.is_clean

    drift_res = detect_drift(repo, uncommitted=True, workspace=ws)
    assert drift_res.is_clean
    assert drift_res.drift_detected is False

    # 4. Fail-closed on symlinked eidos_dir even when eidos.yaml is absent (zero-config)
    if os.name != "nt":
        outside_specs = tmp_path / "external_specs"
        init_repository(outside_specs)
        bad_repo = tmp_path / "bad_repo"
        bad_repo.mkdir()
        (bad_repo / "eidos").symlink_to(outside_specs / "eidos")

        bad_ws = resolve_workspace_context(repo_root=bad_repo, eidos_dir=bad_repo / "eidos")
        assert bad_ws.is_symlink_or_escape is True
        assert bad_ws.containment_error and "symbolic link" in bad_ws.containment_error.lower()

        bad_val = SpecValidator().validate_directory(bad_ws.raw_eidos_dir, workspace=bad_ws)
        assert not bad_val.is_clean

        bad_drift = detect_drift(bad_repo, uncommitted=True, workspace=bad_ws)
        assert not bad_drift.is_clean

        # Dual uncollapsed + normpath check rejects sub/symlink/../file traversal
        sym_dir = repo / "sub_sym"
        sym_dir.symlink_to(tmp_path)
        with pytest.raises(ValueError, match="symlink"):
            validate_contained_path(repo / "sub_sym" / ".." / "eidos" / "system.adoc", root=repo)
        with pytest.raises(ValueError, match="symlink"):
            check_not_symlink(repo / "sub_sym" / ".." / "eidos" / "system.adoc", root=repo)

        # Ambient symlinked $HOME mount parent above a clean repo stays permitted
        real_home = tmp_path / "real_home"
        sym_home = tmp_path / "sym_home"
        real_home.mkdir()
        sym_home.symlink_to(real_home)
        home_proj = real_home / "proj"
        home_proj.mkdir()
        init_repository(home_proj)
        with monkeypatch.context() as mp:
            mp.setenv("HOME", str(sym_home))
            home_ws = resolve_workspace_context(eidos_dir=sym_home / "proj" / "eidos")
            assert home_ws.is_symlink_or_escape is False
            assert home_ws.resolved_repo_root == home_proj.resolve()


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_workspace_context_symlink_loops_and_edge_cases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover symlink loops, parent symlink, default discovery, and relative-root containment branches."""
    # 1. Symlink loop directly on eidos_dir
    loop_repo = tmp_path / "loop_repo"
    loop_repo.mkdir()
    a = loop_repo / "eidos"
    b = loop_repo / "loop_b"
    a.symlink_to(b)
    b.symlink_to(a)

    ws_loop = resolve_workspace_context(repo_root=loop_repo, eidos_dir=a)
    assert ws_loop.is_symlink_or_escape is True
    assert ws_loop.containment_error and "loop" in ws_loop.containment_error.lower()

    with pytest.raises(ValueError, match="symlink"):
        validate_contained_path(a, root=loop_repo)

    # 2. Symlinked intermediate parent directory inside repo_root
    par_repo = tmp_path / "par_repo"
    par_repo.mkdir()
    outside = tmp_path / "ext_par"
    outside.mkdir()
    init_repository(outside)
    (par_repo / "link_sub").symlink_to(outside)

    ws_par = resolve_workspace_context(repo_root=par_repo, eidos_dir=par_repo / "link_sub" / "eidos")
    assert ws_par.is_symlink_or_escape is True
    assert ws_par.containment_error and "symbolic link" in ws_par.containment_error.lower()

    # 3. Direct eidos_dir without explicit repo_root when eidos_dir is a symlink or symlink loop
    ws_loop_ed = resolve_workspace_context(eidos_dir=a)
    assert ws_loop_ed.is_symlink_or_escape is True

    ws_sym_ed = resolve_workspace_context(eidos_dir=par_repo / "link_sub" / "eidos")
    assert ws_sym_ed.is_symlink_or_escape is True

    # 4. Default discovery from start_dir (no explicit eidos_dir or repo_root)
    clean_repo = tmp_path / "clean_default"
    clean_repo.mkdir()
    init_repository(clean_repo)
    ws_def = resolve_workspace_context(start_dir=clean_repo)
    assert ws_def.is_symlink_or_escape is False
    assert ws_def.resolved_repo_root == clean_repo.resolve()
    assert ws_def.resolved_eidos_dir == (clean_repo / "eidos").resolve()

    # 5. Passing repo root as eidos_dir resolves its child eidos/ cleanly
    ws_from_root = resolve_workspace_context(eidos_dir=clean_repo)
    assert ws_from_root.is_symlink_or_escape is False
    assert ws_from_root.resolved_eidos_dir == (clean_repo / "eidos").resolve()

    # 6. Escape via eidos_dir pointing outside explicit repo_root
    ext_specs = tmp_path / "other_specs"
    ext_specs.mkdir()
    init_repository(ext_specs)
    ws_escape = resolve_workspace_context(repo_root=clean_repo, eidos_dir=ext_specs / "eidos")
    assert ws_escape.is_symlink_or_escape is True
    assert ws_escape.containment_error and "outside repository root" in ws_escape.containment_error.lower()

    # 7. Relative paths with $PWD pointing to symlinked cwd
    real_cwd = tmp_path / "real_cwd"
    sym_cwd = tmp_path / "sym_cwd"
    real_cwd.mkdir()
    sym_cwd.symlink_to(real_cwd)
    init_repository(real_cwd)
    with monkeypatch.context() as mp:
        mp.chdir(real_cwd)
        mp.setenv("PWD", str(sym_cwd))
        assert find_symlink_ancestor(Path("eidos/eidos.yaml")) is None
        ws_rel = resolve_workspace_context(eidos_dir=Path("eidos"))
        assert ws_rel.is_symlink_or_escape is False
