"""Cross-platform regression tests for Windows-native edge cases (INV-WINDOWS-NATIVE-HARDENING).

Covers:
1. Every subprocess text=True invocation under src/eidos/ specifies explicit UTF-8 encoding.
2. Windows stdio UTF-8 reconfiguration and portal banner cp1252 ASCII fallback.
3. Windows read-only file atomic replace and unlink retries (safe_write_bytes, safe_unlink, init_config_file).
4. Windows NTFS directory junction containment across validate_contained_path, safe_mkdir, config, and directory walks.
5. Cross-drive os.path.relpath ValueError and absolute drive-anchored ref guards in archiver.py.
6. Windows directory symlink materialization (target_is_directory=True) and rmdir fallback in vcs/snapshot.py.
7. ONNX Runtime model session cache eviction before unlink/replace in semantic/model.py.
8. Drive-root prefix handling and case-insensitive path matching across workspace/index/CLI helpers.
9. Zero-inode (st_ino == 0) cycle detection fallback in context/globs.py.
"""

from __future__ import annotations

import ast
import io
import os
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from eidos.cli._shared import normalize_cli_repo_paths
from eidos.cli.main import _configure_windows_utf8_stdio
from eidos.core.index.context.globs import _expand_single_context_file_pattern
from eidos.core.index.semantic import model as semantic_model
from eidos.core.index.sync.spec_edges import _spec_index_rel_path
from eidos.core.lifecycle.archiver import _rewrite_adoc_path_ref
from eidos.core.workspace import config as ws_config
from eidos.core.workspace import project_git, safe_fs, workspace_context
from eidos.portal.server import _safe_portal_banner_prefix
from eidos.vcs import snapshot as vcs_snapshot

_SRC_ROOT = Path(__file__).resolve().parents[1] / "src" / "eidos"


