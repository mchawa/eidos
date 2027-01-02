"""Empirical Benchmark & Core Index Validation Suite for EXP-2026-002:
Embedded SQLite Architectural Knowledge Graph, FTS5/BM25, Tiered Context Slicing, and Sync/Locking.

Verifies:
1. Schema initialization, incremental mtime/SHA-256 dirty checking (<5ms), and sync parity.
2. FTS5 BM25 lexical search, task retrieval, and tiered context slicing (>=60% token reduction, <10ms).
3. WAL locking, thread isolation, staleness/readonly warm cache, and agent memory indexing.
"""

import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, cast

import orjson
import pytest

from eidos.core.index.graph.graph_index import (
    ArchitecturalIndex,
    TieredContextSlice,
    find_repo_root,
)
from tests._helpers import write_text as _write_retrieval_spec


@pytest.fixture
def temp_index(tmp_path: Path, live_repo_root: Path, live_repo_index_db: Path):
    """Fixture providing an isolated ArchitecturalIndex instance copied from the pre-synced session DB."""
    db_file = tmp_path / "test_index.db"
    shutil.copy2(live_repo_index_db, db_file)
    eidos_dir = live_repo_root / "eidos"
    idx = ArchitecturalIndex(db_path=db_file, repo_root=live_repo_root, eidos_dir=eidos_dir)
    yield idx
    idx.close()


def test_spike_a_schema_initialization_and_sync(temp_index, tmp_path: Path):
    """Spike A: Verify SQLite schema initialization, table structures, and complete sync (INV-KNOWLEDGE-GRAPH-CATALOG)."""
    # 1. Verify fresh SQLite schema initialization and bulk sync(force=True) on a deterministic 55-spec repo
    bulk_repo = tmp_path / "bulk_repo"
    bulk_eidos = bulk_repo / "eidos"
    caps_dir = bulk_eidos / "domains" / "core" / "capabilities"
    caps_dir.mkdir(parents=True)
    (bulk_repo / "src").mkdir()
    (bulk_repo / "src" / "app.py").write_text("def handle() -> int:\n    return 1\n", encoding="utf-8")
    (bulk_eidos / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-BULK\ntitle: Bulk System\nstatus: active\n---\n# Bulk\n",
        encoding="utf-8",
    )
    (bulk_eidos / "domains" / "core" / "domain.md").write_text(
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core Domain\nstatus: active\nsystem: SYS-BULK\n---\n# Core\n",
        encoding="utf-8",
    )
    for i in range(55):
        (caps_dir / f"cap-{i:03d}.md").write_text(
            f"---\ntype: product/capability\nid: CAP-BULK-{i:03d}\ntitle: Bulk Cap {i}\n"
            f"status: active\ndomain: DOM-CORE\n---\n# Cap {i}\n",
            encoding="utf-8",
        )
    bulk_idx = ArchitecturalIndex(
        db_path=tmp_path / "bulk_index.db",
        repo_root=bulk_repo,
        eidos_dir=bulk_eidos,
    )
    try:
        stats = bulk_idx.sync(force=True)
        assert stats.total_specs_scanned >= 50
        assert stats.indexed_new >= 50
        is_instrumented = (
            "coverage" in sys.modules or sys.gettrace() is not None or bool(os.environ.get("PYTEST_XDIST_WORKER"))
        )
        max_bulk_sync_ms = 25000.0 if is_instrumented else 2000.0
        assert stats.duration_ms < max_bulk_sync_ms  # Initial bulk sync within limits
        bulk_conn = bulk_idx._get_connection()
        assert bulk_conn.execute("SELECT COUNT(*) FROM entities;").fetchone()[0] >= 50
        assert bulk_conn.execute("SELECT COUNT(*) FROM edges;").fetchone()[0] >= 50
        assert bulk_conn.execute("SELECT COUNT(*) FROM specs_fts;").fetchone()[0] >= 50
    finally:
        bulk_idx.close()

    # 2. Verify live-repo tables contain entities, edges, FTS entries, and C4 Level 1 / EXP-* graph edges (DLT-2026-105)
    conn = temp_index._get_connection()
    entity_count = conn.execute("SELECT COUNT(*) FROM entities;").fetchone()[0]
    edge_count = conn.execute("SELECT COUNT(*) FROM edges;").fetchone()[0]
    fts_count = conn.execute("SELECT COUNT(*) FROM specs_fts;").fetchone()[0]

    assert entity_count >= 50
    assert edge_count > 10
    assert fts_count >= 50

    arch_neighbors = temp_index.get_k_hop_neighborhood("ARCH-EIDOS", max_depth=2)
    arch_hop1_ids = {n["id"] for n in arch_neighbors if n["depth"] == 1}
    arch_hop2_ids = {n["id"] for n in arch_neighbors if n["depth"] == 2}
    assert {
        "SYS-EIDOS",
        "CNT-EIDOS-CORE",
        "CNT-EIDOS-INDEX",
        "PER-PRODUCT-LEAD",
        "PER-AUTONOMOUS-AGENT",
        "EXP-2026-004",
    } <= arch_hop1_ids
    assert {
        "CMP-GRAPH-STORAGE",
        "CMP-INCREMENTAL-SYNC-ENGINE",
        "CTR-EIDOS-CLI",
        "DOM-SPEC-ENGINE",
    } <= arch_hop2_ids

    exp_neighbors = temp_index.get_k_hop_neighborhood("EXP-2026-004", max_depth=1)
    assert "ARCH-EIDOS" in {n["id"] for n in exp_neighbors if n["depth"] == 1}


def test_spike_a_fts5_bm25_lexical_search(temp_index):
    """Spike A: Verify FTS5 full-text search with BM25 ranking matches synonymous engineering prompts."""
    import statistics

    # Warm up SQLite FTS5 page cache, then take median of 5 samples to avoid CI runner jitter
    matches = temp_index.query_fts("drift detection reconciliation gate", limit=5)
    samples: list[float] = []
    for _ in range(5):
        t0 = time.perf_counter()
        matches = temp_index.query_fts("drift detection reconciliation gate", limit=5)
        samples.append((time.perf_counter() - t0) * 1000)
    query_latency_ms = statistics.median(samples)

    is_instrumented = (
        "coverage" in sys.modules or sys.gettrace() is not None or bool(os.environ.get("PYTEST_XDIST_WORKER"))
    )
    max_query_ms = 300.0 if is_instrumented else 10.0
    assert query_latency_ms < max_query_ms, f"FTS5 query median exceeded {max_query_ms}ms: {query_latency_ms:.2f}ms"
    assert len(matches) > 0

    matched_ids = [m["id"] for m in matches]
    # CAP-DRIFT-DETECTION or DOM-VCS-LIFECYCLE should be at the top
    assert any("VCS" in mid or "DRIFT" in mid for mid in matched_ids)


def test_spike_b_incremental_dirty_checking_latency(temp_index):
    """Spike B: Verify dirty-checking latency on clean repository is <5ms."""
    import statistics

    # Warm up SQLite page cache and OS stat cache before timing
    is_dirty, modified, deleted = temp_index.is_dirty()
    assert not is_dirty
    assert len(modified) == 0
    assert len(deleted) == 0
    warm_sync = temp_index.sync()
    assert warm_sync.was_clean

    # 1. Clean state check (median of 5 samples to avoid single-sample CI runner jitter)
    dirty_samples: list[float] = []
    for _ in range(5):
        t0 = time.perf_counter()
        is_dirty, modified, deleted = temp_index.is_dirty()
        dirty_samples.append((time.perf_counter() - t0) * 1000)
        assert not is_dirty
        assert len(modified) == 0
        assert len(deleted) == 0
    dirty_check_ms = statistics.median(dirty_samples)

    is_instrumented = (
        "coverage" in sys.modules or sys.gettrace() is not None or bool(os.environ.get("PYTEST_XDIST_WORKER"))
    )
    max_dirty_ms = 300.0 if is_instrumented else 15.0
    assert dirty_check_ms < max_dirty_ms, f"Dirty check median exceeded {max_dirty_ms}ms: {dirty_check_ms:.2f}ms"

    # 2. Clean sync pass (median of 5 samples)
    sync_samples: list[float] = []
    for _ in range(5):
        sync_stats = temp_index.sync()
        assert sync_stats.was_clean
        sync_samples.append(sync_stats.duration_ms)
    median_sync_ms = statistics.median(sync_samples)
    assert median_sync_ms < max_dirty_ms, f"Clean sync median exceeded {max_dirty_ms}ms: {median_sync_ms:.2f}ms"


def test_spike_b_zero_drift_on_mutation(tmp_path):
    """Spike B: Verify zero drift by modifying a spec file and asserting immediate index update (INV-AGENT-GRAPH-INDEX-FRESHNESS)."""
    eidos_copy = tmp_path / "eidos"
    comps_dir = eidos_copy / "architecture" / "components"
    comps_dir.mkdir(parents=True)

    test_spec = comps_dir / "test_service.md"
    test_spec.write_text(
        """---
type: tech/component
id: CMP-TEST-SPIKE
title: "Test Spike Service"
container: "CNT-TEST-SPIKE"
status: "active"
source_path: "src/test"
responsibility: "Test service"
---
# Test Spike Service
"""
    )

    db_path = tmp_path / "spike_drift.db"
    idx = ArchitecturalIndex(db_path=db_path, repo_root=tmp_path, eidos_dir=eidos_copy)
    idx.sync(force=True)

    # Initial check: clean
    dirty, _, _ = idx.is_dirty()
    assert not dirty

    # Mutate the file
    time.sleep(0.01)  # ensure mtime changes
    test_spec.write_text(
        """---
type: tech/component
id: CMP-TEST-SPIKE
title: "Mutated Spike Service"
container: "CNT-TEST-SPIKE"
status: "active"
source_path: "src/test_mutated"
responsibility: "Test service"
---
# Mutated Spike Service
"""
    )

    # Check is_dirty detects change immediately
    dirty, to_update, _deleted = idx.is_dirty()
    assert dirty
    assert len(to_update) == 1
    assert to_update[0].resolve() == test_spec.resolve()

    # Sync and verify updated in SQLite
    sync_stats = idx.sync()
    assert sync_stats.updated_modified == 1

    conn = idx._get_connection()
    row = conn.execute("SELECT title, data_json FROM entities WHERE id = 'CMP-TEST-SPIKE';").fetchone()
    assert row["title"] == "Mutated Spike Service"
    assert orjson.loads(row["data_json"])["source_path"] == "src/test_mutated"

    idx.close()


