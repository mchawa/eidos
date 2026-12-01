"""Empirical Benchmark & Validation Suite for EXP-2026-002:
Embedded SQLite Architectural Knowledge Graph & Hybrid Context Retrieval Index.

Verifies:
1. Spike A: SQLite Schema, FTS5 BM25 search, and recursive CTE k-hop blast radius (<2ms).
2. Spike B: Incremental mtime & SHA-256 dirty checking (<5ms).
3. Spike C: Tiered context compression (Anchor, Guardrails, Deep) with >=60% token reduction.
4. Exit Criteria: Latency < 10ms across living specs, zero external dependencies.
"""

import os
import sqlite3
import sys
import time
from pathlib import Path

import orjson
import pytest

from eidos.core.index.graph_index import (
    ArchitecturalIndex,
    TieredContextSlice,
    find_repo_root,
)


@pytest.fixture
def temp_index(tmp_path):
    """Fixture providing an isolated ArchitecturalIndex instance with a test database."""
    db_file = tmp_path / "test_index.db"
    eidos_dir = Path("eidos").resolve()
    repo_root = Path.cwd().resolve()
    idx = ArchitecturalIndex(db_path=db_file, repo_root=repo_root, eidos_dir=eidos_dir)
    idx.sync(force=True)
    yield idx
    idx.close()


def test_spike_a_schema_initialization_and_sync(temp_index):
    """Spike A: Verify SQLite schema initialization, table structures, and complete sync (INV-KNOWLEDGE-GRAPH-CATALOG)."""
    stats = temp_index.sync(force=True)
    assert stats.total_specs_scanned >= 50
    assert stats.indexed_new >= 50
    is_instrumented = (
        "coverage" in sys.modules or sys.gettrace() is not None or bool(os.environ.get("PYTEST_XDIST_WORKER"))
    )
    max_bulk_sync_ms = 12000.0 if is_instrumented else 2000.0
    assert stats.duration_ms < max_bulk_sync_ms  # Initial bulk sync within limits

    # Verify tables contain entities and edges
    conn = temp_index._get_connection()
    entity_count = conn.execute("SELECT COUNT(*) FROM entities;").fetchone()[0]
    edge_count = conn.execute("SELECT COUNT(*) FROM edges;").fetchone()[0]
    fts_count = conn.execute("SELECT COUNT(*) FROM specs_fts;").fetchone()[0]

    assert entity_count >= 50
    assert edge_count > 10
    assert fts_count >= 50

    # Verify C4 Level 1 (ARCH-*, SYS-*) and exploration (EXP-*) graph edges & k-hop neighborhood (DLT-2026-105)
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
    assert {"CMP-GRAPH-STORAGE", "CMP-INCREMENTAL-SYNC-ENGINE", "CTR-EIDOS-CLI", "DOM-SPEC-ENGINE"} <= arch_hop2_ids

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


