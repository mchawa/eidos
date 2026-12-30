"""Domain regression tests for Index Sync, Graph Traversal, Context Slicing, Memory & Semantic Search."""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import os
import sqlite3
import struct
import sys
import threading
import time
import urllib.request
from collections.abc import Generator
from datetime import date
from pathlib import Path
from typing import Any

import orjson
import pytest

import eidos.core.index.semantic as sem_pkg
from eidos.core.index.context.globs import (
    _expand_context_file_pattern,
    _glob_with_literal_brackets,
    _is_char_class_bracket_segment,
)
from eidos.core.index.context.memories import (
    _best_path_anchor_score,
    _check_target_paths,
    evaluate_memory_freshness,
)
from eidos.core.index.context.models import TieredContextSlice
from eidos.core.index.graph.affected_tests import compute_affected_tests
from eidos.core.index.graph.fts_query import (
    execute_fts_query,
    find_symbol_in_db,
    generate_repo_map_from_db,
)
from eidos.core.index.graph.graph_index import (
    ArchitecturalIndex,
    _resolve_index_paths,
    get_architectural_index,
)
from eidos.core.index.graph.hotspots import compute_architectural_hotspots
from eidos.core.index.graph.storage import (
    _TEST_BINDING_CACHE_VERSION,
    _advisory_db_lock,
    _db_lock_path,
    _get_process_db_lock,
    _is_schema_current,
    build_spec_path_resolver,
    ensure_cache_schema,
    open_cache_connection,
    parse_json_dict,
)
from eidos.core.index.graph.traversal import (
    _extract_symbol_query_targets,
    _resolve_php_fqcn_query,
    compute_governance_health,
    execute_incoming_references,
    execute_k_hop_traversal,
    query_spec_catalog_in_db,
    resolve_blast_radius_targets,
    resolve_symbol_or_path_in_db,
)
from eidos.core.index.http.linker import _extract_contract_http_routes
from eidos.core.index.semantic import (
    HARRIER_ARTIFACT_MANIFEST,
    HARRIER_MODEL_ID,
    _detect_installed_variant,
    fuse_hybrid_rrf,
    get_semantic_engine,
    get_semantic_index_status,
    pack_embedding_f32,
    query_semantic_embeddings,
    sync_spec_embeddings,
    unpack_embedding_f32,
)
from eidos.core.index.semantic import model as sem_model
from eidos.core.index.semantic import sync as sem_sync
from eidos.core.index.sync.cochange import (
    _is_static_ignored_cochange_path,
    _resolve_eidos_rel_prefix,
    sync_git_cochange,
)
from eidos.core.index.sync.code_graph import _CodeOwnershipResolver, restore_code_mappings
from eidos.core.index.sync.dirty import _extract_test_include_targets
from eidos.core.index.sync.spec_edges import (
    _declared_invariant_test_binding_files,
    _resolve_and_prune_dangling_spec_edges,
    _resolve_contained_code_file,
    _resolve_contained_spec_file,
    _validate_contained_spec_path,
)
from eidos.core.lifecycle.memory import (
    add_memory,
    infer_memory_entities_for_paths,
    promote_memory,
    resolve_promotion_target,
    update_memory,
)
from eidos.core.lifecycle.memory.format import (
    _escape_raw_html_outside_code,
    _render_memory_body_from_sections,
    sanitize_memory_markdown_body,
)
from eidos.core.lifecycle.memory.overlaps import (
    _audit_overlaps_for_active_memories,
    _load_normalized_spec_embeddings,
    detect_memory_overlaps,
)
from eidos.core.spec.models import SpecDocument
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.project_git import discover_polyglot_test_files, get_tracked_files
from eidos.core.workspace.project_paths import is_test_binding_path_allowed, parse_test_binding
from eidos.vcs.drift import detect_drift
from eidos.vcs.invariants import _verify_single_invariant, extract_invariants_and_verify
from tests._helpers import (
    commit_all,
    init_git_repo,
    inv_id,
    run_git,
    write_minimal_eidos,
    write_text,
)

# ---------------------------------------------------------------------------
# Shared local fixtures / repo builders
# ---------------------------------------------------------------------------


def _write_system_spec(spec_dir: Path, *, system_id: str = "SYS-DEMO", title: str = "Demo App") -> Path:
    """Write a standalone ``system.md`` inside ``spec_dir`` (works for custom non-``eidos`` dirs too)."""
    write_text(
        spec_dir / "system.md",
        f"---\ntype: product/system\nid: {system_id}\ntitle: {title}\nstatus: active\n---\n# {title}\n",
    )
    return spec_dir


def _bootstrap_app_repo(root: Path, *, eidos_subdir: str = "eidos") -> Path:
    """Create a minimal workspace with ``SYS-TEST``, ``DOM-CORE``, and ``CNT-APP`` (``source_path: src``)."""
    eidos_dir = root / eidos_subdir
    _write_system_spec(eidos_dir, system_id="SYS-TEST", title="Test System")
    write_text(
        eidos_dir / "domains" / "core" / "domain.md",
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core Domain\nstatus: active\n---\n# Core Domain\n",
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "app.md",
        "---\n"
        "type: tech/container\n"
        "id: CNT-APP\n"
        "title: App Container\n"
        "container_type: service\n"
        "runtime: python\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "source_path: src\n"
        "---\n"
        "# App Container\n",
    )
    return eidos_dir


def _bootstrap_domain_repo(root: Path) -> Path:
    """Create a workspace with ``SYS-TEST``, ``ARCH-TEST``, and ``DOM-CORE`` (no default container)."""
    eidos_dir = write_minimal_eidos(root, system_id="SYS-TEST", title="Test System", arch_id="ARCH-TEST")
    write_text(
        eidos_dir / "domains" / "core" / "domain.md",
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core Domain\nstatus: active\nclassification: core\n---\n# Core\n",
    )
    return eidos_dir


@contextlib.contextmanager
def _open_index(
    repo: Path, eidos_dir: Path, *, db_path: Path | None = None
) -> Generator[ArchitecturalIndex, None, None]:
    """Open an ``ArchitecturalIndex`` scoped to ``repo`` and guarantee ``close()`` on exit."""
    resolved_db = db_path if db_path is not None else (eidos_dir / ".cache" / "index.db")
    idx = ArchitecturalIndex(db_path=resolved_db, repo_root=repo, eidos_dir=eidos_dir)
    try:
        yield idx
    finally:
        idx.close()


