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
    safe_rmtree,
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


_RAW_ATTR_MUTATORS: frozenset[str] = frozenset(
    {
        "write_text",
        "write_bytes",
        "mkdir",
        "makedirs",
        "unlink",
        "remove",
        "removedirs",
        "rename",
        "renames",
        "rmtree",
        "touch",
        "copy",
        "copy2",
        "copyfile",
        "copytree",
        "move",
    }
)
_RAW_OS_SHUTIL_BARE: frozenset[str] = frozenset(
    {
        "mkdir",
        "makedirs",
        "unlink",
        "remove",
        "removedirs",
        "rename",
        "renames",
        "rmtree",
        "copy",
        "copy2",
        "copyfile",
        "copytree",
        "move",
    }
)
_GUARDED_STDLIB_MODULES: frozenset[str] = frozenset({"os", "shutil", "io", "codecs", "builtins"})
_OS_SHUTIL_MODULES: frozenset[str] = frozenset({"os", "shutil"})
_OPEN_MODULES: frozenset[str] = frozenset({"io", "codecs", "builtins"})


def _scan_source_for_raw_fs_violations(source: str, rel: str) -> list[str]:
    """Scan Python source AST for raw filesystem write/remove/rename/rmtree mutations and aliases."""
    tree = ast.parse(source, filename=rel)
    violations: list[str] = []

    os_shutil_aliases: set[str] = set(_OS_SHUTIL_MODULES)
    open_mod_aliases: set[str] = set(_OPEN_MODULES)
    imported_bare_mutators: set[str] = set()
    imported_bare_open: set[str] = {"open"}

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                local = alias.asname or alias.name
                if alias.name in _OS_SHUTIL_MODULES:
                    os_shutil_aliases.add(local)
                if alias.name in _OPEN_MODULES:
                    open_mod_aliases.add(local)
        elif isinstance(node, ast.ImportFrom) and node.module in _GUARDED_STDLIB_MODULES:
            for alias in node.names:
                if alias.name == "*":
                    violations.append(f"{rel}:{node.lineno} uses wildcard import from {node.module}")
                    continue
                local = alias.asname or alias.name
                if node.module in _OS_SHUTIL_MODULES and alias.name in _RAW_OS_SHUTIL_BARE:
                    imported_bare_mutators.add(local)
                elif node.module in _OPEN_MODULES and alias.name == "open":
                    imported_bare_open.add(local)

    # Track simple variable aliases to banned os/shutil mutators or open (e.g. rm = shutil.rmtree).
    var_mutator_aliases: set[str] = set()
    var_open_aliases: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            rhs = node.value
            is_mut_rhs = (
                isinstance(rhs, ast.Attribute)
                and isinstance(rhs.value, ast.Name)
                and rhs.value.id in os_shutil_aliases
                and rhs.attr in _RAW_OS_SHUTIL_BARE
            ) or (isinstance(rhs, ast.Name) and rhs.id in imported_bare_mutators)
            is_open_rhs = (
                isinstance(rhs, ast.Attribute)
                and isinstance(rhs.value, ast.Name)
                and rhs.value.id in open_mod_aliases
                and rhs.attr == "open"
            ) or (isinstance(rhs, ast.Name) and rhs.id in imported_bare_open and rhs.id not in imported_bare_mutators)
            if is_mut_rhs or is_open_rhs:
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name):
                        if is_mut_rhs:
                            var_mutator_aliases.add(tgt.id)
                        else:
                            var_open_aliases.add(tgt.id)

    all_bare_mutators = imported_bare_mutators | var_mutator_aliases
    all_bare_open = (imported_bare_open | var_open_aliases) - all_bare_mutators

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        # Catch dynamic getattr(shutil, "rmtree")(...) / getattr(os, "remove")(...)
        if (
            isinstance(fn, ast.Name)
            and fn.id == "getattr"
            and len(node.args) >= 2
            and isinstance(node.args[0], ast.Name)
            and node.args[0].id in os_shutil_aliases
            and isinstance(node.args[1], ast.Constant)
            and isinstance(node.args[1].value, str)
            and node.args[1].value in _RAW_OS_SHUTIL_BARE
        ):
            violations.append(f"{rel}:{node.lineno} dynamically resolves raw {node.args[0].id}.{node.args[1].value}")
            continue
        if isinstance(fn, ast.Attribute) and fn.attr in _RAW_ATTR_MUTATORS:
            # Ignore benign dict/set/list .copy() and .remove() calls unless target is os/shutil alias
            if fn.attr in ("copy", "remove") and not (
                isinstance(fn.value, ast.Name) and fn.value.id in os_shutil_aliases
            ):
                continue
            violations.append(f"{rel}:{node.lineno} calls raw .{fn.attr}()")
        elif isinstance(fn, ast.Name) and fn.id in all_bare_mutators:
            violations.append(f"{rel}:{node.lineno} calls raw {fn.id}()")
        elif isinstance(fn, ast.Name) and fn.id in all_bare_open:
            mode_arg: ast.expr | None = node.args[1] if len(node.args) >= 2 else None
            for kw in node.keywords:
                if kw.arg == "mode":
                    mode_arg = kw.value
            if mode_arg is not None and _is_write_open_mode(mode_arg):
                violations.append(f"{rel}:{node.lineno} calls raw open(..., mode={ast.unparse(mode_arg)})")
        elif isinstance(fn, ast.Attribute) and fn.attr == "open":
            is_module_open = isinstance(fn.value, ast.Name) and fn.value.id in open_mod_aliases
            pos_idx = 1 if is_module_open else 0
            mode_arg = node.args[pos_idx] if len(node.args) > pos_idx else None
            for kw in node.keywords:
                if kw.arg == "mode":
                    mode_arg = kw.value
            if mode_arg is not None and _is_write_open_mode(mode_arg):
                violations.append(f"{rel}:{node.lineno} calls raw .{fn.attr}(..., mode={ast.unparse(mode_arg)})")
    return violations


