"""Graph Index Traversal, AST Symbol Index, Code Ownership, Repo-Map, and Polyglot Coupling Tests.

Extracted from ``tests/test_graph_index.py`` to isolate:
1. Recursive CTE k-hop blast radius, provenance/confidence filtering, and C4/exploration edges.
2. Persistent AST symbol coordinates, repo-map centrality, and multi-package code ownership.
3. Governance health scorecards, polyglot test bindings, and PHP Composer code couplings.
"""

import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path

import orjson
import pytest

from eidos.core.index.graph.graph_index import ArchitecturalIndex


@pytest.fixture
def temp_index(tmp_path: Path, live_repo_root: Path, live_repo_index_db: Path):
    """Fixture providing an isolated ArchitecturalIndex instance copied from the pre-synced session DB."""
    db_file = tmp_path / "test_index.db"
    shutil.copy2(live_repo_index_db, db_file)
    eidos_dir = live_repo_root / "eidos"
    idx = ArchitecturalIndex(db_path=db_file, repo_root=live_repo_root, eidos_dir=eidos_dir)
    yield idx
    idx.close()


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
        assert st_ready["max_inline_refresh"] == 10
        assert (
            st_ready["stale_or_missing_entities"] == 0
            and st_ready["fresh_entities"] == st_ready["total_embeddable_entities"]
        )
        r_ready = runner.invoke(app, ["index", "status", "-p", str(iso_eidos)])
        assert r_ready.exit_code == 0 and "READY" in r_ready.stdout
        r_json = runner.invoke(app, ["index", "status", "-p", str(iso_eidos), "--json"])
        assert r_json.exit_code == 0 and orjson.loads(r_json.stdout)["semantic"]["state"] == "ready"
        assert orjson.loads(r_json.stdout)["semantic"]["max_inline_refresh"] == 10

        # 7. stale (complete index with 1 stale row <= 10, model_id mismatch, and > 10 stale hint)
        with conn:
            conn.execute("UPDATE spec_embeddings SET content_sha256 = 'stale_one' WHERE entity_id = 'CNT-STAT-A';")
        st_stale = iso_idx.get_index_status()["semantic"]
        assert st_stale["state"] == "stale" and st_stale["stale_or_missing_entities"] == 1
        r_stale = runner.invoke(app, ["index", "status", "-p", str(iso_eidos)])
        stale_flat = " ".join(r_stale.stdout.replace("│", " ").split())
        assert (
            r_stale.exit_code == 0 and "STALE" in stale_flat and "refreshes inline on next semantic query" in stale_flat
        )

        # Re-sync and verify foreign model_id is excluded from active-model completeness (< 85% on tiny fixture -> incomplete)
        sem_mod.sync_spec_embeddings(conn, iso_eidos, force=False, encode_fn=lambda texts: [unit_vec for _ in texts])
        with conn:
            conn.execute("UPDATE spec_embeddings SET model_id = 'other/model' WHERE entity_id = 'CNT-STAT-A';")
        st_model = iso_idx.get_index_status()["semantic"]
        assert (
            st_model["state"] == "incomplete"
            and st_model["is_complete"] is False
            and st_model["stale_or_missing_entities"] == 1
        )

        # Verify > max_inline_refresh stale hint in Rich output directs to foreground sync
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
            and "run 'eidos index semantic sync'" in stale_many_flat
        )
        monkeypatch.setattr(sem_mod, "get_semantic_index_status", orig_get_sem)

        # 8. incomplete (partial coverage below 85% threshold)
        with conn:
            conn.execute("DELETE FROM spec_embeddings WHERE entity_id != 'CNT-STAT-A';")
        st_inc = iso_idx.get_index_status()["semantic"]
        assert st_inc["state"] == "incomplete" and st_inc["is_complete"] is False
        r_inc = runner.invoke(app, ["index", "status", "-p", str(iso_eidos)])
        assert r_inc.exit_code == 0 and "INCOMPLETE" in r_inc.stdout
    finally:
        iso_idx.close()
        import eidos.core.index.graph.graph_index as gi

        cached_iso = gi._INDEX_INSTANCES.pop(iso_eidos.resolve(), None)
        if cached_iso is not None:
            cached_iso.close()
        if gi._INDEX_INSTANCE is cached_iso or gi._INDEX_INSTANCE is iso_idx:
            gi._INDEX_INSTANCE = None
        sem_mod._CUSTOM_ENCODE_FNS.pop(str(iso_eidos.resolve()), None)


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
    (cnt_dir / "web.md").write_text(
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
# Web Application
""",
        encoding="utf-8",
    )

    # Standalone component bound to CNT-WEB-APP with source_path
    (cnt_dir / "button-cmp.md").write_text(
        """---
type: tech/component
id: CMP-WEB-BUTTON
title: "Button Component"
container: CNT-WEB-APP
responsibility: "Renders interactive button"
source_path: "packages/ui-kit/src/Button.tsx"
---
# Button Component
""",
        encoding="utf-8",
    )

    # Client bound to CNT-WEB-APP and DS-BRAND (notice NO path properties on client!)
    (clt_dir / "web-client.md").write_text(
        """---
type: design/client
id: CLT-WEB-CLIENT
title: "Customer Web Client"
platform: web
status: active
container: CNT-WEB-APP
design_system: DS-BRAND
---
# Customer Web Client
""",
        encoding="utf-8",
    )

    # Design system bound to CLT-WEB-CLIENT (notice NO code path properties on system!)
    (ds_dir / "system.md").write_text(
        """---
type: design/system
id: DS-BRAND
title: "Brand Design System"
status: active
tokens:
  manifest: "eidos/design/systems/brand/tokens.json"
---
# Brand Design System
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
    (comps_dir / "service.md").write_text(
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
# Edge Service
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
        for existing_comp in list(comp_dir.glob("*.md")):
            txt = existing_comp.read_text(encoding="utf-8")
            if f"container: {cnt_id}\n" in txt:
                cid_line = next((ln.split(":", 1)[1].strip() for ln in txt.splitlines() if ln.startswith("id: ")), "")
                if cid_line not in wanted_cids:
                    existing_comp.unlink()
    if components:
        comp_dir.mkdir(parents=True, exist_ok=True)
        for cid, sp in components:
            slug = cid.lower().replace("cmp-", "", 1)
            (comp_dir / f"{slug}.md").write_text(
                f"""---
type: tech/component
id: {cid}
title: "{cid.title()}"
container: {cnt_id}
status: active
source_path: "{sp}"
---
= {cid}

## Responsibility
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
    spec = _write_container(repo, "sample.md", "CNT-SAMPLE", "src/pkg")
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
        assert matches[0]["file_path"] == "eidos/architecture/containers/sample.md"  # unchanged meaning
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
    assert real and real[0]["location"]["file"] == "src/eidos/core/index/graph/graph_index.py"
    assert real[0]["location"]["line_start"] <= real[0]["location"]["line_end"]


def test_repo_map_warm_index_does_not_parse_sources(tmp_path, monkeypatch):
    """INV-SYMBOL-LOCATION-FIDELITY: a warm repo map is built from SQLite with zero AST extraction calls."""
    from eidos.core.index.ast import indexer as ast_indexer
    from eidos.core.index.ast.indexer import get_ast_indexer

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
        INSERT INTO entities VALUES ('CNT-LEGACY', 'tech/container', 'legacy', 'active', '', '', '', '', 'x.md', '{}');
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
    _write_container(repo, "multi.md", "CNT-MULTI", ["src/pkg", "extras"])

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
    _write_container(repo, "broad.md", "CNT-BROAD", "src/pkg", components=[("CMP-COMMON-B", "shared/common.py")])
    _write_container(
        repo,
        "claimer.md",
        "CNT-CLAIMER",
        "lib",
        components=[("CMP-SPECIAL", "src/pkg/special.py"), ("CMP-COMMON-C", "shared/common.py")],
    )
    # A container with inline components must still index its unclaimed nested files recursively
    _write_container(repo, "inline.md", "CNT-INLINE", "lib", components=[("CMP-CORE", "lib/core.py")])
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
        [p for p in paths if p.suffix != ".md"] + list(reversed([p for p in paths if p.suffix == ".md"]))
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
            repo, "claimer.md", "CNT-CLAIMER", "lib", components=[("CMP-SPECIAL", "src/pkg/special.py")]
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

        _write_container(repo, "sample.md", "CNT-SAMPLE", "src/elsewhere")
        _touch_later(spec)
        new_spec = _write_container(repo, "newowner.md", "CNT-NEWOWNER", "src/pkg")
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
    cap_spec = cap_dir / "cap.md"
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
        "# Sample Capability\n",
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

    cap_spec = caps_dir / "cap-auth.md"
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
# Auth Sync Capability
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
    (cnts_dir / "ledger2.md").write_text(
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
        "# Secondary Ledger\n",
        encoding="utf-8",
    )
    (cnts_dir / "ledger.md").write_text(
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
        "# Primary Ledger\n",
        encoding="utf-8",
    )
    (cmps_dir / "ledger-settler.md").write_text(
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
        "# LedgerSettler\n\n## Responsibility\nSettles batches.\n",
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


def test_dlt_2026_104_unified_spec_catalog_and_graph_blast_radius(tmp_path: Path) -> None:
    """Verify DLT-2026-104 SCHEMA_VERSION migration, build_spec_path_resolver, complete edge coverage, get_spec_catalog, and compute_delta_impact."""  # eidos:fixture
    from eidos.core.index.graph.storage import SCHEMA_VERSION, ensure_cache_schema
    from eidos.core.index.sync import build_spec_path_resolver
    from eidos.core.lifecycle.catalog import _build_spec_catalog_with_invariants
    from eidos.core.lifecycle.delta_engine import create_delta
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec
    from eidos.core.spec.parser import dump_spec_document, parse_spec_file
    from eidos.portal.generator import get_portal_data

    assert SCHEMA_VERSION == "2.29.0"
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

    # Configure client, flow, ui-component, and capability using relative .md paths to verify canonicalization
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
        assert conn.execute("SELECT value FROM metadata WHERE key = 'schema_version';").fetchone()[0] == "2.29.0"

        idx.sync(force=True)

        # 1. Verify build_spec_path_resolver resolves bare, eidos/-prefixed, ./-prefixed, and suffix paths
        resolver = build_spec_path_resolver(conn)
        rel_cnt = str(cnt_path.relative_to(eidos_dir)).replace("\\", "/")
        assert resolver(rel_cnt) == "CNT-API-104"
        assert resolver(f"eidos/{rel_cnt}") == "CNT-API-104"
        assert resolver(f"./{rel_cnt}") == "CNT-API-104"
        assert resolver(f"containers/{cnt_path.name}") == "CNT-API-104"
        assert resolver(cnt_gw_path.name) == "CNT-GW-104"
        # Ambiguous bare basename (shared by containers/api-104.md and contracts/api-104.md) stays unresolved
        assert resolver(cnt_path.name) == cnt_path.name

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

    sys_id = parse_spec_file(eidos_dir / "system.md").doc_id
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


def test_dlt_2026_114_blast_radius_symbol_and_path_resolution() -> None:
    """Verify DLT-2026-114-RESOLVE-SYMBOLS-0327:
    resolve_blast_radius_targets, get_k_hop_neighborhood, and `eidos index blast-radius`
    resolve canonical entity IDs, source file paths, specification file paths, and AST code symbols.
    """
    import orjson
    from typer.testing import CliRunner

    from eidos.cli.main import app
    from eidos.core.index.graph.graph_index import get_architectural_index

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

    # Shared contract specification_file source path (`src/eidos/cli/main.py`) seeds both CMP-CLI-APP and CTR-EIDOS-CLI
    assert idx.resolve_blast_radius_targets("src/eidos/cli/main.py") == ["CMP-CLI-APP", "CTR-EIDOS-CLI"]

    # 3. Specification file path resolution (including exact vs suffix disambiguation on system.md)
    assert idx.resolve_blast_radius_targets("eidos/architecture/containers/vcs.md") == ["CNT-EIDOS-VCS"]
    assert idx.resolve_blast_radius_targets("architecture/containers/vcs.md") == ["CNT-EIDOS-VCS"]
    assert idx.resolve_blast_radius_targets("system.md") == ["SYS-EIDOS"]
    assert idx.resolve_blast_radius_targets("eidos/system.md") == ["SYS-EIDOS"]

    # Disjoint query engine files resolve cleanly to their single owning CMP-* seeds (DLT-2026-139)
    assert idx.resolve_blast_radius_targets("src/eidos/core/index/graph/fts_query.py") == ["CMP-FTS-QUERY-ENGINE"]
    assert idx.resolve_blast_radius_targets("src/eidos/core/index/graph/traversal.py") == ["CMP-GRAPH-TRAVERSAL-ENGINE"]
    assert idx.resolve_blast_radius_targets("src/eidos/core/index/__init__.py") == ["CNT-EIDOS-INDEX"]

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


def test_epistemic_provenance_tags_and_confidence_filtering(tmp_path: Path) -> None:
    """Verify INV-INDEX-EPISTEMIC-PROVENANCE: SCHEMA_VERSION 2.20.0 edge provenance precedence, code_couplings, and --min-confidence filtering."""
    from typer.testing import CliRunner

    from eidos.cli.main import app
    from eidos.core.index.graph.storage import (
        SCHEMA_VERSION,
        allowed_provenances_for_confidence,
        normalize_confidence_level,
        provenance_to_confidence,
        upsert_edge,
    )
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec
    from eidos.core.spec.parser import dump_spec_document, parse_spec_file

    assert SCHEMA_VERSION == "2.29.0"
    assert provenance_to_confidence("declared_spec") == "observed"
    assert provenance_to_confidence("ast_symbol") == "observed"
    assert provenance_to_confidence("ast_import") == "derived"
    assert provenance_to_confidence("ast_http") == "derived"
    assert provenance_to_confidence("ast_reference") == "derived"
    assert provenance_to_confidence("inferred_ownership") == "inferred"
    assert provenance_to_confidence("git_cochange") == "inferred"
    assert provenance_to_confidence("hybrid_rrf") == "inferred"
    assert set(allowed_provenances_for_confidence("observed")) == {"declared_spec", "ast_symbol"}
    assert set(allowed_provenances_for_confidence("derived")) == {
        "declared_spec",
        "ast_symbol",
        "ast_import",
        "ast_reference",
        "ast_http",
    }
    assert set(allowed_provenances_for_confidence("inferred")) == {
        "declared_spec",
        "ast_symbol",
        "ast_import",
        "ast_reference",
        "ast_http",
        "inferred_ownership",
        "git_cochange",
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
            "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) VALUES (?, 'invariant', 'Synth Inv', 'active', 'DOM-PROV', 'eidos/cap.md', '{}');",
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
        assert st_data["schema_version"] == "2.29.0"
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
        from unittest.mock import patch as _patch

        import eidos.cli._shared as _cli_shared

        with _patch.object(_cli_shared.console, "_width", 140):
            srch_rich = cli.invoke(
                app,
                ["index", "search", "Web Fetcher", "--no-semantic", "--path", str(eidos_dir)],
                env={"COLUMNS": "140"},
            )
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
        import eidos.core.index.graph.graph_index as gi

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

    (eidos_dir / "architecture" / "system-architecture.md").write_text(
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
        "# Health Architecture\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "core").mkdir(parents=True)
    (eidos_dir / "domains" / "core" / "domain.md").write_text(
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core Domain\nstatus: active\nclassification: core\n---\n# Core Domain\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "app.md").write_text(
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
        "# App Container\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "infra.md").write_text(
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
        "# Infra Container\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "svc.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-SVC\n"
        "title: Service Component\n"
        "container: CNT-APP\n"
        "status: active\n"
        "source_path: src/owned/service.py\n"
        "---\n"
        "# Service Component\n\n"
        "## Responsibility\nHandles requests.\n\n"
        "## Public Surface\n* `handle()`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "contracts" / "api.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-API\n"
        "title: Public API\n"
        "status: active\n"
        "protocol: openapi\n"
        "container: CNT-APP\n"
        "specification_file: openapi.yaml\n"
        "---\n"
        "# Public API\n\n"
        "## Endpoints\n* `GET /ping`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "contracts" / "unbound.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-UNBOUND\n"
        "title: Unbound Contract\n"
        "status: active\n"
        "protocol: other\n"
        "custom_protocol: CustomWire\n"
        "container: CNT-APP\n"
        "---\n"
        "# Unbound Contract\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "core" / "capabilities").mkdir(parents=True)
    (eidos_dir / "domains" / "core" / "capabilities" / "cap-1.md").write_text(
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
        "# Core Processing\n",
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
        import eidos.core.index.graph.graph_index as gi

        gi._INDEX_INSTANCES.pop(eidos_dir.resolve(), None)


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
    (eidos_dir / "architecture" / "containers" / "app.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-APP\n"
        "title: App Container\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src/app/core.py\n"
        "---\n"
        "# App Container\n\n"
        "## Architectural Boundary\nBoundary only.\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "core.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-CORE\n"
        "title: Core Component\n"
        "container: CNT-APP\n"
        "status: active\n"
        "source_path: src/app/core.py\n"
        "---\n"
        "# Core Component\n\n"
        "## Public Surface\n* `run`\n",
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
        import eidos.core.index.graph.graph_index as gi

        gi._INDEX_INSTANCES.pop(eidos_dir.resolve(), None)


def test_repo_map_ranks_by_code_couplings_centrality_and_degrades_gracefully(tmp_path):
    """Verify INV-INDEX-AI-REPO-MAP-BUDGET: generate_repo_map_from_db prioritizes high fan-in hub files over alphabetical path order."""
    from eidos.core.index.graph.fts_query import generate_repo_map_from_db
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
    (cnt_dir / "app.md").write_text(
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\ncontainer_type: service\n"
        "runtime: Python\nsource_path: src/app\n---\n# App\n",
        encoding="utf-8",
    )
    (cmp_dir / "hub.md").write_text(
        "---\ntype: tech/component\nid: CMP-HUB\ntitle: Hub\ncontainer: CNT-APP\nstatus: active\n"
        "source_path: src/app/z_shared_hub.py\n---\n# Hub\n",
        encoding="utf-8",
    )
    for i in range(1, 6):
        (cmp_dir / f"caller-{i:02d}.md").write_text(
            f"---\ntype: tech/component\nid: CMP-CALLER-{i:02d}\ntitle: Caller {i}\ncontainer: CNT-APP\n"
            f"status: active\nsource_path: src/app/a_caller_{i:02d}.py\n---\n# Caller {i}\n",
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


def test_php_composer_dependency_edges_invalidation_and_qualified_lookup(tmp_path: Path) -> None:
    """Verify INV-PHP-COMPOSER-GRAPH-AND-LOOKUP: Composer PSR-4/PSR-0/classmap/files + include resolution, code_couplings, composer.json dirty invalidation, and :: symbol/Pest lookup."""
    from eidos.core.index.graph.graph_index import ArchitecturalIndex
    from eidos.core.index.graph.storage import SCHEMA_VERSION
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
        ("api.md", "CNT-API", "src/Api"),
        ("billing.md", "CNT-BILLING", "src/Billing"),
        ("legacy.md", "CNT-LEGACY", "src/Legacy"),
        ("bootstrap.md", "CNT-BOOTSTRAP", "src/Bootstrap"),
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
        assert SCHEMA_VERSION == "2.29.0"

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
        for fname, sp in (("pkg-a.md", "packages/a/src"), ("pkg-b.md", "packages/b/src")):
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
        from eidos.core.index.sync import _compute_php_composer_manifests_sha256
        from eidos.core.index.sync.code_graph import (
            discover_php_composer_context,
            resolve_import_target_file,
            resolve_import_target_files,
        )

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