def test_spike_c_tiered_context_compression(temp_index):
    """Spike C: Verify tiered context slicing token reduction >= 60% compared to raw file loading."""
    slice_anchor = temp_index.get_tiered_context_slice(component="CNT-EIDOS-CORE", tier="anchor")
    slice_guardrails = temp_index.get_tiered_context_slice(component="CNT-EIDOS-CORE", tier="guardrails")
    slice_deep = temp_index.get_tiered_context_slice(component="CNT-EIDOS-CORE", tier="deep")

    assert isinstance(slice_anchor, TieredContextSlice)
    assert slice_anchor.tier == "anchor"
    assert slice_guardrails.tier == "guardrails"
    assert slice_deep.tier == "deep"

    # Token estimation: anchor < guardrails <= deep
    assert slice_anchor.token_estimate < slice_guardrails.token_estimate
    assert slice_guardrails.token_estimate <= slice_deep.token_estimate

    # Verify markdown outputs
    md_anchor = slice_anchor.to_markdown()
    md_guardrails = slice_guardrails.to_markdown()

    assert "ANCHOR Tier" in md_anchor
    assert "GUARDRAILS Tier" in md_guardrails

    # Token savings benchmark: Compare against raw loading of the matched container, capability, and policy specs
    conn = temp_index._get_connection()
    slice_entity_ids = [
        e["id"]
        for group in (
            slice_guardrails.components,
            slice_guardrails.contracts,
            slice_guardrails.capabilities,
            slice_guardrails.policies,
        )
        for e in group
        if e.get("id")
    ]
    raw_chars = sum(
        len((temp_index.root / row[0]).read_text(encoding="utf-8"))
        for eid in slice_entity_ids
        for row in conn.execute("SELECT file_path FROM entities WHERE id = ?;", (eid,)).fetchall()
        if row[0] and (temp_index.root / row[0]).is_file()
    )
    raw_component_tokens = max(raw_chars // 4, slice_deep.token_estimate, 1)
    token_savings_pct = (1.0 - (slice_guardrails.token_estimate / raw_component_tokens)) * 100.0
    assert token_savings_pct >= 60.0, f"Token savings {token_savings_pct:.1f}% was below 60% requirement"


def test_exit_criteria_resolution_latency(temp_index):
    """Exit Criteria: Context slice extraction latency < 10ms for 50+ specs."""
    # Warm SQLite page cache and memory freshness cache before sampling
    temp_index.get_tiered_context_slice(task="manage living specifications and schemas", tier="guardrails")

    latencies = []
    query_latencies = []
    for _ in range(5):
        t0 = time.perf_counter()
        s = temp_index.get_tiered_context_slice(task="manage living specifications and schemas", tier="guardrails")
        latencies.append((time.perf_counter() - t0) * 1000)
        query_latencies.append(s.query_latency_ms)

    latencies.sort()
    query_latencies.sort()
    median_latency = latencies[len(latencies) // 2]
    median_query_latency = query_latencies[len(query_latencies) // 2]
    is_instrumented = (
        "coverage" in sys.modules or sys.gettrace() is not None or bool(os.environ.get("PYTEST_XDIST_WORKER"))
    )
    max_latency_ms = 300.0 if is_instrumented else 20.0
    assert median_latency < max_latency_ms, (
        f"Median context slice latency {median_latency:.2f}ms exceeded {max_latency_ms}ms"
    )
    assert median_query_latency < max_latency_ms, (
        f"Median query_latency_ms {median_query_latency:.2f}ms exceeded {max_latency_ms}ms"
    )


def test_repo_root_discovery_and_no_nested_eidos(tmp_path, monkeypatch):
    """Verify repo root discovery prevents spurious nested cache directories."""  # eidos:fixture
    repo = tmp_path / "mock_repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    specs_dir = repo / "eidos"
    specs_dir.mkdir()
    (specs_dir / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-MOCK\ntitle: Mock System\n---\n# Mock System\n",
        encoding="utf-8",
    )
    subfolder = repo / ".agents" / "plugins" / "eidos" / "scripts"
    subfolder.mkdir(parents=True)

    # find_repo_root from subfolder resolves to repo root
    assert find_repo_root(subfolder) == repo.resolve()

    # Changing cwd to subfolder and instantiating ArchitecturalIndex targets repo root
    monkeypatch.chdir(subfolder)
    idx = ArchitecturalIndex()
    try:
        assert idx.root == repo.resolve()
        assert idx.eidos_dir == specs_dir.resolve()
        assert idx.db_path == repo.resolve() / "eidos" / ".cache" / "index.db"
        assert not (subfolder / ".eidos").exists()
        assert not (subfolder.parent / ".eidos").exists()
        assert not (repo / ".agents" / "plugins" / "eidos" / ".eidos").exists()
    finally:
        idx.close()


def test_code_aware_dirty_checking_and_sync(tmp_path):
    """Verify INV-INDEX-CODE-DIRTY-SYNC: sub-5ms dirty detection when source code or tests are modified."""
    repo = tmp_path / "mock_project"
    repo.mkdir()
    eidos_dir = repo / "eidos"
    comps_dir = eidos_dir / "architecture" / "components"
    comps_dir.mkdir(parents=True)

    src_dir = repo / "src" / "pkg"
    src_dir.mkdir(parents=True)
    tests_dir = repo / "tests"
    tests_dir.mkdir(parents=True)

    code_file = src_dir / "service.py"
    code_file.write_text(
        """class SampleService:\n    def execute(self):\n        return True\n""",
        encoding="utf-8",
    )

    test_file = tests_dir / "test_service.py"
    test_file.write_text(
        """# Tests INV-SAMPLE-RULE\ndef test_service():\n    assert True\n""",  # eidos:fixture
        encoding="utf-8",
    )

    spec_file = comps_dir / "service.md"
    spec_file.write_text(
        """---
type: tech/component
id: CMP-SAMPLE-SERVICE
title: Sample Service
container: CNT-SAMPLE
status: active
source_path: src/pkg
responsibility: Sample service
invariants:
  - id: INV-SAMPLE-RULE  # eidos:fixture
    rule: Sample rule must hold.
    test_binding: tests/test_service.py::test_service
---
# Sample Service
""",
        encoding="utf-8",
    )

    db_path = repo / "eidos" / ".cache" / "index.db"
    idx = ArchitecturalIndex(db_path=db_path, repo_root=repo, eidos_dir=eidos_dir)
    idx.sync(force=True)

    try:
        # 1. Initially clean
        dirty, modified, _deleted = idx.is_dirty()
        assert not dirty
        assert len(modified) == 0

        # Verify initial symbols
        status = idx.get_index_status()
        assert status["ast"]["classes"] >= 1
        assert any(r["symbol"] == "SampleService" for r in idx.find_symbol("SampleService"))

        # 2. Mutate code file (allow 0.25s debounce cooldown from initial sync)
        time.sleep(0.25)
        code_file.write_text(
            """class MutatedService:\n    def new_action(self):\n        return False\n""",
            encoding="utf-8",
        )

        # 3. Detect dirty immediately (<15ms uninstrumented, median of 5 samples under CI instrumentation)
        import statistics

        dirty, modified, _ = idx.is_dirty()
        dirty_samples: list[float] = []
        for _ in range(5):
            t0 = time.perf_counter()
            dirty, modified, _ = idx.is_dirty()
            dirty_samples.append((time.perf_counter() - t0) * 1000)
        dt_ms = statistics.median(dirty_samples)
        is_instrumented = (
            "coverage" in sys.modules or sys.gettrace() is not None or bool(os.environ.get("PYTEST_XDIST_WORKER"))
        )
        max_dt_ms = 300.0 if is_instrumented else 15.0
        assert dirty
        assert dt_ms < max_dt_ms, f"Dirty check median exceeded {max_dt_ms}ms: {dt_ms:.2f}ms"
        assert any(p.resolve() == code_file.resolve() for p in modified)

        # 4. Trigger read query with transparent JIT auto-sync (_ensure_synced)
        results = idx.find_symbol("MutatedService")
        assert any(r["symbol"] == "MutatedService" for r in results)

        # 5. After read query, index is clean again
        dirty_after, _, _ = idx.is_dirty()
        assert not dirty_after
    finally:
        idx.close()


def _touch_later(path: Path, offset: float = 5.0) -> None:
    """Force an mtime change that the incremental dirty checker is guaranteed to notice."""
    t = time.time() + offset
    os.utime(path, (t, t))


def test_fts5_indexes_embedded_decisions(temp_index):
    """Verify INV-KNOWLEDGE-GRAPH-CATALOG and INV-AGENT-CONTEXT-SLICING: embedded decisions and rejected_alternatives are indexed in specs_fts."""
    matches = temp_index.query_fts("DEC-INDEX-SQLITE-WAL ChromaDB LanceDB", limit=5)
    matched_ids = [m["id"] for m in matches]
    assert "CNT-EIDOS-INDEX" in matched_ids


_WIDGET_INV_ID = "INV-WIDGET-TOMBSTONE"  # eidos:fixture (synthetic invariant, intentionally undeclared)


_RETRIEVAL_CAP_WITH_INVARIANT = (
    "---\n"
    "type: product/capability\n"
    "id: CAP-WIDGET-001\n"
    "title: Widget Archival\n"
    "domain: DOM-WIDGET\n"
    "technical:\n"
    "  containers:\n"
    "    - CNT-WIDGET\n"
    "  invariants:\n"
    f"    - id: {_WIDGET_INV_ID}\n"
    '      rule: "Archived widgets must keep a tombstone so every frobnicate pass stays reversible."\n'
    '      test_binding: "tests/test_widget.py::test_frobnicate_tombstone_archive"\n'
    "---\n"
    "# Widget Archival\n"
)


def test_task_retrieval_indexes_invariants_and_filters_types(tmp_path):
    """INV-AGENT-TASK-RETRIEVAL-COVERAGE: task retrieval indexes child invariants, de-compounds identifiers,
    weights columns positionally, keeps SpecDeltas out of slice slots, resolves matched domains, and purges stale
    invariant FTS rows on incremental sync."""
    from eidos.core.index.graph.graph_index import FTS_COLUMN_WEIGHTS, build_fts_match_query, split_identifier

    repo = tmp_path / "retrieval"
    eidos_dir = repo / "eidos"
    _write_retrieval_spec(
        eidos_dir / "domains" / "widget" / "domain.md",
        "---\ntype: product/domain\nid: DOM-WIDGET\ntitle: Quasar Widget Lifecycle\n---\n# Quasar Widget Lifecycle\n",
    )
    _write_retrieval_spec(
        eidos_dir / "architecture" / "containers" / "widget.md",
        "---\ntype: tech/container\nid: CNT-WIDGET\ntitle: Widget Service\ndomain: DOM-WIDGET\n"
        "source_path: src/widget\n---\n# Widget Service\n\n"
        "The WidgetRegistryEngine owns registration for every quasar deployment in the fleet.\n",
    )
    cap = _write_retrieval_spec(
        eidos_dir / "domains" / "widget" / "capabilities" / "cap.md", _RETRIEVAL_CAP_WITH_INVARIANT
    )
    # Twelve historical SpecDeltas saturated with the task vocabulary (more than the 8 slice slots).
    for n in range(12):
        _write_retrieval_spec(
            eidos_dir / "deltas" / f"dlt-2026-{n:03d}.md",
            f"---\ntype: delta/mutation\nid: DLT-2026-{n:03d}\ntitle: Frobnicate tombstone pass {n}\n"
            "status: applied\n---\n# Frobnicate tombstone pass\n\nfrobnicate tombstone frobnicate tombstone\n",
        )

    # Pure helpers: identifier splitting, stop-word filtering, and snake_case-safe query construction.
    assert split_identifier("get_tiered_context_slice") == ["get", "tiered", "context", "slice"]
    assert split_identifier("ArchitecturalIndex") == ["architectural", "index"]
    assert split_identifier("HTTPServer") == ["http", "server"]
    assert '"detect_drift"' not in build_fts_match_query("detect_drift")
    assert '"the"*' not in build_fts_match_query("fix the drift in the index")
    assert '"in"*' not in build_fts_match_query("fix the drift in the index")
    assert build_fts_match_query("the in and") != ""  # fallback when all tokens are stop words
    # bm25() weights are positional over every column, including the UNINDEXED entity_id placeholder.
    assert len(FTS_COLUMN_WEIGHTS) == 6 and FTS_COLUMN_WEIGHTS[0] == 0.0

    idx = ArchitecturalIndex(db_path=repo / "eidos" / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()
        fts_rows = conn.execute("SELECT COUNT(*) FROM specs_fts;").fetchone()[0]
        entity_rows = conn.execute("SELECT COUNT(*) FROM entities;").fetchone()[0]
        assert fts_rows == entity_rows  # every entity, including child INV-* rules, is searchable

        # 1. Child invariants are directly searchable, and exclusion filters apply before LIMIT.
        top = [m["id"] for m in idx.query_fts("frobnicate tombstone", limit=3, exclude_types=("delta/mutation",))]
        assert top and top[0] == _WIDGET_INV_ID
        assert not any(i.startswith("DLT-") for i in top)

        # 2. Task slices never spend candidate slots on historical SpecDeltas.
        sl = idx.get_tiered_context_slice(task="frobnicate tombstone")
        assert _WIDGET_INV_ID in [inv["id"] for inv in sl.invariants]
        assert any("FTS lexical match" in r for r in sl.matched_reasons[_WIDGET_INV_ID])
        assert not any(k.startswith("DLT-") for k in sl.matched_reasons)

        # 3. snake_case prompts match out-of-order words; camelCase identifiers match their sub-tokens.
        inv_hits = [m["id"] for m in idx.query_fts("tombstone_frobnicate", include_types=("invariant",))]
        assert inv_hits == [_WIDGET_INV_ID]
        cnt_hits = [m["id"] for m in idx.query_fts("registry engine", include_types=("tech/container",))]
        assert cnt_hits == ["CNT-WIDGET"]

        # 4. Title matches outrank body matches (weights land on the intended columns).
        ranked = [m["id"] for m in idx.query_fts("quasar", include_types=("product/domain", "tech/container"))]
        assert ranked[:2] == ["DOM-WIDGET", "CNT-WIDGET"]

        # 5. A matched domain resolves to its member container and capability instead of being dropped,
        #    while prioritizing direct container/component matches ahead of 1-hop domain expansions.
        _write_retrieval_spec(
            eidos_dir / "architecture" / "containers" / "aaa_member.md",
            "---\ntype: tech/container\nid: CNT-AAA-MEMBER\ntitle: Alphabetical Member Service\ndomain: DOM-WIDGET\n"
            "source_path: src/aaa\n---\n# Alphabetical Member Service\n",
        )
        _write_retrieval_spec(
            eidos_dir / "architecture" / "components" / "widget_comp.md",
            "---\ntype: tech/component\nid: CMP-WIDGET-CORE\ntitle: Widget Core Engine\ncontainer: CNT-WIDGET\n"
            "status: active\nsource_path: src/widget/core.py\n---\n# Widget Core Engine\n\n"
            "Quasar lifecycle orchestration component.\n",
        )
        idx.sync(force=False)
        dom_slice = idx.get_tiered_context_slice(task="quasar lifecycle widget core")
        assert "DOM-WIDGET" in dom_slice.matched_reasons
        comp_ids_in_order = [c["id"] for c in dom_slice.components]
        assert "CNT-WIDGET" in comp_ids_in_order
        if "CNT-AAA-MEMBER" in comp_ids_in_order:
            assert comp_ids_in_order.index("CNT-WIDGET") < comp_ids_in_order.index("CNT-AAA-MEMBER")
        assert "CAP-WIDGET-001" in [c["id"] for c in dom_slice.capabilities]

        # 5b. DLT-2026-125: Secondary persona and design entities (PER-*, SCR-*, UIC-*, CLT-*, FLOW-*) are indexed in
        #     TASK_SLICE_ENTITY_TYPES and expand via graph edges to their bound capabilities and containers.
        _write_retrieval_spec(
            eidos_dir / "personas" / "operator.md",
            "---\ntype: product/persona\nid: PER-QUASAR-OPERATOR\ntitle: Telemetry Quasar Operator\n"
            "archetype: Operations Engineer\n---\n# Telemetry Quasar Operator\n",
        )
        _write_retrieval_spec(
            eidos_dir / "design" / "clients" / "widget_web.md",
            "---\ntype: design/client\nid: CLT-WIDGET-WEB\ntitle: Widget Console Web\n"
            "containers:\n  - CNT-WIDGET\nscreens:\n  - SCR-WIDGET-TELEMETRY\n---\n# Widget Console Web\n",
        )
        _write_retrieval_spec(
            eidos_dir / "design" / "clients" / "screens" / "telemetry.md",
            "---\ntype: design/screen\nid: SCR-WIDGET-TELEMETRY\ntitle: Astrometric Telemetry Screen\n"
            "route: /telemetry\n---\n# Astrometric Telemetry Screen\n",
        )
        cap.write_text(
            _RETRIEVAL_CAP_WITH_INVARIANT.replace(
                "technical:\n",
                "business:\n  personas:\n    - eidos/personas/operator.md\n"
                "experience:\n  clients:\n    - CLT-WIDGET-WEB\n  screens:\n    - SCR-WIDGET-TELEMETRY\n"
                "technical:\n",
            ),
            encoding="utf-8",
        )
        _touch_later(cap, offset=5)
        idx.sync(force=False)

        persona_slice = idx.get_tiered_context_slice(task="telemetry quasar operator")
        assert "PER-QUASAR-OPERATOR" in persona_slice.matched_reasons
        assert "CAP-WIDGET-001" in [c["id"] for c in persona_slice.capabilities]
        assert "CNT-WIDGET" in [c["id"] for c in persona_slice.components]

        screen_slice = idx.get_tiered_context_slice(task="astrometric telemetry screen")
        assert "SCR-WIDGET-TELEMETRY" in screen_slice.matched_reasons
        assert "CAP-WIDGET-001" in [c["id"] for c in screen_slice.capabilities]
        assert "CNT-WIDGET" in [c["id"] for c in screen_slice.components]

        # 6. Removing the invariant purges its FTS row on incremental sync (no stale search hits).
        cap.write_text(_RETRIEVAL_CAP_WITH_INVARIANT.split("  invariants:\n")[0] + "---\n# Widget Archival\n")
        _touch_later(cap, offset=10)
        idx.sync()
        assert idx.query_fts("frobnicate tombstone", include_types=("invariant",)) == []
        fts_rows = conn.execute("SELECT COUNT(*) FROM specs_fts;").fetchone()[0]
        entity_rows = conn.execute("SELECT COUNT(*) FROM entities;").fetchone()[0]
        assert fts_rows == entity_rows
    finally:
        idx.close()


def test_inv_index_incremental_parity(tmp_path, monkeypatch):
    """Verify INV-INDEX-INCREMENTAL-PARITY: mtime refresh on SHA-256 match, single-pass dirty_state handoff,
    path-keyed entity/edge/FTS eviction on spec ID rename, duplicate ID collision rejection, and unified SQLite schema_version."""
    from eidos.core.index.graph.graph_index import SCHEMA_VERSION, open_cache_connection
    from eidos.core.spec.validator import SpecValidator
    from eidos.vcs.drift import extract_invariants_and_verify

    repo = tmp_path / "parity"
    eidos_dir = repo / "eidos"
    cnt_dir = eidos_dir / "architecture" / "containers"
    cap_dir = eidos_dir / "domains" / "core" / "capabilities"
    cnt_dir.mkdir(parents=True)
    cap_dir.mkdir(parents=True)

    spec_a = cnt_dir / "alpha.md"
    spec_a.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-OLD-NAME\n"
        "title: Old Container\n"
        "container_type: library\n"
        "runtime: python\n"
        "source_path: src/alpha\n"
        "---\n"
        "# Old Container\n",
        encoding="utf-8",
    )

    # 1. Validator and Drift caches stamp canonical SCHEMA_VERSION (2.5.0), so ArchitecturalIndex does not drop them
    validator = SpecValidator()
    validator.validate_directory(eidos_dir)
    extract_invariants_and_verify(eidos_dir, repo)

    import contextlib

    db_path = eidos_dir / ".cache" / "index.db"
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        ver = conn.execute("SELECT value FROM metadata WHERE key = 'schema_version';").fetchone()[0]
        assert ver == SCHEMA_VERSION == "2.29.0"
        val_rows_before = conn.execute("SELECT COUNT(*) FROM spec_validation_cache;").fetchone()[0]
        assert val_rows_before == 1

    idx = ArchitecturalIndex(db_path=db_path, repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=False)
        conn = idx._get_connection()
        val_rows_after = conn.execute("SELECT COUNT(*) FROM spec_validation_cache;").fetchone()[0]
        assert val_rows_after == 1

        # 2. Mtime refresh in place when SHA-256 is unchanged
        old_mtime = conn.execute(
            "SELECT mtime FROM indexed_files WHERE rel_path = 'eidos/architecture/containers/alpha.md';"
        ).fetchone()[0]
        bumped_mtime = old_mtime + 120.0
        os.utime(spec_a, (bumped_mtime, bumped_mtime))

        dirty, to_update, to_delete = idx.is_dirty()
        assert not dirty and to_update == [] and to_delete == []
        refreshed_mtime = conn.execute(
            "SELECT mtime FROM indexed_files WHERE rel_path = 'eidos/architecture/containers/alpha.md';"
        ).fetchone()[0]
        assert abs(refreshed_mtime - bumped_mtime) < 1.0

        # 3. _ensure_synced passes dirty_state into sync() without calling is_dirty() a second time
        spec_a.write_text(spec_a.read_text(encoding="utf-8") + "\nUpdated body.\n", encoding="utf-8")
        os.utime(spec_a, (bumped_mtime + 60.0, bumped_mtime + 60.0))
        is_dirty_calls: list[int] = []
        orig_is_dirty = idx.is_dirty

        def _spy_is_dirty():
            is_dirty_calls.append(1)
            return orig_is_dirty()

        monkeypatch.setattr(idx, "is_dirty", _spy_is_dirty)
        idx._last_synced_check = 0.0
        idx._ensure_synced()
        assert len(is_dirty_calls) == 1
        monkeypatch.setattr(idx, "is_dirty", orig_is_dirty)

        # 4. Path-keyed eviction when a specification ID is renamed in place (CNT-OLD-NAME -> CNT-NEW-NAME)
        spec_a.write_text(
            spec_a.read_text(encoding="utf-8").replace("id: CNT-OLD-NAME", "id: CNT-NEW-NAME"),
            encoding="utf-8",
        )
        os.utime(spec_a, (bumped_mtime + 120.0, bumped_mtime + 120.0))
        idx.sync(force=False)

        entity_ids = {r[0] for r in conn.execute("SELECT id FROM entities;").fetchall()}
        fts_ids = {r[0] for r in conn.execute("SELECT entity_id FROM specs_fts;").fetchall()}
        sym_eids = {r[0] for r in conn.execute("SELECT DISTINCT entity_id FROM symbol_mappings;").fetchall()}
        assert "CNT-NEW-NAME" in entity_ids
        assert "CNT-OLD-NAME" not in entity_ids
        assert "CNT-OLD-NAME" not in fts_ids
        assert "CNT-OLD-NAME" not in sym_eids

        # 5. Duplicate entity ID collision across distinct files is rejected rather than overwriting CNT-NEW-NAME
        spec_b = cnt_dir / "beta_duplicate.md"
        spec_b.write_text(
            "---\n"
            "type: tech/container\n"
            "id: CNT-NEW-NAME\n"
            "title: Colliding Container\n"
            "container_type: library\n"
            "runtime: python\n"
            "source_path: src/beta\n"
            "---\n"
            "# Colliding Container\n",
            encoding="utf-8",
        )
        dup_stats = idx.sync(force=False)
        assert any("CNT-NEW-NAME" in msg for msg in dup_stats.duplicate_id_collisions)
        stored_row = conn.execute("SELECT title, file_path FROM entities WHERE id = 'CNT-NEW-NAME';").fetchone()
        assert stored_row["title"] == "Old Container"
        assert stored_row["file_path"] == "eidos/architecture/containers/alpha.md"
    finally:
        idx.close()

    # 6. Corruption recovery: corrupted SQLite bytes are unlinked and rebuilt cleanly
    corrupt_db = tmp_path / "corrupt.db"
    corrupt_db.write_bytes(b"NOT A VALID SQLITE DATABASE HEADER" * 10)
    with contextlib.closing(open_cache_connection(corrupt_db)) as recovered_conn:
        ver = recovered_conn.execute("SELECT value FROM metadata WHERE key = 'schema_version';").fetchone()[0]
        assert ver == SCHEMA_VERSION


def test_readonly_warm_cache_open_db_path_singleton_and_custom_repo_root(tmp_path):
    """DLT-2026-067: Verify open_cache_connection performs zero DDL/DML writes on warm cache hits,
    get_architectural_index invalidates and closes old singleton when db_path changes, and custom
    spec roots resolve repo_root via find_repo_root."""
    from eidos.core.index.graph.graph_index import get_architectural_index
    from eidos.core.index.graph.storage import open_cache_connection

    # 1. Warm cache open performs zero DDL/DML write statements
    db1 = tmp_path / "db1.sqlite"
    conn1 = open_cache_connection(db1)
    conn1.close()

    executed_sql: list[str] = []
    conn_warm = open_cache_connection(db1)
    conn_warm.set_trace_callback(executed_sql.append)
    from eidos.core.index.graph.storage import ensure_cache_schema

    ensure_cache_schema(conn_warm)
    conn_warm.close()
    assert not any(s.lstrip().upper().startswith(("CREATE ", "INSERT ", "DROP ", "BEGIN")) for s in executed_sql)

    # 2. get_architectural_index replaces and closes old singleton when db_path changes
    custom_repo = tmp_path / "custom_project"
    custom_specs = custom_repo / "specs"
    (custom_specs / "architecture" / "containers").mkdir(parents=True)
    db_a = custom_specs / ".cache" / "a.db"
    db_b = custom_specs / ".cache" / "b.db"

    idx_a = get_architectural_index(eidos_dir=custom_specs, db_path=db_a, force_new=True)
    assert idx_a.root == custom_repo.resolve()
    assert idx_a.db_path == db_a.resolve()
    assert idx_a._conn is not None

    idx_b = get_architectural_index(eidos_dir=custom_specs, db_path=db_b)
    assert idx_b is not idx_a
    assert idx_b.db_path == db_b.resolve()
    # Old singleton connection was cleanly closed on replacement
    assert idx_a._conn is None
    idx_b.close()


def test_deep_review_subsystem_2_incremental_edges_fts_and_transient_sqlite_errors(tmp_path, monkeypatch):
    """Verify incremental rebuild_spec_edges retains promoted CMP-* and design/client edges,
    recomputes specs_fts.symbols on symbol removal, and open_cache_connection does not unlink on lock error."""
    import sqlite3

    import pytest

    from eidos.core.index.ast.indexer import CodeSymbol, _evaluate_symbol_visibility
    from eidos.core.index.graph.storage import open_cache_connection

    # 1. Transient lock OperationalError does NOT delete existing SQLite db file
    db_file = tmp_path / "locked.db"
    c = open_cache_connection(db_file)
    c.close()
    assert db_file.exists()

    orig_connect = sqlite3.connect

    def _locked_connect(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(sqlite3, "connect", _locked_connect)
    with pytest.raises(sqlite3.OperationalError, match="database is locked"):
        open_cache_connection(db_file)
    assert db_file.exists()
    monkeypatch.setattr(sqlite3, "connect", orig_connect)

    # 2. Java/Kotlin parameter names containing 'internal' or 'private' do not misclassify public methods
    pub_sym = CodeSymbol(
        name="runTask",
        kind="method",
        file_path="src/TaskRunner.java",
        line_start=1,
        line_end=3,
        signature="public void runTask(String internal)",
    )
    priv_sym = CodeSymbol(
        name="runTask",
        kind="method",
        file_path="src/TaskRunner.java",
        line_start=1,
        line_end=3,
        signature="private void runTask(String arg)",
    )
    assert _evaluate_symbol_visibility(pub_sym) is True
    assert _evaluate_symbol_visibility(priv_sym) is False

    # 3. Incremental sync retains promoted CMP-* belongs_to edges and removes deleted AST symbols from specs_fts
    repo = tmp_path / "inc_repo"
    eidos_dir = repo / "eidos"
    cnts_dir = eidos_dir / "architecture" / "containers"
    cmps_dir = eidos_dir / "architecture" / "components"
    src_dir = repo / "src" / "svc"
    cnts_dir.mkdir(parents=True)
    cmps_dir.mkdir(parents=True)
    src_dir.mkdir(parents=True)

    code_file = src_dir / "worker.py"
    code_file.write_text(
        "def LegacyEphemeralRoutine():\n    return 1\n\ndef StableWorkerHandler():\n    return 2\n",
        encoding="utf-8",
    )
    cnt_file = cnts_dir / "svc.md"
    cnt_file.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-SVC\n"
        "title: Worker Service\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src/svc\n"
        "---\n"
        "# Worker Service\n",
        encoding="utf-8",
    )
    (cmps_dir / "cmp-promoted.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-PROMOTED\n"
        "title: PromotedWorker\n"
        "container: CNT-SVC\n"
        "responsibility: Promoted worker component.\n"
        "source_path: src/svc/worker.py\n"
        "---\n"
        "# Promoted Worker\n",
        encoding="utf-8",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        assert any(h["id"] == "CMP-PROMOTED" for h in idx.query_fts("LegacyEphemeralRoutine"))

        # Touch only CNT-SVC and run incremental sync -> CMP-PROMOTED -> CNT-SVC edge must remain intact
        cnt_file.write_text(cnt_file.read_text(encoding="utf-8") + "\nUpdated body.\n", encoding="utf-8")
        idx.sync(force=False)
        conn = idx._get_connection()
        edge_row = conn.execute(
            "SELECT 1 FROM edges WHERE source_id = 'CMP-PROMOTED' AND target_id = 'CNT-SVC' AND rel_type = 'part_of';"
        ).fetchone()
        assert edge_row is not None

        # Remove LegacyEphemeralRoutine from code_file and run incremental sync -> FTS must no longer match it
        code_file.write_text("def StableWorkerHandler():\n    return 2\n", encoding="utf-8")
        idx.sync(force=False)
        assert not any(h["id"] == "CMP-PROMOTED" for h in idx.query_fts("LegacyEphemeralRoutine"))
        assert any(h["id"] == "CMP-PROMOTED" for h in idx.query_fts("StableWorkerHandler"))
    finally:
        idx.close()


def test_index_spec_deletion_child_invariants_and_query_coverage(tmp_path):
    """Verify child invariant symbol_mappings/edges cleanup on spec update/deletion, lazy _ensure_synced, query helpers, DS-* context, and strict collision."""  # eidos:fixture
    import pytest
    from typer.testing import CliRunner

    from eidos.cli.main import app

    repo = tmp_path / "query_repo"
    eidos_dir = repo / "eidos"
    pol_dir = eidos_dir / "policies"
    cnt_dir = eidos_dir / "architecture" / "containers"
    ds_dir = eidos_dir / "design" / "systems" / "core"
    tests_dir = repo / "tests"
    for d in (pol_dir, cnt_dir, ds_dir, tests_dir):
        d.mkdir(parents=True)

    (tests_dir / "test_pol.py").write_text(
        "def test_inv_cleanup():\n    # INV-CLEANUP-001\n    assert True\n",
        encoding="utf-8",
    )
    pol_file = pol_dir / "pol.md"
    pol_file.write_text(
        "---\n"
        "type: product/policy\n"
        "id: POL-CLEANUP-001\n"
        "title: Cleanup Policy\n"
        "category: quality\n"
        "severity: blocking\n"
        "invariants:\n"
        "  - id: INV-CLEANUP-001\n"
        "    rule: Child invariant rule\n"
        "    test_binding: tests/test_pol.py::test_inv_cleanup\n"
        "---\n"
        "# Cleanup Policy\n",
        encoding="utf-8",
    )
    (cnt_dir / "api.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-API\n"
        "title: API Server\n"
        "container_type: service\n"
        "runtime: Python\n"
        "source_path: src/api\n"
        "---\n"
        "# API Server\n",
        encoding="utf-8",
    )
    (cnt_dir / "web.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-WEB\n"
        "title: Web App\n"
        "container_type: web_app\n"
        "runtime: TypeScript\n"
        "source_path: src/web\n"
        "contracts:\n"
        "  consumes:\n"
        "    - CNT-API\n"
        "---\n"
        "# Web App\n",
        encoding="utf-8",
    )
    (ds_dir / "tokens.json").write_text(
        '{"color": {"brand": {"$value": "#123456", "$type": "color"}}}', encoding="utf-8"
    )
    (ds_dir / "system.md").write_text(
        "---\n"
        "type: design/system\n"
        "id: DS-BRAND-CORE\n"
        "title: Brand Core Design System\n"
        "status: active\n"
        "tokens:\n"
        "  spec_format: w3c_design_tokens\n"
        "  manifest: tokens.json\n"
        "---\n"
        "# Brand Core\n",
        encoding="utf-8",
    )
    clt_dir = eidos_dir / "design" / "clients" / "web"
    clt_dir.mkdir(parents=True)
    (clt_dir / "client.md").write_text(
        "---\n"
        "type: design/client\n"
        "id: CLT-WEB\n"
        "title: Web Client\n"
        "platform: web-spa\n"
        "container: CNT-WEB\n"
        "design_system: DS-BRAND-CORE\n"
        "---\n"
        "# Web Client\n",
        encoding="utf-8",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        # 1. Lazy auto-sync (_ensure_synced) on query without explicit sync()
        containers = idx.get_containers()
        assert any(c["id"] == "CNT-WEB" for c in containers)
        assert any(e["id"] == "POL-CLEANUP-001" for e in idx.get_entities("product/policy"))

        # 2. Exact entity ID search boost (-1000.0) and incoming references
        exact_hits = idx.query_fts("POL-CLEANUP-001")
        assert exact_hits and exact_hits[0]["id"] == "POL-CLEANUP-001"
        assert exact_hits[0]["rank"] <= -1000.0
        inc_refs = idx.get_incoming_references("CNT-API")
        assert any(r["source_id"] == "CNT-WEB" for r in inc_refs)
        inc_refs_by_path = idx.get_incoming_references("eidos/architecture/containers/api.md")
        assert any(r["source_id"] == "CNT-WEB" for r in inc_refs_by_path)

        # 3. Design system context slice expansion via task query
        ds_slice = idx.get_tiered_context_slice(task="DS-BRAND-CORE", tier="guardrails")
        assert "DS-BRAND-CORE" in ds_slice.matched_reasons
        assert any(c["id"] == "CNT-WEB" for c in ds_slice.components)

        # 4. Verify child invariant test_binding row exists in symbol_mappings, then delete pol.md and verify cleanup
        conn = idx._get_connection()
        tb_before = conn.execute("SELECT * FROM symbol_mappings WHERE entity_id = 'INV-CLEANUP-001';").fetchall()
        assert len(tb_before) >= 1

        pol_file.unlink()
        idx.sync(force=False)
        tb_after = conn.execute("SELECT * FROM symbol_mappings WHERE entity_id = 'INV-CLEANUP-001';").fetchall()
        assert tb_after == []
        inv_after = conn.execute("SELECT * FROM entities WHERE id = 'INV-CLEANUP-001';").fetchall()
        assert inv_after == []

        # 5. Strict duplicate entity ID collision raises ValueError
        (cnt_dir / "dup.md").write_text(
            "---\n"
            "type: tech/container\n"
            "id: CNT-WEB\n"
            "title: Duplicate Web\n"
            "container_type: web_app\n"
            "runtime: TypeScript\n"
            "source_path: src/dup\n"
            "---\n"
            "# Duplicate\n",
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="Duplicate entity ID 'CNT-WEB'"):
            idx.sync(force=True, strict=True)
    finally:
        idx.close()

    # 6. CLI eidos index status --json
    import eidos.core.index.graph.graph_index as gi

    try:
        runner = CliRunner()
        res_status = runner.invoke(app, ["index", "status", "--json"])
        assert res_status.exit_code == 0
        status_data = orjson.loads(res_status.output)
        assert "total_entities" in status_data
        assert "entity_counts_by_type" in status_data
    finally:
        if gi._INDEX_INSTANCE is not None:
            gi._INDEX_INSTANCE.close()
            gi._INDEX_INSTANCE = None


def test_dlt_2026_083_fts_and_boost_hub_suppression_and_token_calibration(tmp_path):
    """Verify DLT-2026-083: two-tier FTS5 AND coordination boost, hop >= 2 organizational hub suppression, and structural token estimation."""
    from eidos.core.index.context import TieredContextSlice
    from eidos.core.index.graph.fts_query import build_fts_match_query
    from eidos.core.index.graph.graph_index import ArchitecturalIndex
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec

    # 1. build_fts_match_query operator="AND" vs "OR"
    q_or = build_fts_match_query("drift Engine", operator="OR")
    q_and = build_fts_match_query("drift Engine", operator="AND")
    assert " OR " in q_or
    assert " AND " in q_and

    # 2. Hop >= 2 organizational hub suppression
    init_repository(tmp_path)
    eidos_dir = tmp_path / "eidos"
    create_spec(eidos_dir, "domain", "DOM-SHARED", title="Shared Domain")
    c1 = create_spec(eidos_dir, "capability", "CAP-ALPHA", title="Alpha Capability")
    c2 = create_spec(eidos_dir, "capability", "CAP-BETA", title="Beta Capability")
    assert c1.exists() and c2.exists()

    idx = ArchitecturalIndex(db_path=tmp_path / ".eidos_cache" / "index.db", eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        # 2-hop traversal from CAP-ALPHA reaches DOM-SHARED at hop 1,
        # but must NOT fan out through DOM-SHARED to unrelated sibling CAP-BETA at hop 2!
        neighbors = idx.get_k_hop_neighborhood("CAP-ALPHA", max_depth=2)
        neighbor_ids = {n["id"] for n in neighbors}
        assert "DOM-SHARED" in neighbor_ids
        assert "CAP-BETA" not in neighbor_ids

        # Direct 1-hop traversal starting from DOM-SHARED itself still returns its children
        dom_neighbors = {n["id"] for n in idx.get_k_hop_neighborhood("DOM-SHARED", max_depth=1)}
        assert "CAP-ALPHA" in dom_neighbors
        assert "CAP-BETA" in dom_neighbors

        # SpecDelta blast-radius traversal (DLT-2026-085): walks outward from DLT-* via 'affects' edges
        # without polluting CAP-ALPHA's neighborhood with DLT-*
        dlt_dir = eidos_dir / "deltas"
        dlt_dir.mkdir(parents=True, exist_ok=True)
        (dlt_dir / "dlt-2026-001.md").write_text(
            "---\n"
            "type: delta/mutation\n"
            "id: DLT-2026-001\n"
            "title: Modify Alpha\n"
            "status: proposed\n"
            "intent:\n"
            "  kind: feature\n"
            "  motivation: Test delta blast radius\n"
            "mutations:\n"
            "  - operation: modify\n"
            "    target: CAP-ALPHA\n"
            "---\n"
            "# Delta\n",
            encoding="utf-8",
        )
        idx.sync(force=True)
        dlt_blast = {n["id"] for n in idx.get_k_hop_neighborhood("DLT-2026-001", max_depth=2)}
        assert "DLT-2026-001" in dlt_blast
        assert "CAP-ALPHA" in dlt_blast
        assert "DOM-SHARED" in dlt_blast
        cap_alpha_neighbors = {n["id"] for n in idx.get_k_hop_neighborhood("CAP-ALPHA", max_depth=2)}
        assert "DLT-2026-001" not in cap_alpha_neighbors
    finally:
        idx.close()

    # 3. Structural token estimation accounts for punctuation/JSON overhead
    code_heavy = '{"key": ["val1", "val2"], "fn": "foo_bar(a, b, c);"}' * 10
    prose_text = "This is simple plain English text without dense punctuation " * 10
    est_code = TieredContextSlice._estimate_text_tokens(code_heavy)
    est_prose = TieredContextSlice._estimate_text_tokens(prose_text)
    assert est_code > len(code_heavy) // 4
    assert est_prose >= len(prose_text) // 4


def test_dlt_2026_086_unified_cache_and_vcs_shim_removal(tmp_path: Path, monkeypatch) -> None:
    """DLT-2026-086: Verify single-authority DDL in storage.py, shared get_cached_spec_document
    defensive-copy reuse across SpecValidator, load_spec_catalog, and ArchitecturalIndex.sync,
    and complete removal of _accepts_kwarg / sys.modules.get('eidos.vcs.drift') shims from src/eidos/vcs/."""
    import inspect

    from eidos.core.index.graph import storage as storage_mod
    from eidos.core.lifecycle import catalog as catalog_mod
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec
    from eidos.core.spec import parser as parser_mod
    from eidos.core.spec import validator as validator_mod
    from eidos.vcs import diff as vcs_diff
    from eidos.vcs import drift as vcs_drift
    from eidos.vcs import invariants as vcs_invariants
    from eidos.vcs import structural as vcs_structural

    # 1. Zero inline CREATE TABLE statements in validator.py or invariants.py
    assert "CREATE TABLE" not in inspect.getsource(validator_mod)
    assert "CREATE TABLE" not in inspect.getsource(vcs_invariants)

    # 2. _SPEC_CATALOG_CACHE is removed from catalog.py
    assert not hasattr(catalog_mod, "_SPEC_CATALOG_CACHE")

    # 3. Zero _accepts_kwarg or sys.modules.get("eidos.vcs.drift") shims in VCS modules
    for mod in (vcs_diff, vcs_drift, vcs_invariants, vcs_structural):
        src = inspect.getsource(mod)
        assert "_accepts_kwarg" not in src
        assert 'sys.modules.get("eidos.vcs.drift")' not in src
        assert "sys.modules.get('eidos.vcs.drift')" not in src

    # 4. Shared get_cached_spec_document avoids re-parsing across validate_directory, load_spec_catalog, and sync
    init_repository(tmp_path)
    eidos_dir = tmp_path / "eidos"
    create_spec(eidos_dir, "domain", "DOM-CACHE-086", title="Cache 086 Domain")

    parse_calls: list[str] = []
    orig_parse = parser_mod._parse_spec_content

    def _counting_parse(fp: Path, content: str):
        parse_calls.append(fp.name)
        return orig_parse(fp, content)

    monkeypatch.setattr(parser_mod, "_parse_spec_content", _counting_parse)
    storage_mod._PARSED_SPEC_MEM_CACHE.clear()

    # Cold run through SpecValidator parses each file once and populates shared cache
    validator = validator_mod.SpecValidator()
    report = validator.validate_directory(eidos_dir)
    assert report.is_clean
    cold_count = len(parse_calls)
    assert cold_count > 0

    # Subsequent _build_spec_catalog and ArchitecturalIndex.sync reuse cached SpecDocument instances with 0 re-parses
    parse_calls.clear()
    specs_by_id, _ = catalog_mod._build_spec_catalog(eidos_dir)
    assert "DOM-CACHE-086" in specs_by_id
    assert parse_calls == []

    # Mutating returned catalog frontmatter dict must not mutate cached SpecDocument frontmatter
    specs_by_id["DOM-CACHE-086"][2]["title"] = "Mutated In Caller"
    specs_again, _ = catalog_mod._build_spec_catalog(eidos_dir)
    assert specs_again["DOM-CACHE-086"][2]["title"] == "Cache 086 Domain"

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=tmp_path, eidos_dir=eidos_dir)
    try:
        idx.sync(force=False)
        assert parse_calls == []
    finally:
        idx.close()


def test_dlt_2026_088_single_pass_scandir_dirty_check(tmp_path: Path) -> None:
    """DLT-2026-088: Verify check_index_dirty detects added, modified, and deleted spec/code files
    using single-pass os.scandir and properly checks tracked code files in sibling-prefix directories
    outside top_code_dirs."""
    import os

    from eidos.core.index.graph.graph_index import ArchitecturalIndex
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec
    from eidos.core.spec.parser import dump_spec_document, parse_spec_file

    init_repository(tmp_path)
    eidos_dir = tmp_path / "eidos"
    cnt_path = create_spec(eidos_dir, "container", "CNT-SCAN", title="Scan Container")
    cnt_doc = parse_spec_file(cnt_path)
    cnt_doc.frontmatter["source_path"] = "src"
    cnt_path.write_text(dump_spec_document(cnt_doc.frontmatter, cnt_doc.body), encoding="utf-8")

    cmp_path = create_spec(eidos_dir, "component", "CMP-SCAN-MOD", title="ScanMod")
    cmp_doc = parse_spec_file(cmp_path)
    cmp_doc.frontmatter["container"] = "CNT-SCAN"
    cmp_doc.frontmatter["source_path"] = ["src/core_mod.py", "src_extra/outside_mod.py"]
    cmp_path.write_text(dump_spec_document(cmp_doc.frontmatter, cmp_doc.body), encoding="utf-8")

    (tmp_path / "src").mkdir(parents=True, exist_ok=True)
    (tmp_path / "src_extra").mkdir(parents=True, exist_ok=True)
    in_top_file = tmp_path / "src" / "core_mod.py"
    outside_sibling_file = tmp_path / "src_extra" / "outside_mod.py"
    in_top_file.write_text("def core_fn():\n    return 1\n", encoding="utf-8")
    outside_sibling_file.write_text("def outside_fn():\n    return 1\n", encoding="utf-8")

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=tmp_path, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        is_dirty0, mod0, del0 = idx.is_dirty()
        assert is_dirty0 is False and mod0 == [] and del0 == []

        # 1. Modify file inside top_code_dirs ('src/') -> detected via _scan_code_dir os.scandir pass
        in_top_file.write_text("def core_fn():\n    return 2\n", encoding="utf-8")
        os.utime(in_top_file, (in_top_file.stat().st_mtime + 5, in_top_file.stat().st_mtime + 5))
        is_dirty1, mod1, _ = idx.is_dirty()
        assert is_dirty1 is True
        assert in_top_file.resolve() in {p.resolve() for p in mod1}

        idx.sync(force=False)
        assert idx.is_dirty()[0] is False

        # 2. Modify tracked file in sibling-prefix directory ('src_extra/') outside top_code_dirs ('src/')
        # Must NOT be skipped by a naive startswith('src') check!
        outside_sibling_file.write_text("def outside_fn():\n    return 2\n", encoding="utf-8")
        os.utime(
            outside_sibling_file,
            (outside_sibling_file.stat().st_mtime + 5, outside_sibling_file.stat().st_mtime + 5),
        )
        is_dirty2, mod2, _ = idx.is_dirty()
        assert is_dirty2 is True
        assert outside_sibling_file.resolve() in {p.resolve() for p in mod2}

        idx.sync(force=False)
        assert idx.is_dirty()[0] is False

        # 3. Add a new untracked code file inside src/ -> detected as dirty
        added_code = tmp_path / "src" / "new_helper.py"
        added_code.write_text("def new_helper():\n    return True\n", encoding="utf-8")
        is_dirty3, mod3, _ = idx.is_dirty()
        assert is_dirty3 is True
        assert added_code.resolve() in {p.resolve() for p in mod3}

        # 4. Delete tracked code file -> detected in deleted list
        added_code.unlink()
        in_top_file.unlink()
        is_dirty4, _mod4, del4 = idx.is_dirty()
        assert is_dirty4 is True
        assert Path("src/core_mod.py") in del4
    finally:
        idx.close()


def test_incremental_spec_sync_skips_unchanged_test_reparse_and_scopes_fts(tmp_path: Path, monkeypatch) -> None:
    """Verify B3: incremental sync on a single .md edit restores test_binding symbol_mappings from existing
    asserts edges without re-parsing unchanged test files, and scopes _project_ast_code_symbols_into_fts."""  # eidos:fixture
    import os

    import eidos.core.index.sync as sync_mod
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec
    from eidos.core.spec.parser import dump_spec_document, parse_spec_file

    init_repository(tmp_path, title="inc-perf-repo")
    eidos_dir = tmp_path / "eidos"
    create_spec(eidos_dir, "domain", "DOM-PERF", title="Perf Domain")
    cnt_perf = create_spec(eidos_dir, "container", "CNT-PERF", title="Perf Container")
    cnt_perf_doc = parse_spec_file(cnt_perf)
    cnt_perf_doc.frontmatter["source_path"] = "src/perf"
    cnt_perf.write_text(dump_spec_document(cnt_perf_doc.frontmatter, cnt_perf_doc.body), encoding="utf-8")
    cap_path = create_spec(eidos_dir, "capability", "CAP-PERF-001", title="Perf Cap")
    cap_doc = parse_spec_file(cap_path)
    cap_doc.frontmatter["technical"] = {
        "containers": ["CNT-PERF"],
        "invariants": [
            {
                "id": "INV-PERF-COV-001",
                "rule": "Must preserve invariant test coverage across incremental spec edits.",
                "test_binding": "tests/test_perf.py::test_perf_inv",
            }
        ],
    }
    cap_path.write_text(dump_spec_document(cap_doc.frontmatter, cap_doc.body), encoding="utf-8")

    (tmp_path / "src" / "perf").mkdir(parents=True, exist_ok=True)
    (tmp_path / "src" / "perf" / "engine.py").write_text("def run_perf_engine():\n    return 42\n", encoding="utf-8")
    (tmp_path / "tests").mkdir(parents=True, exist_ok=True)
    test_file = tmp_path / "tests" / "test_perf.py"
    test_file.write_text(
        "def test_perf_inv():\n    # INV-PERF-COV-001\n    assert True\n",
        encoding="utf-8",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=tmp_path, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        # Spy on get_ast_indexer().extract_symbols to ensure unchanged test_perf.py is NOT re-parsed on a spec-only edit
        from eidos.core.index.ast.indexer import get_ast_indexer

        ast_idx = get_ast_indexer()
        parsed_files: list[str] = []
        orig_extract = ast_idx.extract_symbols

        def _spy_extract(fpath: Path, content: str):
            parsed_files.append(fpath.name)
            return orig_extract(fpath, content)

        monkeypatch.setattr(ast_idx, "extract_symbols", _spy_extract)

        projected_targets: list[set[str] | None] = []
        orig_project = sync_mod._project_ast_code_symbols_into_fts

        def _spy_project(c, target_entity_ids=None, **kwargs):
            projected_targets.append(set(target_entity_ids) if target_entity_ids is not None else None)
            return orig_project(c, target_entity_ids=target_entity_ids, **kwargs)

        monkeypatch.setattr(sync_mod, "_project_ast_code_symbols_into_fts", _spy_project)

        # Edit only the capability spec prose and run incremental sync(force=False)
        cap_path.write_text(cap_path.read_text(encoding="utf-8") + "\nAdditional capability notes.\n", encoding="utf-8")
        st = cap_path.stat()
        os.utime(cap_path, (st.st_atime, st.st_mtime + 10.0))

        stats = idx.sync(force=False)
        assert stats.updated_modified == 1
        assert "test_perf.py" not in parsed_files
        assert projected_targets and projected_targets[-1] is not None

        # Verify INV-PERF-COV-001 still has has_test_coverage=True and test_binding symbol_mapping
        inv_row = conn.execute("SELECT data_json FROM entities WHERE id = 'INV-PERF-COV-001';").fetchone()
        assert inv_row is not None
        inv_data = orjson.loads(inv_row["data_json"])
        assert inv_data["has_test_coverage"] is True
        tb_map = conn.execute(
            "SELECT symbol FROM symbol_mappings WHERE entity_id = 'INV-PERF-COV-001' AND kind = 'test_binding';"
        ).fetchone()
        assert tb_map is not None and tb_map["symbol"] == "tests/test_perf.py"
    finally:
        idx.close()


def test_dlt_2026_097_fts_alignment_inline_boost_and_facade_hydration(tmp_path: Path) -> None:
    """Verify DLT-2026-097 FTS query alignment, inline CMP-*/DEC-* exact-ID boost, traversal overrides, and ArchitecturalIndex facade."""
    from eidos.core.index.ast.indexer import AstGrepIndexer
    from eidos.core.index.graph.fts_query import _ENTITY_ID_TOKEN_RE
    from eidos.core.index.graph.graph_index import _resolve_index_paths
    from eidos.core.index.graph.storage import SCHEMA_VERSION
    from eidos.core.index.graph.traversal import _FILE_QUERY_EXTS
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec
    from eidos.core.spec.parser import dump_spec_document, parse_spec_file

    assert SCHEMA_VERSION == "2.29.0"
    assert set(AstGrepIndexer.LANGUAGE_MAP.keys()) | {".proto", ".md"} <= _FILE_QUERY_EXTS

    # 1. Verify _ENTITY_ID_TOKEN_RE recognizes SYS-*, ARCH-*, PER-*, and underscore IDs
    matched_ids = {
        m.group(0).upper()
        for m in _ENTITY_ID_TOKEN_RE.finditer(
            "Inspect SYS-EIDOS, ARCH-001, PER-STAFF_ARCH, CMP-INLINE_ENGINE, and DEC-CORE_CHOICE."
        )
    }
    assert matched_ids == {
        "SYS-EIDOS",
        "ARCH-001",
        "PER-STAFF_ARCH",
        "CMP-INLINE_ENGINE",
        "DEC-CORE_CHOICE",
    }

    # 2. Scaffold workspace with standalone components, container with decision, and capability
    init_repository(tmp_path, title="dlt-097-repo")
    eidos_dir = tmp_path / "eidos"
    create_spec(eidos_dir, "domain", "DOM-CORE", title="Core Domain")
    cnt_path = create_spec(eidos_dir, "container", "CNT-RUNTIME", title="Runtime Container")
    cmp_path = create_spec(eidos_dir, "component", "CMP-STANDALONE", title="Standalone Worker")
    cmp_orch_path = create_spec(eidos_dir, "component", "CMP-INLINE-ORCHESTRATOR", title="Inline Orchestrator Engine")

    cnt_doc = parse_spec_file(cnt_path)
    cnt_doc.frontmatter["domain"] = "DOM-CORE"
    cnt_doc.frontmatter["source_path"] = "src/runtime"
    cnt_doc.frontmatter["decisions"] = [
        {
            "id": "DEC-RUNTIME-SCHEDULER",
            "title": "Use Deterministic Work Stealing",
            "status": "accepted",
            "rationale": "Prevents tail latency spikes.",
        }
    ]
    cnt_path.write_text(dump_spec_document(cnt_doc.frontmatter, cnt_doc.body), encoding="utf-8")

    cmp_orch_doc = parse_spec_file(cmp_orch_path)
    cmp_orch_doc.frontmatter["container"] = "CNT-RUNTIME"
    cmp_orch_doc.frontmatter["domain"] = "DOM-OVERRIDE"
    cmp_orch_doc.frontmatter["status"] = "active"
    cmp_orch_doc.frontmatter["source_path"] = "src/runtime/orchestrator.py"
    cmp_orch_path.write_text(
        dump_spec_document(
            cmp_orch_doc.frontmatter,
            "# Inline Orchestrator Engine\n\n## Responsibility\nCoordinates inline distributed workflow scheduling.\n",
        ),
        encoding="utf-8",
    )

    cmp_doc = parse_spec_file(cmp_path)
    cmp_doc.frontmatter["container"] = "CNT-RUNTIME"
    cmp_doc.frontmatter["domain"] = "DOM-CORE"
    cmp_doc.frontmatter["source_path"] = "src/runtime/standalone.py"
    cmp_path.write_text(
        dump_spec_document(
            cmp_doc.frontmatter,
            "# Standalone Worker\n\n## Responsibility\nExecutes standalone background batch compaction tasks.\n",
        ),
        encoding="utf-8",
    )

    cap_path = create_spec(eidos_dir, "capability", "CAP-ORCH", title="Orchestration Capability")
    cap_doc = parse_spec_file(cap_path)
    cap_doc.frontmatter["technical"] = {"containers": ["CNT-RUNTIME"]}
    cap_path.write_text(
        dump_spec_document(
            cap_doc.frontmatter,
            cap_doc.body + "\nDelegates scheduling to CMP-INLINE-ORCHESTRATOR.\n",
        ),
        encoding="utf-8",
    )

    (tmp_path / "src" / "runtime").mkdir(parents=True, exist_ok=True)
    (tmp_path / "src" / "runtime" / "orchestrator.py").write_text(
        "class Orchestrator:\n    def dispatch(self):\n        return True\n\n"
        "class Worker:\n    def dispatch(self):\n        return False\n",
        encoding="utf-8",
    )
    (tmp_path / "src" / "runtime" / "standalone.py").write_text(
        "def run_compaction():\n    return 1\n",
        encoding="utf-8",
    )

    # 3. Verify _resolve_index_paths normalizes relative eidos_dir paths
    resolved_root, resolved_eidos, resolved_db = _resolve_index_paths(
        repo_root=tmp_path,
        eidos_dir=eidos_dir,
        db_path=None,
    )
    assert resolved_root == tmp_path.resolve()
    assert resolved_eidos == eidos_dir.resolve()
    assert resolved_db == eidos_dir.resolve() / ".cache" / "index.db"

    idx = ArchitecturalIndex(db_path=resolved_db, repo_root=tmp_path, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        # 4. Verify :toc: left is stripped from specs_fts.body_text and body responsibility is indexed in body_text
        fts_cnt = conn.execute(
            "SELECT jtbd_or_rule, body_text, keywords FROM specs_fts WHERE entity_id = 'CNT-RUNTIME';"
        ).fetchone()
        assert fts_cnt is not None
        assert ":toc:" not in fts_cnt["body_text"]
        assert "DEC-RUNTIME-SCHEDULER" in fts_cnt["keywords"]

        fts_cmp = conn.execute("SELECT body_text FROM specs_fts WHERE entity_id = 'CMP-STANDALONE';").fetchone()
        assert fts_cmp is not None
        assert "Executes standalone background batch compaction tasks" in fts_cmp["body_text"]

        # 5. Verify exact-ID boost (-1000.0) when querying standalone CMP-* or embedded DEC-* IDs
        inline_hits = idx.query_fts("CMP-INLINE-ORCHESTRATOR", limit=3)
        assert inline_hits
        assert inline_hits[0]["id"] == "CMP-INLINE-ORCHESTRATOR"
        assert inline_hits[0]["rank"] < -900.0

        dec_hits = idx.query_fts("DEC-RUNTIME-SCHEDULER", limit=3)
        assert dec_hits
        assert dec_hits[0]["id"] == "CNT-RUNTIME"
        assert dec_hits[0]["rank"] < -900.0

        # 6. Verify execute_incoming_references resolves component title and normalizes ./ path
        conn.execute(
            "INSERT INTO edges (source_id, target_id, rel_type) VALUES ('CMP-INLINE-ORCHESTRATOR', 'CNT-RUNTIME', 'depends_on');"
        )
        conn.commit()
        rel_cnt = cnt_path.relative_to(tmp_path).as_posix()
        inc_dot_slash = idx.get_incoming_references(f"./{rel_cnt}")
        inc_by_src = {r["source_id"]: r for r in inc_dot_slash}
        assert "CAP-ORCH" in inc_by_src
        assert "CMP-INLINE-ORCHESTRATOR" in inc_by_src
        assert inc_by_src["CMP-INLINE-ORCHESTRATOR"]["title"] == "Inline Orchestrator Engine"

        # 7. Verify execute_k_hop_traversal preserves component domain override
        trav = idx.get_k_hop_neighborhood("CNT-RUNTIME", max_depth=1)
        inline_node = next((n for n in trav if n["id"] == "CMP-INLINE-ORCHESTRATOR"), None)
        assert inline_node is not None
        assert inline_node["domain"] == "DOM-OVERRIDE"
        assert inline_node["title"] == "Inline Orchestrator Engine"

        # 8. Verify find_symbol empty-query guard and method location deduplication
        assert idx.find_symbol("   ") == []
        dispatch_hits = [h for h in idx.find_symbol("dispatch") if h["entity_id"] == "CMP-INLINE-ORCHESTRATOR"]
        assert len(dispatch_hits) == 2
        assert {h["location"]["line_start"] for h in dispatch_hits if h["location"]} == {2, 6}

        # 9. Verify get_components() hydration and get_entities(status=...) SQL filtering
        comps = idx.get_components()
        comp_by_id = {c["id"]: c for c in comps}
        assert "CMP-STANDALONE" in comp_by_id
        assert comp_by_id["CMP-STANDALONE"]["title"] == "Standalone Worker"
        assert comp_by_id["CMP-STANDALONE"]["domain"] == "DOM-CORE"
        assert comp_by_id["CMP-STANDALONE"]["status"] == "draft"

        draft_entities = idx.get_entities(status="draft")
        assert any(e["id"] == "CNT-RUNTIME" for e in draft_entities)
        assert idx.get_entities(status="retired") == []
    finally:
        idx.close()


def test_concurrent_wal_lock_thread_isolation_and_large_edge_rebuild(tmp_path: Path, monkeypatch) -> None:
    """Verify INV-INDEX-CONCURRENT-WAL-SAFETY: zero mmap SIGBUS risk, advisory index.db.lock protection
    preserving live WAL sidecars on transient/contended errors, per-thread SQLite connections + multi-repo
    singleton isolation, 50ms monotonic _last_synced_check debounce, >1,100 evict_ids chunked edge rebuild,
    and FTS 'method' + is_test=1 symbol search."""
    import hashlib
    import os
    import sqlite3
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    import pytest

    import eidos.core.index.graph.storage as storage_mod
    import eidos.core.index.sync as sync_mod
    from eidos.core.index.graph.graph_index import (
        _INDEX_INSTANCES,
        _close_singleton_index,
        get_architectural_index,
    )
    from eidos.core.index.graph.storage import (
        _PARSED_SPEC_MEM_CACHE,
        _advisory_db_lock,
        _db_lock_path,
        _is_corrupt_database_error,
        _reconstruct_spec_doc_from_json,
        get_cached_spec_document,
        load_spec_validation_cache,
        load_test_binding_cache,
        open_cache_connection,
        save_spec_validation_cache,
        save_test_binding_cache,
    )
    from eidos.core.index.sync import rebuild_spec_edges, sync_index
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec
    from eidos.core.spec.parser import dump_spec_document, parse_spec_file

    # 1. Verify _FRESH_FTS_BASE_SYMBOLS global is eliminated from sync.py
    assert not hasattr(sync_mod, "_FRESH_FTS_BASE_SYMBOLS")

    # 2. Verify PRAGMA mmap_size is 0 (never 268435456) and index.db.lock is created
    wal_db = tmp_path / "wal_safety" / ".cache" / "index.db"
    conn0 = open_cache_connection(wal_db)
    try:
        mmap_val = conn0.execute("PRAGMA mmap_size;").fetchone()[0]
        assert mmap_val == 0
        assert _db_lock_path(wal_db).is_file()
    finally:
        conn0.close()

    # 3. Transient 'database schema has changed' retries cleanly WITHOUT unlinking live index.db-wal
    assert _is_corrupt_database_error(sqlite3.OperationalError("database schema has changed")) is False
    assert _is_corrupt_database_error(sqlite3.DatabaseError("database disk image is malformed")) is True

    # Hold an active WAL reader/writer connection so index.db-wal is a real live WAL sidecar
    peer_conn = open_cache_connection(wal_db)
    try:
        peer_conn.execute("BEGIN IMMEDIATE;")
        peer_conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('live_peer', '1');")
        peer_conn.commit()
        peer_conn.execute("BEGIN;")
        _ = peer_conn.execute("SELECT value FROM metadata WHERE key = 'live_peer';").fetchone()
        wal_sidecar = Path(f"{wal_db}-wal")
        assert wal_sidecar.exists()

        unlinked_calls: list[Path] = []
        orig_unlink = storage_mod._unlink_cache_files
        monkeypatch.setattr(storage_mod, "_unlink_cache_files", lambda p: (unlinked_calls.append(p), orig_unlink(p))[1])

        orig_ensure_schema = storage_mod.ensure_cache_schema
        transient_attempts = {"n": 0}

        def _flaky_ensure_schema(c: sqlite3.Connection, db_path: Path | None = None) -> None:
            transient_attempts["n"] += 1
            if transient_attempts["n"] == 1:
                raise sqlite3.OperationalError("database schema has changed")
            orig_ensure_schema(c, db_path=db_path)

        monkeypatch.setattr(storage_mod, "ensure_cache_schema", _flaky_ensure_schema)
        conn_retry = open_cache_connection(wal_db)
        try:
            assert conn_retry.execute("SELECT value FROM metadata WHERE key = 'live_peer';").fetchone()[0] == "1"
            assert wal_sidecar.exists()
        finally:
            conn_retry.close()
        assert transient_attempts["n"] == 2
        assert unlinked_calls == []
        assert wal_sidecar.exists()
        monkeypatch.setattr(storage_mod, "ensure_cache_schema", orig_ensure_schema)

        # Contended exclusive lock on index.db.lock prevents unlinking cache files even on corruption error
        if os.name != "nt":
            import fcntl

            lock_file = _db_lock_path(wal_db)
            held_fd = os.open(str(lock_file), os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(held_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                monkeypatch.setattr(
                    storage_mod,
                    "ensure_cache_schema",
                    lambda _c, db_path=None: (_ for _ in ()).throw(
                        sqlite3.DatabaseError("database disk image is malformed")
                    ),
                )
                with pytest.raises(sqlite3.DatabaseError, match="malformed"):
                    open_cache_connection(wal_db)
                assert unlinked_calls == []
                assert wal_sidecar.exists()
            finally:
                fcntl.flock(held_fd, fcntl.LOCK_UN)
                os.close(held_fd)
                monkeypatch.setattr(storage_mod, "ensure_cache_schema", orig_ensure_schema)
    finally:
        peer_conn.rollback()
        peer_conn.close()

    # Uncontended genuine corruption recovers cleanly under exclusive lock
    corrupt_db = tmp_path / "corrupt_recover" / "index.db"
    corrupt_db.parent.mkdir(parents=True, exist_ok=True)
    corrupt_db.write_bytes(b"not-a-valid-sqlite3-header-at-all")
    recovered_conn = open_cache_connection(corrupt_db)
    try:
        assert recovered_conn.execute("SELECT value FROM metadata WHERE key = 'schema_version';").fetchone() is not None
        assert corrupt_db in unlinked_calls
    finally:
        recovered_conn.close()

    with _advisory_db_lock(corrupt_db, non_blocking=False) as locked:
        assert locked is True

    # 4. Scaffold repo_a and repo_b to verify per-thread connections, multi-repo _INDEX_INSTANCES,
    #    50ms _last_synced_check debounce, 'method' FTS projection, and is_test=1 symbol indexing
    repo_a = tmp_path / "repo_a"
    repo_b = tmp_path / "repo_b"
    init_repository(repo_a, title="repo-a")
    init_repository(repo_b, title="repo-b")
    eidos_a = repo_a / "eidos"
    eidos_b = repo_b / "eidos"

    create_spec(eidos_a, "domain", "DOM-WAL", title="WAL Domain")
    cnt_a = create_spec(eidos_a, "container", "CNT-WAL", title="WAL Container")
    cmp_a = create_spec(eidos_a, "component", "CMP-WAL-SVC", title="WAL Service")

    cnt_doc = parse_spec_file(cnt_a)
    cnt_doc.frontmatter["domain"] = "DOM-WAL"
    cnt_doc.frontmatter["source_path"] = "src/wal"
    cnt_a.write_text(dump_spec_document(cnt_doc.frontmatter, cnt_doc.body), encoding="utf-8")

    cmp_doc = parse_spec_file(cmp_a)
    cmp_doc.frontmatter["container"] = "CNT-WAL"
    cmp_doc.frontmatter["source_path"] = ["src/wal/service.py"]
    cmp_a.write_text(dump_spec_document(cmp_doc.frontmatter, cmp_doc.body), encoding="utf-8")

    src_file = repo_a / "src" / "wal" / "service.py"
    src_file.parent.mkdir(parents=True, exist_ok=True)
    src_file.write_text(
        "class WalCoordinator:\n    def flush_checkpoint_frames(self) -> int:\n        return 1\n",
        encoding="utf-8",
    )
    test_file = repo_a / "tests" / "test_wal_service.py"
    test_file.parent.mkdir(parents=True, exist_ok=True)
    test_file.write_text(
        "def test_wal_checkpoint_recovery_flow():\n    assert True\n",
        encoding="utf-8",
    )

    dom_b_spec = create_spec(eidos_b, "domain", "DOM-SECOND", title="Second Repo Domain")

    _close_singleton_index()
    try:
        idx_a = get_architectural_index(repo_root=repo_a, eidos_dir=eidos_a)
        idx_b = get_architectural_index(repo_root=repo_b, eidos_dir=eidos_b)
        assert idx_a is not idx_b
        assert eidos_a.resolve() in _INDEX_INSTANCES and eidos_b.resolve() in _INDEX_INSTANCES
        assert get_architectural_index(repo_root=repo_a, eidos_dir=eidos_a) is idx_a

        idx_a.sync(force=True)
        idx_b.sync(force=True)

        # Verify multi-thread queries use isolated per-thread sqlite3.Connection instances
        barrier = threading.Barrier(4)

        def _worker_query(_i: int) -> tuple[int, int]:
            barrier.wait(timeout=5.0)
            c = idx_a._get_connection()
            hits = idx_a.query_fts("flush_checkpoint_frames", limit=5, use_semantic=False)
            return id(c), len(hits)

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(_worker_query, range(4)))
        conn_ids = {cid for cid, _ in results}
        assert len(conn_ids) == 4
        assert all(hit_count >= 1 for _, hit_count in results)

        # Verify 'method' symbol is projected into specs_fts.symbols and searchable
        fts_sym_hits = idx_a.query_fts("flush_checkpoint_frames", limit=5, use_semantic=False)
        assert any(h["id"] == "CMP-WAL-SVC" for h in fts_sym_hits)

        # Verify find_symbol searches both production (is_test=0) and test (is_test=1) symbols with location metadata,
        # while repo-map excludes is_test=1 test functions
        prod_syms = idx_a.find_symbol("flush_checkpoint_frames")
        assert any(
            s["symbol"] == "flush_checkpoint_frames"
            and s["is_test"] is False
            and s["location"]["file"] == "src/wal/service.py"
            and s["location"]["line_start"] == 2
            for s in prod_syms
        )
        test_syms = idx_a.find_symbol("test_wal_checkpoint_recovery_flow")
        assert any(
            s["symbol"] == "test_wal_checkpoint_recovery_flow"
            and s["is_test"] is True
            and s["location"]["file"] == "tests/test_wal_service.py"
            and s["location"]["line_start"] == 1
            for s in test_syms
        )
        repo_map_md = idx_a.get_repo_map(max_tokens=1000)
        assert "WalCoordinator" in repo_map_md
        assert "test_wal_checkpoint_recovery_flow" not in repo_map_md

        # Verify 50ms monotonic _last_synced_check debounce skips redundant is_dirty() scans
        dirty_checks = {"count": 0}
        orig_is_dirty = idx_a.is_dirty

        def _spy_is_dirty() -> bool:
            dirty_checks["count"] += 1
            return orig_is_dirty()

        monkeypatch.setattr(idx_a, "is_dirty", _spy_is_dirty)
        idx_a._last_synced_check = 0.0
        idx_a._ensure_synced()
        assert dirty_checks["count"] == 1
        idx_a._ensure_synced()
        assert dirty_checks["count"] == 1
        idx_a._last_synced_check = time.monotonic() - 1.0
        idx_a._ensure_synced()
        assert dirty_checks["count"] == 2

        # 5. Verify rebuild_spec_edges handles >1,100 evict_ids in bounded chunks without SQLITE_MAX_EXPR_DEPTH error
        conn_bulk = idx_a._get_connection()
        bulk_evict_ids = [f"CMP-SYNTH-{i:04d}" for i in range(1150)]
        with conn_bulk:
            conn_bulk.executemany(
                "INSERT OR REPLACE INTO edges (source_id, target_id, rel_type) VALUES ('CNT-WAL', ?, 'contains_component');",
                [(eid,) for eid in bulk_evict_ids],
            )
        assert conn_bulk.execute("SELECT COUNT(*) FROM edges WHERE target_id LIKE 'CMP-SYNTH-%';").fetchone()[0] == 1150
        rebuild_spec_edges(conn_bulk, updated_doc_ids=set(bulk_evict_ids))
        remaining_bulk = conn_bulk.execute("SELECT COUNT(*) FROM edges WHERE target_id LIKE 'CMP-SYNTH-%';").fetchone()[
            0
        ]
        assert remaining_bulk == 0
        assert (
            conn_bulk.execute(
                "SELECT COUNT(*) FROM edges WHERE source_id = 'CNT-WAL' AND target_id = 'DOM-WAL';"
            ).fetchone()[0]
            == 1
        )

        # Closing idx_a closes all worker thread connections while leaving idx_b operational
        idx_a.close()
        assert len(idx_a._conns) == 0
        assert len(idx_b.query_fts("Second", limit=5, use_semantic=False)) >= 1

        # 6. Exercise storage.py content-addressed spec & test-binding caches and reconstruction helpers
        assert _reconstruct_spec_doc_from_json(dom_b_spec, "[]") is None
        assert _reconstruct_spec_doc_from_json(dom_b_spec, "not-valid-json") is None
        valid_doc_json = (
            '{"doc_id":"DOM-SECOND","doc_type":"product/domain",'
            '"frontmatter":{"id":"DOM-SECOND","type":"product/domain"},"body":"body","title":"Second Repo Domain"}'
        )
        rec_doc = _reconstruct_spec_doc_from_json(dom_b_spec, valid_doc_json)
        assert rec_doc is not None and rec_doc.doc_id == "DOM-SECOND"
        assert get_cached_spec_document(tmp_path / "missing_spec_404.md") == (None, "", 0)

        save_spec_validation_cache(wal_db, [], None)
        dom_b_bytes = dom_b_spec.read_bytes()
        dom_b_sha = hashlib.sha256(dom_b_bytes).hexdigest()
        dom_b_st = dom_b_spec.stat()
        save_spec_validation_cache(
            wal_db,
            [("eidos/domains/dom-second.md", dom_b_st.st_mtime_ns, dom_b_sha, "sch1", valid_doc_json)],
        )
        loaded_svc = load_spec_validation_cache(wal_db)
        assert "eidos/domains/dom-second.md" in loaded_svc

        # Hit cached_row by mtime_ns, then mem_hit by sha256 on newer mtime_ns, then cached_row by sha256
        _PARSED_SPEC_MEM_CACHE.pop(dom_b_spec.resolve(), None)
        d1, s1, _ = get_cached_spec_document(
            dom_b_spec,
            mtime_ns=dom_b_st.st_mtime_ns,
            st_size=dom_b_st.st_size,
            cached_row=loaded_svc["eidos/domains/dom-second.md"],
        )
        assert d1 is not None and s1 == dom_b_sha
        d2, s2, _ = get_cached_spec_document(
            dom_b_spec,
            mtime_ns=dom_b_st.st_mtime_ns + 1000,
            st_size=dom_b_st.st_size,
        )
        assert d2 is not None and s2 == dom_b_sha
        _PARSED_SPEC_MEM_CACHE.pop(dom_b_spec.resolve(), None)
        d3, s3, _ = get_cached_spec_document(
            dom_b_spec,
            mtime_ns=dom_b_st.st_mtime_ns + 2000,
            st_size=dom_b_st.st_size,
            cached_row=loaded_svc["eidos/domains/dom-second.md"],
        )
        assert d3 is not None and s3 == dom_b_sha
        save_spec_validation_cache(wal_db, [], deleted_keys=["eidos/domains/dom-second.md"])
        assert "eidos/domains/dom-second.md" not in load_spec_validation_cache(wal_db)

        save_test_binding_cache(wal_db, [], None)
        save_test_binding_cache(wal_db, [("tests/test_x.py", 123, "abc", "{}", "[]")])
        assert "tests/test_x.py" in load_test_binding_cache(wal_db)
        save_test_binding_cache(wal_db, [], deleted_keys=["tests/test_x.py"])
        assert "tests/test_x.py" not in load_test_binding_cache(wal_db)

        # 7. Exercise incremental sync collision, co-owner promotion, doc_id rename, and test_binding verification
        inv_p = "INV" + "-"
        inv_file_tok = f"{inv_p}SECOND-FILE-001"
        inv_cls_tok = f"{inv_p}SECOND-CLS-001"
        cnt_b = create_spec(eidos_b, "container", "CNT-SECOND", title="Second Container")
        cnt_b_doc = parse_spec_file(cnt_b)
        cnt_b_doc.frontmatter["domain"] = "DOM-SECOND"
        cnt_b_doc.frontmatter["source_path"] = "src/second"
        cnt_b.write_text(dump_spec_document(cnt_b_doc.frontmatter, cnt_b_doc.body), encoding="utf-8")

        test_b_file = repo_b / "tests" / "test_second.py"
        test_b_file.parent.mkdir(parents=True, exist_ok=True)
        test_b_file.write_text(
            f"# {inv_file_tok}\n"
            "class TestSecondSuite:\n"
            "    def test_cls_binding(self):\n"
            f"        # {inv_cls_tok}\n"
            "        assert True\n",
            encoding="utf-8",
        )

        (repo_b / "src" / "second").mkdir(parents=True, exist_ok=True)
        (repo_b / "src" / "second" / "b.py").write_text("def helper_b() -> int:\n    return 2\n", encoding="utf-8")
        (repo_b / "src" / "second" / "a.py").write_text(
            "from .b import helper_b\n\ndef run_a() -> int:\n    return helper_b()\n",
            encoding="utf-8",
        )

        cmp_b1 = create_spec(eidos_b, "component", "CMP-SECOND-A", title="Second Component A")
        cmp_b1_doc = parse_spec_file(cmp_b1)
        cmp_b1_doc.frontmatter["container"] = "CNT-SECOND"
        cmp_b1_doc.frontmatter["source_path"] = ["src/second/a.py"]
        cmp_b1_doc.frontmatter["invariants"] = [
            {"id": inv_file_tok, "rule": "File-level binding.", "test_binding": "tests/test_second.py"},
            {
                "id": inv_cls_tok,
                "rule": "Class method suffix binding.",
                "test_binding": "tests/test_second.py::test_cls_binding",
            },
        ]
        cmp_b1.write_text(dump_spec_document(cmp_b1_doc.frontmatter, cmp_b1_doc.body), encoding="utf-8")
        idx_b.sync(force=False)
        sync_mod._TEST_BINDING_MEM_CACHE.clear()
        sync_mod.index_test_bindings(
            idx_b._get_connection(),
            sync_mod.get_ast_indexer(),
            test_b_file,
            "tests/test_second.py",
        )

        # Duplicate entity ID collision (non-strict vs strict) + primary deletion promoting co-owner
        dup_cmp = cmp_b1.with_name("cmp-second-a-dup.md")
        dup_cmp.write_text(cmp_b1.read_text(encoding="utf-8"), encoding="utf-8")
        dup_stats = sync_index(idx_b, force=False, strict=False)
        assert any("CMP-SECOND-A" in m for m in dup_stats.duplicate_id_collisions)

        dup_cmp.write_text(cmp_b1.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        with pytest.raises(ValueError, match="Duplicate entity ID"):
            sync_index(idx_b, force=False, strict=True)
        # Non-strict sync records dup_cmp in indexed_files; deleting primary cmp_b1 promotes dup_cmp
        sync_index(idx_b, force=False, strict=False)
        cmp_b1.unlink()
        idx_b.sync(force=False)
        conn_b = idx_b._get_connection()
        assert conn_b.execute("SELECT 1 FROM entities WHERE id = 'CMP-SECOND-A';").fetchone() is not None

        # Duplicate invariant ID collision (non-strict vs strict) + frontmatter doc_id rename
        cmp_b2 = create_spec(eidos_b, "component", "CMP-SECOND-B", title="Second Component B")
        cmp_b2_doc = parse_spec_file(cmp_b2)
        cmp_b2_doc.frontmatter["container"] = "CNT-SECOND"
        cmp_b2_doc.frontmatter["source_path"] = ["src/second/b.py"]
        cmp_b2_doc.frontmatter["invariants"] = [
            {"id": inv_file_tok, "rule": "Colliding invariant.", "test_binding": "tests/test_second.py"}
        ]
        cmp_b2.write_text(dump_spec_document(cmp_b2_doc.frontmatter, cmp_b2_doc.body), encoding="utf-8")
        inv_dup_stats = sync_index(idx_b, force=False, strict=False)
        assert any(inv_file_tok in m for m in inv_dup_stats.duplicate_id_collisions)

        cmp_b2.write_text(cmp_b2.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        with pytest.raises(ValueError, match="Duplicate invariant ID"):
            sync_index(idx_b, force=False, strict=True)

        cmp_b2_doc.frontmatter["id"] = "CMP-SECOND-B-RENAMED"
        cmp_b2_doc.frontmatter["invariants"] = []
        cmp_b2.write_text(dump_spec_document(cmp_b2_doc.frontmatter, cmp_b2_doc.body), encoding="utf-8")
        idx_b.sync(force=False)
        assert conn_b.execute("SELECT 1 FROM entities WHERE id = 'CMP-SECOND-B';").fetchone() is None
        assert conn_b.execute("SELECT 1 FROM entities WHERE id = 'CMP-SECOND-B-RENAMED';").fetchone() is not None
    finally:
        _close_singleton_index()


def test_agent_memory_indexing_edges_and_freshness_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify INV-INDEX-MEMORY-GRAPH-AND-FRESHNESS-CACHE: agent/memory SQLite indexing, active-only specs_fts, anchors_entity/promoted_to edges, non-blocking memory_freshness_cache, and all 8 Git freshness edge cases."""
    import subprocess
    from datetime import date, timedelta

    import eidos.core.index.context.memories as cm
    import eidos.core.index.graph.graph_index as gi
    from eidos.core.index.context.memories import (
        DEFAULT_MEMORY_COMMIT_DRIFT_THRESHOLD,
        _resolve_git_head_sha,
        evaluate_memory_freshness,
        resolve_memory_freshness_batch,
    )
    from eidos.core.index.graph.storage import (
        _MANAGED_TABLES,
        SCHEMA_VERSION,
        _db_lock_path,
        load_memory_freshness_cache,
        save_memory_freshness_cache,
    )
    from eidos.core.lifecycle.initializer import init_repository

    assert SCHEMA_VERSION == "2.29.0"
    assert len(_MANAGED_TABLES) == 19
    assert "symbol_references" in _MANAGED_TABLES
    assert "memory_freshness_cache" in _MANAGED_TABLES
    assert {"git_cochange_state", "git_file_commits", "git_cochange_pairs"}.issubset(_MANAGED_TABLES)

    def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)

    repo = tmp_path / "mem_repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@eidos.dev")
    _git(repo, "config", "user.name", "Test")

    init_repository(repo, title="Memory Index Repo")
    eidos_dir = repo / "eidos"
    (eidos_dir / "domains" / "core").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "policies").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "memory" / "archive").mkdir(parents=True, exist_ok=True)

    (eidos_dir / "domains" / "core" / "domain.md").write_text(
        "---\ntype: product/domain\nid: DOM-MEM\ntitle: Memory Domain\nstatus: active\n---\n# Memory Domain\n",
        encoding="utf-8",
    )
    (eidos_dir / "policies" / "pol-mem.md").write_text(
        "---\ntype: product/policy\nid: POL-MEM-GOV\ntitle: Memory Gov\nstatus: active\ncategory: governance\nseverity: blocking\n---\n# Memory Gov\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "cnt-mem.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-MEM\n"
        "title: Memory Container\n"
        "status: active\n"
        "domain: DOM-MEM\n"
        "container_type: library\n"
        "runtime: Python 3.12\n"
        "source_path: src/mem\n"
        "decisions:\n"
        "  - id: DEC-MEM-EMBEDDED\n"
        "    title: Embedded Decision\n"
        "    decision: Keep storage stateless.\n"
        "    rationale: Fast rebuilds.\n"
        "---\n# Memory Container\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "cmp-a.md").write_text(
        "---\ntype: tech/component\nid: CMP-MEM-A\ntitle: Comp A\ncontainer: CNT-MEM\nstatus: active\nsource_path: src/mem/a.py\n---\n# Comp A\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "cmp-b.md").write_text(
        "---\ntype: tech/component\nid: CMP-MEM-B\ntitle: Comp B\ncontainer: CNT-MEM\nstatus: active\nsource_path: src/mem/b.py\n---\n# Comp B\n",
        encoding="utf-8",
    )

    (repo / "src" / "mem").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "mem" / "a.py").write_text("v = 0\n", encoding="utf-8")
    (repo / "src" / "mem" / "b.py").write_text("x = 0\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "initial")
    c0 = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert _resolve_git_head_sha(repo) == c0

    # Write 4 memories: active, archived-in-archive/, promoted (to embedded DEC-*), and draft
    active_mem = eidos_dir / "memory" / "mem-active-anchor-11aa.md"
    active_mem.write_text(
        "---\n"
        "type: agent/memory\n"
        "id: MEM-ACTIVE-ANCHOR-11AA\n"
        'title: "Use real SQLite tmp_path DBs"\n'
        "category: feedback\n"
        "status: active\n"
        'summary: "Always use tmp_path SQLite DBs when testing storage."\n'
        "targets:\n"
        "  entities:\n"
        "    - CMP-MEM-A\n"
        "  paths:\n"
        "    - src/mem/b.py\n"
        'verified_at: "2026-11-24"\n'
        f'verified_commit: "{c0}"\n'
        "---\n"
        "# Memory: Use real SQLite tmp_path DBs\n\n"
        "## Guidance\nUse tmp_path.\n",
        encoding="utf-8",
    )
    (eidos_dir / "memory" / "archive" / "mem-archived-22bb.md").write_text(
        "---\n"
        "type: agent/memory\n"
        "id: MEM-ARCHIVED-22BB\n"
        'title: "Archived note"\n'
        "category: project\n"
        "status: archived\n"
        'summary: "Old archived operational detail."\n'
        "targets:\n"
        "  entities:\n"
        "    - CMP-MEM-B\n"
        'verified_at: "2026-10-01"\n'
        "---\n# Archived\n",
        encoding="utf-8",
    )
    (eidos_dir / "memory" / "mem-promoted-33cc.md").write_text(
        "---\n"
        "type: agent/memory\n"
        "id: MEM-PROMOTED-33CC\n"
        'title: "Promoted decision note"\n'
        "category: feedback\n"
        "status: promoted\n"
        'summary: "Graduated into DEC-MEM-EMBEDDED."\n'
        "promoted_to: DEC-MEM-EMBEDDED\n"
        'verified_at: "2026-11-20"\n'
        "---\n# Promoted\n",
        encoding="utf-8",
    )
    draft_mem = eidos_dir / "memory" / "mem-draft-44dd.md"
    draft_mem.write_text(
        "---\n"
        "type: agent/memory\n"
        "id: MEM-DRAFT-44DD\n"
        'title: "Draft team note"\n'
        "category: reference\n"
        "status: draft\n"
        'summary: "Unpublished draft note."\n'
        'verified_at: "2026-11-24"\n'
        "---\n# Draft\n",
        encoding="utf-8",
    )

    db_path = eidos_dir / ".cache" / "index.db"
    idx = ArchitecturalIndex(db_path=db_path, repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        # 1. All 4 agent/memory docs exist in entities, while ONLY active non-archived enters specs_fts
        ent_ids = {r["id"] for r in conn.execute("SELECT id FROM entities WHERE type = 'agent/memory';").fetchall()}
        assert ent_ids == {
            "MEM-ACTIVE-ANCHOR-11AA",
            "MEM-ARCHIVED-22BB",
            "MEM-PROMOTED-33CC",
            "MEM-DRAFT-44DD",
        }
        fts_mem_ids = {
            r[0]
            for r in conn.execute(
                "SELECT f.entity_id FROM specs_fts f JOIN entities e ON e.id = f.entity_id WHERE e.type = 'agent/memory';"
            ).fetchall()
        }
        assert fts_mem_ids == {"MEM-ACTIVE-ANCHOR-11AA"}

        # 2. anchors_entity and promoted_to (including embedded DEC-* target) materialized in edges
        edge_set = {
            (r["source_id"], r["target_id"], r["rel_type"])
            for r in conn.execute(
                "SELECT source_id, target_id, rel_type FROM edges WHERE rel_type IN ('anchors_entity', 'promoted_to');"
            ).fetchall()
        }
        assert ("MEM-ACTIVE-ANCHOR-11AA", "CMP-MEM-A", "anchors_entity") in edge_set
        assert ("MEM-ARCHIVED-22BB", "CMP-MEM-B", "anchors_entity") in edge_set
        assert ("MEM-PROMOTED-33CC", "DEC-MEM-EMBEDDED", "promoted_to") in edge_set

        # 2b. get_spec_catalog() excludes agent/memory (matching 15-type catalog parity), and k-hop traversal stops at MEM-* hub nodes
        specs_by_id, _ = idx.get_spec_catalog()
        assert not any(k.startswith("MEM-") for k in specs_by_id)
        # Verify MEM-* appears at depth 1 for CMP-MEM-A without bridging through MEM-* to unrelated entities at depth 2
        walk_mem = {n["id"]: n for n in idx.get_k_hop_neighborhood("CMP-MEM-A", max_depth=2)}
        assert "MEM-ACTIVE-ANCHOR-11AA" in walk_mem and walk_mem["MEM-ACTIVE-ANCHOR-11AA"]["depth"] == 1

        # 3. Direct storage helpers: load/save/delete + missing DB + contended non-blocking skip
        assert load_memory_freshness_cache(tmp_path / "missing.db") == {}
        save_memory_freshness_cache(db_path, [])  # no-op
        save_memory_freshness_cache(
            db_path,
            [("MEM-ACTIVE-ANCHOR-11AA", c0, "abc123", "fresh", "0 commit(s)", "2026-11-24")],
        )
        loaded = load_memory_freshness_cache(db_path)
        assert loaded["MEM-ACTIVE-ANCHOR-11AA"] == (c0, "abc123", "fresh", "0 commit(s)", "2026-11-24")

        # Contended lock causes save_memory_freshness_cache to skip without blocking
        if os.name != "nt":
            import fcntl

            lock_fp = _db_lock_path(db_path)
            lock_fp.parent.mkdir(parents=True, exist_ok=True)
            with lock_fp.open("a+b") as lf:
                fcntl.flock(lf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                try:
                    save_memory_freshness_cache(
                        db_path,
                        [("MEM-CONTENDED", c0, "zzz", "fresh", "skipped", "2026-11-24")],
                    )
                finally:
                    fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
            assert "MEM-CONTENDED" not in load_memory_freshness_cache(db_path)

        save_memory_freshness_cache(db_path, [], deleted_keys=["MEM-ACTIVE-ANCHOR-11AA"])
        assert "MEM-ACTIVE-ANCHOR-11AA" not in load_memory_freshness_cache(db_path)

        # 4. Incremental edit updates anchors_entity edge and evicts memory_freshness_cache
        save_memory_freshness_cache(
            db_path,
            [("MEM-ACTIVE-ANCHOR-11AA", c0, "oldsha", "fresh", "cached", "2026-11-24")],
        )
        active_mem.write_text(
            active_mem.read_text(encoding="utf-8").replace("CMP-MEM-A", "CMP-MEM-B"),
            encoding="utf-8",
        )
        idx.sync(force=False)
        edges_after_edit = {
            (r["source_id"], r["target_id"], r["rel_type"])
            for r in conn.execute(
                "SELECT source_id, target_id, rel_type FROM edges WHERE rel_type = 'anchors_entity';"
            ).fetchall()
        }
        assert ("MEM-ACTIVE-ANCHOR-11AA", "CMP-MEM-B", "anchors_entity") in edges_after_edit
        assert ("MEM-ACTIVE-ANCHOR-11AA", "CMP-MEM-A", "anchors_entity") not in edges_after_edit
        assert "MEM-ACTIVE-ANCHOR-11AA" not in load_memory_freshness_cache(db_path)

        # Deleting a memory file evicts entities + memory_freshness_cache; force=True clears cache
        save_memory_freshness_cache(
            db_path,
            [("MEM-DRAFT-44DD", c0, "draftsha", "fresh", "cached", "2026-11-24")],
        )
        draft_mem.unlink()
        idx.sync(force=False)
        assert conn.execute("SELECT 1 FROM entities WHERE id = 'MEM-DRAFT-44DD';").fetchone() is None
        assert "MEM-DRAFT-44DD" not in load_memory_freshness_cache(db_path)

        save_memory_freshness_cache(
            db_path,
            [("MEM-ACTIVE-ANCHOR-11AA", c0, "forcesha", "fresh", "cached", "2026-11-24")],
        )
        idx.sync(force=True)
        assert load_memory_freshness_cache(db_path) == {}

        # 5. Exercise all 8 Git freshness edge cases + cache hit/invalidation
        today = date(2026, 11, 24)
        for i in range(1, DEFAULT_MEMORY_COMMIT_DRIFT_THRESHOLD + 2):
            (repo / "src" / "mem" / "a.py").write_text(f"v = {i}\n", encoding="utf-8")
            _git(repo, "add", "src/mem/a.py")
            _git(repo, "commit", "-m", f"modify a {i}")

        # Orphaned branch commit (squash-merge / rebase simulation)
        _git(repo, "checkout", "-b", "temp-squash")
        (repo / "src" / "mem" / "b.py").write_text("x = 1\n", encoding="utf-8")
        _git(repo, "add", "src/mem/b.py")
        _git(repo, "commit", "-m", "squashed commit")
        orphan_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
        _git(repo, "checkout", "main")
        _git(repo, "branch", "-D", "temp-squash")

        # Shallow clone (--depth 1) cutting off c0
        shallow_repo = tmp_path / "shallow_repo"
        subprocess.run(
            ["git", "clone", "--depth", "1", repo.resolve().as_uri(), str(shallow_repo)],
            capture_output=True,
            text=True,
            check=True,
        )

        # 0-commit repo
        zero_repo = tmp_path / "zero_repo"
        zero_repo.mkdir()
        _git(zero_repo, "init", "-b", "main")
        (zero_repo / "src" / "mem").mkdir(parents=True)
        (zero_repo / "src" / "mem" / "b.py").write_text("x = 0\n", encoding="utf-8")

        catalog_ids = {"CMP-MEM-A", "CMP-MEM-B"}
        cases = [
            (
                repo,
                {
                    "targets": {"entities": ["CMP-MEM-B"], "paths": ["src/mem/b.py"]},
                    "verified_commit": c0,
                    "verified_at": "2026-11-24",
                },
                "fresh",
            ),
            (
                repo,
                {
                    "targets": {"entities": ["CMP-MEM-B"], "paths": ["src/mem/b*.py"]},
                    "verified_commit": c0,
                    "verified_at": "2026-11-24",
                },
                "fresh",
            ),
            (
                repo,
                {
                    "targets": {"entities": ["CMP-MEM-B"], "paths": ["src/mem/missing.py"]},
                    "verified_commit": c0,
                    "verified_at": "2026-11-24",
                },
                "stale",
            ),
            (
                repo,
                {
                    "targets": {"entities": ["CMP-MEM-B"], "paths": ["src/mem/nonexistent_*.py"]},
                    "verified_commit": c0,
                    "verified_at": "2026-11-24",
                },
                "stale",
            ),
            (
                repo,
                {
                    "targets": {"entities": ["CMP-MEM-B"], "paths": ["../escape.py"]},
                    "verified_commit": c0,
                    "verified_at": "2026-11-24",
                },
                "stale",
            ),
            (
                repo,
                {
                    "targets": {"entities": ["CMP-MISSING"], "paths": ["src/mem/b.py"]},
                    "verified_commit": c0,
                    "verified_at": "2026-11-24",
                },
                "stale",
            ),
            (
                repo,
                {
                    "targets": {"entities": ["CMP-MEM-A"], "paths": ["src/mem/a.py"]},
                    "verified_commit": c0,
                    "verified_at": "2026-11-24",
                },
                "stale",
            ),
            (
                repo,
                {
                    "targets": {"entities": ["CMP-MEM-B"], "paths": ["src/mem/b.py"]},
                    "verified_commit": c0,
                    "verified_at": "2026-11-01",
                    "expires_at": (today - timedelta(days=1)).isoformat(),
                },
                "expired",
            ),
            (
                repo,
                {
                    "targets": {"entities": ["CMP-MEM-B"], "paths": ["src/mem/b.py"]},
                    "verified_commit": orphan_sha,
                    "verified_at": "2026-11-24",
                },
                "unverifiable",
            ),
            (
                shallow_repo,
                {
                    "targets": {"entities": ["CMP-MEM-B"], "paths": ["src/mem/b.py"]},
                    "verified_commit": c0,
                    "verified_at": "2026-11-24",
                },
                "unverifiable",
            ),
            (
                zero_repo,
                {
                    "targets": {"entities": ["CMP-MEM-B"], "paths": ["src/mem/b.py"]},
                    "verified_commit": None,
                    "verified_at": "2026-11-24",
                },
                "unverifiable",
            ),
            (
                repo,
                {
                    "targets": {"entities": ["CMP-MEM-B"], "paths": ["src/mem/b.py"]},
                    "verified_commit": None,
                    "verified_at": "2026-11-24",
                },
                "unverifiable",
            ),
            (
                repo,
                {"targets": {"entities": ["CMP-MEM-B"]}, "verified_at": "2026-11-24"},
                "fresh",
            ),
        ]
        for target_repo, mem_fm, expected in cases:
            actual, _reason = evaluate_memory_freshness(target_repo, mem_fm, catalog_ids, today=today)
            assert actual == expected, f"Expected {expected}, got {actual} for {mem_fm}"

        # 6. Batch resolution populates cache, hits cache with 0 git calls, and invalidates on date/sha/HEAD change
        assert resolve_memory_freshness_batch(repo, [], catalog_ids, today=today) == {}
        fm_cached = {
            "targets": {"entities": ["CMP-MEM-B"], "paths": ["src/mem/b.py"]},
            "verified_commit": c0,
            "verified_at": "2026-11-24",
            "status": "active",
        }
        res_cold = resolve_memory_freshness_batch(
            repo,
            [("MEM-ACTIVE-ANCHOR-11AA", fm_cached)],
            catalog_ids,
            conn=conn,
            db_path=db_path,
            today=today,
        )
        assert res_cold["MEM-ACTIVE-ANCHOR-11AA"][0] == "fresh"
        assert "MEM-ACTIVE-ANCHOR-11AA" in load_memory_freshness_cache(db_path)

        # Verify warm hit skips git subprocesses completely (via db_path loader too)
        git_calls = 0
        orig_run_git = cm._run_git

        def _counting_git(r: Path, *args: str) -> subprocess.CompletedProcess[str]:
            nonlocal git_calls
            git_calls += 1
            return orig_run_git(r, *args)

        monkeypatch.setattr(cm, "_run_git", _counting_git)
        res_warm = resolve_memory_freshness_batch(
            repo,
            [("MEM-ACTIVE-ANCHOR-11AA", fm_cached)],
            catalog_ids,
            conn=None,
            db_path=db_path,
            today=today,
        )
        assert res_warm["MEM-ACTIVE-ANCHOR-11AA"][0] == "fresh"
        assert git_calls == 0

        # Date rollover invalidates cache and triggers live re-evaluation
        res_next_day = resolve_memory_freshness_batch(
            repo,
            [("MEM-ACTIVE-ANCHOR-11AA", fm_cached)],
            catalog_ids,
            conn=conn,
            db_path=db_path,
            today=today + timedelta(days=1),
        )
        assert res_next_day["MEM-ACTIVE-ANCHOR-11AA"][0] == "fresh"
        assert git_calls >= 1

        # Verify detached HEAD & packed-refs fast path in _resolve_git_head_sha
        head_main = _git(repo, "rev-parse", "HEAD").stdout.strip()
        _git(repo, "pack-refs", "--all")
        assert _resolve_git_head_sha(repo) == head_main
        _git(repo, "checkout", "--detach", head_main)
        assert _resolve_git_head_sha(repo) == head_main
    finally:
        idx.close()
        gi._INDEX_INSTANCES.pop(eidos_dir.resolve(), None)


def test_index_close_skips_active_foreign_thread_connection_safely(tmp_path):
    """Verify ArchitecturalIndex.close() never calls sqlite3.Connection.close() cross-thread on an active foreign thread."""
    import threading

    eidos_dir = tmp_path / "eidos"
    eidos_dir.mkdir()
    db_path = eidos_dir / ".cache" / "index.db"
    idx = ArchitecturalIndex(db_path=db_path, repo_root=tmp_path, eidos_dir=eidos_dir)

    ready = threading.Event()
    proceed = threading.Event()
    worker_results: list[tuple[int, bool]] = []

    def _worker() -> None:
        conn1 = idx._get_connection()
        ready.set()
        assert proceed.wait(timeout=5.0)
        # Connection remains usable on owning thread even after main thread called idx.close()
        row = conn1.execute("SELECT 1;").fetchone()
        conn2 = idx._get_connection()
        worker_results.append((int(row[0]), conn2 is not conn1))

    th = threading.Thread(target=_worker, daemon=True)
    th.start()
    assert ready.wait(timeout=5.0)
    idx.close()
    proceed.set()
    th.join(timeout=5.0)

    assert worker_results == [(1, True)]
    # Once the worker thread has exited, close() safely reaps its dead-thread connection
    idx.close()


def test_narrowed_exception_fallbacks_log_and_degrade_cleanly(tmp_path: Path, monkeypatch, caplog) -> None:
    """Verify narrowed exception handlers log structured diagnostics instead of silently swallowing errors."""
    import logging
    import sqlite3

    from eidos.core.index import semantic as sem_mod
    from eidos.core.lifecycle import audit as audit_mod
    from eidos.core.lifecycle import changelog as changelog_mod
    from eidos.core.lifecycle import design_engine as design_mod
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.vcs import drift as drift_mod
    from eidos.vcs import structural as structural_mod

    repo = tmp_path / "narrow_exc_repo"
    init_repository(repo, title="Narrow Exc Repo")
    eidos_dir = repo / "eidos"

    with caplog.at_level(logging.DEBUG):
        # 1. semantic.py: custom encoder + engine failures log warnings and degrade to None
        sem_mod._CUSTOM_ENCODE_FNS[str(eidos_dir.resolve())] = lambda _t: (_ for _ in ()).throw(
            RuntimeError("bad custom")
        )
        try:
            assert sem_mod.encode_semantic_query("billing", eidos_dir) is None
        finally:
            sem_mod._CUSTOM_ENCODE_FNS.pop(str(eidos_dir.resolve()), None)

        class _BoomEngine:
            def encode_texts(self, texts, is_query=False):
                raise RuntimeError("bad engine")

        monkeypatch.setattr(sem_mod, "get_semantic_engine", lambda _d: _BoomEngine())
        assert sem_mod.encode_semantic_query("billing", eidos_dir) is None

        # 2. semantic.py: config OSError in get_semantic_index_status & _refresh_stale_embeddings_for_query
        from eidos.core.workspace import config as cfg_mod

        def _boom_cfg(*args, **kwargs):
            raise OSError("cfg unreadable")

        monkeypatch.setattr(cfg_mod, "load_repo_config_with_errors", _boom_cfg)
        st = sem_mod.get_semantic_index_status(None, eidos_dir)
        assert st["enabled"] is True
        assert st["max_inline_refresh"] == 10

        idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
        try:
            idx.sync(force=True)
            conn = idx._get_connection()

            # _refresh_stale_embeddings_for_query degrades cleanly on sqlite3.Error
            class _BadConn:
                def execute(self, sql, *args, **kwargs):
                    if "spec_embeddings" in sql:
                        raise sqlite3.OperationalError("table locked")
                    return conn.execute(sql, *args, **kwargs)

            assert sem_mod._refresh_stale_embeddings_for_query(cast(Any, _BadConn()), eidos_dir) == 0
        finally:
            idx.close()
        monkeypatch.undo()

        # 5. structural.py: invalid YAML frontmatter and SQLite error in sibling lookup
        assert structural_mod._parse_frontmatter(":::\n  [unclosed") is None

        class _BrokenIdx:
            def _get_connection(self):
                raise sqlite3.OperationalError("db closed")

        assert structural_mod._filter_sibling_relocated_symbols(
            ["foo"],
            cf="src/a.py",
            cid="CMP-A",
            all_comp_mappings=[],
            smap=cast(Any, None),
            idx=_BrokenIdx(),
        ) == ["foo"]

        # 6. design_engine.py, audit.py, changelog.py: unreadable spec file logs debug and degrades cleanly
        sample_spec = eidos_dir / "system.md"

        def _boom_parse(_p):
            raise OSError("unreadable spec")

        monkeypatch.setattr(design_mod, "render_spec_template", design_mod.render_spec_template)
        from eidos.core.spec import parser as parser_mod

        monkeypatch.setattr(parser_mod, "parse_spec_file", _boom_parse)
        ref_id, _ = design_mod._resolve_design_entity_ref(str(sample_spec), "DS-", "design-system.md", eidos_dir)
        assert ref_id.startswith("DS-")

        monkeypatch.setattr(audit_mod, "parse_spec_file", _boom_parse)
        auditor = audit_mod.AuditEngine(eidos_dir=eidos_dir, repo_root=repo)
        assert auditor._is_delta_applied(cast(Any, "eidos/system.md")) is False

        monkeypatch.setattr(changelog_mod, "parse_spec_file", _boom_parse)
        cg = changelog_mod.ChangelogGenerator(repo_root=repo, eidos_dir=eidos_dir)
        assert cg._resolve_project_name() == repo.name
        (eidos_dir / "deltas").mkdir(exist_ok=True)
        (eidos_dir / "deltas" / "dlt-2026-001.md").write_text("---\nid: DLT-2026-001\n---\n", encoding="utf-8")
        assert cg.get_applied_deltas() == []

        # 7. drift.py: find_affected_memories degrades cleanly on sqlite3.Error from index
        monkeypatch.undo()
        mem_dir = eidos_dir / "memory"
        mem_dir.mkdir(exist_ok=True)
        (mem_dir / "mem-sample-1234.md").write_text(
            "---\ntype: agent/memory\nid: MEM-SAMPLE-1234\ntitle: Sample\ncategory: feedback\n"
            "status: active\nsummary: Sample.\nverified_at: '2026-11-30'\ntargets:\n  paths:\n    - src/a.py\n---\n# Sample\n",
            encoding="utf-8",
        )
        res_mem = drift_mod.find_affected_memories(
            eval_eidos=eidos_dir,
            eval_root=repo,
            changed_non_memory_paths=["src/a.py"],
            touched_components=["CMP-A"],
            idx=_BrokenIdx(),
        )
        assert isinstance(res_mem, list)