def test_inv_safe_fs_atomic_write_guardrail() -> None:
    """INV-SAFE-FS-ATOMIC-WRITE-GUARDRAIL: Every writer under src/eidos/ outside safe_fs and the 8-module allowlist must use safe_fs."""
    violations: list[str] = []

    for py_path in sorted(SRC_EIDOS_ROOT.rglob("*.py")):
        rel = py_path.relative_to(REPO_ROOT).as_posix()
        if rel in SAFE_FS_ALLOWLIST:
            continue
        source = py_path.read_text(encoding="utf-8")
        violations.extend(_scan_source_for_raw_fs_violations(source, rel))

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
    for name in (
        "atomic_write_bytes",
        "safe_mkdir",
        "safe_rmtree",
        "safe_write_bytes",
        "safe_write_text",
        "safe_unlink",
    ):
        assert getattr(workspace_project, name) is getattr(workspace_safe_fs, name)
    assert workspace_project.normalize_repo_rel_path is workspace_project_paths.normalize_repo_rel_path


SQLITE_CONNECT_ALLOWLIST: frozenset[str] = frozenset({"src/eidos/core/index/graph/storage.py"})
_SQLITE_MODULES: frozenset[str] = frozenset({"sqlite3", "sqlite3.dbapi2"})
_SQLITE_OPEN_ATTRS: frozenset[str] = frozenset({"connect", "Connection"})


def _is_sqlite_module_expr(node: ast.expr, sqlite_mod_aliases: set[str]) -> bool:
    if isinstance(node, ast.Name):
        return node.id in sqlite_mod_aliases
    return bool(
        isinstance(node, ast.Attribute)
        and node.attr == "dbapi2"
        and isinstance(node.value, ast.Name)
        and node.value.id in sqlite_mod_aliases
    )


def _scan_source_for_raw_sqlite_connect(source: str, rel: str) -> list[str]:
    """Scan Python source AST for direct sqlite3.connect / sqlite3.Connection opens and aliases."""
    tree = ast.parse(source, filename=rel)
    violations: list[str] = []

    sqlite_mod_aliases: set[str] = set()
    imported_open_funcs: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in _SQLITE_MODULES:
                    sqlite_mod_aliases.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module in _SQLITE_MODULES:
            for alias in node.names:
                if alias.name == "*":
                    violations.append(f"{rel}:{node.lineno} uses wildcard import from {node.module}")
                    continue
                local = alias.asname or alias.name
                if alias.name in _SQLITE_OPEN_ATTRS:
                    imported_open_funcs.add(local)
                elif node.module == "sqlite3" and alias.name == "dbapi2":
                    sqlite_mod_aliases.add(local)

    var_open_aliases: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            rhs = node.value
            is_open_rhs = (
                isinstance(rhs, ast.Attribute)
                and rhs.attr in _SQLITE_OPEN_ATTRS
                and _is_sqlite_module_expr(rhs.value, sqlite_mod_aliases)
            ) or (isinstance(rhs, ast.Name) and rhs.id in imported_open_funcs)
            if is_open_rhs:
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name):
                        var_open_aliases.add(tgt.id)

    all_bare_open_funcs = imported_open_funcs | var_open_aliases

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        if (
            isinstance(fn, ast.Name)
            and fn.id == "getattr"
            and len(node.args) >= 2
            and _is_sqlite_module_expr(node.args[0], sqlite_mod_aliases)
            and isinstance(node.args[1], ast.Constant)
            and isinstance(node.args[1].value, str)
            and node.args[1].value in _SQLITE_OPEN_ATTRS
        ):
            violations.append(f"{rel}:{node.lineno} dynamically resolves sqlite3.{node.args[1].value}")
            continue
        if (
            isinstance(fn, ast.Attribute)
            and fn.attr in _SQLITE_OPEN_ATTRS
            and _is_sqlite_module_expr(fn.value, sqlite_mod_aliases)
        ):
            violations.append(f"{rel}:{node.lineno} calls raw {ast.unparse(fn)}()")
        elif isinstance(fn, ast.Name) and fn.id in all_bare_open_funcs:
            violations.append(f"{rel}:{node.lineno} calls raw sqlite3 {fn.id}()")

    return violations