@contextlib.contextmanager
def _memory_index_conn() -> Generator[sqlite3.Connection, None, None]:
    """Open an in-memory SQLite connection initialized with the Eidos cache schema."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        ensure_cache_schema(conn)
        yield conn
    finally:
        conn.close()


def _semantic_runtime_available() -> dict[str, bool]:
    """Return a fake all-available semantic runtime dictionary for unit tests."""
    return {"onnxruntime": True, "tokenizers": True, "numpy": True, "available": True}


# ===========================================================================
# 1. Storage, Cache Schema, Locks & Path Resolution
# ===========================================================================


def test_test_binding_cache_version_bump_invalidates_v2_rows(tmp_path: Path) -> None:
    assert int(_TEST_BINDING_CACHE_VERSION) >= 3
    db_path = tmp_path / ".cache" / "index.db"
    inv_skipped = inv_id("SKIPPED-001")

    with contextlib.closing(open_cache_connection(db_path)) as conn:
        ver = conn.execute("SELECT value FROM metadata WHERE key = 'test_binding_cache_ver';").fetchone()
        assert ver is not None and ver[0] == _TEST_BINDING_CACHE_VERSION

        # Simulate a pre-existing v2 database containing stale unfiltered TS test_binding_cache rows
        conn.execute(
            "INSERT INTO test_binding_cache (file_path, mtime_ns, sha256, functions_json, file_tokens_json) "
            "VALUES ('tests/auth.test.ts', 12345, 'deadbeef', '{}', ?);",
            (f'["{inv_skipped}"]',),
        )
        conn.execute(
            "INSERT INTO indexed_files (rel_path, mtime, sha256, doc_id, doc_type) "
            "VALUES ('tests/auth.test.ts', 100.0, 'deadbeef', 'tests', 'code/test');"
        )
        conn.execute("UPDATE metadata SET value = '2' WHERE key = 'test_binding_cache_ver';")
        conn.commit()

    # Re-opening must invalidate the v2 cache, dirty code/test files, and bump to current version
    with contextlib.closing(open_cache_connection(db_path)) as conn2:
        ver2 = conn2.execute("SELECT value FROM metadata WHERE key = 'test_binding_cache_ver';").fetchone()
        assert ver2 is not None and ver2[0] == _TEST_BINDING_CACHE_VERSION
        assert conn2.execute("SELECT COUNT(*) FROM test_binding_cache;").fetchone()[0] == 0
        idx_row = conn2.execute(
            "SELECT mtime, sha256 FROM indexed_files WHERE rel_path = 'tests/auth.test.ts';"
        ).fetchone()
        assert idx_row is not None
        assert idx_row["mtime"] == -1.0
        assert idx_row["sha256"] == ""


def test_memory_db_and_relative_eidos_dir_path_resolution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cwd_dir = tmp_path / "other_cwd"
    cwd_dir.mkdir()
    proj_dir = tmp_path / "proj"
    specs_dir = proj_dir / "specs"
    _write_system_spec(specs_dir, title="Proj")
    monkeypatch.chdir(cwd_dir)

    root_out, eidos_out, db_out = _resolve_index_paths(
        repo_root=proj_dir,
        eidos_dir=Path("specs"),
        db_path=Path(":memory:"),
    )
    assert root_out == proj_dir.resolve()
    assert eidos_out == specs_dir.resolve()
    assert db_out == Path(":memory:")

    with contextlib.closing(open_cache_connection(Path(":memory:"))) as conn:
        assert _is_schema_current(conn)
        db_list = conn.execute("PRAGMA database_list;").fetchall()
        assert db_list and str(db_list[0][2] or "") == ""

    assert not (cwd_dir / ":memory:").exists()
    assert not (proj_dir / ":memory:").exists()

    with pytest.raises(Exception, match="in-memory"):
        open_cache_connection(Path(":memory:"), allow_ddl=False)

    with _open_index(proj_dir, Path("specs"), db_path=Path(":memory:")) as idx:
        idx.sync(force=True)
        assert idx.eidos_dir == specs_dir.resolve()
        assert idx.db_path == Path(":memory:")
        assert not (cwd_dir / ":memory:").exists()


def test_advisory_db_lock_releases_process_lock_on_mkdir_error() -> None:
    bad_db = Path("/dev/null/eidos_cannot_mkdir/index.db")
    lock_path = _db_lock_path(bad_db)

    t1_exc: list[BaseException] = []

    def _thread1() -> None:
        try:
            with _advisory_db_lock(bad_db):
                pass  # pragma: no cover
        except OSError as exc:
            t1_exc.append(exc)

    t1 = threading.Thread(target=_thread1)
    t1.start()
    t1.join(timeout=5.0)
    assert len(t1_exc) == 1

    acquired_on_t2: list[bool] = []

    def _thread2() -> None:
        plock = _get_process_db_lock(lock_path)
        got = plock.acquire(blocking=False)
        acquired_on_t2.append(got)
        if got:
            plock.release()

    t2 = threading.Thread(target=_thread2)
    t2.start()
    t2.join(timeout=5.0)
    assert acquired_on_t2 == [True]


def test_force_sync_atomic_wal_isolation_and_strict_rollback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo_force_atomic"
    eidos_dir = _bootstrap_app_repo(repo)
    write_text(repo / "src" / "core.py", "def run_core() -> int:\n    return 1\n")
    write_text(
        eidos_dir / "architecture" / "components" / "core.md",
        "---\n"
        "type: tech/component\n"
        "id: CMP-CORE\n"
        "title: Core\n"
        "container: CNT-APP\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "source_path: src/core.py\n"
        "---\n"
        "# Core\n",
    )

    db_path = eidos_dir / ".cache" / "index.db"
    with _open_index(repo, eidos_dir, db_path=db_path) as idx:
        idx.sync()
        conn = idx._get_connection()
        pre_entities = conn.execute("SELECT COUNT(*) FROM entities;").fetchone()[0]
        pre_symbols = conn.execute("SELECT COUNT(*) FROM code_symbols;").fetchone()[0]
        assert pre_entities >= 4
        assert pre_symbols >= 1

        # 1. WAL reader isolation during force=True rebuild (observed inside is_dirty right after DELETE FROM)
        reader_counts: list[int] = []
        orig_is_dirty = idx.is_dirty

        def _spy_is_dirty() -> tuple[bool, list[Path], list[Path]]:
            ro = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            try:
                cnt = ro.execute("SELECT COUNT(*) FROM entities;").fetchone()[0]
                reader_counts.append(int(cnt))
            finally:
                ro.close()
            return orig_is_dirty()

        monkeypatch.setattr(idx, "is_dirty", _spy_is_dirty)
        idx.sync(force=True)
        monkeypatch.setattr(idx, "is_dirty", orig_is_dirty)
        assert reader_counts == [pre_entities], f"WAL reader saw empty/partial DB mid-force-sync: {reader_counts}"

        # 2. strict=True duplicate ID error rolls back ALL 13 DELETE FROM statements cleanly
        write_text(
            eidos_dir / "architecture" / "components" / "core_dup.md",
            "---\n"
            "type: tech/component\n"
            "id: CMP-CORE\n"
            "title: Duplicate Core\n"
            "container: CNT-APP\n"
            "domain: DOM-CORE\n"
            "status: active\n"
            "source_path: src/core.py\n"
            "---\n"
            "# Duplicate Core\n",
        )
        with pytest.raises(ValueError, match="Duplicate entity ID 'CMP-CORE'"):
            idx.sync(force=True, strict=True)

        assert conn.execute("SELECT COUNT(*) FROM entities;").fetchone()[0] == pre_entities
        assert conn.execute("SELECT COUNT(*) FROM code_symbols;").fetchone()[0] == pre_symbols


# ===========================================================================
# 2. Index Sync, Ownership Reconciliation, FTS & Co-Change
# ===========================================================================


def test_explicit_test_binding_in_package_path_retains_code_test_classification(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    ed = _write_system_spec(repo / "eidos")
    inv_verify = inv_id("AUTH-VERIFY")
    write_text(
        ed / "architecture" / "containers" / "core.md",
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/core\n---\n# Core\n",
    )
    write_text(
        ed / "architecture" / "containers" / "billing.md",
        "---\ntype: tech/container\nid: CNT-BILLING\ntitle: Billing\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/billing\n---\n# Billing\n",
    )
    cap_path = write_text(
        ed / "capabilities" / "auth.md",
        "---\ntype: product/capability\nid: CAP-AUTH\ntitle: Auth\nstatus: active\n"
        "technical:\n"
        "  containers: [CNT-CORE]\n"
        "  invariants:\n"
        f"    - id: {inv_verify}\n"
        "      rule: Auth verification passes\n"
        "      test_binding: src/core/verify_auth.py::check_auth\n"
        "---\n# Auth\n",
    )
    write_text(repo / "src" / "core" / "service.py", "def run_core() -> int:\n    return 1\n")
    write_text(repo / "src" / "billing" / "ledger.py", "def record_entry() -> int:\n    return 42\n")
    write_text(
        repo / "src" / "core" / "verify_auth.py",
        "from src.billing.ledger import record_entry\n\n"
        "def check_auth():\n"
        f"    # {inv_verify}\n"
        "    assert record_entry() == 42\n",
    )

    with _open_index(repo, ed) as idx:
        idx.sync(force=True)
        conn = idx._get_connection()

        doc_type = conn.execute(
            "SELECT doc_type FROM indexed_files WHERE rel_path = 'src/core/verify_auth.py';"
        ).fetchone()
        assert doc_type is not None and doc_type["doc_type"] == "code/test"

        # No production import edge or code_coupling from the test_binding file
        prod_edges = conn.execute(
            "SELECT source_id, target_id, provenance FROM edges "
            "WHERE source_id = 'CNT-CORE' AND target_id = 'CNT-BILLING' AND rel_type = 'depends_on';"
        ).fetchall()
        assert prod_edges == []

        couplings = conn.execute("SELECT * FROM code_couplings WHERE src_file = 'src/core/verify_auth.py';").fetchall()
        assert couplings == []

        fts_syms = conn.execute("SELECT symbols FROM specs_fts WHERE entity_id = 'CNT-CORE';").fetchone()
        assert fts_syms is not None
        assert "verify_auth" not in fts_syms["symbols"]
        assert "check_auth" not in fts_syms["symbols"]
        assert "run_core" in fts_syms["symbols"]

        # Incremental demotion to code/source and re-promotion back to code/test
        write_text(
            cap_path,
            "---\ntype: product/capability\nid: CAP-AUTH\ntitle: Auth\nstatus: active\n"
            "technical:\n"
            "  containers: [CNT-CORE]\n"
            "---\n# Auth\n",
        )
        idx.sync()
        assert (
            conn.execute("SELECT doc_type FROM indexed_files WHERE rel_path = 'src/core/verify_auth.py';").fetchone()[
                "doc_type"
            ]
            == "code/source"
        )
        assert "check_auth" in conn.execute("SELECT symbols FROM specs_fts WHERE entity_id = 'CNT-CORE';").fetchone()[0]

        write_text(
            cap_path,
            "---\ntype: product/capability\nid: CAP-AUTH\ntitle: Auth\nstatus: active\n"
            "technical:\n"
            "  containers: [CNT-CORE]\n"
            "  invariants:\n"
            f"    - id: {inv_verify}\n"
            "      rule: Auth verification passes\n"
            "      test_binding: src/core/verify_auth.py::check_auth\n"
            "---\n# Auth\n",
        )
        idx.sync()
        assert (
            conn.execute("SELECT doc_type FROM indexed_files WHERE rel_path = 'src/core/verify_auth.py';").fetchone()[
                "doc_type"
            ]
            == "code/test"
        )
        assert (
            conn.execute(
                "SELECT 1 FROM edges WHERE source_id = 'CNT-CORE' AND target_id = 'CNT-BILLING' AND rel_type = 'depends_on';"
            ).fetchone()
            is None
        )
        fts_after = conn.execute("SELECT symbols FROM specs_fts WHERE entity_id = 'CNT-CORE';").fetchone()[0]
        assert "check_auth" not in fts_after
        assert "verify_auth" not in fts_after


def test_brace_glob_directory_source_path_resolution_health_and_restore(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    ed = _write_system_spec(repo / "eidos")
    write_text(
        ed / "architecture" / "containers" / "core.md",
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/{api,worker}\n---\n# Core\n",
    )
    write_text(repo / "src" / "api" / "app.py", "def handle_req() -> int:\n    return 200\n")
    write_text(repo / "src" / "worker" / "job.py", "def run_job() -> int:\n    return 1\n")

    with _open_index(repo, ed) as idx:
        idx.sync(force=True)
        conn = idx._get_connection()

        # 1. resolve_symbol_or_path_in_db resolves both planned and existing files inside brace-glob dirs
        assert [h["entity_id"] for h in resolve_symbol_or_path_in_db(conn, "src/api/new_file.py")] == ["CNT-CORE"]
        assert [h["entity_id"] for h in resolve_symbol_or_path_in_db(conn, "src/worker/next_job.py")] == ["CNT-CORE"]
        assert resolve_symbol_or_path_in_db(conn, "src/other/app.py") == []

        # 2. compute_governance_health counts files inside brace-glob dirs as owned (100% coverage)
        health = compute_governance_health(conn, repo, ed)
        assert health["source_ownership"]["total_code_files"] == 2
        assert health["source_ownership"]["owned_code_files"] == 2
        assert health["source_ownership"]["coverage_pct"] == 100.0
        assert health["source_ownership"]["unowned_files"] == []

        # 3. restore_code_mappings restores source_path rows for brace-glob directory owners
        conn.execute("DELETE FROM symbol_mappings WHERE entity_id = 'CNT-CORE' AND kind = 'source_path';")
        restore_code_mappings(conn, "CNT-CORE")
        restored = {
            r[0]
            for r in conn.execute(
                "SELECT symbol FROM symbol_mappings WHERE entity_id = 'CNT-CORE' AND kind = 'source_path';"
            ).fetchall()
        }
        assert restored == {"src/api/app.py", "src/worker/job.py"}


def test_incremental_specs_fts_updates_on_contract_ownership_transfer(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    ed = _write_system_spec(repo / "eidos")
    write_text(
        ed / "architecture" / "containers" / "api.md",
        "---\ntype: tech/container\nid: CNT-API\ntitle: API\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/api\n---\n# API\n",
    )
    write_text(
        repo / "src" / "api" / "protocols.py",
        "class PaymentGateway:\n    def execute_charge(self) -> bool:\n        return True\n",
    )

    with _open_index(repo, ed) as idx:
        idx.sync(force=True)
        conn = idx._get_connection()

        cnt_syms_initial = conn.execute("SELECT symbols FROM specs_fts WHERE entity_id = 'CNT-API';").fetchone()[0]
        assert "PaymentGateway" in cnt_syms_initial

        # Incrementally add tech/contract taking ownership of src/api/protocols.py
        ctr_path = write_text(
            ed / "architecture" / "contracts" / "ctr-api.md",
            "---\ntype: tech/contract\nid: CTR-API\ntitle: Gateway Contract\nstatus: active\n"
            "container: CNT-API\nprotocol: internal_python\n"
            "specification_file: src/api/protocols.py\n---\n# Gateway Contract\n",
        )
        idx.sync()

        cnt_syms_inc = conn.execute("SELECT symbols FROM specs_fts WHERE entity_id = 'CNT-API';").fetchone()[0]
        ctr_syms_inc = conn.execute("SELECT symbols FROM specs_fts WHERE entity_id = 'CTR-API';").fetchone()[0]
        assert "PaymentGateway" not in cnt_syms_inc
        assert "protocols" not in cnt_syms_inc
        assert "PaymentGateway" in ctr_syms_inc

        # Must match force=True rebuild identically
        idx.sync(force=True)
        cnt_syms_forced = conn.execute("SELECT symbols FROM specs_fts WHERE entity_id = 'CNT-API';").fetchone()[0]
        ctr_syms_forced = conn.execute("SELECT symbols FROM specs_fts WHERE entity_id = 'CTR-API';").fetchone()[0]
        assert cnt_syms_inc == cnt_syms_forced
        assert ctr_syms_inc == ctr_syms_forced

        # Incrementally release specification_file back to CNT-API
        write_text(
            ctr_path,
            "---\ntype: tech/contract\nid: CTR-API\ntitle: Gateway Contract\nstatus: active\n"
            "container: CNT-API\nprotocol: internal_python\n---\n# Gateway Contract\n",
        )
        idx.sync()
        cnt_syms_back = conn.execute("SELECT symbols FROM specs_fts WHERE entity_id = 'CNT-API';").fetchone()[0]
        ctr_syms_back = conn.execute("SELECT symbols FROM specs_fts WHERE entity_id = 'CTR-API';").fetchone()[0]
        assert "PaymentGateway" in cnt_syms_back
        assert "PaymentGateway" not in ctr_syms_back


def test_duplicate_id_resolution_and_id_swap_preserve_code_symbols(tmp_path: Path) -> None:
    repo = tmp_path / "repo_dup_swap"
    eidos_dir = _bootstrap_app_repo(repo)

    write_text(
        repo / "src" / "billing.py",
        "def compute_invoice_total(amount: int) -> int:\n"
        "    return apply_tax_rate(amount)\n\n"
        "def apply_tax_rate(v: int) -> int:\n"
        "    return v + 1\n",
    )
    write_text(
        repo / "src" / "shipping.py",
        "def calculate_parcel_fee(weight: int) -> int:\n"
        "    return helper_fee(weight)\n\n"
        "def helper_fee(w: int) -> int:\n"
        "    return w * 2\n",
    )

    comp_a = write_text(
        eidos_dir / "architecture" / "components" / "comp_a.md",
        "---\ntype: tech/component\nid: CMP-DUP\ntitle: Duplicate A\ncontainer: CNT-APP\n"
        "domain: DOM-CORE\nstatus: active\nsource_path: src/billing.py\n---\n# Duplicate A\n",
    )
    comp_b = write_text(
        eidos_dir / "architecture" / "components" / "comp_b.md",
        "---\ntype: tech/component\nid: CMP-DUP\ntitle: Duplicate B\ncontainer: CNT-APP\n"
        "domain: DOM-CORE\nstatus: active\nsource_path: src/billing.py\n---\n# Duplicate B\n",
    )

    with _open_index(repo, eidos_dir) as idx:
        stats1 = idx.sync()
        assert stats1.duplicate_id_collisions
        conn = idx._get_connection()

        # Trigger A: Resolve duplicate ID by renaming comp_a -> CMP-SHIP (moving to shipping.py)
        write_text(
            comp_a,
            "---\ntype: tech/component\nid: CMP-SHIP\ntitle: Shipping\ncontainer: CNT-APP\n"
            "domain: DOM-CORE\nstatus: active\nsource_path: src/shipping.py\n---\n# Shipping\n",
        )
        stats2 = idx.sync()
        assert not stats2.duplicate_id_collisions
        assert idx.is_dirty()[0] is False

        dup_syms = {
            r[0]
            for r in conn.execute(
                "SELECT symbol FROM code_symbols WHERE entity_id = 'CMP-DUP' AND file_path = 'src/billing.py' AND kind = 'function';"
            ).fetchall()
        }
        assert {"compute_invoice_total", "apply_tax_rate"} <= dup_syms
        dup_refs = {
            r[0]
            for r in conn.execute(
                "SELECT referenced_symbol FROM symbol_references WHERE entity_id = 'CMP-DUP' AND source_file = 'src/billing.py';"
            ).fetchall()
        }
        assert "apply_tax_rate" in dup_refs

        # Trigger B: Swap IDs + source paths between comp_a and comp_b in a single sync
        write_text(
            comp_a,
            "---\ntype: tech/component\nid: CMP-DUP\ntitle: Swapped Billing\ncontainer: CNT-APP\n"
            "domain: DOM-CORE\nstatus: active\nsource_path: src/billing.py\n---\n# Swapped Billing\n",
        )
        write_text(
            comp_b,
            "---\ntype: tech/component\nid: CMP-SHIP\ntitle: Swapped Shipping\ncontainer: CNT-APP\n"
            "domain: DOM-CORE\nstatus: active\nsource_path: src/shipping.py\n---\n# Swapped Shipping\n",
        )
        stats3 = idx.sync()
        assert not stats3.duplicate_id_collisions
        assert idx.is_dirty()[0] is False

        billing_syms = {
            r[0]
            for r in conn.execute(
                "SELECT symbol FROM code_symbols WHERE entity_id = 'CMP-DUP' AND file_path = 'src/billing.py' AND kind = 'function';"
            ).fetchall()
        }
        shipping_syms = {
            r[0]
            for r in conn.execute(
                "SELECT symbol FROM code_symbols WHERE entity_id = 'CMP-SHIP' AND file_path = 'src/shipping.py' AND kind = 'function';"
            ).fetchall()
        }
        assert {"compute_invoice_total", "apply_tax_rate"} <= billing_syms
        assert {"calculate_parcel_fee", "helper_fee"} <= shipping_syms
        billing_refs = {
            r[0]
            for r in conn.execute(
                "SELECT referenced_symbol FROM symbol_references WHERE entity_id = 'CMP-DUP' AND source_file = 'src/billing.py';"
            ).fetchall()
        }
        shipping_refs = {
            r[0]
            for r in conn.execute(
                "SELECT referenced_symbol FROM symbol_references WHERE entity_id = 'CMP-SHIP' AND source_file = 'src/shipping.py';"
            ).fetchall()
        }
        assert "apply_tax_rate" in billing_refs
        assert "helper_fee" in shipping_refs


def test_deleting_spec_does_not_resurrect_excluded_or_nested_code(tmp_path: Path) -> None:
    repo = tmp_path / "repo_del_excl"
    eidos_dir = _bootstrap_app_repo(repo)
    write_text(repo / "src" / "ephemeral.py", "def ephemeral_token_xyz() -> int:\n    return 7\n")
    write_text(repo / "subproj" / "mod.py", "def nested_sub_token_abc() -> int:\n    return 9\n")

    spec_eph = write_text(
        eidos_dir / "architecture" / "components" / "ephemeral.md",
        "---\ntype: tech/component\nid: CMP-EPH\ntitle: Ephemeral\ncontainer: CNT-APP\n"
        "domain: DOM-CORE\nstatus: active\nsource_path:\n  - src/ephemeral.py\n  - subproj/mod.py\n---\n# Ephemeral\n",
    )

    with _open_index(repo, eidos_dir) as idx:
        idx.sync()
        conn = idx._get_connection()
        indexed_before = {r[0] for r in conn.execute("SELECT rel_path FROM indexed_files;").fetchall()}
        assert {"src/ephemeral.py", "subproj/mod.py"} <= indexed_before

        # Simultaneously delete spec_eph, exclude src/ephemeral.py, and turn subproj/ into a nested subproject
        spec_eph.unlink()
        write_text(eidos_dir / "eidos.yaml", "workspace:\n  exclude:\n    - src/ephemeral.py\n")
        _write_system_spec(repo / "subproj" / "eidos", system_id="SYS-SUB", title="Nested")

        idx.sync()
        indexed_after = {r[0] for r in conn.execute("SELECT rel_path FROM indexed_files;").fetchall()}
        fts_after = {r[0] for r in conn.execute("SELECT rel_path FROM file_tokens_fts;").fetchall()}
        assert "src/ephemeral.py" not in indexed_after
        assert "subproj/mod.py" not in indexed_after
        assert "src/ephemeral.py" not in fts_after
        assert "subproj/mod.py" not in fts_after
        assert idx.is_dirty()[0] is False


def test_active_code_ownership_beats_deprecated_and_retired_components(tmp_path: Path) -> None:
    repo = tmp_path / "repo_ownership"
    eidos_dir = _bootstrap_app_repo(repo)
    write_text(repo / "src" / "api" / "handler.py", "def handle() -> None:\n    pass\n")
    write_text(repo / "src" / "core" / "engine.py", "def run_engine() -> None:\n    pass\n")
    write_text(repo / "legacy" / "old.py", "def old_fn() -> None:\n    pass\n")

    write_text(
        eidos_dir / "architecture" / "containers" / "api.md",
        "---\ntype: tech/container\nid: CNT-API\ntitle: Active API Container\ncontainer_type: service\n"
        "runtime: python\ndomain: DOM-CORE\nstatus: active\nsource_path: src/api\n---\n# Active API Container\n",
    )
    write_text(
        eidos_dir / "architecture" / "components" / "old_handler.md",
        "---\ntype: tech/component\nid: CMP-OLD-HANDLER\ntitle: Deprecated Handler\ncontainer: CNT-API\n"
        "domain: DOM-CORE\nstatus: deprecated\nsource_path: src/api/handler.py\n---\n# Deprecated Handler\n",
    )
    write_text(
        eidos_dir / "architecture" / "components" / "retired_engine.md",
        "---\ntype: tech/component\nid: CMP-RET-ENGINE\ntitle: Retired Engine\ncontainer: CNT-APP\n"
        "domain: DOM-CORE\nstatus: retired\nsource_path: src/core/engine.py\n---\n# Retired Engine\n",
    )
    write_text(
        eidos_dir / "architecture" / "components" / "active_engine.md",
        "---\ntype: tech/component\nid: CMP-ACTIVE-ENGINE\ntitle: Active Engine\ncontainer: CNT-APP\n"
        "domain: DOM-CORE\nstatus: active\nsource_path: src/core/**\n---\n# Active Engine\n",
    )
    write_text(
        eidos_dir / "architecture" / "components" / "legacy_only.md",
        "---\ntype: tech/component\nid: CMP-LEGACY-ONLY\ntitle: Legacy Only\ncontainer: CNT-APP\n"
        "domain: DOM-CORE\nstatus: retired\nsource_path: legacy/old.py\n---\n# Legacy Only\n",
    )

    with _open_index(repo, eidos_dir) as idx:
        idx.sync()
        resolver = _CodeOwnershipResolver(idx._get_connection())

        # Active container beats deprecated component literal source_path
        assert resolver.resolve("src/api/handler.py") == "CNT-API"
        assert resolver.owners("src/api/handler.py") == ["CNT-API"]

        # Active component glob beats retired component literal source_path
        assert resolver.resolve("src/core/engine.py") == "CMP-ACTIVE-ENGINE"
        assert resolver.owners("src/core/engine.py") == ["CMP-ACTIVE-ENGINE"]

        # Fallback to inactive component when no active entity owns the path
        assert resolver.resolve("legacy/old.py") == "CMP-LEGACY-ONLY"
        assert resolver.owners("legacy/old.py") == ["CMP-LEGACY-ONLY"]


def test_spec_edges_resolve_relative_refs_from_source_file_path(tmp_path: Path) -> None:
    repo = tmp_path / "repo_rel_edges"
    eidos_dir = _bootstrap_app_repo(repo)
    write_text(
        eidos_dir / "design" / "web" / "system.md",
        "---\ntype: design/system\nid: DS-WEB\ntitle: Web Design System\nstatus: active\n---\n# Web Design System\n",
    )
    write_text(
        eidos_dir / "design" / "web" / "client.md",
        "---\ntype: design/client\nid: CLT-WEB\ntitle: Web Client\ncontainer: CNT-APP\n"
        "design_system: ./system.md\nstatus: active\n---\n# Web Client\n",
    )
    write_text(
        eidos_dir / "domains" / "auth" / "domain.md",
        "---\ntype: product/domain\nid: DOM-AUTH\ntitle: Auth Domain\nstatus: active\n---\n# Auth Domain\n",
    )
    write_text(
        eidos_dir / "domains" / "billing" / "domain.md",
        "---\ntype: product/domain\nid: DOM-BILLING\ntitle: Billing Domain\nstatus: active\n---\n# Billing Domain\n",
    )
    write_text(
        eidos_dir / "domains" / "billing" / "capabilities" / "invoicing.md",
        "---\ntype: product/capability\nid: CAP-INV\ntitle: Invoicing\n"
        "domain: ../domain.md\nstatus: active\n---\n# Invoicing\n",
    )

    with _open_index(repo, eidos_dir) as idx:
        idx.sync()
        conn = idx._get_connection()
        edges = {
            (r[0], r[1], r[2]) for r in conn.execute("SELECT source_id, target_id, rel_type FROM edges;").fetchall()
        }
        assert ("CLT-WEB", "DS-WEB", "styled_by") in edges
        assert ("CLT-WEB", "SYS-TEST", "styled_by") not in edges
        assert ("CAP-INV", "DOM-BILLING", "realizes") in edges
        assert ("CAP-INV", "DOM-AUTH", "realizes") not in edges


def test_workspace_tests_exclude_under_tests_dir_stays_clean(tmp_path: Path) -> None:
    repo = tmp_path / "repo_tests_excl"
    eidos_dir = _bootstrap_app_repo(repo)
    write_text(repo / "src" / "app.py", "def app_main() -> int:\n    return 1\n")
    write_text(repo / "tests" / "test_app.py", "def test_app_ok():\n    assert True\n")
    write_text(repo / "tests" / "fixtures" / "helper.py", "def fixture_helper():\n    return 99\n")

    # Phase 1: sync with tests.exclude already active
    write_text(eidos_dir / "eidos.yaml", "workspace:\n  tests:\n    exclude:\n      - tests/fixtures/**\n")
    with _open_index(repo, eidos_dir) as idx:
        idx.sync()
        conn = idx._get_connection()
        rows = dict(conn.execute("SELECT rel_path, doc_type FROM indexed_files;").fetchall())
        assert rows.get("tests/test_app.py") == "code/test"
        assert "tests/fixtures/helper.py" not in rows
        assert idx.is_dirty() == (False, [], [])

        # Subsequent read must NOT resurrect tests/fixtures/helper.py as code/source
        idx._last_synced_check = 0.0
        idx.find_symbol("app_main")
        rows_after_read = dict(conn.execute("SELECT rel_path, doc_type FROM indexed_files;").fetchall())
        assert "tests/fixtures/helper.py" not in rows_after_read

        # Phase 2: remove exclude -> indexed as code/test -> re-add exclude -> cleanly pruned and stays clean
        write_text(eidos_dir / "eidos.yaml", "workspace:\n  tests:\n    exclude: []\n")
        idx.sync()
        assert (
            conn.execute("SELECT doc_type FROM indexed_files WHERE rel_path = 'tests/fixtures/helper.py';").fetchone()[
                0
            ]
            == "code/test"
        )

        write_text(eidos_dir / "eidos.yaml", "workspace:\n  tests:\n    exclude:\n      - tests/fixtures/**\n")
        idx.sync()
        assert (
            conn.execute("SELECT doc_type FROM indexed_files WHERE rel_path = 'tests/fixtures/helper.py';").fetchone()
            is None
        )
        assert idx.is_dirty() == (False, [], [])


def test_git_cochange_ignores_custom_eidos_dir(tmp_path: Path) -> None:
    repo = tmp_path / "repo_cochange"
    specs_dir = _bootstrap_app_repo(repo, eidos_subdir="specs")
    dot_spec_dir = repo / ".spec"
    dot_spec_dir.mkdir(parents=True, exist_ok=True)
    outside_specs = tmp_path / "external_specs"
    outside_specs.mkdir(parents=True, exist_ok=True)

    # 1. Direct unit checks on _resolve_eidos_rel_prefix and _is_static_ignored_cochange_path
    assert _resolve_eidos_rel_prefix(repo, specs_dir) == "specs/"
    assert _resolve_eidos_rel_prefix(repo, dot_spec_dir) == ".spec/"
    assert _resolve_eidos_rel_prefix(repo, Path("docs/specs")) == "docs/specs/"
    assert _resolve_eidos_rel_prefix(repo, outside_specs) is None
    assert _resolve_eidos_rel_prefix(repo, repo) is None
    assert _resolve_eidos_rel_prefix(repo, None) is None

    for rel_path, ed, expected in (
        ("specs/architecture/components/a.md", specs_dir, True),
        (".spec/system.md", dot_spec_dir, True),
        ("specs_helper.py", specs_dir, False),
        ("src/a.py", specs_dir, False),
        ("eidos/system.md", specs_dir, True),
    ):
        assert (
            _is_static_ignored_cochange_path(
                rel_path, repo, eidos_dir=ed, repo_config=None, ws_exclude=(), nested_prefixes=()
            )
            is expected
        ), rel_path

    # 2. End-to-end Git co-change sync with custom specs/ eidos_dir excludes specs/* from co-change tables
    init_git_repo(repo)
    write_text(
        specs_dir / "architecture" / "components" / "comp_a.md",
        "---\ntype: tech/component\nid: CMP-A\ntitle: Comp A\ncontainer: CNT-APP\ndomain: DOM-CORE\n"
        "status: active\nsource_path: src/a.py\n---\n# Comp A\n",
    )
    write_text(
        specs_dir / "architecture" / "components" / "comp_b.md",
        "---\ntype: tech/component\nid: CMP-B\ntitle: Comp B\ncontainer: CNT-APP\ndomain: DOM-CORE\n"
        "status: active\nsource_path: src/b.py\n---\n# Comp B\n",
    )
    for i in range(6):
        write_text(repo / "src" / "a.py", f"def fn_a_{i}() -> int:\n    return {i}\n")
        write_text(repo / "src" / "b.py", f"def fn_b_{i}() -> int:\n    return {i}\n")
        write_text(
            specs_dir / "architecture" / "components" / "comp_a.md",
            "---\ntype: tech/component\nid: CMP-A\ntitle: Comp A\ncontainer: CNT-APP\ndomain: DOM-CORE\n"
            f"status: active\nsource_path: src/a.py\n---\n# Comp A\n\nRevision {i}.\n",
        )
        commit_all(repo, f"coedit {i}")

    with _memory_index_conn() as conn:
        res = sync_git_cochange(conn, repo, eidos_dir=specs_dir, min_commits_floor=2)
        assert res["mode"] == "full_rebuild"
        file_commits = {r[0] for r in conn.execute("SELECT file_path FROM git_file_commits;").fetchall()}
        pairs = {(r[0], r[1]) for r in conn.execute("SELECT file_a, file_b FROM git_cochange_pairs;").fetchall()}

        assert {"src/a.py", "src/b.py"} <= file_commits
        assert not any(fp.startswith("specs/") for fp in file_commits), file_commits
        assert ("src/a.py", "src/b.py") in pairs
        assert not any(a.startswith("specs/") or b.startswith("specs/") for a, b in pairs), pairs


# ===========================================================================
# 3. Path Containment, Symlinks, Test Bindings & Monorepo Isolation
# ===========================================================================


def test_spec_path_containment_rejects_escapes_placeholders_and_exclusions(tmp_path: Path) -> None:
    outside_file = write_text(tmp_path / "outside_secret.py", "SECRET_TOKEN = 'leaked_secret_xyz'\n")
    repo = tmp_path / "repo_containment"
    eidos_dir = _bootstrap_app_repo(repo)
    write_text(
        eidos_dir / "eidos.yaml",
        "workspace:\n  exclude:\n    - generated/**\n  tests:\n    exclude:\n      - tests/excluded_test.py\n",
    )
    write_text(repo / "src" / "valid.py", "def valid_fn() -> int:\n    return 42\n")
    write_text(repo / "src" / "app" / "[locale]" / "page.tsx", "export function LocalePage() { return null; }\n")
    write_text(repo / "generated" / "gen.py", "def generated_fn() -> None:\n    pass\n")
    inv_valid = inv_id("VALID-001")
    inv_excl = inv_id("EXCL-001")
    inv_leak = inv_id("LEAK-001")
    inv_tbd = inv_id("TBD-001")
    inv_na = inv_id("NA-001")
    inv_none = inv_id("NONE-001")
    write_text(repo / "tests" / "test_valid.py", f"def test_ok():\n    # {inv_valid}\n    assert True\n")
    write_text(repo / "tests" / "excluded_test.py", f"def test_excl():\n    # {inv_excl}\n    assert True\n")

    write_text(
        eidos_dir / "architecture" / "components" / "evil.md",
        "---\ntype: tech/component\nid: CMP-EVIL\ntitle: Evil Paths\ncontainer: CNT-APP\n"
        "domain: DOM-CORE\nstatus: active\n"
        "source_path:\n"
        "  - ../outside_secret.py\n"
        f"  - {outside_file.as_posix()}\n"
        "  - TBD\n"
        "  - N/A\n"
        "  - None\n"
        "  - generated/gen.py\n"
        "  - ./src/valid.py\n"
        "  - src/app/[locale]/page.tsx\n"
        "invariants:\n"
        f"  - id: {inv_leak}\n    rule: Escape binding\n    test_binding: ../outside_secret.py::test_leak\n"
        f"  - id: {inv_tbd}\n    rule: Placeholder TBD\n    test_binding: TBD\n"
        f"  - id: {inv_na}\n    rule: Placeholder NA\n    test_binding: N/A\n"
        f"  - id: {inv_none}\n    rule: Placeholder None\n    test_binding: None\n"
        f"  - id: {inv_excl}\n    rule: Excluded test\n    test_binding: tests/excluded_test.py::test_excl\n"
        f"  - id: {inv_valid}\n    rule: Valid test\n    test_binding: ./tests/test_valid.py::test_ok\n"
        "---\n# Evil Paths\n",
    )
    write_text(
        eidos_dir / "architecture" / "contracts" / "evil_ctr.md",
        "---\ntype: tech/contract\nid: CTR-EVIL\ntitle: Evil Contract\ncontainer: CNT-APP\n"
        "protocol: openapi\nstatus: active\nspecification_file: ../outside_secret.py\n---\n# Evil Contract\n",
    )

    with _open_index(repo, eidos_dir) as idx:
        idx.sync()
        conn = idx._get_connection()

        sm_symbols = {r[0] for r in conn.execute("SELECT symbol FROM symbol_mappings;").fetchall()}
        assert not any("outside_secret" in s for s in sm_symbols)
        assert not ({"TBD", "N/A", "None", "generated/gen.py", "tests/excluded_test.py"} & sm_symbols)
        assert "src/valid.py" in sm_symbols
        assert "src/app/[locale]/page.tsx" in sm_symbols
        assert "tests/test_valid.py" in sm_symbols

        indexed_paths = {r[0] for r in conn.execute("SELECT rel_path FROM indexed_files;").fetchall()}
        assert not any("outside_secret" in p for p in indexed_paths)
        assert "generated/gen.py" not in indexed_paths
        assert "tests/excluded_test.py" not in indexed_paths
        assert "src/app/[locale]/page.tsx" in indexed_paths

        assert idx.is_dirty() == (False, [], [])

        # Defense-in-depth: legacy DB rows with escaping literals do not cause dirty loops
        with conn:
            conn.execute(
                "INSERT OR IGNORE INTO symbol_mappings VALUES ('../outside_secret.py', 'CMP-EVIL', 'source_path');"
            )
            conn.execute(
                "INSERT OR IGNORE INTO symbol_mappings VALUES (?, 'CMP-EVIL', 'test_binding');",
                (outside_file.as_posix(),),
            )
        assert idx.is_dirty() == (False, [], [])


def test_spec_path_glob_escape_abs_unc_bindings_and_tracked_symlink_dirty_sync(tmp_path: Path) -> None:
    """Absolute/UNC test_binding rejection, glob `..` symlink-escape containment, and tracked symlink dirty sync."""
    outside_dir = tmp_path / "outside_secret"
    write_text(outside_dir / "leak.py", "SECRET = 1\n")

    repo = tmp_path / "repo_sec_tracked_sym"
    eidos_dir = _bootstrap_app_repo(repo)
    write_text(repo / "src" / "valid.py", "def valid_fn() -> int:\n    return 1\n")
    write_text(repo / "src" / "app" / "[locale]" / "page.tsx", "export function Page() { return null; }\n")
    write_text(repo / "other" / "real_mod.py", "def tracked_target() -> int:\n    return 1\n")
    (repo / "extra").mkdir(parents=True, exist_ok=True)
    alias_symlink = repo / "extra" / "alias_mod.py"
    alias_symlink.symlink_to(repo / "other" / "real_mod.py")
    (repo / "src" / "escape_link").symlink_to(outside_dir)

    write_text(
        eidos_dir / "architecture" / "components" / "sec_test.md",
        "---\ntype: tech/component\nid: CMP-SEC\ntitle: Security Paths\ncontainer: CNT-APP\n"
        "domain: DOM-CORE\nstatus: active\n"
        "source_path:\n"
        "  - src/escape_link/../outside_secret/*.py\n"
        "  - src/escape_link/../outside_secret/leak.py\n"
        "  - src/sub/../valid.py\n"
        "  - src/app/[locale]/page.tsx\n"
        "  - src/valid.py\n"
        "invariants:\n"
        f"  - id: {inv_id('ABS-TB-001')}\n"
        "    rule: Reject absolute POSIX binding\n"
        "    test_binding: /etc/passwd::test_foo\n"
        f"  - id: {inv_id('UNC-TB-001')}\n"
        "    rule: Reject UNC binding\n"
        '    test_binding: "\\\\\\\\server\\\\share\\\\test.py::test_x"\n'
        "---\n# Security Paths\n",
    )

    with _open_index(repo, eidos_dir) as idx:
        idx.sync()
        conn = idx._get_connection()

        sm_rows = conn.execute("SELECT symbol, kind FROM symbol_mappings;").fetchall()
        sm_syms = {str(r[0]) for r in sm_rows}
        assert not any("passwd" in s for s in sm_syms), sm_rows
        assert not any("server" in s for s in sm_syms), sm_rows
        assert not any(".." in s.split("/") for s in sm_syms), sm_rows
        assert not any("outside_secret" in s for s in sm_syms), sm_rows
        assert "src/app/[locale]/page.tsx" in sm_syms
        assert "src/valid.py" in sm_syms
        assert idx.is_dirty() == (False, [], [])

        # Tracked non-.md symlink outside top_code_dirs queues symlink path & clears dirty cleanly
        with conn:
            conn.execute(
                "INSERT OR REPLACE INTO indexed_files (rel_path, mtime, sha256, doc_type, doc_id) "
                "VALUES ('extra/alias_mod.py', 0.0, 'stale_sha', 'code/source', '');"
            )
        dirty, to_update, deleted = idx.is_dirty()
        assert dirty is True
        assert deleted == []
        assert any(p.as_posix().endswith("/extra/alias_mod.py") for p in to_update), to_update
        assert not any(p.as_posix().endswith("/other/real_mod.py") for p in to_update), to_update

        idx.sync()
        assert idx.is_dirty() == (False, [], [])
        row_alias = conn.execute("SELECT sha256 FROM indexed_files WHERE rel_path = 'extra/alias_mod.py';").fetchone()
        assert row_alias is not None and row_alias[0] != "stale_sha"


def test_code_symlink_containment_broken_loops_and_excluded_nested_targets(tmp_path: Path) -> None:
    outside_file = write_text(tmp_path / "outside_secret.py", "SECRET_KEY = 'do-not-index'\n")
    repo = tmp_path / "repo_code_symlinks"
    eidos_dir = _bootstrap_app_repo(repo)
    write_text(eidos_dir / "eidos.yaml", "workspace:\n  exclude:\n    - generated/**\n")

    valid_src = write_text(repo / "src" / "app.py", "def run_app() -> int:\n    return 1\n")
    real_shared = write_text(repo / "shared" / "util.py", "def shared_util() -> int:\n    return 2\n")
    gen_file = write_text(repo / "generated" / "gen_mod.py", "def gen_fn() -> int:\n    return 3\n")
    nested_file = write_text(repo / "subproj" / "nested_mod.py", "def nested_fn() -> int:\n    return 4\n")
    _write_system_spec(repo / "subproj" / "eidos", system_id="SYS-SUB", title="Nested Subproj")
    write_text(repo / "tests" / "test_ok.py", "def test_ok():\n    assert True\n")

    # Symlinks inside src/ and tests/
    valid_alias = repo / "src" / "valid_alias.py"
    valid_alias.symlink_to(real_shared)

    escape_link = repo / "src" / "escape_link.py"
    escape_link.symlink_to(outside_file)

    broken_link = repo / "src" / "broken_link.py"
    broken_link.symlink_to(repo / "src" / "nonexistent_target.py")

    loop_a = repo / "src" / "loop_a.py"
    loop_b = repo / "src" / "loop_b.py"
    os.symlink("loop_b.py", loop_a)
    os.symlink("loop_a.py", loop_b)

    excl_target_link = repo / "src" / "excl_target_link.py"
    excl_target_link.symlink_to(gen_file)

    nested_target_link = repo / "src" / "nested_target_link.py"
    nested_target_link.symlink_to(nested_file)

    broken_test_link = repo / "tests" / "test_broken_link.py"
    broken_test_link.symlink_to(repo / "tests" / "missing_test_target.py")

    # Direct unit tests for _resolve_contained_code_file
    root_res = repo.resolve()
    ws_excl = ("generated/**",)
    nested_prefs = ("subproj/",)
    assert _resolve_contained_code_file(valid_src, root_res, ws_exclude=ws_excl, nested_prefixes=nested_prefs) == (
        valid_src.resolve(),
        "src/app.py",
    )
    assert _resolve_contained_code_file(valid_alias, root_res, ws_exclude=ws_excl, nested_prefixes=nested_prefs) == (
        real_shared.resolve(),
        "shared/util.py",
    )
    for bad_link in (escape_link, broken_link, loop_a, excl_target_link, nested_target_link):
        assert (
            _resolve_contained_code_file(bad_link, root_res, ws_exclude=ws_excl, nested_prefixes=nested_prefs) is None
        )

    comp_spec = write_text(
        eidos_dir / "architecture" / "components" / "core.md",
        "---\ntype: tech/component\nid: CMP-CORE\ntitle: Core\ncontainer: CNT-APP\n"
        "domain: DOM-CORE\nstatus: active\nsource_path: src\n---\n# Core\n",
    )

    with _open_index(repo, eidos_dir) as idx:
        idx.sync()
        conn = idx._get_connection()
        indexed_paths = {r[0] for r in conn.execute("SELECT rel_path FROM indexed_files;").fetchall()}

        assert {"src/app.py", "src/valid_alias.py", "tests/test_ok.py"} <= indexed_paths
        for forbidden in (
            "src/escape_link.py",
            "src/broken_link.py",
            "src/loop_a.py",
            "src/loop_b.py",
            "src/excl_target_link.py",
            "src/nested_target_link.py",
            "tests/test_broken_link.py",
            "generated/gen_mod.py",
            "subproj/nested_mod.py",
        ):
            assert forbidden not in indexed_paths, indexed_paths

        assert idx.is_dirty() == (False, [], [])

        # Incremental spec update triggers reconcile_code_ownership without crashing on broken/looping symlinks
        write_text(comp_spec, comp_spec.read_text(encoding="utf-8") + "\nAdditional note.\n")
        idx.sync()
        assert idx.is_dirty() == (False, [], [])
        indexed_reconciled = {r[0] for r in conn.execute("SELECT rel_path FROM indexed_files;").fetchall()}
        assert "src/valid_alias.py" in indexed_reconciled
        assert "shared/util.py" not in indexed_reconciled

        # Direct dirty_state injection still skips excluded/nested/escape/broken symlinks
        idx.sync(dirty_state=(True, [excl_target_link, nested_target_link, escape_link, broken_link], []))
        indexed_after = {r[0] for r in conn.execute("SELECT rel_path FROM indexed_files;").fetchall()}
        for skipped in (
            "src/excl_target_link.py",
            "src/nested_target_link.py",
            "src/escape_link.py",
            "src/broken_link.py",
        ):
            assert skipped not in indexed_after


def test_parse_test_binding_and_governance_health_reject_abs_unc_escape(tmp_path: Path) -> None:
    repo = tmp_path / "repo_tb_sec"
    eidos_dir = _bootstrap_app_repo(repo)
    write_text(eidos_dir / "eidos.yaml", "workspace:\n  tests:\n    exclude:\n      - tests/excluded_test.py\n")
    write_text(repo / "src" / "prod.py", "def critical_logic() -> int:\n    return 42\n")
    inv_valid = inv_id("TB-VALID-001")
    write_text(repo / "tests" / "test_valid.py", f"def test_ok():\n    # {inv_valid}\n    assert True\n")
    write_text(repo / "tests" / "excluded_test.py", "def test_excl():\n    assert True\n")

    # 1. Unit checks on parse_test_binding
    for bad_tb in (
        "/etc/passwd::test_foo",
        "/tests/test_valid.py::test_ok",
        "/src/prod.py::test_hijack",
        r"\\server\share\test.py::test_unc",
        "//server/share/test.py::test_unc_posix",
        r"C:\tests\test_win.py::test_win",
        "C:/tests/test_win.py::test_win",
        ".//etc/passwd::test_dot_slash",
        "TBD",
        "N/A",
        "None",
    ):
        assert parse_test_binding(bad_tb) is None, bad_tb
        assert parse_test_binding(bad_tb, allow_bare_file=True) is None, bad_tb

    assert parse_test_binding("/etc/passwd", allow_bare_file=True) is None
    assert parse_test_binding(r"\\server\share\test.py", allow_bare_file=True) is None
    assert parse_test_binding("C:/tests/test_win.py", allow_bare_file=True) is None

    assert parse_test_binding("tests/test_valid.py::test_ok") == ("tests/test_valid.py", "test_ok")
    assert parse_test_binding("./tests/test_valid.py::test_ok") == ("tests/test_valid.py", "test_ok")
    assert parse_test_binding(r"tests\sub\test_valid.py::TestCls::test_m") == (
        "tests/sub/test_valid.py",
        "TestCls::test_m",
    )
    assert parse_test_binding("./tests/test_valid.py", allow_bare_file=True) == ("tests/test_valid.py", "")

    # 2. Unit checks on is_test_binding_path_allowed
    assert is_test_binding_path_allowed(".//etc/passwd", repo, eidos_dir=eidos_dir)[0] is False
    assert is_test_binding_path_allowed("../outside.py", repo, eidos_dir=eidos_dir)[0] is False
    assert is_test_binding_path_allowed("tests/excluded_test.py", repo, eidos_dir=eidos_dir)[0] is False
    assert is_test_binding_path_allowed("tests/test_valid.py", repo, eidos_dir=eidos_dir)[0] is True

    # 3. End-to-end sync + _declared_invariant_test_binding_files + compute_governance_health
    write_text(
        eidos_dir / "domains" / "core" / "capabilities" / "cap_tb.md",
        "---\ntype: product/capability\nid: CAP-TB-SEC\ntitle: Test Binding Security\n"
        "domain: DOM-CORE\nstatus: active\n"
        "technical:\n  containers: [CNT-APP]\n  invariants:\n"
        f"    - id: {inv_id('TB-HIJACK')}\n"
        "      rule: Absolute path targeting in-repo prod file must not hijack classification\n"
        "      test_binding: /src/prod.py::test_hijack\n"
        f"    - id: {inv_id('TB-ABS')}\n"
        "      rule: Reject POSIX absolute binding\n"
        "      test_binding: /etc/passwd::test_abs\n"
        f"    - id: {inv_id('TB-UNC')}\n"
        "      rule: Reject UNC binding\n"
        '      test_binding: "\\\\\\\\server\\\\share\\\\test.py::test_unc"\n'
        f"    - id: {inv_id('TB-WIN')}\n"
        "      rule: Reject Windows drive binding\n"
        '      test_binding: "C:/tests/test_win.py::test_win"\n'
        f"    - id: {inv_id('TB-ESC')}\n"
        "      rule: Reject parent escape binding\n"
        "      test_binding: ../outside.py::test_rel_escape\n"
        f"    - id: {inv_id('TB-EXCL')}\n"
        "      rule: Reject excluded test file binding\n"
        "      test_binding: tests/excluded_test.py::test_excl\n"
        f"    - id: {inv_valid}\n"
        "      rule: Accept valid repo-relative test binding\n"
        "      test_binding: ./tests/test_valid.py::test_ok\n"
        "---\n# Test Binding Security\n",
    )

    with _open_index(repo, eidos_dir) as idx:
        idx.sync()
        conn = idx._get_connection()

        # src/prod.py must remain code/source (not reclassified to code/test by /src/prod.py::test_hijack!)
        prod_row = conn.execute("SELECT doc_type FROM indexed_files WHERE rel_path = 'src/prod.py';").fetchone()
        assert prod_row is not None and prod_row[0] == "code/source"

        assert _declared_invariant_test_binding_files(conn, repo, eidos_dir=eidos_dir) == {"tests/test_valid.py"}

        health = compute_governance_health(conn, repo, eidos_dir)
        assert health["capabilities"]["total_invariants"] == 7
        assert health["capabilities"]["bound_invariants"] == 1
        assert health["capabilities"]["with_bound_invariants"] == 1


def test_validate_contained_spec_path_stepwise_symlink_and_normalization(tmp_path: Path) -> None:
    outside_dir = tmp_path / "outside_dir"
    write_text(outside_dir / "secret.py", "SECRET = 1\n")

    repo = tmp_path / "repo_spec_paths"
    write_text(repo / "src" / "core" / "app.py", "def app() -> None:\n    pass\n")
    write_text(repo / "src" / "app" / "[locale]" / "page.tsx", "export default function Page() { return null; }\n")
    write_text(repo / "generated" / "gen.py", "X = 1\n")
    write_text(repo / "subproj" / "mod.py", "Y = 2\n")

    (repo / "src" / "parent_link").symlink_to(tmp_path)
    (repo / "src" / "escape_link").symlink_to(outside_dir)
    os.symlink("loop_dir", repo / "src" / "loop_dir")

    root_res = repo.resolve()

    # Rejects all .. segments, direct symlink escapes, symlink loops, and escape-and-reenter paths
    for bad_glob in (
        "src/escape_link/../outside_dir/*.py",
        "src/escape_link/*.py",
        "src/*/../../etc/passwd",
        "src/sub/../core/*.py",
        "src/loop_dir/*.py",
        f"src/parent_link/{repo.name}/src/core/*.py",
    ):
        assert _validate_contained_spec_path(bad_glob, root_res, allow_glob=True) is None, bad_glob
    assert (
        _validate_contained_spec_path(f"src/parent_link/{repo.name}/src/core/app.py", root_res, allow_glob=False)
        is None
    )

    # Collapses redundant '.' and '//' segments cleanly while preserving literal [segment] routes and globs
    assert _validate_contained_spec_path("src/./core/*.py", root_res, allow_glob=True) == "src/core/*.py"
    assert _validate_contained_spec_path("src/app/[locale]/page.tsx", root_res, allow_glob=True) == (
        "src/app/[locale]/page.tsx"
    )
    assert _validate_contained_spec_path("src/app/[locale]/*.tsx", root_res, allow_glob=True) == (
        "src/app/[locale]/*.tsx"
    )
    assert _validate_contained_spec_path("src//app/[locale]/*.tsx", root_res, allow_glob=True) == (
        "src/app/[locale]/*.tsx"
    )
    assert _validate_contained_spec_path("src/app/[[...slug]]/page.tsx", root_res, allow_glob=True) == (
        "src/app/[[...slug]]/page.tsx"
    )

    # Enforces nested_prefixes (with or without trailing slash) and ws_exclude without false prefix collisions
    assert (
        _validate_contained_spec_path("subproj/mod.py", root_res, allow_glob=True, nested_prefixes=("subproj",)) is None
    )
    assert (
        _validate_contained_spec_path("subproj2/mod.py", root_res, allow_glob=True, nested_prefixes=("subproj",))
        == "subproj2/mod.py"
    )
    assert (
        _validate_contained_spec_path("generated/*.py", root_res, allow_glob=True, ws_exclude=("generated/**",)) is None
    )


def test_monorepo_subproject_test_binding_isolation_and_governance_health(tmp_path: Path) -> None:
    repo = tmp_path / "repo_mono_iso"
    eidos_dir = _bootstrap_app_repo(repo)
    write_text(repo / "src" / "app.py", "def run() -> int:\n    return 1\n")

    # Independent nested subproject under services/billing/
    _write_system_spec(repo / "services" / "billing" / "eidos", system_id="SYS-BILL", title="Billing Subproject")
    inv_nested_fn = inv_id("NESTED-FUNC-01")
    inv_nested_bare = inv_id("NESTED-BARE-02")
    inv_link_to_nested = inv_id("LINK-NESTED-03")
    inv_nested_link_root = inv_id("NESTED-LINK-04")
    inv_root_ok = inv_id("ROOT-VALID-05")

    nested_test = write_text(
        repo / "services" / "billing" / "tests" / "test_bill.py",
        f"def test_bill():\n    # {inv_nested_fn} {inv_nested_bare} {inv_link_to_nested}\n    assert True\n",
    )
    root_test = write_text(
        repo / "tests" / "test_root.py",
        f"def test_root_ok():\n    # {inv_root_ok} {inv_nested_link_root}\n    assert True\n",
    )

    # Symlink vectors crossing the monorepo boundary in both directions
    (repo / "tests" / "link_to_billing.py").symlink_to(nested_test)
    (repo / "services" / "billing" / "tests" / "link_to_root.py").symlink_to(root_test)

    write_text(
        eidos_dir / "domains" / "core" / "capabilities" / "iso.md",
        "---\ntype: product/capability\nid: CAP-ISO\ntitle: Isolation Check\n"
        "domain: DOM-CORE\nstatus: active\n"
        "technical:\n  containers: [CNT-APP]\n  invariants:\n"
        f"    - id: {inv_nested_fn}\n"
        "      rule: Nested subproject test_binding file::func must be rejected\n"
        "      test_binding: services/billing/tests/test_bill.py::test_bill\n"
        f"    - id: {inv_nested_bare}\n"
        "      rule: Nested subproject bare test_binding must be rejected\n"
        "      test_binding: services/billing/tests/test_bill.py\n"
        f"    - id: {inv_link_to_nested}\n"
        "      rule: Root symlink targeting nested subproject test must be rejected\n"
        "      test_binding: tests/link_to_billing.py::test_bill\n"
        f"    - id: {inv_nested_link_root}\n"
        "      rule: Nested symlink targeting root test must be rejected\n"
        "      test_binding: services/billing/tests/link_to_root.py::test_root_ok\n"
        f"    - id: {inv_root_ok}\n"
        "      rule: Root test binding must be accepted and verified\n"
        "      test_binding: tests/test_root.py::test_root_ok\n"
        "---\n# Isolation Check\n",
    )

    with _open_index(repo, eidos_dir) as idx:
        idx.sync()
        conn = idx._get_connection()

        # Root sync must never insert nested subproject test files into any index table
        for table, col in (
            ("indexed_files", "rel_path"),
            ("symbol_mappings", "symbol"),
            ("code_symbols", "file_path"),
            ("symbol_references", "source_file"),
            ("test_binding_cache", "file_path"),
            ("file_tokens_fts", "rel_path"),
        ):
            leaked = [
                r[0]
                for r in conn.execute(f"SELECT {col} FROM {table};").fetchall()
                if str(r[0]).startswith("services/billing/") or str(r[0]) == "tests/link_to_billing.py"
            ]
            assert leaked == [], f"Leaked nested subproject rows in {table}.{col}: {leaked}"

        leaked_edges = [
            (r[0], r[1])
            for r in conn.execute("SELECT source_id, target_id FROM edges WHERE rel_type = 'asserts';").fetchall()
            if str(r[0]).startswith("services/billing/") or str(r[0]).startswith("tests/link_to_billing.py")
        ]
        assert leaked_edges == [], f"Leaked asserts edges from nested subproject: {leaked_edges}"

        for bad_inv in (inv_nested_fn, inv_nested_bare, inv_link_to_nested, inv_nested_link_root):
            row = conn.execute("SELECT data_json FROM entities WHERE id = ?;", (bad_inv,)).fetchone()
            assert row is not None
            data = parse_json_dict(row[0])
            assert data["has_test_coverage"] is False, (bad_inv, data)
            assert data["matching_tests"] == [], (bad_inv, data)

        ok_row = conn.execute("SELECT data_json FROM entities WHERE id = ?;", (inv_root_ok,)).fetchone()
        assert ok_row is not None
        ok_data = parse_json_dict(ok_row[0])
        assert ok_data["has_test_coverage"] is True
        assert ok_data["matching_tests"] == ["tests/test_root.py::test_root_ok"]

        assert _declared_invariant_test_binding_files(conn, repo, eidos_dir=eidos_dir) == {"tests/test_root.py"}

        health = compute_governance_health(conn, repo, eidos_dir)
        assert health["capabilities"]["total_invariants"] == 5
        assert health["capabilities"]["bound_invariants"] == 1
        assert health["capabilities"]["with_bound_invariants"] == 1
        assert idx.is_dirty() == (False, [], [])


def test_newly_nested_subproject_evicts_prior_test_binding_state(tmp_path: Path) -> None:
    repo = tmp_path / "repo_mono_migrate"
    eidos_dir = _bootstrap_app_repo(repo)
    inv_pay = inv_id("PAY-MIG-01")
    write_text(
        repo / "services" / "payments" / "tests" / "test_pay.py",
        f"def test_pay():\n    # {inv_pay}\n    assert True\n",
    )
    write_text(
        eidos_dir / "domains" / "core" / "capabilities" / "pay.md",
        "---\ntype: product/capability\nid: CAP-PAY-MIG\ntitle: Payments\n"
        "domain: DOM-CORE\nstatus: active\n"
        "technical:\n  containers: [CNT-APP]\n  invariants:\n"
        f"    - id: {inv_pay}\n"
        "      rule: Payments test binding\n"
        "      test_binding: services/payments/tests/test_pay.py::test_pay\n"
        "---\n# Payments\n",
    )

    with _open_index(repo, eidos_dir) as idx:
        idx.sync()
        conn = idx._get_connection()
        before_data = parse_json_dict(
            conn.execute("SELECT data_json FROM entities WHERE id = ?;", (inv_pay,)).fetchone()[0]
        )
        assert before_data["has_test_coverage"] is True

        # Promote services/payments/ into an independent nested Eidos subproject
        _write_system_spec(repo / "services" / "payments" / "eidos", system_id="SYS-PAY", title="Payments Subproject")
        dirty, _, deleted = idx.is_dirty()
        assert dirty is True
        assert Path("services/payments/tests/test_pay.py") in deleted

        idx.sync()
        after_data = parse_json_dict(
            conn.execute("SELECT data_json FROM entities WHERE id = ?;", (inv_pay,)).fetchone()[0]
        )
        assert after_data["has_test_coverage"] is False
        assert after_data["matching_tests"] == []
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM symbol_mappings WHERE symbol = 'services/payments/tests/test_pay.py';"
            ).fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM test_binding_cache WHERE file_path = 'services/payments/tests/test_pay.py';"
            ).fetchone()[0]
            == 0
        )
        assert compute_governance_health(conn, repo, eidos_dir)["capabilities"]["bound_invariants"] == 0


def test_spec_path_resolver_rejects_ambiguous_and_broken_relative_refs(tmp_path: Path) -> None:
    # 1. Multi-domain / colliding-basename repo
    repo = tmp_path / "repo_spec_ambig"
    eidos_dir = _bootstrap_app_repo(repo)
    write_text(
        eidos_dir / "domains" / "auth" / "domain.md",
        "---\ntype: product/domain\nid: DOM-AUTH\ntitle: Auth\nstatus: active\n---\n# Auth\n",
    )
    write_text(
        eidos_dir / "domains" / "billing" / "domain.md",
        "---\ntype: product/domain\nid: DOM-BILLING\ntitle: Billing\nstatus: active\n---\n# Billing\n",
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "api.md",
        "---\ntype: tech/container\nid: CNT-API\ntitle: API\ncontainer_type: service\nruntime: python\n"
        "domain: DOM-AUTH\nstatus: active\n---\n# API\n",
    )
    write_text(
        eidos_dir / "architecture" / "contracts" / "api.md",
        "---\ntype: tech/contract\nid: CTR-API\ntitle: API Contract\ncontainer: CNT-API\nprotocol: rest_http\n"
        "status: active\n---\n# API Contract\n",
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "unique-worker.md",
        "---\ntype: tech/container\nid: CNT-WORKER\ntitle: Worker\ncontainer_type: worker\nruntime: python\n"
        "domain: DOM-BILLING\nstatus: active\n---\n# Worker\n",
    )
    write_text(
        eidos_dir / "design" / "systems" / "web" / "system.md",
        "---\ntype: design/system\nid: DS-WEB\ntitle: Web DS\nstatus: active\n---\n# Web DS\n",
    )
    write_text(
        eidos_dir / "domains" / "billing" / "capabilities" / "ambig.md",
        "---\ntype: product/capability\nid: CAP-AMBIG\ntitle: Ambiguous\ndomain: domain.md\nstatus: active\n---\n# Ambig\n",
    )
    write_text(
        eidos_dir / "design" / "mobile" / "client.md",
        "---\ntype: design/client\nid: CLT-BROKEN-DOT\ntitle: Mobile\ncontainer: CNT-API\n"
        "design_system: ./system.md\nstatus: active\n---\n# Mobile\n",
    )

    with _open_index(repo, eidos_dir) as idx:
        idx.sync()
        conn = idx._get_connection()
        resolver = build_spec_path_resolver(conn)

        # Ambiguous bare filenames & ambiguous stripped ../ MUST stay unresolved
        assert resolver("domain.md") == "domain.md"
        assert resolver("api.md") == "api.md"
        assert resolver("../domain.md") == "../domain.md"
        assert resolver("../system.md") == "../system.md"

        # Valid explicit relative paths resolve accurately via source_file_path
        assert resolver("../domain.md", source_file_path="eidos/domains/billing/capabilities/ambig.md") == "DOM-BILLING"
        assert resolver("./system.md", source_file_path="eidos/design/systems/web/client.md") == "DS-WEB"

        # Broken explicit relative ./system.md MUST NOT fall back to eidos/system.md (SYS-TEST)
        assert resolver("./system.md", source_file_path="eidos/design/mobile/client.md") == "./system.md"

        # Unique shorthand and exact/qualified paths STILL resolve cleanly
        assert resolver("unique-worker.md") == "CNT-WORKER"
        assert resolver("../containers/unique-worker.md") == "CNT-WORKER"
        assert resolver("containers/api.md") == "CNT-API"
        assert resolver("contracts/api.md") == "CTR-API"
        assert resolver("eidos/architecture/containers/api.md") == "CNT-API"
        assert resolver("architecture/containers/api.md") == "CNT-API"
        assert resolver("./architecture/containers/api.md") == "CNT-API"

        edges = {
            (r[0], r[1], r[2]) for r in conn.execute("SELECT source_id, target_id, rel_type FROM edges;").fetchall()
        }
        assert not any(src == "CAP-AMBIG" and rel == "realizes" for src, _, rel in edges), edges
        assert not any(src == "CLT-BROKEN-DOT" and rel == "styled_by" for src, _, rel in edges), edges

        # Direct SQL verification of _resolve_and_prune_dangling_spec_edges on both target_id and source_id
        with conn:
            conn.executemany(
                "INSERT OR REPLACE INTO edges (source_id, target_id, rel_type, provenance, evidence) "
                "VALUES (?, ?, ?, 'declared_spec', 'test');",
                [
                    ("CAP-AMBIG", "domain.md", "realizes"),
                    ("domain.md", "CAP-AMBIG", "implements"),
                    ("CAP-AMBIG", "unique-worker.md", "implements"),
                    ("unique-worker.md", "DOM-BILLING", "realizes"),
                    ("CAP-AMBIG", "domains/billing/domain.md", "realizes"),
                    ("CNT-API", "GET /v1/health", "consumes_api"),
                ],
            )
            _resolve_and_prune_dangling_spec_edges(conn)

        after_edges = {
            (r[0], r[1], r[2]) for r in conn.execute("SELECT source_id, target_id, rel_type FROM edges;").fetchall()
        }
        assert ("CAP-AMBIG", "DOM-AUTH", "realizes") not in after_edges
        assert ("CAP-AMBIG", "DOM-CORE", "realizes") not in after_edges
        assert ("DOM-AUTH", "CAP-AMBIG", "implements") not in after_edges
        assert ("DOM-CORE", "CAP-AMBIG", "implements") not in after_edges
        assert ("CAP-AMBIG", "CNT-WORKER", "implements") in after_edges
        assert ("CNT-WORKER", "DOM-BILLING", "realizes") in after_edges
        assert ("CAP-AMBIG", "DOM-BILLING", "realizes") in after_edges
        assert ("CNT-API", "GET /v1/health", "consumes_api") in after_edges

    # 2. Single-domain repo: broken ../domain.md MUST NOT fall back to the sole unrelated domain.md!
    single_repo = tmp_path / "repo_single_domain"
    single_ed = _write_system_spec(single_repo / "eidos", system_id="SYS-ONE", title="Single")
    write_text(
        single_ed / "domains" / "auth" / "domain.md",
        "---\ntype: product/domain\nid: DOM-AUTH\ntitle: Auth\nstatus: active\n---\n# Auth\n",
    )
    write_text(
        single_ed / "domains" / "payments" / "capabilities" / "checkout.md",
        "---\ntype: product/capability\nid: CAP-CHECKOUT\ntitle: Checkout\ndomain: ../domain.md\nstatus: active\n---\n# Checkout\n",
    )
    with _open_index(single_repo, single_ed) as idx_single:
        idx_single.sync()
        conn_s = idx_single._get_connection()
        resolver_s = build_spec_path_resolver(conn_s)
        assert (
            resolver_s("../domain.md", source_file_path="eidos/domains/payments/capabilities/checkout.md")
            == "../domain.md"
        )
        realizes_targets = [
            r[0]
            for r in conn_s.execute(
                "SELECT target_id FROM edges WHERE source_id = 'CAP-CHECKOUT' AND rel_type = 'realizes';"
            ).fetchall()
        ]
        assert realizes_targets == [], f"Broken ../domain.md fabricated edge: {realizes_targets}"


def test_spec_markdown_symlink_containment_and_broken_symlink_pruning(tmp_path: Path) -> None:
    outside_spec = write_text(
        tmp_path / "outside_secret.md",
        "---\ntype: product/domain\nid: DOM-OUTSIDE\ntitle: Secret Outside\nstatus: active\n---\n# Secret\n",
    )
    outside_dir = tmp_path / "outside_specs_dir"
    write_text(
        outside_dir / "leaked.md",
        "---\ntype: product/domain\nid: DOM-LEAK-DIR\ntitle: Leaked Dir\nstatus: active\n---\n# Leaked\n",
    )

    repo = tmp_path / "repo_spec_symlinks"
    eidos_dir = _bootstrap_app_repo(repo)
    repo_outside_eidos = write_text(
        repo / "notes.md",
        "---\ntype: product/domain\nid: DOM-NOTES\ntitle: Repo Root Notes\nstatus: active\n---\n# Notes\n",
    )
    payments_spec = write_text(
        eidos_dir / "domains" / "payments" / "domain.md",
        "---\ntype: product/domain\nid: DOM-PAYMENTS\ntitle: Payments Domain\nstatus: active\n---\n# Payments\n",
    )
    write_text(
        eidos_dir / "domains" / "payments" / "capabilities" / "pay.md",
        "---\ntype: product/capability\nid: CAP-PAY\ntitle: Pay\ndomain: DOM-PAYMENTS\nstatus: active\n---\n# Pay\n",
    )

    esc_outside = eidos_dir / "domains" / "esc_outside.md"
    esc_outside.symlink_to(outside_spec)

    esc_repo = eidos_dir / "domains" / "esc_repo.md"
    esc_repo.symlink_to(repo_outside_eidos)

    (eidos_dir / "domains" / "ext_dir").symlink_to(outside_dir)
    (eidos_dir / "parent_link").symlink_to(tmp_path)

    broken_link = eidos_dir / "domains" / "broken.md"
    broken_link.symlink_to(eidos_dir / "domains" / "does_not_exist.md")

    loop_a = eidos_dir / "domains" / "loop_a.md"
    loop_b = eidos_dir / "domains" / "loop_b.md"
    os.symlink("loop_b.md", loop_a)
    os.symlink("loop_a.md", loop_b)

    (eidos_dir / "domains" / "dir_as_md.md").symlink_to(eidos_dir / "domains" / "payments")

    with _open_index(repo, eidos_dir) as idx:
        idx.sync()
        conn = idx._get_connection()

        indexed_paths = {r[0] for r in conn.execute("SELECT rel_path FROM indexed_files;").fetchall()}
        entity_ids = {r[0] for r in conn.execute("SELECT id FROM entities;").fetchall()}

        assert {"SYS-TEST", "DOM-CORE", "CNT-APP", "DOM-PAYMENTS", "CAP-PAY"} <= entity_ids
        assert "eidos/domains/payments/domain.md" in indexed_paths

        for forbidden_id in ("DOM-OUTSIDE", "DOM-LEAK-DIR", "DOM-NOTES"):
            assert forbidden_id not in entity_ids, entity_ids
        for forbidden_path in (
            "eidos/domains/esc_outside.md",
            "eidos/domains/esc_repo.md",
            "eidos/domains/ext_dir/leaked.md",
            "eidos/domains/broken.md",
            "eidos/domains/loop_a.md",
            "eidos/domains/loop_b.md",
            "eidos/domains/dir_as_md.md",
        ):
            assert forbidden_path not in indexed_paths, indexed_paths

        assert idx.is_dirty() == (False, [], [])

        # Direct dirty_state injection rejects escaping/reentering/broken spec symlinks
        reenter_spec = eidos_dir / "parent_link" / repo.name / "eidos" / "system.md"
        idx.sync(dirty_state=(True, [esc_outside, esc_repo, broken_link, loop_a, reenter_spec, outside_spec], []))
        entity_ids_after_inject = {r[0] for r in conn.execute("SELECT id FROM entities;").fetchall()}
        assert "DOM-OUTSIDE" not in entity_ids_after_inject
        assert "DOM-NOTES" not in entity_ids_after_inject
        assert "eidos/parent_link" not in " ".join(
            r[0] for r in conn.execute("SELECT rel_path FROM indexed_files;").fetchall()
        )

        # Replace previously synced payments/domain.md with a BROKEN symlink -> prunes ghost entity/edges/FTS
        payments_spec.unlink()
        payments_spec.symlink_to(eidos_dir / "domains" / "payments" / "deleted_target.md")

        dirty, to_upd, deleted = idx.is_dirty()
        assert dirty is True and to_upd == [] and Path("eidos/domains/payments/domain.md") in deleted

        idx.sync()
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM indexed_files WHERE rel_path = 'eidos/domains/payments/domain.md';"
            ).fetchone()[0]
            == 0
        )
        assert conn.execute("SELECT COUNT(*) FROM entities WHERE id = 'DOM-PAYMENTS';").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM specs_fts WHERE entity_id = 'DOM-PAYMENTS';").fetchone()[0] == 0
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM file_tokens_fts WHERE rel_path = 'eidos/domains/payments/domain.md';"
            ).fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM edges WHERE target_id = 'DOM-PAYMENTS' OR source_id = 'DOM-PAYMENTS';"
            ).fetchone()[0]
            == 0
        )
        assert idx.is_dirty() == (False, [], [])

        # Restore payments/domain.md as a real file -> cleanly re-indexed
        payments_spec.unlink()
        write_text(
            payments_spec,
            "---\ntype: product/domain\nid: DOM-PAYMENTS\ntitle: Payments Restored\nstatus: active\n---\n# Payments\n",
        )
        idx.sync()
        assert conn.execute("SELECT COUNT(*) FROM entities WHERE id = 'DOM-PAYMENTS';").fetchone()[0] == 1
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM edges WHERE source_id = 'CAP-PAY' AND target_id = 'DOM-PAYMENTS';"
            ).fetchone()[0]
            == 1
        )

        # Replace synced payments/domain.md with an ESCAPING symlink -> prunes cleanly
        payments_spec.unlink()
        payments_spec.symlink_to(outside_spec)
        dirty_esc, _, deleted_esc = idx.is_dirty()
        assert dirty_esc is True and Path("eidos/domains/payments/domain.md") in deleted_esc
        idx.sync()
        assert conn.execute("SELECT COUNT(*) FROM entities WHERE id = 'DOM-PAYMENTS';").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM entities WHERE id = 'DOM-OUTSIDE';").fetchone()[0] == 0
        assert idx.is_dirty() == (False, [], [])


def test_workspace_tests_include_dir_symlink_no_dirty_loop_or_duplicates(tmp_path: Path) -> None:
    repo = tmp_path / "repo_test_inc_sym"
    eidos_dir = _bootstrap_app_repo(repo)
    write_text(repo / "src" / "app.py", "def run() -> int:\n    return 1\n")

    # 1. Valid intra-repo QA directory + symlink pointing to it
    real_qa = repo / "real_qa"
    write_text(real_qa / "test_foo.py", "def test_foo():\n    assert True\n")
    (repo / "qa_link").symlink_to(real_qa)

    # 2. Excluded directory + symlink pointing to it
    gen_qa = repo / "generated" / "qa"
    write_text(gen_qa / "test_gen.py", "def test_gen():\n    assert True\n")
    (repo / "gen_link").symlink_to(gen_qa)

    # 3. Lexical excluded symlink pointing to a non-excluded directory
    (repo / "excluded_link").symlink_to(real_qa)

    # 4. Nested subproject directory + symlink pointing inside it
    _write_system_spec(repo / "subproj" / "eidos", system_id="SYS-SUB", title="Sub")
    sub_qa = repo / "subproj" / "qa"
    write_text(sub_qa / "test_sub.py", "def test_sub():\n    assert True\n")
    (repo / "nested_link").symlink_to(sub_qa)

    # 5. Bounce-back parent symlink + symlinked subdirs nested inside real_qa
    (repo / "parent_link").symlink_to(tmp_path)
    (real_qa / "sub_gen_link").symlink_to(gen_qa)
    (real_qa / "sub_nested_link").symlink_to(sub_qa)

    write_text(
        eidos_dir / "eidos.yaml",
        "workspace:\n"
        "  exclude:\n"
        "    - generated/**\n"
        "    - excluded_link/**\n"
        "  tests:\n"
        "    include:\n"
        "      - qa_link/**\n"
        "      - gen_link/**\n"
        "      - excluded_link/**\n"
        "      - nested_link/**\n"
        f"      - parent_link/{repo.name}/real_qa/**\n",
    )

    nested_strs = {os.path.normpath(str((repo / "subproj").resolve()))}
    inc_dirs, inc_files = _extract_test_include_targets(
        repo,
        (
            "qa_link/**",
            "gen_link/**",
            "excluded_link/**",
            "nested_link/**",
            f"parent_link/{repo.name}/real_qa/**",
        ),
        nested_strs,
        ("generated/**", "excluded_link/**"),
    )
    assert inc_dirs == [os.path.normpath(str(real_qa.resolve()))]
    assert inc_files == []

    with _open_index(repo, eidos_dir) as idx:
        idx.sync()
        conn = idx._get_connection()
        indexed = {r[0]: r[1] for r in conn.execute("SELECT rel_path, doc_type FROM indexed_files;").fetchall()}

        assert indexed.get("real_qa/test_foo.py") == "code/test"
        for forbidden in (
            "qa_link/test_foo.py",
            "gen_link/test_gen.py",
            "generated/qa/test_gen.py",
            "excluded_link/test_foo.py",
            "nested_link/test_sub.py",
            "subproj/qa/test_sub.py",
            "real_qa/sub_gen_link/test_gen.py",
            "real_qa/sub_nested_link/test_sub.py",
        ):
            assert forbidden not in indexed, (forbidden, indexed)

        assert idx.is_dirty() == (False, [], [])
        assert idx.sync().was_clean is True


def test_reconcile_invariant_coverage_rejects_malformed_and_placeholder_bindings(tmp_path: Path) -> None:
    repo = tmp_path / "repo_malformed_tb"
    eidos_dir = _bootstrap_app_repo(repo)
    write_text(repo / "src" / "app.py", "def run() -> int:\n    return 1\n")

    inv_empty_sym = inv_id("MALFORMED-EMPTY-01")
    inv_tbd_sym = inv_id("MALFORMED-TBD-02")
    inv_na_sym = inv_id("MALFORMED-NA-03")
    inv_double_colon = inv_id("MALFORMED-DC-04")
    inv_non_test_empty = inv_id("MALFORMED-NONTEST-05")
    inv_valid_fn = inv_id("VALID-FN-06")
    inv_valid_bare = inv_id("VALID-BARE-07")

    write_text(
        repo / "tests" / "test_a.py",
        "def test_ok():\n"
        f"    # {inv_empty_sym} {inv_tbd_sym} {inv_na_sym} {inv_double_colon} {inv_valid_fn} {inv_valid_bare}\n"
        "    assert True\n",
    )
    write_text(
        repo / "custom" / "check_helper.py",
        f"def check_it():\n    # {inv_non_test_empty}\n    assert True\n",
    )

    write_text(
        eidos_dir / "domains" / "core" / "capabilities" / "cap_malformed.md",
        "---\ntype: product/capability\nid: CAP-MALFORMED\ntitle: Malformed Test Bindings\n"
        "domain: DOM-CORE\nstatus: active\n"
        "technical:\n  containers: [CNT-APP]\n  invariants:\n"
        f'    - id: {inv_empty_sym}\n      rule: "Reject empty symbol after ::"\n      test_binding: "tests/test_a.py::"\n'
        f'    - id: {inv_tbd_sym}\n      rule: Reject TBD symbol\n      test_binding: "tests/test_a.py::TBD"\n'
        f'    - id: {inv_na_sym}\n      rule: Reject N/A symbol\n      test_binding: "tests/test_a.py::N/A"\n'
        f'    - id: {inv_double_colon}\n      rule: "Reject empty segment in ::"\n      test_binding: "tests/test_a.py::Cls::"\n'
        f'    - id: {inv_non_test_empty}\n      rule: Malformed binding must not map file\n      test_binding: "custom/check_helper.py::"\n'
        f'    - id: {inv_valid_fn}\n      rule: "Valid file::func binding succeeds"\n      test_binding: "tests/test_a.py::test_ok"\n'
        f"    - id: {inv_valid_bare}\n      rule: Valid bare file binding succeeds\n      test_binding: tests/test_a.py\n"
        "---\n# Malformed Test Bindings\n",
    )

    with _open_index(repo, eidos_dir) as idx:
        idx.sync()
        conn = idx._get_connection()

        for bad_inv in (inv_empty_sym, inv_tbd_sym, inv_na_sym, inv_double_colon, inv_non_test_empty):
            row = conn.execute("SELECT data_json FROM entities WHERE id = ?;", (bad_inv,)).fetchone()
            assert row is not None
            data = parse_json_dict(row[0])
            assert data["has_test_coverage"] is False, (bad_inv, data)
            assert data["matching_tests"] == [], (bad_inv, data)

        assert (
            conn.execute("SELECT COUNT(*) FROM symbol_mappings WHERE symbol = 'custom/check_helper.py';").fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM test_binding_cache WHERE file_path = 'custom/check_helper.py';"
            ).fetchone()[0]
            == 0
        )

        for ok_inv in (inv_valid_fn, inv_valid_bare):
            row = conn.execute("SELECT data_json FROM entities WHERE id = ?;", (ok_inv,)).fetchone()
            assert row is not None
            data = parse_json_dict(row[0])
            assert data["has_test_coverage"] is True, (ok_inv, data)
            assert data["matching_tests"], (ok_inv, data)

        assert _declared_invariant_test_binding_files(conn, repo, eidos_dir=eidos_dir) == {"tests/test_a.py"}
        health = compute_governance_health(conn, repo, eidos_dir)
        assert health["capabilities"]["total_invariants"] == 7
        assert health["capabilities"]["bound_invariants"] == 2
        assert idx.is_dirty() == (False, [], [])


def test_test_binding_rejects_parent_traversal_and_bounce_back_symlinks(tmp_path: Path) -> None:
    outside_dir = tmp_path / "outside_tb"
    outside_dir.mkdir(parents=True)

    repo = tmp_path / "repo_tb_bounce"
    eidos_dir = _bootstrap_app_repo(repo)
    write_text(repo / "tests" / "test_a.py", "def test_ok():\n    assert True\n")
    write_text(eidos_dir / "eidos.yaml", "workspace:\n  tests:\n    exclude:\n      - tests/excluded.py\n")
    write_text(repo / "tests" / "excluded.py", "def test_excl():\n    assert True\n")

    (repo / "escape_dir").symlink_to(tmp_path)
    (outside_dir / "back_to_repo").symlink_to(repo)
    (repo / "tests" / "out_link").symlink_to(outside_dir)
    (repo / "tests" / "link_valid.py").symlink_to(repo / "tests" / "test_a.py")

    # 1. parse_test_binding rejects any '..' segment (both bare and file::sym, POSIX & Windows)
    for bad_tb in (
        "tests/../tests/test_a.py::test_ok",
        r"tests\..\tests\test_a.py::test_ok",
        f"escape_dir/../../{repo.name}/tests/test_a.py::test_ok",
        "../outside.py::test_ok",
        "./../outside.py::test_ok",
        "..::test_ok",
        ".::test_ok",
    ):
        assert parse_test_binding(bad_tb) is None, bad_tb
        assert parse_test_binding(bad_tb, allow_bare_file=True) is None, bad_tb

    for bad_bare in ("tests/../tests/test_a.py", "..", ".", "../outside.py"):
        assert parse_test_binding(bad_bare, allow_bare_file=True) is None, bad_bare

    assert parse_test_binding("./tests/test_a.py::test_ok") == ("tests/test_a.py", "test_ok")
    assert parse_test_binding("./tests/test_a.py", allow_bare_file=True) == ("tests/test_a.py", "")
    assert parse_test_binding("tests/[...doc-id]/test_a.py::test_ok") == ("tests/[...doc-id]/test_a.py", "test_ok")

    # 2. is_test_binding_path_allowed rejects '..' and step-wise escaping/bounce-back symlinks
    for bad_path in (
        "tests/../tests/test_a.py",
        r"tests\..\tests\test_a.py",
        f"escape_dir/../../{repo.name}/tests/test_a.py",
        f"escape_dir/{repo.name}/tests/test_a.py",
        "tests/out_link/back_to_repo/tests/test_a.py",
        "tests/./excluded.py",
        ".",
        "..",
    ):
        assert is_test_binding_path_allowed(bad_path, repo, eidos_dir=eidos_dir) == (False, None), bad_path

    ok_rel, abs_rel = is_test_binding_path_allowed("./tests/test_a.py", repo, eidos_dir=eidos_dir)
    assert ok_rel is True and abs_rel == (repo / "tests" / "test_a.py").resolve()
    ok_sym, abs_sym = is_test_binding_path_allowed("tests/link_valid.py", repo, eidos_dir=eidos_dir)
    assert ok_sym is True and abs_sym == (repo / "tests" / "test_a.py").resolve()


def test_component_source_path_intra_repo_symlink_stays_clean_post_sync(tmp_path: Path) -> None:
    outside_py = write_text(tmp_path / "outside_src.py", "SECRET = 1\n")
    repo = tmp_path / "repo_source_sym"
    eidos_dir = _bootstrap_app_repo(repo)
    write_text(eidos_dir / "eidos.yaml", "workspace:\n  exclude:\n    - generated/**\n")

    write_text(repo / "src" / "main.py", "def main() -> int:\n    return 0\n")
    real_mod = write_text(repo / "real_pkg" / "mod.py", "def compute() -> int:\n    return 42\n")
    gen_mod = write_text(repo / "generated" / "gen.py", "def gen() -> int:\n    return 1\n")
    _write_system_spec(repo / "subproj" / "eidos", system_id="SYS-SUB14", title="Sub14")
    sub_mod = write_text(repo / "subproj" / "sub.py", "def sub() -> int:\n    return 2\n")

    alias_dir = repo / "alias_pkg"
    alias_dir.mkdir(parents=True)
    (alias_dir / "link.py").symlink_to(real_mod)
    (alias_dir / "excl_link.py").symlink_to(gen_mod)
    (alias_dir / "nested_link.py").symlink_to(sub_mod)
    (alias_dir / "esc_link.py").symlink_to(outside_py)
    (repo / "generated" / "in_excl_link.py").symlink_to(real_mod)

    # Direct unit checks on _validate_contained_spec_path with preserve_symlink=True vs False
    root_res = repo.resolve()
    assert (
        _validate_contained_spec_path(
            "alias_pkg/link.py",
            root_res,
            allow_glob=False,
            preserve_symlink=True,
            ws_exclude=("generated/**",),
            nested_prefixes=("subproj/",),
        )
        == "alias_pkg/link.py"
    )
    assert (
        _validate_contained_spec_path(
            "alias_pkg/link.py",
            root_res,
            allow_glob=False,
            preserve_symlink=False,
            ws_exclude=("generated/**",),
            nested_prefixes=("subproj/",),
        )
        == "real_pkg/mod.py"
    )
    for bad_sp in (
        "alias_pkg/excl_link.py",
        "alias_pkg/nested_link.py",
        "alias_pkg/esc_link.py",
        "generated/in_excl_link.py",
    ):
        assert (
            _validate_contained_spec_path(
                bad_sp,
                root_res,
                allow_glob=False,
                preserve_symlink=True,
                ws_exclude=("generated/**",),
                nested_prefixes=("subproj/",),
            )
            is None
        ), bad_sp

    write_text(
        eidos_dir / "architecture" / "components" / "alias.md",
        "---\ntype: tech/component\nid: CMP-ALIAS\ntitle: Alias Component\ncontainer: CNT-APP\n"
        "domain: DOM-CORE\nstatus: active\nsource_path: alias_pkg/link.py\n---\n# Alias Component\n",
    )

    with _open_index(repo, eidos_dir) as idx:
        idx.sync()
        conn = idx._get_connection()

        alias_mappings = {
            (r[0], r[1])
            for r in conn.execute("SELECT symbol, kind FROM symbol_mappings WHERE entity_id = 'CMP-ALIAS';").fetchall()
        }
        assert ("alias_pkg/link.py", "source_path") in alias_mappings
        assert ("alias_pkg/link.py", "package_path") in alias_mappings
        assert ("alias_pkg/link.py", "owned_path") in alias_mappings
        assert not any(sym == "real_pkg/mod.py" for sym, _ in alias_mappings), alias_mappings

        indexed = {r[0]: r[1] for r in conn.execute("SELECT rel_path, doc_id FROM indexed_files;").fetchall()}
        assert indexed.get("alias_pkg/link.py") == "CMP-ALIAS"
        assert "real_pkg/mod.py" not in indexed

        assert idx.is_dirty() == (False, [], [])
        assert idx.sync().was_clean is True

        # Modifying the underlying file updates alias_pkg/link.py cleanly and returns to clean state
        write_text(real_mod, "def compute() -> int:\n    return 99\n")
        dirty, to_update, deleted = idx.is_dirty()
        assert dirty is True and deleted == []
        assert any(p.as_posix().endswith("alias_pkg/link.py") for p in to_update), to_update
        idx.sync()
        assert idx.is_dirty() == (False, [], [])


def test_monorepo_subproject_isolation_invariants_git_and_affected_tests(tmp_path: Path) -> None:
    """is_test_binding_path_allowed, vcs/invariants, project_git, drift, and affected_tests enforce nested isolation."""
    outside_test = write_text(tmp_path / "outside_mono_test.py", "def test_ext():\n    assert True\n")

    repo = tmp_path / "repo_mono_full"
    eidos_dir = _bootstrap_app_repo(repo)
    write_text(repo / "src" / "app.py", "def run() -> int:\n    return 1\n")

    billing_root = repo / "services" / "billing"
    billing_eidos = _bootstrap_app_repo(billing_root)
    inv_nested = inv_id("MONO-NESTED-01")
    inv_link = inv_id("MONO-LINK-02")
    inv_root = inv_id("MONO-ROOT-03")
    inv_billing_own = inv_id("MONO-BILL-OWN-04")

    nested_test = write_text(
        billing_root / "tests" / "test_bill.py",
        f"def test_bill():\n    # {inv_nested} {inv_link} {inv_billing_own}\n    assert True\n",
    )
    root_test = write_text(
        repo / "tests" / "test_root.py",
        f"def test_root_ok():\n    # {inv_root}\n    assert True\n",
    )

    (repo / "tests" / "link_to_billing.py").symlink_to(nested_test)
    (billing_root / "tests" / "link_to_root.py").symlink_to(root_test)
    (repo / "tests" / "link_outside.py").symlink_to(outside_test)

    write_text(
        eidos_dir / "domains" / "core" / "capabilities" / "mono_root.md",
        "---\ntype: product/capability\nid: CAP-MONO-ROOT\ntitle: Root Isolation\n"
        "domain: DOM-CORE\nstatus: active\n"
        "technical:\n  containers: [CNT-APP]\n  invariants:\n"
        f"    - id: {inv_nested}\n      rule: Nested subproject test binding rejected\n      test_binding: services/billing/tests/test_bill.py::test_bill\n"
        f"    - id: {inv_link}\n      rule: Symlink to nested subproject test binding rejected\n      test_binding: tests/link_to_billing.py::test_bill\n"
        f"    - id: {inv_root}\n      rule: Root test binding accepted\n      test_binding: tests/test_root.py::test_root_ok\n"
        "---\n# Root Isolation\n",
    )
    write_text(
        billing_eidos / "domains" / "core" / "capabilities" / "mono_bill.md",
        "---\ntype: product/capability\nid: CAP-MONO-BILL\ntitle: Billing Own\n"
        "domain: DOM-CORE\nstatus: active\n"
        "technical:\n  containers: [CNT-APP]\n  invariants:\n"
        f"    - id: {inv_billing_own}\n      rule: Subproject own test binding accepted\n      test_binding: tests/test_bill.py::test_bill\n"
        "---\n# Billing Own\n",
    )

    # 1. Direct is_test_binding_path_allowed checks (root vs subproject-scoped)
    assert is_test_binding_path_allowed("services/billing/tests/test_bill.py", repo, eidos_dir=eidos_dir) == (
        False,
        None,
    )
    assert is_test_binding_path_allowed("tests/link_to_billing.py", repo, eidos_dir=eidos_dir) == (False, None)
    assert is_test_binding_path_allowed("services/billing/tests/link_to_root.py", repo, eidos_dir=eidos_dir) == (
        False,
        None,
    )
    assert is_test_binding_path_allowed("tests/link_outside.py", repo, eidos_dir=eidos_dir) == (False, None)
    assert is_test_binding_path_allowed("tests/test_root.py", repo, eidos_dir=eidos_dir)[0] is True
    assert is_test_binding_path_allowed("tests/test_bill.py", billing_root, eidos_dir=billing_eidos)[0] is True

    # 2. Non-git get_tracked_files and discover_polyglot_test_files exclude nested & escaping symlinks
    nongit_tracked = set(get_tracked_files(repo, eidos_dir=eidos_dir))
    assert "tests/test_root.py" in nongit_tracked
    for forbidden in (
        "services/billing/tests/test_bill.py",
        "tests/link_to_billing.py",
        "tests/link_outside.py",
    ):
        assert forbidden not in nongit_tracked, (forbidden, nongit_tracked)
    nongit_tests = discover_polyglot_test_files(repo, eidos_dir=eidos_dir)
    assert "tests/test_root.py" in nongit_tests
    assert "tests/link_to_billing.py" not in nongit_tests
    assert "services/billing/tests/test_bill.py" not in nongit_tests

    # 3. Git-initialized repo: tracked + untracked symlinks to nested/outside also excluded
    init_git_repo(repo, commit_msg="initial monorepo")
    (repo / "tests" / "untracked_link_to_billing.py").symlink_to(nested_test)

    git_tracked = set(get_tracked_files(repo, eidos_dir=eidos_dir))
    assert "tests/test_root.py" in git_tracked
    for forbidden in (
        "services/billing/tests/test_bill.py",
        "tests/link_to_billing.py",
        "tests/untracked_link_to_billing.py",
        "tests/link_outside.py",
    ):
        assert forbidden not in git_tracked, (forbidden, git_tracked)

    git_tests = discover_polyglot_test_files(repo, eidos_dir=eidos_dir)
    assert "tests/test_root.py" in git_tests
    assert "tests/link_to_billing.py" not in git_tests
    assert "tests/untracked_link_to_billing.py" not in git_tests
    assert "services/billing/tests/test_bill.py" not in git_tests

    # 4. vcs/invariants.py & detect_drift reject nested/symlink bindings on root while verifying subproject own binding
    traces = {t.invariant_id: t for t in extract_invariants_and_verify(eidos_dir, repo)}
    assert traces[inv_nested].has_test_coverage is False
    assert traces[inv_link].has_test_coverage is False
    assert traces[inv_root].has_test_coverage is True
    assert traces[inv_root].matching_tests == ["tests/test_root.py::test_root_ok"]

    assert _verify_single_invariant(inv_nested, "services/billing/tests/test_bill.py::test_bill", repo, {}, {}) == []
    assert _verify_single_invariant(inv_link, "tests/link_to_billing.py::test_bill", repo, {}, {}) == []

    bill_traces = {t.invariant_id: t for t in extract_invariants_and_verify(billing_eidos, billing_root)}
    assert bill_traces[inv_billing_own].has_test_coverage is True
    assert bill_traces[inv_billing_own].matching_tests == ["tests/test_bill.py::test_bill"]

    root_drift = detect_drift(repo, uncommitted=True, eidos_dir=eidos_dir)
    uncovered_root_ids = {inv.invariant_id for inv in root_drift.uncovered_invariants}
    assert inv_nested in uncovered_root_ids
    assert inv_link in uncovered_root_ids
    assert inv_root not in uncovered_root_ids

    bill_drift = detect_drift(billing_root, uncommitted=True, eidos_dir=billing_eidos)
    assert inv_billing_own not in {inv.invariant_id for inv in bill_drift.uncovered_invariants}

    # 5. compute_affected_tests filters out nested/cross-boundary test_binding targets
    with _open_index(repo, eidos_dir) as idx:
        idx.sync()
        affected = compute_affected_tests(
            idx._get_connection(), repo, eidos_dir, ["src/app.py"], include_cochange=False
        )
        targets = [item["target"] for item in affected]
        assert "tests/test_root.py::test_root_ok" in targets
        assert "services/billing/tests/test_bill.py::test_bill" not in targets
        assert "tests/link_to_billing.py::test_bill" not in targets


def test_resolve_contained_spec_file_rejects_external_and_relative_reenter_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """_resolve_contained_spec_file rejects external symlinks pointing in and relative re-entering paths."""
    repo = tmp_path / "repo_spec_contain"
    eidos_dir = _bootstrap_app_repo(repo)
    eidos_res = eidos_dir.resolve()
    root_res = repo.resolve()

    ext_in_link = tmp_path / "ext_in_link.md"
    ext_in_link.symlink_to(eidos_dir / "system.md")

    (eidos_dir / "parent_link").symlink_to(tmp_path)
    monkeypatch.chdir(repo)
    rel_reenter = Path(f"eidos/parent_link/{repo.name}/eidos/system.md")
    rel_dotdot = Path("eidos/parent_link/../system.md")
    rel_valid = Path("eidos/system.md")

    assert _resolve_contained_spec_file(ext_in_link, eidos_res, root_res, eidos_dir=eidos_dir) is None
    assert _resolve_contained_spec_file(rel_reenter, eidos_res, root_res, eidos_dir=eidos_dir) is None
    assert _resolve_contained_spec_file(rel_dotdot, eidos_res, root_res, eidos_dir=eidos_dir) is None
    assert _resolve_contained_spec_file(rel_valid, eidos_res, root_res, eidos_dir=eidos_dir) == (
        eidos_res / "system.md"
    )

    with _open_index(repo, eidos_dir) as idx:
        idx.sync()
        conn = idx._get_connection()
        idx.sync(dirty_state=(True, [ext_in_link, rel_reenter], []))
        indexed_paths = {r[0] for r in conn.execute("SELECT rel_path FROM indexed_files;").fetchall()}
        assert str(ext_in_link) not in indexed_paths
        assert not any("ext_in_link" in p or "parent_link" in p for p in indexed_paths), indexed_paths


# ===========================================================================
# 4. Literal Bracketed Routes & Context/Memory Globbing
# ===========================================================================


def test_literal_bracket_route_paths_in_context_globs_and_memories(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    ed = _write_system_spec(repo / "eidos")
    write_text(
        ed / "architecture" / "containers" / "web.md",
        "---\ntype: tech/container\nid: CNT-WEB\ntitle: Web App\nstatus: active\n"
        "container_type: spa\nruntime: TypeScript\nsource_path: src/pages\n---\n# Web App\n",
    )
    write_text(
        ed / "architecture" / "components" / "page.md",
        "---\ntype: tech/component\nid: CMP-PAGE\ntitle: Dynamic Page\nstatus: active\n"
        "container: CNT-WEB\nsource_path: src/pages/[id]/**\n---\n# Dynamic Page\n",
    )
    page_file = write_text(
        repo / "src" / "pages" / "[id]" / "page.tsx",
        "export function DynamicPage() { return 1; }\n",
    )
    write_text(repo / "src" / "pages" / "[id]" / "layout.tsx", "export function DynamicLayout() { return 2; }\n")
    write_text(repo / "src" / "pages" / "a" / "charclass.tsx", "export function CharClassPage() { return 3; }\n")

    init_git_repo(repo)
    base_sha = commit_all(repo, "initial")

    mem_exact_fm: dict[str, Any] = {
        "type": "agent/memory",
        "id": "MEM-NEXT-ID",
        "title": "Dynamic route cache key rule",
        "status": "active",
        "category": "gotcha",
        "verified_at": "2026-01-10",
        "verified_commit": base_sha,
        "targets": {"paths": ["src/pages/[id]/page.tsx"]},
    }
    mem_glob_fm: dict[str, Any] = {
        "type": "agent/memory",
        "id": "MEM-NEXT-GLOB",
        "title": "Dynamic route folder rule",
        "status": "active",
        "category": "gotcha",
        "verified_at": "2026-01-10",
        "verified_commit": base_sha,
        "targets": {"paths": ["src/pages/[id]/*.tsx"]},
    }
    write_text(
        ed / "memory" / "mem-next-id.md",
        f"---\ntype: agent/memory\nid: MEM-NEXT-ID\ntitle: Dynamic route cache key rule\n"
        f"status: active\ncategory: gotcha\nverified_at: '2026-01-10'\nverified_commit: {base_sha}\n"
        f"targets:\n  paths:\n    - 'src/pages/[id]/page.tsx'\n---\n"
        f"## Guidance\nAlways revalidate dynamic route params.\n",
    )
    write_text(
        ed / "memory" / "mem-next-glob.md",
        f"---\ntype: agent/memory\nid: MEM-NEXT-GLOB\ntitle: Dynamic route folder rule\n"
        f"status: active\ncategory: gotcha\nverified_at: '2026-01-10'\nverified_commit: {base_sha}\n"
        f"targets:\n  paths:\n    - 'src/pages/[id]/*.tsx'\n---\n"
        f"## Guidance\nKeep dynamic layouts lightweight.\n",
    )

    with _open_index(repo, ed) as idx:
        idx.sync(force=True)
        conn = idx._get_connection()

        # 1. Exact literal [id] file resolves component and attaches both memories
        sl_exact = idx.get_tiered_context_slice(files=["src/pages/[id]/page.tsx"], tier="deep")
        assert {"CMP-PAGE", "CNT-WEB"} <= {c["id"] for c in sl_exact.components}
        mem_ids = {m["id"]: m["freshness"] for m in sl_exact.memories}
        assert mem_ids.get("MEM-NEXT-ID") == "fresh"
        assert mem_ids.get("MEM-NEXT-GLOB") == "fresh"

        # 2. Glob inside literal [id] dir expands both files and resolves component
        assert _expand_context_file_pattern(repo, conn, "src/pages/[id]/*.tsx") == [
            "src/pages/[id]/layout.tsx",
            "src/pages/[id]/page.tsx",
        ]
        sl_glob = idx.get_tiered_context_slice(files=["src/pages/[id]/*.tsx"], tier="deep")
        assert "CMP-PAGE" in {c["id"] for c in sl_glob.components}

        # 3. Planned file inside literal [id] dir still resolves CMP-PAGE
        sl_planned = idx.get_tiered_context_slice(files=["src/pages/[id]/loading.tsx"], tier="deep")
        assert "CMP-PAGE" in {c["id"] for c in sl_planned.components}

        # 4. Genuine character-class glob still works when [ab] is not a literal dir
        assert _expand_context_file_pattern(repo, conn, "src/pages/[ab]/charclass.tsx") == ["src/pages/a/charclass.tsx"]

        # 5. Memory freshness: fresh at base commit, stale when missing, and counts commits via :(literal)/escaped :(glob)
        catalog_ids = {"CMP-PAGE", "CNT-WEB"}
        assert evaluate_memory_freshness(repo, mem_exact_fm, catalog_ids, today=date(2026, 1, 15))[0] == "fresh"
        assert evaluate_memory_freshness(repo, mem_glob_fm, catalog_ids, today=date(2026, 1, 15))[0] == "fresh"

        missing_fm = {**mem_exact_fm, "targets": {"paths": ["src/pages/[id]/missing.tsx"]}}
        st_miss, reason_miss = evaluate_memory_freshness(repo, missing_fm, catalog_ids, today=date(2026, 1, 15))
        assert st_miss == "stale" and "missing target path(s)" in reason_miss

        page_file.write_text("export function DynamicPage() { return 99; }\n", encoding="utf-8")
        run_git(repo, "add", "src/pages/[id]/page.tsx")
        run_git(repo, "commit", "-q", "-m", "touch dynamic page")

        st_lit, reason_lit = evaluate_memory_freshness(
            repo, mem_exact_fm, catalog_ids, today=date(2026, 1, 15), commit_drift_threshold=1
        )
        assert st_lit == "stale" and "1 commits modified" in reason_lit

        st_glb, reason_glb = evaluate_memory_freshness(
            repo, mem_glob_fm, catalog_ids, today=date(2026, 1, 15), commit_drift_threshold=1
        )
        assert st_glb == "stale" and "1 commits modified" in reason_glb


def test_root_literal_bracket_route_paths_indexed_owned_and_dirty_tracked(tmp_path: Path) -> None:
    """Literal `[locale]/page.tsx`, `[locale]/routes/*.ts`, `specification_file` `[id]`, and `tests.include` `[locale]`."""
    repo = tmp_path / "next_app"
    ed = _write_system_spec(repo / "eidos", title="Next App")
    write_text(
        ed / "eidos.yaml",
        "workspace:\n  tests:\n    include:\n      - '[locale]/checks/page_check.ts'\n      - '[locale]/unit/*.test.ts'\n",
    )
    write_text(
        ed / "architecture" / "containers" / "web.md",
        "---\ntype: tech/container\nid: CNT-WEB\ntitle: Web\nstatus: active\n"
        "container_type: spa\nruntime: TypeScript\nsource_path:\n"
        "  - '[locale]/page.tsx'\n  - '[locale]/routes/*.ts'\n  - 'src/mod_[a-z].py'\n---\n# Web\n",
    )
    write_text(
        ed / "architecture" / "components" / "locale-page.md",
        "---\ntype: tech/component\nid: CMP-LOCALE-PAGE\ntitle: Locale Page\nstatus: active\n"
        "container: CNT-WEB\nsource_path:\n  - '[locale]/page.tsx'\n  - '[locale]/routes/*.ts'\n---\n# Locale\n",
    )
    write_text(
        ed / "architecture" / "contracts" / "user-route.md",
        "---\ntype: tech/contract\nid: CTR-USER-ROUTE\ntitle: User Route\nstatus: active\n"
        "container: CNT-WEB\nprotocol: rest_http\nspecification_file: 'app/users/[id]/route.ts'\n---\n# Route\n",
    )
    page_file = write_text(repo / "[locale]" / "page.tsx", "export function LocalePage() { return null; }\n")
    route_helper = write_text(repo / "[locale]" / "routes" / "meta.ts", "export function buildMeta() { return {}; }\n")
    spec_route = write_text(repo / "app" / "users" / "[id]" / "route.ts", "export function GET() { return {}; }\n")
    test_lit = write_text(repo / "[locale]" / "checks" / "page_check.ts", 'it("renders", () => {});\n')
    write_text(repo / "[locale]" / "unit" / "meta.test.ts", 'it("meta", () => {});\n')
    write_text(repo / "src" / "mod_a.py", "def mod_a_fn() -> int:\n    return 1\n")

    with _open_index(repo, ed) as idx:
        idx.sync(force=True)
        conn = idx._get_connection()

        indexed = {
            r["rel_path"]: r["doc_type"]
            for r in conn.execute("SELECT rel_path, doc_type FROM indexed_files;").fetchall()
        }
        assert indexed["[locale]/page.tsx"] == "code/source"
        assert indexed["[locale]/routes/meta.ts"] == "code/source"
        assert indexed["app/users/[id]/route.ts"] == "code/source"
        assert indexed["[locale]/checks/page_check.ts"] == "code/test"
        assert indexed["[locale]/unit/meta.test.ts"] == "code/test"
        assert indexed["src/mod_a.py"] == "code/source"

        assert any(h["entity_id"] == "CMP-LOCALE-PAGE" for h in find_symbol_in_db(conn, "LocalePage"))
        assert any(h["entity_id"] == "CMP-LOCALE-PAGE" for h in find_symbol_in_db(conn, "buildMeta"))
        assert any(h["entity_id"] == "CTR-USER-ROUTE" for h in find_symbol_in_db(conn, "GET"))
        assert any(h["entity_id"] == "CNT-WEB" for h in find_symbol_in_db(conn, "mod_a_fn"))
        assert idx.is_dirty()[0] is False

        for target, content in (
            (page_file, "export function LocalePage() { return 'v2'; }\n"),
            (spec_route, "export function GET() { return { ok: true }; }\n"),
            (route_helper.parent / "extra.ts", "export function extraMeta() { return 1; }\n"),
            (test_lit, 'it("renders v2", () => {});\n'),
        ):
            write_text(target, content)
            dirty, changed, _ = idx.is_dirty()
            assert dirty is True and target.resolve() in {p.resolve() for p in changed}
            idx.sync()
            assert idx.is_dirty()[0] is False

        # Delete & sync -> recreate [locale]/page.tsx proves explicit_code_files tracks unindexed literal bracket paths
        page_file.unlink()
        idx.sync()
        assert idx.is_dirty()[0] is False
        write_text(page_file, "export function LocalePage() { return 'v3'; }\n")
        dirty, changed, _ = idx.is_dirty()
        assert dirty is True and page_file.resolve() in {p.resolve() for p in changed}


def test_context_globs_preserve_literal_bracket_route_segments(tmp_path: Path) -> None:
    repo = tmp_path / "repo_brackets"

    web_locale = write_text(repo / "apps" / "web" / "[locale]" / "page.tsx", "export const Locale = 1;\n")
    write_text(repo / "apps" / "web" / "a" / "page.tsx", "export const A = 1;\n")
    write_text(repo / "apps" / "web" / "e" / "page.tsx", "export const E = 1;\n")
    docs_slug = write_text(repo / "apps" / "docs" / "[...slug]" / "page.tsx", "export const Slug = 1;\n")
    write_text(repo / "apps" / "docs" / "s" / "page.tsx", "export const S = 1;\n")
    shop_opt = write_text(repo / "apps" / "shop" / "[[...opt]]" / "page.tsx", "export const Opt = 1;\n")
    write_text(repo / "apps" / "shop" / "o" / "page.tsx", "export const O = 1;\n")
    write_text(repo / "app" / "a" / "page.tsx", "export const AppA = 1;\n")
    mod_x = write_text(repo / "src" / "mod_x.py", "X = 1\n")
    mixed_locale_mod = write_text(repo / "mixed" / "[locale]" / "mod_x.tsx", "export const Mixed = 1;\n")
    write_text(repo / "mixed" / "a" / "mod_x.tsx", "export const MixedA = 1;\n")

    root_res = repo.resolve()

    # 1. _glob_with_literal_brackets escapes [locale], [...slug], [[...opt]] AFTER wildcards (* / **)
    hits_locale, eff_locale = _glob_with_literal_brackets(root_res, "apps/*/[locale]/page.tsx")
    assert hits_locale == [web_locale.resolve()] and "[[]locale[]]" in eff_locale

    hits_slug, _ = _glob_with_literal_brackets(root_res, "apps/**/[...slug]/page.tsx")
    assert hits_slug == [docs_slug.resolve()]

    hits_opt, _ = _glob_with_literal_brackets(root_res, "apps/*/[[...opt]]/page.tsx")
    assert hits_opt == [shop_opt.resolve()]

    hits_cc, _ = _glob_with_literal_brackets(root_res, "src/mod_[a-z].py")
    assert hits_cc == [mod_x.resolve()]

    hits_mixed, eff_mixed = _glob_with_literal_brackets(root_res, "mixed/[locale]/mod_[a-z].tsx")
    assert hits_mixed == [mixed_locale_mod.resolve()]
    assert eff_mixed == "mixed/[[]locale[]]/mod_[a-z].tsx"

    # 2. Planned-file expansion and deleted literal route never fall back to single-char [locale] matches
    with _memory_index_conn() as conn:
        with conn:
            conn.executemany(
                "INSERT INTO symbol_mappings (symbol, entity_id, kind) VALUES (?, ?, ?);",
                [
                    ("app/a/page.tsx", "CMP-APP-A", "source_path"),
                    ("app/a", "CMP-APP-A", "owned_path"),
                    ("app/[locale]", "CMP-APP-LOCALE", "owned_path"),
                    ("apps/web/a/page.tsx", "CMP-WEB-A", "source_path"),
                ],
            )

        assert _expand_context_file_pattern(repo, conn, "app/[locale]/page.tsx") == ["app/[locale]/page.tsx"]
        assert _expand_context_file_pattern(repo, conn, "app/a/new.tsx") == ["app/a/new.tsx"]

        web_locale.unlink()
        web_locale.parent.rmdir()
        assert _glob_with_literal_brackets(root_res, "apps/*/[locale]/page.tsx")[0] == []
        planned_wild = _expand_context_file_pattern(repo, conn, "apps/*/[locale]/page.tsx")
        assert "apps/web/[locale]/page.tsx" in planned_wild
        assert "apps/web/a/page.tsx" not in planned_wild
        assert "apps/web/e/page.tsx" not in planned_wild


def test_memory_freshness_detects_deleted_literal_bracket_route(tmp_path: Path) -> None:
    repo = tmp_path / "repo_mem_bracket_del"
    locale_page = write_text(repo / "app" / "[locale]" / "page.tsx", "export default 1;\n")
    write_text(repo / "app" / "a" / "page.tsx", "export default 'a';\n")
    wild_layout = write_text(repo / "apps" / "web" / "[locale]" / "layout.tsx", "export default 2;\n")
    write_text(repo / "apps" / "web" / "e" / "layout.tsx", "export default 'e';\n")

    assert _check_target_paths(repo, ["app/[locale]/page.tsx"]) == ([], [":(literal)app/[locale]/page.tsx"])

    # Delete app/[locale]/page.tsx while app/a/page.tsx still exists -> MUST report missing & stale
    locale_page.unlink()
    assert _check_target_paths(repo, ["app/[locale]/page.tsx"]) == (["app/[locale]/page.tsx"], [])

    freshness, reason = evaluate_memory_freshness(
        repo,
        {"targets": {"paths": ["app/[locale]/page.tsx"]}, "verified_at": "2026-12-01"},
        catalog_ids=set(),
        today=date(2026, 12, 10),
    )
    assert freshness == "stale" and "app/[locale]/page.tsx" in reason

    # Wildcard pattern with literal [locale] segment -> fresh when present, stale when deleted even if e/ exists
    assert _check_target_paths(repo, ["apps/*/[locale]/layout.tsx"]) == (
        [],
        [":(glob)apps/*/[[]locale[]]/layout.tsx"],
    )
    wild_layout.unlink()
    assert _check_target_paths(repo, ["apps/*/[locale]/layout.tsx"]) == (["apps/*/[locale]/layout.tsx"], [])


def test_memory_target_paths_char_class_globs_and_literal_route_preservation(tmp_path: Path) -> None:
    repo = tmp_path / "repo_mem_char_globs"
    init_git_repo(repo)

    worker1 = write_text(repo / "src" / "worker1.py", "def run() -> int:\n    return 1\n")
    worker2 = write_text(repo / "src" / "worker2.py", "def run() -> int:\n    return 2\n")
    write_text(repo / "src" / "shard_a.py", "SHARD = 'a'\n")
    write_text(repo / "tests" / "test_suite_v41_context.py", "def test_v41():\n    assert True\n")
    write_text(repo / "tests" / "test_suite_v42_context.py", "def test_v42():\n    assert True\n")
    locale_worker = write_text(repo / "app" / "[locale]" / "worker1.tsx", "export const W = 1;\n")
    write_text(repo / "app" / "a" / "worker1.tsx", "export const WA = 1;\n")

    head_sha = commit_all(repo, "initial")

    # 1. Character-class bracket globs match existing files and emit :(glob) git pathspecs
    assert _check_target_paths(repo, ["src/worker[0-9].py"]) == ([], [":(glob)src/worker[0-9].py"])
    assert _check_target_paths(repo, ["tests/test_suite_v4[1-3]_context.py"]) == (
        [],
        [":(glob)tests/test_suite_v4[1-3]_context.py"],
    )
    for pat in ("src/worker[123].py", "src/worker[!9].py", "src/shard_[ab].py"):
        assert _check_target_paths(repo, [pat]) == ([], [f":(glob){pat}"]), pat

    assert _check_target_paths(repo, ["src/worker[7-9].py"]) == (["src/worker[7-9].py"], [])
    assert _check_target_paths(repo, ["app/[locale]/worker[0-9].tsx"]) == (
        [],
        [":(glob)app/[[]locale[]]/worker[0-9].tsx"],
    )

    # 2. End-to-end Git freshness evaluation marks valid char-class memories "fresh", then detects commit drift
    mem_fm = {
        "targets": {
            "paths": [
                "src/worker[0-9].py",
                "tests/test_suite_v4[1-3]_context.py",
                "app/[locale]/worker[0-9].tsx",
            ]
        },
        "verified_at": "2026-12-09",
        "verified_commit": head_sha,
    }
    freshness, reason = evaluate_memory_freshness(
        repo, mem_fm, catalog_ids=set(), today=date(2026, 12, 10), commit_drift_threshold=2
    )
    assert freshness == "fresh", (freshness, reason)

    for idx_n, val in ((1, 20), (2, 21)):
        write_text(worker2, f"def run() -> int:\n    return {val}\n")
        run_git(repo, "add", "src/worker2.py")
        run_git(repo, "commit", "-q", "-m", f"update worker2 #{idx_n}")

    drifted, drift_reason = evaluate_memory_freshness(
        repo, mem_fm, catalog_ids=set(), today=date(2026, 12, 10), commit_drift_threshold=2
    )
    assert drifted == "stale" and "2 commits modified target path(s)" in drift_reason

    worker1.unlink()
    worker2.unlink()
    assert _check_target_paths(repo, ["src/worker[0-9].py"]) == (["src/worker[0-9].py"], [])

    # Deleting app/[locale]/worker1.tsx MUST NOT fall back to app/a/worker1.tsx
    locale_worker.unlink()
    assert _check_target_paths(repo, ["app/[locale]/worker[0-9].tsx"]) == (["app/[locale]/worker[0-9].tsx"], [])

    # Path anchor scoring preserves literal [locale] routes while supporting char-class globs
    assert _best_path_anchor_score(["app/[locale]/page.tsx"], ["app/a/page.tsx"]) == 0
    assert _best_path_anchor_score(["app/[locale]/page.tsx"], ["app/[locale]/page.tsx"]) > 0
    assert _best_path_anchor_score(["src/worker[0-9].py"], ["src/worker1.py"]) > 0


def test_catch_all_kebab_route_segments_not_misclassified_as_char_classes(tmp_path: Path) -> None:
    for route_seg in (
        "[...doc-id]",
        "[...app-slug]",
        "[...file-path]",
        "[...slug]",
        "[[...doc-id]]",
        "[doc-id]",
        "[locale]",
        "[id]",
        "[pk]",
    ):
        assert _is_char_class_bracket_segment(route_seg) is False, route_seg

    for cc_seg in ("[ab]", "mod_[a-z].py", "[0-9]", "[!0]", "[^a]", "worker[123].py", "[...doc-id]_[0-9].tsx"):
        assert _is_char_class_bracket_segment(cc_seg) is True, cc_seg

    repo = tmp_path / "repo_kebab_routes"
    doc_page = write_text(repo / "app" / "[...doc-id]" / "page.tsx", "export default 'doc';\n")
    write_text(repo / "app" / "e" / "page.tsx", "export default 'e';\n")
    slug_page = write_text(repo / "apps" / "web" / "[...app-slug]" / "page.tsx", "export default 'slug';\n")
    write_text(repo / "apps" / "web" / "p" / "page.tsx", "export default 'p';\n")

    hits, eff = _glob_with_literal_brackets(repo.resolve(), "apps/*/[...app-slug]/page.tsx")
    assert hits == [slug_page.resolve()] and "[[]...app-slug[]]" in eff

    assert _check_target_paths(repo, ["app/[...doc-id]/page.tsx"]) == ([], [":(literal)app/[...doc-id]/page.tsx"])
    doc_page.unlink()
    # Deleting app/[...doc-id]/page.tsx MUST NOT be masked by app/e/page.tsx (where 'e' lies in range 'c-i')
    assert _check_target_paths(repo, ["app/[...doc-id]/page.tsx"]) == (["app/[...doc-id]/page.tsx"], [])


def test_caret_negation_two_letter_routes_and_glob_no_raw_fallback(tmp_path: Path) -> None:
    """[^...] matches [!...] identically in Python & Git; 2-letter routes stay literal; no raw fallback."""
    repo = tmp_path / "repo_caret_globs"
    eidos_dir = _bootstrap_app_repo(repo)

    worker1 = write_text(repo / "src" / "worker1.py", "def w1() -> int:\n    return 1\n")
    worker2 = write_text(repo / "src" / "worker2.py", "def w2() -> int:\n    return 2\n")
    worker9 = write_text(repo / "src" / "worker9.py", "def w9() -> int:\n    return 9\n")

    en_page = write_text(repo / "app" / "[en]" / "page.tsx", "export default 'en';\n")
    write_text(repo / "app" / "e" / "page.tsx", "export default 'e';\n")
    locale_worker = write_text(repo / "app" / "[locale]" / "worker1.tsx", "export const W = 1;\n")
    write_text(repo / "app" / "a" / "worker1.tsx", "export const WA = 1;\n")

    init_git_repo(repo)
    head_sha = commit_all(repo, "initial")

    with _open_index(repo, eidos_dir) as idx:
        idx.sync()
        conn = idx._get_connection()

        # 1. Caret negation [^9] behaves identically to [!9] in expansion, _check_target_paths, and Git freshness
        assert _expand_context_file_pattern(repo, conn, "src/worker[^9].py") == [
            "src/worker1.py",
            "src/worker2.py",
        ]
        assert _check_target_paths(repo, ["src/worker[^9].py"]) == ([], [":(glob)src/worker[!9].py"])

        mem_fm = {
            "targets": {"paths": ["src/worker[^9].py"]},
            "verified_at": "2026-12-09",
            "verified_commit": head_sha,
        }
        assert (
            evaluate_memory_freshness(
                repo, mem_fm, catalog_ids=set(), today=date(2026, 12, 10), commit_drift_threshold=1
            )[0]
            == "fresh"
        )

        # Commit touching ONLY worker9.py must NOT trigger drift on src/worker[^9].py
        write_text(worker9, "def w9() -> int:\n    return 99\n")
        run_git(repo, "add", "src/worker9.py")
        run_git(repo, "commit", "-q", "-m", "update worker9 only")
        assert (
            evaluate_memory_freshness(
                repo, mem_fm, catalog_ids=set(), today=date(2026, 12, 10), commit_drift_threshold=1
            )[0]
            == "fresh"
        )

        # Commit touching worker1.py DOES trigger drift on src/worker[^9].py
        write_text(worker1, "def w1() -> int:\n    return 11\n")
        run_git(repo, "add", "src/worker1.py")
        run_git(repo, "commit", "-q", "-m", "update worker1")
        st_drift, _ = evaluate_memory_freshness(
            repo, mem_fm, catalog_ids=set(), today=date(2026, 12, 10), commit_drift_threshold=1
        )
        assert st_drift == "stale"

        # Removing worker1 & worker2 (leaving only worker9.py) marks src/worker[^9].py missing
        worker1.unlink()
        worker2.unlink()
        assert _check_target_paths(repo, ["src/worker[^9].py"]) == (["src/worker[^9].py"], [])

        # 2. 2-letter literal routes stay literal while contiguous alphabetical pairs remain char classes
        for route_seg in ("[en]", "[to]", "[ui]", "[db]", "[me]", "[fr]", "[de]", "[id]", "[pk]"):
            assert _is_char_class_bracket_segment(route_seg) is False, route_seg
        for cc_seg in ("[ab]", "[bc]", "[xy]", "shard_[ab].py", "shard_[en].py", "worker[^9].py", "worker[!9].py"):
            assert _is_char_class_bracket_segment(cc_seg) is True, cc_seg

        assert _check_target_paths(repo, ["app/[en]/page.tsx"]) == ([], [":(literal)app/[en]/page.tsx"])
        en_page.unlink()
        (repo / "app" / "[en]").rmdir()
        assert _check_target_paths(repo, ["app/[en]/page.tsx"]) == (["app/[en]/page.tsx"], [])
        assert _best_path_anchor_score(["app/[en]/page.tsx"], ["app/e/page.tsx"]) == 0

        # 3. _glob_with_literal_brackets & _expand_context_file_pattern never fall back to raw glob when route escaped
        locale_worker.unlink()
        hits_after_del, _ = _glob_with_literal_brackets(repo.resolve(), "app/[locale]/worker[0-9].tsx")
        assert hits_after_del == []
        expanded_after_del = _expand_context_file_pattern(repo, conn, "app/[locale]/worker[0-9].tsx")
        assert "app/a/worker1.tsx" not in expanded_after_del, expanded_after_del


# ===========================================================================
# 5. Symbol Resolution, Polyglot Queries, Traversal, Blast Radius & FTS
# ===========================================================================


def test_qualified_method_matching_file_extension_resolves_symbol(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    ed = _write_system_spec(repo / "eidos")
    write_text(
        ed / "architecture" / "containers" / "app.md",
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src\n---\n# App\n",
    )
    for cid, slug, sp in (
        ("CMP-HTTP", "http", "src/http/client.py"),
        ("CMP-CALLER", "caller", "src/caller/use_http.py"),
        ("CMP-OTHER", "other", "src/other/util.py"),
    ):
        write_text(
            ed / "architecture" / "components" / f"{slug}.md",
            f"---\ntype: tech/component\nid: {cid}\ntitle: {cid}\nstatus: active\n"
            f"container: CNT-APP\nsource_path: {sp}\n---\n# {cid}\n",
        )
    write_text(
        ed / "architecture" / "components" / "cfg.md",
        "---\ntype: tech/component\nid: CMP-CFG\ntitle: Config\nstatus: active\n"
        "container: CNT-APP\nsource_path:\n  - '**/*.json'\n---\n# Config\n",
    )
    write_text(
        repo / "src" / "http" / "client.py",
        "class Response:\n    def json(self) -> dict:\n        return {}\n\n"
        "class Worker:\n    def go(self) -> None:\n        pass\n",
    )
    write_text(
        repo / "src" / "caller" / "use_http.py",
        "from src.http.client import Response\n\ndef fetch() -> dict:\n    r = Response()\n    return r.json()\n",
    )
    write_text(repo / "src" / "other" / "util.py", "class Other:\n    def json(self) -> str:\n        return '{}'\n")
    write_text(repo / "src" / "cfg" / "settings.json", '{"ok": true}\n')

    with _open_index(repo, ed) as idx:
        idx.sync(force=True)
        conn = idx._get_connection()

        # Exact qualified method lookup beats wildcard *.json and does not leak CMP-OTHER
        assert [h["entity_id"] for h in resolve_symbol_or_path_in_db(conn, "Response.json")] == ["CMP-HTTP"]
        assert [h["entity_id"] for h in resolve_symbol_or_path_in_db(conn, "Worker.go")] == ["CMP-HTTP"]

        bare, qual = _extract_symbol_query_targets(conn, ["Response.json"])
        assert bare == set()
        assert qual == [("Response.json", "Response", "json")]

        blast = execute_k_hop_traversal(conn, "Response.json", max_depth=1)
        by_id = {n["id"]: n for n in blast}
        assert "CMP-HTTP" in by_id and by_id["CMP-HTTP"]["depth"] == 0
        assert "CMP-CALLER" in by_id and by_id["CMP-CALLER"]["depth"] == 1
        assert "CMP-OTHER" not in by_id

        # Explicit file paths with / still resolve strictly as file queries
        assert "CMP-CFG" in {h["entity_id"] for h in resolve_symbol_or_path_in_db(conn, "src/cfg/settings.json")}
        assert _extract_symbol_query_targets(conn, ["src/cfg/settings.json"]) == (set(), [])

        # Missing filename matching an extension must NOT false-positive on bare method 'go'
        assert resolve_symbol_or_path_in_db(conn, "missing.go") == []


def test_rust_cpp_double_colon_and_python_dot_qualified_isolation(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    ed = _write_system_spec(repo / "eidos")
    write_text(
        ed / "architecture" / "containers" / "svc.md",
        "---\ntype: tech/container\nid: CNT-SVC\ntitle: Service\nstatus: active\n"
        "container_type: service\nruntime: Polyglot\nsource_path: src\n---\n# Svc\n",
    )
    for cid, sp in (
        ("CMP-RS-ORDER", "src/order.rs"),
        ("CMP-RS-USER", "src/user.rs"),
        ("CMP-CPP-ENGINE", "src/engine.cpp"),
        ("CMP-CPP-WORKER", "src/worker.cpp"),
        ("CMP-PY-ORDER", "src/py_order.py"),
        ("CMP-PY-USER", "src/py_user.py"),
    ):
        write_text(
            ed / "architecture" / "components" / f"{cid.lower()}.md",
            f"---\ntype: tech/component\nid: {cid}\ntitle: {cid}\nstatus: active\n"
            f"container: CNT-SVC\nsource_path: {sp}\n---\n# {cid}\n",
        )

    write_text(
        repo / "src" / "order.rs", "pub struct OrderService;\nimpl OrderService {\n    pub fn create(&self) {}\n}\n"
    )
    write_text(
        repo / "src" / "user.rs", "pub struct UserService;\nimpl UserService {\n    pub fn create(&self) {}\n}\n"
    )
    write_text(repo / "src" / "engine.cpp", "class Engine {\npublic:\n    void start() {}\n};\n")
    write_text(repo / "src" / "worker.cpp", "class Worker {\npublic:\n    void start() {}\n};\n")
    write_text(repo / "src" / "py_order.py", "class PyOrder:\n    def execute(self) -> None:\n        pass\n")
    write_text(repo / "src" / "py_user.py", "class PyUser:\n    def execute(self) -> None:\n        pass\n")

    with _open_index(repo, ed) as idx:
        idx.sync(force=True)
        conn = idx._get_connection()

        # Rust: find_symbol, resolve_symbol_or_path, blast_radius isolate CMP-RS-ORDER
        rs_sym = find_symbol_in_db(conn, "OrderService::create")
        assert len(rs_sym) == 1
        assert rs_sym[0]["entity_id"] == "CMP-RS-ORDER"
        assert rs_sym[0]["symbol"] == "OrderService::create"
        assert rs_sym[0]["location"] is not None and rs_sym[0]["location"]["file"] == "src/order.rs"

        rs_dot = find_symbol_in_db(conn, "OrderService.create")
        assert len(rs_dot) == 1 and rs_dot[0]["entity_id"] == "CMP-RS-ORDER"
        assert [h["entity_id"] for h in resolve_symbol_or_path_in_db(conn, "OrderService::create")] == ["CMP-RS-ORDER"]
        assert resolve_blast_radius_targets(conn, "OrderService::create") == ["CMP-RS-ORDER"]

        # C++: find_symbol and blast_radius isolate CMP-CPP-ENGINE
        cpp_sym = find_symbol_in_db(conn, "Engine::start")
        assert len(cpp_sym) == 1
        assert cpp_sym[0]["entity_id"] == "CMP-CPP-ENGINE"
        assert cpp_sym[0]["location"] is not None and cpp_sym[0]["location"]["file"] == "src/engine.cpp"
        assert resolve_blast_radius_targets(conn, "Engine::start") == ["CMP-CPP-ENGINE"]

        # Python: dot-qualified match does NOT leak bare-leaf CMP-PY-USER
        assert [h["entity_id"] for h in resolve_symbol_or_path_in_db(conn, "PyOrder.execute")] == ["CMP-PY-ORDER"]
        assert resolve_blast_radius_targets(conn, "PyOrder.execute") == ["CMP-PY-ORDER"]


def test_find_symbol_preserves_same_line_siblings_and_dedupes_qualified(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    ed = _write_system_spec(repo / "eidos")
    write_text(
        ed / "architecture" / "containers" / "cfg.md",
        "---\ntype: tech/container\nid: CNT-CFG\ntitle: Config\nstatus: active\n"
        "container_type: library\nruntime: Polyglot\nsource_path: src\n---\n# Config\n",
    )
    write_text(
        repo / "src" / "timeouts.py",
        "TIMEOUT_READ, TIMEOUT_WRITE = 10, 30\n\nclass Foo:\n    def unique_method(self) -> int:\n        return 1\n",
    )
    write_text(repo / "src" / "limits.ts", "export const ALPHA_LIMIT = 1, BETA_LIMIT = 2;\n")

    with _open_index(repo, ed) as idx:
        idx.sync(force=True)
        conn = idx._get_connection()

        assert {h["symbol"] for h in find_symbol_in_db(conn, "TIMEOUT_")} == {"TIMEOUT_READ", "TIMEOUT_WRITE"}
        assert {h["symbol"] for h in find_symbol_in_db(conn, "_LIMIT")} == {"ALPHA_LIMIT", "BETA_LIMIT"}

        method_hits = find_symbol_in_db(conn, "unique_method")
        assert len(method_hits) == 1 and method_hits[0]["location"] is not None


def test_non_eidos_spec_dir_incoming_refs_and_catalog_resolution(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    specs = _write_system_spec(repo / "specs")
    write_text(
        specs / "architecture" / "containers" / "cnt-core.md",
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src\n---\n# Core\n",
    )
    comp_file = write_text(
        specs / "architecture" / "components" / "spec.md",
        "---\ntype: tech/component\nid: CMP-SPEC\ntitle: Spec Component\nstatus: active\n"
        "container: CNT-CORE\nsource_path: src/spec.py\n---\n# Spec\n",
    )
    write_text(
        specs / "capabilities" / "cap-main.md",
        "---\ntype: product/capability\nid: CAP-MAIN\ntitle: Main Cap\nstatus: active\n"
        "technical:\n  components: [CMP-SPEC]\n---\n# Main Cap\n",
    )

    with _open_index(repo, specs) as idx:
        idx.sync(force=True)
        conn = idx._get_connection()

        # Both spec-relative and repo-relative paths resolve incoming refs
        refs_rel = execute_incoming_references(conn, "architecture/components/spec.md")
        assert {"CNT-CORE", "CAP-MAIN"} <= {r["source_id"] for r in refs_rel}

        refs_full = execute_incoming_references(conn, "specs/architecture/components/spec.md")
        assert {"CNT-CORE", "CAP-MAIN"} <= {r["source_id"] for r in refs_full}

        # query_spec_catalog_in_db with repo_root=None must NOT double 'specs/specs/...'
        specs_by_id, _ = query_spec_catalog_in_db(conn, specs, repo_root=None)
        assert specs_by_id["CMP-SPEC"][0] == comp_file and specs_by_id["CMP-SPEC"][0].is_file()


def test_resolve_symbol_or_path_avoids_unrelated_suffix_matches(tmp_path: Path) -> None:
    repo = tmp_path / "repo_suffix"
    eidos_dir = _bootstrap_app_repo(repo)
    write_text(repo / "src" / "index.ts", "export const rootEntry = 1;\n")
    write_text(repo / "packages" / "ui" / "src" / "index.ts", "export const uiEntry = 2;\n")
    write_text(eidos_dir / "contracts" / "api.yaml", "openapi: 3.1.0\npaths: {}\n")

    write_text(
        eidos_dir / "architecture" / "components" / "root_entry.md",
        "---\ntype: tech/component\nid: CMP-ROOT\ntitle: Root Entry\ncontainer: CNT-APP\n"
        "domain: DOM-CORE\nstatus: active\nsource_path: src/index.ts\n---\n# Root Entry\n",
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "ui.md",
        "---\ntype: tech/container\nid: CNT-UI\ntitle: UI Package\ncontainer_type: library\n"
        "runtime: typescript\ndomain: DOM-CORE\nstatus: active\nsource_path: packages/ui\n---\n# UI Package\n",
    )
    write_text(
        eidos_dir / "architecture" / "contracts" / "api_ctr.md",
        "---\ntype: tech/contract\nid: CTR-API\ntitle: API Spec\ncontainer: CNT-APP\n"
        "protocol: openapi\nstatus: active\nspecification_file: contracts/api.yaml\n---\n# API Spec\n",
    )

    with _open_index(repo, eidos_dir) as idx:
        idx.sync()

        ui_hits = [m["entity_id"] for m in idx.resolve_symbol_or_path("packages/ui/src/index.ts")]
        assert "CNT-UI" in ui_hits and "CMP-ROOT" not in ui_hits
        assert idx.resolve_blast_radius_targets("packages/ui/src/index.ts") == ["CNT-UI"]
        assert idx.resolve_symbol_or_path("unowned/pkg/src/index.ts") == []

        assert "CMP-ROOT" in [m["entity_id"] for m in idx.resolve_symbol_or_path("src/index.ts")]
        assert "CMP-ROOT" in [m["entity_id"] for m in idx.resolve_symbol_or_path(str(repo / "src" / "index.ts"))]
        assert "CTR-API" in [m["entity_id"] for m in idx.resolve_symbol_or_path("eidos/contracts/api.yaml")]
        assert idx.resolve_symbol_or_path("other/contracts/api.yaml") == []


def test_php_fqcn_matches_across_affected_tests_hotspots_traversal_and_context(tmp_path: Path) -> None:
    repo = tmp_path / "repo_php_fqcn"
    eidos_dir = _bootstrap_app_repo(repo)
    write_text(repo / "composer.json", '{"autoload": {"psr-4": {"App\\\\": "src/"}}}\n')
    write_text(
        repo / "src" / "Billing" / "InvoiceLedgerService.php",
        "<?php\nnamespace App\\Billing;\nclass InvoiceLedgerService {\n"
        "    public function settleInvoice(int $id): int {\n        return $id;\n    }\n}\n",
    )
    write_text(
        repo / "src" / "Checkout" / "CheckoutHandler.php",
        "<?php\nnamespace App\\Checkout;\nuse App\\Billing\\InvoiceLedgerService;\n"
        "class CheckoutHandler {\n    public function run(int $id): int {\n"
        "        $svc = new InvoiceLedgerService();\n        return $svc->settleInvoice($id);\n    }\n}\n",
    )
    write_text(
        repo / "tests" / "BillingRefTest.php",
        "<?php\nfunction test_invoice_ledger_ref() {\n    $svc = new InvoiceLedgerService();\n    return $svc;\n}\n",
    )
    write_text(
        eidos_dir / "architecture" / "components" / "billing.md",
        "---\ntype: tech/component\nid: CMP-BILLING\ntitle: Billing Service\ncontainer: CNT-APP\n"
        "domain: DOM-CORE\nstatus: active\nsource_path: src/Billing/InvoiceLedgerService.php\n---\n# Billing Service\n",
    )
    write_text(
        eidos_dir / "architecture" / "components" / "checkout.md",
        "---\ntype: tech/component\nid: CMP-CHECKOUT\ntitle: Checkout Handler\ncontainer: CNT-APP\n"
        "domain: DOM-CORE\nstatus: active\nsource_path: src/Checkout/CheckoutHandler.php\n---\n# Checkout Handler\n",
    )

    with _open_index(repo, eidos_dir) as idx:
        idx.sync()
        conn = idx._get_connection()

        # 1. affected_tests finds PHP test referencing bare InvoiceLedgerService
        affected = compute_affected_tests(conn, repo, eidos_dir, ["src/Billing/InvoiceLedgerService.php"])
        assert any(rec["file"] == "tests/BillingRefTest.php" for rec in affected), affected

        # 2. hotspots counts ast_import-scoped PHP references against FQCN symbol
        hs_map = {h["entity_id"]: h for h in compute_architectural_hotspots(conn, repo, eidos_dir, limit=10)}
        assert hs_map["CMP-BILLING"]["incoming_ref_count"] >= 1, hs_map["CMP-BILLING"]

        # 3. traversal blast radius resolves PHP FQCN class and method callers even without import edge
        with conn:
            conn.execute("DELETE FROM edges WHERE provenance = 'ast_import';")
            conn.execute("DELETE FROM code_couplings;")
        for query in ("App\\Billing\\InvoiceLedgerService::settleInvoice", "App\\Billing\\InvoiceLedgerService"):
            nbrs = execute_k_hop_traversal(conn, query, max_depth=1, min_confidence="derived")
            assert any(n["id"] == "CMP-CHECKOUT" and n["provenance"] == "ast_reference" for n in nbrs), (query, nbrs)

        # 4. context task resolution matches both bare leaf and FQCN task tokens
        for task_text in (
            "Update InvoiceLedgerService calculation",
            "Update App\\Billing\\InvoiceLedgerService.",
        ):
            ctx = idx.get_tiered_context_slice(task=task_text, tier="guardrails", use_semantic=False)
            assert {"CMP-BILLING", "CMP-CHECKOUT"} <= {c["id"] for c in ctx.components}


def _bootstrap_php_invoice_repo(repo: Path) -> Path:
    """Create a PHP PSR-4 repo with ``App\\Billing\\InvoiceService`` (``CMP-BILLING``)."""
    eidos_dir = _bootstrap_app_repo(repo)
    write_text(repo / "composer.json", '{"autoload": {"psr-4": {"App\\\\": "src/"}}}\n')
    write_text(
        repo / "src" / "Billing" / "InvoiceService.php",
        "<?php\nnamespace App\\Billing;\nclass InvoiceService {\n"
        "    public function charge(int $cents): int {\n        return $cents;\n    }\n}\n",
    )
    write_text(
        eidos_dir / "architecture" / "components" / "billing.md",
        "---\ntype: tech/component\nid: CMP-BILLING\ntitle: CMP-BILLING\ncontainer: CNT-APP\n"
        "domain: DOM-CORE\nstatus: active\nsource_path: src/Billing/InvoiceService.php\n---\n# CMP-BILLING\n",
    )
    return eidos_dir


def test_php_partial_namespace_case_variants_and_qualified_pruning(tmp_path: Path) -> None:
    """PHP partial namespace suffixes, COLLATE NOCASE index & case variants, and qualified bare pruning."""
    repo = tmp_path / "repo_php_case"
    eidos_dir = _bootstrap_php_invoice_repo(repo)
    write_text(
        repo / "src" / "Hardware" / "Battery.php",
        "<?php\nnamespace App\\Hardware;\nclass Battery {\n"
        "    public function charge(int $watts): int {\n        return $watts;\n    }\n}\n",
    )
    write_text(
        repo / "src" / "Checkout" / "CheckoutHandler.php",
        "<?php\nnamespace App\\Checkout;\nuse App\\Billing\\InvoiceService;\nclass CheckoutHandler {\n"
        "    public function submit(int $cents): int {\n        $svc = new InvoiceService();\n"
        "        return $svc->charge($cents);\n    }\n}\n",
    )
    write_text(
        repo / "src" / "Renewals" / "RenewalJob.php",
        "<?php\nnamespace App\\Renewals;\nuse App\\Billing\\InvoiceService;\nclass RenewalJob {\n"
        "    public function renew(int $cents): int {\n        $svc = new invoiceservice();\n"
        "        return $svc->CHARGE($cents);\n    }\n}\n",
    )
    for cid, slug, sp in (
        ("CMP-BATTERY", "battery", "src/Hardware/Battery.php"),
        ("CMP-CHECKOUT", "checkout", "src/Checkout/CheckoutHandler.php"),
        ("CMP-RENEWALS", "renewals", "src/Renewals/RenewalJob.php"),
    ):
        write_text(
            eidos_dir / "architecture" / "components" / f"{slug}.md",
            f"---\ntype: tech/component\nid: {cid}\ntitle: {cid}\ncontainer: CNT-APP\n"
            f"domain: DOM-CORE\nstatus: active\nsource_path: {sp}\n---\n# {cid}\n",
        )

    with _open_index(repo, eidos_dir) as idx:
        idx.sync()
        conn = idx._get_connection()

        # Verify SQLite index plan uses idx_symrefs_symbol_test with COLLATE NOCASE
        plan = " ".join(
            str(r[-1])
            for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT source_file FROM symbol_references "
                "WHERE is_test = 0 AND referenced_symbol COLLATE NOCASE IN ('InvoiceService');"
            ).fetchall()
        )
        assert "idx_symrefs_symbol_test" in plan, plan

        with conn:
            conn.execute("DELETE FROM edges WHERE provenance = 'ast_import';")
            conn.execute("DELETE FROM code_couplings;")

        for task_text in (
            "Update Billing\\InvoiceService logic",
            "Update app\\billing\\invoiceservice logic",
            "Update billing\\invoiceservice logic",
        ):
            sl = idx.get_tiered_context_slice(task=task_text, tier="guardrails", use_semantic=False)
            cids = {c["id"] for c in sl.components}
            assert {"CMP-BILLING", "CMP-CHECKOUT", "CMP-RENEWALS"} <= cids, (task_text, cids)

        for query in (
            "app\\billing\\invoiceservice",
            "Billing\\InvoiceService",
            "App\\Billing\\InvoiceService::CHARGE",
            "Billing\\InvoiceService::charge",
            "billing\\invoiceservice::CHARGE",
        ):
            assert resolve_blast_radius_targets(conn, query) == ["CMP-BILLING"], query
            nbrs = execute_k_hop_traversal(conn, query, max_depth=1, min_confidence="derived")
            ref_ids = {n["id"] for n in nbrs if n["provenance"] == "ast_reference"}
            assert {"CMP-CHECKOUT", "CMP-RENEWALS"} <= ref_ids, (query, nbrs)

        # Qualified bare PHP query prunes unrelated bare `charge` method (CMP-BATTERY)
        for qual_q in ("InvoiceService::charge", "InvoiceService::CHARGE", "Billing\\InvoiceService::charge"):
            resolved_ids = [m["entity_id"] for m in resolve_symbol_or_path_in_db(conn, qual_q)]
            assert resolved_ids == ["CMP-BILLING"], (qual_q, resolved_ids)
            assert resolve_blast_radius_targets(conn, qual_q) == ["CMP-BILLING"], qual_q


def test_php_partial_namespace_fqcn_callers_and_query_resolver(tmp_path: Path) -> None:
    """_resolve_php_fqcn_query and partial-namespace lookup across both bare-leaf and full-FQCN PHP callers."""
    repo = tmp_path / "repo_php_fqcn_partial"
    eidos_dir = _bootstrap_php_invoice_repo(repo)
    write_text(
        repo / "src" / "Checkout" / "UseCaller.php",
        "<?php\nnamespace App\\Checkout;\nuse App\\Billing\\InvoiceService;\nclass UseCaller {\n"
        "    public function pay(int $cents): int {\n        $svc = new InvoiceService();\n"
        "        return $svc->charge($cents);\n    }\n}\n",
    )
    write_text(
        repo / "src" / "Webhooks" / "FqcnCaller.php",
        "<?php\nnamespace App\\Webhooks;\nclass FqcnCaller {\n"
        "    public function handle(int $cents): int {\n        $svc = new \\App\\Billing\\InvoiceService();\n"
        "        return $svc->charge($cents);\n    }\n}\n",
    )
    for cid, slug, sp in (
        ("CMP-USE-CALLER", "use_caller", "src/Checkout/UseCaller.php"),
        ("CMP-FQCN-CALLER", "fqcn_caller", "src/Webhooks/FqcnCaller.php"),
    ):
        write_text(
            eidos_dir / "architecture" / "components" / f"{slug}.md",
            f"---\ntype: tech/component\nid: {cid}\ntitle: {cid}\ncontainer: CNT-APP\n"
            f"domain: DOM-CORE\nstatus: active\nsource_path: {sp}\n---\n# {cid}\n",
        )

    with _open_index(repo, eidos_dir) as idx:
        idx.sync()
        conn = idx._get_connection()

        with conn:
            conn.execute(
                "INSERT OR IGNORE INTO symbol_references "
                "(source_file, entity_id, caller_symbol, referenced_symbol, ref_kind, line_num, is_test) "
                "VALUES (?, 'CMP-FQCN-CALLER', 'handle', ?, 'call', 5, 0);",
                ("src/Webhooks/FqcnCaller.php", "App\\Billing\\InvoiceService"),
            )
            conn.execute("DELETE FROM edges WHERE provenance = 'ast_import';")
            conn.execute("DELETE FROM code_couplings;")

        assert _resolve_php_fqcn_query(conn, "Billing\\InvoiceService") == "Billing\\InvoiceService"
        assert _resolve_php_fqcn_query(conn, "billing\\invoiceservice") == "billing\\invoiceservice"
        assert _resolve_php_fqcn_query(conn, "Billing\\InvoiceService::charge") == "Billing\\InvoiceService::charge"
        assert _resolve_php_fqcn_query(conn, "Billing\\InvoiceService::CHARGE") == "Billing\\InvoiceService::CHARGE"
        assert _resolve_php_fqcn_query(conn, "Billing\\InvoiceService::") is None
        assert _resolve_php_fqcn_query(conn, "\\::charge") is None

        for q in ("Billing\\InvoiceService", "Billing\\InvoiceService::charge"):
            assert [m["entity_id"] for m in resolve_symbol_or_path_in_db(conn, q)] == ["CMP-BILLING"], q
            assert resolve_blast_radius_targets(conn, q) == ["CMP-BILLING"], q
            nbrs = execute_k_hop_traversal(conn, q, max_depth=1, min_confidence="derived")
            ref_ids = {n["id"] for n in nbrs if n["provenance"] == "ast_reference"}
            assert {"CMP-USE-CALLER", "CMP-FQCN-CALLER"} <= ref_ids, (q, nbrs)

        for task_text in (
            "Refactor Billing\\InvoiceService settlement",
            "Refactor billing\\invoiceservice settlement",
        ):
            sl = idx.get_tiered_context_slice(task=task_text, tier="guardrails", use_semantic=False)
            cids = {c["id"] for c in sl.components}
            assert {"CMP-BILLING", "CMP-USE-CALLER", "CMP-FQCN-CALLER"} <= cids, (task_text, cids)


def test_memory_db_abs_blast_radius_and_wrong_case_pkg_prefix_shadowing() -> None:
    """Unmapped POSIX absolute paths on `:memory:` DBs and wrong-case package_path SQL LIKE shadowing."""
    with _memory_index_conn() as conn:
        with conn:
            conn.executemany(
                "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) "
                "VALUES (?, ?, ?, 'active', 'DOM-CORE', ?, '{}');",
                [
                    ("CNT-APP", "tech/container", "App", "eidos/architecture/containers/app.md"),
                    ("CMP-AUTH", "tech/component", "Auth", "eidos/architecture/components/auth.md"),
                    ("CMP-WRONG-CASE", "tech/component", "Wrong Case", "eidos/architecture/components/wrong.md"),
                ],
            )
            conn.executemany(
                "INSERT INTO symbol_mappings (symbol, entity_id, kind) VALUES (?, ?, ?);",
                [
                    ("src/auth/exact.py", "CMP-AUTH", "source_path"),
                    ("src", "CNT-APP", "package_path"),
                    ("src/Auth", "CMP-WRONG-CASE", "package_path"),
                ],
            )

        abs_q = "/opt/ci/workspace/src/auth/exact.py"
        assert [m["entity_id"] for m in resolve_symbol_or_path_in_db(conn, abs_q)] == ["CMP-AUTH"]
        assert resolve_blast_radius_targets(conn, abs_q) == ["CMP-AUTH"]

        # Wrong-case `src/Auth` SQL LIKE hit must not poison max_pkg_prefix_len and shadow real `src` owner
        assert [m["entity_id"] for m in resolve_symbol_or_path_in_db(conn, "src/auth/login.py")] == ["CNT-APP"]
        assert resolve_blast_radius_targets(conn, "src/auth/login.py") == ["CNT-APP"]


def test_resolve_symbol_or_path_active_beats_deprecated_patterns() -> None:
    with _memory_index_conn() as conn:
        with conn:
            conn.executemany(
                "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) "
                "VALUES (?, ?, ?, ?, 'DOM-CORE', ?, '{}');",
                [
                    ("CNT-BILLING", "tech/container", "Billing", "active", "eidos/architecture/containers/billing.md"),
                    (
                        "CMP-OLD-DEEP",
                        "tech/component",
                        "Old Deep Legacy",
                        "deprecated",
                        "eidos/architecture/components/old_deep.md",
                    ),
                    (
                        "CMP-RETIRED-EXACT",
                        "tech/component",
                        "Retired Exact",
                        "retired",
                        "eidos/architecture/components/retired_exact.md",
                    ),
                    ("CMP-PAY-V2", "tech/component", "Pay V2", "active", "eidos/architecture/components/pay_v2.md"),
                    ("CMP-PAY-V1", "tech/component", "Pay V1", "deprecated", "eidos/architecture/components/pay_v1.md"),
                    (
                        "CMP-LEGACY-ONLY",
                        "tech/component",
                        "Legacy Only",
                        "retired",
                        "eidos/architecture/components/legacy_only.md",
                    ),
                ],
            )
            conn.executemany(
                "INSERT INTO symbol_mappings (symbol, entity_id, kind) VALUES (?, ?, ?);",
                [
                    ("src/billing", "CNT-BILLING", "package_path"),
                    ("src/billing", "CNT-BILLING", "owned_path"),
                    ("src/billing/legacy", "CMP-OLD-DEEP", "package_path"),
                    ("src/billing/legacy/**", "CMP-OLD-DEEP", "owned_path"),
                    ("src/billing/exact.py", "CMP-RETIRED-EXACT", "source_path"),
                    ("src/billing/exact.py", "CMP-RETIRED-EXACT", "owned_path"),
                    ("src/payments/**", "CMP-PAY-V2", "owned_path"),
                    ("src/payments/**", "CMP-PAY-V1", "owned_path"),
                    ("legacy/archive/**", "CMP-LEGACY-ONLY", "owned_path"),
                ],
            )

        assert [m["entity_id"] for m in resolve_symbol_or_path_in_db(conn, "src/billing/legacy/invoice.py")] == [
            "CNT-BILLING"
        ]
        assert resolve_blast_radius_targets(conn, "src/billing/legacy/invoice.py") == ["CNT-BILLING"]
        assert [m["entity_id"] for m in resolve_symbol_or_path_in_db(conn, "src/billing/exact.py")] == ["CNT-BILLING"]
        assert resolve_blast_radius_targets(conn, "src/billing/exact.py") == ["CNT-BILLING"]
        assert [m["entity_id"] for m in resolve_symbol_or_path_in_db(conn, "src/payments/checkout.py")] == [
            "CMP-PAY-V2"
        ]
        assert [m["entity_id"] for m in resolve_symbol_or_path_in_db(conn, "legacy/archive/old.py")] == [
            "CMP-LEGACY-ONLY"
        ]


def test_blast_radius_preserves_contracts_invariants_and_unrelated_containers(tmp_path: Path) -> None:
    """resolve_blast_radius_targets keeps tech/contract, invariant, and non-parent tech/container matches."""
    live_idx = get_architectural_index()
    assert live_idx.resolve_blast_radius_targets("src/eidos/cli/main.py") == ["CMP-CLI-APP", "CTR-EIDOS-CLI"]
    assert live_idx.resolve_blast_radius_targets("src/eidos/portal/server.py") == [
        "CMP-PORTAL-SERVER",
        "CTR-EIDOS-PORTAL",
    ]

    repo = tmp_path / "repo_blast_contracts"
    eidos_dir = _bootstrap_domain_repo(repo)
    write_text(repo / "src" / "api" / "handler.py", "class SharedClient:\n    pass\n")
    write_text(repo / "src" / "api" / "openapi.yaml", "openapi: 3.1.0\ninfo:\n  title: API\n  version: 1.0.0\n")
    write_text(repo / "src" / "worker" / "client.py", "class SharedClient:\n    pass\n")
    write_text(
        eidos_dir / "architecture" / "containers" / "api.md",
        "---\ntype: tech/container\nid: CNT-API\ntitle: API Container\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/api\ndomain: DOM-CORE\n---\n# API\n",
    )
    write_text(
        eidos_dir / "architecture" / "components" / "api_cmp.md",
        "---\ntype: tech/component\nid: CMP-API\ntitle: API Component\nstatus: active\n"
        "container: CNT-API\ndomain: DOM-CORE\nsource_path: src/api/**\n---\n# API Component\n",
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "worker.md",
        "---\ntype: tech/container\nid: CNT-WORKER\ntitle: Standalone Worker\nstatus: active\n"
        "container_type: worker\nruntime: Python\nsource_path: src/worker\ndomain: DOM-CORE\n---\n# Worker\n",
    )
    write_text(
        eidos_dir / "architecture" / "contracts" / "openapi.md",
        "---\ntype: tech/contract\nid: CTR-OPENAPI\ntitle: OpenAPI Contract\nstatus: active\n"
        "protocol: openapi\ncontainer: CNT-API\nspecification_file: src/api/openapi.yaml\n---\n# OpenAPI\n",
    )

    with _open_index(repo, eidos_dir) as idx:
        idx.sync(force=True)
        conn = idx._get_connection()

        assert set(resolve_blast_radius_targets(conn, "SharedClient")) == {"CMP-API", "CNT-WORKER"}
        assert resolve_blast_radius_targets(conn, "src/api/handler.py") == ["CMP-API"]
        assert resolve_blast_radius_targets(conn, "src/api/openapi.yaml") == ["CMP-API", "CTR-OPENAPI"]


def test_incoming_refs_case_insensitive_and_fts_nonpositive_limit() -> None:
    """execute_incoming_references resolves entity IDs case-insensitively and execute_fts_query returns [] on limit <= 0."""
    with _memory_index_conn() as conn:
        with conn:
            conn.executemany(
                "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) "
                "VALUES (?, ?, ?, 'active', 'DOM-CORE', ?, '{}');",
                [
                    ("CNT-API", "tech/container", "API Container", "eidos/api.md"),
                    ("CMP-AUTH", "tech/component", "API Auth", "eidos/auth.md"),
                    ("CMP-BILL", "tech/component", "API Billing", "eidos/bill.md"),
                ],
            )
            conn.executemany(
                "INSERT INTO specs_fts (entity_id, title, jtbd_or_rule, body_text, keywords, symbols) "
                "VALUES (?, ?, '', 'API service', '', '');",
                [("CNT-API", "API Container"), ("CMP-AUTH", "API Auth"), ("CMP-BILL", "API Billing")],
            )
            conn.executemany(
                "INSERT INTO edges (source_id, target_id, rel_type, provenance, evidence) "
                "VALUES (?, 'CNT-API', 'depends_on', 'declared_spec', 'spec');",
                [("CMP-AUTH",), ("CMP-BILL",)],
            )

        upper_refs = execute_incoming_references(conn, "CNT-API")
        assert len(upper_refs) == 2
        assert execute_incoming_references(conn, "cnt-api") == upper_refs
        assert execute_incoming_references(conn, "CnT-aPi") == upper_refs

        assert len(execute_fts_query(conn, "API", limit=5, use_semantic=False)) == 3
        assert execute_fts_query(conn, "API", limit=0, use_semantic=False) == []
        assert execute_fts_query(conn, "API", limit=-1, use_semantic=False) == []
        assert execute_fts_query(conn, "API", limit=-5, use_semantic=False) == []


# ===========================================================================
# 6. Affected Tests, Hotspots, Governance Health, HTTP Linker & Repo Map
# ===========================================================================


def test_hotspots_count_go_package_csharp_namespace_and_java_import_refs(tmp_path: Path) -> None:
    # 1. Go package import
    go_repo = tmp_path / "go_repo"
    go_ed = _write_system_spec(go_repo / "eidos", title="Go App")
    write_text(go_repo / "go.mod", "module example.com/app\n\ngo 1.22\n")
    write_text(
        go_ed / "architecture" / "containers" / "svc.md",
        "---\ntype: tech/container\nid: CNT-GO\ntitle: Go Service\nstatus: active\n"
        "container_type: service\nruntime: Go\nsource_path:\n  - pkg\n  - cmd\n---\n# Go\n",
    )
    for cid, slug, sp in (
        ("CMP-BILLING", "billing", "pkg/billing"),
        ("CMP-API", "api", "cmd/api"),
        ("CMP-IDLE", "idle", "pkg/idle"),
    ):
        write_text(
            go_ed / "architecture" / "components" / f"{slug}.md",
            f"---\ntype: tech/component\nid: {cid}\ntitle: {cid}\nstatus: active\n"
            f"container: CNT-GO\nsource_path: {sp}\n---\n# {cid}\n",
        )
    write_text(
        go_repo / "pkg" / "billing" / "invoice.go", "package billing\n\nfunc CreateInvoice() int {\n    return 1\n}\n"
    )
    write_text(go_repo / "pkg" / "idle" / "idle.go", "package idle\n\nfunc CreateInvoice() int {\n    return 0\n}\n")
    write_text(
        go_repo / "cmd" / "api" / "main.go",
        'package main\n\nimport "example.com/app/pkg/billing"\n\n'
        "func Handle() {\n    billing.CreateInvoice()\n    billing.CreateInvoice()\n}\n",
    )

    with _open_index(go_repo, go_ed) as go_idx:
        go_idx.sync(force=True)
        go_hotspots = {
            h["entity_id"]: h
            for h in compute_architectural_hotspots(go_idx._get_connection(), go_repo, go_ed, limit=10)
        }
        assert go_hotspots["CMP-BILLING"]["incoming_fan_in"] == 1
        assert go_hotspots["CMP-BILLING"]["incoming_ref_count"] == 2
        assert go_hotspots["CMP-IDLE"]["incoming_ref_count"] == 0

    # 2. C# namespace import
    cs_repo = tmp_path / "cs_repo"
    cs_ed = _write_system_spec(cs_repo / "eidos", title="Dotnet App")
    write_text(
        cs_ed / "architecture" / "containers" / "svc.md",
        "---\ntype: tech/container\nid: CNT-CS\ntitle: CS Service\nstatus: active\n"
        "container_type: service\nruntime: .NET\nsource_path: src\n---\n# CS\n",
    )
    write_text(
        cs_ed / "architecture" / "components" / "billing.md",
        "---\ntype: tech/component\nid: CMP-CS-BILLING\ntitle: CS Billing\nstatus: active\n"
        "container: CNT-CS\nsource_path: src/Billing\n---\n# Billing\n",
    )
    write_text(
        cs_ed / "architecture" / "components" / "api.md",
        "---\ntype: tech/component\nid: CMP-CS-API\ntitle: CS API\nstatus: active\n"
        "container: CNT-CS\nsource_path: src/Api\n---\n# API\n",
    )
    write_text(
        cs_repo / "src" / "Billing" / "InvoiceService.cs",
        "namespace Acme.Billing;\n\npublic class InvoiceService {\n    public void CreateInvoice() {}\n}\n",
    )
    write_text(
        cs_repo / "src" / "Api" / "OrdersController.cs",
        "using Acme.Billing;\n\nnamespace Acme.Api;\n\npublic class OrdersController {\n"
        "    public void PlaceOrder() {\n        var svc = new InvoiceService();\n        svc.CreateInvoice();\n    }\n}\n",
    )

    with _open_index(cs_repo, cs_ed) as cs_idx:
        cs_idx.sync(force=True)
        cs_hotspots = {
            h["entity_id"]: h
            for h in compute_architectural_hotspots(cs_idx._get_connection(), cs_repo, cs_ed, limit=10)
        }
        assert cs_hotspots["CMP-CS-BILLING"]["incoming_fan_in"] == 1
        assert cs_hotspots["CMP-CS-BILLING"]["incoming_ref_count"] >= 2

    # 3. Java package/namespace import
    jv_repo = tmp_path / "jv_repo"
    jv_ed = _write_system_spec(jv_repo / "eidos", title="Java App")
    write_text(
        jv_ed / "architecture" / "containers" / "svc.md",
        "---\ntype: tech/container\nid: CNT-JV\ntitle: Java Service\nstatus: active\n"
        "container_type: service\nruntime: Java\nsource_path: src\n---\n# JV\n",
    )
    write_text(
        jv_ed / "architecture" / "components" / "billing.md",
        "---\ntype: tech/component\nid: CMP-JV-BILLING\ntitle: Java Billing\nstatus: active\n"
        "container: CNT-JV\nsource_path: src/main/java/com/acme/billing\n---\n# Billing\n",
    )
    write_text(
        jv_ed / "architecture" / "components" / "api.md",
        "---\ntype: tech/component\nid: CMP-JV-API\ntitle: Java API\nstatus: active\n"
        "container: CNT-JV\nsource_path: src/main/java/com/acme/api\n---\n# API\n",
    )
    write_text(
        jv_repo / "src" / "main" / "java" / "com" / "acme" / "billing" / "Ledger.java",
        "package com.acme.billing;\n\npublic class Ledger {\n    public void postEntry() {}\n}\n",
    )
    write_text(
        jv_repo / "src" / "main" / "java" / "com" / "acme" / "api" / "OrderApi.java",
        "package com.acme.api;\n\nimport com.acme.billing.Ledger;\n\npublic class OrderApi {\n"
        "    public void submit() {\n        Ledger l = new Ledger();\n        l.postEntry();\n    }\n}\n",
    )

    with _open_index(jv_repo, jv_ed) as jv_idx:
        jv_idx.sync(force=True)
        jv_hotspots = {
            h["entity_id"]: h
            for h in compute_architectural_hotspots(jv_idx._get_connection(), jv_repo, jv_ed, limit=10)
        }
        assert jv_hotspots["CMP-JV-BILLING"]["incoming_fan_in"] == 1
        assert jv_hotspots["CMP-JV-BILLING"]["incoming_ref_count"] >= 2


def test_affected_tests_cover_colocated_owners_across_tiers_1_3_4(tmp_path: Path) -> None:
    repo = tmp_path / "repo_coloc_tests"
    eidos_dir = _bootstrap_app_repo(repo)
    write_text(repo / "src" / "shared_gate.py", "def gate_check() -> bool:\n    return True\n")
    write_text(
        repo / "src" / "downstream.py",
        "from src.shared_gate import gate_check\ndef run_down():\n    return gate_check()\n",
    )
    write_text(repo / "src" / "shared_sib.py", "def sib_helper() -> bool:\n    return True\n")
    inv_auth = inv_id("COLOC-AUTH")
    inv_audit = inv_id("COLOC-AUDIT")
    inv_down = inv_id("COLOC-DOWN")
    inv_sib_a = inv_id("SIB-A")
    inv_sib_b = inv_id("SIB-B")
    write_text(repo / "tests" / "test_auth.py", f"def test_auth_inv():\n    # {inv_auth}\n    assert True\n")
    write_text(repo / "tests" / "test_audit.py", f"def test_audit_inv():\n    # {inv_audit}\n    assert True\n")
    write_text(repo / "tests" / "test_down.py", f"def test_down_inv():\n    # {inv_down}\n    assert True\n")
    write_text(repo / "tests" / "test_sib_a.py", f"def test_sib_a():\n    # {inv_sib_a}\n    assert True\n")
    write_text(repo / "tests" / "test_sib_b.py", f"def test_sib_b():\n    # {inv_sib_b}\n    assert True\n")

    for cid, sp, inv_key, tb in (
        ("CMP-AUTH", "src/shared_gate.py", inv_auth, "tests/test_auth.py::test_auth_inv"),
        ("CMP-AUDIT", "src/shared_gate.py", inv_audit, "tests/test_audit.py::test_audit_inv"),
        ("CMP-DOWN", "src/downstream.py", inv_down, "tests/test_down.py::test_down_inv"),
        ("CMP-SIB-A", "src/shared_sib.py", inv_sib_a, "tests/test_sib_a.py::test_sib_a"),
        ("CMP-SIB-B", "src/shared_sib.py", inv_sib_b, "tests/test_sib_b.py::test_sib_b"),
    ):
        write_text(
            eidos_dir / "architecture" / "components" / f"{cid.lower()}.md",
            f"---\ntype: tech/component\nid: {cid}\ntitle: {cid}\ncontainer: CNT-APP\n"
            f"domain: DOM-CORE\nstatus: active\nsource_path: {sp}\n"
            f"invariants:\n  - id: {inv_key}\n    rule: Rule for {cid}\n    test_binding: {tb}\n"
            f"---\n# {cid}\n",
        )

    with _open_index(repo, eidos_dir) as idx:
        idx.sync()
        conn = idx._get_connection()
        with conn:
            conn.execute(
                "INSERT OR REPLACE INTO edges (source_id, target_id, rel_type, provenance, evidence) "
                "VALUES ('CMP-DOWN', 'CMP-AUDIT', 'consumes_api', 'ast_import', 'src/downstream.py:1');"
            )
            conn.execute(
                "INSERT OR REPLACE INTO git_cochange_state (key, value) VALUES "
                "('status', 'ok'), ('total_weighted_commits', '100.0');"
            )
            conn.execute(
                "INSERT OR REPLACE INTO git_file_commits (file_path, commit_count, weighted_commits, last_commit_ts) VALUES "
                "('src/shared_gate.py', 5, 5.0, 1700000000), ('src/shared_sib.py', 5, 5.0, 1700000000);"
            )
            conn.execute(
                "INSERT OR REPLACE INTO git_cochange_pairs (file_a, file_b, cochange_count, weighted_score, last_commit_ts) "
                "VALUES ('src/shared_gate.py', 'src/shared_sib.py', 5, 4.5, 1700000000);"
            )

        affected = compute_affected_tests(conn, repo, eidos_dir, ["src/shared_gate.py"], include_cochange=True)
        targets_by_tier = {rec["target"]: rec["tier"] for rec in affected}
        assert targets_by_tier.get("tests/test_auth.py::test_auth_inv") == "direct_invariant"
        assert targets_by_tier.get("tests/test_audit.py::test_audit_inv") == "direct_invariant"
        assert targets_by_tier.get("tests/test_down.py::test_down_inv") == "downstream_invariant"
        assert targets_by_tier.get("tests/test_sib_a.py::test_sib_a") == "git_cochange_sibling_tests"
        assert targets_by_tier.get("tests/test_sib_b.py::test_sib_b") == "git_cochange_sibling_tests"


def test_http_linker_2col_rest_http_tables_and_skips_inactive_contracts(tmp_path: Path) -> None:
    repo = tmp_path / "repo_http_linker"
    eidos_dir = _bootstrap_app_repo(repo)
    write_text(
        eidos_dir / "architecture" / "containers" / "web.md",
        "---\ntype: tech/container\nid: CNT-WEB\ntitle: Web Frontend\ncontainer_type: webapp\n"
        "runtime: typescript\ndomain: DOM-CORE\nstatus: active\nsource_path: web\n---\n# Web Frontend\n",
    )
    write_text(
        eidos_dir / "architecture" / "contracts" / "orders_http.md",
        "---\ntype: tech/contract\nid: CTR-ORDERS\ntitle: Orders REST API\ncontainer: CNT-APP\n"
        "protocol: rest_http\nstatus: active\n---\n# Orders REST API\n\n"
        "| Method | Endpoint |\n| --- | --- |\n"
        "| GET | `/api/v1/orders` |\n"
        "| POST | `/api/v1/orders` |\n"
        "| PUT | `/api/v1/orders/{id}` |\n"
        "| DELETE | `/api/v1/orders/{id}` |\n",
    )
    write_text(
        eidos_dir / "architecture" / "contracts" / "legacy_retired.md",
        "---\ntype: tech/contract\nid: CTR-RETIRED\ntitle: Retired Legacy API\ncontainer: CNT-APP\n"
        "protocol: rest_http\nstatus: retired\n---\n# Retired Legacy API\n\n"
        "| Method | Endpoint |\n| --- | --- |\n"
        "| GET | `/api/v1/legacy` |\n"
        "| POST | `/api/v1/orders` |\n",
    )
    write_text(
        repo / "web" / "client.ts",
        "export async function callAll(id: string) {\n"
        "  await fetch('/api/v1/orders', { method: 'GET' });\n"
        "  await fetch('/api/v1/orders', { method: 'POST' });\n"
        "  await fetch(`/api/v1/orders/${id}`, { method: 'PUT' });\n"
        "  await fetch(`/api/v1/orders/${id}`, { method: 'DELETE' });\n"
        "  await fetch('/api/v1/legacy', { method: 'GET' });\n"
        "}\n",
    )

    with _open_index(repo, eidos_dir) as idx:
        idx.sync()
        conn = idx._get_connection()

        routes = _extract_contract_http_routes(conn, repo)
        for verb, path in (
            ("GET", "/api/v1/orders"),
            ("POST", "/api/v1/orders"),
            ("PUT", "/api/v1/orders/{*}"),
            ("DELETE", "/api/v1/orders/{*}"),
        ):
            ctr_ids = [entry[0] for entry in routes.get((verb, path), ())]
            assert "CTR-ORDERS" in ctr_ids, f"Missing 2-column route {(verb, path)}: {routes}"
            assert "CTR-RETIRED" not in ctr_ids
        assert ("GET", "/api/v1/legacy") not in routes

        http_edges = {
            (r[0], r[1], r[2])
            for r in conn.execute(
                "SELECT source_id, target_id, rel_type FROM edges WHERE provenance = 'ast_http';"
            ).fetchall()
        }
        assert ("CNT-WEB", "CTR-ORDERS", "consumes") in http_edges
        assert ("CNT-WEB", "CTR-RETIRED", "consumes") not in http_edges


def test_governance_health_placeholders_and_hotspots_inactive_entity_invariants(tmp_path: Path) -> None:
    repo = tmp_path / "repo_health_hotspots"
    eidos_dir = _bootstrap_app_repo(repo)
    write_text(repo / "src" / "active_svc.py", "def active_op() -> int:\n    return 1\n")
    inv_cmp_old = inv_id("CMP-OLD")
    inv_cnt_old = inv_id("CNT-OLD")
    inv_pol_old = inv_id("POL-OLD")
    write_text(
        repo / "tests" / "test_shared.py",
        "from src.active_svc import active_op\ndef test_shared():\n"
        f"    # {inv_pol_old} {inv_cmp_old} {inv_cnt_old}\n"
        "    assert active_op() == 1\n",
    )

    write_text(
        eidos_dir / "architecture" / "components" / "active_svc.md",
        "---\ntype: tech/component\nid: CMP-ACTIVE\ntitle: Active Service\ncontainer: CNT-APP\n"
        "domain: DOM-CORE\nstatus: active\nsource_path: src/active_svc.py\n---\n# Active Service\n",
    )
    write_text(
        eidos_dir / "architecture" / "components" / "retired_svc.md",
        "---\ntype: tech/component\nid: CMP-OLD\ntitle: Retired Service\ncontainer: CNT-APP\n"
        "domain: DOM-CORE\nstatus: retired\ninvariants:\n"
        f"  - id: {inv_cmp_old}\n    rule: Retired component invariant\n    test_binding: tests/test_shared.py::test_shared\n"
        "---\n# Retired Service\n",
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "old_cnt.md",
        "---\ntype: tech/container\nid: CNT-OLD\ntitle: Deprecated Container\ncontainer_type: service\n"
        "runtime: python\ndomain: DOM-CORE\nstatus: deprecated\ninvariants:\n"
        f"  - id: {inv_cnt_old}\n    rule: Deprecated container invariant\n    test_binding: tests/test_shared.py::test_shared\n"
        "---\n# Deprecated Container\n",
    )
    write_text(
        eidos_dir / "policies" / "old_pol.md",
        "---\ntype: product/policy\nid: POL-OLD\ntitle: Deprecated Policy\ncategory: security\n"
        "severity: high\nstatus: deprecated\ninvariants:\n"
        f"  - id: {inv_pol_old}\n    rule: Deprecated policy invariant\n    test_binding: tests/test_shared.py::test_shared\n"
        "---\n# Deprecated Policy\n",
    )
    write_text(
        eidos_dir / "domains" / "core" / "capabilities" / "cap_placeholders.md",
        "---\ntype: product/capability\nid: CAP-PLACEHOLDERS\ntitle: Placeholder Bindings\n"
        "domain: DOM-CORE\nstatus: active\ntechnical:\n  invariants:\n"
        f"    - id: {inv_id('PH-TBD')}\n      rule: TBD rule\n      test_binding: TBD\n"
        f"    - id: {inv_id('PH-NONE')}\n      rule: None rule\n      test_binding: None\n"
        f"    - id: {inv_id('PH-NA')}\n      rule: N/A rule\n      test_binding: N/A\n"
        "---\n# Placeholder Bindings\n",
    )

    with _open_index(repo, eidos_dir) as idx:
        idx.sync()
        conn = idx._get_connection()

        health = compute_governance_health(conn, repo, eidos_dir)
        assert health["capabilities"]["total_invariants"] == 3
        assert health["capabilities"]["bound_invariants"] == 0
        assert health["capabilities"]["with_bound_invariants"] == 0

        hs_map = {h["entity_id"]: h for h in compute_architectural_hotspots(conn, repo, eidos_dir, limit=10)}
        assert hs_map["CMP-ACTIVE"]["invariant_count"] == 0, hs_map["CMP-ACTIVE"]


def test_repo_map_polyglot_centrality_for_go_csharp_and_php(tmp_path: Path) -> None:
    repo = tmp_path / "repo_map_polyglot"
    eidos_dir = _bootstrap_app_repo(repo)
    with _open_index(repo, eidos_dir) as idx:
        idx.sync()
        conn = idx._get_connection()
        with conn:
            conn.executemany(
                """
                INSERT INTO code_symbols
                (file_path, symbol, kind, parent_symbol, line_start, line_end, signature, entity_id, is_primary, is_test)
                VALUES (?, ?, ?, '', 1, 5, ?, ?, 1, 0);
                """,
                [
                    ("pkg/aaa_unused.go", "UnusedGoFn", "function", "func UnusedGoFn()", "CMP-GO-UNUSED"),
                    ("pkg/billing/zeta_core.go", "CoreGoBill", "function", "func CoreGoBill()", "CMP-GO-CORE"),
                    ("pkg/caller/main.go", "MainRun", "function", "func MainRun()", "CMP-GO-CALLER"),
                    ("cs/AaaUnused.cs", "UnusedCs", "class", "class UnusedCs", "CMP-CS-UNUSED"),
                    ("cs/Billing/ZetaEngine.cs", "Acme.Billing", "namespace", "", "CMP-CS-CORE"),
                    ("cs/Billing/ZetaEngine.cs", "ZetaEngine", "class", "class ZetaEngine", "CMP-CS-CORE"),
                    ("cs/Api/Controller.cs", "ApiCtrl", "class", "class ApiCtrl", "CMP-CS-CALLER"),
                    ("php/AaaUnused.php", "App\\Unused\\AaaUnused", "class", "class AaaUnused", "CMP-PHP-UNUSED"),
                    (
                        "php/Billing/ZetaLedger.php",
                        "App\\Billing\\ZetaLedger",
                        "class",
                        "class ZetaLedger",
                        "CMP-PHP-CORE",
                    ),
                    ("php/Api/Handler.php", "App\\Api\\Handler", "class", "class Handler", "CMP-PHP-CALLER"),
                ],
            )
            conn.executemany(
                """
                INSERT INTO code_couplings
                (source_entity_id, target_entity_id, source_cnt_id, target_cnt_id, provenance, src_file, line_start, target_ref)
                VALUES (?, ?, 'CNT-APP', 'CNT-APP', 'ast_import', ?, 1, ?);
                """,
                [
                    ("CMP-GO-CALLER", "CMP-GO-CORE", "pkg/caller/main.go", "pkg/billing"),
                    ("CMP-CS-CALLER", "CMP-CS-CORE", "cs/Api/Controller.cs", "namespace:Acme.Billing"),
                    ("CMP-PHP-CALLER", "CMP-PHP-CORE", "php/Api/Handler.php", "php/Billing/ZetaLedger.php"),
                ],
            )
            conn.executemany(
                """
                INSERT INTO symbol_references
                (source_file, entity_id, caller_symbol, referenced_symbol, ref_kind, line_num, is_test)
                VALUES (?, ?, 'run', ?, 'call', 2, 0);
                """,
                [
                    ("pkg/caller/main.go", "CMP-GO-CALLER", "CoreGoBill"),
                    ("cs/Api/Controller.cs", "CMP-CS-CALLER", "ZetaEngine"),
                    ("php/Api/Handler.php", "CMP-PHP-CALLER", "ZetaLedger"),
                ],
            )

        repo_map = generate_repo_map_from_db(conn, max_tokens=2000)
        assert repo_map.index("pkg/billing/zeta_core.go") < repo_map.index("pkg/aaa_unused.go")
        assert repo_map.index("cs/Billing/ZetaEngine.cs") < repo_map.index("cs/AaaUnused.cs")
        assert repo_map.index("php/Billing/ZetaLedger.php") < repo_map.index("php/AaaUnused.php")


# ===========================================================================
# 7. Context Slicing, Design Manifests, Budgets & Inactive Spec Filtering
# ===========================================================================


def test_relative_markdown_container_and_domain_refs_in_context(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    ed = _write_system_spec(repo / "eidos")
    inv_handler = inv_id("HANDLER-SAFE")
    write_text(
        ed / "domains" / "dom-billing.md",
        "---\ntype: product/domain\nid: DOM-BILLING\ntitle: Billing Domain\nstatus: active\n---\n# Billing\n",
    )
    write_text(
        ed / "architecture" / "containers" / "cnt-api.md",
        "---\ntype: tech/container\nid: CNT-API\ntitle: API Service\nstatus: active\n"
        "container_type: service\nruntime: Python\ndomain: ../../domains/dom-billing.md\n"
        "source_path: src/api\n---\n# API\n",
    )
    write_text(
        ed / "architecture" / "components" / "cmp-handler.md",
        "---\ntype: tech/component\nid: CMP-HANDLER\ntitle: Billing Handler\nstatus: active\n"
        "container: ../containers/cnt-api.md\nsource_path: src/api/handler.py\n"
        f"invariants:\n  - id: {inv_handler}\n    rule: Handler validates amounts\n---\n# Handler\n",
    )
    write_text(
        ed / "capabilities" / "cap-invoicing.md",
        "---\ntype: product/capability\nid: CAP-INVOICING\ntitle: Invoicing\nstatus: active\n"
        "domain: ../domains/dom-billing.md\n---\n# Invoicing\n",
    )
    write_text(
        ed / "design" / "systems" / "core" / "system.md",
        "---\ntype: design/system\nid: DS-CORE\ntitle: Core Design\nstatus: active\n---\n# DS\n",
    )
    write_text(
        ed / "design" / "clients" / "web" / "client.md",
        "---\ntype: design/client\nid: CLT-WEB\ntitle: Web Client\nstatus: active\n"
        "container: ../../../architecture/containers/cnt-api.md\n"
        "design_system: ../../systems/core/system.md\n---\n# Web\n",
    )
    write_text(repo / "src" / "api" / "handler.py", "def handle_invoice() -> bool:\n    return True\n")

    with _open_index(repo, ed) as idx:
        idx.sync(force=True)
        sl = idx.get_tiered_context_slice(component="CMP-HANDLER", tier="deep")
        comp_map = {c["id"]: c for c in sl.components}
        assert {"CMP-HANDLER", "CNT-API"} <= set(comp_map)

        cmp_entry = comp_map["CMP-HANDLER"]
        cnt_entry = comp_map["CNT-API"]
        assert cmp_entry["container"] == "CNT-API"
        assert cmp_entry["domain"] == "DOM-BILLING"
        assert cmp_entry["domain_path"] == "eidos/domains/dom-billing.md"
        assert cnt_entry["domain"] == "DOM-BILLING"
        assert cnt_entry["domain_path"] == "eidos/domains/dom-billing.md"
        assert {"CLT-WEB", "DS-CORE"} <= {d["id"] for d in cmp_entry.get("design") or []}
        assert "CAP-INVOICING" in {c["id"] for c in sl.capabilities}

        sl_inv = idx.get_tiered_context_slice(component=inv_handler, tier="deep")
        assert {"CMP-HANDLER", "CNT-API"} <= {c["id"] for c in sl_inv.components}


def test_uic_invariant_expands_to_owning_ui_component_and_container(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    ed = _write_system_spec(repo / "eidos")
    inv_uic = inv_id("UIC-ARIA")
    write_text(
        ed / "architecture" / "containers" / "web.md",
        "---\ntype: tech/container\nid: CNT-WEB\ntitle: Web Frontend\nstatus: active\n"
        "container_type: spa\nruntime: React\nsource_path: src/web\n---\n# Web\n",
    )
    write_text(
        ed / "design" / "systems" / "core" / "system.md",
        "---\ntype: design/system\nid: DS-CORE\ntitle: Core Design\nstatus: active\n---\n# DS\n",
    )
    write_text(
        ed / "design" / "clients" / "web" / "client.md",
        "---\ntype: design/client\nid: CLT-WEB\ntitle: Web Client\nstatus: active\n"
        "container: CNT-WEB\ndesign_system: DS-CORE\n---\n# Client\n",
    )
    write_text(
        ed / "design" / "systems" / "core" / "components" / "button.md",
        "---\ntype: design/ui-component\nid: UIC-BUTTON\ntitle: Button\nstatus: active\n"
        f"design_system: DS-CORE\ninvariants:\n  - id: {inv_uic}\n    rule: Button renders accessible aria-label\n"
        "---\n# Button\n",
    )

    with _open_index(repo, ed) as idx:
        idx.sync(force=True)
        sl_uic = idx.get_tiered_context_slice(component="UIC-BUTTON", tier="deep")
        sl_inv = idx.get_tiered_context_slice(component=inv_uic, tier="deep")
        assert [c["id"] for c in sl_uic.components] == ["CNT-WEB"]
        assert [c["id"] for c in sl_inv.components] == ["CNT-WEB"]
        assert inv_uic in {i["id"] for i in sl_inv.invariants}


def test_planned_glob_fallback_supports_trailing_double_star(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    ed = _write_system_spec(repo / "eidos")
    write_text(
        ed / "architecture" / "containers" / "platform.md",
        "---\ntype: tech/container\nid: CNT-PLATFORM\ntitle: Platform\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: services\n---\n# Platform\n",
    )
    write_text(
        ed / "architecture" / "components" / "billing.md",
        "---\ntype: tech/component\nid: CMP-BILLING\ntitle: Billing\nstatus: active\n"
        "container: CNT-PLATFORM\nsource_path: services/billing/**\n---\n# Billing\n",
    )
    write_text(
        ed / "architecture" / "components" / "payments.md",
        "---\ntype: tech/component\nid: CMP-PAYMENTS\ntitle: Payments\nstatus: active\n"
        "container: CNT-PLATFORM\nsource_path: services/{pay,refund}/**\n---\n# Payments\n",
    )

    # services/ directory intentionally does NOT exist on disk yet
    with _open_index(repo, ed) as idx:
        idx.sync(force=True)
        for query_pat in ("services/billing/*.py", "services/billing/**/*.py", "services/billing/**"):
            sl = idx.get_tiered_context_slice(files=[query_pat], tier="guardrails")
            assert "CMP-BILLING" in {c["id"] for c in sl.components}, f"Failed for {query_pat}"

        sl_brace = idx.get_tiered_context_slice(files=["services/pay/*.py"], tier="guardrails")
        assert "CMP-PAYMENTS" in {c["id"] for c in sl_brace.components}

        sl_other = idx.get_tiered_context_slice(files=["services/unrelated/*.py"], tier="guardrails")
        assert "CMP-BILLING" not in {c["id"] for c in sl_other.components}


def test_context_slice_resolves_slashed_tokens_manifest_paths(tmp_path: Path) -> None:
    repo = tmp_path / "repo_manifest_paths"
    eidos_dir = _bootstrap_app_repo(repo)
    valid_tokens = '{"color": {"brand": {"$type": "color", "$value": "#112233"}}}\n'
    write_text(eidos_dir / "design" / "web" / "tokens.json", valid_tokens)
    write_text(eidos_dir / "design" / "mobile" / "tokens" / "core.json", valid_tokens)
    write_text(eidos_dir / "design" / "brand.json", valid_tokens)
    write_text(repo / "shared" / "theme.json", valid_tokens)

    for ds_id, fp, manifest in (
        ("DS-DOT", eidos_dir / "design" / "web" / "system.md", "./tokens.json"),
        ("DS-SUB", eidos_dir / "design" / "mobile" / "system.md", "tokens/core.json"),
        ("DS-EIDOS", eidos_dir / "design" / "desktop" / "system.md", "design/brand.json"),
        ("DS-REPO", eidos_dir / "design" / "cli" / "system.md", "shared/theme.json"),
    ):
        write_text(
            fp,
            f"---\ntype: design/system\nid: {ds_id}\ntitle: {ds_id}\nstatus: active\n"
            f"tokens:\n  manifest: {manifest}\n---\n# {ds_id}\n",
        )

    with _open_index(repo, eidos_dir) as idx:
        idx.sync()
        for rel_json, expected_ds in (
            ("eidos/design/web/tokens.json", "DS-DOT"),
            ("eidos/design/mobile/tokens/core.json", "DS-SUB"),
            ("eidos/design/brand.json", "DS-EIDOS"),
            ("shared/theme.json", "DS-REPO"),
        ):
            sl = idx.get_tiered_context_slice(files=[rel_json], tier="guardrails", use_semantic=False)
            assert expected_ds in sl.matched_reasons, (rel_json, expected_ds, sl.matched_reasons)


def test_tokens_manifest_context_lookup_rejects_escaping_broken_and_looping_symlinks(tmp_path: Path) -> None:
    outside_tokens = write_text(
        tmp_path / "outside_tokens.json",
        '{"color": {"brand": {"$type": "color", "$value": "#000000"}}}\n',
    )
    repo = tmp_path / "repo_manifest_sym"
    eidos_dir = _bootstrap_app_repo(repo)
    valid_json = '{"color": {"primary": {"$type": "color", "$value": "#112233"}}}\n'

    write_text(eidos_dir / "design" / "systems" / "valid" / "tokens.json", valid_json)
    real_shared_tokens = write_text(repo / "shared" / "tokens.json", valid_json)
    intra_dir = eidos_dir / "design" / "systems" / "intra"
    intra_dir.mkdir(parents=True, exist_ok=True)
    (intra_dir / "tokens_link.json").symlink_to(real_shared_tokens)

    esc_dir = eidos_dir / "design" / "systems" / "escape"
    esc_dir.mkdir(parents=True, exist_ok=True)
    (esc_dir / "escape_tokens.json").symlink_to(outside_tokens)

    loop_dir = eidos_dir / "design" / "systems" / "loop"
    loop_dir.mkdir(parents=True, exist_ok=True)
    os.symlink("loop_b.json", loop_dir / "loop_a.json")
    os.symlink("loop_a.json", loop_dir / "loop_b.json")

    os.symlink("cyc_b", repo / "cyc_a")
    os.symlink("cyc_a", repo / "cyc_b")

    (repo / "parent_link").symlink_to(tmp_path)

    broken_dir = eidos_dir / "design" / "systems" / "broken"
    broken_dir.mkdir(parents=True, exist_ok=True)
    (broken_dir / "broken.json").symlink_to(broken_dir / "missing.json")

    for ds_id, ds_fp, manifest in (
        ("DS-VALID", eidos_dir / "design" / "systems" / "valid" / "system.md", "tokens.json"),
        ("DS-INTRA", intra_dir / "system.md", "tokens_link.json"),
        ("DS-PLANNED", eidos_dir / "design" / "systems" / "planned" / "system.md", "planned_tokens.json"),
        ("DS-ESCAPE", esc_dir / "system.md", "escape_tokens.json"),
        ("DS-LOOP", loop_dir / "system.md", "loop_a.json"),
        ("DS-DIR-LOOP", eidos_dir / "design" / "systems" / "dirloop" / "system.md", "cyc_a/tokens.json"),
        (
            "DS-BOUNCE",
            eidos_dir / "design" / "systems" / "bounce" / "system.md",
            f"parent_link/{repo.name}/shared/tokens.json",
        ),
        ("DS-BROKEN", broken_dir / "system.md", "broken.json"),
    ):
        write_text(
            ds_fp,
            f"---\ntype: design/system\nid: {ds_id}\ntitle: {ds_id}\nstatus: active\n"
            f"tokens:\n  manifest: {manifest}\n---\n# {ds_id}\n",
        )

    with _open_index(repo, eidos_dir) as idx:
        idx.sync()

        for query_file, forbidden_ds in (
            ("eidos/design/systems/escape/escape_tokens.json", "DS-ESCAPE"),
            ("eidos/design/systems/loop/loop_a.json", "DS-LOOP"),
            ("cyc_a/tokens.json", "DS-DIR-LOOP"),
            (f"parent_link/{repo.name}/shared/tokens.json", "DS-BOUNCE"),
            ("shared/tokens.json", "DS-BOUNCE"),
            ("eidos/design/systems/broken/broken.json", "DS-BROKEN"),
        ):
            sl = idx.get_tiered_context_slice(files=[query_file], tier="guardrails", use_semantic=False)
            assert forbidden_ds not in sl.matched_reasons, (query_file, forbidden_ds, sl.matched_reasons)

        for query_file, expected_ds in (
            ("eidos/design/systems/valid/tokens.json", "DS-VALID"),
            ("shared/tokens.json", "DS-INTRA"),
            ("eidos/design/systems/planned/planned_tokens.json", "DS-PLANNED"),
        ):
            sl = idx.get_tiered_context_slice(files=[query_file], tier="guardrails", use_semantic=False)
            assert expected_ds in sl.matched_reasons, (query_file, expected_ds, sl.matched_reasons)


def test_tiered_context_slice_budget_cache_is_sound_upper_bound() -> None:
    def _make_slice() -> TieredContextSlice:
        caps = [
            {
                "id": f"CAP-{i}",
                "title": f"Capability {i} — Unicode dash title",
                "domain": "DOM-CORE",
                "status": "active",
                "file_path": f"eidos/domains/core/capabilities/cap_{i}.md",
                "business": {"personas": [f"PER-{i}A", f"PER-{i}B"], "policies": [f"POL-{i}"]},
                "experience": {"screens": [f"SCR-{i}"], "flows": [f"FLOW-{i}"]},
                "technical": {
                    "invariants": [
                        {"id": inv_id(f"CAP-{i}-{j}"), "rule": f"Rule {j} — must preserve invariant — strict"}
                        for j in range(4)
                    ]
                },
            }
            for i in range(6)
        ]
        comps = [
            {
                "id": f"CMP-{i}",
                "title": f"Component {i} — service",
                "type": "tech/component",
                "container": "CNT-APP",
                "source_path": [f"src/comp_{i}/a.py", f"src/comp_{i}/b.py", f"src/comp_{i}/c.py"],
                "file_path": f"eidos/architecture/components/comp_{i}.md",
                "design": [{"id": f"DS-{i}", "title": f"Design System {i} — tokens"}],
                "contracts": {"provides": [f"CTR-P-{i}"], "consumes": [f"CTR-C-{i}"]},
                "invariants": [{"id": inv_id(f"C-{i}"), "rule": f"Component {i} invariant — UTF-8 check"}],
            }
            for i in range(5)
        ]
        return TieredContextSlice(
            query={"task": "budget soundness"},
            tier="guardrails",
            components=comps,
            capabilities=caps,
            invariants=[
                {
                    "id": inv_id(f"TOP-{i}"),
                    "rule": f"Top invariant {i} — ensures UTF-8 byte accounting works cleanly",
                    "test_binding": f"tests/test_inv_{i}.py::test_rule_{i}",
                    "source_id": "CMP-0",
                    "has_test_coverage": True,
                }
                for i in range(4)
            ],
            matched_reasons={f"CAP-{i}": [f"Matched capability CAP-{i} — reason"] for i in range(6)},
            provenance_tags={
                f"CMP-{i}": {"provenance": "declared_spec", "confidence": "observed", "evidence": f"src/comp_{i}/a.py"}
                for i in range(5)
            },
        )

    for compact_dec in (False, True):
        sl = _make_slice()
        sl._compact_decisions = compact_dec
        sl._exceeds_budget(10)
        for lst in (sl.capabilities, sl.invariants, sl.components):
            while len(lst) > 1:
                sl._pop_item(lst)
                lb = sl.__dict__.get("_json_char_lb", 0)
                if lb > 0:
                    actual_json_len = len(orjson.dumps(sl.to_dict(), option=orjson.OPT_INDENT_2)) + 24
                    assert lb <= actual_json_len, (compact_dec, lb, actual_json_len)

    cached_slice = _make_slice()
    cached_slice._enforce_token_budget({"CMP-0"}, tier_budgets={"guardrails": 650})

    uncached_slice = _make_slice()
    orig_pop = uncached_slice._pop_item

    def _pop_and_invalidate(lst: list[dict[str, Any]], idx: int = -1) -> None:
        orig_pop(lst, idx)
        uncached_slice._invalidate_budget_cache()

    uncached_slice._pop_item = _pop_and_invalidate  # type: ignore[method-assign]
    uncached_slice._enforce_token_budget({"CMP-0"}, tier_budgets={"guardrails": 650})

    assert [c["id"] for c in cached_slice.capabilities] == [c["id"] for c in uncached_slice.capabilities]
    assert [c["id"] for c in cached_slice.components] == [c["id"] for c in uncached_slice.components]
    assert [i["id"] for i in cached_slice.invariants] == [i["id"] for i in uncached_slice.invariants]


def test_component_md_upper_bound_sound_across_tiers_and_compact_modes() -> None:
    """Component `md_ub` must always be >= `actual_md_removed` (including `file_path` in anchor & compact decisions)."""

    def _make_slice(tier: str) -> TieredContextSlice:
        comps = [
            {
                "id": f"CMP-{i}",
                "title": f"Component {i}",
                "type": "tech/component",
                "container": "CNT-APP",
                "source_path": f"src/comp_{i}.py",
                "file_path": f"eidos/architecture/components/very_long_nested_directory_name/component_spec_file_{i}.md",
                "decisions": [
                    {
                        "id": f"DEC-{i}-{j}",
                        "title": f"Decision {j}",
                        "decision": "Use X. " + ("detailed rationale text explaining why option X wins " * 3),
                        "rationale": "Short. " + ("extended rationale explanation covering constraints " * 3),
                        "rejected_alternatives": [
                            {
                                "option": f"RejectedAltA_{i}_{j}_long_name",
                                "reason_rejected": "Too slow. Extra details.",
                            },
                            {
                                "option": f"RejectedAltB_{i}_{j}_long_name",
                                "reason_rejected": "Too complex. Extra details.",
                            },
                        ],
                    }
                    for j in range(3)
                ],
            }
            for i in range(6)
        ]
        return TieredContextSlice(
            query={"task": "md_ub soundness"},
            tier=tier,
            components=comps,
            matched_reasons={f"CMP-{i}": ["Matched component"] for i in range(6)},
            provenance_tags={
                f"CMP-{i}": {"provenance": "declared_spec", "confidence": "observed", "evidence": f"src/comp_{i}.py"}
                for i in range(6)
            },
        )

    for tier in ("anchor", "guardrails", "deep"):
        for compact_dec in (False, True):
            for compact_prose in (False, True):
                sl = _make_slice(tier)
                sl._compact_decisions = compact_dec
                sl._compact_prose = compact_prose
                sl._exceeds_budget(10)
                while len(sl.components) > 1:
                    md_before = len(sl.to_markdown())
                    sl._pop_item(sl.components)
                    md_after = len(sl.to_markdown())
                    md_lb = sl.__dict__.get("_md_char_lb", 0)
                    md_tok_lb = sl.__dict__.get("_md_tok_lb", 0)
                    json_lb = sl.__dict__.get("_json_char_lb", 0)
                    if md_lb > 0:
                        assert md_lb <= md_after, (tier, compact_dec, compact_prose, md_lb, md_after, md_before)
                    if md_tok_lb > 0:
                        assert md_tok_lb <= sl._estimate_tokens()
                    if json_lb > 0:
                        assert json_lb <= len(orjson.dumps(sl.to_dict(), option=orjson.OPT_INDENT_2)) + 24

        budget = 260 if tier == "anchor" else (700 if tier == "guardrails" else 1400)
        cached = _make_slice(tier)
        cached._enforce_token_budget({"CMP-0"}, tier_budgets={tier: budget})

        uncached = _make_slice(tier)
        orig_pop = uncached._pop_item

        def _pop_no_cache(lst: list[dict[str, Any]], idx: int = -1, _orig=orig_pop, _sl=uncached) -> None:
            _orig(lst, idx)
            _sl._invalidate_budget_cache()

        uncached._pop_item = _pop_no_cache  # type: ignore[method-assign]
        uncached._enforce_token_budget({"CMP-0"}, tier_budgets={tier: budget})
        assert [c["id"] for c in cached.components] == [c["id"] for c in uncached.components], tier


def test_pop_item_cleans_reasons_on_early_returns_and_anchor_file_path_md_ub() -> None:
    def _make_comp(i: int) -> dict[str, Any]:
        return {
            "id": f"CMP-{i}",
            "title": f"Component {i}",
            "type": "tech/component",
            "container": "CNT-APP",
            "source_path": f"src/comp_{i}.py",
            "file_path": f"eidos/architecture/components/deeply/nested/path/component_spec_document_{i}.md",
        }

    # 1. Early cache-invalidation return paths in _pop_item must pop matched_reasons & provenance_tags
    sl = TieredContextSlice(
        query={"task": "early pop cleanup"},
        tier="guardrails",
        components=[_make_comp(i) for i in range(5)],
        capabilities=[
            {"id": "CAP-0", "title": "Cap 0", "domain": "DOM-CORE", "status": "active"},
            {"id": "CAP-1", "title": "Cap 1", "domain": "DOM-CORE", "status": "active"},
        ],
        memories=[{"id": "MEM-1", "category": "feedback", "summary": "Remember X", "freshness": "fresh"}],
        matched_reasons={
            **{f"CMP-{i}": [f"Reason {i}"] for i in range(5)},
            "CAP-0": ["Cap reason 0"],
            "CAP-1": ["Cap reason 1"],
            "MEM-1": ["Memory reason"],
            "DOM-CORE": ["Expanded domain reason"],
            "DS-WEB": ["Expanded design system reason"],
        },
        provenance_tags={
            **{
                f"CMP-{i}": {"provenance": "declared_spec", "confidence": "observed", "evidence": f"src/comp_{i}.py"}
                for i in range(5)
            },
            "CAP-0": {"provenance": "declared_spec", "confidence": "observed", "evidence": "cap0"},
            "MEM-1": {"provenance": "declared_spec", "confidence": "observed", "evidence": "mem1"},
        },
    )

    sl._pop_item(sl.memories)
    assert "MEM-1" not in sl.matched_reasons and "MEM-1" not in sl.provenance_tags

    sl._pop_item(sl.capabilities, 0)
    assert "CAP-0" not in sl.matched_reasons and "CAP-0" not in sl.provenance_tags
    assert "CAP-1" in sl.matched_reasons

    for pop_idx, expected_removed in ((-1, "CMP-4"), (-1, "CMP-3"), (1, "CMP-1"), (0, "CMP-0")):
        sl._pop_item(sl.components, pop_idx)
        assert expected_removed not in sl.matched_reasons and expected_removed not in sl.provenance_tags

    assert "DOM-CORE" in sl.matched_reasons and "DS-WEB" in sl.matched_reasons

    # 2. Anchor-tier md_ub accounts for file_path rendered in Markdown even though anchor JSON omits file_path
    anchor_sl = TieredContextSlice(
        query={"task": "anchor file_path ub"},
        tier="anchor",
        components=[_make_comp(i) for i in range(7)],
        matched_reasons={f"CMP-{i}": [f"Matched {i}"] for i in range(7)},
    )
    anchor_sl._exceeds_budget(10)
    assert "file_path" not in anchor_sl._project_component(anchor_sl.components[-1], 6)
    assert "Specification:" in anchor_sl.to_markdown()

    md_before = len(anchor_sl.to_markdown())
    md_ub, _json_ub = anchor_sl._item_md_and_json_upper_bounds(anchor_sl.components, anchor_sl.components[-1], 6)
    anchor_sl._pop_item(anchor_sl.components)
    md_after = len(anchor_sl.to_markdown())
    assert md_ub >= (md_before - md_after)
    assert anchor_sl.__dict__.get("_md_char_lb", 0) <= md_after
    assert anchor_sl.__dict__.get("_json_char_lb", 0) <= (
        len(orjson.dumps(anchor_sl.to_dict(), option=orjson.OPT_INDENT_2)) + 24
    )


def test_bounded_query_files_task_and_expanded_reasons_respect_tier_budgets() -> None:
    """Large file lists, long task prompts, and expanded matched_reasons stay strictly within tier budgets."""
    many_files = [f"src/services/module_{i:03d}/handler_{i:03d}.py" for i in range(60)]
    components = [
        {
            "id": f"CMP-MOD-{i}",
            "title": f"Module {i}",
            "type": "tech/component",
            "container": "CNT-APP",
            "source_path": f"src/services/module_{i:03d}/handler_{i:03d}.py",
            "file_path": f"eidos/architecture/components/mod_{i}.md",
        }
        for i in range(4)
    ]
    invariants = [
        {
            "id": inv_id(f"MOD-{i}"),
            "rule": f"Module {i} must validate request schemas deterministically.",
            "has_test_coverage": True,
        }
        for i in range(8)
    ]

    # 1. Realistic 60-file guardrails slice stays <= 1000 tokens and retains multiple invariants & components
    sl_guard = TieredContextSlice(
        tier="guardrails",
        query={"files": many_files, "component": None, "task": None},
        components=list(components),
        invariants=list(invariants),
        policies=[{"id": "POL-CORE", "title": "Core Policy", "severity": "blocking"}],
        matched_reasons={
            "CMP-MOD-0": ["Source file match on 'src/services/module_000/handler_000.py'"],
            **{f"SCR-PAGE-{i}": [f"Spec match; expanded to CMP-MOD-0, CNT-APP, CAP-X-{i}" * 3] for i in range(15)},
        },
    )
    sl_guard._enforce_token_budget({"CMP-MOD-0", "CMP-MOD-1"})
    guard_dict = sl_guard.to_dict()
    assert sl_guard.token_estimate <= 1000
    assert len(sl_guard.to_json()) // 4 <= 1000
    assert len(sl_guard.invariants) >= 4 and len(sl_guard.components) >= 2
    assert guard_dict["query"]["files_total"] == 60
    assert guard_dict["query"]["files_truncated"] == 60 - len(guard_dict["query"]["files"])
    assert "(60):" in sl_guard.to_markdown() and "more)" in sl_guard.to_markdown()

    # 2. 1000-file anchor slice stays strictly <= 300 tokens in both Markdown and JSON
    huge_files = [f"packages/svc/sub_{i:04d}/file_{i:04d}.ts" for i in range(1000)]
    sl_anchor = TieredContextSlice(
        tier="anchor",
        query={"files": huge_files, "component": None, "task": None},
        components=list(components[:2]),
        matched_reasons={
            "CMP-MOD-0": ["Source file match"],
            **{f"DOM-EXTRA-{i}": [f"Expanded domain reason {i} " * 8] for i in range(12)},
        },
    )
    sl_anchor._enforce_token_budget({"CMP-MOD-0"})
    assert sl_anchor.token_estimate <= 300
    assert len(sl_anchor.to_json()) // 4 <= 300
    assert len(sl_anchor.components) >= 1
    assert sl_anchor.to_dict()["query"]["files_total"] == 1000

    # 3. 3,500-char --task prompt stays strictly within anchor (300) and guardrails (1000) budgets
    long_task = ("Investigate distributed lock contention across sqlite wal transactions " * 60).strip()
    assert len(long_task) > 3300
    for tier, budget in (("anchor", 300), ("guardrails", 1000)):
        sl_task = TieredContextSlice(
            tier=tier,
            query={"files": [], "component": None, "task": long_task},
            components=list(components[:1]),
            invariants=list(invariants[:2]) if tier != "anchor" else [],
            policies=[{"id": "POL-CORE", "title": "Core Policy"}] if tier != "anchor" else [],
        )
        sl_task._enforce_token_budget({"CMP-MOD-0"})
        assert sl_task.token_estimate <= budget
        assert len(sl_task.to_json()) // 4 <= budget
        q_out = sl_task.to_dict()["query"]
        assert q_out["task_truncated"] is True and len(q_out["task"]) <= 200

    # 4. Small normal query keeps exact backward-compatible JSON keys (no truncation metadata)
    sl_small = TieredContextSlice(
        tier="guardrails",
        query={"files": ["src/app.py"], "component": "CMP-APP", "task": "Fix auth bug"},
        components=list(components[:1]),
    )
    sl_small._enforce_token_budget({"CMP-MOD-0"})
    assert sl_small.to_dict()["query"] == {"files": ["src/app.py"], "component": "CMP-APP", "task": "Fix auth bug"}
    assert "**Files:** `src/app.py`" in sl_small.to_markdown()

    # 5. Oversized single file path and component string are clipped cleanly (both normal and compact budgets)
    long_fp = "src/" + ("very_deep_nested_segment/" * 15) + "module.py"
    long_comp = "CMP-" + ("VERY-LONG-COMPONENT-NAME-" * 10)
    sl_long_single = TieredContextSlice(
        tier="anchor",
        query={"files": [long_fp], "component": long_comp, "task": None},
        components=list(components[:1]),
    )
    sl_long_single._enforce_token_budget({"CMP-MOD-0"})
    q_ls = sl_long_single.to_dict()["query"]
    assert q_ls["files_total"] == 1 and len(q_ls["files"][0]) <= 180 and len(q_ls["component"]) <= 80
    assert sl_long_single.token_estimate <= 300

    sl_long_tight = TieredContextSlice(
        tier="anchor",
        query={"files": [long_fp], "component": long_comp, "task": None},
        components=list(components[:1]),
    )
    sl_long_tight._enforce_token_budget({"CMP-MOD-0"}, tier_budgets={"anchor": 120})
    q_lt = sl_long_tight.to_dict()["query"]
    assert len(q_lt["files"][0]) <= 60 and len(q_lt["component"]) <= 48


def test_inactive_specs_and_invariants_filtered_in_context_promote_and_overlaps(tmp_path: Path) -> None:
    """Retired/deprecated/archived/superseded/rejected specs and invariants are excluded across context, promote, and overlaps."""
    repo = tmp_path / "repo_inactive_filter"
    eidos_dir = _bootstrap_domain_repo(repo)
    write_text(repo / "src" / "auth.py", "def verify_token(tok: str) -> bool:\n    return bool(tok)\n")
    write_text(repo / "src" / "legacy.py", "def legacy_old_fn() -> None:\n    pass\n")

    write_text(
        eidos_dir / "architecture" / "containers" / "app.md",
        "---\ntype: tech/container\nid: CNT-APP\ntitle: Active App\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/auth.py\ndomain: DOM-CORE\n"
        "decisions:\n  - id: DEC-ACTIVE-1\n    title: Active Decision\n    decision: Use strict token checks.\n"
        "    rationale: Security.\n  - id: DEC-SUPERSEDED-1\n    title: Old Decision\n"
        "    status: superseded\n    decision: Old rule.\n    rationale: Replaced.\n"
        "---\n# Active App\n",
    )
    inv_ret_cmp = inv_id("RETIRED-CMP-1")
    inv_ret_pol = inv_id("RETIRED-POL-1")
    inv_dep_pol = inv_id("DEPRECATED-POL-1")
    inv_act_pol = inv_id("ACTIVE-POL-1")

    write_text(
        eidos_dir / "architecture" / "components" / "retired_cmp.md",
        "---\ntype: tech/component\nid: CMP-RETIRED\ntitle: Retired Auth Component\nstatus: retired\n"
        "container: CNT-APP\ndomain: DOM-CORE\nsource_path: src/legacy.py\n"
        "decisions:\n  - id: DEC-RETIRED-1\n    title: Retired Auth Rule\n    decision: Legacy auth.\n    rationale: Old.\n"
        f"invariants:\n  - id: {inv_ret_cmp}\n    rule: Retired component invariant about verify_token.\n"
        "---\n# Retired Component\n",
    )
    write_text(
        eidos_dir / "policies" / "retired.md",
        "---\ntype: product/policy\nid: POL-RETIRED\ntitle: Retired Blocking Token Policy\nstatus: retired\n"
        f"category: security\nseverity: blocking\ninvariants:\n  - id: {inv_ret_pol}\n"
        "    rule: Always rotate retired session cookies every hour.\n---\n# Retired Policy\n",
    )
    write_text(
        eidos_dir / "policies" / "deprecated.md",
        "---\ntype: product/policy\nid: POL-DEPRECATED\ntitle: Deprecated Blocking Policy\nstatus: deprecated\n"
        f"category: security\nseverity: blocking\ninvariants:\n  - id: {inv_dep_pol}\n"
        "    rule: Deprecated cookie policy.\n---\n# Deprecated Policy\n",
    )
    write_text(
        eidos_dir / "policies" / "active.md",
        "---\ntype: product/policy\nid: POL-ACTIVE\ntitle: Active Advisory Policy\nstatus: active\n"
        f"category: security\nseverity: advisory\ninvariants:\n  - id: {inv_act_pol}\n"
        "    rule: Validate bearer authentication tokens strictly on every request.\n---\n# Active Policy\n",
    )

    with _open_index(repo, eidos_dir) as idx:
        idx.sync(force=True)
        conn = idx._get_connection()

        # Simulate stale index.db cache where invariant rows still have status='active' while parents are retired/deprecated
        with conn:
            conn.execute(
                "UPDATE entities SET status = 'active' WHERE id IN (?, ?, ?);",
                (inv_ret_pol, inv_dep_pol, inv_ret_cmp),
            )

        # 1. File context slice returns ONLY active policy and its invariant
        sl_file = idx.get_tiered_context_slice(files=["src/auth.py"], tier="guardrails", use_semantic=False)
        pol_ids = [p["id"] for p in sl_file.policies]
        inv_ids = [i["id"] for i in sl_file.invariants]
        assert pol_ids == ["POL-ACTIVE"]
        assert inv_act_pol in inv_ids
        assert "POL-RETIRED" not in pol_ids and "POL-DEPRECATED" not in pol_ids
        assert inv_ret_pol not in inv_ids and inv_dep_pol not in inv_ids

        # 2. File owned only by retired component returns empty components
        sl_leg = idx.get_tiered_context_slice(files=["src/legacy.py"], tier="guardrails", use_semantic=False)
        assert [c["id"] for c in sl_leg.components] == []

        # 3. Unfiltered overview excludes CMP-RETIRED and retired policies
        sl_all = idx.get_tiered_context_slice(tier="guardrails", use_semantic=False)
        assert "CMP-RETIRED" not in {c["id"] for c in sl_all.components}
        assert "POL-RETIRED" not in {p["id"] for p in sl_all.policies}

        # 4. Partial and explicit component lookup excludes retired/deprecated specs and invariants
        sl_part = idx.get_tiered_context_slice(component="POL", tier="guardrails", use_semantic=False)
        assert [p["id"] for p in sl_part.policies] == ["POL-ACTIVE"]
        assert (
            idx.get_tiered_context_slice(component="POL-RETIRED", tier="guardrails", use_semantic=False).policies == []
        )
        assert (
            idx.get_tiered_context_slice(component=inv_ret_pol, tier="guardrails", use_semantic=False).invariants == []
        )

        # 5. Task query excludes retired specs and stale-cached retired invariants
        sl_task = idx.get_tiered_context_slice(
            task="rotate retired session cookies legacy_old_fn", tier="guardrails", use_semantic=False
        )
        assert "POL-RETIRED" not in {p["id"] for p in sl_task.policies}
        assert "CMP-RETIRED" not in {c["id"] for c in sl_task.components}
        assert inv_ret_pol not in {i["id"] for i in sl_task.invariants}

        # 6. Memory promotion rejects retired/deprecated/superseded targets
        mem = add_memory(
            eidos_dir,
            title="Always validate bearer authentication tokens strictly",
            category="feedback",
            summary="Always rotate retired session cookies every hour.",
            guidance="Follow active security policy.",
            use_semantic=False,
            today=date(2026, 12, 1),
        )
        for kind, target_id in (
            ("policy", "POL-RETIRED"),
            ("policy", "POL-DEPRECATED"),
            ("invariant", inv_ret_pol),
            ("invariant", inv_ret_cmp),
            ("decision", "DEC-RETIRED-1"),
            ("decision", "DEC-SUPERSEDED-1"),
        ):
            with pytest.raises(ValueError):
                resolve_promotion_target(eidos_dir, target_id, kind=kind)
            with pytest.raises(ValueError):
                promote_memory(eidos_dir, mem["id"], to_kind=kind, spec_id=target_id)

        assert resolve_promotion_target(eidos_dir, "POL-ACTIVE", kind="policy")["id"] == "POL-ACTIVE"
        assert resolve_promotion_target(eidos_dir, inv_act_pol, kind="invariant")["id"] == inv_act_pol
        assert resolve_promotion_target(eidos_dir, "DEC-ACTIVE-1", kind="decision")["id"] == "DEC-ACTIVE-1"

        # 7. Overlap detection (both BM25 and semantic) ignores retired policy & stale-cached retired invariant
        bm25_ov = detect_memory_overlaps(
            eidos_dir,
            "Retired Blocking Token Policy",
            "Always rotate retired session cookies every hour.",
            use_semantic=False,
        )
        ov_ids = {o["id"] for o in bm25_ov["spec_overlaps"]}
        assert "POL-RETIRED" not in ov_ids and inv_ret_pol not in ov_ids

        unit_vec = pack_embedding_f32([1.0, 0.0, 0.0, 0.0])
        sync_spec_embeddings(conn, eidos_dir, force=True, encode_fn=lambda texts: [unit_vec for _ in texts])
        with conn:
            conn.execute(
                "UPDATE entities SET status = 'active' WHERE id IN (?, ?, ?);",
                (inv_ret_pol, inv_dep_pol, inv_ret_cmp),
            )
        loaded = _load_normalized_spec_embeddings(conn)
        assert loaded is not None
        loaded_ids = {row[0] for row in loaded}
        assert "POL-ACTIVE" in loaded_ids and inv_act_pol in loaded_ids
        assert not (loaded_ids & {"POL-RETIRED", "POL-DEPRECATED", inv_ret_pol, inv_dep_pol, inv_ret_cmp})

        # 8. infer_memory_entities_for_paths & resolve_promotion_target edge cases
        assert infer_memory_entities_for_paths(eidos_dir, ["src/legacy.py"]) == []
        assert infer_memory_entities_for_paths(eidos_dir, ["src/auth.py"]) == ["CNT-APP"]
        assert infer_memory_entities_for_paths(tmp_path / "nonexistent_eidos", ["src/auth.py"]) == []
        with pytest.raises(ValueError, match="cannot be empty"):
            resolve_promotion_target(eidos_dir, "   ")
        with pytest.raises(ValueError, match="not found"):
            resolve_promotion_target(tmp_path / "nonexistent_eidos", "POL-ACTIVE", kind="policy")
        with conn:
            conn.execute("UPDATE entities SET data_json = '{bad-json' WHERE id = ?;", (inv_act_pol,))
        assert resolve_promotion_target(eidos_dir, inv_act_pol, kind="invariant")["id"] == inv_act_pol


def test_context_contract_and_domain_expand_components_contracts_and_capabilities(tmp_path: Path) -> None:
    """eidos context -c CTR-* (and -f contract.md) and -c DOM-* expand bound components, contracts, capabilities, and invariants."""
    live_idx = get_architectural_index()
    sl_cli_ctr = live_idx.get_tiered_context_slice(component="CTR-EIDOS-CLI", tier="guardrails", use_semantic=False)
    cli_comp_ids = {c["id"] for c in sl_cli_ctr.components}
    assert {"CNT-EIDOS-CLI", "CMP-CLI-APP"} <= cli_comp_ids
    assert any(c["id"] == "CTR-EIDOS-CLI" for c in sl_cli_ctr.contracts)
    assert sl_cli_ctr.capabilities and sl_cli_ctr.invariants

    repo = tmp_path / "repo_ctr_dom_ctx"
    eidos_dir = _bootstrap_domain_repo(repo)
    inv_charge = inv_id("CHARGE-IDEMPOTENT")
    write_text(repo / "src" / "billing" / "charge.py", "def charge_card() -> bool:\n    return True\n")
    write_text(repo / "src" / "web" / "app.py", "def checkout() -> None:\n    pass\n")
    write_text(
        eidos_dir / "domains" / "billing" / "domain.md",
        "---\ntype: product/domain\nid: DOM-BILLING\ntitle: Billing\nstatus: active\nclassification: core\n---\n# Billing\n",
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "billing.md",
        "---\ntype: tech/container\nid: CNT-BILLING\ntitle: Billing Service\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/billing\ndomain: DOM-CORE\n"
        "contracts:\n  provides:\n    - CTR-BILLING\n---\n# Billing Service\n",
    )
    write_text(
        eidos_dir / "architecture" / "components" / "charge.md",
        "---\ntype: tech/component\nid: CMP-CHARGE\ntitle: Charge Engine\nstatus: active\n"
        "container: CNT-BILLING\ndomain: DOM-CORE\nsource_path: src/billing/charge.py\n---\n# Charge\n",
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "web.md",
        "---\ntype: tech/container\nid: CNT-WEB\ntitle: Web Frontend\nstatus: active\n"
        "container_type: web_app\nruntime: Python\nsource_path: src/web\ndomain: DOM-CORE\n"
        "contracts:\n  consumes:\n    - CTR-BILLING\n---\n# Web\n",
    )
    write_text(
        eidos_dir / "architecture" / "contracts" / "billing.md",
        "---\ntype: tech/contract\nid: CTR-BILLING\ntitle: Billing API\nstatus: active\n"
        "protocol: openapi\ncontainer: CNT-BILLING\nspecification_file: src/billing/charge.py\n---\n# Billing API\n",
    )
    write_text(
        eidos_dir / "domains" / "billing" / "capabilities" / "charge.md",
        "---\ntype: product/capability\nid: CAP-CHARGE\ntitle: Charge Card\ndomain: DOM-BILLING\nstatus: active\n"
        "technical:\n  components:\n    - CMP-CHARGE\n  contracts:\n    - CTR-BILLING\n"
        f"  invariants:\n    - id: {inv_charge}\n      rule: Charges must be idempotent.\n---\n# Charge Card\n",
    )

    with _open_index(repo, eidos_dir) as idx:
        idx.sync(force=True)

        sl_dom = idx.get_tiered_context_slice(component="DOM-BILLING", tier="guardrails", use_semantic=False)
        assert "CMP-CHARGE" in {c["id"] for c in sl_dom.components}
        assert "CTR-BILLING" in {c["id"] for c in sl_dom.contracts}
        assert "CAP-CHARGE" in {c["id"] for c in sl_dom.capabilities}
        assert inv_charge in {i["id"] for i in sl_dom.invariants}

        sl_ctr = idx.get_tiered_context_slice(component="CTR-BILLING", tier="deep", use_semantic=False)
        assert {"CNT-BILLING", "CMP-CHARGE", "CNT-WEB"} <= {c["id"] for c in sl_ctr.components}
        assert "CAP-CHARGE" in {c["id"] for c in sl_ctr.capabilities}
        assert inv_charge in {i["id"] for i in sl_ctr.invariants}

        sl_ctr_file = idx.get_tiered_context_slice(
            files=["eidos/architecture/contracts/billing.md"], tier="deep", use_semantic=False
        )
        assert {"CNT-BILLING", "CMP-CHARGE", "CNT-WEB"} <= {c["id"] for c in sl_ctr_file.components}
        assert "CAP-CHARGE" in {c["id"] for c in sl_ctr_file.capabilities}

        # Fallback to CTR-* frontmatter `container` ref even when owned_by/provides edges are absent
        conn = idx._get_connection()
        with conn:
            conn.execute("DELETE FROM edges WHERE source_id = 'CTR-BILLING' OR target_id = 'CTR-BILLING';")
        sl_ctr_fallback = idx.get_tiered_context_slice(component="CTR-BILLING", tier="guardrails", use_semantic=False)
        assert "CNT-BILLING" in {c["id"] for c in sl_ctr_fallback.components}


# ===========================================================================
# 8. Memory Sanitization, Semantic Embeddings & Hybrid RRF
# ===========================================================================


def test_memory_markdown_sanitization_generics_multiline_html_tildes_and_titles(tmp_path: Path) -> None:
    """Memory creation and sanitization pass SpecValidator on nested generics, HTML titles, multiline HTML, and tilde spans."""
    repo = tmp_path / "repo_mem_sanitize"
    eidos_dir = _bootstrap_domain_repo(repo)
    validator = SpecValidator()

    def _validate_mem_body(body: str) -> list[str]:
        doc = SpecDocument(
            file_path=eidos_dir / "memory" / "mem-test-0001.md",
            frontmatter={
                "type": "agent/memory",
                "id": "MEM-TEST-0001",
                "title": "Test",
                "category": "feedback",
                "status": "active",
                "summary": "Test summary.",
                "verified_at": "2026-12-01",
            },
            body=body,
            doc_type="agent/memory",
            doc_id="MEM-TEST-0001",
        )
        return validator.validate_document(doc, root_dir=eidos_dir)

    # 1. Angle brackets in --title + deeply nested generics in guidance validate cleanly via add_memory
    res_title = add_memory(
        eidos_dir,
        title="Use List<T> generics safely",
        guidance="Always handle Vec<Option<String>> and Map<String, Result<Vec<u8>, Error>> without panics.",
        why="Preserve `Vec<Option<String>>` inline code, <https://example.com>, <dev@example.com>, <!-- ok -->, and x < 5.",
        use_semantic=False,
        today=date(2026, 12, 1),
    )
    assert Path(repo / res_title["path"]).is_file()
    written = (repo / res_title["path"]).read_text(encoding="utf-8")
    assert r"# Memory: Use List\<T> generics safely" in written
    assert r"Vec\<Option\<String>>" in written
    assert "`Vec<Option<String>>`" in written
    assert "<https://example.com>" in written
    assert "<dev@example.com>" in written
    assert "<!-- ok -->" in written
    assert "x < 5" in written

    # 2. Multiline raw HTML, inline ~~~strike~~~, and extra headings with <T> validate cleanly and are idempotent
    samples = [
        "<div\n  class='x'>hello</div>",
        "<span data-a='1'\n  data-b='2'>hi</span>",
        "~~~strike~~~",
        "~~~deprecated~~~ stays prose.\n\nNext line.",
        "Vec<Option<String>> and Map<String, Vec<Int>>",
        r"Escaped literal backslash \\<div class='a'>x</div>",
    ]
    for sample in samples:
        san = sanitize_memory_markdown_body(sample)
        assert sanitize_memory_markdown_body(san) == san
        rendered = _render_memory_body_from_sections(
            "Title <T>",
            san,
            sanitize_memory_markdown_body("Why <U>"),
            extra_sections=[("Notes <V>", san)],
            why_heading="Why <W>",
        )
        assert _validate_mem_body(rendered) == [], f"Validation failed for {sample!r}"

    # 3. Linear-time O(N) guarantee on adversarial backslash / dotted-tag / repeated-tag / backtick-run inputs
    is_instrumented = (
        "coverage" in sys.modules or sys.gettrace() is not None or bool(os.environ.get("PYTEST_XDIST_WORKER"))
    )
    budget_s = 1.5 if is_instrumented else 0.25

    for payload in ("\\" * 20_000 + "<a!", "<" + "a." * 5_000 + "!"):
        t0 = time.perf_counter()
        out = _escape_raw_html_outside_code(payload)
        assert time.perf_counter() - t0 < budget_s
        assert out == payload

    t0 = time.perf_counter()
    rep_out = _escape_raw_html_outside_code("<a!" * 5_000)
    assert time.perf_counter() - t0 < budget_s
    assert rep_out.endswith("<a!") and rep_out.startswith(r"\<a!")

    bt_payload = "`" * 20_000 + "<a!>"
    t0 = time.perf_counter()
    bt_out = _escape_raw_html_outside_code(bt_payload)
    assert time.perf_counter() - t0 < budget_s
    assert bt_out == "`" * 20_000 + r"\<a!>"
    assert _escape_raw_html_outside_code("`` `<div>` `` and <span>") == r"`` `<div>` `` and \<span>"


def test_semantic_variant_selection_and_locked_completion_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo_sem_variant"
    eidos_dir = _bootstrap_app_repo(repo)
    write_text(eidos_dir / "eidos.yaml", "context:\n  semantic:\n    enabled: true\n    variant: fp16\n")

    model_dir = tmp_path / "harrier_model"
    write_text(model_dir / "tokenizer.json", "{}")
    for rel in (
        "onnx/model_quantized.onnx",
        "onnx/model_quantized.onnx_data",
        "onnx/model_fp16.onnx",
        "onnx/model_fp16.onnx_data",
        "onnx/model.onnx",
        "onnx/model.onnx_data",
        "onnx/model.onnx_data_1",
    ):
        p = model_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"weights")

    # 1. _detect_installed_variant honors preferred_variant with clean fallback
    assert sem_model._detect_installed_variant(model_dir) == "onnx/model_quantized.onnx"
    assert sem_model._detect_installed_variant(model_dir, preferred_variant="fp16") == "onnx/model_fp16.onnx"
    assert sem_model._detect_installed_variant(model_dir, preferred_variant="fp32") == "onnx/model.onnx"

    # 2. get_semantic_engine & get_semantic_index_status honor eidos.yaml variant and EIDOS_SEMANTIC_VARIANT
    monkeypatch.delenv("EIDOS_SEMANTIC_VARIANT", raising=False)
    sem_model._SESSION_CACHE.clear()
    try:
        eng_fp16 = sem_model.get_semantic_engine(
            eidos_dir,
            _runtime_available_fn=_semantic_runtime_available,
            _resolve_model_dir_fn=lambda _d: model_dir,
        )
        assert eng_fp16 is not None and eng_fp16.onnx_rel_path == "onnx/model_fp16.onnx"

        status_fp16 = sem_sync.get_semantic_index_status(
            None,
            eidos_dir,
            _runtime_available_fn=_semantic_runtime_available,
            _resolve_model_dir_fn=lambda _d: model_dir,
            _is_locked_fn=lambda _d: False,
            _is_complete_fn=lambda _c: False,
        )
        assert status_fp16["active_variant"] == "onnx/model_fp16.onnx"

        monkeypatch.setenv("EIDOS_SEMANTIC_VARIANT", "fp32")
        eng_fp32 = sem_model.get_semantic_engine(
            eidos_dir,
            _runtime_available_fn=_semantic_runtime_available,
            _resolve_model_dir_fn=lambda _d: model_dir,
        )
        assert eng_fp32 is not None and eng_fp32.onnx_rel_path == "onnx/model.onnx"
        status_fp32 = sem_sync.get_semantic_index_status(
            None,
            eidos_dir,
            _runtime_available_fn=_semantic_runtime_available,
            _resolve_model_dir_fn=lambda _d: model_dir,
            _is_locked_fn=lambda _d: False,
            _is_complete_fn=lambda _c: False,
        )
        assert status_fp32["active_variant"] == "onnx/model.onnx"

        # 3. sync_spec_embeddings keeps _semantic_sync_lock held across encoding and empty-to_encode orphan pruning
        with _open_index(repo, eidos_dir) as idx:
            idx.sync()
            conn = idx._get_connection()

            lock_events: list[str] = []
            lock_held = False

            @contextlib.contextmanager
            def _spy_lock(_ed: Path, *, non_blocking: bool = False):
                nonlocal lock_held
                lock_held = True
                lock_events.append("enter")
                try:
                    yield True
                finally:
                    lock_events.append("exit")
                    lock_held = False

            class _FakeEngine:
                def encode_texts(self, texts: list[str], is_query: bool = False) -> list[bytes]:
                    assert lock_held, "encode_texts was called outside _semantic_sync_lock!"
                    lock_events.append("encode")
                    return [b"\x00" * (1024 * 4) for _ in texts]

            def _get_fake_engine(_d: Path) -> Any:
                return _FakeEngine()

            monkeypatch.setattr(sem_sync, "_semantic_sync_lock", _spy_lock)

            r1 = sem_sync.sync_spec_embeddings(conn, eidos_dir, force=False, _get_engine_fn=_get_fake_engine)
            assert r1["encoded_entities"] > 0
            assert lock_events[0] == "enter" and "encode" in lock_events and lock_events[-1] == "exit"

            lock_events.clear()
            r2 = sem_sync.sync_spec_embeddings(conn, eidos_dir, force=False, _get_engine_fn=_get_fake_engine)
            assert r2["encoded_entities"] == 0
            assert lock_events == ["enter", "exit"]
    finally:
        sem_model._SESSION_CACHE.clear()


def test_stale_overlaps_fallback_and_corrupt_semantic_model_detection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stale/mismatched embeddings fall back to BM25 in overlaps; corrupt/truncated model files never report model_ready=True."""
    # Part A: Memory overlaps reject stale spec_embeddings & wrong model_id
    repo = tmp_path / "repo_stale_overlaps"
    eidos_dir = _bootstrap_domain_repo(repo)
    mem = add_memory(
        eidos_dir,
        title="Database pool timeout warning",
        category="feedback",
        summary="Database pool timeout causes transaction rollback.",
        guidance="Keep connection pool timeout above 30s.",
        use_semantic=False,
        today=date(2026, 12, 1),
    )

    with _open_index(repo, eidos_dir) as idx:
        idx.sync(force=True)
        conn = idx._get_connection()
        db_vec = pack_embedding_f32([1.0, 0.0, 0.0, 0.0])
        sync_spec_embeddings(conn, eidos_dir, force=True, encode_fn=lambda texts: [db_vec for _ in texts])
        assert _load_normalized_spec_embeddings(conn) is not None

        with conn:
            conn.execute("UPDATE spec_embeddings SET model_id = 'other/model' WHERE entity_id = ?;", (mem["id"],))
        assert _load_normalized_spec_embeddings(conn) is None
        with conn:
            conn.execute("UPDATE spec_embeddings SET model_id = ? WHERE entity_id = ?;", (HARRIER_MODEL_ID, mem["id"]))
        assert _load_normalized_spec_embeddings(conn) is not None

        update_memory(
            eidos_dir,
            mem["id"],
            title="Redis cache TTL rule",
            summary="Always set explicit Redis cache TTL.",
            guidance="Configure Redis TTL explicitly.",
            use_semantic=False,
            today=date(2026, 12, 2),
        )
        idx.sync(force=False)
        conn = idx._get_connection()
        assert _load_normalized_spec_embeddings(conn) is None

        dups, spec_ovs = _audit_overlaps_for_active_memories(
            conn,
            [{"id": mem["id"], "title": "Redis cache TTL rule", "summary": "Always set explicit Redis cache TTL."}],
            use_semantic=True,
        )
        assert dups == [] and spec_ovs == []

    # Part B: Corrupt / truncated model artifacts never report model_ready=True or state="ready"
    monkeypatch.setattr(sem_model, "is_semantic_runtime_available", _semantic_runtime_available)
    monkeypatch.setattr(sem_pkg, "is_semantic_runtime_available", _semantic_runtime_available)

    # 1. Garbage bytes without .manifest.json
    garbage_dir = tmp_path / "garbage_model"
    (garbage_dir / "onnx").mkdir(parents=True)
    (garbage_dir / "tokenizer.json").write_bytes(b"not-valid-json-garbage")
    (garbage_dir / "onnx" / "model_quantized.onnx").write_bytes(b"<html>502 Bad Gateway truncated garbage</html>")
    (garbage_dir / "onnx" / "model_quantized.onnx_data").write_bytes(b"garbage-weights")
    assert _detect_installed_variant(garbage_dir) is None
    assert sem_model._is_tokenizer_ready(garbage_dir) is False

    monkeypatch.setattr(sem_pkg, "resolve_semantic_model_dir", lambda _d: garbage_dir)
    st_garbage = get_semantic_index_status(None, eidos_dir)
    assert st_garbage["model_ready"] is False
    assert st_garbage["active_variant"] is None
    assert st_garbage["state"] == "not_provisioned"
    assert get_semantic_engine(eidos_dir) is None

    # 2. Provisioned dir with .manifest.json: truncating/tampering weights or corrupting manifest fails verification
    payloads = {
        "config.json": b'{"hidden_size": 1024}',
        "tokenizer.json": b'{"version": "1.0"}',
        "tokenizer_config.json": b'{"pad_token": "<|endoftext|>"}',
        "onnx/model_quantized.onnx": b"quant-onnx-bytes",
        "onnx/model_quantized.onnx_data": b"quant-weight-bytes-0123456789",
    }
    manifest: dict[str, tuple[int | None, str]] = {
        k: (len(v), hashlib.sha256(v).hexdigest()) for k, v in payloads.items()
    }

    class _Resp:
        def __init__(self, body: bytes) -> None:
            self._buf = io.BytesIO(body)
            self.headers = {"Content-Length": str(len(body))}

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *_: Any) -> None:
            return None

    prov_dir = tmp_path / "provisioned_model"
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda req, timeout=60: _Resp(payloads[req.full_url.split("https://mirror.test/", 1)[1]]),
    )
    sem_model.setup_semantic_model(
        eidos_dir,
        variant="quantized",
        base_url="https://mirror.test",
        expected_manifest=manifest,
        _resolve_model_dir_fn=lambda _d: prov_dir,
    )
    assert _detect_installed_variant(prov_dir) == "onnx/model_quantized.onnx"
    assert sem_model._is_tokenizer_ready(prov_dir, active_variant="onnx/model_quantized.onnx") is True

    weights_path = prov_dir / "onnx" / "model_quantized.onnx_data"
    weights_path.write_bytes(b"short")
    assert _detect_installed_variant(prov_dir) is None

    weights_path.write_bytes(b"X" * len(payloads["onnx/model_quantized.onnx_data"]))
    st_w = weights_path.stat()
    os.utime(weights_path, ns=(st_w.st_atime_ns, st_w.st_mtime_ns + 1_000_000))
    assert _detect_installed_variant(prov_dir) is None

    weights_path.write_bytes(payloads["onnx/model_quantized.onnx_data"])
    (prov_dir / ".manifest.json").write_bytes(b"{corrupt")
    assert _detect_installed_variant(prov_dir) is None
    assert sem_model._is_tokenizer_ready(prov_dir) is False
    for bad_manifest in (b"[]", b'{"config.json": {"size": 1}}', b'{"onnx/model_quantized.onnx": {"size": true}}'):
        (prov_dir / ".manifest.json").write_bytes(bad_manifest)
        assert _detect_installed_variant(prov_dir) is None
    (prov_dir / ".manifest.json").unlink()
    (prov_dir / ".manifest.json").mkdir()
    assert _detect_installed_variant(prov_dir) is None
    (prov_dir / ".manifest.json").rmdir()

    bad_tok_dir = tmp_path / "bad_tok_dir"
    (bad_tok_dir / "onnx").mkdir(parents=True)
    write_text(bad_tok_dir / "tokenizer.json", "[]")
    assert sem_model._is_tokenizer_ready(bad_tok_dir) is False

    # _is_valid_onnx_protobuf checks
    pb_dir = tmp_path / "pb_checks"
    pb_dir.mkdir()
    assert sem_model._is_valid_onnx_protobuf(pb_dir / "missing.onnx") is False
    empty_pb = pb_dir / "empty.onnx"
    empty_pb.write_bytes(b"")
    assert sem_model._is_valid_onnx_protobuf(empty_pb) is False
    no_graph_pb = pb_dir / "no_graph.onnx"
    no_graph_bytes = (
        sem_model._encode_varint((1 << 3) | 0)
        + sem_model._encode_varint(7)
        + sem_model._encode_varint((3 << 3) | 1)
        + b"\x00" * 8
        + sem_model._encode_varint((4 << 3) | 5)
        + b"\x00" * 4
    )
    no_graph_pb.write_bytes(no_graph_bytes)
    assert sem_model._is_valid_onnx_protobuf(no_graph_pb) is False
    trunc_pb = pb_dir / "trunc.onnx"
    trunc_pb.write_bytes(bytes([0x3A]) + sem_model._encode_varint(500) + b"\x00" * 10)
    assert sem_model._is_valid_onnx_protobuf(trunc_pb) is False
    with_graph_pb = pb_dir / "valid.onnx"
    with_graph_pb.write_bytes(no_graph_bytes + bytes([0x3A]) + sem_model._encode_varint(2) + b"\x00\x00")
    assert sem_model._is_valid_onnx_protobuf(with_graph_pb) is True

    # 3. Without .manifest.json, a real Harrier-sized .onnx paired with truncated .onnx_data or tokenizer is rejected
    legacy_dir = tmp_path / "legacy_harrier"
    (legacy_dir / "onnx").mkdir(parents=True)
    target_onnx_size = HARRIER_ARTIFACT_MANIFEST["onnx/model_quantized.onnx"][0]
    payload_len = target_onnx_size - 4
    varint_len = sem_model._encode_varint(payload_len)
    assert len(varint_len) == 3
    fake_harrier_onnx = bytes([0x3A]) + varint_len + (b"\x00" * payload_len)
    assert len(fake_harrier_onnx) == target_onnx_size
    (legacy_dir / "onnx" / "model_quantized.onnx").write_bytes(fake_harrier_onnx)
    (legacy_dir / "onnx" / "model_quantized.onnx_data").write_bytes(b"truncated")
    write_text(legacy_dir / "tokenizer.json", "{}")
    assert _detect_installed_variant(legacy_dir) is None
    assert sem_model._is_tokenizer_ready(legacy_dir, active_variant="onnx/model_quantized.onnx") is False

    # Part C: _load_normalized_spec_embeddings degrades gracefully on legacy schema missing embed_sha256
    legacy_conn = sqlite3.connect(":memory:")
    legacy_conn.row_factory = sqlite3.Row
    try:
        legacy_conn.executescript(
            """
            CREATE TABLE entities (id TEXT PRIMARY KEY, type TEXT, title TEXT, status TEXT, file_path TEXT, data_json TEXT);
            CREATE TABLE specs_fts (entity_id TEXT);
            CREATE TABLE spec_embeddings (entity_id TEXT PRIMARY KEY, content_sha256 TEXT, model_id TEXT, embedding BLOB);
            INSERT INTO entities VALUES ('POL-1', 'product/policy', 'P1', 'active', 'p.md', '{}');
            INSERT INTO specs_fts VALUES ('POL-1');
            """
        )
        legacy_conn.execute(
            "INSERT INTO spec_embeddings VALUES ('POL-1', 's', ?, ?);",
            (HARRIER_MODEL_ID, pack_embedding_f32([1.0, 0.0, 0.0, 0.0])),
        )
        assert _load_normalized_spec_embeddings(legacy_conn) is None
    finally:
        legacy_conn.close()


