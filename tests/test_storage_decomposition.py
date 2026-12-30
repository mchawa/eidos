"""Architectural invariant, monkeypatch-parity, and coverage tests for decomposed GraphStorage modules."""

from __future__ import annotations

import ast
import contextlib
import errno
import os
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

import eidos.core.index.graph.storage as storage_mod
import eidos.core.index.graph.storage_caches as caches_mod
import eidos.core.index.graph.storage_conn as conn_mod
import eidos.core.index.graph.storage_locks as locks_mod
import eidos.core.index.graph.storage_schema as schema_mod

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_EIDOS_ROOT = REPO_ROOT / "src" / "eidos"

_STORAGE_MODULE_PATHS: dict[str, Path] = {
    "eidos.core.index.graph.storage_locks": REPO_ROOT / "src/eidos/core/index/graph/storage_locks.py",
    "eidos.core.index.graph.storage_schema": REPO_ROOT / "src/eidos/core/index/graph/storage_schema.py",
    "eidos.core.index.graph.storage_conn": REPO_ROOT / "src/eidos/core/index/graph/storage_conn.py",
    "eidos.core.index.graph.storage_caches": REPO_ROOT / "src/eidos/core/index/graph/storage_caches.py",
    "eidos.core.index.graph.storage": REPO_ROOT / "src/eidos/core/index/graph/storage.py",
}

_POSIX_ONLY = pytest.mark.skipif(os.name == "nt", reason="POSIX symlink semantics")


def _find_sqlite_connect_calls(py_path: Path) -> list[int]:
    """Return line numbers of any direct ``sqlite3.connect`` or ``sqlite3.Connection`` calls in ``py_path``."""
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    sqlite_aliases: set[str] = set()
    bare_open_names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in ("sqlite3", "sqlite3.dbapi2"):
                    sqlite_aliases.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module in ("sqlite3", "sqlite3.dbapi2"):
            for alias in node.names:
                if alias.name in ("connect", "Connection"):
                    bare_open_names.add(alias.asname or alias.name)
    hits: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        if (
            isinstance(fn, ast.Attribute)
            and fn.attr in ("connect", "Connection")
            and isinstance(fn.value, ast.Name)
            and fn.value.id in sqlite_aliases
        ) or (isinstance(fn, ast.Name) and fn.id in bare_open_names):
            hits.append(node.lineno)
    return hits


def _find_raw_fs_write_calls(py_path: Path) -> list[str]:
    """Return any raw filesystem mutation calls (mkdir/unlink/write_text/write_bytes/os.open/write open) in ``py_path``."""
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    banned_attrs = {"mkdir", "makedirs", "unlink", "remove", "write_text", "write_bytes", "replace", "rmtree"}
    hits: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        if isinstance(fn, ast.Attribute):
            if fn.attr in banned_attrs:
                if fn.attr == "replace" and not (isinstance(fn.value, ast.Name) and fn.value.id == "os"):
                    continue
                hits.append(f"{py_path.name}:{node.lineno} .{fn.attr}()")
            elif fn.attr == "open" and isinstance(fn.value, ast.Name) and fn.value.id == "os":
                hits.append(f"{py_path.name}:{node.lineno} os.open()")
            elif fn.attr == "open":
                mode = node.args[0] if node.args else next((kw.value for kw in node.keywords if kw.arg == "mode"), None)
                if (
                    isinstance(mode, ast.Constant)
                    and isinstance(mode.value, str)
                    and any(c in mode.value for c in "wax+")
                ):
                    hits.append(f"{py_path.name}:{node.lineno} .open({mode.value!r})")
        elif isinstance(fn, ast.Name) and fn.id == "open":
            mode = (
                node.args[1]
                if len(node.args) >= 2
                else next((kw.value for kw in node.keywords if kw.arg == "mode"), None)
            )
            if isinstance(mode, ast.Constant) and isinstance(mode.value, str) and any(c in mode.value for c in "wax+"):
                hits.append(f"{py_path.name}:{node.lineno} open({mode.value!r})")
    return hits