def test_inv_sqlite_connect_chokepoint_guardrail() -> None:
    """INV-SQLITE-CONNECT-CHOKEPOINT: Only src/eidos/core/index/graph/storage.py may invoke sqlite3.connect(...)."""
    violations: list[str] = []
    scanned_count = 0

    for py_path in sorted(SRC_EIDOS_ROOT.rglob("*.py")):
        rel = py_path.relative_to(REPO_ROOT).as_posix()
        scanned_count += 1
        if rel in SQLITE_CONNECT_ALLOWLIST:
            continue
        source = py_path.read_text(encoding="utf-8")
        violations.extend(_scan_source_for_raw_sqlite_connect(source, rel))

    assert scanned_count > 50, "Expected to scan all src/eidos Python modules"
    assert not violations, "Direct sqlite3.connect() calls found outside storage.py chokepoint:\n" + "\n".join(
        violations
    )

    # Confirm the scanner catches direct, aliased, from-import, wildcard, dbapi2, getattr, and Connection() opens.
    for bad_snippet in (
        "import sqlite3\nsqlite3.connect('a.db')\n",
        "import sqlite3 as sq\nsq.connect('a.db')\n",
        "import sqlite3.dbapi2 as db\ndb.connect('a.db')\n",
        "import sqlite3\nsqlite3.dbapi2.connect('a.db')\n",
        "from sqlite3 import connect\nconnect('a.db')\n",
        "from sqlite3 import connect as open_db\nopen_db('a.db')\n",
        "from sqlite3.dbapi2 import connect as db_connect\ndb_connect('a.db')\n",
        "from sqlite3 import *\nconnect('a.db')\n",
        "import sqlite3 as sq\nfn = sq.connect\nfn('a.db')\n",
        "from sqlite3 import connect as c\nfn = c\nfn('a.db')\n",
        "import sqlite3\ngetattr(sqlite3, 'connect')('a.db')\n",
        "import sqlite3\nsqlite3.Connection('a.db')\n",
        "from sqlite3 import dbapi2\ndbapi2.connect('a.db')\n",
    ):
        assert _scan_source_for_raw_sqlite_connect(bad_snippet, "bad.py"), (
            f"SQLite chokepoint guardrail missed: {bad_snippet!r}"
        )

    # Benign annotations, isinstance checks, sqlite3.Error/Row, and unrelated .connect() calls remain permitted.
    for ok_snippet in (
        "import sqlite3\ndef check(conn: sqlite3.Connection) -> bool:\n    return isinstance(conn, sqlite3.Connection)\n",
        "import sqlite3\nERR = sqlite3.OperationalError\n",
        "client.connect('https://example.com')\n",
    ):
        assert _scan_source_for_raw_sqlite_connect(ok_snippet, "ok.py") == []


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

    # Stage 2 regression (Finding 4): reject trailing '..' before creating stray dirs, and handle contained '..' consistently
    with pytest.raises(ValueError, match="Invalid output file path"):
        safe_write_bytes(root / "stray_a" / "stray_b" / "..", b"x", root=root)
    assert not (root / "stray_a").exists()
    with pytest.raises(ValueError, match="invalid path"):
        safe_unlink(root / "stray_a" / "..", root=root)

    dotdot_file = root / "missing_sub" / ".." / "contained.txt"
    safe_write_text(dotdot_file, "ok-dotdot", root=root)
    assert (root / "contained.txt").read_text(encoding="utf-8") == "ok-dotdot"
    assert not (root / "missing_sub").exists()
    assert safe_unlink(dotdot_file, root=root, missing_ok=False) is True
    assert not (root / "contained.txt").exists()