def test_inv_windows_native_hardening_all_subprocess_text_calls_specify_utf8() -> None:
    """INV-WINDOWS-NATIVE-HARDENING: every text=True subprocess call under src/eidos/ specifies encoding='utf-8'."""
    violations: list[str] = []
    for py_file in sorted(_SRC_ROOT.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            if node.func.attr not in {"run", "check_output", "Popen"}:
                continue
            kw = {k.arg: k.value for k in node.keywords if k.arg}
            text_val = kw.get("text")
            if isinstance(text_val, ast.Constant) and text_val.value is True:
                enc_val = kw.get("encoding")
                if not (isinstance(enc_val, ast.Constant) and str(enc_val.value).lower() in {"utf-8", "utf8"}):
                    rel = py_file.relative_to(_SRC_ROOT.parent.parent).as_posix()
                    violations.append(f"{rel}:{node.lineno}")
    assert violations == [], f"subprocess text=True calls missing encoding='utf-8': {violations}"


def test_windows_utf8_stdio_reconfigure_and_portal_banner_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """INV-WINDOWS-NATIVE-HARDENING: CLI reconfigures cp1252 stdio on Windows and portal banner avoids cp1252 crash."""
    reconfigured: list[tuple[str, str | None, str | None]] = []

    class _FakeStream:
        def __init__(self, name: str, encoding: str) -> None:
            self._name = name
            self.encoding = encoding

        def reconfigure(self, *, encoding: str | None = None, errors: str | None = None) -> None:
            reconfigured.append((self._name, encoding, errors))
            if encoding:
                self.encoding = encoding

    fake_out = _FakeStream("stdout", "cp1252")
    fake_err = _FakeStream("stderr", "cp1252")
    monkeypatch.setattr("eidos.cli.main.sys.platform", "win32")
    monkeypatch.setattr("eidos.cli.main.sys.stdout", fake_out)
    monkeypatch.setattr("eidos.cli.main.sys.stderr", fake_err)

    _configure_windows_utf8_stdio()
    assert reconfigured == [
        ("stdout", "utf-8", "replace"),
        ("stderr", "utf-8", "replace"),
    ]

    # Portal banner falls back to ASCII when stream encoding cannot encode the lightning emoji.
    cp1252_buf = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    utf8_buf = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
    assert _safe_portal_banner_prefix(cp1252_buf) == "*"
    assert _safe_portal_banner_prefix(utf8_buf) == "⚡"


def test_windows_readonly_replace_and_unlink_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """INV-WINDOWS-NATIVE-HARDENING: safe_write_bytes, safe_unlink, and init_config_file handle Windows WinError 5 on read-only targets."""
    target = tmp_path / "readonly.txt"
    target.write_text("old", encoding="utf-8")

    # Simulate Windows PermissionError on first os.replace when target is read-only.
    real_replace = os.replace
    replace_calls = {"n": 0}
    made_writable: list[Path] = []

    def _flaky_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        replace_calls["n"] += 1
        if replace_calls["n"] == 1:
            raise PermissionError(5, "Access is denied")
        real_replace(src, dst)

    orig_make_writable = safe_fs._make_writable_contained

    def _spy_writable(p: Path) -> None:
        made_writable.append(p)
        orig_make_writable(p)

    monkeypatch.setattr(safe_fs.sys, "platform", "win32")
    monkeypatch.setattr(safe_fs.os, "replace", _flaky_replace)
    monkeypatch.setattr(safe_fs, "_make_writable_contained", _spy_writable)

    safe_fs.safe_write_text(target, "updated", root=tmp_path)
    assert target.read_text(encoding="utf-8") == "updated"
    assert replace_calls["n"] == 2
    assert target.resolve() in {p.resolve() for p in made_writable}

    # Simulate Windows PermissionError on first Path.unlink() for read-only target.
    real_unlink = Path.unlink
    unlink_calls = {"n": 0}

    def _flaky_unlink(self: Path, missing_ok: bool = False) -> None:
        unlink_calls["n"] += 1
        if unlink_calls["n"] == 1:
            raise PermissionError(5, "Access is denied")
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", _flaky_unlink)
    assert safe_fs.safe_unlink(target, root=tmp_path) is True
    assert not target.exists()
    assert unlink_calls["n"] == 2

    # Simulate Windows read-only overwrite in init_config_file(..., force=True).
    eidos_dir = tmp_path / "eidos"
    eidos_dir.mkdir()
    cfg_path = eidos_dir / "eidos.yaml"
    cfg_path.write_text("version: 1\n", encoding="utf-8")

    cfg_replace_calls = {"n": 0}

    def _flaky_cfg_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        cfg_replace_calls["n"] += 1
        if cfg_replace_calls["n"] == 1:
            raise PermissionError(5, "Access is denied")
        real_replace(src, dst)

    monkeypatch.setattr(ws_config.sys, "platform", "win32")
    monkeypatch.setattr(ws_config.os, "replace", _flaky_cfg_replace)
    written = ws_config.init_config_file(eidos_dir, force=True)
    assert written == cfg_path.resolve()
    assert cfg_replace_calls["n"] == 2


def test_windows_junction_rejected_by_containment_and_walks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """INV-WINDOWS-NATIVE-HARDENING: NTFS directory junctions fail closed in containment guards and recursive walks."""
    repo = tmp_path / "repo"
    repo.mkdir()
    junc_dir = repo / "linked_junction"
    junc_dir.mkdir()
    (junc_dir / "eidos").mkdir()
    (junc_dir / "eidos" / "system.adoc").write_text("---\ntype: tech/system\nid: SYS-J\n---\n", encoding="utf-8")
    (junc_dir / "escape.py").write_text("x = 1\n", encoding="utf-8")

    real_dir = repo / "real_pkg"
    real_dir.mkdir()
    (real_dir / "ok.py").write_text("y = 2\n", encoding="utf-8")

    junc_res = junc_dir.resolve()

    def _fake_isjunction(p: str | os.PathLike[str]) -> bool:
        try:
            return Path(p).resolve() == junc_res
        except OSError:
            return False

    monkeypatch.setattr(os.path, "isjunction", _fake_isjunction, raising=False)

    assert ws_config._is_junction_path(junc_dir) is True
    assert ws_config._is_symlink_or_junction(junc_dir) is True

    # validate_contained_path rejects paths targeting or traversing a junction.
    with pytest.raises(ValueError, match="symlink"):
        workspace_context.validate_contained_path(junc_dir / "child.txt", root=repo)

    # _find_symlink_parent_for_config and init_config_file reject junction parents.
    assert ws_config._find_symlink_parent_for_config(junc_dir / "eidos.yaml", repo_root=repo) == junc_dir
    with pytest.raises(FileExistsError, match="symbolic link"):
        ws_config.init_config_file(junc_dir)

    # safe_mkdir refuses to traverse a junction.
    with pytest.raises(ValueError, match="symlink"):
        safe_fs.safe_mkdir(junc_dir / "sub", root=repo)

    # discover_nested_subproject_roots and non-git get_tracked_files skip junctions.
    project_git._SUBPROJECT_ROOTS_CACHE.clear()
    assert project_git.discover_nested_subproject_roots(repo) == []
    tracked = project_git.get_tracked_files(repo)
    assert "real_pkg/ok.py" in tracked
    assert "linked_junction/escape.py" not in tracked


def test_archiver_guards_cross_drive_relpath_and_drive_anchored_refs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """INV-WINDOWS-NATIVE-HARDENING: archiver._rewrite_adoc_path_ref never crashes on cross-drive ValueError or drive paths."""
    repo = tmp_path / "repo"
    spec_root = repo / "eidos"
    deltas = spec_root / "deltas"
    archive = deltas / "archive"
    archive.mkdir(parents=True)
    src = deltas / "dlt.adoc"
    dst = archive / "dlt.adoc"

    # Drive-anchored Windows path is preserved untouched without calling relpath.
    assert (
        _rewrite_adoc_path_ref(
            "D:\\other\\doc.adoc",
            source_file=src,
            new_source_file=dst,
            moved_map={},
            spec_root=spec_root,
            repo_root=repo,
        )
        == "D:\\other\\doc.adoc"
    )

    # Simulated cross-drive ValueError from os.path.relpath returns original value safely.
    def _raise_cross_drive(_path: str | os.PathLike[str], _start: str | os.PathLike[str] | None = None) -> str:
        raise ValueError("path is on mount 'D:', start on mount 'C:'")

    monkeypatch.setattr("eidos.core.lifecycle.archiver.os.path.relpath", _raise_cross_drive)
    assert (
        _rewrite_adoc_path_ref(
            "../architecture/system.adoc",
            source_file=src,
            new_source_file=dst,
            moved_map={},
            spec_root=spec_root,
            repo_root=repo,
        )
        == "../architecture/system.adoc"
    )


def test_snapshot_windows_directory_symlink_and_rmdir_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """INV-WINDOWS-NATIVE-HARDENING: snapshot passes target_is_directory=True for dir symlinks on Windows and falls back to os.rmdir."""
    snap_root = tmp_path / "snap"
    target_dir = snap_root / "real_dir"
    target_dir.mkdir(parents=True)

    captured_calls: list[tuple[str, Path, dict[str, object]]] = []

    def _fake_symlink(src: str, dst: Path, **kwargs: object) -> None:
        captured_calls.append((src, dst, dict(kwargs)))

    fake_proc = SimpleNamespace(returncode=0, stdout=b"real_dir")
    monkeypatch.setattr(vcs_snapshot.sys, "platform", "win32")
    monkeypatch.setattr(vcs_snapshot.os, "symlink", _fake_symlink)
    monkeypatch.setattr(vcs_snapshot.subprocess, "run", lambda *a, **kw: fake_proc)

    dest = vcs_snapshot._materialize_snapshot_symlink(
        git_root=tmp_path,
        blob_sha="a" * 40,
        rel_path="dir_link",
        snap_res=snap_root.resolve(),
    )
    assert dest == snap_root.resolve() / "dir_link"
    assert len(captured_calls) == 1
    assert captured_calls[0][2].get("target_is_directory") is True

    # Verify _unlink_snapshot_symlink falls back to os.rmdir on Windows PermissionError.
    rmdir_targets: list[Path] = []

    def _raise_perm(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError(5, "Access is denied")

    monkeypatch.setattr(Path, "unlink", _raise_perm)
    monkeypatch.setattr(vcs_snapshot.os, "rmdir", lambda p: rmdir_targets.append(Path(p)))
    vcs_snapshot._unlink_snapshot_symlink(snap_root / "dir_link")
    assert rmdir_targets == [snap_root / "dir_link"]


def test_semantic_model_evicts_cache_before_unlink_and_replace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """INV-WINDOWS-NATIVE-HARDENING: semantic model setup evicts ONNX sessions BEFORE unlinking pruned graphs or replacing files."""
    eidos_dir = tmp_path / "eidos"
    model_dir = eidos_dir / ".cache" / "models" / "harrier"
    onnx_dir = model_dir / "onnx"
    onnx_dir.mkdir(parents=True)
    pruned = onnx_dir / "model_quantized.pruned.onnx"
    pruned.write_bytes(b"old-pruned")

    events: list[str] = []
    orig_evict = semantic_model._evict_model_session_cache
    orig_unlink_pruned = semantic_model._unlink_pruned_onnx_graphs
    orig_replace = Path.replace

    def _spy_evict(d: Path) -> int:
        events.append("evict")
        return orig_evict(d)

    def _spy_unlink_pruned(d: Path) -> int:
        events.append("unlink_pruned")
        return orig_unlink_pruned(d)

    def _spy_replace(self: Path, target: Path) -> Path:
        events.append(f"replace:{target.name}")
        return orig_replace(self, target)

    payload = b"onnx-bytes"

    class _FakeResp:
        def __init__(self) -> None:
            self.headers = {"Content-Length": str(len(payload))}
            self._buf = io.BytesIO(payload)

        def read(self, size: int = -1) -> bytes:
            return self._buf.read(size)

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    monkeypatch.setattr(semantic_model, "_evict_model_session_cache", _spy_evict)
    monkeypatch.setattr(semantic_model, "_unlink_pruned_onnx_graphs", _spy_unlink_pruned)
    monkeypatch.setattr(semantic_model, "_open_artifact_url", lambda req, timeout=60: _FakeResp())
    monkeypatch.setattr(semantic_model, "_METADATA_FILES", ())
    monkeypatch.setattr(semantic_model, "_VARIANT_FILES", {"quantized": ("onnx/model_quantized.onnx",)})
    monkeypatch.setattr(Path, "replace", _spy_replace)

    semantic_model.setup_semantic_model(
        eidos_dir,
        variant="quantized",
        force=True,
        expected_manifest={"onnx/model_quantized.onnx": (len(payload), "")},
        _resolve_model_dir_fn=lambda _d: model_dir,
    )

    # First eviction happens strictly BEFORE unlink_pruned, and another eviction happens BEFORE replace.
    assert "evict" in events and "unlink_pruned" in events and "replace:model_quantized.onnx" in events
    assert events.index("evict") < events.index("unlink_pruned")
    replace_idx = events.index("replace:model_quantized.onnx")
    assert events[replace_idx - 1] == "evict"


def test_windows_case_insensitive_prefixes_and_zero_inode_glob_walk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """INV-WINDOWS-NATIVE-HARDENING: normcase prefix matching works on mixed-case roots and st_ino==0 walks do not abort."""
    # 1. _spec_index_rel_path handles mixed-case paths when normcase folds case.
    root = tmp_path / "RepoRoot"
    spec_path = root / "eidos" / "system.adoc"
    with mock.patch("eidos.core.index.sync.spec_edges.os.path.normcase", side_effect=lambda s: str(s).lower()):
        rel = _spec_index_rel_path(str(spec_path).lower(), root)
        assert rel.lower() == "eidos/system.adoc"

    # 2. normalize_cli_repo_paths matches mixed-case subproject prefixes on simulated Windows.
    sub = tmp_path / "Services" / "Billing"
    (sub / "src").mkdir(parents=True)
    (sub / "src" / "a.py").write_text("pass\n", encoding="utf-8")
    (sub / "src" / "b.py").write_text("pass\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("eidos.cli._shared.sys.platform", "win32")
    normed = normalize_cli_repo_paths(["services/{billing,other}/src/*.py"], sub.resolve())
    assert "services/billing/src/*.py" in normed
    assert "services/{billing,other}/src/*.py" not in normed

    # 3. _expand_single_context_file_pattern succeeds when every directory reports st_ino == 0 (SMB/FAT32).
    pkg = tmp_path / "zero_ino_repo"
    (pkg / "src" / "nested").mkdir(parents=True)
    (pkg / "src" / "nested" / "mod.py").write_text("x = 1\n", encoding="utf-8")

    real_stat = Path.stat

    def _zero_ino_stat(self: Path, *, follow_symlinks: bool = True) -> os.stat_result:
        st = real_stat(self, follow_symlinks=follow_symlinks)
        return os.stat_result(
            (
                st.st_mode,
                0,  # st_ino == 0 on Windows SMB / FAT32
                st.st_dev,
                st.st_nlink,
                st.st_uid,
                st.st_gid,
                st.st_size,
                st.st_atime,
                st.st_mtime,
                st.st_ctime,
            )
        )

    class _EmptyConn:
        def execute(self, *_args: object, **_kwargs: object) -> SimpleNamespace:
            return SimpleNamespace(fetchall=lambda: [])

    monkeypatch.setattr(Path, "stat", _zero_ino_stat)
    expanded = _expand_single_context_file_pattern(pkg.resolve(), _EmptyConn(), "src/**/new_mod.py")
    assert "src/nested/new_mod.py" in expanded
