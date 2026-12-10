"""Tests for deterministic Git co-change coupling storage, sync, traversal, and isolation (INV-INDEX-GIT-COCHANGE-SYNC)."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from eidos.cli.main import app
from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.index.graph.storage import (
    _MANAGED_TABLES,
    EMBEDDING_SCHEMA_VERSION,
    SCHEMA_VERSION,
    ensure_cache_schema,
    open_cache_connection,
    upsert_edge,
)
from eidos.core.index.sync.cochange import (
    get_git_cochange_status,
    is_cochange_dirty,
    project_component_cochange_edges,
    query_cochanged_files,
    read_git_head_sha,
    sync_git_cochange,
)
from eidos.core.lifecycle.audit import AuditEngine
from eidos.core.lifecycle.delta_engine import create_delta, detect_delta_conflicts
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.spec.boundary_validator import evaluate_import_boundaries
from eidos.portal.generator import get_portal_data


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@eidos.dev", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )


def _init_cochange_repo(root: Path) -> Path:
    """Create a realistic Git repo with 3 components (backend, frontend, docs) and co-edited history."""
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-b", "main")
    init_repository(root, title="Cochange Test System")
    eidos_dir = root / "eidos"

    (eidos_dir / "domains" / "app").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "domains" / "app" / "domain.adoc").write_text(
        "---\ntype: product/domain\nid: DOM-APP\ntitle: App Domain\nstatus: active\n---\n= Domain: App\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "explorations").mkdir(parents=True, exist_ok=True)

    (eidos_dir / "architecture" / "containers" / "backend.adoc").write_text(
        "---\ntype: tech/container\nid: CNT-BACKEND\ntitle: Backend\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/backend\ndomain: DOM-APP\ntier: core\n---\n"
        "= Container: Backend\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "frontend.adoc").write_text(
        "---\ntype: tech/container\nid: CNT-FRONTEND\ntitle: Frontend\nstatus: active\n"
        "container_type: web_app\nruntime: TypeScript\nsource_path: src/frontend\ndomain: DOM-APP\ntier: presentation\n---\n"
        "= Container: Frontend\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "docs.adoc").write_text(
        "---\ntype: tech/container\nid: CNT-DOCS\ntitle: Docs\nstatus: active\n"
        "container_type: library\nruntime: Markdown\nsource_path: docs\ndomain: DOM-APP\ntier: presentation\n---\n"
        "= Container: Docs\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "backend-api.adoc").write_text(
        "---\ntype: tech/component\nid: CMP-BACKEND-API\ntitle: BackendApi\ncontainer: CNT-BACKEND\n"
        "status: active\nsource_path: src/backend/api.py\n---\n= Component: BackendApi\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "frontend-view.adoc").write_text(
        "---\ntype: tech/component\nid: CMP-FRONTEND-VIEW\ntitle: FrontendView\ncontainer: CNT-FRONTEND\n"
        "status: active\nsource_path: src/frontend/view.ts\n---\n= Component: FrontendView\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "docs-guide.adoc").write_text(
        "---\ntype: tech/component\nid: CMP-DOCS-GUIDE\ntitle: DocsGuide\ncontainer: CNT-DOCS\n"
        "status: active\nsource_path: docs/guide.md\n---\n= Component: DocsGuide\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "unrelated.adoc").write_text(
        "---\ntype: tech/component\nid: CMP-UNRELATED\ntitle: Unrelated\ncontainer: CNT-BACKEND\n"
        "status: active\nsource_path: src/backend/unrelated.py\n---\n= Component: Unrelated\n",
        encoding="utf-8",
    )
    # Exploration linked to CMP-FRONTEND-VIEW to verify terminal 1-hop leaf prevents depth-2 EXP-* bridge leaks
    (eidos_dir / "explorations" / "exp-2026-099.adoc").write_text(
        "---\ntype: product/exploration\nid: EXP-2026-099\ntitle: Frontend Spike\nstatus: proposed\n---\n"
        "= Exploration: Frontend Spike\n\nExplores `CMP-FRONTEND-VIEW`.\n",
        encoding="utf-8",
    )

    (root / "src" / "backend").mkdir(parents=True, exist_ok=True)
    (root / "src" / "frontend").mkdir(parents=True, exist_ok=True)
    (root / "docs").mkdir(parents=True, exist_ok=True)

    # Create 30 unrelated commits touching unrelated.py + filler files so total_weighted_commits yields lift >= 5.0
    for i in range(30):
        (root / "src" / "backend" / "unrelated.py").write_text(f"def other_{i}():\n    return {i}\n", encoding="utf-8")
        (root / "src" / "backend" / f"filler_{i % 6}.py").write_text(f"X = {i}\n", encoding="utf-8")
        _git(root, "add", ".")
        _git(root, "commit", "-m", f"unrelated {i}", "--quiet")

    # Create 5 commits co-editing backend/api.py + frontend/view.ts + docs/guide.md (zero static imports!)
    for i in range(5):
        (root / "src" / "backend" / "api.py").write_text(
            f"def get_payload_{i}():\n    return {{'v': {i}}}\n", encoding="utf-8"
        )
        (root / "src" / "frontend" / "view.ts").write_text(
            f"export function renderView_{i}(): number {{ return {i}; }}\n", encoding="utf-8"
        )
        (root / "docs" / "guide.md").write_text(f"# Guide v{i}\n", encoding="utf-8")
        _git(root, "add", ".")
        _git(root, "commit", "-m", f"feature sync {i}", "--quiet")

    return eidos_dir


def test_git_cochange_incremental_sync_edge_projection_and_fallbacks(tmp_path: Path) -> None:
    """Verify INV-INDEX-GIT-COCHANGE-SYNC: direct HEAD resolution, HEAD-advance dirty check, incremental sync,
    rebase/shallow/non-Git/monorepo/worktree handling, spec_edges preservation, terminal 1-hop blast-radius,
    RemovalAuditor/Portal/detect_delta_conflicts/boundary isolation, status CLI, and spec_embeddings migration."""
    assert SCHEMA_VERSION == "2.26.0"
    assert len(_MANAGED_TABLES) == 19

    repo = tmp_path / "cochange_repo"
    eidos_dir = _init_cochange_repo(repo)

    # 1. Direct .git/HEAD resolution matches git rev-parse HEAD
    head_sha = read_git_head_sha(repo)
    rev_parse_sha = _git(repo, "rev-parse", "HEAD").stdout.strip().lower()
    assert head_sha == rev_parse_sha

    # 2. Initial sync ingests co-change history and projects component co_changed_with edges (incl. non-AST docs!)
    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    idx.sync()
    conn = idx._get_connection()

    status = idx.get_index_status()
    assert status["schema_version"] == "2.26.0"
    assert status["cochange"]["status"] == "ok"
    assert status["cochange"]["last_head_sha"] == head_sha
    assert status["cochange"]["stored_pairs"] >= 3
    assert status["cochange"]["projected_edges"] >= 2
    assert status["edge_counts_by_provenance"].get("git_cochange", 0) >= 2

    # Clean HEAD reports not dirty
    assert not is_cochange_dirty(conn, repo)
    dirty_after, _, _ = idx.is_dirty()
    assert dirty_after is False

    # Verify projected co_changed_with edges include backend <-> frontend and non-AST docs
    cc_edges = conn.execute(
        "SELECT source_id, target_id, rel_type, provenance, evidence FROM edges WHERE provenance = 'git_cochange';"
    ).fetchall()
    edge_pairs = {frozenset((r["source_id"], r["target_id"])) for r in cc_edges}
    assert frozenset(("CMP-BACKEND-API", "CMP-FRONTEND-VIEW")) in edge_pairs
    assert frozenset(("CMP-BACKEND-API", "CMP-DOCS-GUIDE")) in edge_pairs
    assert all(r["rel_type"] == "co_changed_with" and "cochange:count=" in r["evidence"] for r in cc_edges)

    # 3. Edge precedence: higher provenance (declared_spec) always beats git_cochange on upsert_edge
    upsert_edge(
        conn, "CMP-BACKEND-API", "CMP-FRONTEND-VIEW", "co_changed_with", provenance="git_cochange", evidence="low"
    )
    upsert_edge(
        conn, "CMP-BACKEND-API", "CMP-FRONTEND-VIEW", "co_changed_with", provenance="declared_spec", evidence="high"
    )
    row_prec = conn.execute(
        "SELECT provenance, evidence FROM edges WHERE source_id = 'CMP-BACKEND-API' AND target_id = 'CMP-FRONTEND-VIEW' AND rel_type = 'co_changed_with';"
    ).fetchone()
    assert row_prec["provenance"] == "declared_spec"
    assert row_prec["evidence"] == "high"
    # Re-project restores clean git_cochange edges (after cleaning synthetic declared_spec co_changed_with)
    conn.execute("DELETE FROM edges WHERE rel_type = 'co_changed_with' AND provenance = 'declared_spec';")
    conn.commit()
    assert project_component_cochange_edges(conn, repo_root=repo) >= 2
    conn.commit()

    # 4. Terminal 1-hop leaf blast-radius traversal + strict derived/observed exclusion
    # Add an explicit edge from CMP-FRONTEND-VIEW to EXP-2026-099 to verify depth-2 bridge suppression
    upsert_edge(conn, "EXP-2026-099", "CMP-FRONTEND-VIEW", "affects", provenance="declared_spec", evidence="test")
    conn.commit()
    nh_d1 = idx.get_k_hop_neighborhood("CMP-BACKEND-API", max_depth=1, min_confidence="inferred")
    nh_d1_ids = {n["id"] for n in nh_d1}
    assert "CMP-FRONTEND-VIEW" in nh_d1_ids
    assert "CMP-DOCS-GUIDE" in nh_d1_ids

    nh_d2 = idx.get_k_hop_neighborhood("CMP-BACKEND-API", max_depth=2, min_confidence="inferred")
    nh_d2_ids = {n["id"] for n in nh_d2}
    # Terminal 1-hop leaf rule must prevent walking CMP-BACKEND-API --(git_cochange)--> CMP-FRONTEND-VIEW --(declared_spec)--> EXP-2026-099
    assert "EXP-2026-099" not in nh_d2_ids

    nh_derived = idx.get_k_hop_neighborhood("CMP-BACKEND-API", max_depth=1, min_confidence="derived")
    assert "CMP-FRONTEND-VIEW" not in {n["id"] for n in nh_derived}
    nh_observed = idx.get_k_hop_neighborhood("CMP-BACKEND-API", max_depth=1, min_confidence="observed")
    assert "CMP-FRONTEND-VIEW" not in {n["id"] for n in nh_observed}

    # 5. Isolation: RemovalAuditor / execute_incoming_references, PortalGenerator, detect_delta_conflicts, boundary validator
    inc_refs = idx.get_incoming_references("CMP-FRONTEND-VIEW")
    assert all(r["provenance"] != "git_cochange" for r in inc_refs)
    auditor = AuditEngine(eidos_dir)
    # Create a delta removing CMP-FRONTEND-VIEW (no static spec refs); AuditEngine must not fail on co_changed_with
    rem_delta_path = create_delta(eidos_dir, title="Remove Frontend View", kind="enabler")
    rem_text = rem_delta_path.read_text(encoding="utf-8").replace(
        "mutations: []",
        "mutations:\n  - operation: remove\n    target: CMP-FRONTEND-VIEW\n    details: Remove view",
    )
    rem_delta_path.write_text(rem_text, encoding="utf-8")
    audit_res = auditor.audit_delta(rem_delta_path.stem.upper())
    assert all(v.relationship != "co_changed_with" for v in audit_res.graph_violations)
    rem_delta_path.unlink()

    # PortalGenerator excludes git_cochange from top-level edges
    portal_data = get_portal_data(eidos_dir)
    assert all(e["type"] != "co_changed_with" for e in portal_data["edges"])

    # detect_delta_conflicts uses derived confidence and ignores git_cochange edges
    d1 = create_delta(eidos_dir, title="Touch Backend", kind="feature")
    d1.write_text(
        d1.read_text(encoding="utf-8").replace(
            "mutations: []",
            "mutations:\n  - operation: modify\n    target: CMP-BACKEND-API\n    details: Edit backend",
        ),
        encoding="utf-8",
    )
    d2 = create_delta(eidos_dir, title="Touch Frontend", kind="feature")
    d2.write_text(
        d2.read_text(encoding="utf-8").replace(
            "mutations: []",
            "mutations:\n  - operation: modify\n    target: CMP-FRONTEND-VIEW\n    details: Edit frontend",
        ),
        encoding="utf-8",
    )
    conflicts = detect_delta_conflicts(eidos_dir, include_blast_radius=True)
    for overlap in conflicts["blast_radius_overlaps"]:
        assert "CMP-FRONTEND-VIEW" not in overlap["shared_entities"]
        assert "CMP-BACKEND-API" not in overlap["shared_entities"]
    d1.unlink()
    d2.unlink()

    # Boundary validator has 0 git_cochange rows in code_couplings and 0 violations
    assert conn.execute("SELECT COUNT(*) FROM code_couplings WHERE provenance = 'git_cochange';").fetchone()[0] == 0
    violations, _ = evaluate_import_boundaries(eidos_dir, repo_root=repo)
    assert violations == []

    # 6. Incremental spec edit + force=True preserve/re-project co_changed_with edges on clean HEAD
    be_spec = eidos_dir / "architecture" / "components" / "backend-api.adoc"
    be_spec.write_text(be_spec.read_text(encoding="utf-8") + "\nUpdated note.\n", encoding="utf-8")
    idx.sync()
    assert conn.execute("SELECT COUNT(*) FROM edges WHERE provenance = 'git_cochange';").fetchone()[0] >= 2
    idx.sync(force=True)
    assert conn.execute("SELECT COUNT(*) FROM edges WHERE provenance = 'git_cochange';").fetchone()[0] >= 2

    # 7. HEAD advance detected by check_index_dirty -> cochange-only incremental refresh
    (repo / "src" / "backend" / "api.py").write_text("def get_payload_next():\n    return 99\n", encoding="utf-8")
    (repo / "src" / "frontend" / "view.ts").write_text(
        "export function renderViewNext(): number { return 99; }\n", encoding="utf-8"
    )
    idx.sync()  # Syncs file edits BEFORE commit so file mtimes match DB
    _git(repo, "add", "src/backend/api.py", "src/frontend/view.ts")
    _git(repo, "commit", "-m", "incremental co-change commit", "--quiet")
    new_head = read_git_head_sha(repo)
    assert new_head and new_head != head_sha
    dirty_on_head, to_upd, to_del = idx.is_dirty()
    assert dirty_on_head is True
    assert to_upd == [] and to_del == []
    idx.sync()
    assert idx.get_index_status()["cochange"]["last_head_sha"] == new_head
    assert idx.get_index_status()["cochange"]["commits_ingested"] == 36

    # 8. Rebase/amend fallback rebuilds cleanly when last_head_sha is no longer an ancestor
    (repo / "src" / "backend" / "api.py").write_text("def get_payload_amended():\n    return 100\n", encoding="utf-8")
    _git(repo, "add", "src/backend/api.py")
    _git(repo, "commit", "--amend", "-m", "amended commit", "--quiet")
    amended_head = read_git_head_sha(repo)
    assert amended_head and amended_head != new_head
    res_reb = sync_git_cochange(conn, repo, eidos_dir=eidos_dir)
    conn.commit()
    assert res_reb["mode"] == "full_rebuild"
    assert get_git_cochange_status(conn)["last_head_sha"] == amended_head

    # 9. query_cochanged_files returns high-confidence siblings and excludes deleted/input files
    hints = query_cochanged_files(conn, ["src/backend/api.py"], repo_root=repo, limit=5)
    hint_files = [h["file"] for h in hints]
    assert "src/frontend/view.ts" in hint_files
    assert "src/backend/api.py" not in hint_files
    # Passing both files excludes both from output
    hints_both = query_cochanged_files(conn, ["src/backend/api.py", "src/frontend/view.ts"], repo_root=repo, limit=5)
    assert "src/frontend/view.ts" not in [h["file"] for h in hints_both]

    # 10. CLI `eidos index status` Rich & --json output expose cochange telemetry
    runner = CliRunner()
    res_json = runner.invoke(app, ["index", "status", "--path", str(eidos_dir), "--json"])
    assert res_json.exit_code == 0, res_json.output
    payload = json.loads(res_json.output)
    assert payload["cochange"]["status"] == "ok"
    assert payload["cochange"]["projected_edges"] >= 2
    res_rich = runner.invoke(app, ["index", "status", "--path", str(eidos_dir)])
    assert res_rich.exit_code == 0
    assert "Co-Change Graph:" in res_rich.output

    # 11. Linked Git worktree (commondir resolution)
    wt_dir = tmp_path / "linked_wt"
    _git(repo, "worktree", "add", "-b", "wt-branch", str(wt_dir), "HEAD")
    assert read_git_head_sha(wt_dir) == amended_head
    _git(repo, "worktree", "remove", "--force", str(wt_dir))

    # 12. Shallow clone (--depth 1) & non-Git workspace degrade cleanly
    shallow_dir = tmp_path / "shallow_clone"
    subprocess.run(
        ["git", "clone", "--depth", "1", f"file://{repo}", str(shallow_dir)],
        check=True,
        capture_output=True,
    )
    sh_conn = open_cache_connection(tmp_path / "shallow.db")
    sh_res = sync_git_cochange(sh_conn, shallow_dir)
    sh_conn.commit()
    assert sh_res["mode"] == "shallow_skip"
    assert get_git_cochange_status(sh_conn)["status"] == "shallow_or_young"
    sh_conn.close()

    nongit_dir = tmp_path / "nongit"
    nongit_dir.mkdir()
    ng_conn = open_cache_connection(tmp_path / "nongit.db")
    ng_res = sync_git_cochange(ng_conn, nongit_dir)
    ng_conn.commit()
    assert ng_res["mode"] == "non_git"
    assert get_git_cochange_status(ng_conn)["status"] == "non_git"
    assert not is_cochange_dirty(ng_conn, nongit_dir)
    ng_conn.close()

    # 13. Monorepo sub-project scoping strips prefix and excludes sibling sub-projects
    mono = tmp_path / "monorepo"
    mono.mkdir()
    _git(mono, "init", "-b", "main")
    sub_a = mono / "packages" / "svc-a"
    sub_b = mono / "packages" / "svc-b"
    (sub_a / "src").mkdir(parents=True)
    (sub_b / "src").mkdir(parents=True)
    init_repository(sub_a, title="Svc A")
    init_repository(sub_b, title="Svc B")
    for i in range(6):
        (sub_a / "src" / "a1.py").write_text(f"A1={i}\n", encoding="utf-8")
        (sub_a / "src" / "a2.py").write_text(f"A2={i}\n", encoding="utf-8")
        (sub_b / "src" / "b1.py").write_text(f"B1={i}\n", encoding="utf-8")
        _git(mono, "add", ".")
        _git(mono, "commit", "-m", f"mono {i}", "--quiet")
    mono_conn = open_cache_connection(tmp_path / "mono.db")
    assert read_git_head_sha(sub_a) == _git(mono, "rev-parse", "HEAD").stdout.strip().lower()
    m_res = sync_git_cochange(mono_conn, sub_a, eidos_dir=sub_a / "eidos")
    mono_conn.commit()
    assert m_res["mode"] == "full_rebuild"
    tracked_a = {r[0] for r in mono_conn.execute("SELECT file_path FROM git_file_commits;").fetchall()}
    assert "src/a1.py" in tracked_a and "src/a2.py" in tracked_a
    assert not any("svc-b" in p or "b1.py" in p for p in tracked_a)
    mono_conn.close()

    # 14. Migration from 2.24.0 -> 2.25.0 preserves compatible spec_embeddings
    mig_db = tmp_path / "mig_224.db"
    mconn = sqlite3.connect(mig_db)
    ensure_cache_schema(mconn)
    mconn.execute("UPDATE metadata SET value = '2.24.0' WHERE key = 'schema_version';")
    mconn.execute(
        "INSERT OR REPLACE INTO metadata (key, value) VALUES ('embedding_schema_ver', ?);", (EMBEDDING_SCHEMA_VERSION,)
    )
    mconn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', '1');")
    mconn.execute(
        "INSERT INTO spec_embeddings (entity_id, content_sha256, model_id, embedding) VALUES (?, ?, ?, ?);",
        ("CMP-BACKEND-API", "abc123", "harrier", b"\x00\x01\x02\x03"),
    )
    mconn.commit()
    ensure_cache_schema(mconn)
    assert mconn.execute("SELECT value FROM metadata WHERE key = 'schema_version';").fetchone()[0] == "2.26.0"
    assert mconn.execute("SELECT COUNT(*) FROM spec_embeddings WHERE entity_id = 'CMP-BACKEND-API';").fetchone()[0] == 1
    assert mconn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone()[0] == "1"
    mconn.close()


def test_cochange_disabled_and_packed_refs(tmp_path: Path) -> None:
    """Verify disabled cochange clears persisted state and packed-refs resolves HEAD without loose ref files."""
    repo = tmp_path / "packed_repo"
    eidos_dir = _init_cochange_repo(repo)
    _git(repo, "pack-refs", "--all")
    loose_ref = repo / ".git" / "refs" / "heads" / "main"
    assert not loose_ref.exists()
    expected_sha = _git(repo, "rev-parse", "HEAD").stdout.strip().lower()
    assert read_git_head_sha(repo) == expected_sha

    conn = open_cache_connection(tmp_path / "packed.db")
    sync_git_cochange(conn, repo, eidos_dir=eidos_dir, enabled=True)
    conn.commit()
    assert get_git_cochange_status(conn)["status"] == "ok"
    assert is_cochange_dirty(conn, repo, enabled=False) is True
    res_dis = sync_git_cochange(conn, repo, eidos_dir=eidos_dir, enabled=False)
    conn.commit()
    assert res_dis["mode"] == "disabled"
    assert get_git_cochange_status(conn)["status"] == "disabled"
    assert get_git_cochange_status(conn)["stored_pairs"] == 0
    assert is_cochange_dirty(conn, repo, enabled=False) is False
    conn.close()


def test_cochange_context_budget_config_opt_out_and_honest_empty(tmp_path: Path, monkeypatch) -> None:
    """Verify INV-CONTEXT-COCHANGE-BUDGET-AND-BLAST-ISOLATION: Stage-0 headroom-only co_changed_files
    attachment across anchor/guardrails/deep, _state_signature accuracy, Honest Empty Slices, deleted-file
    filtering, --no-cochange / eidos.yaml context.cochange / EIDOS_COCHANGE_ENABLED opt-out & rebuild."""
    from eidos.core.index.context import get_context_slice
    from eidos.core.index.context.memories import _resolve_git_head_sha
    from eidos.core.index.context.models import ArchitecturalContextSlice
    from eidos.core.workspace.config import CochangeConfig, load_repo_config_with_sources

    # Base ArchitecturalContextSlice omits empty co_changed_files
    assert "co_changed_files" not in ArchitecturalContextSlice().to_dict()

    repo = tmp_path / "ctx_cochange_repo"
    eidos_dir = _init_cochange_repo(repo)
    # Also create an unowned file pair in Git history to verify Honest Empty Slice gating
    (repo / "scratch").mkdir(exist_ok=True)
    for i in range(6):
        (repo / "scratch" / "unowned_a.txt").write_text(f"a={i}\n", encoding="utf-8")
        (repo / "scratch" / "unowned_b.txt").write_text(f"b={i}\n", encoding="utf-8")
        _git(repo, "add", "scratch")
        _git(repo, "commit", "-m", f"unowned {i}", "--quiet")

    # Verify context_memories shares worktree/monorepo-safe HEAD resolution
    assert _resolve_git_head_sha(repo) == read_git_head_sha(repo)

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    idx.sync()

    # 1. Anchor tier has cap=0 (omits co_changed_files), guardrails & deep attach calibrated siblings
    sl_anchor = idx.get_tiered_context_slice(files=["src/backend/api.py"], tier="anchor", use_semantic=False)
    assert sl_anchor.co_changed_files == []
    assert "co_changed_files" not in sl_anchor.to_dict()

    sl_guard = idx.get_tiered_context_slice(files=["src/backend/api.py"], tier="guardrails", use_semantic=False)
    assert sl_guard.token_estimate <= 1000
    guard_dict = sl_guard.to_dict()
    assert "co_changed_files" in guard_dict
    # Single-file TieredContextSlice JSON projection is compact (omits redundant provenance & source_file)
    assert set(guard_dict["co_changed_files"][0].keys()) == {"file", "count", "confidence", "lift"}
    cc_files = [item["file"] for item in sl_guard.co_changed_files]
    assert "src/frontend/view.ts" in cc_files
    assert len(sl_guard.co_changed_files) <= 3
    assert "Historically Co-Changed Files" in sl_guard.to_markdown()

    # Multi-file and glob queries retain source_file disambiguator in TieredContextSlice JSON projection
    sl_multi = idx.get_tiered_context_slice(
        files=["src/backend/api.py", "src/frontend/view.ts"], tier="guardrails", use_semantic=False
    )
    assert sl_multi.co_changed_files
    assert "source_file" in sl_multi.to_dict()["co_changed_files"][0]

    sl_glob = idx.get_tiered_context_slice(files=["src/backend/*.py"], tier="guardrails", use_semantic=False)
    assert sl_glob.co_changed_files
    assert "source_file" in sl_glob.to_dict()["co_changed_files"][0]

    sl_deep = idx.get_tiered_context_slice(files=["src/backend/api.py"], tier="deep", use_semantic=False)
    assert sl_deep.token_estimate <= 2500
    assert len(sl_deep.co_changed_files) <= 5
    assert "src/frontend/view.ts" in [item["file"] for item in sl_deep.co_changed_files]

    # 2. Genuine tight-budget exhaustion: co_changed_files is shed to [] before displacing ANY component,
    # invariant, or anchored memory
    from eidos.core.index.context.models import TieredContextSlice

    sl_tight_no_cc = idx.get_tiered_context_slice(
        files=["src/backend/api.py"], tier="guardrails", use_semantic=False, include_cochange=False
    )
    assert sl_tight_no_cc.co_changed_files == []
    anchored_mem = {
        "id": "MEM-ANCHORED-GUARD",
        "category": "gotcha",
        "summary": "Always keep API and frontend view DTO schemas synchronized.",
        "guidance": "Check src/frontend/view.ts whenever src/backend/api.py payload changes.",
        "freshness": "fresh",
        "is_anchored": True,
    }
    base_slice = TieredContextSlice(
        tier="guardrails",
        query=dict(sl_tight_no_cc.query),
        components=list(sl_tight_no_cc.components),
        contracts=list(sl_tight_no_cc.contracts),
        capabilities=list(sl_tight_no_cc.capabilities),
        invariants=list(sl_tight_no_cc.invariants),
        policies=list(sl_tight_no_cc.policies),
        memories=[anchored_mem],
        matched_reasons=dict(sl_tight_no_cc.matched_reasons),
        provenance_tags=dict(sl_tight_no_cc.provenance_tags),
    )
    # Pick exact budget equal to the base slice's JSON token footprint (+2 tokens, strictly < 1 cochange entry)
    tight_budget = (
        max(
            base_slice._estimate_text_tokens(base_slice.to_markdown()),
            base_slice._estimate_text_tokens(base_slice.to_json()),
        )
        + 2
    )
    base_slice._enforce_token_budget(
        {c["id"] for c in sl_tight_no_cc.components},
        tier_budgets={"guardrails": tight_budget},
        cochanged_candidates=list(sl_guard.co_changed_files),
    )
    # Co-change hints must be genuinely shed (0 attached) with 0% displacement of components/invariants/memories
    assert base_slice.co_changed_files == []
    assert [c["id"] for c in base_slice.components] == [c["id"] for c in sl_tight_no_cc.components]
    assert [i["id"] for i in base_slice.invariants] == [i["id"] for i in sl_tight_no_cc.invariants]
    assert [m["id"] for m in base_slice.memories] == ["MEM-ANCHORED-GUARD"]

    # Convenience wrapper get_context_slice forwards include_cochange
    sl_wrap = get_context_slice(
        files=["src/backend/api.py"], eidos_dir=eidos_dir, repo_root=repo, tier="guardrails", include_cochange=False
    )
    assert sl_wrap.co_changed_files == []

    # 3. Honest Empty Slice on unowned file with Git co-change history
    sl_unowned = idx.get_tiered_context_slice(files=["scratch/unowned_a.txt"], tier="guardrails", use_semantic=False)
    assert sl_unowned.components == []
    assert sl_unowned.co_changed_files == []
    assert "co_changed_files" not in sl_unowned.to_dict()

    # 4. Deleted sibling file is excluded immediately from co_changed_files
    (repo / "docs" / "guide.md").unlink()
    sl_del = idx.get_tiered_context_slice(files=["src/backend/api.py"], tier="guardrails", use_semantic=False)
    assert "docs/guide.md" not in [item["file"] for item in sl_del.co_changed_files]
    _git(repo, "checkout", "--", "docs/guide.md")

    # 5. CLI --cochange / --no-cochange flag & EIDOS_COCHANGE_ENABLED env precedence
    runner = CliRunner()
    res_on = runner.invoke(app, ["context", "-f", "src/backend/api.py", "--path", str(eidos_dir), "--json"])
    assert res_on.exit_code == 0, res_on.output
    assert "co_changed_files" in json.loads(res_on.output)

    res_off = runner.invoke(
        app, ["context", "-f", "src/backend/api.py", "--path", str(eidos_dir), "--no-cochange", "--json"]
    )
    assert res_off.exit_code == 0, res_off.output
    assert "co_changed_files" not in json.loads(res_off.output)

    # 6. eidos/eidos.yaml context.cochange.enabled: false triggers clean-HEAD dirty check & clears edges
    cfg_path = eidos_dir / "eidos.yaml"
    cfg_path.write_text(
        "version: 1\ncontext:\n  cochange:\n    enabled: false\n    window_commits: 250\n"
        "    max_files_per_commit: 25\n    half_life_days: 60\n",
        encoding="utf-8",
    )
    loaded_cfg, _, sources = load_repo_config_with_sources(eidos_dir=eidos_dir, repo_root=repo)
    assert loaded_cfg.context.cochange == CochangeConfig(
        enabled=False, window_commits=250, max_files_per_commit=25, half_life_days=60
    )
    assert sources["context.cochange.enabled"] == "file"
    assert sources["context.cochange.window_commits"] == "file"
    assert sources["context.cochange.max_files_per_commit"] == "file"
    assert sources["context.cochange.half_life_days"] == "file"

    dirty_cfg, _, _ = idx.is_dirty()
    assert dirty_cfg is True
    idx.sync()
    assert idx.get_index_status()["cochange"]["status"] == "disabled"
    assert idx.get_index_status()["cochange"]["projected_edges"] == 0

    # EIDOS_COCHANGE_ENABLED=true overrides eidos.yaml false with 'env' source attribution
    monkeypatch.setenv("EIDOS_COCHANGE_ENABLED", "true")
    env_cfg, _, env_sources = load_repo_config_with_sources(eidos_dir=eidos_dir, repo_root=repo)
    assert env_cfg.context.cochange.enabled is True
    assert env_sources["context.cochange.enabled"] == "env"
    idx.sync()
    assert idx.get_index_status()["cochange"]["status"] == "ok"
    assert idx.get_index_status()["cochange"]["projected_edges"] >= 2


def test_cochange_edge_cases_detached_head_dedup_decay_and_status_modes(tmp_path: Path) -> None:
    """Cover detached HEAD, static code_couplings dedup, ws_exclude, nested subproject exclusion,
    bulk-commit cap, incremental timestamp decay, and non-ok status CLI rendering."""
    import os

    repo = tmp_path / "edge_repo"
    eidos_dir = _init_cochange_repo(repo)
    # Create a nested subproject inside repo so nested_prefixes exclusion branch executes on root sync
    nested_sub = repo / "packages" / "nested_svc"
    nested_sub.mkdir(parents=True)
    init_repository(nested_sub, title="Nested Svc")
    (nested_sub / "src").mkdir(parents=True)
    (nested_sub / "src" / "inner.py").write_text("X = 1\n", encoding="utf-8")
    # Also create ignored lockfile, binary extension, and bulk >max_files commit
    (repo / "uv.lock").write_text("lock\n", encoding="utf-8")
    (repo / "logo.png").write_bytes(b"\x89PNG")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "nested and ignored files", "--quiet")

    # Bulk commit exceeding max_files_per_commit=5 when synced with small cap
    bulk_dir = repo / "src" / "bulk"
    bulk_dir.mkdir(parents=True)
    for j in range(8):
        (bulk_dir / f"b{j}.py").write_text(f"B={j}\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "bulk commit", "--quiet")

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    idx.sync()
    conn = idx._get_connection()

    # Clean HEAD skip with reproject_edges=False vs True
    skip_no_reproj = sync_git_cochange(conn, repo, eidos_dir=eidos_dir, reproject_edges=False)
    assert skip_no_reproj["mode"] == "clean_head_skip"
    skip_reproj = sync_git_cochange(conn, repo, eidos_dir=eidos_dir, reproject_edges=True)
    assert skip_reproj["mode"] == "clean_head_skip"
    assert skip_reproj["projected_edges"] >= 2

    # First verify small max_files_per_commit=5 excludes the 8-file bulk commit, then test true incremental
    # exponential decay with a matching config signature and a future committer timestamp
    cap_res = sync_git_cochange(conn, repo, eidos_dir=eidos_dir, max_files_per_commit=5, ws_exclude=("src/bulk/**",))
    conn.commit()
    assert cap_res["mode"] == "full_rebuild"
    untouched_before = float(
        conn.execute("SELECT weighted_commits FROM git_file_commits WHERE file_path = 'docs/guide.md';").fetchone()[0]
    )

    future_env = {**os.environ, "GIT_COMMITTER_DATE": "2030-01-15T00:00:00Z", "GIT_AUTHOR_DATE": "2030-01-15T00:00:00Z"}
    (repo / "src" / "backend" / "api.py").write_text("def future_api():\n    return 1\n", encoding="utf-8")
    (repo / "src" / "frontend" / "view.ts").write_text("export const futureView = 1;\n", encoding="utf-8")
    subprocess.run(["git", "add", "src/backend/api.py", "src/frontend/view.ts"], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@eidos.dev", "commit", "-m", "future decay", "--quiet"],
        cwd=repo,
        env=future_env,
        check=True,
    )
    inc_res = sync_git_cochange(conn, repo, eidos_dir=eidos_dir, max_files_per_commit=5, ws_exclude=("src/bulk/**",))
    conn.commit()
    assert inc_res["mode"] == "incremental"
    untouched_after = float(
        conn.execute("SELECT weighted_commits FROM git_file_commits WHERE file_path = 'docs/guide.md';").fetchone()[0]
    )
    assert untouched_after < untouched_before

    # Static code_couplings deduplication & ws_exclude & limit<=0 & empty inputs in query_cochanged_files
    assert query_cochanged_files(conn, ["src/backend/api.py"], limit=0) == []
    assert query_cochanged_files(conn, [], limit=5) == []
    assert query_cochanged_files(conn, ["src/does/not/exist.py"], repo_root=repo, limit=5) == []
    assert "src/frontend/view.ts" not in [
        h["file"]
        for h in query_cochanged_files(
            conn, ["src/backend/api.py"], repo_root=repo, limit=5, ws_exclude=("src/frontend/**",)
        )
    ]
    # Insert a static code_coupling between api.py and view.ts -> must be deduplicated out
    conn.execute(
        "INSERT INTO code_couplings (source_entity_id, target_entity_id, source_cnt_id, target_cnt_id, provenance, src_file, line_start, target_ref) "
        "VALUES ('CMP-BACKEND-API', 'CMP-FRONTEND-VIEW', 'CNT-BACKEND', 'CNT-FRONTEND', 'ast_import', 'src/backend/api.py', 1, 'src/frontend/view.ts');"
    )
    conn.commit()
    deduped = [h["file"] for h in query_cochanged_files(conn, ["src/backend/api.py"], repo_root=repo, limit=5)]
    assert "src/frontend/view.ts" not in deduped

    # Detached HEAD resolves directly from .git/HEAD 40-hex SHA
    cur_sha = _git(repo, "rev-parse", "HEAD").stdout.strip().lower()
    _git(repo, "checkout", "--detach", "HEAD", "--quiet")
    assert read_git_head_sha(repo) == cur_sha
    _git(repo, "checkout", "main", "--quiet")

    # Fresh DB status returns 'not_synced' and project_component_cochange_edges returns 0
    fresh_conn = open_cache_connection(tmp_path / "fresh.db")
    assert get_git_cochange_status(fresh_conn)["status"] == "not_synced"
    assert project_component_cochange_edges(fresh_conn) == 0
    assert query_cochanged_files(fresh_conn, ["src/backend/api.py"], limit=5) == []
    fresh_conn.close()

    # Rich CLI status renders disabled, shallow_or_young, and non_git branches cleanly
    runner = CliRunner()
    (eidos_dir / "eidos.yaml").write_text("version: 1\ncontext:\n  cochange:\n    enabled: false\n", encoding="utf-8")
    idx.sync()
    res_dis_rich = runner.invoke(app, ["index", "status", "--path", str(eidos_dir)])
    assert res_dis_rich.exit_code == 0 and "DISABLED" in res_dis_rich.output

    ng_repo = tmp_path / "ng_cli_repo"
    ng_repo.mkdir()
    init_repository(ng_repo, title="NonGit CLI")
    ng_idx = ArchitecturalIndex(repo_root=ng_repo, eidos_dir=ng_repo / "eidos")
    ng_idx.sync()
    res_ng_rich = runner.invoke(app, ["index", "status", "--path", str(ng_repo / "eidos")])
    assert res_ng_rich.exit_code == 0 and "UNAVAILABLE" in res_ng_rich.output

    young_repo = tmp_path / "young_cli_repo"
    young_repo.mkdir()
    _git(young_repo, "init", "-b", "main")
    init_repository(young_repo, title="Young CLI")
    _git(young_repo, "add", ".")
    _git(young_repo, "commit", "-m", "init", "--quiet")
    y_idx = ArchitecturalIndex(repo_root=young_repo, eidos_dir=young_repo / "eidos")
    y_idx.sync()
    res_y_rich = runner.invoke(app, ["index", "status", "--path", str(young_repo / "eidos")])
    assert res_y_rich.exit_code == 0 and "SKIPPED" in res_y_rich.output


def test_cochange_defensive_fallbacks_and_parser(tmp_path: Path) -> None:
    """Cover malformed .git/HEAD fallback, parser edge cases, and corrupt/empty SQLite state resilience."""
    from eidos.core.index.sync.cochange import _parse_git_log_name_only, _resolve_git_dirs

    # Malformed .git file (missing gitdir:)
    bad_git = tmp_path / "bad_git"
    bad_git.mkdir()
    (bad_git / ".git").write_text("not-a-gitdir\n", encoding="utf-8")
    assert _resolve_git_dirs(bad_git) is None
    assert read_git_head_sha(bad_git) is None
    (bad_git / ".git").write_text("gitdir:\n", encoding="utf-8")
    assert _resolve_git_dirs(bad_git) is None

    # Ref missing from loose/packed triggers git rev-parse subprocess fallback (returns None for bogus ref)
    fb_repo = tmp_path / "fb_repo"
    fb_repo.mkdir()
    _git(fb_repo, "init", "-b", "main")
    (fb_repo / "a.py").write_text("A = 1\n", encoding="utf-8")
    _git(fb_repo, "add", ".")
    _git(fb_repo, "commit", "-m", "init", "--quiet")
    # Point HEAD at a ref that doesn't exist -> triggers rev-parse fallback returning None cleanly
    head_path = fb_repo / ".git" / "HEAD"
    orig_head = head_path.read_text(encoding="utf-8")
    head_path.write_text("ref: refs/heads/nonexistent\n", encoding="utf-8")
    assert read_git_head_sha(fb_repo) is None
    head_path.write_text(orig_head, encoding="utf-8")

    # Parser handles strict 40-hex COMMIT headers, literal 'COMMIT ...' filenames, blank lines, and subproject prefix
    parsed = _parse_git_log_name_only(
        "\nCOMMIT "
        + "a" * 40
        + " 1700000000\npkg/a.py\npkg/COMMIT notes.txt\nCOMMIT deadbeef\nCOMMIT "
        + "b" * 40
        + " notanint\nother/b.py\n",
        subproject_prefix="pkg",
    )
    assert parsed == [("a" * 40, 1700000000, ["a.py", "COMMIT notes.txt"])]

    # Empty in-memory DB without tables exercises sqlite3.Error fallbacks cleanly
    bare = sqlite3.connect(":memory:")
    assert get_git_cochange_status(bare)["status"] == "not_synced"
    bare.close()

    # Corrupted numeric state values degrade to 0 cleanly
    conn = open_cache_connection(tmp_path / "corrupt_state.db")
    conn.executemany(
        "INSERT OR REPLACE INTO git_cochange_state (key, value) VALUES (?, ?);",
        [("status", "ok"), ("total_weighted_commits", "not-a-float"), ("commits_ingested", "bad-int")],
    )
    conn.commit()
    assert project_component_cochange_edges(conn) == 0
    assert query_cochanged_files(conn, ["a.py"], limit=5) == []
    assert get_git_cochange_status(conn)["commits_ingested"] == 0

    conn.execute("INSERT OR REPLACE INTO git_cochange_state (key, value) VALUES ('total_weighted_commits', '10.0');")
    conn.commit()
    assert project_component_cochange_edges(conn) == 0
    conn.execute(
        "INSERT INTO git_file_commits (file_path, commit_count, weighted_commits, last_commit_ts) VALUES ('a.py', 5, 5.0, 1);"
    )
    conn.commit()
    assert project_component_cochange_edges(conn) == 0
    assert query_cochanged_files(conn, ["a.py"], limit=5) == []
    conn.close()


def test_cochange_audit_hardening_git_error_chunking_overflow_and_timestamps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cover git_error persistence (no infinite dirty loop), >400-file SQL IN chunking,
    incremental window-overflow full rebuild, and non-monotonic committer timestamps."""
    import os

    from eidos.core.index.sync import cochange as cc_mod

    repo = tmp_path / "hardening_repo"
    eidos_dir = _init_cochange_repo(repo)
    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    idx.sync()
    conn = idx._get_connection()

    # 1. >400-file SQLite IN (...) chunking + './' empty-after-normalize input filtering
    wide_inputs = ["./", "", "src/backend/api.py", *(f"pad/file_{i}.py" for i in range(450))]
    chunked_hits = query_cochanged_files(conn, wide_inputs, repo_root=repo, limit=5)
    assert "src/frontend/view.ts" in [h["file"] for h in chunked_hits]

    # 2. Non-monotonic committer timestamps + incremental window_commits overflow -> full_rebuild
    # Sync with tiny window_commits=6 first, then add 7 commits with an older timestamp on the last commit
    sync_git_cochange(conn, repo, eidos_dir=eidos_dir, window_commits=6, force=True)
    conn.commit()
    for i in range(7):
        ts_str = "2031-06-01T00:00:00Z" if i < 6 else "2029-01-01T00:00:00Z"
        env = {**os.environ, "GIT_COMMITTER_DATE": ts_str, "GIT_AUTHOR_DATE": ts_str}
        (repo / "src" / "backend" / "api.py").write_text(f"def v_{i}(): return {i}\n", encoding="utf-8")
        (repo / "src" / "frontend" / "view.ts").write_text(f"export const v_{i} = {i};\n", encoding="utf-8")
        subprocess.run(["git", "add", "src/backend/api.py", "src/frontend/view.ts"], cwd=repo, check=True)
        subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@eidos.dev", "commit", "-m", f"ov {i}", "--quiet"],
            cwd=repo,
            env=env,
            check=True,
        )
    ov_res = sync_git_cochange(conn, repo, eidos_dir=eidos_dir, window_commits=6)
    conn.commit()
    assert ov_res["mode"] == "full_rebuild"
    # Anchor timestamp must be the max (2031-06-01), NOT the last commit's older 2029 timestamp
    anchor_ts = int(conn.execute("SELECT value FROM git_cochange_state WHERE key = 'anchor_ts';").fetchone()[0])
    assert anchor_ts >= 1938000000

    # 3. git_error (incremental and force) persists last_head_sha + status='git_error' (no infinite dirty loop)
    real_run = subprocess.run

    def _failing_git_log(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
        if "log" in cmd:
            return subprocess.CompletedProcess(cmd, returncode=128, stdout="", stderr="fatal: bad object")
        return real_run(cmd, *args, **kwargs)

    # First test incremental git_error (advance HEAD by 1 commit with force=False)
    (repo / "src" / "backend" / "api.py").write_text("def inc_err(): return 99\n", encoding="utf-8")
    _git(repo, "add", "src/backend/api.py")
    _git(repo, "commit", "-m", "inc err commit", "--quiet")
    monkeypatch.setattr(cc_mod.subprocess, "run", _failing_git_log)
    inc_err_res = sync_git_cochange(conn, repo, eidos_dir=eidos_dir, window_commits=6, force=False)
    conn.commit()
    assert inc_err_res["mode"] == "git_error"
    assert get_git_cochange_status(conn)["status"] == "git_error"
    assert is_cochange_dirty(conn, repo, window_commits=6) is False
    assert query_cochanged_files(conn, ["src/backend/api.py"], repo_root=repo, limit=5) == []

    # Now test force=True git_error clears stale tables/edges cleanly
    err_res = sync_git_cochange(conn, repo, eidos_dir=eidos_dir, force=True)
    conn.commit()
    assert err_res["mode"] == "git_error"
    assert get_git_cochange_status(conn)["status"] == "git_error"
    assert is_cochange_dirty(conn, repo) is False
    # Stale edges were cleared on force git_error
    assert get_git_cochange_status(conn)["projected_edges"] == 0

    # 4. Workspace exclude edit in eidos.yaml forces co-change rebuild and drops excluded component edges
    monkeypatch.setattr(cc_mod.subprocess, "run", real_run)
    excl_repo = tmp_path / "ws_excl_repo"
    excl_eidos = _init_cochange_repo(excl_repo)
    excl_idx = ArchitecturalIndex(repo_root=excl_repo, eidos_dir=excl_eidos)
    excl_idx.sync()
    assert excl_idx.get_index_status()["cochange"]["projected_edges"] >= 2
    (excl_eidos / "eidos.yaml").write_text(
        "version: 1\nworkspace:\n  exclude:\n    - 'src/frontend/**'\n    - 'docs/**'\n",
        encoding="utf-8",
    )
    excl_idx.sync()
    assert excl_idx.get_index_status()["cochange"]["projected_edges"] == 0