def test_normalize_repo_rel_path_stage2_regressions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Stage 2 regressions: Windows drive/UNC/backslash-rooted on POSIX, symlink-chain escape-reenter, idempotent ././.., and audit.py containment."""
    repo = tmp_path / "repo_s2"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.chdir(repo)

    # Finding 1 (P0): Windows drive, drive-relative, UNC, and backslash-rooted paths must escape on POSIX even when CWD is inside repo
    if os.name != "nt":
        for hostile in (
            r"C:\Users\evil\secret.py",
            "C:/Users/evil/secret.py",
            "C:src/app.py",
            r"\\server\share\secret.py",
            r"\etc\passwd",
        ):
            norm_h, esc_h = normalize_repo_rel_path(hostile, repo_root=repo, reject_escaping_symlinks=True)
            assert esc_h is True, f"Expected escaped=True for {hostile!r}, got ({norm_h!r}, {esc_h})"
            assert "\\" not in norm_h

    # Finding 3b: Repeated './' before '..' must be strictly idempotent
    norm1, esc1 = normalize_repo_rel_path("././../outside.py")
    norm2, esc2 = normalize_repo_rel_path(norm1)
    assert (norm1, esc1) == ("../outside.py", True)
    assert (norm2, esc2) == (norm1, esc1)

    if os.name != "nt":
        # Finding 2 (P1): Absolute path with symlink escape-and-reenter WITHOUT '..' must be rejected
        outside = tmp_path / "ext_s2"
        outside.mkdir()
        (repo / "esc").symlink_to(outside)
        (outside / "back").symlink_to(repo / "src" / "app.py")
        _, esc_chain = normalize_repo_rel_path(repo / "esc" / "back", repo_root=repo, reject_escaping_symlinks=True)
        assert esc_chain is True

        # Finding 3a (P1): audit.py must not collapse '..' before _resolve_contained_non_symlink_file
        from eidos.core.lifecycle.audit import AuditEngine
        from eidos.core.spec.models import SpecDocument

        eidos_dir = repo / "eidos"
        (eidos_dir / "architecture" / "components").mkdir(parents=True)
        (eidos_dir / "sub").mkdir(parents=True)
        comp = eidos_dir / "architecture" / "components" / "foo.md"
        comp.write_text(
            "---\ntype: architecture/component\nid: CMP-FOO\ntitle: Foo\nstatus: active\n---\n# Foo\n",
            encoding="utf-8",
        )
        (eidos_dir / "sym_dir").symlink_to(outside)
        auditor = AuditEngine(repo_root=repo, eidos_dir=eidos_dir)
        # Positive control: legitimate relative target resolves CMP-FOO
        valid_doc = SpecDocument(
            file_path=eidos_dir / "deltas" / "dlt-valid.md",
            doc_type="delta/mutation",
            doc_id="DLT-VALID",
            frontmatter={
                "type": "delta/mutation",
                "id": "DLT-VALID",
                "mutations": [{"operation": "remove", "target": "eidos/architecture/components/foo.md"}],
            },
            body="",
        )
        ok_ids, ok_tokens, _ = auditor._extract_targets_and_tokens(valid_doc)
        assert "CMP-FOO" in ok_ids
        assert "architecture/components/foo.md" in ok_tokens

        for bad_target in (
            "eidos/sym_dir/../architecture/components/foo.md",
            "sub/../../eidos/architecture/components/foo.md",
            f"eidos/sub/../../../{repo.name}/eidos/architecture/components/foo.md",
            "././../secret.md",
        ):
            doc = SpecDocument(
                file_path=eidos_dir / "deltas" / "dlt-test.md",
                doc_type="delta/mutation",
                doc_id="DLT-TEST",
                frontmatter={
                    "type": "delta/mutation",
                    "id": "DLT-TEST",
                    "mutations": [{"operation": "remove", "target": bad_target}],
                },
                body="",
            )
            ids, tokens, _meta = auditor._extract_targets_and_tokens(doc)
            assert "CMP-FOO" not in ids, f"Bypass via {bad_target!r}: ids={ids}"
            assert "architecture/components/foo.md" not in tokens, f"Token bypass via {bad_target!r}: tokens={tokens}"
            assert not any("secret.md" in t for t in tokens), f"Escaped token leaked: {tokens}"

        # Also verify validate_contained_path rejects post-entry '..' escape-and-reenter even after an earlier '..'
        from eidos.core.workspace.workspace_context import validate_contained_path

        assert (
            validate_contained_path(
                tmp_path / "other" / ".." / repo.name / "src",
                root=repo,
                require_contained=True,
            )
            == (repo / "src").resolve()
        )
        with pytest.raises(ValueError, match="escapes repository root"):
            validate_contained_path(
                tmp_path / "other" / ".." / repo.name / "src" / ".." / ".." / repo.name / "src",
                root=repo,
                require_contained=True,
            )


def test_safe_rmtree_containment_symlinks_junctions_and_readonly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify safe_rmtree containment, nested symlink/junction non-traversal, read-only cleanup, and error_cls semantics."""
    import stat

    root = tmp_path / "ws"
    root.mkdir()

    # 1. Normal nested tree removal
    tree = root / "pkg" / "nested"
    (tree / "sub" / "leaf").mkdir(parents=True)
    (tree / "a.txt").write_text("a", encoding="utf-8")
    (tree / "sub" / "leaf" / "b.txt").write_text("b", encoding="utf-8")
    assert safe_rmtree(tree, root=root) is True
    assert not tree.exists()
    assert (root / "pkg").is_dir()

    # 2. missing_ok=True vs missing_ok=False
    assert safe_rmtree(root / "does_not_exist", root=root, missing_ok=True) is False
    with pytest.raises(FileNotFoundError):
        safe_rmtree(root / "does_not_exist", root=root, missing_ok=False)

    # 3. Reject invalid leaves, root self-delete, escaping paths, and non-directories
    for invalid in (Path(""), Path("."), root / "sub" / ".."):
        with pytest.raises(ValueError, match="invalid directory path"):
            safe_rmtree(invalid, root=root)
    with pytest.raises(ValueError, match="containment root"):
        safe_rmtree(root, root=root)
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    outside_secret = outside_dir / "keep.txt"
    outside_secret.write_text("precious", encoding="utf-8")
    with pytest.raises(ValueError, match="escapes"):
        safe_rmtree(outside_dir, root=root)
    assert outside_secret.read_text(encoding="utf-8") == "precious"

    regular_file = root / "not_a_dir.txt"
    regular_file.write_text("file", encoding="utf-8")
    with pytest.raises(FileExistsError, match="not a directory"):
        safe_rmtree(regular_file, root=root, error_cls=FileExistsError)
    assert regular_file.is_file()

    # 4. Read-only files and read-only directories inside root are cleaned up cleanly (both fd and fallback paths)
    for use_fd in (True, False):
        ro_tree = root / f"ro_tree_{int(use_fd)}"
        ro_sub = ro_tree / "locked_sub"
        ro_sub.mkdir(parents=True)
        ro_file = ro_sub / "readonly.txt"
        ro_file.write_text("locked", encoding="utf-8")
        os.chmod(ro_file, stat.S_IRUSR)
        if os.name != "nt":
            os.chmod(ro_sub, stat.S_IRUSR | stat.S_IXUSR)
            os.chmod(ro_tree, stat.S_IRUSR | stat.S_IXUSR)
        monkeypatch.setattr(workspace_safe_fs, "_SUPPORTS_SAFE_FD", use_fd and workspace_safe_fs._SUPPORTS_SAFE_FD)
        try:
            assert safe_rmtree(ro_tree, root=root) is True
        finally:
            monkeypatch.undo()
        assert not ro_tree.exists()

    # 5. Symlink target, symlink ancestor, and nested symlink non-traversal
    if os.name != "nt":
        sym_target = root / "sym_target"
        sym_target.symlink_to(outside_dir)
        with pytest.raises(FileExistsError, match="symlink"):
            safe_rmtree(sym_target, root=root, error_cls=FileExistsError)
        with pytest.raises(ValueError, match="symlink"):
            safe_rmtree(sym_target / "inner", root=root)
        assert outside_secret.read_text(encoding="utf-8") == "precious"

        # Nested symlink inside a real directory is unlinked WITHOUT recursing into outside_dir!
        parent_tree = root / "real_parent"
        (parent_tree / "inner").mkdir(parents=True)
        (parent_tree / "inner" / "link_out").symlink_to(outside_dir)
        (parent_tree / "inner" / "link_file").symlink_to(outside_secret)
        (parent_tree / "inner" / "dangling").symlink_to(tmp_path / "nowhere")
        assert safe_rmtree(parent_tree, root=root) is True
        assert not parent_tree.exists()
        assert outside_dir.is_dir()
        assert outside_secret.read_text(encoding="utf-8") == "precious"

    # 6. Simulated Windows NTFS directory junction handling (both target rejection and nested non-traversal)
    junc_parent = root / "junc_parent"
    junc_sub = junc_parent / "fake_junc"
    junc_sub.mkdir(parents=True)
    (junc_sub / "should_not_be_deleted.txt").write_text("target", encoding="utf-8")

    # 6a. Target or ancestor junction rejected
    monkeypatch.setattr(os.path, "isjunction", lambda p: Path(p) == junc_sub, raising=False)
    with pytest.raises(ValueError, match="junction"):
        safe_rmtree(junc_sub, root=root)
    with pytest.raises(ValueError, match="junction"):
        safe_rmtree(junc_sub / "child", root=root)
    monkeypatch.undo()

    # 6b. Nested junction entry removed via os.rmdir without descending into it (simulates Windows NTFS junction)
    nested_junc_dir = root / "nested_junc_root"
    empty_junc = nested_junc_dir / "junc_leaf"
    empty_junc.mkdir(parents=True)
    rmdir_calls: list[Path] = []
    real_rmdir = os.rmdir

    def spy_rmdir(p: Path | str) -> None:
        rmdir_calls.append(Path(p))
        real_rmdir(p)

    monkeypatch.setattr(workspace_safe_fs, "_SUPPORTS_SAFE_FD", False)
    monkeypatch.setattr(
        workspace_safe_fs,
        "_is_junction_entry",
        lambda entry: Path(entry.path) == empty_junc,
    )
    monkeypatch.setattr(os, "rmdir", spy_rmdir)
    assert safe_rmtree(nested_junc_dir, root=root) is True
    monkeypatch.undo()
    assert not nested_junc_dir.exists()
    assert empty_junc in rmdir_calls

    # 6c. Python 3.11 IO_REPARSE_TAG_MOUNT_POINT fallback path on _is_junction_path / _is_junction_entry
    fake_tag = 0xA0000003
    monkeypatch.setattr(os.path, "isjunction", None, raising=False)
    monkeypatch.setattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", fake_tag, raising=False)

    class _FakeStat:
        st_reparse_tag = fake_tag

    class _FakeEntry:
        path = str(junc_sub)

        def stat(self, *, follow_symlinks: bool = False) -> _FakeStat:
            assert follow_symlinks is False
            return _FakeStat()

    monkeypatch.setattr(os, "lstat", lambda _p: _FakeStat())
    assert workspace_safe_fs._is_junction_path(junc_sub) is True
    assert workspace_safe_fs._is_junction_entry(_FakeEntry()) is True  # type: ignore[arg-type]
    monkeypatch.undo()

    # 7. Cover remaining safe_rmtree PermissionError / TOCTOU / junction-entry retry paths
    class _FakeJuncEntry:
        def is_junction(self) -> bool:
            return True

    assert workspace_safe_fs._is_junction_entry(_FakeJuncEntry()) is True  # type: ignore[arg-type]
    workspace_safe_fs._make_writable_contained(root / "nonexistent_perm")
    if os.name != "nt":
        # Non-traversable 0o000 directory triggers scandir PermissionError retry
        no_perm_dir = root / "no_perm_dir"
        no_perm_dir.mkdir()
        (no_perm_dir / "inner.txt").write_text("hi", encoding="utf-8")
        sym_in_ro = no_perm_dir / "sym_inside"
        sym_in_ro.symlink_to(outside_secret)
        os.chmod(no_perm_dir, 0o000)
        try:
            assert safe_rmtree(no_perm_dir, root=root) is True
        finally:
            if no_perm_dir.exists():
                os.chmod(no_perm_dir, 0o700)
        assert not no_perm_dir.exists()
        assert outside_secret.read_text(encoding="utf-8") == "precious"

        # _make_writable_contained skips symlinks without following them
        sym_ro = root / "sym_ro_skip"
        sym_ro.symlink_to(outside_secret)
        workspace_safe_fs._make_writable_contained(sym_ro)
        sym_ro.unlink()

        # Direct _remove_contained_tree TOCTOU guards: vanished, symlink, non-dir
        workspace_safe_fs._remove_contained_tree(root / "vanished", res_root=root.resolve(), error_cls=ValueError)
        with pytest.raises(ValueError, match="not a directory"):
            workspace_safe_fs._remove_contained_tree(regular_file, res_root=root.resolve(), error_cls=ValueError)
        sym_toctou = root / "sym_toctou"
        sym_toctou.symlink_to(outside_dir)
        with pytest.raises(ValueError, match="symlink or junction"):
            workspace_safe_fs._remove_contained_tree(sym_toctou, res_root=root.resolve(), error_cls=ValueError)
        sym_toctou.unlink()

        # Simulated PermissionError on scandir, nested symlink unlink, IsADirectoryError fallback, regular file unlink, junction rmdir, and dir rmdir
        perm_tree = root / "perm_retry_tree"
        perm_tree.mkdir()
        file_retry = perm_tree / "file_retry.txt"
        file_retry.write_text("retry", encoding="utf-8")
        link_retry = perm_tree / "link_retry"
        link_retry.symlink_to(outside_dir)
        link_isdir = perm_tree / "link_isdir"
        link_isdir.symlink_to(outside_dir)
        junc_retry = perm_tree / "junc_retry"
        junc_retry.mkdir()

        scandir_attempts: dict[Path, int] = {}
        real_scandir = os.scandir

        def flaky_scandir(p: Path | str) -> object:
            pp = Path(p)
            scandir_attempts[pp] = scandir_attempts.get(pp, 0) + 1
            if pp == perm_tree and scandir_attempts[pp] == 1:
                raise PermissionError("simulated scandir EACCES")
            return real_scandir(p)

        unlink_attempts: dict[Path, int] = {}
        real_unlink = os.unlink

        def flaky_unlink(p: Path | str) -> None:
            pp = Path(p)
            unlink_attempts[pp] = unlink_attempts.get(pp, 0) + 1
            if pp == link_isdir:
                raise IsADirectoryError("simulated Windows dir-symlink unlink")
            if pp in (link_retry, file_retry) and unlink_attempts[pp] == 1:
                raise PermissionError("simulated unlink EACCES")
            real_unlink(p)

        rmdir_attempts: dict[Path, int] = {}
        real_rmdir2 = os.rmdir

        def flaky_rmdir(p: Path | str) -> None:
            pp = Path(p)
            rmdir_attempts[pp] = rmdir_attempts.get(pp, 0) + 1
            if pp == link_isdir:
                real_unlink(p)
                return
            if pp in (junc_retry, perm_tree) and rmdir_attempts[pp] == 1:
                raise PermissionError("simulated rmdir EACCES")
            real_rmdir2(p)

        monkeypatch.setattr(os, "scandir", flaky_scandir)
        monkeypatch.setattr(os, "unlink", flaky_unlink)
        monkeypatch.setattr(os, "rmdir", flaky_rmdir)
        monkeypatch.setattr(workspace_safe_fs, "_SUPPORTS_SAFE_FD", False)
        monkeypatch.setattr(workspace_safe_fs, "_is_junction_entry", lambda e: Path(e.path) == junc_retry)
        assert safe_rmtree(perm_tree, root=root) is True
        monkeypatch.undo()
        assert not perm_tree.exists()
        assert scandir_attempts.get(perm_tree, 0) >= 2
        assert unlink_attempts.get(link_retry, 0) >= 2
        assert unlink_attempts.get(file_retry, 0) >= 2
        assert rmdir_attempts.get(link_isdir, 0) == 1
        assert rmdir_attempts.get(junc_retry, 0) >= 2
        assert rmdir_attempts.get(perm_tree, 0) >= 2

    # 8. Stage 2 adversarial regressions:
    # 8a. Junctioned root itself, mount-prefixed junction path, and uncollapsed 'junc/../other' MUST be rejected
    monkeypatch.setattr(os.path, "isjunction", lambda p: Path(p) == root, raising=False)
    with pytest.raises(ValueError, match="junction"):
        safe_rmtree(root / "any_sub", root=root)
    monkeypatch.undo()

    junc_dotdot = root / "junc_dd"
    other_dir = root / "other_dd"
    junc_dotdot.mkdir()
    other_dir.mkdir()
    monkeypatch.setattr(os.path, "isjunction", lambda p: Path(p) == junc_dotdot, raising=False)
    with pytest.raises(ValueError, match="junction"):
        safe_rmtree(root / "junc_dd" / ".." / "other_dd", root=root)
    monkeypatch.undo()
    assert other_dir.is_dir()

    if os.name != "nt":
        real_mnt2 = tmp_path / "real_mnt_junc"
        (real_mnt2 / "ws" / "junc_real").mkdir(parents=True)
        link_mnt2 = tmp_path / "link_mnt_junc"
        link_mnt2.symlink_to(real_mnt2)
        monkeypatch.setattr(
            os.path,
            "isjunction",
            lambda p: Path(p) in (real_mnt2 / "ws" / "junc_real", link_mnt2 / "ws" / "junc_real"),
            raising=False,
        )
        with pytest.raises(ValueError, match="junction"):
            safe_rmtree(real_mnt2 / "ws" / "junc_real", root=link_mnt2 / "ws")
        with pytest.raises(ValueError, match="junction"):
            safe_rmtree(link_mnt2 / "ws" / "junc_real", root=real_mnt2 / "ws")
        monkeypatch.undo()

        # 8b. POSIX 0o400 (read-only, non-executable) directory containing subdirectory cleans up in BOTH fd and fallback paths
        for use_fd in (True, False):
            ro400 = root / f"ro400_{int(use_fd)}"
            (ro400 / "sub").mkdir(parents=True)
            (ro400 / "sub" / "f.txt").write_text("ok", encoding="utf-8")
            os.chmod(ro400, 0o400)
            monkeypatch.setattr(workspace_safe_fs, "_SUPPORTS_SAFE_FD", use_fd)
            try:
                assert safe_rmtree(ro400, root=root) is True
            finally:
                monkeypatch.undo()
                if ro400.exists():
                    os.chmod(ro400, 0o700)
            assert not ro400.exists()

        # 8c. Cross-device mount point rejection on both target and nested directory
        mnt_parent = root / "mnt_parent"
        mnt_child = mnt_parent / "vol"
        mnt_child.mkdir(parents=True)
        real_lstat = os.lstat

        def fake_cross_dev_lstat(p: Path | str, *, dir_fd: int | None = None) -> os.stat_result:
            st = real_lstat(p, dir_fd=dir_fd) if dir_fd is not None else real_lstat(p)
            if str(p).endswith("vol"):
                vals = list(st)
                vals[2] = st.st_dev + 999
                return os.stat_result(vals)
            return st

        for use_fd in (True, False):
            monkeypatch.setattr(workspace_safe_fs, "_SUPPORTS_SAFE_FD", use_fd)
            monkeypatch.setattr(os, "lstat", fake_cross_dev_lstat)
            with pytest.raises(ValueError, match="mount boundary"):
                safe_rmtree(mnt_parent, root=root)
            with pytest.raises(ValueError, match="mount boundary"):
                safe_rmtree(mnt_child, root=root)
            monkeypatch.undo()
        assert mnt_child.is_dir()

        # 8d. Guardrail AST scanner catches star imports, aliases, getattr, rmtree-as-open, builtins.open, removedirs/rename, while permitting io.open("r")
        for bad_snippet in (
            "from shutil import *\nrmtree(p)\n",
            "import shutil as sh\nrm = sh.rmtree\nrm(p)\n",
            "import shutil as sh\nsh.copy(a, b)\n",
            "import os as _os\n_os.remove(p)\n",
            "import shutil\ngetattr(shutil, 'rmtree')(p)\n",
            "from shutil import rmtree as open\nopen(p)\n",
            "import io as _io\n_io.open(p, 'w')\n",
            "from builtins import open as raw_open\nraw_open(p, 'w')\n",
            "import os\nos.removedirs(p)\n",
            "import os\nos.renames(a, b)\n",
            "p.rename(b)\n",
        ):
            assert _scan_source_for_raw_fs_violations(bad_snippet, "bad.py"), f"Guardrail missed: {bad_snippet!r}"
        assert _scan_source_for_raw_fs_violations("from io import open as io_open\nio_open(p, 'r')\n", "ok.py") == []

        # 8e. POSIX dir_fd TOCTOU (ELOOP, samestat mismatch, read-only parent fchmod retry, wrong st_dev)
        ro_parent = root / "ro_parent_fd"
        ro_child = ro_parent / "child"
        ro_child.mkdir(parents=True)
        (ro_child / "f.txt").write_text("x", encoding="utf-8")
        os.chmod(ro_parent, 0o500)
        try:
            assert safe_rmtree(ro_child, root=root) is True
        finally:
            if ro_parent.exists():
                os.chmod(ro_parent, 0o700)
        assert not ro_child.exists()

        p_fd = os.open(str(root), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            sym_swap = root / "sym_swap_eloop"
            sym_swap.symlink_to(outside_dir)
            real_sub = root / "real_sub_toctou"
            real_sub.mkdir()
            real_st = os.lstat(real_sub)
            with pytest.raises(ValueError, match="symbolic link"):
                workspace_safe_fs._open_contained_dir_fd(
                    sym_swap.name,
                    parent_fd=p_fd,
                    expected_st=real_st,
                    display_path=sym_swap,
                    error_cls=ValueError,
                )
            # Post-open samestat mismatch closes child_fd and raises ValueError
            other_sub = root / "other_sub_toctou"
            other_sub.mkdir()
            with pytest.raises(ValueError, match="changed concurrently"):
                workspace_safe_fs._open_contained_dir_fd(
                    other_sub.name,
                    parent_fd=p_fd,
                    expected_st=real_st,
                    display_path=other_sub,
                    error_cls=ValueError,
                )
            # PermissionError re-check samestat mismatch raises ValueError before chmod
            locked_sub = root / "locked_sub_toctou"
            locked_sub.mkdir()
            os.chmod(locked_sub, 0o000)
            try:
                with pytest.raises(ValueError, match="changed concurrently"):
                    workspace_safe_fs._open_contained_dir_fd(
                        locked_sub.name,
                        parent_fd=p_fd,
                        expected_st=real_st,
                        display_path=locked_sub,
                        error_cls=ValueError,
                    )
            finally:
                os.chmod(locked_sub, 0o700)
            # _remove_contained_tree_fd rejects wrong root_dev
            with pytest.raises(ValueError, match="not a contained directory"):
                workspace_safe_fs._remove_contained_tree_fd(
                    p_fd, root, root_dev=os.fstat(p_fd).st_dev + 777, error_cls=ValueError
                )
            sym_swap.unlink()
        finally:
            os.close(p_fd)
