"""Regression tests for Bug Hunt v4.1 Section 4 (Knowledge Graph, Sync, Context & Hotspots) + Bug 2.1 cache bump."""

from __future__ import annotations

import contextlib
import subprocess
import threading
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from eidos.core.index.context.globs import _expand_context_file_pattern
from eidos.core.index.context.memories import evaluate_memory_freshness
from eidos.core.index.graph.fts_query import find_symbol_in_db
from eidos.core.index.graph.graph_index import ArchitecturalIndex, _resolve_index_paths
from eidos.core.index.graph.hotspots import compute_architectural_hotspots
from eidos.core.index.graph.storage import (
    _TEST_BINDING_CACHE_VERSION,
    _advisory_db_lock,
    _db_lock_path,
    _get_process_db_lock,
    _is_schema_current,
    open_cache_connection,
)
from eidos.core.index.graph.traversal import (
    _extract_symbol_query_targets,
    compute_governance_health,
    execute_incoming_references,
    execute_k_hop_traversal,
    query_spec_catalog_in_db,
    resolve_blast_radius_targets,
    resolve_symbol_or_path_in_db,
)
from eidos.core.index.sync.code_graph import restore_code_mappings


def _write_file(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _init_minimal_spec_dir(spec_dir: Path, title: str = "Demo App") -> None:
    _write_file(
        spec_dir / "system.adoc",
        f"---\ntype: product/system\nid: SYS-DEMO\ntitle: {title}\nstatus: active\n---\n= {title}\n",
    )


def _init_git_repo(repo: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True)


def _git_commit_all(repo: Path, msg: str) -> str:
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", msg], cwd=repo, check=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()


# ---------------------------------------------------------------------------
# Bug 2.1 cache bump: _TEST_BINDING_CACHE_VERSION == "3"
# ---------------------------------------------------------------------------


def test_bug_2_1_test_binding_cache_version_bump_invalidates_v2(tmp_path: Path) -> None:
    assert int(_TEST_BINDING_CACHE_VERSION) >= 3
    db_path = tmp_path / ".cache" / "index.db"

    with contextlib.closing(open_cache_connection(db_path)) as conn:
        ver = conn.execute("SELECT value FROM metadata WHERE key = 'test_binding_cache_ver';").fetchone()
        assert ver is not None and ver[0] == _TEST_BINDING_CACHE_VERSION

        # Simulate a pre-existing v2 database containing stale unfiltered TS test_binding_cache rows
        conn.execute(
            "INSERT INTO test_binding_cache (file_path, mtime_ns, sha256, functions_json, file_tokens_json) "
            "VALUES ('tests/auth.test.ts', 12345, 'deadbeef', '{}', '[\"INV-SKIPPED-001\"]');"  # eidos:fixture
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
        tbc_count = conn2.execute("SELECT COUNT(*) FROM test_binding_cache;").fetchone()[0]
        assert tbc_count == 0
        idx_row = conn2.execute(
            "SELECT mtime, sha256 FROM indexed_files WHERE rel_path = 'tests/auth.test.ts';"
        ).fetchone()
        assert idx_row is not None
        assert idx_row["mtime"] == -1.0
        assert idx_row["sha256"] == ""


# ---------------------------------------------------------------------------
# Bug 4.1: Explicit test_binding files inside a package_path stay code/test
# ---------------------------------------------------------------------------


def test_bug_4_1_explicit_test_binding_in_package_path_not_clobbered(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    ed = repo / "eidos"
    _init_minimal_spec_dir(ed)
    _write_file(
        ed / "architecture" / "containers" / "core.adoc",
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/core\n---\n= Core\n",
    )
    _write_file(
        ed / "architecture" / "containers" / "billing.adoc",
        "---\ntype: tech/container\nid: CNT-BILLING\ntitle: Billing\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/billing\n---\n= Billing\n",
    )
    cap_path = _write_file(
        ed / "capabilities" / "auth.adoc",
        "---\ntype: product/capability\nid: CAP-AUTH\ntitle: Auth\nstatus: active\n"
        "technical:\n"
        "  containers: [CNT-CORE]\n"
        "  invariants:\n"
        "    - id: INV-AUTH-VERIFY\n"  # eidos:fixture
        "      rule: Auth verification passes\n"
        "      test_binding: src/core/verify_auth.py::check_auth\n"
        "---\n= Auth\n",
    )
    _write_file(repo / "src" / "core" / "service.py", "def run_core() -> int:\n    return 1\n")
    _write_file(repo / "src" / "billing" / "ledger.py", "def record_entry() -> int:\n    return 42\n")
    _write_file(
        repo / "src" / "core" / "verify_auth.py",
        "from src.billing.ledger import record_entry\n\n"
        "def check_auth():\n"
        "    # INV-AUTH-VERIFY\n"  # eidos:fixture
        "    assert record_entry() == 42\n",
    )

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    try:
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

        # Also test incremental promotion from code/source -> code/test when test_binding is added later
        _write_file(
            cap_path,
            "---\ntype: product/capability\nid: CAP-AUTH\ntitle: Auth\nstatus: active\n"
            "technical:\n"
            "  containers: [CNT-CORE]\n"
            "---\n= Auth\n",
        )
        idx.sync()
        assert (
            conn.execute("SELECT doc_type FROM indexed_files WHERE rel_path = 'src/core/verify_auth.py';").fetchone()[
                "doc_type"
            ]
            == "code/source"
        )
        assert "check_auth" in conn.execute("SELECT symbols FROM specs_fts WHERE entity_id = 'CNT-CORE';").fetchone()[0]

        _write_file(
            cap_path,
            "---\ntype: product/capability\nid: CAP-AUTH\ntitle: Auth\nstatus: active\n"
            "technical:\n"
            "  containers: [CNT-CORE]\n"
            "  invariants:\n"
            "    - id: INV-AUTH-VERIFY\n"  # eidos:fixture
            "      rule: Auth verification passes\n"
            "      test_binding: src/core/verify_auth.py::check_auth\n"
            "---\n= Auth\n",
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
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Bug 4.2: Brace-glob directory source_path expansion
# ---------------------------------------------------------------------------


def test_bug_4_2_brace_glob_directory_source_path_resolution_health_and_restore(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    ed = repo / "eidos"
    _init_minimal_spec_dir(ed)
    _write_file(
        ed / "architecture" / "containers" / "core.adoc",
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/{api,worker}\n---\n= Core\n",
    )
    _write_file(repo / "src" / "api" / "app.py", "def handle_req() -> int:\n    return 200\n")
    _write_file(repo / "src" / "worker" / "job.py", "def run_job() -> int:\n    return 1\n")

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        # 1. resolve_symbol_or_path_in_db resolves both planned and existing files inside brace-glob dirs
        api_hits = resolve_symbol_or_path_in_db(conn, "src/api/new_file.py")
        assert [h["entity_id"] for h in api_hits] == ["CNT-CORE"]
        worker_hits = resolve_symbol_or_path_in_db(conn, "src/worker/next_job.py")
        assert [h["entity_id"] for h in worker_hits] == ["CNT-CORE"]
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
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Bug 4.3: Literal Next.js / SvelteKit [id] route paths in context & memories
# ---------------------------------------------------------------------------


def test_bug_4_3_literal_bracket_route_paths_context_globs_and_memories(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    ed = repo / "eidos"
    _init_minimal_spec_dir(ed)
    _write_file(
        ed / "architecture" / "containers" / "web.adoc",
        "---\ntype: tech/container\nid: CNT-WEB\ntitle: Web App\nstatus: active\n"
        "container_type: spa\nruntime: TypeScript\nsource_path: src/pages\n---\n= Web App\n",
    )
    _write_file(
        ed / "architecture" / "components" / "page.adoc",
        "---\ntype: tech/component\nid: CMP-PAGE\ntitle: Dynamic Page\nstatus: active\n"
        "container: CNT-WEB\nsource_path: src/pages/[id]/**\n---\n= Dynamic Page\n",
    )
    page_file = _write_file(
        repo / "src" / "pages" / "[id]" / "page.tsx",
        "export function DynamicPage() { return 1; }\n",
    )
    _write_file(
        repo / "src" / "pages" / "[id]" / "layout.tsx",
        "export function DynamicLayout() { return 2; }\n",
    )
    _write_file(
        repo / "src" / "pages" / "a" / "charclass.tsx",
        "export function CharClassPage() { return 3; }\n",
    )

    _init_git_repo(repo)
    base_sha = _git_commit_all(repo, "initial")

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
    _write_file(
        ed / "memory" / "mem-next-id.adoc",
        f"---\ntype: agent/memory\nid: MEM-NEXT-ID\ntitle: Dynamic route cache key rule\n"
        f"status: active\ncategory: gotcha\nverified_at: '2026-01-10'\nverified_commit: {base_sha}\n"
        f"targets:\n  paths:\n    - 'src/pages/[id]/page.tsx'\n---\n"
        f"== Guidance\nAlways revalidate dynamic route params.\n",
    )
    _write_file(
        ed / "memory" / "mem-next-glob.adoc",
        f"---\ntype: agent/memory\nid: MEM-NEXT-GLOB\ntitle: Dynamic route folder rule\n"
        f"status: active\ncategory: gotcha\nverified_at: '2026-01-10'\nverified_commit: {base_sha}\n"
        f"targets:\n  paths:\n    - 'src/pages/[id]/*.tsx'\n---\n"
        f"== Guidance\nKeep dynamic layouts lightweight.\n",
    )

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        # 1. Exact literal [id] file resolves component and attaches both memories
        sl_exact = idx.get_tiered_context_slice(files=["src/pages/[id]/page.tsx"], tier="deep")
        comp_ids = {c["id"] for c in sl_exact.components}
        assert {"CMP-PAGE", "CNT-WEB"} <= comp_ids
        mem_ids = {m["id"]: m["freshness"] for m in sl_exact.memories}
        assert mem_ids.get("MEM-NEXT-ID") == "fresh"
        assert mem_ids.get("MEM-NEXT-GLOB") == "fresh"

        # 2. Glob inside literal [id] dir expands both files and resolves component
        expanded = _expand_context_file_pattern(repo, conn, "src/pages/[id]/*.tsx")
        assert expanded == ["src/pages/[id]/layout.tsx", "src/pages/[id]/page.tsx"]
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
        assert st_miss == "stale"
        assert "missing target path(s)" in reason_miss

        page_file.write_text("export function DynamicPage() { return 99; }\n", encoding="utf-8")
        _git_commit_all(repo, "touch dynamic page")

        st_lit, reason_lit = evaluate_memory_freshness(
            repo, mem_exact_fm, catalog_ids, today=date(2026, 1, 15), commit_drift_threshold=1
        )
        assert st_lit == "stale"
        assert "1 commits modified" in reason_lit

        st_glb, reason_glb = evaluate_memory_freshness(
            repo, mem_glob_fm, catalog_ids, today=date(2026, 1, 15), commit_drift_threshold=1
        )
        assert st_glb == "stale"
        assert "1 commits modified" in reason_glb
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Bug 4.4: Relative .adoc container and domain references in context.py
# ---------------------------------------------------------------------------


def test_bug_4_4_relative_adoc_container_and_domain_refs_in_context(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    ed = repo / "eidos"
    _init_minimal_spec_dir(ed)
    _write_file(
        ed / "domains" / "dom-billing.adoc",
        "---\ntype: product/domain\nid: DOM-BILLING\ntitle: Billing Domain\nstatus: active\n---\n= Billing\n",
    )
    _write_file(
        ed / "architecture" / "containers" / "cnt-api.adoc",
        "---\ntype: tech/container\nid: CNT-API\ntitle: API Service\nstatus: active\n"
        "container_type: service\nruntime: Python\n"
        "domain: ../../domains/dom-billing.adoc\n"
        "source_path: src/api\n---\n= API\n",
    )
    _write_file(
        ed / "architecture" / "components" / "cmp-handler.adoc",
        "---\ntype: tech/component\nid: CMP-HANDLER\ntitle: Billing Handler\nstatus: active\n"
        "container: ../containers/cnt-api.adoc\n"
        "source_path: src/api/handler.py\n"
        "invariants:\n"
        "  - id: INV-HANDLER-SAFE\n"  # eidos:fixture
        "    rule: Handler validates amounts\n"
        "---\n= Handler\n",
    )
    _write_file(
        ed / "capabilities" / "cap-invoicing.adoc",
        "---\ntype: product/capability\nid: CAP-INVOICING\ntitle: Invoicing\nstatus: active\n"
        "domain: ../domains/dom-billing.adoc\n---\n= Invoicing\n",
    )
    _write_file(
        ed / "design" / "systems" / "core" / "system.adoc",
        "---\ntype: design/system\nid: DS-CORE\ntitle: Core Design\nstatus: active\n---\n= DS\n",
    )
    _write_file(
        ed / "design" / "clients" / "web" / "client.adoc",
        "---\ntype: design/client\nid: CLT-WEB\ntitle: Web Client\nstatus: active\n"
        "container: ../../../architecture/containers/cnt-api.adoc\n"
        "design_system: ../../systems/core/system.adoc\n---\n= Web\n",
    )
    _write_file(repo / "src" / "api" / "handler.py", "def handle_invoice() -> bool:\n    return True\n")

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    try:
        idx.sync(force=True)
        sl = idx.get_tiered_context_slice(component="CMP-HANDLER", tier="deep")
        comp_map = {c["id"]: c for c in sl.components}
        assert "CMP-HANDLER" in comp_map
        assert "CNT-API" in comp_map

        cmp_entry = comp_map["CMP-HANDLER"]
        cnt_entry = comp_map["CNT-API"]
        assert cmp_entry["container"] == "CNT-API"
        assert cmp_entry["domain"] == "DOM-BILLING"
        assert cmp_entry["domain_path"] == "eidos/domains/dom-billing.adoc"
        assert cnt_entry["domain"] == "DOM-BILLING"
        assert cnt_entry["domain_path"] == "eidos/domains/dom-billing.adoc"

        design_ids = {d["id"] for d in cmp_entry.get("design") or []}
        assert {"CLT-WEB", "DS-CORE"} <= design_ids
        assert "CAP-INVOICING" in {c["id"] for c in sl.capabilities}

        # Also check invariant query expansion resolves relative container_id
        sl_inv = idx.get_tiered_context_slice(component="INV-HANDLER-SAFE", tier="deep")  # eidos:fixture
        inv_comp_ids = {c["id"] for c in sl_inv.components}
        assert {"CMP-HANDLER", "CNT-API"} <= inv_comp_ids
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Bug 4.5: UIC-* invariant owner resolution in context.py
# ---------------------------------------------------------------------------


def test_bug_4_5_uic_invariant_expands_to_owning_ui_component_and_container(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    ed = repo / "eidos"
    _init_minimal_spec_dir(ed)
    _write_file(
        ed / "architecture" / "containers" / "web.adoc",
        "---\ntype: tech/container\nid: CNT-WEB\ntitle: Web Frontend\nstatus: active\n"
        "container_type: spa\nruntime: React\nsource_path: src/web\n---\n= Web\n",
    )
    _write_file(
        ed / "design" / "systems" / "core" / "system.adoc",
        "---\ntype: design/system\nid: DS-CORE\ntitle: Core Design\nstatus: active\n---\n= DS\n",
    )
    _write_file(
        ed / "design" / "clients" / "web" / "client.adoc",
        "---\ntype: design/client\nid: CLT-WEB\ntitle: Web Client\nstatus: active\n"
        "container: CNT-WEB\ndesign_system: DS-CORE\n---\n= Client\n",
    )
    _write_file(
        ed / "design" / "systems" / "core" / "components" / "button.adoc",
        "---\ntype: design/ui-component\nid: UIC-BUTTON\ntitle: Button\nstatus: active\n"
        "design_system: DS-CORE\n"
        "invariants:\n"
        "  - id: INV-UIC-ARIA\n"  # eidos:fixture
        "    rule: Button renders accessible aria-label\n"
        "---\n= Button\n",
    )

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    try:
        idx.sync(force=True)
        sl_uic = idx.get_tiered_context_slice(component="UIC-BUTTON", tier="deep")
        sl_inv = idx.get_tiered_context_slice(component="INV-UIC-ARIA", tier="deep")  # eidos:fixture
        assert [c["id"] for c in sl_uic.components] == ["CNT-WEB"]
        assert [c["id"] for c in sl_inv.components] == ["CNT-WEB"]
        assert "INV-UIC-ARIA" in {i["id"] for i in sl_inv.invariants}  # eidos:fixture
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Bug 4.6: Planned-file glob fallback with source_path: <dir>/**
# ---------------------------------------------------------------------------


def test_bug_4_6_planned_glob_fallback_supports_trailing_double_star(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    ed = repo / "eidos"
    _init_minimal_spec_dir(ed)
    _write_file(
        ed / "architecture" / "containers" / "platform.adoc",
        "---\ntype: tech/container\nid: CNT-PLATFORM\ntitle: Platform\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: services\n---\n= Platform\n",
    )
    _write_file(
        ed / "architecture" / "components" / "billing.adoc",
        "---\ntype: tech/component\nid: CMP-BILLING\ntitle: Billing\nstatus: active\n"
        "container: CNT-PLATFORM\nsource_path: services/billing/**\n---\n= Billing\n",
    )
    _write_file(
        ed / "architecture" / "components" / "payments.adoc",
        "---\ntype: tech/component\nid: CMP-PAYMENTS\ntitle: Payments\nstatus: active\n"
        "container: CNT-PLATFORM\nsource_path: services/{pay,refund}/**\n---\n= Payments\n",
    )

    # Note: services/ directory intentionally does NOT exist on disk yet!
    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    try:
        idx.sync(force=True)
        for query_pat in ("services/billing/*.py", "services/billing/**/*.py", "services/billing/**"):
            sl = idx.get_tiered_context_slice(files=[query_pat], tier="guardrails")
            assert "CMP-BILLING" in {c["id"] for c in sl.components}, f"Failed for {query_pat}"

        sl_brace = idx.get_tiered_context_slice(files=["services/pay/*.py"], tier="guardrails")
        assert "CMP-PAYMENTS" in {c["id"] for c in sl_brace.components}

        sl_other = idx.get_tiered_context_slice(files=["services/unrelated/*.py"], tier="guardrails")
        assert "CMP-BILLING" not in {c["id"] for c in sl_other.components}
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Bug 4.7: Qualified method queries matching _FILE_QUERY_EXTS (Response.json, Worker.go)
# ---------------------------------------------------------------------------


def test_bug_4_7_qualified_method_matching_file_extension_resolves_symbol(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    ed = repo / "eidos"
    _init_minimal_spec_dir(ed)
    _write_file(
        ed / "architecture" / "containers" / "app.adoc",
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src\n---\n= App\n",
    )
    _write_file(
        ed / "architecture" / "components" / "http.adoc",
        "---\ntype: tech/component\nid: CMP-HTTP\ntitle: HTTP\nstatus: active\n"
        "container: CNT-APP\nsource_path: src/http/client.py\n---\n= HTTP\n",
    )
    _write_file(
        ed / "architecture" / "components" / "caller.adoc",
        "---\ntype: tech/component\nid: CMP-CALLER\ntitle: Caller\nstatus: active\n"
        "container: CNT-APP\nsource_path: src/caller/use_http.py\n---\n= Caller\n",
    )
    _write_file(
        ed / "architecture" / "components" / "other.adoc",
        "---\ntype: tech/component\nid: CMP-OTHER\ntitle: Other\nstatus: active\n"
        "container: CNT-APP\nsource_path: src/other/util.py\n---\n= Other\n",
    )
    _write_file(
        ed / "architecture" / "components" / "cfg.adoc",
        "---\ntype: tech/component\nid: CMP-CFG\ntitle: Config\nstatus: active\n"
        "container: CNT-APP\nsource_path:\n  - '**/*.json'\n---\n= Config\n",
    )
    _write_file(
        repo / "src" / "http" / "client.py",
        "class Response:\n"
        "    def json(self) -> dict:\n"
        "        return {}\n\n"
        "class Worker:\n"
        "    def go(self) -> None:\n"
        "        pass\n",
    )
    _write_file(
        repo / "src" / "caller" / "use_http.py",
        "from src.http.client import Response\n\ndef fetch() -> dict:\n    r = Response()\n    return r.json()\n",
    )
    _write_file(repo / "src" / "other" / "util.py", "class Other:\n    def json(self) -> str:\n        return '{}'\n")
    _write_file(repo / "src" / "cfg" / "settings.json", '{"ok": true}\n')

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        # Exact qualified method lookup beats wildcard *.json and does not leak CMP-OTHER
        resp_hits = resolve_symbol_or_path_in_db(conn, "Response.json")
        assert [h["entity_id"] for h in resp_hits] == ["CMP-HTTP"]

        worker_hits = resolve_symbol_or_path_in_db(conn, "Worker.go")
        assert [h["entity_id"] for h in worker_hits] == ["CMP-HTTP"]

        # _extract_symbol_query_targets recognizes Response.json so blast-radius projects symbol callers
        bare, qual = _extract_symbol_query_targets(conn, ["Response.json"])
        assert bare == set()
        assert qual == [("Response.json", "Response", "json")]

        blast = execute_k_hop_traversal(conn, "Response.json", max_depth=1)
        by_id = {n["id"]: n for n in blast}
        assert "CMP-HTTP" in by_id and by_id["CMP-HTTP"]["depth"] == 0
        assert "CMP-CALLER" in by_id and by_id["CMP-CALLER"]["depth"] == 1
        assert "CMP-OTHER" not in by_id

        # Explicit file paths with / still resolve strictly as file queries
        cfg_hits = resolve_symbol_or_path_in_db(conn, "src/cfg/settings.json")
        assert "CMP-CFG" in {h["entity_id"] for h in cfg_hits}
        assert _extract_symbol_query_targets(conn, ["src/cfg/settings.json"]) == (set(), [])

        # Missing filename matching an extension (e.g. 'missing.go') must NOT false-positive on bare method 'go'
        assert resolve_symbol_or_path_in_db(conn, "missing.go") == []
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Bug 4.8: Rust/C++ Parent::method & Python Parent.method exact isolation
# ---------------------------------------------------------------------------


def test_bug_4_8_rust_cpp_double_colon_and_python_dot_qualified_isolation(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    ed = repo / "eidos"
    _init_minimal_spec_dir(ed)
    _write_file(
        ed / "architecture" / "containers" / "svc.adoc",
        "---\ntype: tech/container\nid: CNT-SVC\ntitle: Service\nstatus: active\n"
        "container_type: service\nruntime: Polyglot\nsource_path: src\n---\n= Svc\n",
    )
    for cid, sp in (
        ("CMP-RS-ORDER", "src/order.rs"),
        ("CMP-RS-USER", "src/user.rs"),
        ("CMP-CPP-ENGINE", "src/engine.cpp"),
        ("CMP-CPP-WORKER", "src/worker.cpp"),
        ("CMP-PY-ORDER", "src/py_order.py"),
        ("CMP-PY-USER", "src/py_user.py"),
    ):
        _write_file(
            ed / "architecture" / "components" / f"{cid.lower()}.adoc",
            f"---\ntype: tech/component\nid: {cid}\ntitle: {cid}\nstatus: active\n"
            f"container: CNT-SVC\nsource_path: {sp}\n---\n= {cid}\n",
        )

    _write_file(
        repo / "src" / "order.rs", "pub struct OrderService;\nimpl OrderService {\n    pub fn create(&self) {}\n}\n"
    )
    _write_file(
        repo / "src" / "user.rs", "pub struct UserService;\nimpl UserService {\n    pub fn create(&self) {}\n}\n"
    )
    _write_file(repo / "src" / "engine.cpp", "class Engine {\npublic:\n    void start() {}\n};\n")
    _write_file(repo / "src" / "worker.cpp", "class Worker {\npublic:\n    void start() {}\n};\n")
    _write_file(repo / "src" / "py_order.py", "class PyOrder:\n    def execute(self) -> None:\n        pass\n")
    _write_file(repo / "src" / "py_user.py", "class PyUser:\n    def execute(self) -> None:\n        pass\n")

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        # Rust: find_symbol, resolve_symbol_or_path, blast_radius isolate CMP-RS-ORDER
        rs_sym = find_symbol_in_db(conn, "OrderService::create")
        assert len(rs_sym) == 1
        assert rs_sym[0]["entity_id"] == "CMP-RS-ORDER"
        assert rs_sym[0]["symbol"] == "OrderService::create"
        assert rs_sym[0]["location"] is not None and rs_sym[0]["location"]["file"] == "src/order.rs"

        # Alternate dot separator also finds Rust symbol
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
        py_res = resolve_symbol_or_path_in_db(conn, "PyOrder.execute")
        assert [h["entity_id"] for h in py_res] == ["CMP-PY-ORDER"]
        assert resolve_blast_radius_targets(conn, "PyOrder.execute") == ["CMP-PY-ORDER"]
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Bug 4.9: find_symbol_in_db preserves same-line sibling symbols & deduplicates qualified dupes
# ---------------------------------------------------------------------------


def test_bug_4_9_find_symbol_preserves_same_line_siblings_and_dedupes_qualified(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    ed = repo / "eidos"
    _init_minimal_spec_dir(ed)
    _write_file(
        ed / "architecture" / "containers" / "cfg.adoc",
        "---\ntype: tech/container\nid: CNT-CFG\ntitle: Config\nstatus: active\n"
        "container_type: library\nruntime: Polyglot\nsource_path: src\n---\n= Config\n",
    )
    _write_file(
        repo / "src" / "timeouts.py",
        "TIMEOUT_READ, TIMEOUT_WRITE = 10, 30\n\nclass Foo:\n    def unique_method(self) -> int:\n        return 1\n",
    )
    _write_file(
        repo / "src" / "limits.ts",
        "export const ALPHA_LIMIT = 1, BETA_LIMIT = 2;\n",
    )

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        timeout_hits = find_symbol_in_db(conn, "TIMEOUT_")
        assert {h["symbol"] for h in timeout_hits} == {"TIMEOUT_READ", "TIMEOUT_WRITE"}

        limit_hits = find_symbol_in_db(conn, "_LIMIT")
        assert {h["symbol"] for h in limit_hits} == {"ALPHA_LIMIT", "BETA_LIMIT"}

        # bar and Foo.bar at the exact same line still deduplicate to 1 hit
        method_hits = find_symbol_in_db(conn, "unique_method")
        assert len(method_hits) == 1
        assert method_hits[0]["location"] is not None
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Bug 4.10: :memory: DB path never writes file to disk & relative eidos_dir resolves against repo_root
# ---------------------------------------------------------------------------


def test_bug_4_10_memory_db_and_relative_eidos_dir_resolution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cwd_dir = tmp_path / "other_cwd"
    cwd_dir.mkdir()
    proj_dir = tmp_path / "proj"
    specs_dir = proj_dir / "specs"
    _init_minimal_spec_dir(specs_dir, title="Proj")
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

    idx = ArchitecturalIndex(db_path=Path(":memory:"), repo_root=proj_dir, eidos_dir=Path("specs"))
    try:
        idx.sync(force=True)
        assert idx.eidos_dir == specs_dir.resolve()
        assert idx.db_path == Path(":memory:")
        assert not (cwd_dir / ":memory:").exists()
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Bug 4.11: Incremental specs_fts stays in sync on contract specification_file transfers
# ---------------------------------------------------------------------------


def test_bug_4_11_incremental_specs_fts_updates_on_contract_ownership_transfer(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    ed = repo / "eidos"
    _init_minimal_spec_dir(ed)
    _write_file(
        ed / "architecture" / "containers" / "api.adoc",
        "---\ntype: tech/container\nid: CNT-API\ntitle: API\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/api\n---\n= API\n",
    )
    _write_file(
        repo / "src" / "api" / "protocols.py",
        "class PaymentGateway:\n    def execute_charge(self) -> bool:\n        return True\n",
    )

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        cnt_syms_initial = conn.execute("SELECT symbols FROM specs_fts WHERE entity_id = 'CNT-API';").fetchone()[0]
        assert "PaymentGateway" in cnt_syms_initial

        # Incrementally add tech/contract taking ownership of src/api/protocols.py
        ctr_path = _write_file(
            ed / "architecture" / "contracts" / "ctr-api.adoc",
            "---\ntype: tech/contract\nid: CTR-API\ntitle: Gateway Contract\nstatus: active\n"
            "container: CNT-API\nprotocol: internal_python\n"
            "specification_file: src/api/protocols.py\n---\n= Gateway Contract\n",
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
        _write_file(
            ctr_path,
            "---\ntype: tech/contract\nid: CTR-API\ntitle: Gateway Contract\nstatus: active\n"
            "container: CNT-API\nprotocol: internal_python\n---\n= Gateway Contract\n",
        )
        idx.sync()
        cnt_syms_back = conn.execute("SELECT symbols FROM specs_fts WHERE entity_id = 'CNT-API';").fetchone()[0]
        ctr_syms_back = conn.execute("SELECT symbols FROM specs_fts WHERE entity_id = 'CTR-API';").fetchone()[0]
        assert "PaymentGateway" in cnt_syms_back
        assert "PaymentGateway" not in ctr_syms_back
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Bug 4.12: Non-eidos/ spec_dir paths in execute_incoming_references & query_spec_catalog_in_db
# ---------------------------------------------------------------------------


def test_bug_4_12_non_eidos_spec_dir_incoming_refs_and_catalog(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    specs = repo / "specs"
    _init_minimal_spec_dir(specs)
    _write_file(
        specs / "architecture" / "containers" / "cnt-core.adoc",
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src\n---\n= Core\n",
    )
    comp_file = _write_file(
        specs / "architecture" / "components" / "spec.adoc",
        "---\ntype: tech/component\nid: CMP-SPEC\ntitle: Spec Component\nstatus: active\n"
        "container: CNT-CORE\nsource_path: src/spec.py\n---\n= Spec\n",
    )
    _write_file(
        specs / "capabilities" / "cap-main.adoc",
        "---\ntype: product/capability\nid: CAP-MAIN\ntitle: Main Cap\nstatus: active\n"
        "technical:\n  components: [CMP-SPEC]\n---\n= Main Cap\n",
    )

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=specs)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        # Spec-relative path without 'specs/' prefix resolves incoming refs
        refs_rel = execute_incoming_references(conn, "architecture/components/spec.adoc")
        assert {"CNT-CORE", "CAP-MAIN"} <= {r["source_id"] for r in refs_rel}

        # Repo-relative path with 'specs/' prefix also resolves
        refs_full = execute_incoming_references(conn, "specs/architecture/components/spec.adoc")
        assert {"CNT-CORE", "CAP-MAIN"} <= {r["source_id"] for r in refs_full}

        # query_spec_catalog_in_db with repo_root=None must NOT double 'specs/specs/...'
        specs_by_id, _ = query_spec_catalog_in_db(conn, specs, repo_root=None)
        assert specs_by_id["CMP-SPEC"][0] == comp_file
        assert specs_by_id["CMP-SPEC"][0].is_file()
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Bug 4.13: _advisory_db_lock releases intra-process RLock when mkdir raises OSError
# ---------------------------------------------------------------------------


def test_bug_4_13_advisory_db_lock_releases_proc_lock_on_mkdir_error() -> None:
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


# ---------------------------------------------------------------------------
# Bug 4.14: compute_architectural_hotspots counts Go pkg & C#/Java/Kotlin namespace refs
# ---------------------------------------------------------------------------


def test_bug_4_14_hotspots_counts_go_package_and_csharp_namespace_refs(tmp_path: Path) -> None:
    # 1. Go package import
    go_repo = tmp_path / "go_repo"
    go_ed = go_repo / "eidos"
    _init_minimal_spec_dir(go_ed, title="Go App")
    _write_file(go_repo / "go.mod", "module example.com/app\n\ngo 1.22\n")
    _write_file(
        go_ed / "architecture" / "containers" / "svc.adoc",
        "---\ntype: tech/container\nid: CNT-GO\ntitle: Go Service\nstatus: active\n"
        "container_type: service\nruntime: Go\nsource_path:\n  - pkg\n  - cmd\n---\n= Go\n",
    )
    _write_file(
        go_ed / "architecture" / "components" / "billing.adoc",
        "---\ntype: tech/component\nid: CMP-BILLING\ntitle: Billing\nstatus: active\n"
        "container: CNT-GO\nsource_path: pkg/billing\n---\n= Billing\n",
    )
    _write_file(
        go_ed / "architecture" / "components" / "api.adoc",
        "---\ntype: tech/component\nid: CMP-API\ntitle: API\nstatus: active\n"
        "container: CNT-GO\nsource_path: cmd/api\n---\n= API\n",
    )
    _write_file(
        go_ed / "architecture" / "components" / "idle.adoc",
        "---\ntype: tech/component\nid: CMP-IDLE\ntitle: Idle\nstatus: active\n"
        "container: CNT-GO\nsource_path: pkg/idle\n---\n= Idle\n",
    )
    _write_file(
        go_repo / "pkg" / "billing" / "invoice.go",
        "package billing\n\nfunc CreateInvoice() int {\n    return 1\n}\n",
    )
    _write_file(
        go_repo / "pkg" / "idle" / "idle.go",
        "package idle\n\nfunc CreateInvoice() int {\n    return 0\n}\n",
    )
    _write_file(
        go_repo / "cmd" / "api" / "main.go",
        'package main\n\nimport "example.com/app/pkg/billing"\n\n'
        "func Handle() {\n"
        "    billing.CreateInvoice()\n"
        "    billing.CreateInvoice()\n"
        "}\n",
    )

    go_idx = ArchitecturalIndex(repo_root=go_repo, eidos_dir=go_ed)
    try:
        go_idx.sync(force=True)
        go_hotspots = {
            h["entity_id"]: h
            for h in compute_architectural_hotspots(go_idx._get_connection(), go_repo, go_ed, limit=10)
        }
        assert go_hotspots["CMP-BILLING"]["incoming_fan_in"] == 1
        assert go_hotspots["CMP-BILLING"]["incoming_ref_count"] == 2
        # Unimported sibling with same symbol name must remain 0
        assert go_hotspots["CMP-IDLE"]["incoming_ref_count"] == 0
    finally:
        go_idx.close()

    # 2. C# namespace import
    cs_repo = tmp_path / "cs_repo"
    cs_ed = cs_repo / "eidos"
    _init_minimal_spec_dir(cs_ed, title="Dotnet App")
    _write_file(
        cs_ed / "architecture" / "containers" / "svc.adoc",
        "---\ntype: tech/container\nid: CNT-CS\ntitle: CS Service\nstatus: active\n"
        "container_type: service\nruntime: .NET\nsource_path: src\n---\n= CS\n",
    )
    _write_file(
        cs_ed / "architecture" / "components" / "billing.adoc",
        "---\ntype: tech/component\nid: CMP-CS-BILLING\ntitle: CS Billing\nstatus: active\n"
        "container: CNT-CS\nsource_path: src/Billing\n---\n= Billing\n",
    )
    _write_file(
        cs_ed / "architecture" / "components" / "api.adoc",
        "---\ntype: tech/component\nid: CMP-CS-API\ntitle: CS API\nstatus: active\n"
        "container: CNT-CS\nsource_path: src/Api\n---\n= API\n",
    )
    _write_file(
        cs_repo / "src" / "Billing" / "InvoiceService.cs",
        "namespace Acme.Billing;\n\npublic class InvoiceService {\n    public void CreateInvoice() {}\n}\n",
    )
    _write_file(
        cs_repo / "src" / "Api" / "OrdersController.cs",
        "using Acme.Billing;\n\n"
        "namespace Acme.Api;\n\n"
        "public class OrdersController {\n"
        "    public void PlaceOrder() {\n"
        "        var svc = new InvoiceService();\n"
        "        svc.CreateInvoice();\n"
        "    }\n"
        "}\n",
    )

    cs_idx = ArchitecturalIndex(repo_root=cs_repo, eidos_dir=cs_ed)
    try:
        cs_idx.sync(force=True)
        cs_hotspots = {
            h["entity_id"]: h
            for h in compute_architectural_hotspots(cs_idx._get_connection(), cs_repo, cs_ed, limit=10)
        }
        assert cs_hotspots["CMP-CS-BILLING"]["incoming_fan_in"] == 1
        assert cs_hotspots["CMP-CS-BILLING"]["incoming_ref_count"] >= 2
    finally:
        cs_idx.close()

    # 3. Java package/namespace import
    jv_repo = tmp_path / "jv_repo"
    jv_ed = jv_repo / "eidos"
    _init_minimal_spec_dir(jv_ed, title="Java App")
    _write_file(
        jv_ed / "architecture" / "containers" / "svc.adoc",
        "---\ntype: tech/container\nid: CNT-JV\ntitle: Java Service\nstatus: active\n"
        "container_type: service\nruntime: Java\nsource_path: src\n---\n= JV\n",
    )
    _write_file(
        jv_ed / "architecture" / "components" / "billing.adoc",
        "---\ntype: tech/component\nid: CMP-JV-BILLING\ntitle: Java Billing\nstatus: active\n"
        "container: CNT-JV\nsource_path: src/main/java/com/acme/billing\n---\n= Billing\n",
    )
    _write_file(
        jv_ed / "architecture" / "components" / "api.adoc",
        "---\ntype: tech/component\nid: CMP-JV-API\ntitle: Java API\nstatus: active\n"
        "container: CNT-JV\nsource_path: src/main/java/com/acme/api\n---\n= API\n",
    )
    _write_file(
        jv_repo / "src" / "main" / "java" / "com" / "acme" / "billing" / "Ledger.java",
        "package com.acme.billing;\n\npublic class Ledger {\n    public void postEntry() {}\n}\n",
    )
    _write_file(
        jv_repo / "src" / "main" / "java" / "com" / "acme" / "api" / "OrderApi.java",
        "package com.acme.api;\n\n"
        "import com.acme.billing.Ledger;\n\n"
        "public class OrderApi {\n"
        "    public void submit() {\n"
        "        Ledger l = new Ledger();\n"
        "        l.postEntry();\n"
        "    }\n"
        "}\n",
    )

    jv_idx = ArchitecturalIndex(repo_root=jv_repo, eidos_dir=jv_ed)
    try:
        jv_idx.sync(force=True)
        jv_hotspots = {
            h["entity_id"]: h
            for h in compute_architectural_hotspots(jv_idx._get_connection(), jv_repo, jv_ed, limit=10)
        }
        assert jv_hotspots["CMP-JV-BILLING"]["incoming_fan_in"] == 1
        assert jv_hotspots["CMP-JV-BILLING"]["incoming_ref_count"] >= 2
    finally:
        jv_idx.close()


# ---------------------------------------------------------------------------
# Adversarial Review B (#9): Root-level literal `[segment]` Next.js/SvelteKit paths
# ---------------------------------------------------------------------------


def test_review_b_9_literal_bracket_route_paths_indexed_owned_and_dirty_tracked(tmp_path: Path) -> None:
    """Review #9: Literal `[locale]/page.tsx`, `[locale]/routes/*.ts`, `specification_file` `[id]`, and `tests.include` `[locale]`."""
    repo = tmp_path / "next_app"
    ed = repo / "eidos"
    _init_minimal_spec_dir(ed, title="Next App")
    _write_file(
        ed / "eidos.yaml",
        "workspace:\n"
        "  tests:\n"
        "    include:\n"
        "      - '[locale]/checks/page_check.ts'\n"
        "      - '[locale]/unit/*.test.ts'\n",
    )
    _write_file(
        ed / "architecture" / "containers" / "web.adoc",
        "---\ntype: tech/container\nid: CNT-WEB\ntitle: Web\nstatus: active\n"
        "container_type: spa\nruntime: TypeScript\nsource_path:\n"
        "  - '[locale]/page.tsx'\n"
        "  - '[locale]/routes/*.ts'\n"
        "  - 'src/mod_[a-z].py'\n"
        "---\n= Web\n",
    )
    _write_file(
        ed / "architecture" / "components" / "locale-page.adoc",
        "---\ntype: tech/component\nid: CMP-LOCALE-PAGE\ntitle: Locale Page\nstatus: active\n"
        "container: CNT-WEB\nsource_path:\n  - '[locale]/page.tsx'\n  - '[locale]/routes/*.ts'\n---\n= Locale\n",
    )
    _write_file(
        ed / "architecture" / "contracts" / "user-route.adoc",
        "---\ntype: tech/contract\nid: CTR-USER-ROUTE\ntitle: User Route\nstatus: active\n"
        "container: CNT-WEB\nprotocol: rest_http\n"
        "specification_file: 'app/users/[id]/route.ts'\n---\n= Route\n",
    )
    page_file = _write_file(repo / "[locale]" / "page.tsx", "export function LocalePage() { return null; }\n")
    route_helper = _write_file(repo / "[locale]" / "routes" / "meta.ts", "export function buildMeta() { return {}; }\n")
    spec_route = _write_file(repo / "app" / "users" / "[id]" / "route.ts", "export function GET() { return {}; }\n")
    test_lit = _write_file(repo / "[locale]" / "checks" / "page_check.ts", 'it("renders", () => {});\n')
    _write_file(repo / "[locale]" / "unit" / "meta.test.ts", 'it("meta", () => {});\n')
    _write_file(repo / "src" / "mod_a.py", "def mod_a_fn() -> int:\n    return 1\n")

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    try:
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

        # Symbol lookup confirms ownership of literal [locale] & [id] files
        assert any(h["entity_id"] == "CMP-LOCALE-PAGE" for h in find_symbol_in_db(conn, "LocalePage"))
        assert any(h["entity_id"] == "CMP-LOCALE-PAGE" for h in find_symbol_in_db(conn, "buildMeta"))
        assert any(h["entity_id"] == "CTR-USER-ROUTE" for h in find_symbol_in_db(conn, "GET"))
        assert any(h["entity_id"] == "CNT-WEB" for h in find_symbol_in_db(conn, "mod_a_fn"))

        assert idx.is_dirty()[0] is False

        # Modifying [locale]/page.tsx, app/users/[id]/route.ts, or adding a new file in [locale]/routes/ triggers dirty
        _write_file(page_file, "export function LocalePage() { return 'v2'; }\n")
        dirty, changed, _ = idx.is_dirty()
        assert dirty is True and page_file.resolve() in {p.resolve() for p in changed}
        idx.sync()
        assert idx.is_dirty()[0] is False

        _write_file(spec_route, "export function GET() { return { ok: true }; }\n")
        dirty, changed, _ = idx.is_dirty()
        assert dirty is True and spec_route.resolve() in {p.resolve() for p in changed}
        idx.sync()
        assert idx.is_dirty()[0] is False

        extra_route = _write_file(route_helper.parent / "extra.ts", "export function extraMeta() { return 1; }\n")
        dirty, changed, _ = idx.is_dirty()
        assert dirty is True and extra_route.resolve() in {p.resolve() for p in changed}
        idx.sync()
        assert idx.is_dirty()[0] is False

        _write_file(test_lit, 'it("renders v2", () => {});\n')
        dirty, changed, _ = idx.is_dirty()
        assert dirty is True and test_lit.resolve() in {p.resolve() for p in changed}
        idx.sync()
        assert idx.is_dirty()[0] is False

        # Delete & sync -> recreate [locale]/page.tsx proves explicit_code_files tracks unindexed literal bracket paths
        page_file.unlink()
        idx.sync()
        assert idx.is_dirty()[0] is False
        _write_file(page_file, "export function LocalePage() { return 'v3'; }\n")
        dirty, changed, _ = idx.is_dirty()
        assert dirty is True and page_file.resolve() in {p.resolve() for p in changed}
    finally:
        idx.close()