def test_rrf_accepted_rank_and_query_semantic_doc_normalization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """fuse_hybrid_rrf increments semantic_rank only on accepted unique hits, and query/sync L2-normalize stored vectors."""
    lex_inputs = [
        {"id": "LEX-1", "rank": -5.0},
        {"id": "LEX-1", "rank": -4.0},
        {"id": "HIGH-2", "rank": -3.0},
    ]
    sem_inputs = [
        {"id": "LOW-1", "semantic_score": 0.20},
        {"id": "LOW-2", "semantic_score": 0.30},
        {"id": "HIGH-1", "semantic_score": 0.95},
        {"id": "HIGH-1", "semantic_score": 0.96},
        {"id": "HIGH-2", "semantic_score": 0.80},
    ]
    fused_sem_only = fuse_hybrid_rrf([], sem_inputs, tau_min=0.50, k0=20, w_sem=0.50)
    assert [r["id"] for r in fused_sem_only] == ["HIGH-1", "HIGH-2"]
    assert fused_sem_only[0]["semantic_rank"] == 1
    assert fused_sem_only[0]["semantic_score"] == 0.96
    assert fused_sem_only[0]["rrf_score"] == round(0.50 / 21, 6)
    assert fused_sem_only[1]["semantic_rank"] == 2
    assert fused_sem_only[1]["rrf_score"] == round(0.50 / 22, 6)

    fused_both = fuse_hybrid_rrf(lex_inputs, sem_inputs, tau_min=0.50, k0=20, w_lex=1.0, w_sem=0.50)
    by_id_both = {r["id"]: r for r in fused_both}
    assert by_id_both["HIGH-2"]["lexical_rank"] == 2
    assert by_id_both["HIGH-2"]["semantic_rank"] == 2
    assert fuse_hybrid_rrf([], sem_inputs, limit=0) == []
    assert fuse_hybrid_rrf([], sem_inputs, limit=-1) == []

    # 2. Unnormalized, zero-norm, and NaN stored document vectors yield safe cosine scores in NumPy & stdlib paths
    with _memory_index_conn() as conn:
        with conn:
            conn.executemany(
                "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) "
                "VALUES (?, 'tech/component', ?, 'active', 'DOM-CORE', 'eidos/a.md', '{}');",
                [("CMP-BIG", "Big Vec"), ("CMP-ZERO", "Zero Vec"), ("CMP-NAN", "NaN Vec")],
            )
            conn.executemany(
                "INSERT INTO spec_embeddings (entity_id, content_sha256, model_id, embedding) VALUES (?, ?, ?, ?);",
                [
                    ("CMP-BIG", "s1", HARRIER_MODEL_ID, struct.pack("<4f", 7.0, 0.0, 0.0, 0.0)),
                    ("CMP-ZERO", "s2", HARRIER_MODEL_ID, struct.pack("<4f", 0.0, 0.0, 0.0, 0.0)),
                    ("CMP-NAN", "s3", HARRIER_MODEL_ID, struct.pack("<4f", float("nan"), 0.0, 0.0, 0.0)),
                ],
            )
        q_blob = pack_embedding_f32([1.0, 0.0, 0.0, 0.0])

        hits_np = query_semantic_embeddings(conn, q_blob, limit=5, tau_min=0.5)
        assert len(hits_np) == 1 and hits_np[0]["id"] == "CMP-BIG"
        assert -1.0 <= hits_np[0]["semantic_score"] <= 1.0 and hits_np[0]["semantic_score"] == 1.0
        assert query_semantic_embeddings(conn, q_blob, limit=0) == []

        orig_find_spec = importlib.util.find_spec
        monkeypatch.setattr(
            importlib.util,
            "find_spec",
            lambda name, *a, **k: None if name == "numpy" else orig_find_spec(name, *a, **k),
        )
        hits_py = query_semantic_embeddings(conn, q_blob, limit=5, tau_min=0.5, active_only=True)
        assert len(hits_py) == 1 and hits_py[0]["id"] == "CMP-BIG" and hits_py[0]["semantic_score"] == 1.0

    # 3. sync_spec_embeddings normalizes unnormalized vectors returned by custom encode_fn before persisting
    repo = tmp_path / "repo_sem_norm"
    eidos_dir = _bootstrap_domain_repo(repo)
    with _open_index(repo, eidos_dir) as idx:
        idx.sync(force=True)
        sconn = idx._get_connection()
        raw_unnorm = struct.pack("<4f", 3.0, 4.0, 0.0, 0.0)
        sync_spec_embeddings(sconn, eidos_dir, force=True, encode_fn=lambda texts: [raw_unnorm for _ in texts])
        row = sconn.execute("SELECT embedding FROM spec_embeddings LIMIT 1;").fetchone()
        assert row is not None
        vals = unpack_embedding_f32(bytes(row["embedding"]))
        assert abs((sum(v * v for v in vals) ** 0.5) - 1.0) < 1e-5