def test_inv_storage_chokepoint_decomposition(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify INV-STORAGE-CHOKEPOINT-DECOMPOSITION and INV-SQLITE-CONNECT-CHOKEPOINT:
    5 strictly acyclic storage*.py modules (< 800 LOC each), sole sqlite3.connect(...) chokepoint in
    storage_conn.py, zero FS mutations in facade/schema/caches, exact facade `is`-identity re-exports,
    and full monkeypatch propagation through eidos.core.index.graph.storage.
    """
    # 1. All 5 modules exist and are strictly < 800 LOC.
    for dotted, path in _STORAGE_MODULE_PATHS.items():
        assert path.is_file(), f"Missing decomposed storage module: {dotted} ({path})"
        loc = len(path.read_text(encoding="utf-8").splitlines())
        assert loc < 800, f"{dotted} has {loc} LOC (must be strictly < 800)"

    # 2. Strict linear acyclic DAG across all 5 storage_* modules (all imports, including lazy).
    graph: dict[str, set[str]] = {}
    for dotted, path in _STORAGE_MODULE_PATHS.items():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        deps: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                if node.module in _STORAGE_MODULE_PATHS:
                    deps.add(node.module)
                deps.update(
                    f"{node.module}.{alias.name}"
                    for alias in node.names
                    if f"{node.module}.{alias.name}" in _STORAGE_MODULE_PATHS
                )
                if dotted == "eidos.core.index.graph.storage_locks":
                    assert not node.module.startswith("eidos.core.workspace"), (
                        f"storage_locks.py must not import workspace modules: {node.module}"
                    )
            elif isinstance(node, ast.Import):
                deps.update(alias.name for alias in node.names if alias.name in _STORAGE_MODULE_PATHS)
        graph[dotted] = deps - {dotted}

    assert graph["eidos.core.index.graph.storage_locks"] == set()
    assert graph["eidos.core.index.graph.storage_schema"] == {"eidos.core.index.graph.storage_locks"}
    assert graph["eidos.core.index.graph.storage_conn"] == {
        "eidos.core.index.graph.storage_locks",
        "eidos.core.index.graph.storage_schema",
    }
    assert graph["eidos.core.index.graph.storage_caches"] == {
        "eidos.core.index.graph.storage_locks",
        "eidos.core.index.graph.storage_schema",
        "eidos.core.index.graph.storage_conn",
    }
    assert graph["eidos.core.index.graph.storage"] == {
        "eidos.core.index.graph.storage_locks",
        "eidos.core.index.graph.storage_schema",
        "eidos.core.index.graph.storage_conn",
        "eidos.core.index.graph.storage_caches",
    }

    # Verify topological acyclicity via Kahn's algorithm.
    indegree = {m: len(deps) for m, deps in graph.items()}
    ready = [m for m, deg in indegree.items() if deg == 0]
    visited: list[str] = []
    while ready:
        cur = ready.pop()
        visited.append(cur)
        for mod, deps in graph.items():
            if cur in deps:
                indegree[mod] -= 1
                if indegree[mod] == 0:
                    ready.append(mod)
    assert len(visited) == len(_STORAGE_MODULE_PATHS), f"Cycle detected in storage* modules: {graph}"

    # Verify fresh-interpreter standalone and reverse-order imports succeed cleanly.
    src_root = str(REPO_ROOT / "src")
    linear_order = [
        "eidos.core.index.graph.storage_locks",
        "eidos.core.index.graph.storage_schema",
        "eidos.core.index.graph.storage_conn",
        "eidos.core.index.graph.storage_caches",
        "eidos.core.index.graph.storage",
    ]
    import_snippet = "import importlib, sys\nfor n in sys.argv[1:]:\n    importlib.import_module(n)\n"
    for order in [[m] for m in linear_order] + [list(reversed(linear_order))]:
        proc = subprocess.run(
            [sys.executable, "-c", import_snippet, *order],
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONPATH": src_root},
        )
        assert proc.returncode == 0, f"Fresh import failed for {order}: {proc.stderr}"

    # 3. INV-SQLITE-CONNECT-CHOKEPOINT: ONLY storage_conn.py invokes sqlite3.connect(...) across all src/eidos/.
    connect_modules: list[str] = []
    for py_path in sorted(SRC_EIDOS_ROOT.rglob("*.py")):
        if _find_sqlite_connect_calls(py_path):
            connect_modules.append(py_path.relative_to(REPO_ROOT).as_posix())
    assert connect_modules == ["src/eidos/core/index/graph/storage_conn.py"], (
        f"INV-SQLITE-CONNECT-CHOKEPOINT violated: sqlite3.connect found in {connect_modules}"
    )

    # Zero FS write mutations in storage.py, storage_schema.py, and storage_caches.py.
    for mod_key in (
        "eidos.core.index.graph.storage",
        "eidos.core.index.graph.storage_schema",
        "eidos.core.index.graph.storage_caches",
    ):
        assert _find_raw_fs_write_calls(_STORAGE_MODULE_PATHS[mod_key]) == []

    # 4. Exact facade `is` identity parity for all public and tested private symbols + stdlib module attrs.
    assert storage_mod.os is os
    assert storage_mod.sqlite3 is sqlite3
    assert storage_mod.time is time

    expected_reexports: list[tuple[Any, tuple[str, ...]]] = [
        (
            locks_mod,
            (
                "_FACADE_DEFAULTS",
                "_HELD_DB_LOCKS",
                "_PROCESS_DB_LOCKS",
                "_PROCESS_DB_LOCKS_GUARD",
                "_READONLY_ERRNOS",
                "_WIN_DB_LOCK_OFFSET",
                "ValidatedCacheDb",
                "_acquire_os_file_lock",
                "_advisory_db_lock",
                "_clear_lock_payload",
                "_db_lock_path",
                "_format_lock_wait_message",
                "_get_process_db_lock",
                "_immediate_write_transaction",
                "_is_corrupt_database_error",
                "_is_memory_db_path",
                "_is_readonly_os_error",
                "_read_lock_holder",
                "_release_os_file_lock",
                "_resolve_conn_db_path",
                "_resolve_storage_facade",
                "_try_os_lock",
                "_validate_cache_db_path",
                "_write_lock_holder",
                "_write_lock_payload",
                "resolve_repo_root_from_conn",
                "validate_cache_db",
            ),
        ),
        (
            schema_mod,
            (
                "EMBEDDING_SCHEMA_VERSION",
                "INACTIVE_ENTITY_STATUSES",
                "SCHEMA_VERSION",
                "_ACTIVE_ENTITY_VIEW_STATEMENTS",
                "_CACHE_SCHEMA_DDL",
                "_CACHE_SCHEMA_STATEMENTS",
                "_CODE_SYMBOL_CACHE_VERSION",
                "_EMBEDDING_SCHEMA_VERSION_KEY",
                "_INACTIVE_ENTITY_STATUSES",
                "_INACTIVE_STATUS_SQL_LIST",
                "_INITIAL_EMBEDDING_SCHEMA_VERSION",
                "_MANAGED_TABLES",
                "_MANAGED_VIEWS",
                "_SPEC_EMBEDDINGS_DDL",
                "_SPEC_EMBEDDINGS_SCHEMA",
                "_TEST_BINDING_CACHE_VERSION",
                "_apply_cache_schema_ddl",
                "_has_compatible_spec_embeddings_schema",
                "_is_schema_current",
                "_read_metadata_value_safe",
                "ensure_cache_schema",
                "has_active_entity_views",
                "is_active_entity_status",
            ),
        ),
        (
            conn_mod,
            (
                "_is_readonly_sqlite_error",
                "_open_readonly_cache_connection",
                "_open_readonly_validated_db",
                "_unlink_cache_files",
                "open_cache_connection",
                "open_validated_cache_connection",
            ),
        ),
        (
            caches_mod,
            (
                "_PARSED_SPEC_MEM_CACHE",
                "_opportunistic_cache_read",
                "_opportunistic_cache_write",
                "_reconstruct_spec_doc_from_json",
                "clone_spec_document",
                "get_cached_spec_document",
                "load_memory_freshness_cache",
                "load_mermaid_validation_cache",
                "load_public_surface_cache",
                "load_spec_validation_cache",
                "load_test_binding_cache",
                "save_memory_freshness_cache",
                "save_mermaid_validation_cache",
                "save_public_surface_cache",
                "save_spec_validation_cache",
                "save_test_binding_cache",
            ),
        ),
    ]
    for owner_mod, names in expected_reexports:
        for attr in names:
            assert getattr(storage_mod, attr) is getattr(owner_mod, attr), (
                f"Facade storage.{attr} diverged from {owner_mod.__name__}.{attr}"
            )

    # 5. Monkeypatch propagation through eidos.core.index.graph.storage into submodules.
    db_file = tmp_path / "mp_repo" / "eidos" / ".cache" / "index.db"
    db_file.parent.mkdir(parents=True)

    lock_hits: list[Path] = []
    real_lock = locks_mod._advisory_db_lock

    @contextlib.contextmanager
    def _spy_lock(p: Path | None, *, non_blocking: bool = False, notify_wait: bool = False):
        if p is not None:
            lock_hits.append(p)
        with real_lock(p, non_blocking=non_blocking, notify_wait=notify_wait) as ok:
            yield ok

    with monkeypatch.context() as mp:
        mp.setattr(storage_mod, "_advisory_db_lock", _spy_lock)
        mp.setattr(storage_mod, "EMBEDDING_SCHEMA_VERSION", "99")
        with contextlib.closing(conn_mod.open_cache_connection(db_file)) as c:
            row = c.execute("SELECT value FROM metadata WHERE key = 'embedding_schema_ver';").fetchone()
            assert row is not None and row[0] == "99"
            assert schema_mod._is_schema_current(c) is True
        assert lock_hits, "Patched storage._advisory_db_lock did not propagate to storage_conn/storage_schema"

    # Facade monkeypatch on open_cache_connection propagates into storage_caches._opportunistic_cache_read.
    read_hits: list[Path] = []

    def _spy_open(p: Path, **kw: Any) -> sqlite3.Connection:
        read_hits.append(p)
        raise sqlite3.OperationalError("simulated contention")

    with monkeypatch.context() as mp:
        mp.setattr(storage_mod, "open_cache_connection", _spy_open)
        assert caches_mod.load_spec_validation_cache(db_file) == {}
        assert read_hits == [db_file]

    # _resolve_storage_facade falls back cleanly when facade module is absent from sys.modules.
    sentinel = object()
    saved_facade = sys.modules.pop("eidos.core.index.graph.storage", None)
    try:
        assert locks_mod._resolve_storage_facade("ensure_cache_schema", sentinel) is sentinel
    finally:
        if saved_facade is not None:
            sys.modules["eidos.core.index.graph.storage"] = saved_facade


def test_simplified_validate_cache_db_containment_and_symlinks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise simplified validate_cache_db containment, direct symlink/junction/loop checks, and _unlink_cache_files."""
    # :memory: token and revalidation
    mem_tok = locks_mod.validate_cache_db(Path(":memory:"))
    assert mem_tok.is_memory is True
    assert locks_mod.validate_cache_db(mem_tok) is mem_tok

    # NUL byte rejections on db_path and containment_root
    with pytest.raises(ValueError, match="NUL byte"):
        locks_mod.validate_cache_db(Path("bad\x00index.db"))
    with pytest.raises(ValueError, match="NUL byte"):
        locks_mod.validate_cache_db(tmp_path / "index.db", containment_root=Path("bad\x00root"))

    # Windows NTFS junction detection via os.path.isjunction
    junc_dir = tmp_path / "junc_eidos"
    (junc_dir / ".cache").mkdir(parents=True)
    with monkeypatch.context() as mp:
        mp.setattr(os.path, "isjunction", lambda p: Path(p) == junc_dir, raising=False)
        with pytest.raises(ValueError, match="symbolic link"):
            locks_mod.validate_cache_db(junc_dir / ".cache" / "index.db")

    # Relative path containment and revalidation after chdir
    rel_repo = tmp_path / "rel_repo"
    (rel_repo / "eidos" / ".cache").mkdir(parents=True)
    with monkeypatch.context() as mp:
        mp.chdir(rel_repo)
        tok = locks_mod.validate_cache_db(Path("eidos/.cache/index.db"), containment_root=Path("eidos"))
    assert tok.resolved_path == (rel_repo / "eidos" / ".cache" / "index.db").resolve()
    assert tok.containment_root == (rel_repo / "eidos").resolve()
    rechecked = locks_mod.validate_cache_db(tok)
    assert rechecked.resolved_path == tok.resolved_path

    # Lexical traversal escape outside containment_root
    with pytest.raises(ValueError, match="escapes containment root"):
        locks_mod.validate_cache_db(
            rel_repo / "eidos" / ".." / ".." / "outside" / "index.db",
            containment_root=rel_repo,
        )

    # _has_symlink_loop returns False cleanly on NUL ValueError
    assert locks_mod._has_symlink_loop(Path("bad\x00path")) is False

    if os.name == "nt":
        return

    # POSIX symlink checks: direct index.db, .cache, eidos/ parent, symlink loops, containment_root, and host mounts
    repo = tmp_path / "sym_repo"
    outside = tmp_path / "outside_area"
    (repo / "eidos" / ".cache").mkdir(parents=True)
    (outside / "eidos" / ".cache").mkdir(parents=True)

    # 1. Direct symlinked index.db
    db_link = repo / "eidos" / ".cache" / "index.db"
    db_link.symlink_to(outside / "outside.db")
    with pytest.raises(ValueError, match="symbolic link"):
        locks_mod.validate_cache_db(db_link)
    # _unlink_cache_files skips symlinks while removing regular sidecars
    wal_file = Path(f"{db_link}-wal")
    wal_file.write_bytes(b"stale-wal")
    conn_mod._unlink_cache_files(db_link)
    assert db_link.is_symlink()
    assert not wal_file.exists()
    db_link.unlink()

    # 2. Direct symlinked .cache directory
    (repo / "eidos" / ".cache").rmdir()
    (repo / "eidos" / ".cache").symlink_to(outside / "eidos" / ".cache", target_is_directory=True)
    with pytest.raises(ValueError, match="symbolic link"):
        locks_mod.validate_cache_db(repo / "eidos" / ".cache" / "index.db")
    (repo / "eidos" / ".cache").unlink()
    (repo / "eidos" / ".cache").mkdir()

    # 3. Direct symlinked eidos/ parent (even with containment_root=None)
    sym_eidos = repo / "sym_eidos"
    sym_eidos.symlink_to(outside / "eidos", target_is_directory=True)
    with pytest.raises(ValueError, match="symbolic link"):
        locks_mod.validate_cache_db(sym_eidos / ".cache" / "index.db")

    # 4. Symlinked containment_root rejected; symlink loop on db_path & containment_root rejected
    with pytest.raises(ValueError, match="Containment root"):
        locks_mod.validate_cache_db(outside / "eidos" / ".cache" / "index.db", containment_root=sym_eidos)

    loop_a = repo / "loop_a"
    loop_b = repo / "loop_b"
    loop_a.symlink_to(loop_b)
    loop_b.symlink_to(loop_a)
    with pytest.raises(ValueError, match="symbolic link loop"):
        locks_mod.validate_cache_db(loop_a / "nested" / "index.db")
    with pytest.raises(ValueError, match="symbolic link loop"):
        locks_mod.validate_cache_db(repo / "eidos" / ".cache" / "index.db", containment_root=loop_a / "nested")

    # 5. Intermediate symlink strictly below containment_root rejected
    (repo / "sub_escape").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="traverses a symbolic link"):
        locks_mod.validate_cache_db(repo / "sub_escape" / "eidos" / ".cache" / "index.db", containment_root=repo)

    # 6. Benign host mount above repo succeeds (with and without containment_root)
    real_mnt = tmp_path / "real_mnt"
    (real_mnt / "svc" / "eidos" / ".cache").mkdir(parents=True)
    mnt_link = tmp_path / "mnt_link"
    mnt_link.symlink_to(real_mnt, target_is_directory=True)
    tok_unbounded = locks_mod.validate_cache_db(mnt_link / "svc" / "eidos" / ".cache" / "index.db")
    assert tok_unbounded.resolved_path == (real_mnt / "svc" / "eidos" / ".cache" / "index.db").resolve()
    tok_bounded = locks_mod.validate_cache_db(
        mnt_link / "svc" / "eidos" / ".cache" / "index.db",
        containment_root=mnt_link / "svc" / "eidos",
    )
    assert locks_mod.validate_cache_db(tok_bounded).resolved_path == tok_unbounded.resolved_path

    # 7. Simplified _advisory_db_lock works normally on valid cache DB without sidecar O_NOFOLLOW TOCTOU branch
    valid_db = repo / "eidos" / ".cache" / "index.db"
    with locks_mod._advisory_db_lock(valid_db) as acquired:
        assert acquired is True