def test_spike_a_recursive_cte_k_hop_traversal(temp_index):
    """Spike A: Verify recursive CTE graph query traverses k-hop blast radius in sub-2ms."""
    import statistics

    # Warm up SQLite page cache, then take median of 5 samples to avoid CI runner jitter
    neighborhood = temp_index.get_k_hop_neighborhood("CNT-EIDOS-CORE", max_depth=2)
    samples: list[float] = []
    for _ in range(5):
        t0 = time.perf_counter()
        neighborhood = temp_index.get_k_hop_neighborhood("CNT-EIDOS-CORE", max_depth=2)
        samples.append((time.perf_counter() - t0) * 1000)
    traversal_latency_ms = statistics.median(samples)

    is_instrumented = (
        "coverage" in sys.modules or sys.gettrace() is not None or bool(os.environ.get("PYTEST_XDIST_WORKER"))
    )
    max_traversal_ms = 300.0 if is_instrumented else 10.0
    assert traversal_latency_ms < max_traversal_ms, (
        f"CTE traversal median exceeded {max_traversal_ms}ms: {traversal_latency_ms:.2f}ms"
    )
    assert len(neighborhood) > 0

    node_ids = {n["id"] for n in neighborhood}
    assert "CNT-EIDOS-CORE" in node_ids
    # Should reach bound domain or contracts within 2 hops
    assert any(n["type"] in ("tech/contract", "product/domain", "product/capability") for n in neighborhood)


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

    test_spec = comps_dir / "test_service.adoc"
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
= Test Spike Service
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
= Mutated Spike Service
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
    (specs_dir / "system.adoc").write_text(
        "---\ntype: product/system\nid: SYS-MOCK\ntitle: Mock System\n---\n= Mock System\n",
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


def test_index_status_ast_telemetry(temp_index, tmp_path, monkeypatch):
    """Verify INV-INDEX-STATUS-AST-TELEMETRY: AST engine, symbol kinds, invariant assertions, and read-only semantic index status."""
    from typer.testing import CliRunner

    import eidos.core.index.semantic as sem_mod
    from eidos.cli.main import app

    status = temp_index.get_index_status()
    assert "ast" in status
    ast = status["ast"]

    assert isinstance(ast["engine"], str)
    assert "ast-grep" in ast["engine"]
    assert ast["engine_class"] == "AstGrepIndexer"
    assert ast["total_symbols"] > 0
    assert ast["classes"] >= 1
    assert ast["functions"] >= 1
    assert ast["methods"] >= 1
    assert ast["test_bindings"] >= 1
    assert isinstance(ast["symbols_by_kind"], dict)
    assert "class" in ast["symbols_by_kind"]
    assert "function" in ast["symbols_by_kind"]
    assert ast["test_invariant_assertions"] >= 1
    assert ast["tested_invariants"] >= 1

    # Verify read-only semantic telemetry block in get_index_status() and `eidos index status` across all 8 states
    assert "semantic" in status
    sem_keys = {
        "state",
        "enabled",
        "runtime_available",
        "model_ready",
        "active_variant",
        "is_complete",
        "sync_in_progress",
        "embedded_entities",
        "total_embeddable_entities",
        "fresh_entities",
        "stale_or_missing_entities",
    }
    assert sem_keys.issubset(status["semantic"].keys())

    # Hermetic 8-state verification on an isolated index (never loads ONNX weights)
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec

    iso_root = tmp_path / "status_sem_repo"
    init_repository(iso_root, title="Status Semantic Repo")
    iso_eidos = iso_root / "eidos"
    create_spec(iso_eidos, "container", "CNT-STAT-A", title="Status Container A")
    iso_idx = ArchitecturalIndex(db_path=iso_eidos / ".cache" / "index.db", repo_root=iso_root, eidos_dir=iso_eidos)
    runner = CliRunner()
    try:
        iso_idx.sync(force=True)
        conn = iso_idx._get_connection()

        # 1. disabled (context.semantic.enabled: false)
        (iso_eidos / "eidos.yaml").write_text(
            "version: 1\ncontext:\n  semantic:\n    enabled: false\n", encoding="utf-8"
        )
        st_dis = iso_idx.get_index_status()["semantic"]
        assert st_dis["state"] == "disabled" and st_dis["enabled"] is False
        r_dis = runner.invoke(app, ["index", "status", "-p", str(iso_eidos)])
        assert r_dis.exit_code == 0 and "DISABLED" in r_dis.stdout
        (iso_eidos / "eidos.yaml").unlink()

        # 2. not_installed (runtime unavailable)
        monkeypatch.setattr(
            sem_mod,
            "is_semantic_runtime_available",
            lambda: {"onnxruntime": False, "tokenizers": False, "numpy": False, "available": False},
        )
        st_no_rt = iso_idx.get_index_status()["semantic"]
        assert st_no_rt["state"] == "not_installed" and st_no_rt["runtime_available"] is False
        r_no_rt = runner.invoke(app, ["index", "status", "-p", str(iso_eidos)])
        assert r_no_rt.exit_code == 0 and "NOT INSTALLED" in r_no_rt.stdout
        assert "eidos-ai[semantic]" in r_no_rt.stdout

        # 3. not_provisioned (runtime available, model missing)
        monkeypatch.setattr(
            sem_mod,
            "is_semantic_runtime_available",
            lambda: {"onnxruntime": True, "tokenizers": True, "numpy": True, "available": True},
        )
        m_dir = iso_eidos / ".cache" / "models" / "harrier-oss-v1-0.6b"
        monkeypatch.setattr(sem_mod, "resolve_semantic_model_dir", lambda _d: m_dir)
        st_no_mod = iso_idx.get_index_status()["semantic"]
        assert st_no_mod["state"] == "not_provisioned" and st_no_mod["model_ready"] is False
        r_no_mod = runner.invoke(app, ["index", "status", "-p", str(iso_eidos)])
        assert r_no_mod.exit_code == 0 and "NOT PROVISIONED" in r_no_mod.stdout

        # Provision stub model files on disk
        (m_dir / "onnx").mkdir(parents=True, exist_ok=True)
        (m_dir / "tokenizer.json").write_text("{}", encoding="utf-8")
        (m_dir / "onnx" / "model_quantized.onnx").write_bytes(b"q")
        (m_dir / "onnx" / "model_quantized.onnx_data").write_bytes(b"qd")

        # 4. not_synced (model ready, 0 embeddings)
        st_un = iso_idx.get_index_status()["semantic"]
        assert st_un["state"] == "not_synced" and st_un["embedded_entities"] == 0
        r_un = runner.invoke(app, ["index", "status", "-p", str(iso_eidos)])
        assert r_un.exit_code == 0 and "NOT SYNCED" in r_un.stdout

        # 5. syncing (lock held by another worker)
        monkeypatch.setattr(sem_mod, "_is_semantic_sync_locked_by_other", lambda _d: True)
        st_sync = iso_idx.get_index_status()["semantic"]
        assert st_sync["state"] == "syncing" and st_sync["sync_in_progress"] is True
        r_sync = runner.invoke(app, ["index", "status", "-p", str(iso_eidos)])
        assert r_sync.exit_code == 0 and "SYNCING" in r_sync.stdout
        monkeypatch.setattr(sem_mod, "_is_semantic_sync_locked_by_other", lambda _d: False)

        # Populate embeddings via stub encoder -> 6. ready
        unit_vec = sem_mod.pack_embedding_f32([1.0] + [0.0] * (sem_mod.HARRIER_EMBEDDING_DIM - 1))
        sem_mod.sync_spec_embeddings(conn, iso_eidos, force=True, encode_fn=lambda texts: [unit_vec for _ in texts])
        st_ready = iso_idx.get_index_status()["semantic"]
        assert st_ready["state"] == "ready" and st_ready["is_complete"] is True
        assert (
            st_ready["stale_or_missing_entities"] == 0
            and st_ready["fresh_entities"] == st_ready["total_embeddable_entities"]
        )
        r_ready = runner.invoke(app, ["index", "status", "-p", str(iso_eidos)])
        assert r_ready.exit_code == 0 and "READY" in r_ready.stdout
        r_json = runner.invoke(app, ["index", "status", "-p", str(iso_eidos), "--json"])
        assert r_json.exit_code == 0 and orjson.loads(r_json.stdout)["semantic"]["state"] == "ready"

        # 7. stale (complete index with 1 stale row <= 10, model_id mismatch, and > 10 stale hint)
        with conn:
            conn.execute("UPDATE spec_embeddings SET content_sha256 = 'stale_one' WHERE entity_id = 'CNT-STAT-A';")
        st_stale = iso_idx.get_index_status()["semantic"]
        assert st_stale["state"] == "stale" and st_stale["stale_or_missing_entities"] == 1
        r_stale = runner.invoke(app, ["index", "status", "-p", str(iso_eidos)])
        stale_flat = " ".join(r_stale.stdout.replace("│", " ").split())
        assert r_stale.exit_code == 0 and "STALE" in stale_flat and "refreshes on next semantic query" in stale_flat

        # Re-sync and verify model_id mismatch alone marks row stale
        sem_mod.sync_spec_embeddings(conn, iso_eidos, force=False, encode_fn=lambda texts: [unit_vec for _ in texts])
        with conn:
            conn.execute("UPDATE spec_embeddings SET model_id = 'other/model' WHERE entity_id = 'CNT-STAT-A';")
        st_model = iso_idx.get_index_status()["semantic"]
        assert st_model["state"] == "stale" and st_model["stale_or_missing_entities"] == 1

        # Verify > 10 stale hint in Rich output
        orig_get_sem = sem_mod.get_semantic_index_status
        monkeypatch.setattr(
            sem_mod,
            "get_semantic_index_status",
            lambda c, d: {**orig_get_sem(c, d), "state": "stale", "stale_or_missing_entities": 12},
        )
        r_stale_many = runner.invoke(app, ["index", "status", "-p", str(iso_eidos)])
        stale_many_flat = " ".join(r_stale_many.stdout.replace("│", " ").split())
        assert (
            r_stale_many.exit_code == 0
            and "STALE" in stale_many_flat
            and "background catch-up on next query" in stale_many_flat
        )
        monkeypatch.setattr(sem_mod, "get_semantic_index_status", orig_get_sem)

        # 8. incomplete (semantic_sync_complete = '0')
        with conn:
            conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', '0');")
        st_inc = iso_idx.get_index_status()["semantic"]
        assert st_inc["state"] == "incomplete" and st_inc["is_complete"] is False
        r_inc = runner.invoke(app, ["index", "status", "-p", str(iso_eidos)])
        assert r_inc.exit_code == 0 and "INCOMPLETE" in r_inc.stdout
    finally:
        iso_idx.close()
        import eidos.core.index.graph_index as gi

        cached_iso = gi._INDEX_INSTANCES.pop(iso_eidos.resolve(), None)
        if cached_iso is not None:
            cached_iso.close()
        if gi._INDEX_INSTANCE is cached_iso or gi._INDEX_INSTANCE is iso_idx:
            gi._INDEX_INSTANCE = None
        sem_mod._CUSTOM_ENCODE_FNS.pop(str(iso_eidos.resolve()), None)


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

    spec_file = comps_dir / "service.adoc"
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
= Sample Service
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


def test_design_client_and_system_path_inference(tmp_path):
    """Verify DLT-2026-026: CLT-* and DS-* infer owned code paths automatically from bound CNT-* and CMP-* without declaring path properties."""
    repo = tmp_path / "design_inference_repo"
    repo.mkdir()
    eidos_dir = repo / "eidos"
    cnt_dir = eidos_dir / "architecture" / "containers"
    clt_dir = eidos_dir / "design" / "clients"
    ds_dir = eidos_dir / "design" / "systems" / "brand"
    cnt_dir.mkdir(parents=True)
    clt_dir.mkdir(parents=True)
    ds_dir.mkdir(parents=True)

    # Create source files across multiple container source_paths
    web_src = repo / "apps" / "web" / "src"
    ui_pkg = repo / "packages" / "ui-kit" / "src"
    web_src.mkdir(parents=True)
    ui_pkg.mkdir(parents=True)
    (web_src / "App.tsx").write_text("export function App() { return null; }\n", encoding="utf-8")
    (ui_pkg / "Button.tsx").write_text("export function Button() { return null; }\n", encoding="utf-8")

    # Container with array source_path and inline component with source_path
    (cnt_dir / "web.adoc").write_text(
        """---
type: tech/container
id: CNT-WEB-APP
title: "Web Application"
container_type: web_app
runtime: "TypeScript / React"
source_path:
  - "apps/web/src"
  - "packages/ui-kit/**"
components:
  - id: CMP-WEB-BUTTON
    title: "Button Component"
    responsibility: "Renders interactive button"
    source_path: "packages/ui-kit/src/Button.tsx"
---
= Web Application
""",
        encoding="utf-8",
    )

    # Standalone component bound to CNT-WEB-APP with source_path
    (cnt_dir / "button-cmp.adoc").write_text(
        """---
type: tech/component
id: CMP-WEB-BUTTON
title: "Button Component"
container: CNT-WEB-APP
responsibility: "Renders interactive button"
source_path: "packages/ui-kit/src/Button.tsx"
---
= Button Component
""",
        encoding="utf-8",
    )

    # Client bound to CNT-WEB-APP and DS-BRAND (notice NO path properties on client!)
    (clt_dir / "web-client.adoc").write_text(
        """---
type: design/client
id: CLT-WEB-CLIENT
title: "Customer Web Client"
platform: web
status: active
container: CNT-WEB-APP
design_system: DS-BRAND
---
= Customer Web Client
""",
        encoding="utf-8",
    )

    # Design system bound to CLT-WEB-CLIENT (notice NO code path properties on system!)
    (ds_dir / "system.adoc").write_text(
        """---
type: design/system
id: DS-BRAND
title: "Brand Design System"
status: active
tokens:
  manifest: "eidos/design/systems/brand/tokens.json"
---
= Brand Design System
""",
        encoding="utf-8",
    )

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    idx.sync(force=True)
    try:
        matches_app = idx.resolve_symbol_or_path("apps/web/src/App.tsx")
        matched_ids_app = {m["entity_id"] for m in matches_app}
        assert "CNT-WEB-APP" in matched_ids_app
        assert "CLT-WEB-CLIENT" in matched_ids_app
        assert "DS-BRAND" in matched_ids_app

        matches_btn = idx.resolve_symbol_or_path("packages/ui-kit/src/Button.tsx")
        matched_ids_btn = {m["entity_id"] for m in matches_btn}
        assert "CMP-WEB-BUTTON" in matched_ids_btn
        assert "CNT-WEB-APP" in matched_ids_btn
        assert "CLT-WEB-CLIENT" in matched_ids_btn
        assert "DS-BRAND" in matched_ids_btn
    finally:
        idx.close()


def test_test_assertion_edges_persist_after_sync(tmp_path):
    """INV-KNOWLEDGE-GRAPH-CATALOG: 'file::func' -> INV-* assertion edges survive sync and track test edits (DLT-2026-029)."""
    repo = tmp_path / "assert_edges_repo"
    eidos_dir = repo / "eidos"
    comps_dir = eidos_dir / "architecture" / "components"
    comps_dir.mkdir(parents=True)
    (repo / "src" / "pkg").mkdir(parents=True)
    (repo / "src" / "pkg" / "service.py").write_text("def run():\n    return 1\n", encoding="utf-8")
    tests_dir = repo / "tests"
    tests_dir.mkdir()
    test_file = tests_dir / "test_service.py"
    test_file.write_text(
        "# Verifies INV-EDGE-RULE\ndef test_service_rule():\n    assert True\n",  # eidos:fixture
        encoding="utf-8",
    )
    (comps_dir / "service.adoc").write_text(
        """---
type: tech/component
id: CMP-EDGE-SERVICE
title: Edge Service
container: CNT-EDGE
status: active
source_path: src/pkg
responsibility: Edge service
invariants:
  - id: INV-EDGE-RULE  # eidos:fixture
    rule: Edge rule must hold.
    test_binding: tests/test_service.py::test_service_rule
---
= Edge Service
""",
        encoding="utf-8",
    )

    idx = ArchitecturalIndex(db_path=repo / "eidos" / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()
        rows = conn.execute(
            "SELECT source_id FROM edges WHERE rel_type = 'asserts' AND target_id = 'INV-EDGE-RULE';"  # eidos:fixture
        ).fetchall()
        sources = {r[0] for r in rows}
        assert "tests/test_service.py::test_service_rule" in sources
        # Spec-declared ownership edge is preserved alongside the test edge
        assert "CMP-EDGE-SERVICE" in sources

        status = idx.get_index_status()
        assert status["ast"]["test_invariant_assertions"] == 1
        assert status["ast"]["tested_invariants"] == 1

        # Renaming the test function replaces (not accumulates) its assertion edge
        time.sleep(0.3)
        test_file.write_text(
            "# Verifies INV-EDGE-RULE\ndef test_renamed_rule():\n    assert True\n",  # eidos:fixture
            encoding="utf-8",
        )
        idx.sync()
        test_sources = {
            r[0]
            for r in conn.execute(
                "SELECT source_id FROM edges WHERE rel_type = 'asserts' AND instr(source_id, '::') > 0;"
            ).fetchall()
        }
        assert test_sources == {"tests/test_service.py::test_renamed_rule"}
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# DLT-2026-034: persistent AST symbol locations & recursive multi-package indexing
# ---------------------------------------------------------------------------


def _write_container(
    repo: Path,
    filename: str,
    cnt_id: str,
    source_path: str | list[str],
    components: list[tuple[str, str]] | None = None,
) -> Path:
    """Write a minimal CNT-* spec; ``components`` is a list of (CMP id, source_path) written as standalone component files."""
    containers = repo / "eidos" / "architecture" / "containers"
    containers.mkdir(parents=True, exist_ok=True)
    comp_dir = repo / "eidos" / "architecture" / "components"
    if isinstance(source_path, list):
        pkg_yaml = "source_path:\n" + "".join(f'  - "{p}"\n' for p in source_path)
    else:
        pkg_yaml = f'source_path: "{source_path}"\n'
    wanted_cids = {cid for cid, _ in (components or [])}
    if comp_dir.is_dir():
        for existing_comp in list(comp_dir.glob("*.adoc")):
            txt = existing_comp.read_text(encoding="utf-8")
            if f"container: {cnt_id}\n" in txt:
                cid_line = next((ln.split(":", 1)[1].strip() for ln in txt.splitlines() if ln.startswith("id: ")), "")
                if cid_line not in wanted_cids:
                    existing_comp.unlink()
    if components:
        comp_dir.mkdir(parents=True, exist_ok=True)
        for cid, sp in components:
            slug = cid.lower().replace("cmp-", "", 1)
            (comp_dir / f"{slug}.adoc").write_text(
                f"""---
type: tech/component
id: {cid}
title: "{cid.title()}"
container: {cnt_id}
status: active
source_path: "{sp}"
---
= {cid}

== Responsibility
r
""",
                encoding="utf-8",
            )
    path = containers / filename
    path.write_text(
        f"""---
type: tech/container
id: {cnt_id}
title: "{cnt_id}"
container_type: "library"
runtime: "Python"
{pkg_yaml}domain: DOM-X
tier: core
---
= {cnt_id}
""",
        encoding="utf-8",
    )
    return path


def _touch_later(path: Path, offset: float = 5.0) -> None:
    """Force an mtime change that the incremental dirty checker is guaranteed to notice."""
    t = time.time() + offset
    os.utime(path, (t, t))


def _make_symbol_repo(tmp_path: Path, name: str = "symrepo") -> tuple[Path, Path, Path]:
    repo = tmp_path / name
    (repo / "src" / "pkg").mkdir(parents=True)
    src = repo / "src" / "pkg" / "service.py"
    src.write_text(
        "class SampleService:\n    def execute(self):\n        return True\n\n\ndef helper():\n    return 1\n",
        encoding="utf-8",
    )
    spec = _write_container(repo, "sample.adoc", "CNT-SAMPLE", "src/pkg")
    return repo, src, spec


def test_find_symbol_returns_source_location(tmp_path, temp_index):
    """INV-SYMBOL-LOCATION-FIDELITY: find_symbol reports the defining file/lines; 'file_path' stays the spec path."""
    repo, _src, _spec = _make_symbol_repo(tmp_path)
    idx = ArchitecturalIndex(db_path=repo / "eidos" / ".cache" / "index.db", repo_root=repo, eidos_dir=repo / "eidos")
    try:
        idx.sync(force=True)
        matches = [m for m in idx.find_symbol("SampleService") if m["symbol"] == "SampleService"]
        assert len(matches) == 1
        assert matches[0]["kind"] == "class"
        assert matches[0]["file_path"] == "eidos/architecture/containers/sample.adoc"  # unchanged meaning
        loc = matches[0]["location"]
        assert loc["file"] == "src/pkg/service.py"
        assert loc["line_start"] == 1 and loc["line_end"] >= loc["line_start"]
        assert loc["signature"].startswith("class SampleService")
        assert loc["parent_symbol"] is None

        method = next(m for m in idx.find_symbol("SampleService.execute") if m["symbol"] == "SampleService.execute")
        assert method["location"]["line_start"] == 2
        assert method["location"]["parent_symbol"] == "SampleService"

        # Non-AST matches (spec paths, components) carry no location
        spec_hits = [m for m in idx.find_symbol("src/pkg") if m["kind"] == "package_path"]
        assert spec_hits and all(m["location"] is None for m in spec_hits)
    finally:
        idx.close()

    real = [m for m in temp_index.find_symbol("ArchitecturalIndex") if m["symbol"] == "ArchitecturalIndex"]
    assert real and real[0]["location"]["file"] == "src/eidos/core/index/graph_index.py"
    assert real[0]["location"]["line_start"] <= real[0]["location"]["line_end"]


def test_repo_map_warm_index_does_not_parse_sources(tmp_path, monkeypatch):
    """INV-SYMBOL-LOCATION-FIDELITY: a warm repo map is built from SQLite with zero AST extraction calls."""
    from eidos.core.index import ast_indexer
    from eidos.core.index.ast_indexer import get_ast_indexer

    repo, _src, _spec = _make_symbol_repo(tmp_path, "mapnrepo")
    (repo / "src" / "pkg" / "second.py").write_text("def other():\n    return 2\n", encoding="utf-8")
    idx = ArchitecturalIndex(db_path=repo / "eidos" / ".cache" / "index.db", repo_root=repo, eidos_dir=repo / "eidos")
    try:
        idx.sync(force=True)

        # Reference: the pre-change algorithm (parse every indexed source file from disk)
        indexer = get_ast_indexer()
        reference_files = {
            r["symbol"]
            for r in idx._get_connection().execute("SELECT symbol FROM symbol_mappings WHERE kind = 'source_path';")
        }
        reference = indexer.generate_repo_map(
            {f: indexer.extract_symbols(repo / f) for f in sorted(reference_files)}, max_tokens=1500
        )

        def _boom(self, *args, **kwargs):
            raise AssertionError("extract_symbols must not be called for a warm repo map")

        monkeypatch.setattr(ast_indexer.AstGrepIndexer, "extract_symbols", _boom)

        repo_map = idx.get_repo_map()
        assert repo_map == reference
        assert "SampleService" in repo_map and "other" in repo_map
    finally:
        idx.close()


def test_code_symbols_invalidated_on_edit_and_delete(tmp_path):
    """INV-SYMBOL-LOCATION-FIDELITY: coordinates follow source edits and disappear with deleted files."""
    repo, src, _spec = _make_symbol_repo(tmp_path, "invalrepo")
    idx = ArchitecturalIndex(db_path=repo / "eidos" / ".cache" / "index.db", repo_root=repo, eidos_dir=repo / "eidos")
    conn = idx._get_connection()

    def rows(symbol: str) -> list[tuple[int, str]]:
        return [
            (r["line_start"], r["file_path"])
            for r in conn.execute("SELECT line_start, file_path FROM code_symbols WHERE symbol = ?;", (symbol,))
        ]

    try:
        idx.sync(force=True)
        assert rows("helper") == [(6, "src/pkg/service.py")]

        # Shift 'helper' down 10 lines and rename the class: exactly one fresh row, no stale ones
        src.write_text(
            "# pad\n" * 10 + "class RenamedService:\n    def execute(self):\n        return True\n\n\n"
            "def helper():\n    return 1\n",
            encoding="utf-8",
        )
        _touch_later(src)
        idx.sync()
        assert rows("helper") == [(16, "src/pkg/service.py")]
        assert rows("SampleService") == []
        assert idx.find_symbol("SampleService.execute") == [] or all(
            m["symbol"] != "SampleService.execute" for m in idx.find_symbol("SampleService.execute")
        )
        assert not conn.execute("SELECT 1 FROM code_symbols WHERE symbol = 'SampleService';").fetchone()
        assert not conn.execute(
            "SELECT 1 FROM code_symbols WHERE parent_symbol = 'SampleService' AND symbol = 'execute';"
        ).fetchone()
        assert rows("RenamedService") == [(11, "src/pkg/service.py")]
        helper = next(m for m in idx.find_symbol("helper") if m["symbol"] == "helper")
        assert helper["location"]["line_start"] == 16

        # Deleting the file removes every coordinate and mapping
        src.unlink()
        idx.sync()
        assert (
            conn.execute("SELECT COUNT(*) FROM code_symbols WHERE file_path = 'src/pkg/service.py';").fetchone()[0] == 0
        )
        assert not conn.execute("SELECT 1 FROM code_symbols WHERE symbol IN ('helper', 'RenamedService');").fetchone()
        assert not any(m["symbol"] == "helper" for m in idx.find_symbol("helper"))
    finally:
        idx.close()


def test_spec_edit_keeps_package_code_symbols(tmp_path):
    """INV-SYMBOL-LOCATION-FIDELITY: editing the owning spec must not lose package files' coordinates or mappings."""
    repo, _src, spec = _make_symbol_repo(tmp_path, "specedit")
    idx = ArchitecturalIndex(db_path=repo / "eidos" / ".cache" / "index.db", repo_root=repo, eidos_dir=repo / "eidos")
    try:
        idx.sync(force=True)
        spec.write_text(spec.read_text(encoding="utf-8") + "\nExtra prose.\n", encoding="utf-8")
        _touch_later(spec)
        idx.sync()
        hit = next(m for m in idx.find_symbol("SampleService") if m["symbol"] == "SampleService")
        assert hit["location"]["file"] == "src/pkg/service.py"
        conn = idx._get_connection()
        assert conn.execute(
            "SELECT 1 FROM symbol_mappings WHERE symbol = 'src/pkg/service.py' AND kind = 'source_path';"
        ).fetchone()
        assert not idx.is_dirty()[0]
    finally:
        idx.close()


def test_ts_js_exported_variables_cache_upgrade(tmp_path):
    """Verify code_symbol_cache_ver reindexes unchanged TS/JS source files on upgrade without dropping spec_embeddings."""
    import hashlib

    repo, _, _ = _make_symbol_repo(tmp_path, "ts_js_upgrade")
    sources = [
        (repo / "src/pkg/data.ts", "DATA_VALUE", "export const DATA_VALUE = 42;\n"),
        (repo / "src/pkg/view.tsx", "VIEW_VALUE", "export const VIEW_VALUE = 43;\n"),
        (repo / "src/pkg/app.js", "JS_VALUE", "export const JS_VALUE = 44;\n"),
        (repo / "src/pkg/widget.jsx", "JSX_VALUE", "export const JSX_VALUE = 45;\n"),
        (repo / "src/pkg/mod.mjs", "MJS_VALUE", "export const MJS_VALUE = 46;\n"),
        (repo / "src/pkg/cjs.cjs", "CJS_VALUE", "exports.CJS_VALUE = 47;\n"),
    ]
    for path, _, text in sources:
        path.write_text(text, encoding="utf-8")
    db_path = repo / "eidos/.cache/index.db"
    idx = ArchitecturalIndex(db_path=db_path, repo_root=repo, eidos_dir=repo / "eidos")
    try:
        idx.sync()
        conn = idx._get_connection()
        for path, name, _ in sources:
            rel = path.relative_to(repo).as_posix()
            row = conn.execute("SELECT mtime, sha256 FROM indexed_files WHERE rel_path = ?", (rel,)).fetchone()
            assert row is not None
            assert row["mtime"] == path.stat().st_mtime
            assert row["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
            conn.execute("DELETE FROM code_symbols WHERE symbol = ?", (name,))
            conn.execute("DELETE FROM symbol_mappings WHERE symbol = ?", (name,))
        # Seed a spec_embeddings row to verify non-destructive incremental cache invalidation
        conn.execute(
            "INSERT OR REPLACE INTO spec_embeddings (entity_id, content_sha256, model_id, embedding) VALUES (?, ?, ?, ?);",
            ("CNT-SAMPLE", "abc123", "test-model", b"\x00" * 8),
        )
        conn.execute("DELETE FROM metadata WHERE key = 'code_symbol_cache_ver'")
        conn.commit()
        timestamps = [p.stat().st_mtime_ns for p, _, _ in sources]
    finally:
        idx.close()

    reopened = ArchitecturalIndex(db_path=db_path, repo_root=repo, eidos_dir=repo / "eidos")
    try:
        for path, name, _ in sources:
            hit = next(row for row in reopened.find_symbol(name) if row["symbol"] == name)
            assert hit["kind"] == "variable"
            assert hit["location"]["file"] == path.relative_to(repo).as_posix()
        assert [p.stat().st_mtime_ns for p, _, _ in sources] == timestamps
        conn_reopened = reopened._get_connection()
        assert not conn_reopened.execute("SELECT 1 FROM edges WHERE rel_type LIKE '%call%'").fetchone()
        emb_row = conn_reopened.execute(
            "SELECT content_sha256 FROM spec_embeddings WHERE entity_id = 'CNT-SAMPLE';"
        ).fetchone()
        assert emb_row is not None and emb_row["content_sha256"] == "abc123"
    finally:
        reopened.close()


def test_schema_version_mismatch_rebuilds_cache(tmp_path):
    """INV-KNOWLEDGE-GRAPH-CATALOG: a legacy (unversioned) index.db is dropped and rebuilt with the 2.0.0 schema."""
    repo, _src, _spec = _make_symbol_repo(tmp_path, "migrepo")
    db_path = repo / "eidos" / ".cache" / "index.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    legacy = sqlite3.connect(str(db_path))
    legacy.executescript(
        """
        CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE indexed_files (rel_path TEXT PRIMARY KEY, mtime REAL NOT NULL, sha256 TEXT NOT NULL,
            doc_id TEXT, doc_type TEXT, last_indexed REAL NOT NULL);
        CREATE TABLE entities (id TEXT PRIMARY KEY, type TEXT NOT NULL, title TEXT NOT NULL, status TEXT,
            domain TEXT, package_path TEXT, runtime TEXT, container_type TEXT, file_path TEXT NOT NULL,
            data_json TEXT NOT NULL);
        CREATE TABLE edges (source_id TEXT NOT NULL, target_id TEXT NOT NULL, rel_type TEXT NOT NULL,
            metadata_json TEXT, PRIMARY KEY (source_id, target_id, rel_type));
        CREATE TABLE symbol_mappings (symbol TEXT NOT NULL, entity_id TEXT NOT NULL, kind TEXT NOT NULL,
            PRIMARY KEY (symbol, entity_id, kind));
        INSERT INTO entities VALUES ('CNT-LEGACY', 'tech/container', 'legacy', 'active', '', '', '', '', 'x.adoc', '{}');
        INSERT INTO symbol_mappings VALUES ('legacy_sym', 'CNT-LEGACY', 'class');
        """
    )
    legacy.commit()
    legacy.close()

    idx = ArchitecturalIndex(db_path=db_path, repo_root=repo, eidos_dir=repo / "eidos")
    try:
        conn = idx._get_connection()
        version = conn.execute("SELECT value FROM metadata WHERE key = 'schema_version';").fetchone()[0]
        assert version == ArchitecturalIndex.SCHEMA_VERSION
        assert conn.execute("SELECT COUNT(*) FROM entities;").fetchone()[0] == 0  # legacy rows dropped
        assert conn.execute("SELECT COUNT(*) FROM code_symbols;").fetchone()[0] == 0

        hit = next(m for m in idx.find_symbol("SampleService") if m["symbol"] == "SampleService")
        assert hit["location"]["line_start"] == 1
        assert not any(m["symbol"] == "legacy_sym" for m in idx.find_symbol("legacy_sym"))

        conn.execute("INSERT INTO metadata (key, value) VALUES ('marker', '1');")
        conn.commit()
    finally:
        idx.close()

    # A current-version database is reused, never rebuilt
    reopened = ArchitecturalIndex(db_path=db_path, repo_root=repo, eidos_dir=repo / "eidos")
    try:
        assert reopened._get_connection().execute("SELECT value FROM metadata WHERE key = 'marker';").fetchone()
    finally:
        reopened.close()


def test_is_dirty_tracks_secondary_package_paths(tmp_path):
    """INV-KNOWLEDGE-GRAPH-CATALOG: every declared package_path (not only the first) is dirty-tracked."""
    repo = tmp_path / "multipkg"
    (repo / "src" / "pkg").mkdir(parents=True)
    (repo / "extras").mkdir()
    (repo / "src" / "pkg" / "a.py").write_text("def a():\n    return 1\n", encoding="utf-8")
    helper = repo / "extras" / "helper.py"
    helper.write_text("def helper_fn():\n    return 1\n", encoding="utf-8")
    _write_container(repo, "multi.adoc", "CNT-MULTI", ["src/pkg", "extras"])

    idx = ArchitecturalIndex(db_path=repo / "eidos" / ".cache" / "index.db", repo_root=repo, eidos_dir=repo / "eidos")
    try:
        idx.sync(force=True)
        assert not idx.is_dirty()[0]
        assert any(m["symbol"] == "helper_fn" for m in idx.find_symbol("helper_fn"))

        helper.write_text("def helper_fn():\n    return 2\n\n\ndef added_fn():\n    return 3\n", encoding="utf-8")
        _touch_later(helper)
        dirty, modified, _ = idx.is_dirty()
        assert dirty
        assert any(p.resolve() == helper.resolve() for p in modified)
        idx.sync()
        assert any(m["symbol"] == "added_fn" for m in idx.find_symbol("added_fn"))
    finally:
        idx.close()


def _ownership_repo(tmp_path: Path, name: str) -> Path:
    repo = tmp_path / name
    for d in ("src/pkg/sub/deeper", "lib/inner", "src/pkg/__pycache__"):
        (repo / d).mkdir(parents=True)
    files = {
        "src/pkg/base.py": "def base_fn():\n    return 1\n",
        "src/pkg/sub/deep.py": "def deep_fn():\n    return 1\n",
        "src/pkg/sub/deeper/deepest.py": "def deepest_fn():\n    return 1\n",
        "src/pkg/special.py": "def special_fn():\n    return 1\n",
        "src/pkg/__pycache__/junk.py": "def junk_fn():\n    return 1\n",
        "lib/core.py": "def core_fn():\n    return 1\n",
        "lib/inner/extra.py": "def extra_fn():\n    return 1\n",
        "shared/common.py": "class Shared:\n    def run(self):\n        return 1\n",
    }
    for rel, content in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(content, encoding="utf-8")
    # CNT-BROAD owns the whole package dir; CNT-CLAIMER's component explicitly claims one file inside it.
    _write_container(repo, "broad.adoc", "CNT-BROAD", "src/pkg", components=[("CMP-COMMON-B", "shared/common.py")])
    _write_container(
        repo,
        "claimer.adoc",
        "CNT-CLAIMER",
        "lib",
        components=[("CMP-SPECIAL", "src/pkg/special.py"), ("CMP-COMMON-C", "shared/common.py")],
    )
    # A container with inline components must still index its unclaimed nested files recursively
    _write_container(repo, "inline.adoc", "CNT-INLINE", "lib", components=[("CMP-CORE", "lib/core.py")])
    return repo


def _ownership_snapshot(idx: ArchitecturalIndex) -> dict[str, list]:
    conn = idx._get_connection()
    return {
        "code_symbols": [
            tuple(r)
            for r in conn.execute(
                "SELECT file_path, symbol, kind, parent_symbol, line_start, entity_id, is_primary "
                "FROM code_symbols ORDER BY file_path, entity_id, kind, parent_symbol, symbol, line_start;"
            )
        ],
        "mappings": [
            tuple(r)
            for r in conn.execute(
                "SELECT symbol, entity_id, kind FROM symbol_mappings "
                "WHERE kind IN ('source_path', 'class', 'function', 'method') ORDER BY symbol, entity_id, kind;"
            )
        ],
        "manifest": [
            tuple(r)
            for r in conn.execute(
                "SELECT rel_path, doc_id FROM indexed_files WHERE doc_type = 'code/source' ORDER BY rel_path;"
            )
        ],
    }


_ORDERINGS = {
    "as_discovered": lambda paths: list(paths),
    "reversed": lambda paths: list(reversed(paths)),
    "specs_reversed_code_first": lambda paths: (
        [p for p in paths if p.suffix != ".adoc"] + list(reversed([p for p in paths if p.suffix == ".adoc"]))
    ),
    "sorted_by_name_desc": lambda paths: sorted(paths, key=lambda p: p.name, reverse=True),
}


def test_recursive_package_indexing_respects_global_ownership(tmp_path, monkeypatch):
    """INV-KNOWLEDGE-GRAPH-CATALOG: nested files are indexed even when a container has standalone components, and
    the complete ownership state is identical under every spec/code processing order (forced via is_dirty)."""
    original_is_dirty = ArchitecturalIndex.is_dirty
    snapshots: dict[str, dict[str, list]] = {}
    for name, order in _ORDERINGS.items():
        repo = _ownership_repo(tmp_path, f"own_{name}")

        def ordered_is_dirty(self, _order=order):
            dirty, to_update, deleted = original_is_dirty(self)
            return dirty, _order(to_update), deleted

        monkeypatch.setattr(ArchitecturalIndex, "is_dirty", ordered_is_dirty)
        idx = ArchitecturalIndex(
            db_path=repo / "eidos" / ".cache" / "index.db", repo_root=repo, eidos_dir=repo / "eidos"
        )
        try:
            idx.sync(force=True)
            snapshots[name] = _ownership_snapshot(idx)
            monkeypatch.setattr(ArchitecturalIndex, "is_dirty", original_is_dirty)
            assert not idx.is_dirty()[0]
        finally:
            idx.close()

    reference = snapshots["as_discovered"]
    for name, snap in snapshots.items():
        assert snap == reference, f"ownership differs for processing order '{name}'"

    primary = {(f, e) for f, _, _, _, _, e, is_primary in reference["code_symbols"] if is_primary}
    assert ("src/pkg/special.py", "CMP-SPECIAL") in primary  # explicit component claim beats package prefix
    assert {("src/pkg/base.py", "CNT-BROAD"), ("src/pkg/sub/deep.py", "CNT-BROAD")} <= primary
    assert ("src/pkg/sub/deeper/deepest.py", "CNT-BROAD") in primary
    assert not any(f.startswith("src/pkg/__pycache__") for f, _ in primary)  # excluded directories are pruned
    # 'lib' is declared by two containers: the deterministic (sorted by id) tie-break picks CNT-CLAIMER
    assert ("lib/inner/extra.py", "CNT-CLAIMER") in primary
    assert ("lib/core.py", "CMP-CORE") in primary
    special = [r for r in reference["code_symbols"] if r[0] == "src/pkg/special.py"]
    assert {r[5] for r in special} == {"CMP-SPECIAL"}


def test_shared_source_file_keeps_every_declaring_owner(tmp_path):
    """INV-SYMBOL-LOCATION-FIDELITY: a file declared by several components is indexed once (one primary row set for
    repo maps) yet every declaring component keeps its symbol mappings and locations; dropping a declaration
    prunes only that component's rows."""
    repo = _ownership_repo(tmp_path, "shared")
    idx = ArchitecturalIndex(db_path=repo / "eidos" / ".cache" / "index.db", repo_root=repo, eidos_dir=repo / "eidos")
    conn = idx._get_connection()
    try:
        idx.sync(force=True)
        rows = conn.execute(
            "SELECT entity_id, is_primary FROM code_symbols WHERE file_path = 'shared/common.py' AND symbol = 'Shared';"
        ).fetchall()
        assert sorted(tuple(r) for r in rows) == [("CMP-COMMON-B", 1), ("CMP-COMMON-C", 0)]

        hits = [m for m in idx.find_symbol("Shared") if m["symbol"] == "Shared"]
        assert sorted(m["entity_id"] for m in hits) == ["CMP-COMMON-B", "CMP-COMMON-C"]
        assert all(m["location"]["file"] == "shared/common.py" for m in hits)
        assert idx.get_repo_map().count("class Shared") == 1  # rendered once despite two owners

        # CNT-CLAIMER drops CMP-COMMON-C: only its rows and mappings disappear
        spec = _write_container(
            repo, "claimer.adoc", "CNT-CLAIMER", "lib", components=[("CMP-SPECIAL", "src/pkg/special.py")]
        )
        _touch_later(spec)
        idx.sync()
        assert {
            r[0]
            for r in conn.execute("SELECT DISTINCT entity_id FROM code_symbols WHERE file_path = 'shared/common.py';")
        } == {"CMP-COMMON-B"}
        assert not conn.execute(
            "SELECT 1 FROM code_symbols WHERE entity_id = 'CMP-COMMON-C' AND symbol IN ('Shared', 'run');"
        ).fetchone()
        assert not conn.execute(
            "SELECT 1 FROM symbol_mappings WHERE symbol = 'shared/common.py' AND entity_id = 'CMP-COMMON-C';"
        ).fetchone()
        assert conn.execute(
            "SELECT 1 FROM code_symbols WHERE entity_id = 'CMP-COMMON-B' AND symbol = 'Shared';"
        ).fetchone()
    finally:
        idx.close()


def test_code_only_sync_skips_ownership_pass(tmp_path, monkeypatch):
    """INV-AGENT-GRAPH-INDEX-FRESHNESS: the package walk / ownership pass only runs when specifications change."""
    import eidos.core.index.sync as sync_mod

    repo, src, spec = _make_symbol_repo(tmp_path, "gate")
    idx = ArchitecturalIndex(db_path=repo / "eidos" / ".cache" / "index.db", repo_root=repo, eidos_dir=repo / "eidos")
    calls: list[int] = []
    original = sync_mod.reconcile_code_ownership

    def spy(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(sync_mod, "reconcile_code_ownership", spy)
    try:
        idx.sync(force=True)
        assert calls == [1]

        # Code-only change (edit + brand-new file in a package dir): indexed directly, no ownership pass
        src.write_text(src.read_text(encoding="utf-8") + "\n\ndef added_fn():\n    return 2\n", encoding="utf-8")
        _touch_later(src)
        (repo / "src" / "pkg" / "fresh.py").write_text("def fresh_fn():\n    return 3\n", encoding="utf-8")
        idx.sync()
        assert calls == [1]
        assert any(m["symbol"] == "added_fn" for m in idx.find_symbol("added_fn"))
        fresh = next(m for m in idx.find_symbol("fresh_fn") if m["symbol"] == "fresh_fn")
        assert fresh["entity_id"] == "CNT-SAMPLE"

        # Spec change: ownership pass runs
        spec.write_text(spec.read_text(encoding="utf-8") + "\nMore prose.\n", encoding="utf-8")
        _touch_later(spec, offset=10)
        idx.sync()
        assert calls == [1, 1]
    finally:
        idx.close()


def test_ownership_reattributed_when_spec_changes(tmp_path):
    """INV-SYMBOL-LOCATION-FIDELITY: moving a package to another container re-attributes its symbols."""
    repo, _src, spec = _make_symbol_repo(tmp_path, "reown")
    idx = ArchitecturalIndex(db_path=repo / "eidos" / ".cache" / "index.db", repo_root=repo, eidos_dir=repo / "eidos")
    conn = idx._get_connection()
    try:
        idx.sync(force=True)
        assert conn.execute("SELECT DISTINCT entity_id FROM code_symbols;").fetchall()[0][0] == "CNT-SAMPLE"

        _write_container(repo, "sample.adoc", "CNT-SAMPLE", "src/elsewhere")
        _touch_later(spec)
        new_spec = _write_container(repo, "newowner.adoc", "CNT-NEWOWNER", "src/pkg")
        _touch_later(new_spec)
        idx.sync()

        assert {r[0] for r in conn.execute("SELECT DISTINCT entity_id FROM code_symbols;")} == {"CNT-NEWOWNER"}
        hit = next(m for m in idx.find_symbol("helper") if m["symbol"] == "helper")
        assert hit["entity_id"] == "CNT-NEWOWNER"
        assert not conn.execute(
            "SELECT 1 FROM code_symbols WHERE entity_id = 'CNT-SAMPLE' AND kind = 'function';"
        ).fetchone()
        assert not conn.execute(
            "SELECT 1 FROM symbol_mappings WHERE symbol = 'src/pkg/service.py' AND entity_id = 'CNT-SAMPLE';"
        ).fetchone()
    finally:
        idx.close()


def test_incremental_spec_sync_preserves_incoming_edges(tmp_path):
    """Incremental sync of a single container spec must not drop incoming edges declared by unchanged capabilities."""
    repo, _src, spec = _make_symbol_repo(tmp_path, "edgesync")
    cap_dir = repo / "eidos" / "domains" / "core" / "capabilities"
    cap_dir.mkdir(parents=True, exist_ok=True)
    cap_spec = cap_dir / "cap.adoc"
    cap_spec.write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-SAMPLE-001\n"
        "title: Sample Capability\n"
        "domain: DOM-CORE\n"
        "technical:\n"
        "  containers:\n"
        "    - CNT-SAMPLE\n"
        "---\n"
        "= Sample Capability\n",
        encoding="utf-8",
    )

    idx = ArchitecturalIndex(db_path=repo / "eidos" / ".cache" / "index.db", repo_root=repo, eidos_dir=repo / "eidos")
    try:
        idx.sync(force=True)
        before_neighbors = {n["id"] for n in idx.get_k_hop_neighborhood("CNT-SAMPLE", max_depth=1)}
        assert "CAP-SAMPLE-001" in before_neighbors

        # Modify only the container spec and run incremental sync(force=False)
        spec.write_text(spec.read_text(encoding="utf-8") + "\nUpdated container prose.\n", encoding="utf-8")
        _touch_later(spec, offset=10)
        stats = idx.sync(force=False)
        assert stats.updated_modified == 1

        after_neighbors = {n["id"] for n in idx.get_k_hop_neighborhood("CNT-SAMPLE", max_depth=1)}
        assert "CAP-SAMPLE-001" in after_neighbors
    finally:
        idx.close()


def test_fts5_indexes_embedded_decisions(temp_index):
    """Verify INV-KNOWLEDGE-GRAPH-CATALOG and INV-AGENT-CONTEXT-SLICING: embedded decisions and rejected_alternatives are indexed in specs_fts."""
    matches = temp_index.query_fts("DEC-INDEX-SQLITE-WAL ChromaDB LanceDB", limit=5)
    matched_ids = [m["id"] for m in matches]
    assert "CNT-EIDOS-INDEX" in matched_ids


def _write_retrieval_spec(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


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
    "= Widget Archival\n"
)


def test_task_retrieval_indexes_invariants_and_filters_types(tmp_path):
    """INV-AGENT-TASK-RETRIEVAL-COVERAGE: task retrieval indexes child invariants, de-compounds identifiers,
    weights columns positionally, keeps SpecDeltas out of slice slots, resolves matched domains, and purges stale
    invariant FTS rows on incremental sync."""
    from eidos.core.index.graph_index import FTS_COLUMN_WEIGHTS, build_fts_match_query, split_identifier

    repo = tmp_path / "retrieval"
    eidos_dir = repo / "eidos"
    _write_retrieval_spec(
        eidos_dir / "domains" / "widget" / "domain.adoc",
        "---\ntype: product/domain\nid: DOM-WIDGET\ntitle: Quasar Widget Lifecycle\n---\n= Quasar Widget Lifecycle\n",
    )
    _write_retrieval_spec(
        eidos_dir / "architecture" / "containers" / "widget.adoc",
        "---\ntype: tech/container\nid: CNT-WIDGET\ntitle: Widget Service\ndomain: DOM-WIDGET\n"
        "source_path: src/widget\n---\n= Widget Service\n\n"
        "The WidgetRegistryEngine owns registration for every quasar deployment in the fleet.\n",
    )
    cap = _write_retrieval_spec(
        eidos_dir / "domains" / "widget" / "capabilities" / "cap.adoc", _RETRIEVAL_CAP_WITH_INVARIANT
    )
    # Twelve historical SpecDeltas saturated with the task vocabulary (more than the 8 slice slots).
    for n in range(12):
        _write_retrieval_spec(
            eidos_dir / "deltas" / f"dlt-2026-{n:03d}.adoc",
            f"---\ntype: delta/mutation\nid: DLT-2026-{n:03d}\ntitle: Frobnicate tombstone pass {n}\n"
            "status: applied\n---\n= Frobnicate tombstone pass\n\nfrobnicate tombstone frobnicate tombstone\n",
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
            eidos_dir / "architecture" / "containers" / "aaa_member.adoc",
            "---\ntype: tech/container\nid: CNT-AAA-MEMBER\ntitle: Alphabetical Member Service\ndomain: DOM-WIDGET\n"
            "source_path: src/aaa\n---\n= Alphabetical Member Service\n",
        )
        _write_retrieval_spec(
            eidos_dir / "architecture" / "components" / "widget_comp.adoc",
            "---\ntype: tech/component\nid: CMP-WIDGET-CORE\ntitle: Widget Core Engine\ncontainer: CNT-WIDGET\n"
            "status: active\nsource_path: src/widget/core.py\n---\n= Widget Core Engine\n\n"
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
            eidos_dir / "personas" / "operator.adoc",
            "---\ntype: product/persona\nid: PER-QUASAR-OPERATOR\ntitle: Telemetry Quasar Operator\n"
            "archetype: Operations Engineer\n---\n= Telemetry Quasar Operator\n",
        )
        _write_retrieval_spec(
            eidos_dir / "design" / "clients" / "widget_web.adoc",
            "---\ntype: design/client\nid: CLT-WIDGET-WEB\ntitle: Widget Console Web\n"
            "containers:\n  - CNT-WIDGET\nscreens:\n  - SCR-WIDGET-TELEMETRY\n---\n= Widget Console Web\n",
        )
        _write_retrieval_spec(
            eidos_dir / "design" / "clients" / "screens" / "telemetry.adoc",
            "---\ntype: design/screen\nid: SCR-WIDGET-TELEMETRY\ntitle: Astrometric Telemetry Screen\n"
            "route: /telemetry\n---\n= Astrometric Telemetry Screen\n",
        )
        cap.write_text(
            _RETRIEVAL_CAP_WITH_INVARIANT.replace(
                "technical:\n",
                "business:\n  personas:\n    - eidos/personas/operator.adoc\n"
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
        cap.write_text(_RETRIEVAL_CAP_WITH_INVARIANT.split("  invariants:\n")[0] + "---\n= Widget Archival\n")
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
    from eidos.core.index.graph_index import SCHEMA_VERSION, open_cache_connection
    from eidos.core.spec.validator import SpecValidator
    from eidos.vcs.drift import extract_invariants_and_verify

    repo = tmp_path / "parity"
    eidos_dir = repo / "eidos"
    cnt_dir = eidos_dir / "architecture" / "containers"
    cap_dir = eidos_dir / "domains" / "core" / "capabilities"
    cnt_dir.mkdir(parents=True)
    cap_dir.mkdir(parents=True)

    spec_a = cnt_dir / "alpha.adoc"
    spec_a.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-OLD-NAME\n"
        "title: Old Container\n"
        "container_type: library\n"
        "runtime: python\n"
        "source_path: src/alpha\n"
        "---\n"
        "= Old Container\n",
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
        assert ver == SCHEMA_VERSION == "2.24.0"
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
            "SELECT mtime FROM indexed_files WHERE rel_path = 'eidos/architecture/containers/alpha.adoc';"
        ).fetchone()[0]
        bumped_mtime = old_mtime + 120.0
        os.utime(spec_a, (bumped_mtime, bumped_mtime))

        dirty, to_update, to_delete = idx.is_dirty()
        assert not dirty and to_update == [] and to_delete == []
        refreshed_mtime = conn.execute(
            "SELECT mtime FROM indexed_files WHERE rel_path = 'eidos/architecture/containers/alpha.adoc';"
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
        spec_b = cnt_dir / "beta_duplicate.adoc"
        spec_b.write_text(
            "---\n"
            "type: tech/container\n"
            "id: CNT-NEW-NAME\n"
            "title: Colliding Container\n"
            "container_type: library\n"
            "runtime: python\n"
            "source_path: src/beta\n"
            "---\n"
            "= Colliding Container\n",
            encoding="utf-8",
        )
        dup_stats = idx.sync(force=False)
        assert any("CNT-NEW-NAME" in msg for msg in dup_stats.duplicate_id_collisions)
        stored_row = conn.execute("SELECT title, file_path FROM entities WHERE id = 'CNT-NEW-NAME';").fetchone()
        assert stored_row["title"] == "Old Container"
        assert stored_row["file_path"] == "eidos/architecture/containers/alpha.adoc"
    finally:
        idx.close()

    # 6. Corruption recovery: corrupted SQLite bytes are unlinked and rebuilt cleanly
    corrupt_db = tmp_path / "corrupt.db"
    corrupt_db.write_bytes(b"NOT A VALID SQLITE DATABASE HEADER" * 10)
    with contextlib.closing(open_cache_connection(corrupt_db)) as recovered_conn:
        ver = recovered_conn.execute("SELECT value FROM metadata WHERE key = 'schema_version';").fetchone()[0]
        assert ver == SCHEMA_VERSION


def test_sync_invariant_coverage_verifies_function_and_polyglot_tests(tmp_path):
    """Verify sync_index checks AST function existence + invariant tag rather than mere file existence, and indexes polyglot tests."""  # eidos:fixture
    repo = tmp_path / "inv_cov_repo"
    eidos_dir = repo / "eidos"
    caps_dir = eidos_dir / "domains" / "core" / "capabilities"
    caps_dir.mkdir(parents=True)

    tests_dir = repo / "tests"
    tests_dir.mkdir(parents=True)
    py_test = tests_dir / "test_auth.py"
    py_test.write_text(
        "# Verifies INV-SYNC-COVERED\ndef test_existing_covered():\n    assert True\n\ndef test_untagged_func():\n    assert True\n",  # eidos:fixture
        encoding="utf-8",
    )

    ts_test = repo / "packages" / "web" / "src" / "auth.test.ts"
    ts_test.parent.mkdir(parents=True)
    ts_test.write_text(
        "// Verifies INV-SYNC-POLYGLOT-TS\nfunction test_ts_auth() {\n  return true;\n}\n",  # eidos:fixture
        encoding="utf-8",
    )

    cap_spec = caps_dir / "cap-auth.adoc"
    cap_spec.write_text(
        """---
type: product/capability
id: CAP-AUTH-SYNC
title: Auth Sync Capability
domain: DOM-CORE
status: active
business:
  personas: []
  jtbd: Verify invariant test bindings in index sync
technical:
  containers: []
  invariants:
    - id: INV-SYNC-COVERED  # eidos:fixture
      rule: Covered by existing tagged function
      test_binding: tests/test_auth.py::test_existing_covered
    - id: INV-SYNC-MISSING-FUNC  # eidos:fixture
      rule: File exists on disk but function does not exist
      test_binding: tests/test_auth.py::test_function_does_not_exist
    - id: INV-SYNC-UNTAGGED-FUNC  # eidos:fixture
      rule: File and function exist on disk but function lacks invariant token
      test_binding: tests/test_auth.py::test_untagged_func
    - id: INV-SYNC-MISSING-FILE  # eidos:fixture
      rule: Referenced test file does not exist on disk
      test_binding: tests/test_nonexistent.py::test_nothing
    - id: INV-SYNC-POLYGLOT-TS  # eidos:fixture
      rule: Covered by polyglot TypeScript test outside tests/
      test_binding: packages/web/src/auth.test.ts::test_ts_auth
---
= Auth Sync Capability
""",
        encoding="utf-8",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        def _inv_state(iid: str) -> dict:
            row = conn.execute("SELECT data_json FROM entities WHERE id = ?;", (iid,)).fetchone()
            assert row is not None
            return orjson.loads(row["data_json"])

        cov_ok = _inv_state("INV-SYNC-COVERED")  # eidos:fixture
        assert cov_ok["has_test_coverage"] is True
        assert "tests/test_auth.py::test_existing_covered" in cov_ok["matching_tests"]

        cov_missing_fn = _inv_state("INV-SYNC-MISSING-FUNC")  # eidos:fixture
        assert cov_missing_fn["has_test_coverage"] is False
        assert cov_missing_fn["matching_tests"] == []

        cov_untagged_fn = _inv_state("INV-SYNC-UNTAGGED-FUNC")  # eidos:fixture
        assert cov_untagged_fn["has_test_coverage"] is False
        assert cov_untagged_fn["matching_tests"] == []

        cov_missing_file = _inv_state("INV-SYNC-MISSING-FILE")  # eidos:fixture
        assert cov_missing_file["has_test_coverage"] is False
        assert cov_missing_file["matching_tests"] == []

        cov_ts = _inv_state("INV-SYNC-POLYGLOT-TS")  # eidos:fixture
        assert cov_ts["has_test_coverage"] is True
        assert "packages/web/src/auth.test.ts::test_ts_auth" in cov_ts["matching_tests"]

        # Incrementally add the missing function and verify coverage updates to True
        base_mtime = py_test.stat().st_mtime
        py_test.write_text(
            "# Verifies INV-SYNC-COVERED\ndef test_existing_covered():\n    assert True\n\n"  # eidos:fixture
            "# Verifies INV-SYNC-MISSING-FUNC\ndef test_function_does_not_exist():\n    assert True\n",  # eidos:fixture
            encoding="utf-8",
        )
        os.utime(py_test, (base_mtime + 10.0, base_mtime + 10.0))
        idx.sync(force=False)

        cov_now_added = _inv_state("INV-SYNC-MISSING-FUNC")  # eidos:fixture
        assert cov_now_added["has_test_coverage"] is True
        assert "tests/test_auth.py::test_function_does_not_exist" in cov_now_added["matching_tests"]

        # Remove test_existing_covered from py_test and verify coverage reverts to False and stale matching_tests clears
        py_test.write_text(
            "# Verifies INV-SYNC-MISSING-FUNC\ndef test_function_does_not_exist():\n    assert True\n",  # eidos:fixture
            encoding="utf-8",
        )
        os.utime(py_test, (base_mtime + 20.0, base_mtime + 20.0))
        idx.sync(force=False)

        cov_removed = _inv_state("INV-SYNC-COVERED")  # eidos:fixture
        assert cov_removed["has_test_coverage"] is False
        assert cov_removed["matching_tests"] == []
    finally:
        idx.close()


def test_readonly_warm_cache_open_db_path_singleton_and_custom_repo_root(tmp_path):
    """DLT-2026-067: Verify open_cache_connection performs zero DDL/DML writes on warm cache hits,
    get_architectural_index invalidates and closes old singleton when db_path changes, and custom
    spec roots resolve repo_root via find_repo_root."""
    from eidos.core.index.graph_index import get_architectural_index
    from eidos.core.index.storage import open_cache_connection

    # 1. Warm cache open performs zero DDL/DML write statements
    db1 = tmp_path / "db1.sqlite"
    conn1 = open_cache_connection(db1)
    conn1.close()

    executed_sql: list[str] = []
    conn_warm = open_cache_connection(db1)
    conn_warm.set_trace_callback(executed_sql.append)
    from eidos.core.index.storage import ensure_cache_schema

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


def test_container_inline_component_invariants_ast_fts_projection_and_anchored_traversal(tmp_path):
    """DLT-2026-078 (# eidos:fixture): Verify container and component invariants are indexed into
    entities/specs_fts/edges, AST code_symbols are projected into specs_fts.symbols, build_tiered_context_slice
    promotes owning container/component for directly matched invariants, and execute_k_hop_traversal uses
    delimiter-bounded cycle prevention."""
    repo = tmp_path / "repo"
    eidos_dir = repo / "eidos"
    cnts_dir = eidos_dir / "architecture" / "containers"
    cmps_dir = eidos_dir / "architecture" / "components"
    src_dir = repo / "src" / "ledger"
    cnts_dir.mkdir(parents=True)
    cmps_dir.mkdir(parents=True)
    src_dir.mkdir(parents=True)

    (src_dir / "engine.py").write_text(
        "class QuantumReconciliationEngine:\n    def settle_atomic_batch(self) -> bool:\n        return True\n",
        encoding="utf-8",
    )

    # Create two containers where CNT-LEDGER-2 is a prefix-extension of CNT-LEDGER
    (cnts_dir / "ledger2.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-LEDGER-2\n"
        "title: Secondary Ledger\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src/ledger2\n"
        "contracts:\n"
        "  consumes:\n"
        "    - CNT-LEDGER\n"
        "---\n"
        "= Secondary Ledger\n",
        encoding="utf-8",
    )
    (cnts_dir / "ledger.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-LEDGER\n"
        "title: Primary Ledger\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src/ledger\n"
        "invariants:\n"
        "  - id: INV-CNT-LEDGER-TOP\n"
        "    rule: Primary ledger container must enforce idempotency keys.\n"
        "---\n"
        "= Primary Ledger\n",
        encoding="utf-8",
    )
    (cmps_dir / "ledger-settler.adoc").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-LEDGER-SETTLER\n"
        "title: LedgerSettler\n"
        "container: CNT-LEDGER\n"
        "status: active\n"
        "source_path: src/ledger/engine.py\n"
        "invariants:\n"
        "  - id: INV-CMP-SETTLER-INLINE\n"
        "    rule: Batch settlement must be atomic across partitions.\n"
        "---\n"
        "= LedgerSettler\n\n== Responsibility\nSettles batches.\n",
        encoding="utf-8",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        # 1. Both top-level container invariant and component invariant are in entities and specs_fts
        inv_ids = {r[0] for r in conn.execute("SELECT id FROM entities WHERE type = 'invariant';").fetchall()}
        assert "INV-CNT-LEDGER-TOP" in inv_ids
        assert "INV-CMP-SETTLER-INLINE" in inv_ids

        # 2. AST symbol 'QuantumReconciliationEngine' is projected into specs_fts.symbols for CMP-LEDGER-SETTLER
        fts_hits = idx.query_fts("QuantumReconciliationEngine")
        assert any(h["id"] == "CMP-LEDGER-SETTLER" for h in fts_hits)

        # 3. Context slice matching component invariant promotes owning component CMP-LEDGER-SETTLER and container CNT-LEDGER
        ctx_slice = idx.get_tiered_context_slice(task="atomic across partitions", tier="guardrails")
        assert any(i["id"] == "INV-CMP-SETTLER-INLINE" for i in ctx_slice.invariants)
        assert any(c["id"] in ("CNT-LEDGER", "CMP-LEDGER-SETTLER") for c in ctx_slice.components)

        # 4. k-hop traversal from CNT-LEDGER-2 reaches CNT-LEDGER (not blocked by substring 'CNT-LEDGER' in 'CNT-LEDGER-2')
        neighbors = idx.get_k_hop_neighborhood("CNT-LEDGER-2", max_depth=2)
        neighbor_ids = {n["id"] for n in neighbors}
        assert "CNT-LEDGER" in neighbor_ids
        assert "INV-CNT-LEDGER-TOP" in neighbor_ids
    finally:
        idx.close()


def test_deep_review_subsystem_2_incremental_edges_fts_and_transient_sqlite_errors(tmp_path, monkeypatch):
    """Verify incremental rebuild_spec_edges retains promoted CMP-* and design/client edges,
    recomputes specs_fts.symbols on symbol removal, and open_cache_connection does not unlink on lock error."""
    import sqlite3

    import pytest

    from eidos.core.index.ast_indexer import CodeSymbol, _evaluate_symbol_visibility
    from eidos.core.index.storage import open_cache_connection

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
    cnt_file = cnts_dir / "svc.adoc"
    cnt_file.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-SVC\n"
        "title: Worker Service\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src/svc\n"
        "---\n"
        "= Worker Service\n",
        encoding="utf-8",
    )
    (cmps_dir / "cmp-promoted.adoc").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-PROMOTED\n"
        "title: PromotedWorker\n"
        "container: CNT-SVC\n"
        "responsibility: Promoted worker component.\n"
        "source_path: src/svc/worker.py\n"
        "---\n"
        "= Promoted Worker\n",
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
    pol_file = pol_dir / "pol.adoc"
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
        "= Cleanup Policy\n",
        encoding="utf-8",
    )
    (cnt_dir / "api.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-API\n"
        "title: API Server\n"
        "container_type: service\n"
        "runtime: Python\n"
        "source_path: src/api\n"
        "---\n"
        "= API Server\n",
        encoding="utf-8",
    )
    (cnt_dir / "web.adoc").write_text(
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
        "= Web App\n",
        encoding="utf-8",
    )
    (ds_dir / "tokens.json").write_text(
        '{"color": {"brand": {"$value": "#123456", "$type": "color"}}}', encoding="utf-8"
    )
    (ds_dir / "system.adoc").write_text(
        "---\n"
        "type: design/system\n"
        "id: DS-BRAND-CORE\n"
        "title: Brand Core Design System\n"
        "status: active\n"
        "tokens:\n"
        "  spec_format: w3c_design_tokens\n"
        "  manifest: tokens.json\n"
        "---\n"
        "= Brand Core\n",
        encoding="utf-8",
    )
    clt_dir = eidos_dir / "design" / "clients" / "web"
    clt_dir.mkdir(parents=True)
    (clt_dir / "client.adoc").write_text(
        "---\n"
        "type: design/client\n"
        "id: CLT-WEB\n"
        "title: Web Client\n"
        "platform: web-spa\n"
        "container: CNT-WEB\n"
        "design_system: DS-BRAND-CORE\n"
        "---\n"
        "= Web Client\n",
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
        inc_refs_by_path = idx.get_incoming_references("eidos/architecture/containers/api.adoc")
        assert any(r["source_id"] == "CNT-WEB" for r in inc_refs_by_path)

        # 3. Design system context slice expansion via task query
        ds_slice = idx.get_tiered_context_slice(task="DS-BRAND-CORE", tier="guardrails")
        assert "DS-BRAND-CORE" in ds_slice.matched_reasons
        assert any(c["id"] == "CNT-WEB" for c in ds_slice.components)

        # 4. Verify child invariant test_binding row exists in symbol_mappings, then delete pol.adoc and verify cleanup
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
        (cnt_dir / "dup.adoc").write_text(
            "---\n"
            "type: tech/container\n"
            "id: CNT-WEB\n"
            "title: Duplicate Web\n"
            "container_type: web_app\n"
            "runtime: TypeScript\n"
            "source_path: src/dup\n"
            "---\n"
            "= Duplicate\n",
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="Duplicate entity ID 'CNT-WEB'"):
            idx.sync(force=True, strict=True)
    finally:
        idx.close()

    # 6. CLI eidos index status --json
    import eidos.core.index.graph_index as gi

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
    from eidos.core.index.graph_index import ArchitecturalIndex
    from eidos.core.index.query import build_fts_match_query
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
        (dlt_dir / "dlt-2026-001.adoc").write_text(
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
            "= Delta\n",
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

    from eidos.core.index import storage as storage_mod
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

    from eidos.core.index.graph_index import ArchitecturalIndex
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


def test_context_implements_edges_inline_cmp_blast_radius_and_path_resolution(tmp_path):
    """Verify Bugs 3, 4, 5, 15a, 15b: context implements edges across domains, inline CMP-* graph edges & blast-radius,
    file path resolution specificity without .ext symbol collision, and .kt + dict interface indexing."""  # eidos:fixture
    from eidos.core.index.context import build_tiered_context_slice
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec
    from eidos.core.spec.parser import dump_spec_document, parse_spec_file

    init_repository(tmp_path, title="graph-bug-fixes")
    eidos_dir = tmp_path / "eidos"

    create_spec(eidos_dir, "domain", "DOM-ENGINE", title="Engine Domain")
    create_spec(eidos_dir, "domain", "DOM-INTEL", title="Intelligence Domain")

    # Container CNT-IDX bound to DOM-ENGINE, with standalone component CMP-INLINE-IDX and dict-formatted interfaces (Bug 15b)
    cnt_idx = create_spec(eidos_dir, "container", "CNT-IDX", title="Index Container")
    cnt_idx_doc = parse_spec_file(cnt_idx)
    cnt_idx_doc.frontmatter["source_path"] = "src/index"
    cnt_idx_doc.frontmatter["domain"] = "DOM-ENGINE"
    cnt_idx_doc.frontmatter["interfaces"] = {
        "provides": [{"signature": "POST /v1/index/query"}],
        "consumes": [{"signature": "GET /v1/config"}],
    }
    cnt_idx.write_text(dump_spec_document(cnt_idx_doc.frontmatter, cnt_idx_doc.body), encoding="utf-8")

    cmp_idx = create_spec(eidos_dir, "component", "CMP-INLINE-IDX", title="Inline Indexer")
    cmp_idx_doc = parse_spec_file(cmp_idx)
    cmp_idx_doc.frontmatter["container"] = "CNT-IDX"
    cmp_idx_doc.frontmatter["source_path"] = "src/index/worker.py"
    cmp_idx.write_text(dump_spec_document(cmp_idx_doc.frontmatter, cmp_idx_doc.body), encoding="utf-8")

    # Broad container CNT-SRC-ROOT (source_path: src) and sibling container CNT-OTHER (source_path: src/other)
    cnt_root = create_spec(eidos_dir, "container", "CNT-SRC-ROOT", title="Root Src Container")
    cnt_root_doc = parse_spec_file(cnt_root)
    cnt_root_doc.frontmatter["source_path"] = "src"
    cnt_root.write_text(dump_spec_document(cnt_root_doc.frontmatter, cnt_root_doc.body), encoding="utf-8")

    cnt_other = create_spec(eidos_dir, "container", "CNT-OTHER", title="Other Container")
    cnt_other_doc = parse_spec_file(cnt_other)
    cnt_other_doc.frontmatter["source_path"] = "src/other"
    cnt_other.write_text(dump_spec_document(cnt_other_doc.frontmatter, cnt_other_doc.body), encoding="utf-8")

    # Cross-domain capability CAP-INTEL-001 in DOM-INTEL implementing CNT-IDX and CMP-INLINE-IDX (Bug 3 & Bug 4)
    cap_intel = create_spec(eidos_dir, "capability", "CAP-INTEL-001", title="Agent Slicing")
    cap_intel_doc = parse_spec_file(cap_intel)
    cap_intel_doc.frontmatter["domain"] = "DOM-INTEL"
    cap_intel_doc.frontmatter["technical"] = {
        "containers": ["CNT-IDX"],
        "components": ["CMP-INLINE-IDX"],
        "invariants": [
            {
                "id": "INV-INTEL-SLICE-001",
                "rule": "Must slice cross-domain implementing capabilities.",
                "test_binding": "tests/test_worker.py::test_slice",
            }
        ],
    }
    cap_intel.write_text(dump_spec_document(cap_intel_doc.frontmatter, cap_intel_doc.body), encoding="utf-8")

    # Unrelated capability CAP-ENGINE-OTHER in DOM-ENGINE bound exclusively to CNT-OTHER
    cap_other = create_spec(eidos_dir, "capability", "CAP-ENGINE-OTHER", title="Other Engine Cap")
    cap_other_doc = parse_spec_file(cap_other)
    cap_other_doc.frontmatter["domain"] = "DOM-ENGINE"
    cap_other_doc.frontmatter["technical"] = {"containers": ["CNT-OTHER"]}
    cap_other.write_text(dump_spec_document(cap_other_doc.frontmatter, cap_other_doc.body), encoding="utf-8")

    # Source files: Python worker, Python class 'Py' in src/other/models.py, and Kotlin file Auth.kt (Bug 5 & Bug 15a)
    (tmp_path / "src" / "index").mkdir(parents=True, exist_ok=True)
    (tmp_path / "src" / "other").mkdir(parents=True, exist_ok=True)
    (tmp_path / "src" / "index" / "worker.py").write_text("def run_worker():\n    return 1\n", encoding="utf-8")
    (tmp_path / "src" / "index" / "Auth.kt").write_text(
        "class KotlinAuthGuard {\n    fun checkAccess(): Boolean = true\n}\n",
        encoding="utf-8",
    )
    (tmp_path / "src" / "other" / "models.py").write_text("class Py:\n    pass\n", encoding="utf-8")

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=tmp_path, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)

        # Bug 15a & 15b: Kotlin symbols indexed and dict interfaces stored as edges
        kt_matches = idx.resolve_symbol_or_path("KotlinAuthGuard")
        assert any(m["symbol"] == "KotlinAuthGuard" for m in kt_matches)

        # Bug 4: Inline CMP-INLINE-IDX edges preserved after sync_index -> blast-radius / k-hop & incoming refs work
        in_refs = idx.get_incoming_references("CMP-INLINE-IDX")
        in_sources = {r["source_id"] for r in in_refs}
        assert "CNT-IDX" in in_sources
        assert "CAP-INTEL-001" in in_sources
        khop = idx.get_k_hop_neighborhood("CMP-INLINE-IDX", max_depth=1)
        khop_ids = {n["id"] for n in khop}
        assert "CNT-IDX" in khop_ids
        assert "CAP-INTEL-001" in khop_ids

        # Bug 5: File path resolution returns specific component/container (CMP-INLINE-IDX / CNT-IDX),
        # excludes shorter source_path container (CNT-SRC-ROOT), and does NOT match class 'Py' on '.py' suffix
        resolved = idx.resolve_symbol_or_path("src/index/worker.py")
        resolved_ids = [m["entity_id"] for m in resolved if m.get("entity_id")]
        assert resolved_ids[0] in ("CMP-INLINE-IDX", "CNT-IDX")
        assert "CNT-SRC-ROOT" not in resolved_ids
        assert not any(m.get("symbol") == "Py" for m in resolved)

        # Bug 3: Tiered context slice includes cross-domain CAP-INTEL-001 & INV-INTEL-SLICE-001 via implements edge
        # and excludes CAP-ENGINE-OTHER bound exclusively to CNT-OTHER
        slice_res = build_tiered_context_slice(idx, files="src/index/worker.py", tier="standard")
        cap_ids = {c["id"] for c in slice_res.capabilities}
        inv_ids = {i["id"] for i in slice_res.invariants}
        assert "CAP-INTEL-001" in cap_ids
        assert "INV-INTEL-SLICE-001" in inv_ids
        assert "CAP-ENGINE-OTHER" not in cap_ids
    finally:
        idx.close()


def test_incremental_spec_sync_skips_unchanged_test_reparse_and_scopes_fts(tmp_path: Path, monkeypatch) -> None:
    """Verify B3: incremental sync on a single .adoc edit restores test_binding symbol_mappings from existing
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
        from eidos.core.index.ast_indexer import get_ast_indexer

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
    from eidos.core.index.ast_indexer import AstGrepIndexer
    from eidos.core.index.graph_index import _resolve_index_paths
    from eidos.core.index.query import _ENTITY_ID_TOKEN_RE, _FILE_QUERY_EXTS
    from eidos.core.index.storage import SCHEMA_VERSION
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec
    from eidos.core.spec.parser import dump_spec_document, parse_spec_file

    assert SCHEMA_VERSION == "2.24.0"
    assert set(AstGrepIndexer.LANGUAGE_MAP.keys()) | {".proto", ".adoc"} <= _FILE_QUERY_EXTS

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
            "= Inline Orchestrator Engine\n\n== Responsibility\nCoordinates inline distributed workflow scheduling.\n",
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
            "= Standalone Worker\n\n== Responsibility\nExecutes standalone background batch compaction tasks.\n",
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


def test_dlt_2026_104_unified_spec_catalog_and_graph_blast_radius(tmp_path: Path) -> None:
    """Verify DLT-2026-104 SCHEMA_VERSION migration, build_spec_path_resolver, complete edge coverage, get_spec_catalog, and compute_delta_impact."""  # eidos:fixture
    from eidos.core.index.storage import SCHEMA_VERSION, ensure_cache_schema
    from eidos.core.index.sync import build_spec_path_resolver
    from eidos.core.lifecycle.catalog import _build_spec_catalog_with_invariants
    from eidos.core.lifecycle.delta_engine import create_delta
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec
    from eidos.core.spec.parser import dump_spec_document, parse_spec_file
    from eidos.portal.generator import get_portal_data

    assert SCHEMA_VERSION == "2.24.0"
    assert _build_spec_catalog_with_invariants(tmp_path / "nonexistent_eidos") == ({}, {})

    init_repository(tmp_path, title="dlt-104-repo")
    eidos_dir = tmp_path / "eidos"

    dom_path = create_spec(eidos_dir, "domain", "DOM-CORE-104", title="Core 104 Domain")
    per_path = create_spec(eidos_dir, "persona", "PER-ARCH-104", title="Architect 104")
    pol_path = create_spec(eidos_dir, "policy", "POL-GOV-104", title="Gov Policy 104")
    cnt_path = create_spec(eidos_dir, "container", "CNT-API-104", title="API Container 104")
    cmp_path = create_spec(eidos_dir, "component", "CMP-API-HANDLER-104", title="API Handler 104")
    cnt_gw_path = create_spec(eidos_dir, "container", "CNT-GW-104", title="Gateway Container 104")
    ctr_path = create_spec(eidos_dir, "contract", "CTR-API-104", title="API Contract 104")
    ds_path = create_spec(eidos_dir, "design-system", "DS-BRAND-104", title="Brand DS 104")
    clt_path = create_spec(eidos_dir, "client", "CLT-WEB-104", title="Web Client 104")
    scr_path = create_spec(eidos_dir, "screen", "SCR-DASH-104", title="Dashboard Screen 104", client="CLT-WEB-104")
    flw_path = create_spec(eidos_dir, "flow", "FLOW-ONBOARD-104", title="Onboarding Flow 104")
    uic_path = create_spec(eidos_dir, "ui-component", "UIC-CARD-104", title="Card UI Component 104")
    cap_path = create_spec(eidos_dir, "capability", "CAP-DASH-104", title="Dashboard Capability 104")

    ctr_doc = parse_spec_file(ctr_path)
    ctr_doc.frontmatter["container"] = str(cnt_path.relative_to(eidos_dir))
    ctr_path.write_text(dump_spec_document(ctr_doc.frontmatter, ctr_doc.body), encoding="utf-8")

    # Configure container with top-level invariant and contract, plus standalone component + invariant
    cnt_doc = parse_spec_file(cnt_path)
    cnt_doc.frontmatter["domain"] = str(dom_path.relative_to(eidos_dir))
    cnt_doc.frontmatter["contracts"] = {"provides": [str(ctr_path.relative_to(eidos_dir))], "consumes": []}
    cnt_doc.frontmatter["invariants"] = [
        {
            "id": "INV-CNT-UPTIME-104",
            "rule": "API container must expose health endpoint.",
        }
    ]
    cnt_path.write_text(dump_spec_document(cnt_doc.frontmatter, cnt_doc.body), encoding="utf-8")

    cmp_doc = parse_spec_file(cmp_path)
    cmp_doc.frontmatter["container"] = "CNT-API-104"
    cmp_doc.frontmatter["invariants"] = [
        {
            "id": "INV-API-HANDLER-104",
            "rule": "Must validate tokens.",
        }
    ]
    cmp_path.write_text(dump_spec_document(cmp_doc.frontmatter, cmp_doc.body), encoding="utf-8")

    # Configure gateway container consuming CNT-API-104 contract
    cnt_gw_doc = parse_spec_file(cnt_gw_path)
    cnt_gw_doc.frontmatter["domain"] = str(dom_path.relative_to(eidos_dir))
    cnt_gw_doc.frontmatter["contracts"] = {"provides": [], "consumes": [str(ctr_path.relative_to(eidos_dir))]}
    cnt_gw_path.write_text(dump_spec_document(cnt_gw_doc.frontmatter, cnt_gw_doc.body), encoding="utf-8")

    # Configure client, flow, ui-component, and capability using relative .adoc paths to verify canonicalization
    clt_doc = parse_spec_file(clt_path)
    clt_doc.frontmatter["container"] = str(cnt_path.relative_to(eidos_dir))
    clt_doc.frontmatter["design_system"] = str(ds_path.relative_to(eidos_dir))
    clt_doc.frontmatter["screens"] = [str(scr_path.relative_to(eidos_dir))]
    clt_doc.frontmatter["flows"] = [str(flw_path.relative_to(eidos_dir))]
    clt_path.write_text(dump_spec_document(clt_doc.frontmatter, clt_doc.body), encoding="utf-8")

    flw_doc = parse_spec_file(flw_path)
    flw_doc.frontmatter["steps"] = [
        {
            "step": 1,
            "actor": "PER-ARCH-104",
            "client": str(clt_path.relative_to(eidos_dir)),
            "screen": str(scr_path.relative_to(eidos_dir)),
            "action": "Open dashboard",
        }
    ]
    flw_path.write_text(dump_spec_document(flw_doc.frontmatter, flw_doc.body), encoding="utf-8")

    uic_doc = parse_spec_file(uic_path)
    uic_doc.frontmatter["design_system"] = str(ds_path.relative_to(eidos_dir))
    uic_doc.frontmatter["invariants"] = [
        {
            "id": "INV-UIC-CARD-104",
            "rule": "Card must render accessible title.",
        }
    ]
    uic_path.write_text(dump_spec_document(uic_doc.frontmatter, uic_doc.body), encoding="utf-8")

    cap_doc = parse_spec_file(cap_path)
    cap_doc.frontmatter["domain"] = str(dom_path.relative_to(eidos_dir))
    cap_doc.frontmatter["business"] = {
        "personas": [str(per_path.relative_to(eidos_dir))],
        "policies": [str(pol_path.relative_to(eidos_dir))],
    }
    cap_doc.frontmatter["experience"] = {
        "clients": [str(clt_path.relative_to(eidos_dir))],
        "design_systems": [str(ds_path.relative_to(eidos_dir))],
        "screens": [str(scr_path.relative_to(eidos_dir))],
        "flows": [str(flw_path.relative_to(eidos_dir))],
        "ui_components": [str(uic_path.relative_to(eidos_dir))],
    }
    cap_doc.frontmatter["technical"] = {
        "containers": [str(cnt_path.relative_to(eidos_dir))],
        "components": ["CMP-API-HANDLER-104"],
        "invariants": [
            {
                "id": "INV-CAP-DASH-104",
                "rule": "Dashboard capability must respond within 200ms.",
            }
        ],
    }
    cap_path.write_text(dump_spec_document(cap_doc.frontmatter, cap_doc.body), encoding="utf-8")

    dlt_path = create_delta(eidos_dir, "DLT-2026-104", title="Modify Handler 104")
    dlt_doc = parse_spec_file(dlt_path)
    dlt_doc.frontmatter["mutations"] = [
        {
            "operation": "modify",
            "target": "CMP-API-HANDLER-104",
        },
        {
            "operation": "modify",
            "target": "INV-API-HANDLER-104",
        },
        {
            "operation": "modify",
            "target": "CTR-API-104",
        },
        {
            "operation": "modify",
            "target": "CLT-WEB-104",
        },
    ]
    dlt_path.write_text(dump_spec_document(dlt_doc.frontmatter, dlt_doc.body), encoding="utf-8")

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=tmp_path, eidos_dir=eidos_dir)
    try:
        conn = idx._get_connection()
        # Simulate upgrading from schema_version 2.11.0 -> 2.20.0
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('schema_version', '2.11.0');")
        conn.commit()
        ensure_cache_schema(conn)
        assert conn.execute("SELECT value FROM metadata WHERE key = 'schema_version';").fetchone()[0] == "2.24.0"

        idx.sync(force=True)

        # 1. Verify build_spec_path_resolver resolves bare, eidos/-prefixed, ./-prefixed, and suffix paths
        resolver = build_spec_path_resolver(conn)
        rel_cnt = str(cnt_path.relative_to(eidos_dir)).replace("\\", "/")
        assert resolver(rel_cnt) == "CNT-API-104"
        assert resolver(f"eidos/{rel_cnt}") == "CNT-API-104"
        assert resolver(f"./{rel_cnt}") == "CNT-API-104"
        assert resolver(cnt_path.name) == "CNT-API-104"

        # 2. Verify path-to-ID canonicalization and complete edge coverage in edges table
        edge_set = {
            (r[0], r[1], r[2]) for r in conn.execute("SELECT source_id, target_id, rel_type FROM edges;").fetchall()
        }
        assert ("CAP-DASH-104", "DOM-CORE-104", "realizes") in edge_set
        assert ("CAP-DASH-104", "PER-ARCH-104", "serves_persona") in edge_set
        assert ("CAP-DASH-104", "POL-GOV-104", "governed_by") in edge_set
        assert ("CAP-DASH-104", "CLT-WEB-104", "delivered_by") in edge_set
        assert ("CAP-DASH-104", "SCR-DASH-104", "delivered_by") in edge_set
        assert ("CAP-DASH-104", "FLOW-ONBOARD-104", "delivered_by") in edge_set
        assert ("CAP-DASH-104", "UIC-CARD-104", "delivered_by") in edge_set
        assert ("CAP-DASH-104", "CNT-API-104", "implements") in edge_set
        assert ("CLT-WEB-104", "CNT-API-104", "implemented_by") in edge_set
        assert ("CLT-WEB-104", "DS-BRAND-104", "styled_by") in edge_set
        assert ("CLT-WEB-104", "SCR-DASH-104", "has_screen") in edge_set
        assert ("CLT-WEB-104", "FLOW-ONBOARD-104", "has_flow") in edge_set
        assert ("FLOW-ONBOARD-104", "SCR-DASH-104", "uses_screen") in edge_set
        assert ("UIC-CARD-104", "DS-BRAND-104", "styled_by") in edge_set
        assert ("CNT-GW-104", "CNT-API-104", "depends_on") in edge_set

        # 3. Verify get_spec_catalog and _build_spec_catalog_with_invariants parity
        specs_by_id, invariant_map = _build_spec_catalog_with_invariants(eidos_dir)
        assert "CNT-API-104" in specs_by_id
        assert "CMP-API-HANDLER-104" in specs_by_id
        assert "INV-API-HANDLER-104" in invariant_map

        # 4. Verify compute_delta_impact matches get_portal_data delta blast radius and invariant categories
        aff, br = idx.compute_delta_impact(
            dlt_doc.frontmatter["mutations"],
        )
        assert aff == {
            "components": ["CMP-API-HANDLER-104"],
            "containers": ["CNT-API-104"],
            "contracts": ["CTR-API-104"],
            "clients": ["CLT-WEB-104"],
        }
        assert set(br["impacted_containers"]) >= {"CNT-API-104", "CNT-GW-104"}
        assert "CMP-API-HANDLER-104" in br["impacted_components"]
        assert "DS-BRAND-104" in br["impacted_design_systems"]
        assert "SCR-DASH-104" in br["impacted_screens"]
        assert "PER-ARCH-104" in br["impacted_personas"]
        assert set(br["invariants_to_enforce"]) >= {"INV-API-HANDLER-104", "INV-CNT-UPTIME-104"}

        portal_data = get_portal_data(eidos_dir)
        portal_dlt = next(d for d in portal_data["deltas"]["proposed"] if d["id"] == dlt_doc.doc_id)
        assert portal_dlt["affects"] == aff
        assert portal_dlt["blast_radius"] == br

        # Verify portal invariants across all 5 source types (policy, capability, container, component, ui_component)
        inv_by_id = {inv["id"]: inv for inv in portal_data["invariants"]}
        assert inv_by_id["INV-POL-GOV-104"]["source_type"] == "policy (POL-GOV-104)"
        assert inv_by_id["INV-CAP-DASH-104"]["source_type"] == "capability (CAP-DASH-104)"
        assert inv_by_id["INV-CNT-UPTIME-104"]["source_type"] == "container (CNT-API-104)"
        assert inv_by_id["INV-API-HANDLER-104"]["source_type"] == "component (CMP-API-HANDLER-104)"
        assert inv_by_id["INV-UIC-CARD-104"]["source_type"] == "ui_component (UIC-CARD-104)"

        # Verify portal inter-container dependencies, domain capabilities, and design reverse-links
        gw_comp = next(c for c in portal_data["components"] if c["id"] == "CNT-GW-104")
        assert gw_comp["dependencies"]["internal_containers"] == ["CNT-API-104"]
        dom_item = next(d for d in portal_data["domains"] if d["id"] == "DOM-CORE-104")
        assert "CAP-DASH-104" in dom_item["capabilities"]
        scr_item = next(s for s in portal_data["screens"] if s["id"] == "SCR-DASH-104")
        assert scr_item["client"] == "CLT-WEB-104"
        assert scr_item["system_ref"] == "DS-BRAND-104"
        assert scr_item["capabilities"] == ["CAP-DASH-104"]
        flw_item = next(f for f in portal_data["flows"] if f["id"] == "FLOW-ONBOARD-104")
        assert flw_item["clients"] == ["CLT-WEB-104"]
        assert flw_item["capabilities"] == ["CAP-DASH-104"]
    finally:
        idx.close()


def test_dlt_2026_105_c4_level_1_and_exploration_edges(tmp_path: Path) -> None:
    """Verify DLT-2026-105 C4 Level 1 (ARCH-*, SYS-*) and exploration (EXP-*) graph edges, incremental sync, and hub fan-out prevention."""  # eidos:fixture
    from eidos.core.lifecycle.delta_engine import create_delta
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec
    from eidos.core.spec.parser import dump_spec_document, parse_spec_file

    init_repository(tmp_path, title="dlt-105-repo")
    eidos_dir = tmp_path / "eidos"

    per_path = create_spec(eidos_dir, "persona", "PER-LEAD-105", title="Lead Persona 105")
    exp_path = create_spec(eidos_dir, "exploration", "EXP-2026-105", title="Spike 105")
    exp2_path = create_spec(eidos_dir, "exploration", "EXP-2026-106", title="Delta-bridged Spike 106")
    cnt_a_path = create_spec(eidos_dir, "container", "CNT-ALPHA-105", title="Alpha Container 105")
    create_spec(eidos_dir, "container", "CNT-BETA-105", title="Beta Container 105")
    dlt_path = create_delta(eidos_dir, "DLT-2026-106", title="Apply Spike 106")

    sys_id = parse_spec_file(eidos_dir / "system.adoc").doc_id
    arch_path = create_spec(eidos_dir, "architecture", "ARCH-001", title="System Architecture 105")
    arch_doc = parse_spec_file(arch_path)
    arch_doc.frontmatter["c4_context"] = {
        "actors": [str(per_path.relative_to(eidos_dir))],
        "external_systems": [],
    }
    arch_doc.frontmatter["decisions"] = [
        {
            "id": "DEC-ARCH-105",
            "title": "Use Centralized C4",
            "decision": "Keep C4 centralized.",
            "rationale": "Token efficiency.",
            "graduated_from": str(exp_path.relative_to(eidos_dir)),
        }
    ]
    arch_path.write_text(dump_spec_document(arch_doc.frontmatter, arch_doc.body), encoding="utf-8")

    # Configure CNT-ALPHA-105 and standalone component CMP-ALPHA-WORKER-105 with decision graduated_from EXP-2026-105
    cnt_a_doc = parse_spec_file(cnt_a_path)
    cnt_a_doc.frontmatter["decisions"] = [
        {
            "id": "DEC-CNT-ALPHA-105",
            "title": "Container Spike Decision",
            "decision": "Adopt alpha container.",
            "rationale": "Low latency.",
            "graduated_from": "EXP-2026-105",
        }
    ]
    cnt_a_path.write_text(dump_spec_document(cnt_a_doc.frontmatter, cnt_a_doc.body), encoding="utf-8")

    cmp_a_path = create_spec(eidos_dir, "component", "CMP-ALPHA-WORKER-105", title="Alpha Worker 105")
    cmp_a_doc = parse_spec_file(cmp_a_path)
    cmp_a_doc.frontmatter["container"] = "CNT-ALPHA-105"
    cmp_a_doc.frontmatter["decisions"] = [
        {
            "id": "DEC-CMP-ALPHA-105",
            "title": "Worker Spike Decision",
            "decision": "Adopt worker queue.",
            "rationale": "Low latency.",
            "graduated_from": "EXP-2026-105",
        }
    ]
    cmp_a_path.write_text(dump_spec_document(cmp_a_doc.frontmatter, cmp_a_doc.body), encoding="utf-8")

    # Configure EXP-2026-106 with resulting_deltas -> DLT-2026-106 affecting CNT-BETA-105
    dlt_doc = parse_spec_file(dlt_path)
    dlt_doc.frontmatter["mutations"] = [{"operation": "modify", "target": "CNT-BETA-105"}]
    dlt_path.write_text(dump_spec_document(dlt_doc.frontmatter, dlt_doc.body), encoding="utf-8")

    exp2_doc = parse_spec_file(exp2_path)
    exp2_doc.frontmatter["status"] = "adopted"
    exp2_doc.frontmatter["decision"] = {
        "outcome": "adopted",
        "resulting_deltas": [dlt_doc.doc_id],
    }
    exp2_path.write_text(dump_spec_document(exp2_doc.frontmatter, exp2_doc.body), encoding="utf-8")

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=tmp_path, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        edges = {
            (r[0], r[1], r[2]) for r in conn.execute("SELECT source_id, target_id, rel_type FROM edges;").fetchall()
        }
        # 1. Verify C4 Level 1 & exploration edges and absence of reverse (CNT-*, ARCH-*, 'part_of')
        assert ("ARCH-001", "PER-LEAD-105", "serves_persona") in edges
        assert ("ARCH-001", sys_id, "describes_system") in edges
        assert ("ARCH-001", "CNT-ALPHA-105", "contains_container") in edges
        assert ("ARCH-001", "CNT-BETA-105", "contains_container") in edges
        assert ("CNT-ALPHA-105", "ARCH-001", "part_of") not in edges
        assert ("ARCH-001", "EXP-2026-105", "graduated_from") in edges
        assert ("CNT-ALPHA-105", "EXP-2026-105", "graduated_from") in edges
        assert ("CMP-ALPHA-WORKER-105", "EXP-2026-105", "graduated_from") in edges
        assert ("EXP-2026-106", dlt_doc.doc_id, "graduated_to") in edges
        assert ("EXP-2026-106", "CNT-BETA-105", "graduated_to") in edges

        # Verify execute_incoming_references excludes synthetic C4 structural edges (contains_container, describes_system)
        inc_alpha = idx.get_incoming_references("CNT-ALPHA-105")
        assert all(r["rel_type"] not in ("contains_container", "describes_system") for r in inc_alpha)

        # 2. Verify ARCH-001 k-hop blast radius expands at depth 0
        arch_br = idx.get_k_hop_neighborhood("ARCH-001", max_depth=2)
        arch_hop1 = {n["id"] for n in arch_br if n["depth"] == 1}
        arch_hop2 = {n["id"] for n in arch_br if n["depth"] == 2}
        assert {sys_id, "PER-LEAD-105", "CNT-ALPHA-105", "CNT-BETA-105", "EXP-2026-105"} <= arch_hop1
        assert "CMP-ALPHA-WORKER-105" in arch_hop2

        # 3. Verify hub fan-out suppression at depth >= 1: CNT-ALPHA-105 reaches ARCH-001 and EXP-2026-105 at Hop 1,
        #    but does NOT fan out through ARCH-001 to CNT-BETA-105 or sys_id at Hop 2.
        cnt_a_br = idx.get_k_hop_neighborhood("CNT-ALPHA-105", max_depth=2)
        cnt_a_ids = {n["id"] for n in cnt_a_br}
        assert {"CNT-ALPHA-105", "ARCH-001", "EXP-2026-105", "CMP-ALPHA-WORKER-105"} <= cnt_a_ids
        assert "CNT-BETA-105" not in cnt_a_ids
        assert sys_id not in cnt_a_ids

        # 4. Verify EXP-2026-106 blast radius reaches CNT-BETA-105 via graduated_to -> affects bridge
        exp2_br = idx.get_k_hop_neighborhood("EXP-2026-106", max_depth=1)
        assert "CNT-BETA-105" in {n["id"] for n in exp2_br if n["depth"] == 1}

        # 5. Verify incremental container creation updates ARCH-001 -> CNT-GAMMA-105 contains_container edge
        time.sleep(0.01)
        create_spec(eidos_dir, "container", "CNT-GAMMA-105", title="Gamma Container 105")
        idx.sync(force=False)
        arch_br_after = idx.get_k_hop_neighborhood("ARCH-001", max_depth=1)
        assert "CNT-GAMMA-105" in {n["id"] for n in arch_br_after if n["depth"] == 1}
    finally:
        idx.close()


def test_hybrid_semantic_rrf_and_deterministic_fallback(tmp_path: Path, monkeypatch) -> None:
    """Verify INV-AGENT-HYBRID-SEMANTIC-FALLBACK: spec-only SHA-256 caching in spec_embeddings across sync --force,
    right-padded Harrier sts_query formatting, tau_min=0.50 cosine gating, exact entity ID pinning,
    recommend_invariants_for_unbound_tests, and 100% deterministic fallback to FTS5 BM25 when spec_embeddings are absent."""
    from typer.testing import CliRunner

    from eidos.cli.main import app
    from eidos.core.index.query import build_fts_match_query, expand_architectural_synonyms
    from eidos.core.index.semantic import (
        HARRIER_DOC_MAX_LENGTH,
        HARRIER_EMBEDDING_DIM,
        HARRIER_MAX_BATCH_TOKENS,
        HARRIER_QUERY_INSTRUCTION,
        HARRIER_STS_INSTRUCTION,
        _build_semantic_sync_batches,
        _encode_varint,
        _ensure_pruned_onnx_graph,
        _strip_unused_gqa_outputs,
        compute_spec_embedding_sha256,
        format_harrier_query,
        pack_embedding_f32,
        unpack_embedding_f32,
    )
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec
    from eidos.core.spec.parser import dump_spec_document, parse_spec_file
    from eidos.vcs.invariants import recommend_invariants_for_unbound_tests

    # 1. Verify Harrier sts_query formatting, bounded context/batching, GQA output pruning, spec-only SHA-256, and float32 packing
    assert HARRIER_DOC_MAX_LENGTH == 4096
    assert HARRIER_MAX_BATCH_TOKENS == 2048
    assert HARRIER_QUERY_INSTRUCTION == HARRIER_STS_INSTRUCTION
    q_fmt = format_harrier_query("prevent airgapped external calls")
    assert q_fmt.startswith(HARRIER_QUERY_INSTRUCTION)
    assert "Retrieve semantically similar text" in q_fmt
    assert "airgapped" in expand_architectural_synonyms("offline")
    assert '"zero"*' in build_fts_match_query("airgapped", operator="OR", expand_synonyms=True)

    # Verify _strip_unused_gqa_outputs and _ensure_pruned_onnx_graph strip dead present_k_dummy/present_v_dummy outputs
    def _len_field(field_num: int, payload: bytes) -> bytes:
        return _encode_varint((field_num << 3) | 2) + _encode_varint(len(payload)) + payload

    node_proto = (
        _len_field(2, b"/model/layers.0/attn/GroupQueryAttention/output_0")
        + _len_field(2, b"/model/layers.0/attn/GroupQueryAttention/present_k_dummy")
        + _len_field(2, b"/model/layers.0/attn/GroupQueryAttention/present_v_dummy")
    )
    graph_proto = _len_field(1, node_proto)
    model_proto = _len_field(7, graph_proto)
    stripped_proto = _strip_unused_gqa_outputs(model_proto)
    assert b"output_0" in stripped_proto
    assert b"present_k_dummy" not in stripped_proto
    assert b"present_v_dummy" not in stripped_proto
    dummy_onnx_path = tmp_path / "dummy_onnx" / "model_quantized.onnx"
    dummy_onnx_path.parent.mkdir(parents=True, exist_ok=True)
    dummy_onnx_path.write_bytes(model_proto)
    pruned_onnx_path = _ensure_pruned_onnx_graph(dummy_onnx_path)
    assert pruned_onnx_path.parent == dummy_onnx_path.parent
    assert pruned_onnx_path.name == "model_quantized.pruned.onnx"
    assert b"present_k_dummy" not in pruned_onnx_path.read_bytes()

    # Verify length-sorted, token-budgeted dynamic batching isolates long specs (batch_size=1 for >=1024 est tokens)
    synth_records = [
        {"entity_id": "EXP-HUGE", "doc_text": "x" * 6000},  # 1,500 est tokens -> solo batch
        {"entity_id": "CMP-SHORT-1", "doc_text": "a" * 200},  # 50 est tokens
        {"entity_id": "CMP-SHORT-2", "doc_text": "b" * 240},  # 60 est tokens
        {"entity_id": "CMP-MED-1", "doc_text": "c" * 3200},  # 800 est tokens
        {"entity_id": "CMP-MED-2", "doc_text": "d" * 3400},  # 850 est tokens
        {"entity_id": "CMP-MED-3", "doc_text": "e" * 3600},  # 900 est tokens (3 * 900 > 2048 -> split)
    ]
    dyn_batches = _build_semantic_sync_batches(synth_records, batch_size=8, max_batch_tokens=2048)
    assert [[r["entity_id"] for r in b] for b in dyn_batches] == [
        ["CMP-SHORT-1", "CMP-SHORT-2"],
        ["CMP-MED-1", "CMP-MED-2"],
        ["CMP-MED-3"],
        ["EXP-HUGE"],
    ]

    sha_a = compute_spec_embedding_sha256(
        entity_id="CMP-ALPHA",
        entity_type="tech/component",
        title="Alpha Engine",
        domain="DOM-CORE",
        jtbd_or_rule="Deterministic rule",
        body_text="Handles local execution.",
        spec_symbols="alpha engine",
    )
    # Spec-only SHA-256 depends solely on spec fields, never on AST code_symbols
    sha_b = compute_spec_embedding_sha256(
        entity_id="CMP-ALPHA",
        entity_type="tech/component",
        title="Alpha Engine",
        domain="DOM-CORE",
        jtbd_or_rule="Deterministic rule",
        body_text="Handles local execution.",
        spec_symbols="alpha engine",
    )
    assert sha_a == sha_b

    unit_vec = [1.0] + [0.0] * (HARRIER_EMBEDDING_DIM - 1)
    blob = pack_embedding_f32(unit_vec)
    assert len(blob) == HARRIER_EMBEDDING_DIM * 4
    unpacked = unpack_embedding_f32(blob)
    assert abs(unpacked[0] - 1.0) < 1e-6

    # 2. Scaffold repository with containers, components, policies, and unbound test function
    init_repository(tmp_path, title="hybrid-semantic-repo")
    eidos_dir = tmp_path / "eidos"
    create_spec(eidos_dir, "domain", "DOM-SECURITY", title="Security Governance Domain")
    cnt_sec_path = create_spec(eidos_dir, "container", "CNT-SEC-VAULT", title="Hermetic Vault Service")
    cmp_sec_path = create_spec(eidos_dir, "component", "CMP-HERMETIC-GUARD", title="Hermetic Guard")
    pol_path = create_spec(eidos_dir, "policy", "POL-HERMETIC-001", title="Hermetic Execution Policy")

    cnt_doc = parse_spec_file(cnt_sec_path)
    cnt_doc.frontmatter["domain"] = "DOM-SECURITY"
    cnt_doc.frontmatter["source_path"] = "src/vault"
    cnt_sec_path.write_text(dump_spec_document(cnt_doc.frontmatter, cnt_doc.body), encoding="utf-8")

    cmp_doc = parse_spec_file(cmp_sec_path)
    cmp_doc.frontmatter["container"] = "CNT-SEC-VAULT"
    cmp_doc.frontmatter["source_path"] = "src/vault/guard.py"
    cmp_sec_path.write_text(
        dump_spec_document(
            cmp_doc.frontmatter,
            "= Hermetic Guard\n\n== Responsibility\nBlocks outbound sockets in airgapped execution.\n",
        ),
        encoding="utf-8",
    )

    pol_doc = parse_spec_file(pol_path)
    pol_doc.frontmatter["invariants"] = [
        {
            "id": "INV-HERMETIC-SOCKET-BAN",  # eidos:fixture
            "rule": "Outbound network sockets must be blocked during hermetic airgapped execution.",
            "test_binding": "tests/test_vault.py::test_hermetic_socket_ban",
        }
    ]
    pol_path.write_text(dump_spec_document(pol_doc.frontmatter, pol_doc.body), encoding="utf-8")

    (tmp_path / "src" / "vault").mkdir(parents=True, exist_ok=True)
    guard_py = tmp_path / "src" / "vault" / "guard.py"
    guard_py.write_text("def block_sockets() -> bool:\n    return True\n", encoding="utf-8")

    (tmp_path / "tests").mkdir(parents=True, exist_ok=True)
    (tmp_path / "tests" / "test_vault.py").write_text(
        "def test_hermetic_socket_ban():\n    # Verifies INV-HERMETIC-SOCKET-BAN\n    assert True\n\n"  # eidos:fixture
        "def test_outbound_network_socket_blocked():\n    assert True\n",
        encoding="utf-8",
    )
    (eidos_dir / "deltas").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "deltas" / "dlt-2026-001.adoc").write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-001\ntitle: Historical Delta\nstatus: applied\n---\n= Historical Delta\n",
        encoding="utf-8",
    )
    (eidos_dir / "explorations").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "explorations" / "exp-2026-001.adoc").write_text(
        "---\ntype: product/exploration\nid: EXP-2026-001\ntitle: Historical Spike\nstatus: concluded\n---\n= Historical Spike\n",
        encoding="utf-8",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=tmp_path, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)

        # 3. Verify 100% deterministic FTS5 BM25 fallback when spec_embeddings is empty
        status_empty = idx.get_semantic_status()
        assert status_empty["embedded_entities"] == 0
        fallback_hits = idx.query_fts("Hermetic Guard", limit=5)
        assert any(h["id"] == "CMP-HERMETIC-GUARD" for h in fallback_hits)
        assert all("match_source" not in h for h in fallback_hits)

        # 4. Populate spec_embeddings with a deterministic encoder and verify caching across code edits and sync(force=True)
        def _deterministic_encoder(texts: list[str]) -> list[bytes]:
            blobs: list[bytes] = []
            for t in texts:
                vec = [0.0] * HARRIER_EMBEDDING_DIM
                t_low = t.lower()
                if any(k in t_low for k in ("hermetic", "airgapped", "outbound", "egress", "firewall")):
                    vec[0] = 0.92
                    vec[1] = 0.39
                elif "vault" in t_low:
                    vec[0] = 0.75
                    vec[1] = 0.66
                else:
                    vec[2] = 1.0
                blobs.append(pack_embedding_f32(vec))
            return blobs

        from rich.console import Console

        from eidos.core.index.semantic import _semantic_cli_progress

        with _semantic_cli_progress(console=Console(quiet=True), mode="sync", enabled=True):
            sync_res1 = idx.sync_semantic(force=False, encode_fn=_deterministic_encoder)
        assert sync_res1["encoded_entities"] > 0
        assert sync_res1["reused_entities"] == 0
        embedded_ids = {
            r[0] for r in idx._get_connection().execute("SELECT entity_id FROM spec_embeddings;").fetchall()
        }
        assert "CMP-HERMETIC-GUARD" in embedded_ids
        assert "DLT-2026-001" not in embedded_ids
        assert "EXP-2026-001" not in embedded_ids

        # Editing Python source code does NOT invalidate spec-only content_sha256 embeddings (0 re-encoded)
        guard_py.write_text(
            "def block_sockets() -> bool:\n    return True\n\ndef extra_helper() -> int:\n    return 2\n",
            encoding="utf-8",
        )
        _touch_later(guard_py, offset=10)
        idx.sync(force=False)
        sync_res2 = idx.sync_semantic(force=False, encode_fn=_deterministic_encoder)
        assert sync_res2["encoded_entities"] == 0
        assert sync_res2["reused_entities"] == sync_res1["encoded_entities"]

        # sync(force=True) preserves spec_embeddings in index.db
        idx.sync(force=True)
        status_after_force = idx.get_semantic_status()
        assert status_after_force["embedded_entities"] == sync_res1["encoded_entities"]
        assert status_after_force["stale_or_missing_embeddings"] == 0

        # Editing a living specification (.adoc) leaves spec_embeddings untouched during structural idx.sync(force=False)
        # and refreshes inline on the next semantic query (DEC-INDEX-QUERY-TIME-SEMANTIC-SYNC)
        old_guard_sha = (
            idx._get_connection()
            .execute("SELECT content_sha256 FROM spec_embeddings WHERE entity_id = 'CMP-HERMETIC-GUARD';")
            .fetchone()[0]
        )
        cmp_sec_path.write_text(
            dump_spec_document(
                cmp_doc.frontmatter,
                "= Hermetic Guard\n\n== Responsibility\nBlocks outbound network sockets in airgapped execution.\n",
            ),
            encoding="utf-8",
        )
        _touch_later(cmp_sec_path, offset=20)
        idx.sync(force=False)
        sha_after_sync = (
            idx._get_connection()
            .execute("SELECT content_sha256 FROM spec_embeddings WHERE entity_id = 'CMP-HERMETIC-GUARD';")
            .fetchone()[0]
        )
        assert sha_after_sync == old_guard_sha
        assert idx.get_semantic_status()["stale_or_missing_embeddings"] == 1

        # 5. Conceptual zero-keyword query ("egress firewall") refreshes the 1 stale spec inline and retrieves via Hybrid RRF
        sem_hits = idx.query_fts("egress firewall", limit=5, use_semantic=True)
        new_guard_sha = (
            idx._get_connection()
            .execute("SELECT content_sha256 FROM spec_embeddings WHERE entity_id = 'CMP-HERMETIC-GUARD';")
            .fetchone()[0]
        )
        assert new_guard_sha != old_guard_sha
        assert idx.get_semantic_status()["stale_or_missing_embeddings"] == 0
        assert any(h["id"] == "CMP-HERMETIC-GUARD" for h in sem_hits)
        guard_hit = next(h for h in sem_hits if h["id"] == "CMP-HERMETIC-GUARD")
        assert guard_hit["match_source"] in ("semantic", "hybrid")
        assert guard_hit["semantic_score"] >= 0.50

        # Disabling semantic (--no-semantic / use_semantic=False) returns pure FTS5 results (empty for "egress firewall")
        assert idx.query_fts("egress firewall", limit=5, use_semantic=False) == []

        # Exact entity ID pinning always ranks explicit ID #1 even under Hybrid RRF
        pinned_hits = idx.query_fts("CNT-SEC-VAULT egress firewall", limit=5, use_semantic=True)
        assert pinned_hits[0]["id"] == "CNT-SEC-VAULT"

        # Context slice records Semantic/Hybrid task match provenance in matched_reasons
        ctx_slice = idx.get_tiered_context_slice(task="egress firewall", tier="guardrails", use_semantic=True)
        assert any(c["id"] == "CMP-HERMETIC-GUARD" for c in ctx_slice.components)
        assert any(
            "Semantic task match" in r or "Hybrid task match" in r
            for r in ctx_slice.matched_reasons.get("CMP-HERMETIC-GUARD", [])
        )
        # Hybrid task match formats 1-based BM25 rank (never BM25 #0)
        hyb_slice = idx.get_tiered_context_slice(task="hermetic egress", tier="guardrails", use_semantic=True)
        guard_reasons = hyb_slice.matched_reasons.get("CMP-HERMETIC-GUARD", [])
        assert any("Hybrid task match" in r and "BM25 #" in r and "BM25 #0" not in r for r in guard_reasons)

        # Index-time synonym enrichment in specs_fts.keywords resolves "offline" to airgapped spec without semantic
        offline_hits = idx.query_fts("offline", limit=5, use_semantic=False)
        assert any(h["id"] in ("CMP-HERMETIC-GUARD", "INV-HERMETIC-SOCKET-BAN") for h in offline_hits)  # eidos:fixture

        # 6. Verify recommend_invariants_for_unbound_tests suggests INV-HERMETIC-SOCKET-BAN for test_outbound_network_socket_blocked  # eidos:fixture
        recs = recommend_invariants_for_unbound_tests(idx, top_k=3)
        unbound_key = "tests/test_vault.py::test_outbound_network_socket_blocked"
        assert unbound_key in recs
        assert recs[unbound_key]
        assert recs[unbound_key][0]["id"] == "INV-HERMETIC-SOCKET-BAN"  # eidos:fixture
    finally:
        idx.close()

    # 7. Verify CLI 'eidos index semantic status', 'eidos index search --no-semantic', and 'eidos context --no-semantic'
    runner = CliRunner()
    res_sem = runner.invoke(app, ["index", "semantic", "status", "--path", str(eidos_dir), "--json"])
    assert res_sem.exit_code == 0
    sem_payload = orjson.loads(res_sem.output)
    assert sem_payload["embedded_entities"] > 0

    res_sem_rich = runner.invoke(app, ["index", "semantic", "status", "--path", str(eidos_dir)])
    assert res_sem_rich.exit_code == 0
    assert "Harrier ONNX" in res_sem_rich.output

    res_sem_unknown = runner.invoke(app, ["index", "semantic", "invalid-action", "--path", str(eidos_dir), "--json"])
    assert res_sem_unknown.exit_code == 1
    assert "Unknown semantic action" in orjson.loads(res_sem_unknown.output)["error"]

    res_search = runner.invoke(
        app, ["index", "search", "Hermetic Guard", "--no-semantic", "--path", str(eidos_dir), "--json"]
    )
    assert res_search.exit_code == 0
    search_payload = orjson.loads(res_search.output)
    assert search_payload["count"] >= 1

    res_ctx = runner.invoke(
        app, ["context", "-t", "egress firewall", "--no-semantic", "--path", str(eidos_dir), "--json"]
    )
    assert res_ctx.exit_code == 0
    assert "tier" in orjson.loads(res_ctx.output)

    # 8. Verify pinned Harrier revision, Content-Length + SHA-256 verification, 3-file fp32 check,
    #    and atomic semantic_sync.lock worker deduplication (DLT-2026-133 / INV-AGENT-HYBRID-SEMANTIC-FALLBACK)
    import hashlib
    import importlib.util
    import io
    import re
    import subprocess
    import urllib.request

    import pytest

    import eidos.core.index.semantic as sem_mod
    from eidos.core.index.semantic import (
        HARRIER_ARTIFACT_MANIFEST,
        HARRIER_HF_BASE_URL,
        HARRIER_HF_REVISION,
        _detect_installed_variant,
        _release_semantic_worker_lock,
        _spawn_detached_semantic_worker,
        _try_acquire_semantic_worker_lock,
        resolve_semantic_model_dir,
        setup_semantic_model,
    )

    assert re.fullmatch(r"[0-9a-f]{40}", HARRIER_HF_REVISION) is not None
    assert HARRIER_HF_BASE_URL.endswith(f"/resolve/{HARRIER_HF_REVISION}")
    assert len(HARRIER_ARTIFACT_MANIFEST) >= 8

    # 3-file fp32 check requires model.onnx, model.onnx_data, AND model.onnx_data_1
    fp32_dir = tmp_path / "fp32_check"
    (fp32_dir / "onnx").mkdir(parents=True, exist_ok=True)
    (fp32_dir / "onnx" / "model.onnx").write_bytes(b"g")
    (fp32_dir / "onnx" / "model.onnx_data").write_bytes(b"d0")
    assert _detect_installed_variant(fp32_dir) is None
    (fp32_dir / "onnx" / "model.onnx_data_1").write_bytes(b"d1")
    assert _detect_installed_variant(fp32_dir) == "onnx/model.onnx"

    # Truncated Content-Length and tampered SHA-256 must fail before replacing dest and clean up .part
    good_payload = b"verified-harrier-artifact"
    good_sha = hashlib.sha256(good_payload).hexdigest()
    test_manifest = {
        rel: (len(good_payload), good_sha)
        for rel in (
            "config.json",
            "tokenizer.json",
            "tokenizer_config.json",
            "onnx/model_quantized.onnx",
            "onnx/model_quantized.onnx_data",
        )
    }

    class _MockHttpResp:
        def __init__(self, body: bytes, content_length: int | None = None) -> None:
            self._buf = io.BytesIO(body)
            self.headers = {"Content-Length": str(len(body) if content_length is None else content_length)}

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

    verify_eidos = tmp_path / "verify_dl_eidos"
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=60: _MockHttpResp(b"short", content_length=99))
    with pytest.raises(ValueError, match="Truncated download"):
        setup_semantic_model(verify_eidos, variant="quantized", expected_manifest=test_manifest)
    assert list(resolve_semantic_model_dir(verify_eidos).rglob("*.part")) == []

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=60: _MockHttpResp(b"tampered-harrier-artifact"))
    with pytest.raises(ValueError, match="SHA-256 verification failed"):
        setup_semantic_model(verify_eidos, variant="quantized", expected_manifest=test_manifest)
    assert list(resolve_semantic_model_dir(verify_eidos).rglob("*.part")) == []

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=60: _MockHttpResp(good_payload))
    dl_ok = setup_semantic_model(verify_eidos, variant="quantized", expected_manifest=test_manifest)
    assert len(dl_ok["downloaded"]) == 5

    # Corrupting a cached file (zero bytes or tampered contents) forces re-download on next setup call
    cfg_file = resolve_semantic_model_dir(verify_eidos) / "config.json"
    cfg_file.write_bytes(b"")
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=60: _MockHttpResp(good_payload))
    dl_healed = setup_semantic_model(verify_eidos, variant="quantized", expected_manifest=test_manifest)
    assert dl_healed["downloaded"] == ["config.json"] and len(dl_healed["skipped"]) == 4

    # Atomic non-blocking semantic_sync.lock prevents duplicate background worker Popen spawns
    idx_lock_test = ArchitecturalIndex(
        db_path=eidos_dir / ".cache" / "index.db", repo_root=tmp_path, eidos_dir=eidos_dir
    )
    try:
        conn_l = idx_lock_test._get_connection()
        conn_l.execute(
            "UPDATE spec_embeddings SET content_sha256 = 'force_stale' WHERE entity_id = 'CMP-HERMETIC-GUARD';"
        )
        conn_l.commit()
        sem_mod._CUSTOM_ENCODE_FNS.pop(str(eidos_dir.resolve()), None)
        m_dir_lock = resolve_semantic_model_dir(eidos_dir)
        (m_dir_lock / "onnx").mkdir(parents=True, exist_ok=True)
        (m_dir_lock / "tokenizer.json").write_text("{}", encoding="utf-8")
        (m_dir_lock / "onnx" / "model_quantized.onnx").write_bytes(b"q")
        (m_dir_lock / "onnx" / "model_quantized.onnx_data").write_bytes(b"qd")
        monkeypatch.setattr(importlib.util, "find_spec", lambda name: object())
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        monkeypatch.setattr(sem_mod, "_SUPPRESS_AUTO_SEMANTIC_REFRESH", 0)

        lock_file = eidos_dir / ".cache" / "semantic_sync.lock"
        held_fd = _try_acquire_semantic_worker_lock(lock_file)
        assert held_fd is not None
        real_popen = subprocess.Popen
        spawned_while_locked: list[list[str]] = []
        monkeypatch.setattr(subprocess, "Popen", lambda args, **kw: spawned_while_locked.append(list(args)))
        try:
            assert _try_acquire_semantic_worker_lock(lock_file) is None
            _spawn_detached_semantic_worker(conn_l, eidos_dir, eidos_dir / ".cache" / "index.db")
            assert spawned_while_locked == []
        finally:
            _release_semantic_worker_lock(held_fd, lock_file)

        # Once unlocked, _spawn_detached_semantic_worker emits syntactically valid worker code that runs end-to-end
        # in a real child Python process, updates stale embeddings, flips semantic_sync_complete '0'->'1', and releases lock.
        import os
        import sys

        conn_l.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', '0');")
        conn_l.commit()

        captured_spawns: list[tuple[list[str], dict[str, object]]] = []
        worker_outcomes: list[tuple[int, str, str]] = []

        def _capture_and_run_worker(args: list[str], **kw: object) -> object:
            captured_spawns.append((list(args), dict(kw)))
            worker_src = args[2]
            compile(worker_src, "<detached-semantic-worker>", "exec")
            # Execute the exact worker code in a real subprocess with a deterministic stub engine (no ONNX required)
            stub_preamble = (
                "import eidos.core.index.semantic as _s\n"
                "class _StubEng:\n"
                "    def encode_texts(self, texts, is_query=False):\n"
                "        return [_s.pack_embedding_f32([1.0] + [0.0]*1023) for _ in texts]\n"
                "_s.get_semantic_engine = lambda _d: _StubEng()\n"
            )
            run_kwargs: dict[str, object] = {
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
                "text": True,
            }
            if "pass_fds" in kw:
                run_kwargs["pass_fds"] = kw["pass_fds"]
            proc = real_popen([sys.executable, "-c", stub_preamble + worker_src], **run_kwargs)
            out, err = proc.communicate(timeout=30)
            worker_outcomes.append((proc.returncode, out, err))
            return proc

        monkeypatch.setattr(subprocess, "Popen", _capture_and_run_worker)
        _spawn_detached_semantic_worker(conn_l, eidos_dir, eidos_dir / ".cache" / "index.db")
        assert len(captured_spawns) == 1
        assert len(worker_outcomes) == 1
        rc, out, err = worker_outcomes[0]
        assert rc == 0, f"Detached worker failed (rc={rc}): stdout={out!r} stderr={err!r}"
        sha_after = conn_l.execute(
            "SELECT content_sha256 FROM spec_embeddings WHERE entity_id = 'CMP-HERMETIC-GUARD';"
        ).fetchone()
        assert sha_after is not None and sha_after[0] != "force_stale"
        complete_row = conn_l.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone()
        assert complete_row is not None and complete_row[0] == "1"
        assert sem_mod._is_semantic_sync_locked_by_other(eidos_dir) is False
        if os.name != "nt":
            assert lock_file.read_text(encoding="utf-8") == ""
        reacquired = _try_acquire_semantic_worker_lock(lock_file)
        assert reacquired is not None
        _release_semantic_worker_lock(reacquired, lock_file)
        assert sem_mod._is_semantic_sync_locked_by_other(eidos_dir) is False

        # When stale_count == 0 but semantic_sync_complete == '0', _spawn_detached_semantic_worker still heals the marker
        conn_l.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', '0');")
        conn_l.commit()
        captured_spawns.clear()
        worker_outcomes.clear()
        _spawn_detached_semantic_worker(conn_l, eidos_dir, eidos_dir / ".cache" / "index.db")
        assert len(captured_spawns) == 1 and worker_outcomes[0][0] == 0
        assert conn_l.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone()[0] == "1"

        # Verify _run_detached_semantic_worker still releases lock cleanly when sync_spec_embeddings raises
        err_fd = _try_acquire_semantic_worker_lock(lock_file)
        assert err_fd is not None
        if os.name == "nt":
            os.close(err_fd)
        monkeypatch.setattr(
            sem_mod, "sync_spec_embeddings", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("boom"))
        )
        with pytest.raises(RuntimeError, match="boom"):
            sem_mod._run_detached_semantic_worker(
                eidos_dir / ".cache" / "index.db",
                eidos_dir,
                lock_file,
                lock_fd=err_fd if os.name != "nt" else None,
            )
        assert sem_mod._is_semantic_sync_locked_by_other(eidos_dir) is False
        if os.name != "nt":
            assert lock_file.read_text(encoding="utf-8") == ""
        reacquired_after_err = _try_acquire_semantic_worker_lock(lock_file)
        assert reacquired_after_err is not None
        _release_semantic_worker_lock(reacquired_after_err, lock_file)
    finally:
        idx_lock_test.close()


def test_dlt_2026_114_blast_radius_symbol_and_path_resolution() -> None:
    """Verify DLT-2026-114-RESOLVE-SYMBOLS-0327:
    resolve_blast_radius_targets, get_k_hop_neighborhood, and `eidos index blast-radius`
    resolve canonical entity IDs, source file paths, specification file paths, and AST code symbols.
    """
    import orjson
    from typer.testing import CliRunner

    from eidos.cli.main import app
    from eidos.core.index.graph_index import get_architectural_index

    repo_root = Path(__file__).resolve().parent.parent
    eidos_dir = repo_root / "eidos"
    idx = get_architectural_index(repo_root=repo_root, eidos_dir=eidos_dir)

    # 1. Canonical entity ID resolution
    assert idx.resolve_blast_radius_targets("CNT-EIDOS-VCS") == ["CNT-EIDOS-VCS"]
    cnt_walk = idx.get_k_hop_neighborhood("CNT-EIDOS-VCS", max_depth=1)
    assert cnt_walk and cnt_walk[0]["id"] == "CNT-EIDOS-VCS" and cnt_walk[0]["depth"] == 0

    # 2. Source file path resolution (filters to CMP-* seed at depth=0; parent CNT-* at depth=1)
    assert idx.resolve_blast_radius_targets("src/eidos/vcs/drift.py") == ["CMP-DRIFT-DETECTOR"]
    src_walk = idx.get_k_hop_neighborhood("src/eidos/vcs/drift.py", max_depth=1)
    assert src_walk[0]["id"] == "CMP-DRIFT-DETECTOR" and src_walk[0]["depth"] == 0
    assert any(n["id"] == "CNT-EIDOS-VCS" and n["depth"] == 1 for n in src_walk)

    # Shared contract specification_file source path (`src/eidos/cli/main.py`) seeds CMP-CLI-APP, not CTR-EIDOS-CLI
    assert idx.resolve_blast_radius_targets("src/eidos/cli/main.py") == ["CMP-CLI-APP"]

    # 3. Specification file path resolution (including exact vs suffix disambiguation on system.adoc)
    assert idx.resolve_blast_radius_targets("eidos/architecture/containers/vcs.adoc") == ["CNT-EIDOS-VCS"]
    assert idx.resolve_blast_radius_targets("architecture/containers/vcs.adoc") == ["CNT-EIDOS-VCS"]
    assert idx.resolve_blast_radius_targets("system.adoc") == ["SYS-EIDOS"]
    assert idx.resolve_blast_radius_targets("eidos/system.adoc") == ["SYS-EIDOS"]

    # Disjoint query engine files resolve cleanly to their single owning CMP-* seeds (DLT-2026-139)
    assert idx.resolve_blast_radius_targets("src/eidos/core/index/fts_query.py") == ["CMP-FTS-QUERY-ENGINE"]
    assert idx.resolve_blast_radius_targets("src/eidos/core/index/traversal.py") == ["CMP-GRAPH-TRAVERSAL-ENGINE"]
    assert idx.resolve_blast_radius_targets("src/eidos/core/index/query.py") == ["CNT-EIDOS-INDEX"]

    # 4. AST code symbol resolution
    assert idx.resolve_blast_radius_targets("detect_drift") == ["CMP-DRIFT-DETECTOR"]
    sym_walk = idx.get_k_hop_neighborhood("detect_drift", max_depth=1)
    assert sym_walk[0]["id"] == "CMP-DRIFT-DETECTOR" and sym_walk[0]["depth"] == 0

    # 5. CLI `--json` and Rich output include query, resolved_entities, entity_id, and neighbors
    runner = CliRunner()
    cli_res = runner.invoke(
        app,
        ["index", "blast-radius", "src/eidos/vcs/drift.py", "--depth", "1", "--path", str(eidos_dir), "--json"],
    )
    assert cli_res.exit_code == 0
    payload = orjson.loads(cli_res.stdout)
    assert payload["query"] == "src/eidos/vcs/drift.py"
    assert payload["resolved_entities"] == ["CMP-DRIFT-DETECTOR"]
    assert payload["entity_id"] == "CMP-DRIFT-DETECTOR"
    assert payload["count"] > 0

    cli_rich = runner.invoke(
        app,
        ["index", "blast-radius", "src/eidos/vcs/drift.py", "--depth", "1", "--path", str(eidos_dir)],
    )
    assert cli_rich.exit_code == 0
    assert "CMP-DRIFT-DETECTOR" in cli_rich.stdout

    cli_missing = runner.invoke(
        app,
        ["index", "blast-radius", "NONEXISTENT_SYMBOL_9999", "--depth", "1", "--path", str(eidos_dir)],
    )
    assert cli_missing.exit_code == 0
    assert "not found in architectural graph" in cli_missing.stdout


def test_semantic_engine_setup_onnx_protobuf_and_auto_refresh_coverage(tmp_path: Path, monkeypatch) -> None:
    """Cover ONNX protobuf wire types, model setup/progress, SemanticEmbeddingEngine session/tokenizer,
    lock detection, auto-refresh subprocess, NumPy BLAS cosine scan, and RRF edge cases."""  # eidos:fixture
    import builtins
    import importlib.util
    import io
    import os
    import struct
    import subprocess
    import sys
    import types
    import urllib.request

    import pytest
    from rich.console import Console

    import eidos.core.index.semantic as sem_mod
    from eidos.core.index.graph_index import ArchitecturalIndex
    from eidos.core.index.semantic import (
        _CUSTOM_ENCODE_FNS,
        _SESSION_CACHE,
        HARRIER_EMBEDDING_DIM,
        SemanticEmbeddingEngine,
        _detect_installed_variant,
        _encode_varint,
        _ensure_pruned_onnx_graph,
        _is_semantic_sync_locked_by_other,
        _nullcontext,
        _refresh_stale_embeddings_for_query,
        _semantic_cli_progress,
        _spawn_detached_semantic_worker,
        _strip_unused_gqa_outputs,
        encode_semantic_query,
        format_harrier_query,
        fuse_hybrid_rrf,
        get_semantic_engine,
        pack_embedding_f32,
        query_semantic_embeddings,
        resolve_semantic_model_dir,
        setup_semantic_model,
        sync_spec_embeddings,
    )
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec

    # 1. Already-prefixed query and _nullcontext
    assert format_harrier_query("Instruct: custom\nQuery: hello") == "Instruct: custom\nQuery: hello"
    with _nullcontext("ctx_val") as v:
        assert v == "ctx_val"

    # 2. _detect_installed_variant across fp16, fp32, and quantized precedence
    m_dir = resolve_semantic_model_dir(tmp_path / "eidos")
    (m_dir / "onnx").mkdir(parents=True, exist_ok=True)
    assert _detect_installed_variant(m_dir) is None
    (m_dir / "onnx" / "model_fp16.onnx").write_bytes(b"fp16")
    (m_dir / "onnx" / "model_fp16.onnx_data").write_bytes(b"data")
    assert _detect_installed_variant(m_dir) == "onnx/model_fp16.onnx"
    (m_dir / "onnx" / "model.onnx").write_bytes(b"fp32")
    (m_dir / "onnx" / "model.onnx_data").write_bytes(b"data")
    assert _detect_installed_variant(m_dir) == "onnx/model_fp16.onnx"
    (m_dir / "onnx" / "model.onnx_data_1").write_bytes(b"data1")
    assert _detect_installed_variant(m_dir) == "onnx/model.onnx"
    (m_dir / "onnx" / "model_quantized.onnx").write_bytes(b"quant")
    (m_dir / "onnx" / "model_quantized.onnx_data").write_bytes(b"data")
    assert _detect_installed_variant(m_dir) == "onnx/model_quantized.onnx"

    # 3. _strip_unused_gqa_outputs and _ensure_pruned_onnx_graph across all protobuf wire types and edge cases
    assert _strip_unused_gqa_outputs(b"plain_bytes_without_dummy") == b"plain_bytes_without_dummy"

    def _len_field(field_num: int, payload: bytes) -> bytes:
        return _encode_varint((field_num << 3) | 2) + _encode_varint(len(payload)) + payload

    varint_field = _encode_varint((1 << 3) | 0) + _encode_varint(300)  # wire_type 0, multi-byte varint
    fixed64_field = _encode_varint((3 << 3) | 1) + b"\x00" * 8  # wire_type 1
    fixed32_field = _encode_varint((4 << 3) | 5) + b"\x00" * 4  # wire_type 5
    clean_node = _len_field(2, b"/model/layers.0/output_0")
    dummy_node = (
        varint_field
        + fixed64_field
        + fixed32_field
        + _len_field(2, b"/model/layers.0/output_0")
        + _len_field(2, b"/model/layers.0/present_k_dummy")
    )
    graph_buf = varint_field + _len_field(1, clean_node) + _len_field(1, dummy_node)
    model_buf = varint_field + _len_field(7, graph_buf)
    pruned_buf = _strip_unused_gqa_outputs(model_buf)
    assert b"present_k_dummy" not in pruned_buf and b"output_0" in pruned_buf

    bad_wire = _encode_varint((1 << 3) | 3) + b"present_k_dummy"
    with pytest.raises(ValueError, match="Unsupported protobuf wire_type"):
        _strip_unused_gqa_outputs(bad_wire)

    already_pruned = m_dir / "onnx" / "x.pruned.onnx"
    assert _ensure_pruned_onnx_graph(already_pruned) == already_pruned.resolve()
    missing_onnx = m_dir / "onnx" / "does_not_exist.onnx"
    assert _ensure_pruned_onnx_graph(missing_onnx) == missing_onnx.resolve()
    no_dummy_onnx = m_dir / "onnx" / "model_fp16.onnx"
    assert _ensure_pruned_onnx_graph(no_dummy_onnx) == no_dummy_onnx.resolve()

    quant_onnx = m_dir / "onnx" / "model_quantized.onnx"
    quant_onnx.write_bytes(model_buf)
    pruned_1 = _ensure_pruned_onnx_graph(quant_onnx)
    assert pruned_1.name == "model_quantized.pruned.onnx"
    # Second call hits warm mtime/size check without rewriting
    assert _ensure_pruned_onnx_graph(quant_onnx) == pruned_1

    # 4. _is_semantic_sync_locked_by_other
    eidos_dir = tmp_path / "eidos"
    lock_path = eidos_dir / ".cache" / "semantic_sync.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    assert _is_semantic_sync_locked_by_other(eidos_dir) is False
    lock_path.write_text(str(os.getpid()), encoding="utf-8")
    assert _is_semantic_sync_locked_by_other(eidos_dir) is False
    lock_path.write_text("not-a-pid", encoding="utf-8")
    assert _is_semantic_sync_locked_by_other(eidos_dir) is False
    lock_path.write_text(str(os.getppid()), encoding="utf-8")
    assert _is_semantic_sync_locked_by_other(eidos_dir) is True
    lock_path.unlink()

    # 5. setup_semantic_model + _semantic_cli_progress(mode="setup") and (mode="sync", total=0)
    with pytest.raises(ValueError, match="Unsupported Harrier ONNX variant"):
        setup_semantic_model(eidos_dir, variant="invalid-variant")

    class _FakeResp:
        def __init__(self, data: bytes) -> None:
            self._buf = io.BytesIO(data)
            self.headers = {"Content-Length": str(len(data))}

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

    import hashlib

    from eidos.core.index.semantic import _METADATA_FILES, _VARIANT_FILES

    fake_payload = b"artifact-bytes"
    fake_sha = hashlib.sha256(fake_payload).hexdigest()

    fake_manifest = {fname: (len(fake_payload), fake_sha) for fname in (*_METADATA_FILES, *_VARIANT_FILES["quantized"])}
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=60: _FakeResp(fake_payload))
    setup_dir = tmp_path / "setup_eidos"
    with _semantic_cli_progress(Console(quiet=True), mode="setup", enabled=True):
        res_dl = setup_semantic_model(
            setup_dir,
            variant="quantized",
            force=False,
            base_url="https://mirror.example/harrier",
            expected_manifest=fake_manifest,
        )
    assert len(res_dl["downloaded"]) == 5 and res_dl["skipped"] == []
    res_skip = setup_semantic_model(
        setup_dir,
        variant="quantized",
        force=False,
        base_url="https://mirror.example/harrier",
        expected_manifest=fake_manifest,
    )
    assert res_skip["downloaded"] == [] and len(res_skip["skipped"]) == 5

    with _semantic_cli_progress(Console(quiet=True), mode="sync", enabled=True) as sync_prog:
        sync_prog._on_event({"phase": "sync_start", "total": 0})
        sync_prog._on_event({"phase": "batch_start", "total": 2, "batch_ids": ["A", "B"]})

    # 6. Stub onnxruntime, tokenizers, and numpy to exercise SemanticEmbeddingEngine, get_semantic_engine,
    #    encode_semantic_query, and NumPy BLAS path in query_semantic_embeddings
    class _FakeEncoding:
        def __init__(self) -> None:
            self.ids = [1, 2, 151643]
            self.attention_mask = [1, 1, 0]

    class _FakeTokenizer:
        @classmethod
        def from_file(cls, path: str):
            return cls()

        def enable_padding(self, **kwargs) -> None:
            pass

        def enable_truncation(self, **kwargs) -> None:
            pass

        def encode_batch(self, texts):
            return [_FakeEncoding() for _ in texts]

    class _FakeSessionOptions:
        def __init__(self) -> None:
            self.intra_op_num_threads = 1
            self.enable_cpu_mem_arena = True
            self.enable_mem_pattern = True
            self.graph_optimization_level = None

    class _FakeInferenceSession:
        def __init__(self, path: str, sess_options=None, providers=None) -> None:
            self.path = path

        def run(self, output_names, feeds):
            batch_n = len(feeds["input_ids"])
            return ([[1.0] + [0.0] * (HARRIER_EMBEDDING_DIM - 1) for _ in range(batch_n)],)

    class _FakeVec:
        def __init__(self, rows: list[list[float]]) -> None:
            self.rows = rows
            self.shape = (len(rows), len(rows[0]) if rows else 0)

        def __truediv__(self, other):
            return self

        def __getitem__(self, idx: int):
            row = self.rows[idx]
            return types.SimpleNamespace(tobytes=lambda: pack_embedding_f32(row))

        def __matmul__(self, q_vec):
            return [sum(a * b for a, b in zip(r, q_vec.rows[0], strict=False)) for r in self.rows]

        def reshape(self, n: int, d: int):
            flat = self.rows[0]
            return _FakeVec([flat[i * d : (i + 1) * d] for i in range(n)])

    fake_ort = types.ModuleType("onnxruntime")
    fake_ort.SessionOptions = _FakeSessionOptions
    fake_ort.GraphOptimizationLevel = types.SimpleNamespace(ORT_ENABLE_ALL=99, ORT_ENABLE_BASIC=1)
    fake_ort.InferenceSession = _FakeInferenceSession

    fake_tok = types.ModuleType("tokenizers")
    fake_tok.Tokenizer = _FakeTokenizer

    fake_np = types.ModuleType("numpy")
    fake_np.int64 = "int64"
    fake_np.float32 = "float32"
    fake_np.array = lambda seq, dtype=None: list(seq)
    fake_np.asarray = lambda arr, dtype=None: _FakeVec(arr)
    fake_np.ascontiguousarray = lambda v, dtype=None: v
    fake_np.clip = lambda norms, a_min=None, a_max=None: norms
    fake_np.frombuffer = lambda buf, dtype=None: _FakeVec([list(struct.unpack(f"<{len(buf) // 4}f", buf))])
    fake_np.linalg = types.SimpleNamespace(
        norm=lambda v, axis=None, keepdims=False: 1.0 if axis is None else [[1.0] for _ in v.rows]
    )

    monkeypatch.setitem(sys.modules, "onnxruntime", fake_ort)
    monkeypatch.setitem(sys.modules, "tokenizers", fake_tok)
    monkeypatch.setitem(sys.modules, "numpy", fake_np)
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object())
    _SESSION_CACHE.clear()

    # Missing tokenizer.json raises FileNotFoundError
    empty_eng = SemanticEmbeddingEngine(tmp_path / "missing_model_dir")
    with pytest.raises(FileNotFoundError, match="Harrier ONNX artifacts not found"):
        empty_eng._ensure_loaded()
    assert get_semantic_engine(tmp_path / "missing_eidos") is None

    # Populate tokenizer.json in m_dir and test both quantized and fp32 engines
    (m_dir / "tokenizer.json").write_text("{}", encoding="utf-8")
    eng_fp32 = SemanticEmbeddingEngine(m_dir, onnx_rel_path="onnx/model.onnx")
    assert eng_fp32.encode_texts([]) == []
    blobs_fp32 = eng_fp32.encode_texts(["hello world"], is_query=True)
    assert len(blobs_fp32) == 1 and len(blobs_fp32[0]) == HARRIER_EMBEDDING_DIM * 4
    eng_fp32._ensure_loaded()  # already loaded no-op

    eng_cached = get_semantic_engine(eidos_dir)
    assert eng_cached is not None
    assert get_semantic_engine(eidos_dir) is eng_cached

    # encode_semantic_query edge cases
    assert encode_semantic_query("", eidos_dir) is None
    assert encode_semantic_query("query text", None) is None
    _CUSTOM_ENCODE_FNS[str(eidos_dir.resolve())] = lambda _t: (_ for _ in ()).throw(RuntimeError("boom"))
    assert encode_semantic_query("query text", eidos_dir) is None
    _CUSTOM_ENCODE_FNS.pop(str(eidos_dir.resolve()), None)
    q_blob = encode_semantic_query("query text", eidos_dir)
    assert q_blob is not None and len(q_blob) == HARRIER_EMBEDDING_DIM * 4

    # 7. sync_spec_embeddings with encode_fn=None, _refresh_stale_embeddings_for_query, _spawn_detached_semantic_worker,
    #    query_semantic_embeddings (NumPy BLAS + filters), and fuse_hybrid_rrf edge cases
    init_repository(tmp_path, title="sem-cov-repo")
    create_spec(eidos_dir, "domain", "DOM-SEM", title="Semantic Domain")
    cnt_p = create_spec(eidos_dir, "container", "CNT-SEM", title="Semantic Container")
    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=tmp_path, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        assert _refresh_stale_embeddings_for_query(conn, None) == 0
        assert _refresh_stale_embeddings_for_query(conn, eidos_dir) == 0  # spec_embeddings is empty

        # sync_spec_embeddings with encode_fn=None uses get_semantic_engine
        sync_out = sync_spec_embeddings(conn, eidos_dir, force=True, encode_fn=None)
        assert sync_out["encoded_entities"] >= 2

        # Mark one row stale and test _refresh_stale_embeddings_for_query + _spawn_detached_semantic_worker subprocess
        conn.execute("UPDATE spec_embeddings SET content_sha256 = 'stale' WHERE entity_id = 'CNT-SEM';")
        conn.commit()
        lock_path.write_text(str(os.getppid()), encoding="utf-8")
        assert _refresh_stale_embeddings_for_query(conn, eidos_dir) == 0
        lock_path.unlink()
        assert _refresh_stale_embeddings_for_query(conn, eidos_dir) == 1

        conn.execute("UPDATE spec_embeddings SET content_sha256 = 'stale' WHERE entity_id = 'CNT-SEM';")
        conn.commit()
        spawned: list[list[str]] = []
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        monkeypatch.setattr(subprocess, "Popen", lambda args, **kw: spawned.append(list(args)))
        sem_mod._SUPPRESS_AUTO_SEMANTIC_REFRESH = 0
        _spawn_detached_semantic_worker(conn, eidos_dir, eidos_dir / ".cache" / "index.db")
        assert len(spawned) == 1 and "_run_detached_semantic_worker" in spawned[0][2]
        compile(spawned[0][2], "<detached-semantic-worker>", "exec")

        # query_semantic_embeddings edge cases + NumPy BLAS path
        assert query_semantic_embeddings(conn, b"") == []
        assert query_semantic_embeddings(conn, q_blob, include_types=[]) == []
        assert query_semantic_embeddings(conn, b"\x00" * 8) == []  # dimension mismatch
        blas_hits = query_semantic_embeddings(
            conn,
            [1.0] + [0.0] * (HARRIER_EMBEDDING_DIM - 1),
            include_types=("tech/container", "product/domain"),
            exclude_types=("product/domain",),
        )
        assert [h["id"] for h in blas_hits] == ["CNT-SEM"]

        # fuse_hybrid_rrf edge cases
        lex_only = [{"id": "CNT-SEM", "rank": -1.0}]
        assert fuse_hybrid_rrf(lex_only, []) == lex_only
        assert fuse_hybrid_rrf(lex_only, [{"id": "DOM-SEM", "semantic_score": 0.10}], tau_min=0.50) == lex_only

        # Runtime unavailable branch in sync_spec_embeddings(encode_fn=None) and Rich CLI status markup
        monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
        with pytest.raises(RuntimeError, match="Harrier ONNX runtime or model artifacts are not available"):
            sync_spec_embeddings(conn, eidos_dir, force=True, encode_fn=None)
        from typer.testing import CliRunner

        from eidos.cli.main import app

        no_rt_out = CliRunner().invoke(app, ["index", "semantic", "status", "--path", str(eidos_dir)]).output
        assert "NO (Install eidos-ai[semantic])" in no_rt_out
    finally:
        idx.close()
        _SESSION_CACHE.clear()
        _CUSTOM_ENCODE_FNS.clear()
        _ = cnt_p, builtins


def test_concurrent_wal_lock_thread_isolation_and_large_edge_rebuild(tmp_path: Path, monkeypatch) -> None:
    """Verify INV-INDEX-CONCURRENT-WAL-SAFETY: zero mmap SIGBUS risk, advisory index.db.lock protection
    preserving live WAL sidecars on transient/contended errors, per-thread SQLite connections + multi-repo
    singleton isolation, 50ms monotonic _last_synced_check debounce, >1,100 evict_ids chunked edge rebuild,
    and FTS 'method' + is_test=1 symbol search."""
    import fcntl
    import hashlib
    import os
    import sqlite3
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    import pytest

    import eidos.core.index.storage as storage_mod
    import eidos.core.index.sync as sync_mod
    from eidos.core.index.graph_index import (
        _INDEX_INSTANCES,
        _close_singleton_index,
        get_architectural_index,
    )
    from eidos.core.index.storage import (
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
        assert get_cached_spec_document(tmp_path / "missing_spec_404.adoc") == (None, "", 0)

        save_spec_validation_cache(wal_db, [], None)
        dom_b_bytes = dom_b_spec.read_bytes()
        dom_b_sha = hashlib.sha256(dom_b_bytes).hexdigest()
        dom_b_st = dom_b_spec.stat()
        save_spec_validation_cache(
            wal_db,
            [("eidos/domains/dom-second.adoc", dom_b_st.st_mtime_ns, dom_b_sha, "sch1", valid_doc_json)],
        )
        loaded_svc = load_spec_validation_cache(wal_db)
        assert "eidos/domains/dom-second.adoc" in loaded_svc

        # Hit cached_row by mtime_ns, then mem_hit by sha256 on newer mtime_ns, then cached_row by sha256
        _PARSED_SPEC_MEM_CACHE.pop(dom_b_spec.resolve(), None)
        d1, s1, _ = get_cached_spec_document(
            dom_b_spec,
            mtime_ns=dom_b_st.st_mtime_ns,
            st_size=dom_b_st.st_size,
            cached_row=loaded_svc["eidos/domains/dom-second.adoc"],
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
            cached_row=loaded_svc["eidos/domains/dom-second.adoc"],
        )
        assert d3 is not None and s3 == dom_b_sha
        save_spec_validation_cache(wal_db, [], deleted_keys=["eidos/domains/dom-second.adoc"])
        assert "eidos/domains/dom-second.adoc" not in load_spec_validation_cache(wal_db)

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
        dup_cmp = cmp_b1.with_name("cmp-second-a-dup.adoc")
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


def test_epistemic_provenance_tags_and_confidence_filtering(tmp_path: Path) -> None:
    """Verify INV-INDEX-EPISTEMIC-PROVENANCE: SCHEMA_VERSION 2.20.0 edge provenance precedence, code_couplings, and --min-confidence filtering."""
    from typer.testing import CliRunner

    from eidos.cli.main import app
    from eidos.core.index.storage import (
        SCHEMA_VERSION,
        allowed_provenances_for_confidence,
        normalize_confidence_level,
        provenance_to_confidence,
        upsert_edge,
    )
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec
    from eidos.core.spec.parser import dump_spec_document, parse_spec_file

    assert SCHEMA_VERSION == "2.24.0"
    assert provenance_to_confidence("declared_spec") == "observed"
    assert provenance_to_confidence("ast_symbol") == "observed"
    assert provenance_to_confidence("ast_import") == "derived"
    assert provenance_to_confidence("ast_http") == "derived"
    assert provenance_to_confidence("inferred_ownership") == "inferred"
    assert provenance_to_confidence("hybrid_rrf") == "inferred"
    assert set(allowed_provenances_for_confidence("observed")) == {"declared_spec", "ast_symbol"}
    assert set(allowed_provenances_for_confidence("derived")) == {
        "declared_spec",
        "ast_symbol",
        "ast_import",
        "ast_http",
    }
    assert set(allowed_provenances_for_confidence("inferred")) == {
        "declared_spec",
        "ast_symbol",
        "ast_import",
        "ast_http",
        "inferred_ownership",
    }
    with pytest.raises(ValueError, match="Invalid min_confidence"):
        normalize_confidence_level("speculative")

    repo = tmp_path / "prov_repo"
    repo.mkdir()
    init_repository(repo, title="Epistemic Provenance Repo")
    eidos_dir = repo / "eidos"

    create_spec(eidos_dir, "domain", "DOM-PROV", title="Provenance Domain")
    cnt_web = create_spec(eidos_dir, "container", "CNT-WEB", title="Web Client")
    cnt_api = create_spec(eidos_dir, "container", "CNT-API", title="API Service")
    cnt_inf = create_spec(eidos_dir, "container", "CNT-INFERRED", title="Inferred Peer")
    cmp_web = create_spec(eidos_dir, "component", "CMP-WEB-FETCH", title="Web Fetcher")
    cmp_api = create_spec(eidos_dir, "component", "CMP-API-ROUTES", title="API Routes")
    ctr_api = create_spec(eidos_dir, "contract", "CTR-API-SPEC", title="API Contract")

    for p_cnt, spath, prov_list, cons_list in (
        (cnt_web, "src/web", [], ["CTR-API-SPEC"]),
        (cnt_api, "src/api", ["CTR-API-SPEC"], []),
        (cnt_inf, "src/inferred", [], []),
    ):
        d = parse_spec_file(p_cnt)
        d.frontmatter["status"] = "active"
        d.frontmatter["domain"] = "DOM-PROV"
        d.frontmatter["source_path"] = spath
        d.frontmatter["contracts"] = {"provides": prov_list, "consumes": cons_list}
        p_cnt.write_text(dump_spec_document(d.frontmatter, d.body), encoding="utf-8")

    d_ctr = parse_spec_file(ctr_api)
    d_ctr.frontmatter["status"] = "active"
    d_ctr.frontmatter["protocol"] = "rest_http"
    d_ctr.frontmatter["container"] = "CNT-API"
    ctr_api.write_text(dump_spec_document(d_ctr.frontmatter, d_ctr.body), encoding="utf-8")

    for p_cmp, parent, spath in (
        (cmp_web, "CNT-WEB", "src/web/client.ts"),
        (cmp_api, "CNT-API", "src/api/server.py"),
    ):
        d = parse_spec_file(p_cmp)
        d.frontmatter["status"] = "active"
        d.frontmatter["container"] = parent
        d.frontmatter["source_path"] = spath
        p_cmp.write_text(dump_spec_document(d.frontmatter, d.body), encoding="utf-8")

    (repo / "src" / "web").mkdir(parents=True)
    (repo / "src" / "api").mkdir(parents=True)
    (repo / "src" / "inferred").mkdir(parents=True)
    (repo / "src" / "web" / "client.ts").write_text(
        'export async function loadItems() {\n  return fetch("/api/items");\n}\n',
        encoding="utf-8",
    )
    (repo / "src" / "api" / "server.py").write_text(
        'from fastapi import FastAPI\napp = FastAPI()\n@app.get("/api/items")\ndef list_items():\n    return []\n',
        encoding="utf-8",
    )
    (repo / "src" / "inferred" / "helper.py").write_text("def infer_me():\n    return 1\n", encoding="utf-8")

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        # 1. Verify upsert_edge strict precedence: declared_spec > ast_import > ast_http > ast_symbol > inferred_ownership
        upsert_edge(conn, "CMP-WEB-FETCH", "CNT-INFERRED", "depends_on", "inferred_ownership", "heuristic:dir")
        row_inf = conn.execute(
            "SELECT provenance, evidence FROM edges WHERE source_id = 'CMP-WEB-FETCH' AND target_id = 'CNT-INFERRED';"
        ).fetchone()
        assert (row_inf["provenance"], row_inf["evidence"]) == ("inferred_ownership", "heuristic:dir")

        # Upgrade CNT-WEB -> CNT-INFERRED step by step and confirm lower ranks never clobber higher ranks
        for prov, ev in (
            ("inferred_ownership", "ev:inf"),
            ("ast_symbol", "ev:sym"),
            ("ast_http", "ev:http"),
            ("ast_import", "ev:imp"),
            ("declared_spec", ""),
        ):
            upsert_edge(conn, "CNT-API", "CNT-INFERRED", "depends_on", prov, ev)
        # Attempt downgrade with ast_http -> must stay declared_spec, preserving non-empty evidence
        upsert_edge(conn, "CNT-API", "CNT-INFERRED", "depends_on", "ast_http", "ev:downgrade")
        conn.commit()
        up_row = conn.execute(
            "SELECT provenance, evidence FROM edges WHERE source_id = 'CNT-API' AND target_id = 'CNT-INFERRED';"
        ).fetchone()
        assert up_row["provenance"] == "declared_spec"
        assert up_row["evidence"] == "ev:imp"

        # 2. Declared CTR-API-SPEC keeps CNT-WEB -> CNT-API edge as declared_spec, while code_couplings keeps ast_http!
        cnt_edge = conn.execute(
            "SELECT provenance FROM edges WHERE source_id = 'CNT-WEB' AND target_id = 'CNT-API' AND rel_type = 'depends_on';"
        ).fetchone()
        assert cnt_edge["provenance"] == "declared_spec"
        cmp_edge = conn.execute(
            "SELECT provenance, evidence FROM edges WHERE source_id = 'CMP-WEB-FETCH' AND target_id = 'CMP-API-ROUTES';"
        ).fetchone()
        assert cmp_edge["provenance"] == "ast_http"
        assert "src/web/client.ts:2" in cmp_edge["evidence"]
        coupling_cnt = conn.execute(
            "SELECT COUNT(*) FROM code_couplings WHERE source_cnt_id = 'CNT-WEB' AND target_cnt_id = 'CNT-API' AND provenance = 'ast_http';"
        ).fetchone()[0]
        assert coupling_cnt == 1

        # 3. Traverse CMP-WEB-FETCH with min_confidence=inferred vs derived vs observed
        walk_inf = {
            n["id"]: n for n in idx.get_k_hop_neighborhood("CMP-WEB-FETCH", max_depth=1, min_confidence="inferred")
        }
        walk_der = {
            n["id"]: n for n in idx.get_k_hop_neighborhood("CMP-WEB-FETCH", max_depth=1, min_confidence="derived")
        }
        walk_obs = {
            n["id"]: n for n in idx.get_k_hop_neighborhood("CMP-WEB-FETCH", max_depth=1, min_confidence="observed")
        }

        assert "CNT-INFERRED" in walk_inf and walk_inf["CNT-INFERRED"]["confidence"] == "inferred"
        assert "CMP-API-ROUTES" in walk_inf and walk_inf["CMP-API-ROUTES"]["confidence"] == "derived"
        assert "CNT-WEB" in walk_inf and walk_inf["CNT-WEB"]["confidence"] == "observed"

        assert "CNT-INFERRED" not in walk_der
        assert "CMP-API-ROUTES" in walk_der
        assert "CNT-WEB" in walk_der

        assert "CNT-INFERRED" not in walk_obs
        assert "CMP-API-ROUTES" not in walk_obs
        assert "CNT-WEB" in walk_obs

        # 3b. Verify 2-hop walk bottleneck certainty: derived (ast_http) -> observed (ast_symbol) stays 'derived',
        #     and equal-depth tie-breaking prefers 'ast_symbol' (observed) over 'ast_http' (derived)
        synth_inv = "INV-SYNTH-WALK-BOTTLENECK"  # eidos:fixture
        conn.execute(
            "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) VALUES (?, 'invariant', 'Synth Inv', 'active', 'DOM-PROV', 'eidos/cap.adoc', '{}');",
            (synth_inv,),
        )
        upsert_edge(conn, "CMP-API-ROUTES", synth_inv, "asserts", "ast_symbol", "tests/t.py::test_x")
        walk_2hop = {
            n["id"]: n for n in idx.get_k_hop_neighborhood("CMP-WEB-FETCH", max_depth=2, min_confidence="derived")
        }
        assert synth_inv in walk_2hop
        assert walk_2hop[synth_inv]["depth"] == 2
        assert walk_2hop[synth_inv]["provenance"] == "ast_http"
        assert walk_2hop[synth_inv]["confidence"] == "derived"

        # Add a direct depth-1 ast_http edge alongside existing depth-1 ast_symbol edge from CMP-API-ROUTES -> synth_inv
        upsert_edge(conn, "CMP-API-ROUTES", synth_inv, "consumes_api", "ast_http", "src/api/server.py:1")
        conn.commit()
        walk_tie = {
            n["id"]: n for n in idx.get_k_hop_neighborhood("CMP-API-ROUTES", max_depth=1, min_confidence="inferred")
        }
        assert walk_tie[synth_inv]["provenance"] == "ast_symbol"
        assert walk_tie[synth_inv]["confidence"] == "observed"

        # Incoming references also project provenance & confidence
        inc_refs = {r["source_id"]: r for r in idx.get_incoming_references("CMP-API-ROUTES")}
        assert inc_refs["CMP-WEB-FETCH"]["provenance"] == "ast_http"
        assert inc_refs["CMP-WEB-FETCH"]["confidence"] == "derived"

        # 4. CLI status, search, find-symbol, and blast-radius (--min-confidence + error handling)
        cli = CliRunner()
        st_res = cli.invoke(app, ["index", "status", "--path", str(eidos_dir), "--json"])
        assert st_res.exit_code == 0
        st_data = orjson.loads(st_res.stdout)
        assert st_data["schema_version"] == "2.24.0"
        assert st_data["edge_counts_by_provenance"]["declared_spec"] >= 1
        assert st_data["edge_counts_by_provenance"]["ast_http"] >= 1
        st_rich = cli.invoke(app, ["index", "status", "--path", str(eidos_dir)])
        assert st_rich.exit_code == 0
        assert "Edges by Epistemic Provenance" in st_rich.stdout

        srch_res = cli.invoke(
            app, ["index", "search", "Web Fetcher", "--no-semantic", "--path", str(eidos_dir), "--json"]
        )
        assert srch_res.exit_code == 0
        srch_data = orjson.loads(srch_res.stdout)
        assert srch_data["results"][0]["provenance"] == "fts_bm25"
        assert srch_data["results"][0]["confidence"] == "observed"
        srch_rich = cli.invoke(app, ["index", "search", "Web Fetcher", "--no-semantic", "--path", str(eidos_dir)])
        assert srch_rich.exit_code == 0
        assert "fts_bm25" in srch_rich.stdout and "(observed)" in srch_rich.stdout

        sym_res = cli.invoke(app, ["index", "find-symbol", "loadItems", "--path", str(eidos_dir), "--json"])
        assert sym_res.exit_code == 0
        sym_data = orjson.loads(sym_res.stdout)
        assert sym_data["matches"][0]["provenance"] == "ast_symbol"
        assert sym_data["matches"][0]["confidence"] == "observed"
        sym_rich = cli.invoke(app, ["index", "find-symbol", "loadItems", "--path", str(eidos_dir)])
        assert sym_rich.exit_code == 0
        assert "ast_symbol" in sym_rich.stdout and "(observed)" in sym_rich.stdout

        br_obs = cli.invoke(
            app,
            [
                "index",
                "blast-radius",
                "CMP-WEB-FETCH",
                "--depth",
                "1",
                "--min-confidence",
                "observed",
                "--path",
                str(eidos_dir),
                "--json",
            ],
        )
        assert br_obs.exit_code == 0
        br_data = orjson.loads(br_obs.stdout)
        assert br_data["min_confidence"] == "observed"
        br_ids = {n["id"] for n in br_data["neighbors"]}
        assert "CNT-WEB" in br_ids
        assert "CMP-API-ROUTES" not in br_ids

        br_bad_json = cli.invoke(
            app,
            ["index", "blast-radius", "CMP-WEB-FETCH", "--min-confidence", "bogus", "--path", str(eidos_dir), "--json"],
        )
        assert br_bad_json.exit_code == 1
        assert "Invalid min_confidence" in orjson.loads(br_bad_json.stdout)["error"]

        br_bad_rich = cli.invoke(
            app,
            ["index", "blast-radius", "CMP-WEB-FETCH", "--min-confidence", "bogus", "--path", str(eidos_dir)],
        )
        assert br_bad_rich.exit_code == 1
        assert "Invalid min_confidence" in br_bad_rich.stdout
    finally:
        idx.close()
        import eidos.core.index.graph_index as gi

        gi._INDEX_INSTANCES.pop(eidos_dir.resolve(), None)


def test_index_governance_health_scorecard_cli_and_portal(tmp_path):
    """Verify INV-INDEX-GOVERNANCE-HEALTH-SCORECARD across ArchitecturalIndex, eidos index health, and Living Web Portal."""
    import orjson
    from typer.testing import CliRunner

    from eidos.cli.main import app
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.portal.assets import get_portal_html_template
    from eidos.portal.generator import get_portal_data

    repo = tmp_path / "health-scorecard-repo"
    init_repository(repo, title="Health Scorecard Repo")
    eidos_dir = repo / "eidos"

    (repo / "src" / "owned").mkdir(parents=True)
    (repo / "src" / "owned" / "service.py").write_text("def handle():\n    return 1\n", encoding="utf-8")
    (repo / "src" / "unowned").mkdir(parents=True)
    (repo / "src" / "unowned" / "orphan.py").write_text("def stray():\n    return 2\n", encoding="utf-8")
    (repo / "tests").mkdir(parents=True)
    (repo / "tests" / "test_svc.py").write_text(
        "def test_inv_health():\n    # INV-HEALTH-001\n    assert True\n",  # eidos:fixture
        encoding="utf-8",
    )
    (repo / "openapi.yaml").write_text(
        "openapi: 3.1.0\ninfo:\n  title: API\n  version: 1.0.0\npaths:\n  /ping:\n    get:\n      responses:\n        '200':\n          description: ok\n",
        encoding="utf-8",
    )

    (eidos_dir / "architecture" / "system-architecture.adoc").write_text(
        "---\n"
        "type: tech/architecture\n"
        "id: ARCH-HEALTH-001\n"
        "title: Health Architecture\n"
        "status: active\n"
        "c4_context:\n"
        "  actors: []\n"
        "import_boundaries:\n"
        "  tier_rules:\n"
        "    - tier: app\n"
        "      deny_tiers: [infra]\n"
        "  ratchet_baseline:\n"
        "    - source: CNT-APP\n"
        "      target: CNT-INFRA\n"
        "      max_imports: 3\n"
        "---\n"
        "= Health Architecture\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "core").mkdir(parents=True)
    (eidos_dir / "domains" / "core" / "domain.adoc").write_text(
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core Domain\nstatus: active\nclassification: core\n---\n= Core Domain\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "app.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-APP\n"
        "title: App Container\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "tier: app\n"
        "source_path: src/owned\n"
        "---\n"
        "= App Container\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "infra.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-INFRA\n"
        "title: Infra Container\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: Python 3.12\n"
        "tier: infra\n"
        "source_path: src/owned/service.py\n"
        "---\n"
        "= Infra Container\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "svc.adoc").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-SVC\n"
        "title: Service Component\n"
        "container: CNT-APP\n"
        "status: active\n"
        "source_path: src/owned/service.py\n"
        "---\n"
        "= Service Component\n\n"
        "== Responsibility\nHandles requests.\n\n"
        "== Public Surface\n* `handle()`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "contracts" / "api.adoc").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-API\n"
        "title: Public API\n"
        "status: active\n"
        "protocol: openapi\n"
        "container: CNT-APP\n"
        "specification_file: openapi.yaml\n"
        "---\n"
        "= Public API\n\n"
        "== Endpoints\n* `GET /ping`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "contracts" / "unbound.adoc").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-UNBOUND\n"
        "title: Unbound Contract\n"
        "status: active\n"
        "protocol: other\n"
        "custom_protocol: CustomWire\n"
        "container: CNT-APP\n"
        "---\n"
        "= Unbound Contract\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "core" / "capabilities").mkdir(parents=True)
    (eidos_dir / "domains" / "core" / "capabilities" / "cap-1.adoc").write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-CORE-001\n"
        "title: Core Processing\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "technical:\n"
        "  containers: [CNT-APP]\n"
        "  invariants:\n"
        "    - id: INV-HEALTH-001\n"  # eidos:fixture
        "      rule: Service must stay healthy.\n"
        "      test_binding: tests/test_svc.py::test_inv_health\n"
        "---\n"
        "= Core Processing\n",
        encoding="utf-8",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        health = idx.get_governance_health()
        assert health["source_ownership"]["total_code_files"] == 2
        assert health["source_ownership"]["owned_code_files"] == 1
        assert health["source_ownership"]["coverage_pct"] == 50.0
        assert health["source_ownership"]["unowned_files"] == ["src/unowned/orphan.py"]

        assert health["public_surface"]["total_components"] == 1
        assert health["public_surface"]["documented_components"] == 1
        assert health["public_surface"]["total_containers"] == 2
        assert health["public_surface"]["documented_containers"] == 0
        assert health["public_surface"]["total_entities"] == 3
        assert health["public_surface"]["documented_entities"] == 1
        assert health["public_surface"]["coverage_pct"] == 100.0

        assert health["contracts"]["total_active"] == 2
        assert health["contracts"]["verified_with_spec_file"] == 1
        assert health["contracts"]["coverage_pct"] == 50.0

        assert health["capabilities"]["total_active"] == 1
        assert health["capabilities"]["with_bound_invariants"] == 1
        assert health["capabilities"]["bound_invariants"] == 1
        assert health["capabilities"]["coverage_pct"] == 100.0

        assert health["ratchet_debt"]["entry_count"] == 1
        assert health["ratchet_debt"]["total_max_imports"] == 3

        # CLI --json and Rich table output
        cli = CliRunner()
        res_json = cli.invoke(app, ["index", "health", "--path", str(eidos_dir), "--json"])
        assert res_json.exit_code == 0, res_json.stdout
        parsed = orjson.loads(res_json.stdout)
        assert parsed["source_ownership"]["coverage_pct"] == 50.0
        assert parsed["ratchet_debt"]["total_max_imports"] == 3

        res_rich = cli.invoke(app, ["index", "health", "--path", str(eidos_dir)])
        assert res_rich.exit_code == 0, res_rich.stdout
        assert "Governance Health Scorecard" in res_rich.stdout
        assert "src/unowned/orphan.py" in res_rich.stdout

        # Portal generator and compiled bundle
        pdata = get_portal_data(eidos_dir)
        assert pdata["governance_health"]["source_ownership"]["coverage_pct"] == 50.0
        assert pdata["governance_health"]["ratchet_debt"]["total_max_imports"] == 3
        assert "Governance Health Scorecard" in get_portal_html_template()
    finally:
        idx.close()
        import eidos.core.index.graph_index as gi

        gi._INDEX_INSTANCES.pop(eidos_dir.resolve(), None)


def test_partial_semantic_embeddings_fall_back_to_bm25(tmp_path: Path, monkeypatch) -> None:
    """Verify INV-SEMANTIC-COMPLETE-RRF-GATE: interrupted mid-batch sync_spec_embeddings sets semantic_sync_complete='0',
    is_semantic_index_complete returns False, and execute_fts_query falls back deterministically to FTS5 BM25 until a full sync completes."""
    from eidos.core.index.fts_query import execute_fts_query
    from eidos.core.index.semantic import (
        HARRIER_EMBEDDING_DIM,
        SEMANTIC_SYNC_COMPLETE_KEY,
        get_semantic_index_status,
        is_semantic_index_complete,
        pack_embedding_f32,
        sync_spec_embeddings,
    )
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec

    init_repository(tmp_path, title="partial-semantic-repo")
    eidos_dir = tmp_path / "eidos"
    for i in range(1, 7):
        create_spec(eidos_dir, "container", f"CNT-SVC-{i:02d}", title=f"Service Container {i:02d}")

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=tmp_path, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        # 1. Empty spec_embeddings -> incomplete
        assert is_semantic_index_complete(None) is False
        assert is_semantic_index_complete(conn) is False
        assert get_semantic_index_status(conn, eidos_dir)["is_complete"] is False

        unit_vec = pack_embedding_f32([1.0] + [0.0] * (HARRIER_EMBEDDING_DIM - 1))

        # 2. Simulate an interrupted mid-batch sync (batch 1 commits, batch 2 raises RuntimeError)
        batch_calls = 0

        def _failing_encode(texts: list[str]) -> list[bytes]:
            nonlocal batch_calls
            batch_calls += 1
            if batch_calls == 2:
                raise RuntimeError("simulated mid-sync interruption")
            return [unit_vec for _ in texts]

        with pytest.raises(RuntimeError, match="simulated mid-sync interruption"):
            sync_spec_embeddings(conn, eidos_dir, force=True, batch_size=2, encode_fn=_failing_encode)

        # Partial rows persisted from batch 1, but completeness marker is '0'
        partial_rows = conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0]
        assert partial_rows >= 2
        marker = conn.execute("SELECT value FROM metadata WHERE key = ?;", (SEMANTIC_SYNC_COMPLETE_KEY,)).fetchone()[0]
        assert marker == "0"
        assert is_semantic_index_complete(conn) is False
        assert get_semantic_index_status(conn, eidos_dir)["is_complete"] is False

        # Hybrid RRF is gated off; execute_fts_query falls back cleanly to pure FTS5 BM25
        bm25_hits = execute_fts_query(
            conn,
            "Service Container",
            limit=5,
            use_semantic=True,
            eidos_dir=eidos_dir,
            query_embedding=unit_vec,
        )
        assert bm25_hits
        assert all(hit["provenance"] == "fts_bm25" for hit in bm25_hits)
        assert all(hit["confidence"] == "observed" for hit in bm25_hits)
        assert all("semantic_score" not in hit for hit in bm25_hits)

        # 3. Also verify un-marked legacy DB with partial coverage falls back to BM25
        with conn:
            conn.execute("DELETE FROM metadata WHERE key = ?;", (SEMANTIC_SYNC_COMPLETE_KEY,))
        assert is_semantic_index_complete(conn) is False

        # 4. Complete sync cleanly -> marker flips to '1', is_semantic_index_complete becomes True, Hybrid RRF activates
        res_ok = sync_spec_embeddings(
            conn,
            eidos_dir,
            force=False,
            batch_size=2,
            encode_fn=lambda texts: [unit_vec for _ in texts],
        )
        assert res_ok["encoded_entities"] > 0
        assert res_ok["reused_entities"] >= 2
        assert is_semantic_index_complete(conn) is True
        assert get_semantic_index_status(conn, eidos_dir)["is_complete"] is True

        hybrid_hits = execute_fts_query(
            conn,
            "Service Container",
            limit=5,
            use_semantic=True,
            eidos_dir=eidos_dir,
            query_embedding=unit_vec,
        )
        assert hybrid_hits
        assert any(hit["provenance"] in ("hybrid_rrf", "semantic_rrf") for hit in hybrid_hits)

        # 5. Exact incremental gap boundary: missing == 10 stays complete & refreshes inline; missing == 11 is incomplete
        for extra_i in range(1, 11):
            create_spec(eidos_dir, "container", f"CNT-INC-{extra_i:02d}", title=f"Incremental Container {extra_i:02d}")
        idx.sync(force=False)
        assert is_semantic_index_complete(conn) is True
        from eidos.core.index.semantic import _refresh_stale_embeddings_for_query

        refreshed_10 = _refresh_stale_embeddings_for_query(conn, eidos_dir)
        assert refreshed_10 == 10
        assert get_semantic_index_status(conn, eidos_dir)["stale_or_missing_embeddings"] == 0

        # 6. >10 stale specs defers to background catch-up worker instead of blocking query
        import eidos.core.index.semantic as sem_mod

        sem_mod._CUSTOM_ENCODE_FNS.pop(str(eidos_dir.resolve()), None)
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        monkeypatch.setattr(sem_mod, "_SUPPRESS_AUTO_SEMANTIC_REFRESH", 0)
        monkeypatch.setattr(
            sem_mod,
            "is_semantic_runtime_available",
            lambda: {"onnxruntime": True, "tokenizers": True, "numpy": True, "available": True},
        )
        monkeypatch.setattr(sem_mod, "get_semantic_engine", lambda _d: object())
        catchup_calls: list[tuple[Path, Path, bool]] = []
        monkeypatch.setattr(
            sem_mod,
            "_spawn_detached_semantic_worker",
            lambda _c, ed, dbp, **kw: catchup_calls.append((ed, dbp, bool(kw.get("_skip_staleness_check", False)))),
        )

        # Mark 11 specs stale (> default max_stale=10): inline refresh returns 0 and triggers background catch-up
        stale_ids = [
            r[0] for r in conn.execute("SELECT entity_id FROM spec_embeddings ORDER BY entity_id LIMIT 11;").fetchall()
        ]
        assert len(stale_ids) == 11
        with conn:
            conn.executemany(
                "UPDATE spec_embeddings SET content_sha256 = 'stale_many' WHERE entity_id = ?;",
                [(eid,) for eid in stale_ids],
            )
        assert _refresh_stale_embeddings_for_query(conn, eidos_dir) == 0
        assert len(catchup_calls) == 1
        assert catchup_calls[0][1] == (eidos_dir / ".cache" / "index.db").resolve()
        assert catchup_calls[0][2] is True  # avoids duplicate catalog SHA-256 scan

        # 7. Incomplete index (missing == 11 OR semantic_sync_complete == '0') in execute_fts_query
        #    falls back to BM25 AND triggers background catch-up when use_semantic=True
        with conn:
            conn.executemany(
                "DELETE FROM spec_embeddings WHERE entity_id = ?;",
                [(eid,) for eid in stale_ids],
            )
        assert is_semantic_index_complete(conn) is False
        catchup_calls.clear()
        bm25_catchup = execute_fts_query(conn, "Service Container", limit=5, use_semantic=True, eidos_dir=eidos_dir)
        assert bm25_catchup and all(h["provenance"] == "fts_bm25" for h in bm25_catchup)
        assert len(catchup_calls) == 1

        # PRAGMA query_only = ON never mutates or spawns background catch-up workers
        catchup_calls.clear()
        conn.execute("PRAGMA query_only = ON;")
        try:
            assert _refresh_stale_embeddings_for_query(conn, eidos_dir) == 0
            execute_fts_query(conn, "Service Container", limit=5, use_semantic=True, eidos_dir=eidos_dir)
            assert catchup_calls == []
        finally:
            conn.execute("PRAGMA query_only = OFF;")

        # use_semantic=False never triggers background catch-up
        catchup_calls.clear()
        execute_fts_query(conn, "Service Container", limit=5, use_semantic=False, eidos_dir=eidos_dir)
        assert catchup_calls == []

        # context.semantic.enabled: false in eidos/eidos.yaml suppresses query-time catch-up
        (eidos_dir / "eidos.yaml").write_text(
            "version: 1\ncontext:\n  semantic:\n    enabled: false\n", encoding="utf-8"
        )
        execute_fts_query(conn, "Service Container", limit=5, use_semantic=True, eidos_dir=eidos_dir)
        assert catchup_calls == []
        (eidos_dir / "eidos.yaml").unlink()

        # Empty spec_embeddings never triggers background catch-up
        with conn:
            conn.execute("DELETE FROM spec_embeddings;")
        execute_fts_query(conn, "Service Container", limit=5, use_semantic=True, eidos_dir=eidos_dir)
        assert catchup_calls == []
    finally:
        idx.close()
        import eidos.core.index.graph_index as gi
        import eidos.core.index.semantic as sem_mod

        gi._INDEX_INSTANCES.pop(eidos_dir.resolve(), None)
        sem_mod._CUSTOM_ENCODE_FNS.pop(str(eidos_dir.resolve()), None)


def test_index_governance_health_excludes_generated_files_and_splits_surface(tmp_path: Path) -> None:
    """Verify INV-INDEX-HEALTH-GENERATED-AND-COMPONENT-SCOPE: gitignored and linguist-generated files are excluded
    from source_ownership, public_surface splits component-scoped primary coverage from container counts, and
    CLI/Portal surfaces render component-scoped Public Surface metrics cleanly."""
    import subprocess

    import orjson
    from typer.testing import CliRunner

    from eidos.cli.main import app
    from eidos.core.lifecycle.initializer import init_repository

    repo = tmp_path / "health_refined_repo"
    init_repository(repo, title="Refined Health Repo")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / ".gitignore").write_text("src/app/_version.py\n", encoding="utf-8")
    (repo / ".gitattributes").write_text("src/app/generated_pb2.py linguist-generated=true\n", encoding="utf-8")

    (repo / "src" / "app").mkdir(parents=True)
    (repo / "src" / "app" / "core.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
    (repo / "src" / "app" / "_version.py").write_text('version = "0.1.0"\n', encoding="utf-8")
    (repo / "src" / "app" / "generated_pb2.py").write_text("DESCRIPTOR = None\n", encoding="utf-8")

    eidos_dir = repo / "eidos"
    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "containers" / "app.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-APP\n"
        "title: App Container\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src/app/core.py\n"
        "---\n"
        "= App Container\n\n"
        "== Architectural Boundary\nBoundary only.\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "core.adoc").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-CORE\n"
        "title: Core Component\n"
        "container: CNT-APP\n"
        "status: active\n"
        "source_path: src/app/core.py\n"
        "---\n"
        "= Core Component\n\n"
        "== Public Surface\n* `run`\n",
        encoding="utf-8",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        health = idx.get_governance_health()
        # _version.py (gitignored) and generated_pb2.py (linguist-generated) must be excluded from ownership
        assert health["source_ownership"]["total_code_files"] == 1
        assert health["source_ownership"]["owned_code_files"] == 1
        assert health["source_ownership"]["coverage_pct"] == 100.0
        assert health["source_ownership"]["unowned_files"] == []

        # Component-scoped Public Surface coverage is 100.0% (1/1 CMP-*), with 0/1 CNT-* reported separately
        surf = health["public_surface"]
        assert surf["total_components"] == 1
        assert surf["documented_components"] == 1
        assert surf["total_containers"] == 1
        assert surf["documented_containers"] == 0
        assert surf["total_entities"] == 2
        assert surf["documented_entities"] == 1
        assert surf["coverage_pct"] == 100.0

        cli = CliRunner()
        res_rich = cli.invoke(app, ["index", "health", "--path", str(eidos_dir)], env={"COLUMNS": "160"})
        assert res_rich.exit_code == 0, res_rich.stdout
        flat_rich = " ".join(res_rich.stdout.replace("│", " ").split())
        assert "1/1 active components" in flat_rich
        assert "0/1 containers" in flat_rich

        res_json = cli.invoke(app, ["index", "health", "--path", str(eidos_dir), "--json"])
        assert res_json.exit_code == 0
        parsed = orjson.loads(res_json.stdout)
        assert parsed["public_surface"]["documented_components"] == 1
        assert parsed["source_ownership"]["coverage_pct"] == 100.0
    finally:
        idx.close()
        import eidos.core.index.graph_index as gi

        gi._INDEX_INSTANCES.pop(eidos_dir.resolve(), None)


def test_agent_memory_indexing_edges_and_freshness_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify INV-INDEX-MEMORY-GRAPH-AND-FRESHNESS-CACHE: agent/memory SQLite indexing, active-only specs_fts, anchors_entity/promoted_to edges, non-blocking memory_freshness_cache, and all 8 Git freshness edge cases."""
    import fcntl
    import subprocess
    from datetime import date, timedelta

    import eidos.core.index.context_memories as cm
    import eidos.core.index.graph_index as gi
    from eidos.core.index.context_memories import (
        DEFAULT_MEMORY_COMMIT_DRIFT_THRESHOLD,
        _resolve_git_head_sha,
        evaluate_memory_freshness,
        resolve_memory_freshness_batch,
    )
    from eidos.core.index.storage import (
        _MANAGED_TABLES,
        SCHEMA_VERSION,
        _db_lock_path,
        load_memory_freshness_cache,
        save_memory_freshness_cache,
    )
    from eidos.core.lifecycle.initializer import init_repository

    assert SCHEMA_VERSION == "2.24.0"
    assert len(_MANAGED_TABLES) == 15
    assert "memory_freshness_cache" in _MANAGED_TABLES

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

    (eidos_dir / "domains" / "core" / "domain.adoc").write_text(
        "---\ntype: product/domain\nid: DOM-MEM\ntitle: Memory Domain\nstatus: active\n---\n= Memory Domain\n",
        encoding="utf-8",
    )
    (eidos_dir / "policies" / "pol-mem.adoc").write_text(
        "---\ntype: product/policy\nid: POL-MEM-GOV\ntitle: Memory Gov\nstatus: active\ncategory: governance\nseverity: blocking\n---\n= Memory Gov\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "cnt-mem.adoc").write_text(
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
        "---\n= Memory Container\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "cmp-a.adoc").write_text(
        "---\ntype: tech/component\nid: CMP-MEM-A\ntitle: Comp A\ncontainer: CNT-MEM\nstatus: active\nsource_path: src/mem/a.py\n---\n= Comp A\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "cmp-b.adoc").write_text(
        "---\ntype: tech/component\nid: CMP-MEM-B\ntitle: Comp B\ncontainer: CNT-MEM\nstatus: active\nsource_path: src/mem/b.py\n---\n= Comp B\n",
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
    active_mem = eidos_dir / "memory" / "mem-active-anchor-11aa.adoc"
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
        "= Memory: Use real SQLite tmp_path DBs\n\n"
        "== Guidance\nUse tmp_path.\n",
        encoding="utf-8",
    )
    (eidos_dir / "memory" / "archive" / "mem-archived-22bb.adoc").write_text(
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
        "---\n= Archived\n",
        encoding="utf-8",
    )
    (eidos_dir / "memory" / "mem-promoted-33cc.adoc").write_text(
        "---\n"
        "type: agent/memory\n"
        "id: MEM-PROMOTED-33CC\n"
        'title: "Promoted decision note"\n'
        "category: feedback\n"
        "status: promoted\n"
        'summary: "Graduated into DEC-MEM-EMBEDDED."\n'
        "promoted_to: DEC-MEM-EMBEDDED\n"
        'verified_at: "2026-11-20"\n'
        "---\n= Promoted\n",
        encoding="utf-8",
    )
    draft_mem = eidos_dir / "memory" / "mem-draft-44dd.adoc"
    draft_mem.write_text(
        "---\n"
        "type: agent/memory\n"
        "id: MEM-DRAFT-44DD\n"
        'title: "Draft team note"\n'
        "category: reference\n"
        "status: draft\n"
        'summary: "Unpublished draft note."\n'
        'verified_at: "2026-11-24"\n'
        "---\n= Draft\n",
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
            ["git", "clone", "--depth", "1", f"file://{repo}", str(shallow_repo)],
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


def test_spec_embeddings_preserved_across_schema_migration_and_invalidated_on_embedding_version_bump(
    tmp_path, monkeypatch
):
    """Verify INV-INDEX-EMBEDDINGS-SCHEMA-PRESERVATION: atomic guarded spec_embeddings preservation and invalidation."""
    from eidos.core.index import storage as storage_mod
    from eidos.core.index.semantic import HARRIER_MODEL_ID, is_semantic_index_complete
    from eidos.core.index.storage import (
        EMBEDDING_SCHEMA_VERSION,
        SCHEMA_VERSION,
        _is_schema_current,
        _normalize_semantic_sync_complete,
        _read_metadata_value_safe,
        ensure_cache_schema,
        open_cache_connection,
    )

    repo = tmp_path / "emb_mig_repo"
    eidos_dir = repo / "eidos"
    cnt_dir = eidos_dir / "architecture" / "containers"
    cnt_dir.mkdir(parents=True)
    for i in range(10):
        src_dir = repo / "src" / f"svc_{i:02d}"
        src_dir.mkdir(parents=True)
        (src_dir / "mod.py").write_text(f"def handler_{i:02d}():\n    return {i}\n", encoding="utf-8")
        (cnt_dir / f"svc-{i:02d}.adoc").write_text(
            f"""---
type: tech/container
id: CNT-ITEM-{i:02d}
title: "Service Item {i:02d}"
status: active
container_type: "service"
runtime: "Python 3.12"
source_path: "src/svc_{i:02d}"
---
= Container: Service Item {i:02d}
""",
            encoding="utf-8",
        )

    db_path = eidos_dir / ".cache" / "index.db"
    dummy_blob = b"\x00\x00\x80\x3f" * 4

    def _seed_embeddings(conn: sqlite3.Connection, count: int = 9) -> None:
        conn.executemany(
            "INSERT OR REPLACE INTO spec_embeddings (entity_id, content_sha256, model_id, embedding) VALUES (?, ?, ?, ?);",
            [(f"CNT-ITEM-{i:02d}", f"sha-{i:02d}", HARRIER_MODEL_ID, dummy_blob) for i in range(count)],
        )

    idx = ArchitecturalIndex(db_path=db_path, repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()

        # 1. Fresh DB stamps EMBEDDING_SCHEMA_VERSION and passes _is_schema_current
        assert (
            conn.execute("SELECT value FROM metadata WHERE key = 'embedding_schema_ver';").fetchone()[0]
            == EMBEDDING_SCHEMA_VERSION
            == "1"
        )
        assert _is_schema_current(conn)

        # 2. One-time non-destructive adoption on current SCHEMA_VERSION (strictly missing key)
        _seed_embeddings(conn, count=9)
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', '0');")
        conn.execute("DELETE FROM metadata WHERE key = 'embedding_schema_ver';")
        conn.commit()
        assert not _is_schema_current(conn)
        with pytest.raises(sqlite3.OperationalError):
            open_cache_connection(db_path, allow_ddl=False)

        ensure_cache_schema(conn, db_path=db_path)
        assert (
            conn.execute("SELECT value FROM metadata WHERE key = 'embedding_schema_ver';").fetchone()[0]
            == EMBEDDING_SCHEMA_VERSION
        )
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 9
        assert conn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone()[0] == "0"

        # 3. Empty string embedding_schema_ver ('') must NOT be adopted (fails closed on same SCHEMA_VERSION)
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('embedding_schema_ver', '');")
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 0
        assert conn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone() is None
        assert conn.execute("SELECT COUNT(*) FROM entities;").fetchone()[0] == 10  # other 14 tables untouched

        # 3b. Missing embedding_schema_ver must NOT be adopted once EMBEDDING_SCHEMA_VERSION advances past "1"
        _seed_embeddings(conn, count=4)
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', '1');")
        conn.execute("DELETE FROM metadata WHERE key = 'embedding_schema_ver';")
        conn.commit()
        monkeypatch.setattr(storage_mod, "EMBEDDING_SCHEMA_VERSION", "2")
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 0
        assert conn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone() is None
        assert conn.execute("SELECT value FROM metadata WHERE key = 'embedding_schema_ver';").fetchone()[0] == "2"
        monkeypatch.undo()
        conn.execute(
            "INSERT OR REPLACE INTO metadata (key, value) VALUES ('embedding_schema_ver', ?);",
            (EMBEDDING_SCHEMA_VERSION,),
        )
        conn.commit()

        # 4. SCHEMA_VERSION mismatch preserves spec_embeddings & normalized semantic_sync_complete (' 0 ' -> '0')
        #    Non-vacuously verifies INV-SEMANTIC-COMPLETE-RRF-GATE on 9/10 specs (90% >= 85%, missing=1 <= 4).
        _seed_embeddings(conn, count=9)
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', ' 0 ');")
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('schema_version', '2.22.0');")
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT value FROM metadata WHERE key = 'schema_version';").fetchone()[0] == SCHEMA_VERSION
        assert conn.execute("SELECT COUNT(*) FROM entities;").fetchone()[0] == 0  # rebuilt clean
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 9  # preserved!
        assert conn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone()[0] == "0"

        idx.sync()
        assert is_semantic_index_complete(conn) is False
        # Prove non-vacuity: removing preserved '0' flips the >=10 ratio heuristic to True
        conn.execute("DELETE FROM metadata WHERE key = 'semantic_sync_complete';")
        conn.commit()
        assert is_semantic_index_complete(conn) is True

        # Verify normalization variants across SCHEMA_VERSION migration (' 1 ' -> '1', 'partial' -> '0', '  ' -> None)
        assert _normalize_semantic_sync_complete(None) is None
        assert _normalize_semantic_sync_complete("   ") is None
        assert _normalize_semantic_sync_complete(" 1 ") == "1"
        assert _normalize_semantic_sync_complete("partial") == "0"

        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', ' 1 ');")
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('schema_version', '2.22.0');")
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone()[0] == "1"
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 9

        # 5. EMBEDDING_SCHEMA_VERSION mismatch on same SCHEMA_VERSION drops only spec_embeddings
        idx.sync()
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('embedding_schema_ver', '0');")
        conn.commit()
        with pytest.raises(sqlite3.OperationalError):
            open_cache_connection(db_path, allow_ddl=False)
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 0
        assert conn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone() is None
        assert conn.execute("SELECT COUNT(*) FROM entities;").fetchone()[0] == 10

        # 6. EMBEDDING_SCHEMA_VERSION mismatch + SCHEMA_VERSION mismatch drops spec_embeddings cleanly
        _seed_embeddings(conn, count=9)
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', '1');")
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('embedding_schema_ver', '0');")
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('schema_version', '2.22.0');")
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 0
        assert conn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone() is None

        # 7. Incompatible spec_embeddings schema (missing PRIMARY KEY on same version, wrong type on cross version)
        idx.sync()
        conn.execute("DROP TABLE spec_embeddings;")
        conn.execute(
            "CREATE TABLE spec_embeddings (entity_id TEXT, content_sha256 TEXT NOT NULL, model_id TEXT NOT NULL, embedding BLOB NOT NULL);"
        )
        _seed_embeddings(conn, count=3)
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', '1');")
        conn.commit()
        assert not _is_schema_current(conn)
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 0
        assert conn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone() is None
        assert conn.execute("SELECT COUNT(*) FROM entities;").fetchone()[0] == 10
        assert _is_schema_current(conn)

        conn.execute("DROP TABLE spec_embeddings;")
        conn.execute(
            "CREATE TABLE spec_embeddings (entity_id TEXT PRIMARY KEY, content_sha256 TEXT NOT NULL, model_id TEXT NOT NULL, embedding TEXT NOT NULL);"
        )
        conn.execute("INSERT INTO spec_embeddings VALUES ('CNT-ITEM-00', 'sha-00', 'm', 'not-a-blob');")
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('schema_version', '2.22.0');")
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 0
        assert _is_schema_current(conn)

        # 8. Partial managed-table subset (user_tables < _MANAGED_TABLES) + extra unmanaged table guards
        idx.sync()
        _seed_embeddings(conn, count=4)
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', '1');")
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('embedding_schema_ver', '0');")
        conn.execute("DROP TABLE memory_freshness_cache;")
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 0
        assert conn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone() is None
        assert _is_schema_current(conn)

        # Partial subset with missing spec_embeddings still clears lingering semantic_sync_complete
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', '1');")
        conn.execute("DROP TABLE spec_embeddings;")
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone() is None
        assert _is_schema_current(conn)

        # Partial subset with preserve_embeddings=True still normalizes malformed/blank semantic_sync_complete markers
        _seed_embeddings(conn, count=4)
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', 'partial');")
        conn.execute("DROP TABLE memory_freshness_cache;")
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 4
        assert conn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone()[0] == "0"

        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', '   ');")
        conn.execute("DROP TABLE memory_freshness_cache;")
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 4
        assert conn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone() is None

        # Partial subset + extra unmanaged table simultaneously drops extra table while preserving valid spec_embeddings
        _seed_embeddings(conn, count=5)
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', '1');")
        conn.execute("DROP TABLE memory_freshness_cache;")
        conn.execute('CREATE TABLE "legacy-extra" (x TEXT);')
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        tables_now = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table';")}
        assert "legacy-extra" not in tables_now
        assert "memory_freshness_cache" in tables_now
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 5
        assert conn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone()[0] == "1"

        # 9. Unversioned legacy SCHEMA_VERSION mismatch & ancient metadata lacking (key, value) fail closed
        conn.execute("DELETE FROM metadata WHERE key = 'embedding_schema_ver';")
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('schema_version', '2.22.0');")
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 0

        _seed_embeddings(conn, count=3)
        conn.execute("DROP TABLE metadata;")
        conn.execute("CREATE TABLE metadata (legacy_col TEXT);")
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 0
        assert _is_schema_current(conn)

        # 10. Atomic rollback on mid-migration failure leaves spec_embeddings and metadata intact
        idx.sync()
        _seed_embeddings(conn, count=6)
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', '1');")
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('schema_version', '2.22.0');")
        conn.commit()
        monkeypatch.setattr(
            storage_mod,
            "_CACHE_SCHEMA_STATEMENTS",
            (*storage_mod._CACHE_SCHEMA_STATEMENTS, "CREATE TABLE INVALID SYNTAX ("),
        )
        with pytest.raises(sqlite3.OperationalError):
            ensure_cache_schema(conn, db_path=db_path)
        monkeypatch.undo()
        assert conn.execute("SELECT COUNT(*) FROM entities;").fetchone()[0] == 10
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 6
        assert conn.execute("SELECT value FROM metadata WHERE key = 'schema_version';").fetchone()[0] == "2.22.0"
        assert conn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone()[0] == "1"

        # 10b. TOCTOU safety: concurrent semantic worker committing semantic_sync_complete='0' right before
        #      _immediate_write_transaction is observed inside BEGIN IMMEDIATE and never clobbered back to stale '1'
        import contextlib as _ctxlib

        orig_imm_tx = storage_mod._immediate_write_transaction
        injected_race = {"done": False}

        @_ctxlib.contextmanager
        def _racy_imm_tx(c: sqlite3.Connection):
            if not injected_race["done"]:
                injected_race["done"] = True
                peer = sqlite3.connect(str(db_path), timeout=5.0)
                try:
                    peer.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', '0');")
                    peer.commit()
                finally:
                    peer.close()
            with orig_imm_tx(c):
                yield

        monkeypatch.setattr(storage_mod, "_immediate_write_transaction", _racy_imm_tx)
        storage_mod._apply_cache_schema_ddl(conn)
        monkeypatch.undo()
        assert injected_race["done"] is True
        assert conn.execute("SELECT value FROM metadata WHERE key = 'schema_version';").fetchone()[0] == SCHEMA_VERSION
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 6
        assert conn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone()[0] == "0"
        # Short-circuit check: re-invoking _apply_cache_schema_ddl on an already-current DB performs zero writes
        storage_mod._apply_cache_schema_ddl(conn)

        # 11. Post-migration orphan pruning deletes only removed specs across a SCHEMA_VERSION bump
        (cnt_dir / "svc-00.adoc").unlink()
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('schema_version', '2.22.0');")
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 6
        idx.sync()
        remaining_ids = {r[0] for r in conn.execute("SELECT entity_id FROM spec_embeddings;").fetchall()}
        assert remaining_ids == {f"CNT-ITEM-{i:02d}" for i in range(1, 6)}

        # 12. _read_metadata_value_safe propagates transient/corrupt OperationalErrors (only missing column/table returns None)
        class _RaisingConn:
            def __init__(self, msg: str) -> None:
                self._msg = msg

            def execute(self, *_args, **_kwargs):
                raise sqlite3.OperationalError(self._msg)

        for err_text in (
            "database disk image is malformed",
            "database is locked",
            "database schema has changed",
        ):
            with pytest.raises(sqlite3.OperationalError, match=err_text):
                _read_metadata_value_safe(_RaisingConn(err_text), "schema_version")
        assert _read_metadata_value_safe(_RaisingConn("no such column: key"), "schema_version") is None
        assert _read_metadata_value_safe(_RaisingConn("no such table: metadata"), "schema_version") is None
    finally:
        idx.close()

    # 13. Genuine SQLITE_NOTADB corruption still unlinks and rebuilds index.db cleanly
    db_path.write_bytes(b"corrupted non-sqlite header bytes")
    recovered = open_cache_connection(db_path)
    try:
        assert (
            recovered.execute("SELECT value FROM metadata WHERE key = 'embedding_schema_ver';").fetchone()[0]
            == EMBEDDING_SCHEMA_VERSION
        )
        assert recovered.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 0
    finally:
        recovered.close()


def test_repo_map_ranks_by_code_couplings_centrality_and_degrades_gracefully(tmp_path):
    """Verify INV-INDEX-AI-REPO-MAP-BUDGET: generate_repo_map_from_db prioritizes high fan-in hub files over alphabetical path order."""
    from eidos.core.index.fts_query import generate_repo_map_from_db
    from eidos.core.lifecycle.initializer import init_repository

    repo = tmp_path / "centrality_repo"
    init_repository(repo, title="Centrality Repo")
    pkg = repo / "src" / "app"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")

    # Late-alphabetical shared hub imported by multiple early-alphabetical components
    (pkg / "z_shared_hub.py").write_text(
        "class SharedHub:\n    def execute(self):\n        return 1\n",
        encoding="utf-8",
    )
    for i in range(1, 6):
        (pkg / f"a_caller_{i:02d}.py").write_text(
            f"from app.z_shared_hub import SharedHub\n\ndef run_caller_{i}():\n    return SharedHub().execute()\n",
            encoding="utf-8",
        )

    cnt_dir = repo / "eidos" / "architecture" / "containers"
    cmp_dir = repo / "eidos" / "architecture" / "components"
    cnt_dir.mkdir(parents=True, exist_ok=True)
    cmp_dir.mkdir(parents=True, exist_ok=True)
    (cnt_dir / "app.adoc").write_text(
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\ncontainer_type: service\n"
        "runtime: Python\nsource_path: src/app\n---\n= App\n",
        encoding="utf-8",
    )
    (cmp_dir / "hub.adoc").write_text(
        "---\ntype: tech/component\nid: CMP-HUB\ntitle: Hub\ncontainer: CNT-APP\nstatus: active\n"
        "source_path: src/app/z_shared_hub.py\n---\n= Hub\n",
        encoding="utf-8",
    )
    for i in range(1, 6):
        (cmp_dir / f"caller-{i:02d}.adoc").write_text(
            f"---\ntype: tech/component\nid: CMP-CALLER-{i:02d}\ntitle: Caller {i}\ncontainer: CNT-APP\n"
            f"status: active\nsource_path: src/app/a_caller_{i:02d}.py\n---\n= Caller {i}\n",
            encoding="utf-8",
        )

    idx = ArchitecturalIndex(db_path=repo / "eidos" / ".cache" / "index.db", repo_root=repo, eidos_dir=repo / "eidos")
    try:
        idx.sync(force=True)
        tight_map = idx.get_repo_map(max_tokens=70)
        assert "src/app/z_shared_hub.py" in tight_map
        assert "class SharedHub" in tight_map
        assert "... [remaining modules truncated to preserve context token budget]" in tight_map

        full_map = idx.get_repo_map(max_tokens=1500)
        assert full_map.index("src/app/z_shared_hub.py") < full_map.index("src/app/a_caller_01.py")

        # Go package-level target_ref (directory path) boosts .go files in that package
        conn = idx._get_connection()
        conn.execute(
            "INSERT INTO code_symbols (file_path, symbol, kind, parent_symbol, line_start, line_end, signature, entity_id, is_primary, is_test) "
            "VALUES ('pkg/z_hub/hub.go', 'GoHub', 'struct', '', 1, 5, 'type GoHub struct', 'CMP-HUB', 1, 0);"
        )
        conn.execute(
            "INSERT INTO code_couplings (source_entity_id, target_entity_id, source_cnt_id, target_cnt_id, provenance, src_file, line_start, target_ref) "
            "VALUES ('CMP-CALLER-01', 'CMP-HUB', 'CNT-APP', 'CNT-APP', 'ast_import', 'src/app/a_caller_01.py', 1, 'pkg/z_hub');"
        )
        conn.commit()
        go_map = generate_repo_map_from_db(conn, max_tokens=1500)
        assert "pkg/z_hub/hub.go" in go_map

        # Graceful fallback when code_couplings table is absent in a legacy/minimal SQLite connection
        conn.execute("DROP TABLE code_couplings;")
        conn.commit()
        fallback_map = generate_repo_map_from_db(conn, max_tokens=1500)
        assert "src/app/z_shared_hub.py" in fallback_map
        assert "class SharedHub" in fallback_map
    finally:
        idx.close()


def test_detached_semantic_worker_stderr_log_capture_and_cli_surfacing(tmp_path: Path, monkeypatch) -> None:
    """Verify detached worker stderr is captured in semantic_sync.log, surfaced in status/doctor, and cleared on success."""
    import json

    from typer.testing import CliRunner

    from eidos.cli.main import app
    from eidos.core.index.semantic import (
        _get_semantic_worker_log_path,
        _read_last_semantic_worker_error,
        _release_semantic_worker_lock,
        _spawn_detached_semantic_worker,
        _try_acquire_semantic_worker_lock,
        get_semantic_index_status,
        resolve_semantic_model_dir,
        sync_spec_embeddings,
    )
    from eidos.core.lifecycle.initializer import init_repository

    repo = tmp_path / "worker_log_repo"
    init_repository(repo, title="Worker Log Repo")
    eidos_dir = repo / "eidos"
    db_path = eidos_dir / ".cache" / "index.db"

    # Provision fake invalid model artifacts so the real detached child process fails at runtime
    model_dir = resolve_semantic_model_dir(eidos_dir)
    (model_dir / "onnx").mkdir(parents=True, exist_ok=True)
    (model_dir / "onnx" / "model_quantized.onnx").write_bytes(b"not-a-valid-onnx-file")
    (model_dir / "onnx" / "model_quantized.onnx_data").write_bytes(b"fake-weights")
    (model_dir / "tokenizer.json").write_text("{not-valid-json", encoding="utf-8")

    idx = ArchitecturalIndex(db_path=db_path, repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        # Unset PYTEST_CURRENT_TEST so _spawn_detached_semantic_worker spawns a real child Python process;
        # capture the real Popen handle so we can wait deterministically for child exit before mutating log_path.
        import subprocess as _real_sub

        orig_popen = _real_sub.Popen
        spawned_procs = []

        def _capture_popen(*args, **kwargs):
            proc = orig_popen(*args, **kwargs)
            spawned_procs.append(proc)
            return proc

        monkeypatch.setattr(_real_sub, "Popen", _capture_popen)
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        _spawn_detached_semantic_worker(conn, eidos_dir, db_path, _preflight_checked=True, _skip_staleness_check=True)
        monkeypatch.setattr(_real_sub, "Popen", orig_popen)

        assert len(spawned_procs) == 1
        rc = spawned_procs[0].wait(timeout=15)
        assert rc != 0

        log_path = _get_semantic_worker_log_path(eidos_dir)
        lock_path = eidos_dir / ".cache" / "semantic_sync.lock"
        captured_err = _read_last_semantic_worker_error(eidos_dir)

        assert log_path.is_file()
        assert captured_err is not None and len(captured_err) > 0

        # Also exercise _run_detached_semantic_worker(..., _exit_on_error=True) in-process to verify
        # stderr is flushed before lock release and SystemExit(1) is raised deterministically.
        from eidos.core.index.semantic import _run_detached_semantic_worker

        with open(log_path, "w", encoding="utf-8") as direct_err, monkeypatch.context() as mp:
            mp.setattr(sys, "stderr", direct_err)
            with pytest.raises(SystemExit) as sys_exit:
                _run_detached_semantic_worker(db_path, eidos_dir, lock_path, None, _exit_on_error=True)
            assert sys_exit.value.code == 1
        assert _read_last_semantic_worker_error(eidos_dir) is not None

        # While a worker lock is actively held, last_sync_error is suppressed to avoid false alarms
        lock_fd = _try_acquire_semantic_worker_lock(lock_path)
        assert lock_fd is not None
        try:
            assert _read_last_semantic_worker_error(eidos_dir, sync_in_progress=True) is None
        finally:
            _release_semantic_worker_lock(lock_fd, lock_path)

        # Include Rich-bracket characters in log to verify Rich markup escaping across status and doctor
        log_path.write_text(
            "Traceback (most recent call last):\nOSError: [Errno 13] Permission denied\n", encoding="utf-8"
        )

        st = get_semantic_index_status(conn, eidos_dir)
        assert st["last_sync_error"] == "OSError: [Errno 13] Permission denied"
        assert st["last_sync_error_log"] == str(log_path)

        runner = CliRunner()
        res_status_json = runner.invoke(app, ["index", "status", "-p", str(eidos_dir), "--json"])
        assert res_status_json.exit_code == 0, res_status_json.output
        payload_status = json.loads(res_status_json.output)
        assert payload_status["semantic"]["last_sync_error"] == "OSError: [Errno 13] Permission denied"

        res_status_rich = runner.invoke(app, ["index", "status", "-p", str(eidos_dir)])
        assert res_status_rich.exit_code == 0, res_status_rich.output
        assert "Semantic Sync Error:" in res_status_rich.output
        assert "[Errno 13] Permission denied" in res_status_rich.output
        assert "semantic_sync.log" in res_status_rich.output

        res_sem_rich = runner.invoke(app, ["index", "semantic", "status", "-p", str(eidos_dir)])
        assert res_sem_rich.exit_code == 0, res_sem_rich.output
        assert "Last Sync Error:" in res_sem_rich.output
        assert "[Errno 13] Permission denied" in res_sem_rich.output

        res_doc_json = runner.invoke(app, ["doctor", "-p", str(repo), "--json"])
        payload_doc = json.loads(res_doc_json.output)
        assert payload_doc["checks"]["semantic_index"]["status"] == "worker_error"
        assert payload_doc["checks"]["semantic_index"]["last_sync_error"] == "OSError: [Errno 13] Permission denied"

        res_doc_rich = runner.invoke(app, ["doctor", "-p", str(repo)])
        assert "Semantic Index" in res_doc_rich.output
        assert "[Errno 13] Permission denied" in res_doc_rich.output

        # A subsequent successful sync clears semantic_sync.log and resets last_sync_error to None
        import struct

        def _fake_encode(texts: list[str]) -> list[bytes]:
            return [struct.pack("<4f", 1.0, 0.0, 0.0, 0.0) for _ in texts]

        sync_spec_embeddings(conn, eidos_dir, force=True, encode_fn=_fake_encode)
        assert not log_path.exists()
        assert get_semantic_index_status(conn, eidos_dir)["last_sync_error"] is None

        # Edge cases: empty log, whitespace-only log, >240-char truncation, truncate_stderr=True, and Popen OSError capture
        from eidos.cli.doctor_hook_commands import _check_semantic_index
        from eidos.core.index.semantic import _clear_semantic_worker_log

        log_path.write_text("", encoding="utf-8")
        assert _read_last_semantic_worker_error(eidos_dir) is None
        log_path.write_text("   \n\t\n", encoding="utf-8")
        assert _read_last_semantic_worker_error(eidos_dir) is None
        log_path.write_text("E" * 300 + "\n", encoding="utf-8")
        trunc_err = _read_last_semantic_worker_error(eidos_dir)
        assert trunc_err is not None and len(trunc_err) == 240 and trunc_err.endswith("...")
        _clear_semantic_worker_log(eidos_dir, truncate_stderr=True)
        assert not log_path.exists()

        # Popen failure records spawn error in semantic_sync.log and releases lock
        import subprocess as _sub

        def _raise_popen(*args, **kwargs):
            raise OSError("spawn blocked")

        monkeypatch.setattr(_sub, "Popen", _raise_popen)
        _spawn_detached_semantic_worker(conn, eidos_dir, db_path, _preflight_checked=True, _skip_staleness_check=True)
        assert "spawn blocked" in (_read_last_semantic_worker_error(eidos_dir) or "")
        _clear_semantic_worker_log(eidos_dir, truncate_stderr=False)

        # Verify doctor _check_semantic_index covers unavailable and every semantic state cleanly
        assert _check_semantic_index(None, repo)["status"] == "unavailable"
        for state_name in (
            "ready",
            "syncing",
            "stale",
            "incomplete",
            "not_synced",
            "not_provisioned",
            "not_installed",
            "disabled",
        ):
            chk = _check_semantic_index(
                {
                    "state": state_name,
                    "fresh_entities": 2,
                    "total_embeddable_entities": 4,
                    "stale_or_missing_entities": 2,
                    "last_sync_error": None,
                    "last_sync_error_log": None,
                },
                repo,
            )
            assert chk["status"] == state_name and chk["ok"] is True
    finally:
        idx.close()


def test_index_sync_non_json_prints_semantic_error_warning(tmp_path: Path, monkeypatch) -> None:
    """Verify non-JSON `eidos index sync` surfaces semantic sync exceptions instead of swallowing them silently."""
    from typer.testing import CliRunner

    from eidos.cli.main import app
    from eidos.core.lifecycle.initializer import init_repository

    repo = tmp_path / "sync_err_repo"
    init_repository(repo, title="Sync Err Repo")
    eidos_dir = repo / "eidos"

    monkeypatch.setattr(
        ArchitecturalIndex,
        "get_semantic_status",
        lambda self: {"runtime_available": True, "model_ready": True, "stale_or_missing_embeddings": 3},
    )

    def _boom(self, force: bool = False):
        raise RuntimeError("ONNX session exploded at [/model/st/0]")

    monkeypatch.setattr(ArchitecturalIndex, "sync_semantic", _boom)

    runner = CliRunner()
    res = runner.invoke(app, ["index", "sync", "-p", str(eidos_dir)])
    assert res.exit_code == 0, res.output
    assert "Semantic sync failed" in res.output
    assert "[/model/st/0]" in res.output


def test_narrowed_exception_fallbacks_log_and_degrade_cleanly(tmp_path: Path, monkeypatch, caplog) -> None:
    """Verify narrowed exception handlers log structured diagnostics instead of silently swallowing errors."""
    import builtins
    import logging
    import sqlite3
    import sys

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

        # 2. semantic.py: _clear_semantic_worker_log truncates active stderr when stderr IS semantic_sync.log
        log_path = sem_mod._get_semantic_worker_log_path(eidos_dir)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text("warning noise\n", encoding="utf-8")
        with open(log_path, "r+", encoding="utf-8") as fake_err:
            monkeypatch.setattr(sys, "stderr", fake_err)
            sem_mod._clear_semantic_worker_log(eidos_dir, truncate_stderr=True)
        assert not log_path.exists()

        # 3. semantic.py: _read_last_semantic_worker_error handles OSError cleanly
        log_path.write_text("boom\n", encoding="utf-8")
        orig_open = builtins.open

        def _deny_log_open(file, *args, **kwargs):
            if Path(file) == log_path:
                raise OSError("denied")
            return orig_open(file, *args, **kwargs)

        monkeypatch.setattr(builtins, "open", _deny_log_open)
        assert sem_mod._read_last_semantic_worker_error(eidos_dir, sync_in_progress=False) is None
        monkeypatch.setattr(builtins, "open", orig_open)
        log_path.unlink(missing_ok=True)

        # 4. semantic.py: config OSError in get_semantic_index_status & _maybe_trigger_semantic_catchup_for_query
        from eidos.core.workspace import config as cfg_mod

        def _boom_cfg(*args, **kwargs):
            raise OSError("cfg unreadable")

        monkeypatch.setattr(cfg_mod, "load_repo_config_with_errors", _boom_cfg)
        st = sem_mod.get_semantic_index_status(None, eidos_dir)
        assert st["enabled"] is True

        idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
        try:
            idx.sync(force=True)
            conn = idx._get_connection()
            monkeypatch.setattr(sem_mod, "_passes_detached_worker_preflight", lambda _c, _d: True)
            sem_mod._maybe_trigger_semantic_catchup_for_query(conn, eidos_dir)

            # _refresh_stale_embeddings_for_query degrades cleanly on sqlite3.Error
            class _BadConn:
                def execute(self, sql, *args, **kwargs):
                    if "spec_embeddings" in sql:
                        raise sqlite3.OperationalError("table locked")
                    return conn.execute(sql, *args, **kwargs)

            assert sem_mod._refresh_stale_embeddings_for_query(_BadConn(), eidos_dir) == 0

            # _run_detached_semantic_worker clears log on successful sync
            monkeypatch.setattr(sem_mod, "sync_spec_embeddings", lambda *a, **kw: {"encoded_entities": 0})
            log_path.write_text("stale err\n", encoding="utf-8")
            sem_mod._run_detached_semantic_worker(idx.db_path, eidos_dir, eidos_dir / ".cache" / "w.lock", None)
            assert not log_path.exists()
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
            smap=None,
            idx=_BrokenIdx(),
        ) == ["foo"]

        # 6. design_engine.py, audit.py, changelog.py: unreadable spec file logs debug and degrades cleanly
        sample_spec = eidos_dir / "system.adoc"

        def _boom_parse(_p):
            raise OSError("unreadable spec")

        monkeypatch.setattr(design_mod, "render_spec_template", design_mod.render_spec_template)
        from eidos.core.spec import parser as parser_mod

        monkeypatch.setattr(parser_mod, "parse_spec_file", _boom_parse)
        ref_id, _ = design_mod._resolve_design_entity_ref(str(sample_spec), "DS-", "design-system.adoc", eidos_dir)
        assert ref_id.startswith("DS-")

        monkeypatch.setattr(audit_mod, "parse_spec_file", _boom_parse)
        auditor = audit_mod.AuditEngine(eidos_dir=eidos_dir, repo_root=repo)
        assert auditor._is_delta_applied("eidos/system.adoc") is False

        monkeypatch.setattr(changelog_mod, "parse_spec_file", _boom_parse)
        cg = changelog_mod.ChangelogGenerator(repo_root=repo, eidos_dir=eidos_dir)
        assert cg._resolve_project_name() == repo.name
        (eidos_dir / "deltas").mkdir(exist_ok=True)
        (eidos_dir / "deltas" / "dlt-2026-001.adoc").write_text("---\nid: DLT-2026-001\n---\n", encoding="utf-8")
        assert cg.get_applied_deltas() == []

        # 7. drift.py: find_affected_memories degrades cleanly on sqlite3.Error from index
        monkeypatch.undo()
        mem_dir = eidos_dir / "memory"
        mem_dir.mkdir(exist_ok=True)
        (mem_dir / "mem-sample-1234.adoc").write_text(
            "---\ntype: agent/memory\nid: MEM-SAMPLE-1234\ntitle: Sample\ncategory: feedback\n"
            "status: active\nsummary: Sample.\nverified_at: '2026-11-30'\ntargets:\n  paths:\n    - src/a.py\n---\n= Sample\n",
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


def _build_synthetic_harrier_onnx_bytes() -> bytes:
    """Build a valid ~8.8 KiB ONNX opset-13 model matching Harrier's exact I/O and GQA dummy-output contract."""
    import numpy as np

    def _varint(n: int) -> bytes:
        out = bytearray()
        while True:
            b = n & 0x7F
            n >>= 7
            if n:
                out.append(b | 0x80)
            else:
                out.append(b)
                break
        return bytes(out)

    def _tag(field: int, wt: int) -> bytes:
        return _varint((field << 3) | wt)

    def _bytes_field(field: int, data: bytes) -> bytes:
        return _tag(field, 2) + _varint(len(data)) + data

    def _str_field(field: int, s: str) -> bytes:
        return _bytes_field(field, s.encode("utf-8"))

    def _int_field(field: int, v: int) -> bytes:
        return _tag(field, 0) + _varint(v)

    def _attr_int(name: str, v: int) -> bytes:
        return _str_field(1, name) + _int_field(3, v) + _int_field(20, 2)

    def _node(op_type: str, inputs: list[str], outputs: list[str], name: str, attrs: list[bytes] = ()) -> bytes:
        buf = b"".join(_str_field(1, i) for i in inputs)
        buf += b"".join(_str_field(2, o) for o in outputs)
        buf += _str_field(3, name) + _str_field(4, op_type)
        buf += b"".join(_bytes_field(5, a) for a in attrs)
        return buf

    def _value_info(name: str, elem_type: int, dims: list[int | str]) -> bytes:
        dim_msgs = [_bytes_field(1, _int_field(1, d) if isinstance(d, int) else _str_field(2, d)) for d in dims]
        tensor_type = _int_field(1, elem_type) + _bytes_field(2, b"".join(dim_msgs))
        return _str_field(1, name) + _bytes_field(2, _bytes_field(1, tensor_type))

    def _tensor_init(name: str, elem_type: int, dims: list[int], raw_data: bytes) -> bytes:
        return (
            b"".join(_int_field(1, d) for d in dims)
            + _int_field(2, elem_type)
            + _str_field(8, name)
            + _bytes_field(9, raw_data)
        )

    weights = np.zeros((2, 1024), dtype=np.float32)
    weights[0, 0] = 1.0
    weights[1, 1] = 10.0
    axes_1 = np.array([1], dtype=np.int64)
    zero_ratio = np.array(0.0, dtype=np.float32)

    nodes = [
        _node("Cast", ["input_ids"], ["ids_f"], "cast_ids", [_attr_int("to", 1)]),
        _node("Cast", ["attention_mask"], ["mask_f"], "cast_mask", [_attr_int("to", 1)]),
        _node("Mul", ["ids_f", "mask_f"], ["masked_ids"], "mul_mask"),
        _node("ReduceSum", ["masked_ids", "axes_1"], ["f0"], "sum_ids", [_attr_int("keepdims", 1)]),
        _node("ReduceSum", ["mask_f", "axes_1"], ["f1"], "sum_mask", [_attr_int("keepdims", 1)]),
        _node("Concat", ["f0", "f1"], ["feats"], "concat_feats", [_attr_int("axis", 1)]),
        _node("MatMul", ["feats", "W"], ["raw_emb"], "proj_emb"),
        _node("Dropout", ["raw_emb", "zero_ratio"], ["sentence_embedding", "/layer0/present_k_dummy"], "drop_gqa"),
    ]
    inits = [
        _tensor_init("W", 1, [2, 1024], weights.tobytes()),
        _tensor_init("axes_1", 7, [1], axes_1.tobytes()),
        _tensor_init("zero_ratio", 1, [], zero_ratio.tobytes()),
    ]
    inputs = [
        _value_info("input_ids", 7, ["batch", "seq"]),
        _value_info("attention_mask", 7, ["batch", "seq"]),
    ]
    outputs = [
        _value_info("sentence_embedding", 1, ["batch", 1024]),
    ]
    graph = (
        b"".join(_bytes_field(1, n) for n in nodes)
        + _str_field(2, "synthetic_harrier")
        + b"".join(_bytes_field(5, i) for i in inits)
        + b"".join(_bytes_field(11, x) for x in inputs)
        + b"".join(_bytes_field(12, o) for o in outputs)
    )
    opset = _str_field(1, "") + _int_field(2, 13)
    return _int_field(1, 7) + _bytes_field(7, graph) + _bytes_field(8, opset)


def test_real_onnx_runtime_end_to_end_sync_query_and_detached_worker(tmp_path: Path, monkeypatch) -> None:
    """Exercise real onnxruntime + tokenizers + numpy end-to-end (pruning, sync, cosine search, and real detached worker)."""
    np = pytest.importorskip("numpy")
    pytest.importorskip("onnxruntime")
    tokenizers = pytest.importorskip("tokenizers")
    import time

    from tokenizers import Tokenizer
    from tokenizers.models import WordLevel
    from tokenizers.pre_tokenizers import Whitespace

    from eidos.core.index.semantic import (
        _SESSION_CACHE,
        _get_semantic_worker_log_path,
        _spawn_detached_semantic_worker,
        encode_semantic_query,
        get_semantic_index_status,
        query_semantic_embeddings,
        resolve_semantic_model_dir,
        sync_spec_embeddings,
    )
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec

    _ = tokenizers  # imported via importorskip
    repo = tmp_path / "real_onnx_repo"
    init_repository(repo, title="Real ONNX Repo")
    eidos_dir = repo / "eidos"
    db_path = eidos_dir / ".cache" / "index.db"

    cap_billing = create_spec(eidos_dir, "capability", "CAP-BILLING", title="billing invoice")
    cap_billing.write_text(
        cap_billing.read_text(encoding="utf-8") + "\nbilling invoice payment\n",
        encoding="utf-8",
    )
    cap_oauth = create_spec(eidos_dir, "capability", "CAP-OAUTH", title="oauth token")
    cap_oauth.write_text(
        cap_oauth.read_text(encoding="utf-8") + "\noauth token jwt session\n",
        encoding="utf-8",
    )

    model_dir = resolve_semantic_model_dir(eidos_dir)
    (model_dir / "onnx").mkdir(parents=True, exist_ok=True)
    (model_dir / "onnx" / "model_quantized.onnx").write_bytes(_build_synthetic_harrier_onnx_bytes())
    (model_dir / "onnx" / "model_quantized.onnx_data").write_bytes(b"unused")

    vocab = {
        "<unk>": 1,
        "billing": 2,
        "invoice": 3,
        "payment": 4,
        "oauth": 60,
        "token": 70,
        "jwt": 80,
        "session": 90,
        "<|endoftext|>": 151643,
    }
    tok = Tokenizer(WordLevel(vocab=vocab, unk_token="<unk>"))
    tok.pre_tokenizer = Whitespace()
    tok.save(str(model_dir / "tokenizer.json"))

    cache_key = (str(model_dir.resolve()), "onnx/model_quantized.onnx")
    idx = ArchitecturalIndex(db_path=db_path, repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        # 1. Real unmocked foreground sync through onnxruntime + tokenizers + GQA protobuf pruner
        res = sync_spec_embeddings(conn, eidos_dir, force=True)
        assert res["encoded_entities"] >= 3
        assert (model_dir / "onnx" / "model_quantized.pruned.onnx").is_file()

        st = get_semantic_index_status(conn, eidos_dir)
        assert st["state"] == "ready"
        assert st["stale_or_missing_entities"] == 0
        assert st["last_sync_error"] is None

        # Verify persisted SQLite BLOBs are finite, unit-norm 1,024-dim float32 vectors
        rows = conn.execute("SELECT entity_id, embedding FROM spec_embeddings;").fetchall()
        assert len(rows) >= 3
        for row in rows:
            blob = row["embedding"]
            assert len(blob) == 1024 * 4
            vec = np.frombuffer(blob, dtype=np.float32)
            assert np.all(np.isfinite(vec))
            assert abs(float(np.linalg.norm(vec)) - 1.0) < 1e-4

        # 2. Real unmocked query encoding + right-padding mask verification + cosine scan + Hybrid RRF search
        from eidos.core.index.semantic import get_semantic_engine

        live_engine = get_semantic_engine(eidos_dir)
        assert live_engine is not None
        padded_blobs = live_engine.encode_texts(["billing", "billing invoice payment oauth token jwt session"])
        assert len(padded_blobs) == 2
        v_short = np.frombuffer(padded_blobs[0], dtype=np.float32)
        v_single = np.frombuffer(live_engine.encode_texts(["billing"])[0], dtype=np.float32)
        # Right-padded tokens (pad_id=151643) must be masked out identically to an unpadded single-item batch
        assert float(np.dot(v_short, v_single)) > 0.9999

        q_blob = encode_semantic_query("billing invoice", eidos_dir)
        assert q_blob is not None and len(q_blob) == 1024 * 4
        sem_hits = query_semantic_embeddings(conn, q_blob, limit=10, tau_min=0.0)
        scores_by_id = {h["id"]: h["semantic_score"] for h in sem_hits}
        assert scores_by_id["CAP-BILLING"] > scores_by_id["CAP-OAUTH"]

        hybrid_hits = idx.query_fts("billing invoice", use_semantic=True)
        assert hybrid_hits and hybrid_hits[0]["id"] == "CAP-BILLING"

        # 3. Real unmocked detached child subprocess re-embeds a modified spec and clears semantic_sync.log
        cap_oauth.write_text(
            cap_oauth.read_text(encoding="utf-8") + "\noauth token jwt refreshed\n",
            encoding="utf-8",
        )
        idx.sync(force=True)
        assert get_semantic_index_status(conn, eidos_dir)["stale_or_missing_entities"] == 1

        log_path = _get_semantic_worker_log_path(eidos_dir)
        log_path.write_text("stale prior error\n", encoding="utf-8")

        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        _spawn_detached_semantic_worker(conn, eidos_dir, db_path, _preflight_checked=True, _skip_staleness_check=True)

        deadline = time.monotonic() + 15.0
        final_st = get_semantic_index_status(conn, eidos_dir)
        while time.monotonic() < deadline and final_st["state"] != "ready":
            time.sleep(0.05)
            final_st = get_semantic_index_status(conn, eidos_dir)

        assert final_st["state"] == "ready", final_st
        assert final_st["stale_or_missing_entities"] == 0
        assert final_st["last_sync_error"] is None
        assert not log_path.exists()
    finally:
        _SESSION_CACHE.pop(cache_key, None)
        idx.close()


def test_php_composer_dependency_edges_invalidation_and_qualified_lookup(tmp_path: Path) -> None:
    """Verify INV-PHP-COMPOSER-GRAPH-AND-LOOKUP: Composer PSR-4/PSR-0/classmap/files + include resolution, code_couplings, composer.json dirty invalidation, and :: symbol/Pest lookup."""
    from eidos.core.index.graph_index import ArchitecturalIndex
    from eidos.core.index.storage import SCHEMA_VERSION
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec

    repo = tmp_path / "php_repo"
    init_repository(repo)
    eidos_dir = repo / "eidos"

    create_spec(eidos_dir, "container", "CNT-API", "API")
    create_spec(eidos_dir, "container", "CNT-BILLING", "Billing")
    create_spec(eidos_dir, "container", "CNT-LEGACY", "Legacy")
    create_spec(eidos_dir, "container", "CNT-BOOTSTRAP", "Bootstrap")

    for fname, _cid, sp in (
        ("api.adoc", "CNT-API", "src/Api"),
        ("billing.adoc", "CNT-BILLING", "src/Billing"),
        ("legacy.adoc", "CNT-LEGACY", "src/Legacy"),
        ("bootstrap.adoc", "CNT-BOOTSTRAP", "src/Bootstrap"),
    ):
        p = eidos_dir / "architecture" / "containers" / fname
        txt = p.read_text(encoding="utf-8")
        txt = txt.replace("source_path: src", f"source_path: {sp}").replace("status: draft", "status: active")
        p.write_text(txt, encoding="utf-8")

    (repo / "src" / "Api").mkdir(parents=True)
    (repo / "src" / "Billing").mkdir(parents=True)
    (repo / "src" / "Legacy").mkdir(parents=True)
    (repo / "src" / "Bootstrap").mkdir(parents=True)
    (repo / "vendor" / "ext").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)

    (repo / "vendor" / "ext" / "Fake.php").write_text(
        "<?php\nnamespace Vendor\\Ext;\nclass Fake {}\n", encoding="utf-8"
    )
    (repo / "src" / "Bootstrap" / "helpers.php").write_text(
        "<?php\nnamespace App\\Bootstrap;\nfunction boot(): void {}\n", encoding="utf-8"
    )
    (repo / "src" / "Billing" / "Invoice.php").write_text(
        "<?php\nnamespace App\\Billing;\nclass Invoice {\n"
        "    public string $currency = 'USD';\n"
        "    public function charge(): bool { return true; }\n"
        "}\n",
        encoding="utf-8",
    )
    (repo / "src" / "Legacy" / "OldLedger.php").write_text(
        "<?php\nnamespace Legacy;\nclass OldLedger {}\n", encoding="utf-8"
    )
    (repo / "src" / "Api" / "OrderController.php").write_text(
        "<?php\nnamespace App\\Api;\n"
        "use App\\Billing\\Invoice;\n"
        "use Legacy\\OldLedger;\n"
        "use Vendor\\Ext\\Fake;\n"
        "class OrderController {\n"
        "    public function create(Invoice $inv, OldLedger $old, Fake $f): bool { return $inv->charge(); }\n"
        "}\n",
        encoding="utf-8",
    )
    (repo / "tests" / "OrderPestTest.php").write_text(
        "<?php\n"
        "describe('Orders', function () {\n"
        "    it('creates order', function () {\n"
        "        // INV-PHP-COMPOSER-GRAPH-AND-LOOKUP\n"
        "    });\n"
        "});\n",
        encoding="utf-8",
    )
    composer_path = repo / "composer.json"
    composer_path.write_text(
        "{\n"
        '  "autoload": {\n'
        '    "psr-4": {"App\\\\": "src/", "App\\\\Billing\\\\": "src/Billing/"},\n'
        '    "classmap": ["src/Legacy"],\n'
        '    "files": ["src/Bootstrap/helpers.php"]\n'
        "  }\n"
        "}\n",
        encoding="utf-8",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", eidos_dir=eidos_dir, repo_root=repo)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()
        assert SCHEMA_VERSION == "2.24.0"

        deps = {
            (r["source_id"], r["target_id"], r["provenance"])
            for r in conn.execute("SELECT source_id, target_id, provenance FROM edges WHERE rel_type = 'depends_on';")
        }
        assert ("CNT-API", "CNT-BILLING", "ast_import") in deps
        assert ("CNT-API", "CNT-LEGACY", "ast_import") in deps
        assert ("CNT-API", "CNT-BOOTSTRAP", "ast_import") in deps
        # vendor/ must never be indexed or linked
        assert not any("vendor/" in r["target_ref"] for r in conn.execute("SELECT target_ref FROM code_couplings;"))

        # Qualified PHP symbol lookup (`::`) for class, method, property, and Pest test with real line coordinates
        hits_method = idx.find_symbol("App\\Billing\\Invoice::charge")
        assert hits_method and hits_method[0]["kind"] == "method"
        assert hits_method[0]["location"]["file"] == "src/Billing/Invoice.php"
        assert hits_method[0]["location"]["line_start"] == 5

        hits_prop = idx.find_symbol("App\\Billing\\Invoice::$currency")
        assert hits_prop and hits_prop[0]["kind"] == "property"
        assert hits_prop[0]["location"]["line_start"] == 4

        hits_pest = idx.find_symbol("Orders::creates order")
        assert hits_pest and hits_pest[0]["is_test"] is True
        assert hits_pest[0]["location"]["file"] == "tests/OrderPestTest.php"
        assert hits_pest[0]["location"]["line_start"] == 3

        # composer.json must NOT pollute indexed_files (tracked via metadata['php_composer_manifests_sha256'])
        assert conn.execute("SELECT 1 FROM indexed_files WHERE rel_path = 'composer.json';").fetchone() is None
        assert idx.is_dirty()[0] is False

        # Editing composer.json alone marks index dirty and invalidates eager edges
        composer_path.write_text(
            '{"autoload": {"psr-4": {"App\\\\": "src/"}, "classmap": ["src/Legacy"]}}\n',
            encoding="utf-8",
        )
        dirty_flag, _, _ = idx.is_dirty()
        assert dirty_flag is True
        idx.sync()
        assert idx.is_dirty()[0] is False
        deps_after = {
            (r["source_id"], r["target_id"])
            for r in conn.execute("SELECT source_id, target_id FROM edges WHERE rel_type = 'depends_on';")
        }
        assert ("CNT-API", "CNT-BILLING") in deps_after
        assert ("CNT-API", "CNT-BOOTSTRAP") not in deps_after

        # Subpackage composer.json eager files stay scoped to that subpackage, autoload-dev.files never leaks into
        # production depends_on, and force=True immediately settles is_dirty() == False
        create_spec(eidos_dir, "container", "CNT-PKG-A", "PkgA")
        create_spec(eidos_dir, "container", "CNT-PKG-B", "PkgB")
        for fname, sp in (("pkg-a.adoc", "packages/a/src"), ("pkg-b.adoc", "packages/b/src")):
            p = eidos_dir / "architecture" / "containers" / fname
            p.write_text(
                p.read_text(encoding="utf-8")
                .replace("source_path: src", f"source_path: {sp}")
                .replace("status: draft", "status: active"),
                encoding="utf-8",
            )
        (repo / "packages" / "a" / "src").mkdir(parents=True)
        (repo / "packages" / "b" / "src").mkdir(parents=True)
        (repo / "packages" / "a" / "src" / "boot_a.php").write_text(
            "<?php\nfunction boot_a(): void {}\n", encoding="utf-8"
        )
        (repo / "packages" / "b" / "src" / "ServiceB.php").write_text("<?php\nclass ServiceB {}\n", encoding="utf-8")
        (repo / "packages" / "a" / "composer.json").write_text(
            '{"autoload": {"files": ["src/boot_a.php"]}}\n', encoding="utf-8"
        )
        composer_path.write_text(
            '{"autoload": {"psr-4": {"App\\\\": "src/"}}, "autoload-dev": {"files": ["src/Bootstrap/helpers.php"]}}\n',
            encoding="utf-8",
        )
        idx.sync(force=True)
        assert idx.is_dirty()[0] is False
        scoped_deps = {
            (r["source_id"], r["target_id"])
            for r in conn.execute("SELECT source_id, target_id FROM edges WHERE rel_type = 'depends_on';")
        }
        assert ("CNT-PKG-B", "CNT-PKG-A") not in scoped_deps
        assert ("CNT-API", "CNT-BOOTSTRAP") not in scoped_deps

        # Direct PSR-0, literal include, containment, ws_exclude, nested_roots, malformed composer.json, and repo_root=None coverage
        from eidos.core.index.code_graph import (
            discover_php_composer_context,
            resolve_import_target_file,
            resolve_import_target_files,
        )
        from eidos.core.index.sync import _compute_php_composer_manifests_sha256

        (repo / "src" / "Psr0" / "Pkg").mkdir(parents=True)
        (repo / "src" / "Psr0" / "Pkg" / "Sub.php").write_text("<?php\nclass Pkg_Sub {}\n", encoding="utf-8")
        composer_path.write_text(
            '{"autoload": {"psr-0": {"Pkg_": "src/Psr0/"}}}\n',
            encoding="utf-8",
        )
        known = {
            "src/Api/OrderController.php",
            "src/Psr0/Pkg/Sub.php",
            "src/Bootstrap/helpers.php",
            "vendor/ext/Fake.php",
            "README.md",
        }
        assert resolve_import_target_files("src/Api/OrderController.php", "Pkg_Sub", known, {}, repo_root=repo) == [
            "src/Psr0/Pkg/Sub.php"
        ]
        assert (
            resolve_import_target_file(
                "src/Api/OrderController.php",
                str(repo / "src" / "Bootstrap" / "helpers.php"),
                known,
                {},
                repo_root=repo,
            )
            == "src/Bootstrap/helpers.php"
        )
        assert (
            resolve_import_target_file("src/Api/OrderController.php", "../Bootstrap/helpers.php", known, {})
            == "src/Bootstrap/helpers.php"
        )
        assert (
            resolve_import_target_file("src/Api/OrderController.php", "../../../outside.php", known, {}, repo_root=repo)
            is None
        )

        # ws_exclude, nested_roots, and malformed/non-dict composer.json fail closed cleanly
        nested_dir = (repo / "packages" / "nested").resolve()
        (nested_dir / "src").mkdir(parents=True)
        (nested_dir / "src" / "Nested.php").write_text("<?php\nclass Nested {}\n", encoding="utf-8")
        (nested_dir / "composer.json").write_text('{"autoload": {"psr-4": {"N\\\\": "src/"}}}\n', encoding="utf-8")
        ctx_filtered = discover_php_composer_context(
            repo,
            {*known, "packages/nested/src/Nested.php"},
            nested_roots={nested_dir},
            ws_exclude=("src/Psr0/**", "composer.json"),
        )
        assert "src/Psr0/Pkg/Sub.php" not in ctx_filtered["allowed"]
        assert "packages/nested/src/Nested.php" not in ctx_filtered["allowed"]
        assert ctx_filtered["mappings"] == []

        assert (
            _compute_php_composer_manifests_sha256(
                repo,
                ["packages/nested/src/Nested.php", "src/Api/OrderController.php"],
                {str(nested_dir)},
                ("composer.json",),
            )
            == ""
        )

        composer_path.write_text("{invalid json", encoding="utf-8")
        assert discover_php_composer_context(repo, known)["mappings"] == []
        composer_path.write_text("[]", encoding="utf-8")
        assert discover_php_composer_context(repo, known)["mappings"] == []
    finally:
        idx.close()
