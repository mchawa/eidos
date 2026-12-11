"""AST CI write guardrail and unit tests for safe_fs and normalize_repo_rel_path."""

from __future__ import annotations

import ast
import os
from pathlib import Path

import pytest

import eidos.core.workspace.project as workspace_project
import eidos.core.workspace.project_paths as workspace_project_paths
import eidos.core.workspace.safe_fs as workspace_safe_fs
from eidos.core.workspace.project_paths import normalize_repo_rel_path
from eidos.core.workspace.safe_fs import (
    atomic_write_bytes,
    safe_mkdir,
    safe_unlink,
    safe_write_bytes,
    safe_write_text,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_EIDOS_ROOT = REPO_ROOT / "src" / "eidos"

# Explicit 8-module cache/temp/build allowlist plus safe_fs.py itself.
SAFE_FS_ALLOWLIST: frozenset[str] = frozenset(
    {
        "src/eidos/core/workspace/safe_fs.py",
        # SQLite / index cache
        "src/eidos/core/index/graph/graph_index.py",
        "src/eidos/core/index/graph/storage.py",
        # Semantic model cache / lock / stderr log
        "src/eidos/core/index/semantic/model.py",
        "src/eidos/core/index/semantic/sync.py",
        # Ephemeral tempfile staging / Git snapshots
        "src/eidos/core/spec/mermaid_validator.py",
        "src/eidos/vcs/snapshot.py",
        "src/eidos/vcs/drift_stages.py",
        # Build-time asset compiler
        "src/eidos/portal/frontend/scripts/build_assets.py",
    }
)


def _is_write_open_mode(node: ast.expr) -> bool:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return any(ch in node.value for ch in ("w", "a", "x", "+"))
    return False


def test_inv_safe_fs_atomic_write_guardrail() -> None:
    """INV-SAFE-FS-ATOMIC-WRITE-GUARDRAIL: Every writer under src/eidos/ outside safe_fs and the 8-module allowlist must use safe_fs."""
    violations: list[str] = []

    for py_path in sorted(SRC_EIDOS_ROOT.rglob("*.py")):
        rel = py_path.relative_to(REPO_ROOT).as_posix()
        if rel in SAFE_FS_ALLOWLIST:
            continue
        source = py_path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=rel)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            if isinstance(fn, ast.Attribute) and fn.attr in ("write_text", "write_bytes", "mkdir", "unlink"):
                violations.append(f"{rel}:{node.lineno} calls raw .{fn.attr}()")
            elif (isinstance(fn, ast.Name) and fn.id == "open") or (
                isinstance(fn, ast.Attribute) and fn.attr == "open"
            ):
                mode_arg: ast.expr | None = node.args[1] if len(node.args) >= 2 else None
                for kw in node.keywords:
                    if kw.arg == "mode":
                        mode_arg = kw.value
                if mode_arg is not None and _is_write_open_mode(mode_arg):
                    violations.append(f"{rel}:{node.lineno} calls raw open(..., mode={ast.unparse(mode_arg)})")

    assert not violations, "Raw filesystem write violations outside safe_fs allowlist:\n" + "\n".join(violations)

    # safe_fs.py must stay strictly < 1,200 LOC and have zero eidos.vcs.* imports.
    safe_fs_src = (REPO_ROOT / "src" / "eidos" / "core" / "workspace" / "safe_fs.py").read_text(encoding="utf-8")
    assert len(safe_fs_src.splitlines()) < 1200
    safe_fs_tree = ast.parse(safe_fs_src)
    for node in ast.walk(safe_fs_tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("eidos.vcs"), f"Forbidden eidos.vcs import in safe_fs.py: {alias.name}"
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("eidos.vcs"), f"Forbidden eidos.vcs import in safe_fs.py: {node.module}"

    # Verify exact facade identity re-exports on eidos.core.workspace.project.
    for name in ("atomic_write_bytes", "safe_mkdir", "safe_write_bytes", "safe_write_text", "safe_unlink"):
        assert getattr(workspace_project, name) is getattr(workspace_safe_fs, name)
    assert workspace_project.normalize_repo_rel_path is workspace_project_paths.normalize_repo_rel_path


def test_safe_fs_primitives_containment_and_atomic_semantics(tmp_path: Path) -> None:
    """Verify safe_mkdir, safe_write_bytes, atomic_write_bytes, safe_write_text, and safe_unlink behavior."""
    root = tmp_path / "workspace"
    nested_dir = safe_mkdir(root / "a" / "b", root=root)
    assert nested_dir == (root / "a" / "b").resolve()
    assert nested_dir.is_dir()

    # safe_mkdir with root=None creates nested paths cleanly
    standalone = safe_mkdir(tmp_path / "standalone" / "sub")
    assert standalone.is_dir()

    # Existing regular file blocks safe_mkdir
    blocker = root / "blocker_file"
    safe_write_text(blocker, "hello", root=root)
    assert blocker.read_text(encoding="utf-8") == "hello"
    with pytest.raises(ValueError, match="not a directory"):
        safe_mkdir(blocker, root=root)
    with pytest.raises(ValueError, match="not a directory"):
        safe_mkdir(blocker / "child", root=root)
    with pytest.raises(ValueError, match="not a directory"):
        safe_mkdir(blocker / "child", root=blocker)

    # safe_write_bytes preserves mode on overwrite and rejects existing directory or root overwrite
    target_file = root / "a" / "b" / "data.bin"
    written = safe_write_bytes(target_file, b"v1", root=root)
    assert written == target_file.resolve()
    assert target_file.read_bytes() == b"v1"
    if os.name != "nt":
        os.chmod(target_file, 0o640)
        atomic_write_bytes(target_file, b"v2", root=root)
        assert target_file.read_bytes() == b"v2"
        assert (target_file.stat().st_mode & 0o777) == 0o640

    with pytest.raises(ValueError, match="is a directory"):
        safe_write_bytes(root / "a", b"nope", root=root)
    with pytest.raises(ValueError, match=r"cannot overwrite root|is a directory"):
        safe_write_bytes(root, b"nope", root=root)
    with pytest.raises(ValueError, match="escapes"):
        safe_write_text(tmp_path / "outside.txt", "escape", root=root)

    # safe_unlink handles missing files, directories, and regular files
    assert safe_unlink(root / "missing.txt", root=root, missing_ok=True) is False
    with pytest.raises(FileNotFoundError):
        safe_unlink(root / "missing.txt", root=root, missing_ok=False)
    with pytest.raises(ValueError, match="is a directory"):
        safe_unlink(root / "a", root=root)
    assert safe_unlink(target_file, root=root) is True
    assert not target_file.exists()

    # Symlink guards on POSIX
    if os.name != "nt":
        outside = tmp_path / "outside"
        outside.mkdir()
        secret = outside / "secret.txt"
        secret.write_text("original", encoding="utf-8")

        sym_dir = root / "sym_dir"
        sym_dir.symlink_to(outside)
        with pytest.raises(ValueError, match="symlink"):
            safe_mkdir(sym_dir, root=root)
        with pytest.raises(ValueError, match="symlink"):
            safe_mkdir(sym_dir / "nested", root=root)
        with pytest.raises(ValueError, match="symlink"):
            safe_write_text(sym_dir / "pwn.txt", "bad", root=root)

        sym_file = root / "sym_file.txt"
        sym_file.symlink_to(secret)
        with pytest.raises(ValueError, match="symlink"):
            safe_write_text(sym_file, "overwrite", root=root)
        with pytest.raises(ValueError, match="symlink"):
            safe_unlink(sym_file, root=root, allow_symlink=False)
        assert secret.read_text(encoding="utf-8") == "original"

        # allow_symlink=True unlinks the symlink itself without touching external target
        assert safe_unlink(sym_file, root=root, allow_symlink=True) is True
        assert not sym_file.is_symlink()
        assert secret.read_text(encoding="utf-8") == "original"
        assert safe_unlink(root / "no_such_link", root=root, allow_symlink=True, missing_ok=True) is False
        with pytest.raises(FileNotFoundError):
            safe_unlink(root / "no_such_link", root=root, allow_symlink=True, missing_ok=False)
        with pytest.raises(ValueError, match="is a directory"):
            safe_unlink(root / "a", root=root, allow_symlink=True)
        with pytest.raises(ValueError, match="invalid path"):
            safe_unlink(Path(".."), root=root, allow_symlink=True)

        # Benign mount parent symlink above root still allows safe_mkdir/safe_write_text inside root
        real_mount = tmp_path / "real_mount"
        (real_mount / "svc").mkdir(parents=True)
        mnt_link = tmp_path / "mnt_link"
        mnt_link.symlink_to(real_mount)
        mnt_root = mnt_link / "svc"
        safe_write_text(mnt_root / "sub" / "ok.txt", "mounted", root=mnt_root)
        assert (real_mount / "svc" / "sub" / "ok.txt").read_text(encoding="utf-8") == "mounted"


def test_normalize_repo_rel_path_canonical_cases(tmp_path: Path) -> None:
    """Verify canonical normalize_repo_rel_path across repeated slashes, dotdot, absolute paths, and symlink escapes."""
    repo = tmp_path / "repo"
    (repo / "src" / "core").mkdir(parents=True)
    (repo / "src" / "core" / "app.py").write_text("x = 1\n", encoding="utf-8")

    assert normalize_repo_rel_path("") == ("", False)
    assert normalize_repo_rel_path("src/\x00bad") == ("", True)
    assert normalize_repo_rel_path(".//src///core//app.py") == ("src/core/app.py", False)
    assert normalize_repo_rel_path(r".\src\core\..\core\app.py") == ("src/core/app.py", False)
    assert normalize_repo_rel_path("src/../../outside.py") == ("src/../../outside.py", True)
    assert normalize_repo_rel_path("/abs/without/root.py") == ("/abs/without/root.py", True)

    assert normalize_repo_rel_path(repo / "src" / "core" / "app.py", repo_root=repo) == ("src/core/app.py", False)
    assert normalize_repo_rel_path(repo, repo_root=repo) == ("", False)
    outside_file = tmp_path / "outside.py"
    outside_file.write_text("y = 2\n", encoding="utf-8")
    _, escaped_abs = normalize_repo_rel_path(outside_file, repo_root=repo)
    assert escaped_abs is True

    if os.name != "nt":
        outside_dir = tmp_path / "ext_dir"
        outside_dir.mkdir()
        (outside_dir / "leak.py").write_text("z = 3\n", encoding="utf-8")
        (repo / "escape_link").symlink_to(outside_dir)
        (repo / "internal_link").symlink_to(repo / "src" / "core")
        (repo / "loop_link").symlink_to(repo / "loop_link")

        # Escaping symlink rejected when reject_escaping_symlinks=True
        _, esc_sym = normalize_repo_rel_path("escape_link/leak.py", repo_root=repo, reject_escaping_symlinks=True)
        assert esc_sym is True

        # Escape-and-reenter traversal via symlink + '..' rejected for both relative and absolute paths
        reenter_rel = f"escape_link/../{repo.name}/src/core/app.py"
        _, esc_reenter_rel = normalize_repo_rel_path(reenter_rel, repo_root=repo, reject_escaping_symlinks=True)
        assert esc_reenter_rel is True
        _, esc_reenter_abs = normalize_repo_rel_path(
            repo / "escape_link" / ".." / repo.name / "src" / "core" / "app.py",
            repo_root=repo,
            reject_escaping_symlinks=True,
        )
        assert esc_reenter_abs is True

        # Internal in-repo symlink stays contained
        norm_int, esc_int = normalize_repo_rel_path(
            "internal_link/app.py", repo_root=repo, reject_escaping_symlinks=True
        )
        assert esc_int is False
        assert norm_int == "src/core/app.py"

        # Symlink loop rejected
        _, esc_loop = normalize_repo_rel_path("loop_link/x.py", repo_root=repo, reject_escaping_symlinks=True)
        assert esc_loop is True

        # Self-link inside repo followed by '..' escapes and re-enters repo -> MUST be rejected!
        (repo / "src" / "self_link").symlink_to(repo)
        _, esc_self_reenter = normalize_repo_rel_path(
            repo / "src" / "self_link" / ".." / repo.name / "src" / "core" / "app.py",
            repo_root=repo,
            reject_escaping_symlinks=True,
        )
        assert esc_self_reenter is True

        # reject_escaping_symlinks=False permits lexical normalization of symlinked absolute paths
        norm_lax, esc_lax = normalize_repo_rel_path(
            repo / "escape_link" / "leak.py",
            repo_root=repo,
            reject_escaping_symlinks=False,
        )
        assert esc_lax is False
        assert norm_lax == "escape_link/leak.py"
        norm_lax_root, esc_lax_root = normalize_repo_rel_path(
            repo,
            repo_root=repo,
            reject_escaping_symlinks=False,
        )
        assert (norm_lax_root, esc_lax_root) == ("", False)


def test_safe_fs_error_recovery_and_edge_cases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover safe_fs.py edge branches: root-overwrite rejection, temp collision retry, os.replace cleanup."""
    root = tmp_path / "safe_edge"
    root.mkdir()

    # Refusing to overwrite root directory itself
    with pytest.raises(ValueError, match=r"directory|root"):
        safe_write_bytes(root, b"bad", root=root)

    # Temp file collision retry + cleanup on os.replace failure
    target = root / "retry.txt"
    real_open = os.open
    open_calls = 0

    def flaky_open(path_str: str, flags: int, mode: int = 0o777) -> int:
        nonlocal open_calls
        open_calls += 1
        if open_calls == 1:
            raise FileExistsError("simulated temp collision")
        return real_open(path_str, flags, mode)

    monkeypatch.setattr(os, "open", flaky_open)
    safe_write_text(target, "recovered", root=root)
    assert open_calls >= 2
    assert target.read_text(encoding="utf-8") == "recovered"
    monkeypatch.undo()

    # If os.replace raises, temporary file must be cleaned up with no leftover .tmp files
    def fail_replace(src: Path | str, dst: Path | str) -> None:
        raise OSError("simulated replace failure")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(OSError, match="simulated replace failure"):
        safe_write_text(root / "fail_replace.txt", "never", root=root)
    monkeypatch.undo()
    assert list(root.glob("*.tmp")) == []

    # Writing via benign symlinked mount parent where target uses canonical path and root uses mount path
    if os.name != "nt":
        real_mnt = tmp_path / "real_mnt_r"
        (real_mnt / "svc").mkdir(parents=True)
        link_mnt = tmp_path / "link_mnt_r"
        link_mnt.symlink_to(real_mnt)
        safe_mkdir(real_mnt / "svc" / "nested_via_mount", root=link_mnt / "svc")
        assert (real_mnt / "svc" / "nested_via_mount").is_dir()