def test_storage_locks_schema_conn_caches_and_primitives_edge_coverage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Cover edge branches across all 5 storage modules (locks, schema, conn, caches, facade primitives)."""
    # 1. storage_locks: _advisory_db_lock re-entrancy, :memory:, readonly non-blocking, contended proc lock, payload fallback
    with locks_mod._advisory_db_lock(None) as mem_ok:
        assert mem_ok is True

    db_file = tmp_path / "repo" / "eidos" / ".cache" / "index.db"
    with locks_mod._advisory_db_lock(db_file) as outer_ok:
        assert outer_ok is True
        with locks_mod._advisory_db_lock(db_file) as nested1:
            assert nested1 is True
            with locks_mod._advisory_db_lock(db_file) as nested2:
                assert nested2 is True

    # Non-blocking _advisory_db_lock yields False cleanly on read-only OSError (EROFS/EACCES)
    with monkeypatch.context() as mp:
        mp.setattr(os, "open", lambda *_a, **_kw: (_ for _ in ()).throw(PermissionError(errno.EACCES, "ro")))
        with locks_mod._advisory_db_lock(db_file, non_blocking=True) as ro_ok:
            assert ro_ok is False
        with pytest.raises(PermissionError), locks_mod._advisory_db_lock(db_file, non_blocking=False):
            pass

    # Process-level contention: non_blocking returns False; blocking with notify_wait emits stderr notice
    lock_path = locks_mod._db_lock_path(db_file)
    proc_lock = locks_mod._get_process_db_lock(lock_path)
    got_nonblocking: list[bool] = []
    got_blocking: list[bool] = []
    holder_ready = threading.Event()
    release_holder = threading.Event()

    def _holder() -> None:
        with proc_lock:
            holder_ready.set()
            release_holder.wait(timeout=3.0)

    t = threading.Thread(target=_holder)
    t.start()
    assert holder_ready.wait(timeout=3.0)
    try:
        with locks_mod._advisory_db_lock(db_file, non_blocking=True) as nb_ok:
            got_nonblocking.append(nb_ok)
        assert got_nonblocking == [False]

        def _release_soon() -> None:
            time.sleep(0.05)
            release_holder.set()

        releaser = threading.Thread(target=_release_soon)
        releaser.start()
        with locks_mod._advisory_db_lock(db_file, non_blocking=False, notify_wait=True) as blk_ok:
            got_blocking.append(blk_ok)
        releaser.join(timeout=3.0)
        assert got_blocking == [True]
        assert "Waiting for Eidos index lock" in capsys.readouterr().err
    finally:
        release_holder.set()
        t.join(timeout=3.0)

    # _write_lock_payload and _clear_lock_payload ftruncate-fallback branches + _format_lock_wait_message empty holder
    payload_file = tmp_path / "payload.lock"
    payload_file.write_bytes(b"pid=999999999999 started=123456.789\n")
    fd = os.open(str(payload_file), os.O_RDWR)
    try:
        with monkeypatch.context() as mp:
            mp.setattr(os, "ftruncate", lambda _fd, _len: (_ for _ in ()).throw(OSError(errno.EINVAL, "no trunc")))
            locks_mod._write_lock_payload(fd, b"pid=1\n")
            locks_mod._clear_lock_payload(fd)
        locks_mod._release_os_file_lock(fd, clear_payload=True)
    finally:
        os.close(fd)
    assert locks_mod._read_lock_holder(tmp_path / "missing.lock") == ""
    assert "held by" not in locks_mod._format_lock_wait_message(tmp_path / "missing.lock")

    # _resolve_conn_db_path and resolve_repo_root_from_conn
    mem_conn = conn_mod.open_validated_cache_connection(Path(":memory:"), allow_temp_destination=True)
    try:
        assert locks_mod._resolve_conn_db_path(mem_conn) is None
        assert locks_mod._resolve_conn_db_path(mem_conn, fallback_db_path=db_file) == db_file.resolve()
        assert locks_mod.resolve_repo_root_from_conn(mem_conn) is None
        assert locks_mod.resolve_repo_root_from_conn(mem_conn, fallback=tmp_path) == tmp_path.resolve()
        # _immediate_write_transaction nested SAVEPOINT + inner rollback + outer rollback
        mem_conn.execute("CREATE TABLE t (v TEXT);")
        mem_conn.commit()
        with locks_mod._immediate_write_transaction(mem_conn):
            mem_conn.execute("INSERT INTO t VALUES ('outer');")
            with locks_mod._immediate_write_transaction(mem_conn):
                mem_conn.execute("INSERT INTO t VALUES ('inner_ok');")
            with pytest.raises(RuntimeError), locks_mod._immediate_write_transaction(mem_conn):
                mem_conn.execute("INSERT INTO t VALUES ('inner_abort');")
                raise RuntimeError("abort savepoint")
        assert [r[0] for r in mem_conn.execute("SELECT v FROM t ORDER BY v;")] == ["inner_ok", "outer"]
        with pytest.raises(RuntimeError), locks_mod._immediate_write_transaction(mem_conn):
            mem_conn.execute("INSERT INTO t VALUES ('outer_abort');")
            raise RuntimeError("abort outer")
        assert [r[0] for r in mem_conn.execute("SELECT v FROM t ORDER BY v;")] == ["inner_ok", "outer"]
    finally:
        mem_conn.close()

    with contextlib.closing(conn_mod.open_cache_connection(db_file)) as file_conn:
        assert locks_mod.resolve_repo_root_from_conn(file_conn) == (tmp_path / "repo").resolve()
        assert storage_mod.is_conn_read_only(file_conn) is False

    # 2. storage_conn: readonly helpers, temp destination, invalid flag combo, missing DB, RO fallback
    with pytest.raises(ValueError, match="Cannot combine read_only=True"):
        conn_mod.open_validated_cache_connection(db_file, read_only=True, allow_temp_destination=True)
    with pytest.raises(sqlite3.OperationalError, match="in-memory"):
        conn_mod.open_validated_cache_connection(Path(":memory:"), read_only=True)
    with pytest.raises(sqlite3.OperationalError, match="in-memory"):
        conn_mod.open_validated_cache_connection(Path(":memory:"), allow_ddl=False)
    with pytest.raises(sqlite3.OperationalError, match="does not exist yet"):
        conn_mod.open_validated_cache_connection(tmp_path / "no_such.db", read_only=True)
    with pytest.raises(sqlite3.OperationalError, match="does not exist yet"):
        conn_mod.open_validated_cache_connection(tmp_path / "no_such.db", allow_ddl=False)

    assert conn_mod._is_readonly_sqlite_error(PermissionError("ro"), db_file) is True
    assert conn_mod._is_readonly_sqlite_error(ValueError("other"), db_file) is False
    assert conn_mod._is_readonly_sqlite_error(sqlite3.OperationalError("attempt to write a readonly database"), db_file)

    with contextlib.closing(conn_mod._open_readonly_cache_connection(db_file, sqlite_timeout=2.0)) as ro_c:
        assert storage_mod.is_conn_read_only(ro_c) is True

    # Outdated schema rejected when require_current_schema=True in read_only mode
    minimal_db = tmp_path / "minimal_ro.db"
    with contextlib.closing(conn_mod.open_validated_cache_connection(minimal_db, allow_temp_destination=True)) as mc:
        mc.execute("CREATE TABLE tiny (x INT);")
        mc.commit()
    with pytest.raises(sqlite3.OperationalError, match="not initialized or outdated"):
        conn_mod.open_validated_cache_connection(minimal_db, read_only=True, require_current_schema=True)
    with contextlib.closing(conn_mod.open_validated_cache_connection(minimal_db, read_only=True)) as ro_min:
        assert ro_min.execute("SELECT 1;").fetchone()[0] == 1

    # Simulated ?mode=ro -> ?mode=ro&immutable=1 fallback
    orig_connect = sqlite3.connect
    connect_uris: list[str] = []

    def _ro_fallback_connect(target: Any, *args: Any, **kwargs: Any) -> sqlite3.Connection:
        connect_uris.append(str(target))
        if isinstance(target, str) and target.endswith("?mode=ro"):
            raise sqlite3.OperationalError("unable to open database file")
        return orig_connect(target, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(sqlite3, "connect", _ro_fallback_connect)
        with contextlib.closing(conn_mod.open_validated_cache_connection(db_file, read_only=True)) as imm_c:
            assert storage_mod.is_conn_read_only(imm_c) is True
    assert any(u.endswith("?mode=ro&immutable=1") for u in connect_uris)

    # RW open hitting readonly error falls back to read-only URI when allow_readonly_fallback=True
    with monkeypatch.context() as mp:
        mp.setattr(
            storage_mod,
            "ensure_cache_schema",
            lambda _c, db_path=None: (_ for _ in ()).throw(
                sqlite3.OperationalError("attempt to write a readonly database")
            ),
        )
        with contextlib.closing(
            conn_mod.open_validated_cache_connection(db_file, allow_readonly_fallback=True)
        ) as fb_c:
            assert storage_mod.is_conn_read_only(fb_c) is True

    # Corrupt DB in non-writable directory propagates without unlinking
    corrupt_ro = tmp_path / "corrupt_ro_dir" / "index.db"
    corrupt_ro.parent.mkdir(parents=True)
    corrupt_ro.write_bytes(b"corrupt-bytes")
    with monkeypatch.context() as mp:
        mp.setattr(os, "access", lambda *_a, **_kw: False)
        with pytest.raises(sqlite3.DatabaseError):
            conn_mod.open_cache_connection(corrupt_ro)

    # Concurrent peer corruption recovery: first non-blocking lock fails, retry succeeds and re-opens cleanly
    peer_corrupt = tmp_path / "peer_corrupt" / "index.db"
    peer_corrupt.parent.mkdir(parents=True)
    peer_corrupt.write_bytes(b"corrupt")
    lock_attempts = {"n": 0}

    @contextlib.contextmanager
    def _peer_retry_lock(_p: Path | None, *, non_blocking: bool = False, notify_wait: bool = False):
        lock_attempts["n"] += 1
        if non_blocking and lock_attempts["n"] == 1:
            yield False
            return
        if non_blocking and lock_attempts["n"] == 2:
            peer_corrupt.unlink(missing_ok=True)
            yield True
            return
        yield True

    with monkeypatch.context() as mp:
        mp.setattr(storage_mod, "_advisory_db_lock", _peer_retry_lock)
        with contextlib.closing(conn_mod.open_cache_connection(peer_corrupt)) as rec_c:
            assert rec_c.execute("SELECT 1;").fetchone()[0] == 1
    assert lock_attempts["n"] >= 2

    # BaseException during open closes connection cleanly before propagating
    with monkeypatch.context() as mp:
        mp.setattr(
            storage_mod,
            "ensure_cache_schema",
            lambda _c, db_path=None: (_ for _ in ()).throw(RuntimeError("unexpected boom")),
        )
        with pytest.raises(RuntimeError, match="unexpected boom"):
            conn_mod.open_cache_connection(db_file)

    # 3. storage_schema: _read_metadata_value_safe error propagation + has_active_entity_views error path
    closed_conn = conn_mod.open_validated_cache_connection(Path(":memory:"), allow_temp_destination=True)
    closed_conn.close()
    assert schema_mod.has_active_entity_views(closed_conn) is False
    assert storage_mod.is_conn_read_only(closed_conn) is False

    # 4. storage_caches: :memory: no-ops, empty saves, malformed JSON, get_cached_spec_document paths
    assert caches_mod.load_spec_validation_cache(Path(":memory:")) == {}
    caches_mod.save_spec_validation_cache(Path(":memory:"), [("a", 1, "s", "h", "{}")])
    caches_mod.save_spec_validation_cache(db_file, [], [])
    caches_mod.save_test_binding_cache(db_file, [], [])
    caches_mod.save_public_surface_cache(db_file, [], [])
    caches_mod.save_memory_freshness_cache(db_file, [], [])
    caches_mod.save_mermaid_validation_cache(db_file, [])
    assert caches_mod._reconstruct_spec_doc_from_json(tmp_path / "x.md", "not-json") is None
    assert caches_mod._reconstruct_spec_doc_from_json(tmp_path / "x.md", "[]") is None
    assert caches_mod.get_cached_spec_document(Path("bad\x00.md")) == (None, "", 0)
    assert caches_mod.get_cached_spec_document(tmp_path / "missing.md") == (None, "", 0)

    # Empty root system.md vs empty regular spec file
    empty_eidos = tmp_path / "empty_proj" / "eidos"
    empty_eidos.mkdir(parents=True)
    empty_sys = empty_eidos / "system.md"
    empty_sys.write_bytes(b"")
    doc_sys, sha_sys, _ = caches_mod.get_cached_spec_document(empty_sys)
    assert doc_sys is not None and doc_sys.doc_id == "SYS-UNINITIALIZED" and sha_sys
    empty_other = empty_eidos / "other.md"
    empty_other.write_bytes(b"")
    doc_other, _, _ = caches_mod.get_cached_spec_document(empty_other)
    assert doc_other is not None and doc_other.errors

    # Save & load all 5 opportunistic SQLite caches (including delete pruning)
    caches_mod.save_spec_validation_cache(db_file, [("eidos/a.md", 1, "s1", "h1", "{}")], ["eidos/old.md"])
    assert "eidos/a.md" in caches_mod.load_spec_validation_cache(db_file)
    caches_mod.save_test_binding_cache(db_file, [("tests/a.py", 1, "s1", "{}", "[]")], ["tests/old.py"])
    assert "tests/a.py" in caches_mod.load_test_binding_cache(db_file)
    caches_mod.save_public_surface_cache(db_file, [("src/a.py", 1, 10, "v1", "{}")], ["src/old.py"])
    assert "src/a.py" in caches_mod.load_public_surface_cache(db_file)
    assert "src/a.py" in caches_mod.load_public_surface_cache(db_file, extractor_version="v1")
    caches_mod.save_memory_freshness_cache(db_file, [("MEM-1", "abc", "sha", "fresh", "ok", "2026-01-01")], ["MEM-OLD"])
    assert "MEM-1" in caches_mod.load_memory_freshness_cache(db_file)
    caches_mod.save_mermaid_validation_cache(db_file, [("diag1", "v1", 1, "")])
    assert caches_mod.load_mermaid_validation_cache(db_file, "v1") == {"diag1": (True, "")}

    # 5. storage.py facade pure primitives
    assert storage_mod.iter_sqlite_chunks([1, 2, 3], chunk_size=2) == [[1, 2], [3]]
    assert storage_mod.escape_sql_like(r"a\b%c_d") == r"a\\b\%c\_d"
    assert storage_mod.parse_json_dict("") == {}
    assert storage_mod.parse_json_dict({"a": 1}) == {"a": 1}
    assert storage_mod.parse_json_dict("not-json") == {}
    assert storage_mod.parse_json_dict("[1,2]") == {}
    assert '"a/b"' in storage_mod.json_dumps({"p": Path("a/b"), 1: object()}, sort_keys=True)
    assert storage_mod.provenance_to_confidence("declared_spec") == "observed"
    assert storage_mod.normalize_confidence_level("DERIVED") == "derived"
    with pytest.raises(ValueError, match="Invalid min_confidence"):
        storage_mod.normalize_confidence_level("bogus")
    assert "declared_spec" in storage_mod.allowed_provenances_for_confidence("observed")


@_POSIX_ONLY
def test_storage_containment_dotdot_multilevel_and_facade_defaults_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Wave 3 BLOCKER #1 containment regressions and 100% _FACADE_DEFAULTS hook truth parity."""
    from eidos.core.index.graph.graph_index import ArchitecturalIndex

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "eidos").mkdir(parents=True)
    (repo / "eidos" / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-TEST\ntitle: Test\nstatus: active\n---\n# System\n",
        encoding="utf-8",
    )

    outside = tmp_path / "outside"
    (outside / "sub").mkdir(parents=True)
    (outside / "eidos").mkdir(parents=True)
    (outside / "eidos" / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-OUT\ntitle: Out\nstatus: active\n---\n# Outside\n",
        encoding="utf-8",
    )
    (outside / "deep" / "eidos").mkdir(parents=True)
    (outside / "deep" / "eidos" / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-DEEP\ntitle: Deep\nstatus: active\n---\n# Deep\n",
        encoding="utf-8",
    )

    (repo / "sym_out_sub").symlink_to(outside / "sub", target_is_directory=True)
    (repo / "sym_out").symlink_to(outside, target_is_directory=True)
    (tmp_path / "other").mkdir()

    # Vector 1A: <symlink>/.. inside repo_root fails closed on both validate_cache_db and ArchitecturalIndex
    dotdot_db = repo / "sym_out_sub" / ".." / "eidos" / ".cache" / "index.db"
    with pytest.raises(ValueError, match="symbolic link"):
        locks_mod.validate_cache_db(dotdot_db, containment_root=repo)
    with pytest.raises(ValueError, match="symbolic link"):
        locks_mod.validate_cache_db(dotdot_db, containment_root=None)
    with pytest.raises(ValueError, match="symbolic link"):
        ArchitecturalIndex(repo_root=repo, eidos_dir=Path("sym_out_sub/../eidos"))
    with pytest.raises(ValueError, match="symbolic link"):
        ArchitecturalIndex(repo_root=repo, eidos_dir=tmp_path / "other" / ".." / "repo" / "sym_out" / "eidos")
    assert not (outside / "eidos" / ".cache").exists()

    # Vector 1B: 2+-level symlink below .git with containment_root=None fails closed before resolve
    deep_db = repo / "sym_out" / "deep" / "eidos" / ".cache" / "index.db"
    with pytest.raises(ValueError, match="symbolic link"):
        locks_mod.validate_cache_db(deep_db, containment_root=None)
    with pytest.raises(ValueError, match="symbolic link"):
        locks_mod.validate_cache_db(deep_db, containment_root=repo / "sym_out" / "deep")
    with pytest.raises(ValueError, match="symbolic link"):
        ArchitecturalIndex(eidos_dir=repo / "sym_out" / "deep" / "eidos")
    assert not (outside / "deep" / "eidos" / ".cache").exists()

    # Positive control: benign host mount symlink above repo/.git passes cleanly
    real_mnt = tmp_path / "real_mnt"
    mnt_repo = real_mnt / "svc"
    (mnt_repo / ".git").mkdir(parents=True)
    (mnt_repo / "eidos").mkdir(parents=True)
    (mnt_repo / "eidos" / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-MNT\ntitle: Mounted\nstatus: active\n---\n# Mounted\n",
        encoding="utf-8",
    )
    mnt_link = tmp_path / "mnt_link"
    mnt_link.symlink_to(real_mnt, target_is_directory=True)
    v_mnt = locks_mod.validate_cache_db(mnt_link / "svc" / "eidos" / ".cache" / "index.db", containment_root=None)
    assert v_mnt.resolved_path == (mnt_repo / "eidos" / ".cache" / "index.db").resolve()
    idx_mnt = ArchitecturalIndex(eidos_dir=mnt_link / "svc" / "eidos")
    idx_mnt.close()

    # WARNING verification: every key in _FACADE_DEFAULTS is genuinely wired to _resolve_storage_facade
    resolved_keys: set[str] = set()
    for mod_path in _STORAGE_MODULE_PATHS.values():
        tree = ast.parse(mod_path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "_resolve_storage_facade"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                resolved_keys.add(node.args[0].value)
    assert set(locks_mod._FACADE_DEFAULTS.keys()) == resolved_keys

    # Runtime monkeypatch proof for all 6 previously-unwired hooks on eidos.core.index.graph.storage
    db_file = repo / "eidos" / ".cache" / "hook_parity.db"
    db_file.parent.mkdir(parents=True, exist_ok=True)
    hits = {"acq": 0, "rel": 0, "val": 0, "cur": 0, "tx": 0, "open_val": 0}
    orig_acq = locks_mod._acquire_os_file_lock
    orig_rel = locks_mod._release_os_file_lock
    orig_val = locks_mod.validate_cache_db
    orig_cur = schema_mod._is_schema_current
    orig_tx = locks_mod._immediate_write_transaction
    orig_open_val = conn_mod.open_validated_cache_connection

    def _spy_acq(fd: int, *, blocking: bool) -> bool:
        hits["acq"] += 1
        return orig_acq(fd, blocking=blocking)

    def _spy_rel(fd: int) -> None:
        hits["rel"] += 1
        orig_rel(fd)

    def _spy_val(
        p: Path | locks_mod.ValidatedCacheDb, *, containment_root: Path | None = None
    ) -> locks_mod.ValidatedCacheDb:
        hits["val"] += 1
        return orig_val(p, containment_root=containment_root)

    def _spy_cur(conn: sqlite3.Connection) -> bool:
        hits["cur"] += 1
        return orig_cur(conn)

    @contextlib.contextmanager
    def _spy_tx(conn: sqlite3.Connection) -> Any:
        hits["tx"] += 1
        with orig_tx(conn):
            yield

    def _spy_open_val(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        hits["open_val"] += 1
        return orig_open_val(*args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(storage_mod, "_acquire_os_file_lock", _spy_acq)
        mp.setattr(storage_mod, "_release_os_file_lock", _spy_rel)
        mp.setattr(storage_mod, "validate_cache_db", _spy_val)
        mp.setattr(storage_mod, "_is_schema_current", _spy_cur)
        mp.setattr(storage_mod, "_immediate_write_transaction", _spy_tx)
        mp.setattr(storage_mod, "open_validated_cache_connection", _spy_open_val)

        c = conn_mod.open_cache_connection(db_file)
        c.close()
        assert locks_mod._validate_cache_db_path(db_file) == db_file.resolve()
        caches_mod.save_mermaid_validation_cache(db_file, [("sha_hook", "v1", 1, "")])

    assert all(count >= 1 for count in hits.values()), f"Unobserved facade hooks: {hits}"
