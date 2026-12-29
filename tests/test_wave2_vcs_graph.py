"""Wave 2 Group E regression, Mini-Refactor #3/#4b, and guardrail tests (VCS-1..3, 5..12)."""

from __future__ import annotations

import ast
import contextlib
import re
import sqlite3
import subprocess
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import orjson
import pytest

from eidos.core.index.context.models import TieredContextSlice
from eidos.core.index.context.render import TIER_TOKEN_BUDGETS, project_source_path
from eidos.core.index.graph import graph_index as _graph_index_mod
from eidos.core.index.graph.fts_query import execute_fts_query, find_references_in_db
from eidos.core.index.graph.graph_index import get_architectural_index
from eidos.core.index.graph.storage import INACTIVE_ENTITY_STATUSES, ensure_cache_schema
from eidos.core.index.graph.traversal_impact import compute_delta_impact_in_db, execute_k_hop_traversal
from eidos.core.index.semantic import pack_embedding_f32, query_semantic_embeddings
from eidos.core.spec.boundary_validator import evaluate_import_boundaries, validate_import_boundary_declarations
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.config import DriftConfig, EidosConfig
from eidos.vcs.consumers import find_untouched_consumers
from eidos.vcs.consumers_barrels import _is_wildcard_barrel, _resolve_barrel_propagated_symbols
from eidos.vcs.consumers_symbols import _FileChangeSummary
from eidos.vcs.diff import classify_changed_files
from eidos.vcs.drift import detect_drift
from eidos.vcs.invariants import get_living_specs_catalog, recommend_invariants_for_unbound_tests
from eidos.vcs.structural import (
    _collect_1hop_spec_targets,
    _collect_design_subgraph,
    _expand_wildcard_reexports,
    _filter_sibling_relocated_symbols,
    _has_effective_structural_diff,
    _resolve_bound_design_ids,
    _SymbolMapCache,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _close_tmp_index_instances(tmp_path: Path) -> Iterator[None]:
    """Close and evict any cached ArchitecturalIndex handles opened under tmp_path (Windows cleanup hygiene)."""
    yield
    res_tmp = tmp_path.resolve()
    to_close: list[object] = []
    with _graph_index_mod._INDEX_LOCK:
        for key in list(_graph_index_mod._INDEX_INSTANCES):
            inst = _graph_index_mod._INDEX_INSTANCES.get(key)
            if inst is None:
                continue
            inst_root = getattr(inst, "eidos_dir", None) or getattr(inst, "db_path", None)
            with contextlib.suppress(OSError, ValueError):
                if inst_root is not None and Path(inst_root).resolve().is_relative_to(res_tmp):
                    _graph_index_mod._INDEX_INSTANCES.pop(key, None)
                    if _graph_index_mod._INDEX_INSTANCE is inst:
                        _graph_index_mod._INDEX_INSTANCE = None
                    to_close.append(inst)
    for inst in to_close:
        inst.close()  # type: ignore[attr-defined]


def _git(cwd: Path, *args: str) -> None:
    res = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
    assert res.returncode == 0, f"git {args} failed: {res.stderr}"


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "wave2@eidos.dev")
    _git(repo, "config", "user.name", "Wave2 Tester")


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _commit_all(repo: Path, msg: str = "init") -> None:
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", msg)


# ---------------------------------------------------------------------------
# VCS-1: Active-entity contract/consumer/provider enforcement in boundary_validator.py
# ---------------------------------------------------------------------------


def test_vcs1_retired_and_inactive_entities_never_authorize_boundaries(tmp_path: Path) -> None:
    """VCS-1: retired/deprecated/archived/superseded/rejected CTR-* or CMP-* must never bypass enforce_declared_containers."""
    repo = tmp_path / "vcs1_repo"
    _init_git_repo(repo)
    eidos = repo / "eidos"

    _write(
        eidos / "system.md",
        "---\ntype: product/system\nid: SYS-VCS1\ntitle: VCS1 System\nstatus: active\n---\n# Sys\n",
    )
    _write(
        eidos / "personas" / "dev.md",
        "---\ntype: product/persona\nid: PER-DEV\ntitle: Dev\nstatus: active\nrole_type: human_engineer\n---\n# Dev\n",
    )
    _write(
        eidos / "architecture" / "system-architecture.md",
        "---\ntype: tech/architecture\nid: ARCH-SYS\ntitle: Arch\nstatus: active\n"
        "c4_context:\n  actors: [PER-DEV]\n  external_systems: []\n"
        "import_boundaries:\n  enforce_declared_containers: true\n---\n# Arch\n",
    )
    ctr_path = _write(
        eidos / "architecture" / "contracts" / "legacy.md",
        "---\ntype: tech/contract\nid: CTR-LEGACY\ntitle: Legacy Contract\nstatus: retired\n"
        "protocol: internal_api\ncontainer: CNT-B\n---\n# Legacy\n",
    )
    _write(
        eidos / "architecture" / "containers" / "a.md",
        "---\ntype: tech/container\nid: CNT-A\ntitle: Container A\nstatus: active\ncontainer_type: library\n"
        "runtime: Python 3.12\nsource_path: src/a\ncontracts:\n  provides: []\n  consumes: [CTR-LEGACY]\n---\n"
        "# Container A\n\n## Public Surface\n* `call_secret`\n",
    )
    _write(
        eidos / "architecture" / "containers" / "b.md",
        "---\ntype: tech/container\nid: CNT-B\ntitle: Container B\nstatus: active\ncontainer_type: library\n"
        "runtime: Python 3.12\nsource_path: src/b\ncontracts:\n  provides: [CTR-LEGACY]\n  consumes: []\n---\n"
        "# Container B\n\n## Public Surface\n* `secret_fn`\n",
    )
    _write(repo / "src" / "b" / "secret.py", "def secret_fn() -> int:\n    return 42\n")
    _write(
        repo / "src" / "a" / "caller.py",
        "from src.b.secret import secret_fn\n\ndef call_secret() -> int:\n    return secret_fn()\n",
    )

    for inactive_status in ("retired", "deprecated", "archived", "superseded", "rejected"):
        ctr_path.write_text(
            f"---\ntype: tech/contract\nid: CTR-LEGACY\ntitle: Legacy Contract\nstatus: {inactive_status}\n"
            "protocol: internal_api\ncontainer: CNT-B\n---\n# Legacy\n",
            encoding="utf-8",
        )
        val_rep = SpecValidator().validate_directory(eidos)
        violations, _ = evaluate_import_boundaries(eidos, repo_root=repo, documents=val_rep.documents)
        assert any(
            v["source"] == "CNT-A" and v["target"] == "CNT-B" and v["rule"] == "ARCH-SYS.enforce_declared_containers"
            for v in violations
        ), f"Expected boundary violation for status={inactive_status!r}, got {violations}"

    # Retired/archived consumer CMP-* pointing to an ACTIVE contract must also fail to authorize CNT-A -> CNT-B
    ctr_path.write_text(
        "---\ntype: tech/contract\nid: CTR-LEGACY\ntitle: Active Contract\nstatus: active\n"
        "protocol: internal_api\ncontainer: CNT-B\n---\n# Active\n",
        encoding="utf-8",
    )
    _write(
        eidos / "architecture" / "containers" / "a.md",
        "---\ntype: tech/container\nid: CNT-A\ntitle: Container A\nstatus: active\ncontainer_type: library\n"
        "runtime: Python 3.12\nsource_path: src/a\n---\n# Container A\n\n## Public Surface\n* `call_secret`\n",
    )
    _write(
        eidos / "architecture" / "components" / "a-retired.md",
        "---\ntype: tech/component\nid: CMP-A-OLD\ntitle: Retired A Consumer\ncontainer: CNT-A\n"
        "status: archived\nsource_path: src/a/caller.py\ncontracts:\n  provides: []\n  consumes: [CTR-LEGACY]\n---\n"
        "# Retired\n",
    )
    val_rep_cmp = SpecValidator().validate_directory(eidos)
    violations_cmp, _ = evaluate_import_boundaries(eidos, repo_root=repo, documents=val_rep_cmp.documents)
    assert any(v["source"] == "CNT-A" and v["target"] == "CNT-B" for v in violations_cmp)

    # Control: active contract + active container consumer authorizes the cross-container import
    (eidos / "architecture" / "components" / "a-retired.md").unlink()
    _write(
        eidos / "architecture" / "containers" / "a.md",
        "---\ntype: tech/container\nid: CNT-A\ntitle: Container A\nstatus: active\ncontainer_type: library\n"
        "runtime: Python 3.12\nsource_path: src/a\ncontracts:\n  provides: []\n  consumes: [CTR-LEGACY]\n---\n"
        "# Container A\n\n## Public Surface\n* `call_secret`\n",
    )
    val_rep_ok = SpecValidator().validate_directory(eidos)
    violations_ok, _ = evaluate_import_boundaries(eidos, repo_root=repo, documents=val_rep_ok.documents)
    assert violations_ok == []

    # validate_import_boundary_declarations ignores archived/superseded/rejected container tiers
    _write(
        eidos / "architecture" / "containers" / "arch-tier.md",
        "---\ntype: tech/container\nid: CNT-ARCHIVED\ntitle: Archived\nstatus: archived\ncontainer_type: library\n"
        "runtime: Python 3.12\nsource_path: src/b\ntier: phantom_tier\n---\n# Archived\n",
    )
    _write(
        eidos / "architecture" / "system-architecture.md",
        "---\ntype: tech/architecture\nid: ARCH-SYS\ntitle: Arch\nstatus: active\n"
        "c4_context:\n  actors: [PER-DEV]\n  external_systems: []\n"
        "import_boundaries:\n  tier_rules:\n    phantom_tier:\n      deny: [core]\n---\n# Arch\n",
    )
    rep_decl = SpecValidator().validate_directory(eidos)
    validate_import_boundary_declarations(rep_decl, eidos, lambda p, **_: str(p))
    assert any("unresolved tier 'phantom_tier'" in err for errs in rep_decl.schema_errors.values() for err in errs)


# ---------------------------------------------------------------------------
# VCS-2: Active-only k-hop traversal & drift in both directions
# ---------------------------------------------------------------------------


def test_vcs2_active_k_hop_and_drift_both_directions(tmp_path: Path) -> None:
    """VCS-2: retired CTR-* cannot suppress drift, and retired CLT-*/DS-* cannot trigger false design drift."""
    repo = tmp_path / "vcs2_repo"
    _init_git_repo(repo)
    eidos = repo / "eidos"

    _write(
        eidos / "system.md",
        "---\ntype: product/system\nid: SYS-UI\ntitle: UI System\nstatus: active\narchetypes: [web_app]\n---\n# UI System\n",
    )
    _write(
        eidos / "architecture" / "contracts" / "retired-ctr.md",
        "---\ntype: tech/contract\nid: CTR-RETIRED\ntitle: Retired Contract\nstatus: retired\n"
        "protocol: rest_http\ncontainer: CNT-WEB\n---\n# Retired Contract\n",
    )
    _write(
        eidos / "architecture" / "containers" / "web.md",
        "---\ntype: tech/container\nid: CNT-WEB\ntitle: Web App\nstatus: active\ncontainer_type: web_app\n"
        "runtime: React 19\nsource_path: src\n---\n# Web\n\n## Public Surface\n* `ButtonProps`, `Button`\n",
    )
    cmp_ui = _write(
        eidos / "architecture" / "components" / "ui.md",
        "---\ntype: tech/component\nid: CMP-UI\ntitle: UI Components\ncontainer: CNT-WEB\nstatus: active\n"
        "source_path: src/Button.tsx\n---\n"
        "# UI Components\n\n## Public Surface\n* `ButtonProps`, `Button`\n",
    )
    _write(eidos / "design" / "systems" / "tokens.json", '{"color": {"primary": {"$value": "#000"}}}\n')
    _write(
        eidos / "design" / "systems" / "ds-old.md",
        "---\ntype: design/system\nid: DS-OLD\ntitle: Retired Design System\nstatus: retired\n"
        "tokens:\n  spec_format: w3c_dtcg\n  manifest: tokens.json\n---\n# DS Old\n",
    )
    _write(
        eidos / "design" / "clients" / "clt-old.md",
        "---\ntype: design/client\nid: CLT-OLD\ntitle: Retired Web Client\nstatus: retired\n"
        "platform: web\ncontainer: CNT-WEB\ndesign_system: DS-OLD\n---\n# CLT Old\n",
    )
    btn_file = _write(
        repo / "src" / "Button.tsx",
        "export interface ButtonProps {\n  label: string;\n}\n\n"
        "export function Button(props: ButtonProps) {\n  return <button>{props.label}</button>;\n}\n",
    )
    _commit_all(repo, "initial ui")

    idx = get_architectural_index(repo_root=repo, eidos_dir=eidos)
    idx.sync(force=True)
    conn = idx._get_connection()

    # execute_k_hop_traversal defaults to active_only=True (excludes retired CTR-RETIRED, CLT-OLD, DS-OLD)
    active_ids = {n["id"] for n in execute_k_hop_traversal(conn, "CMP-UI", max_depth=2)}
    assert "CTR-RETIRED" not in active_ids
    assert "CLT-OLD" not in active_ids
    assert "DS-OLD" not in active_ids
    # Explicit active_only=False opt-in includes retired neighbors
    all_ids = {n["id"] for n in execute_k_hop_traversal(conn, "CMP-UI", max_depth=2, active_only=False)}
    assert {"CTR-RETIRED", "CLT-OLD"} <= all_ids

    # Direction (a): breaking src/Button.tsx + editing ONLY retired CTR-RETIRED MUST detect drift!
    btn_file.write_text(
        "export interface ButtonProps {\n  label: string;\n  disabled?: boolean;\n}\n\n"
        "export function Button(props: ButtonProps) {\n  return <button disabled={props.disabled}>{props.label}</button>;\n}\n",
        encoding="utf-8",
    )
    (eidos / "architecture" / "contracts" / "retired-ctr.md").write_text(
        "---\ntype: tech/contract\nid: CTR-RETIRED\ntitle: Retired Contract\nstatus: retired\n"
        "protocol: rest_http\ncontainer: CNT-WEB\n---\n# Retired Contract\n\nUpdated notes for ButtonProps.\n",
        encoding="utf-8",
    )
    res_a = detect_drift(repo, eidos_dir=eidos, uncommitted=True)
    assert res_a.drift_detected is True
    assert res_a.is_clean is False

    # Direction (b): updating active CMP-UI MUST pass cleanly without demanding retired CLT-OLD / DS-OLD updates!
    _git(repo, "checkout", "--", "eidos/architecture/contracts/retired-ctr.md")
    cmp_ui.write_text(
        "---\ntype: tech/component\nid: CMP-UI\ntitle: UI Components\ncontainer: CNT-WEB\nstatus: active\n"
        "source_path: src/Button.tsx\n---\n"
        "# UI Components\n\nSupports optional `disabled` flag on `ButtonProps`.\n\n"
        "## Public Surface\n* `ButtonProps`, `Button`\n",
        encoding="utf-8",
    )
    res_b = detect_drift(repo, eidos_dir=eidos, uncommitted=True)
    assert res_b.drift_detected is False, res_b.remediation_suggestions
    assert res_b.is_clean is True, res_b.validation_report
    assert res_b.remediation_suggestions == []

    # Direct unit defense-in-depth on _collect_1hop_spec_targets, _resolve_bound_design_ids, _collect_design_subgraph
    fake_idx = SimpleNamespace(
        resolve_symbol_or_path=lambda _cf: [
            {"type": "tech/component", "entity_id": "CMP-RET", "file_path": "eidos/ret.md", "status": "retired"},
            {"type": "design/client", "entity_id": "CLT-RET", "file_path": "eidos/clt.md", "status": "retired"},
        ],
        get_k_hop_neighborhood=lambda oid, **_: [
            {"id": oid, "type": "tech/component", "status": "active", "data": {"container": "CNT-OLD"}},
            {"id": "CNT-OLD", "type": "tech/container", "status": "retired", "file_path": "eidos/cnt-old.md"},
            {"id": "CTR-RET", "type": "tech/contract", "status": "retired", "file_path": "eidos/ctr-ret.md"},
            {"id": "CLT-RET", "type": "design/client", "status": "retired", "file_path": "eidos/clt-ret.md"},
        ],
    )
    a_paths, a_ids = _collect_1hop_spec_targets(fake_idx, "src/Button.tsx", "CMP-UI", "eidos/ui.md")
    assert "ctr-ret" not in a_ids and "eidos/ctr-ret.md" not in a_paths
    assert _resolve_bound_design_ids(fake_idx, "src/Button.tsx", {"CMP-UI"}) == set()
    d_paths, d_ids = _collect_design_subgraph(
        [{"id": "DS-OLD", "type": "design/system", "status": "retired", "file_path": "eidos/ds-old.md"}],
        {"DS-OLD"},
    )
    assert d_paths == set() and d_ids == set()


# ---------------------------------------------------------------------------
# VCS-3: active_entities / active_invariants view parity & corrupt JSON resilience
# ---------------------------------------------------------------------------


def test_vcs3_fts_and_semantic_active_views_and_corrupt_json_resilience() -> None:
    """VCS-3: active_only FTS & semantic queries match active_invariants view and survive broken data_json."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        ensure_cache_schema(conn)
        inv_old = "INV-OLD-001"  # eidos:fixture
        inv_live = "INV-LIVE-001"  # eidos:fixture
        entities = [
            ("CMP-LIVE", "tech/component", "Live Billing Engine", "active", "DOM-BILL", "eidos/live.md", "{}"),
            ("CMP-OLD", "tech/component", "Old Billing Engine", " retired ", "DOM-BILL", "eidos/old.md", "{}"),
            (
                inv_old,
                "invariant",
                "Billing invoice checksum rule",
                "active",
                "DOM-BILL",
                "eidos/old.md",
                "{}",  # missing $.source_id, linked only via file_path to retired CMP-OLD
            ),
            (
                inv_live,
                "invariant",
                "Live billing checksum rule",
                "active",
                "DOM-BILL",
                "eidos/live.md",
                "{broken",  # corrupt JSON on an active invariant
            ),
        ]
        conn.executemany(
            "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) VALUES (?, ?, ?, ?, ?, ?, ?);",
            entities,
        )
        for eid, _t, title, _st, _dom, _fp, _dj in entities:
            conn.execute(
                "INSERT INTO specs_fts (entity_id, title, jtbd_or_rule, body_text, keywords, symbols) VALUES (?, ?, ?, ?, ?, ?);",
                (eid, title, title, "billing invoice checksum", eid, ""),
            )
            conn.execute(
                "INSERT INTO spec_embeddings (entity_id, content_sha256, model_id, embedding) VALUES (?, ?, ?, ?);",
                (eid, f"sha-{eid}", "test-model", pack_embedding_f32([1.0, 0.0, 0.0, 0.0])),
            )
        conn.commit()

        q_vec = pack_embedding_f32([1.0, 0.0, 0.0, 0.0])

        # (a) Views present: missing source_id invariant under retired file_path is excluded; broken JSON survives!
        view_invs = {r["id"] for r in conn.execute("SELECT id FROM active_invariants;").fetchall()}
        assert view_invs == {inv_live}

        fts_ids = {r["id"] for r in execute_fts_query(conn, "Billing", use_semantic=False, active_only=True)}
        assert fts_ids == {"CMP-LIVE", inv_live}

        sem_ids = {
            r["id"]
            for r in query_semantic_embeddings(conn, q_vec, model_id="test-model", tau_min=0.1, active_only=True)
        }
        assert sem_ids == {"CMP-LIVE", inv_live}

        # (b) Corrupt inv_old.data_json too: never throws OperationalError or wipes CMP-LIVE
        conn.execute("UPDATE entities SET data_json = '{broken' WHERE id = ?;", (inv_old,))
        conn.commit()
        fts_broken = {r["id"] for r in execute_fts_query(conn, "Billing", use_semantic=False, active_only=True)}
        assert fts_broken == {"CMP-LIVE", inv_live}
        sem_broken = {
            r["id"]
            for r in query_semantic_embeddings(conn, q_vec, model_id="test-model", tau_min=0.1, active_only=True)
        }
        assert sem_broken == {"CMP-LIVE", inv_live}

        # (c) Legacy DB fallback (views dropped): exact parity without views!
        conn.execute("DROP VIEW active_entities;")
        conn.execute("DROP VIEW active_invariants;")
        conn.commit()
        fts_fallback = {r["id"] for r in execute_fts_query(conn, "Billing", use_semantic=False, active_only=True)}
        assert fts_fallback == {"CMP-LIVE", inv_live}
        sem_fallback = {
            r["id"]
            for r in query_semantic_embeddings(conn, q_vec, model_id="test-model", tau_min=0.1, active_only=True)
        }
        assert sem_fallback == {"CMP-LIVE", inv_live}
        _, br_fallback = compute_delta_impact_in_db(conn, [{"target": "CMP-LIVE", "operation": "modify"}])
        assert "CMP-OLD" not in br_fallback.get("impacted_components", [])
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# VCS-10: compute_delta_impact_in_db, get_living_specs_catalog, recommend_invariants
# ---------------------------------------------------------------------------


def test_vcs10_delta_impact_catalog_and_recommendations_exclude_inactive(tmp_path: Path) -> None:
    """VCS-10: retired entities and invariants never leak into delta blast_radius, living catalog, or recommendations."""
    repo = tmp_path / "vcs10_repo"
    _init_git_repo(repo)
    eidos = repo / "eidos"
    inv_live = "INV-LIVE-001"  # eidos:fixture
    inv_leg = "INV-LEG-001"  # eidos:fixture

    _write(eidos / "system.md", "---\ntype: product/system\nid: SYS-V10\ntitle: Sys\nstatus: active\n---\n# Sys\n")
    _write(
        eidos / "architecture" / "contracts" / "core.md",
        "---\ntype: tech/contract\nid: CTR-CORE\ntitle: Core API\nstatus: active\nprotocol: internal_api\ncontainer: CNT-CORE\n---\n# Core API\n",
    )
    _write(
        eidos / "architecture" / "containers" / "core.md",
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\ncontainer_type: library\n"
        "runtime: Python 3.12\nsource_path: src/core\ncontracts:\n  provides: [CTR-CORE]\n  consumes: []\n"
        f"invariants:\n  - id: {inv_live}\n    rule: Ledger settlement checksum must match expected hash\n"
        "    test_binding: tests/test_ledger.py::test_settlement_checksum\n---\n# Core\n",
    )
    _write(
        eidos / "architecture" / "containers" / "consumer.md",
        "---\ntype: tech/container\nid: CNT-CONSUMER\ntitle: Consumer\nstatus: active\ncontainer_type: service\n"
        "runtime: Python 3.12\nsource_path: src/consumer\ncontracts:\n  provides: []\n  consumes: [CTR-CORE]\n---\n# Consumer\n",
    )
    _write(
        eidos / "architecture" / "containers" / "legacy.md",
        "---\ntype: tech/container\nid: CNT-LEGACY\ntitle: Legacy Consumer\nstatus: retired\ncontainer_type: service\n"
        "runtime: Python 3.12\nsource_path: src/legacy\ncontracts:\n  provides: []\n  consumes: [CTR-CORE]\n"
        f"invariants:\n  - id: {inv_leg}\n    rule: Ledger settlement checksum legacy rule\n"
        "    test_binding: tests/test_legacy.py::test_legacy_checksum\n---\n# Legacy\n",
    )
    _write(
        eidos / "policies" / "old-pol.md",
        "---\ntype: product/policy\nid: POL-OLD\ntitle: Old Policy\nstatus: deprecated\ncategory: governance\nseverity: blocking\n---\n# Old\n",
    )
    _write(repo / "src" / "core" / "app.py", "def run() -> int:\n    return 1\n")

    idx = get_architectural_index(repo_root=repo, eidos_dir=eidos)
    idx.sync(force=True)
    conn = idx._get_connection()

    _, blast = compute_delta_impact_in_db(conn, [{"target": "CTR-CORE", "operation": "modify"}])
    assert "CNT-CORE" in blast.get("impacted_containers", [])
    assert "CNT-CONSUMER" in blast.get("impacted_containers", [])
    assert "CNT-LEGACY" not in blast.get("impacted_containers", [])
    assert inv_leg not in blast.get("invariants_to_enforce", [])

    catalog = get_living_specs_catalog(eidos, repo_root=repo)
    comp_ids = {c["id"] for c in catalog["components"]}
    pol_ids = {p["id"] for p in catalog["policies"]}
    assert {"CNT-CORE", "CNT-CONSUMER"} <= comp_ids
    assert "CNT-LEGACY" not in comp_ids
    assert "POL-OLD" not in pol_ids

    catalog_all = get_living_specs_catalog(eidos, repo_root=repo, include_inactive=True)
    assert "CNT-LEGACY" in {c["id"] for c in catalog_all["components"]}
    assert "POL-OLD" in {p["id"] for p in catalog_all["policies"]}

    recs = recommend_invariants_for_unbound_tests(
        idx,
        unbound_tests=["tests/test_ledger.py::test_ledger_settlement_checksum"],
        top_k=5,
        use_semantic=False,
    )
    rec_ids = [r["id"] for r in recs["tests/test_ledger.py::test_ledger_settlement_checksum"]]
    assert inv_live in rec_ids
    assert inv_leg not in rec_ids


# ---------------------------------------------------------------------------
# Mini-Refactor #3 AST / Regex Guardrail
# ---------------------------------------------------------------------------


def test_mini_refactor_3_ast_guardrail_active_entity_views_and_json_valid() -> None:
    """INV-ACTIVE-ENTITY-SQL-VIEW-GUARDRAIL: governed graph/validator modules never hardcode ('deprecated', 'retired') or unguarded json_extract."""
    targets = [
        REPO_ROOT / "src/eidos/core/spec/boundary_validator.py",
        REPO_ROOT / "src/eidos/core/index/graph/fts_query.py",
        REPO_ROOT / "src/eidos/core/index/semantic/__init__.py",
        REPO_ROOT / "src/eidos/core/index/graph/traversal_impact.py",
    ]
    partial_inactive = {"deprecated", "retired"}
    full_inactive = set(INACTIVE_ENTITY_STATUSES)

    for path in targets:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Tuple, ast.Set, ast.List)):
                str_elts = {e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)}
                assert str_elts != partial_inactive, f"{path}:{node.lineno} hardcodes ('deprecated', 'retired')"
                assert str_elts != full_inactive, f"{path}:{node.lineno} duplicates INACTIVE_ENTITY_STATUSES literal"
            if isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name):
                        assert tgt.id != "_INACTIVE_STATUS_SQL", (
                            f"{path}:{node.lineno} re-introduces hand-rolled _INACTIVE_STATUS_SQL"
                        )
        # Every json_extract(...) reference in SQL strings must be paired with json_valid(...) on the same line/expr
        for lineno, line in enumerate(source.splitlines(), start=1):
            if "json_extract(" in line:
                assert "json_valid(" in line, f"{path}:{lineno} uses raw json_extract without json_valid guard"

    # Confirm canonical SQLite views are wired into boundary_validator.py and fts_query.py
    bv_src = (REPO_ROOT / "src/eidos/core/spec/boundary_validator.py").read_text(encoding="utf-8")
    assert "active_entities" in bv_src and "is_active_entity_status" in bv_src
    fts_src = (REPO_ROOT / "src/eidos/core/index/graph/fts_query.py").read_text(encoding="utf-8")
    assert "active_entities" in fts_src and "active_invariants" in fts_src
    assert not re.search(r"""\(['"]deprecated['"],\s*['"]retired['"]\)""", bv_src)


# ---------------------------------------------------------------------------
# VCS-5: Sibling class method must not mask removed top-level function
# ---------------------------------------------------------------------------


def test_vcs5_sibling_method_does_not_mask_removed_top_level_function(tmp_path: Path) -> None:
    """VCS-5: deleting top-level execute_order in src/a.py still flags stale_removed_symbol despite BackgroundWorker.execute_order."""
    repo = tmp_path / "vcs5_repo"
    _init_git_repo(repo)
    eidos = repo / "eidos"

    _write(eidos / "system.md", "---\ntype: product/system\nid: SYS-V5\ntitle: Sys\nstatus: active\n---\n# Sys\n")
    _write(
        eidos / "architecture" / "containers" / "app.md",
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\ncontainer_type: service\n"
        "runtime: Python 3.12\nsource_path: src\n---\n# App\n",
    )
    cmp_app = _write(
        eidos / "architecture" / "components" / "app.md",
        "---\ntype: tech/component\nid: CMP-APP\ntitle: App Core\ncontainer: CNT-APP\nstatus: active\n"
        "source_path: src/**\n---\n# App Core\n\n## Public Surface\n* `execute_order()` in `src/a.py`\n"
        "* `BackgroundWorker.execute_order()` in `src/b.py`\n",
    )
    file_a = _write(
        repo / "src" / "a.py",
        "def execute_order(order_id: int) -> int:\n    return order_id\n\ndef keep_fn() -> int:\n    return 1\n",
    )
    _write(
        repo / "src" / "b.py",
        "class BackgroundWorker:\n    def execute_order(self) -> int:\n        return 0\n",
    )
    _commit_all(repo, "initial")

    # Delete top-level execute_order from src/a.py, make unrelated prose edit to cmp-app.md keeping `execute_order()`
    file_a.write_text("def keep_fn() -> int:\n    return 1\n", encoding="utf-8")
    cmp_app.write_text(
        cmp_app.read_text(encoding="utf-8") + "\nAdditional background notes.\n",
        encoding="utf-8",
    )
    res = detect_drift(repo, eidos_dir=eidos, uncommitted=True)
    assert res.drift_detected is True
    assert any(r["rule"] == "stale_removed_symbol" and r["file"] == "src/a.py" for r in res.trivially_covered_files)

    # Direct unit test: same-class method relocation IS filtered; top-level relocation IS filtered; unrelated class method is NOT
    smap = _SymbolMapCache(
        {
            "src/a.py": (
                "def execute_order():\n    pass\nclass Worker:\n    def run(self):\n        pass\n",
                "",
            ),
            "src/b.py": (
                "",
                "class Other:\n    def execute_order(self):\n        pass\n    def run(self):\n        pass\n",
            ),
        }
    )
    rem = _filter_sibling_relocated_symbols(
        ["execute_order", "Worker.run"],
        cf="src/a.py",
        cid="CMP-APP",
        all_comp_mappings=[("src/a.py", "CMP-APP", "eidos/app.md"), ("src/b.py", "CMP-APP", "eidos/app.md")],
        smap=smap,
    )
    assert rem == ["execute_order", "Worker.run"]

    smap_reloc = _SymbolMapCache(
        {
            "src/a.py": ("def execute_order():\n    pass\nclass Worker:\n    def run(self):\n        pass\n", ""),
            "src/b.py": ("", "def execute_order():\n    pass\nclass Worker:\n    def run(self):\n        pass\n"),
        }
    )
    rem_reloc = _filter_sibling_relocated_symbols(
        ["execute_order", "Worker.run"],
        cf="src/a.py",
        cid="CMP-APP",
        all_comp_mappings=[("src/a.py", "CMP-APP", "eidos/app.md"), ("src/b.py", "CMP-APP", "eidos/app.md")],
        smap=smap_reloc,
    )
    assert rem_reloc == []


# ---------------------------------------------------------------------------
# VCS-6: Private TS/JS named import must not propagate as a public barrel re-export
# ---------------------------------------------------------------------------


def test_vcs6_private_esm_named_import_not_treated_as_reexport(tmp_path: Path) -> None:
    """VCS-6: private `import { parseToken } from './helper'` in service.ts must not flag app.ts as consumer."""
    repo = tmp_path / "vcs6_repo"
    _init_git_repo(repo)
    eidos = repo / "eidos"

    _write(eidos / "system.md", "---\ntype: product/system\nid: SYS-V6\ntitle: Sys\nstatus: active\n---\n# Sys\n")
    _write(
        eidos / "architecture" / "containers" / "web.md",
        "---\ntype: tech/container\nid: CNT-WEB\ntitle: Web\nstatus: active\ncontainer_type: service\n"
        "runtime: TypeScript\nsource_path: src\n---\n# Web\n",
    )
    helper = _write(repo / "src" / "helper.ts", "export function parseToken(raw: string): string { return raw; }\n")
    _write(repo / "src" / "other.ts", "export function parseToken(raw: string): string { return raw.trim(); }\n")
    service = _write(
        repo / "src" / "service.ts",
        'import { parseToken } from "./helper";\n'
        "export function handleRequest(tok: string): string { return parseToken(tok); }\n",
    )
    _write(
        repo / "src" / "app.ts",
        'import * as svc from "./service";\n'
        'import { parseToken } from "./other";\n'
        "export function main(x: string): string { return svc.handleRequest(parseToken(x)); }\n",
    )
    _commit_all(repo, "initial ts")

    old_helper = helper.read_text(encoding="utf-8")
    new_helper = "export function parseToken(raw: string, strict: boolean): string { return strict ? raw : raw; }\n"
    helper.write_text(new_helper, encoding="utf-8")

    idx = get_architectural_index(repo_root=repo, eidos_dir=eidos)
    idx.sync(force=True)
    versions = {"src/helper.ts": (old_helper, new_helper)}
    smap = _SymbolMapCache(versions, repo_root=repo)
    consumers = find_untouched_consumers(
        idx=idx,
        code_files=["src/helper.ts"],
        versions=versions,
        smap=smap,
        symbol_diffs={"src/helper.ts": smap.diff("src/helper.ts")},
        all_changed_files=["src/helper.ts"],
    )
    consumer_files = {c["file"] for c in consumers}
    assert "src/service.ts" in consumer_files
    assert "src/app.ts" not in consumer_files

    # Positive control: explicit re-export in service.ts DOES flag app.ts
    service.write_text(
        'export { parseToken } from "./helper";\nexport function handleRequest(tok: string): string { return tok; }\n',
        encoding="utf-8",
    )
    idx.sync(force=True)
    consumers_reexp = find_untouched_consumers(
        idx=idx,
        code_files=["src/helper.ts"],
        versions=versions,
        smap=smap,
        symbol_diffs={"src/helper.ts": smap.diff("src/helper.ts")},
        all_changed_files=["src/helper.ts"],
    )
    assert any(c["file"] == "src/app.ts" and c.get("via") == "src/service.ts" for c in consumers_reexp)


# ---------------------------------------------------------------------------
# VCS-7: Rust barrel propagation requires pub use (both wildcard and named)
# ---------------------------------------------------------------------------


def test_vcs7_rust_private_wildcard_and_private_use_do_not_leak(tmp_path: Path) -> None:
    """VCS-7: private `use ...::*` and private `use crate::internal::secret_calc` in lib.rs never leak to main.rs."""
    repo = tmp_path / "vcs7_repo"
    _init_git_repo(repo)
    eidos = repo / "eidos"

    _write(eidos / "system.md", "---\ntype: product/system\nid: SYS-V7\ntitle: Sys\nstatus: active\n---\n# Sys\n")
    _write(
        eidos / "architecture" / "containers" / "rs.md",
        "---\ntype: tech/container\nid: CNT-RS\ntitle: Rust Crate\nstatus: active\ncontainer_type: library\n"
        "runtime: Rust\nsource_path: src\n---\n# Rust\n",
    )
    _write(repo / "Cargo.toml", '[package]\nname = "demo"\nversion = "0.1.0"\n')
    internal = _write(
        repo / "src" / "internal.rs",
        "pub fn secret_calc(x: i32) -> i32 { x + 1 }\npub fn unused_helper(x: i32) -> i32 { x + 2 }\n",
    )
    _write(repo / "src" / "public_mod.rs", "pub fn public_api() -> i32 { 10 }\n")
    lib_rs = _write(
        repo / "src" / "lib.rs",
        "mod internal;\npub mod public_mod;\n"
        "use std::io::prelude::*;\n"
        "use crate::internal::secret_calc;\n"
        "pub fn public_entry() -> i32 { secret_calc(1) }\n",
    )
    _write(
        repo / "src" / "main.rs",
        "use demo::public_entry;\n"
        "fn secret_calc() -> i32 { 0 }\n"
        "fn unused_helper() -> i32 { 0 }\n"
        "fn main() { let _ = public_entry() + secret_calc() + unused_helper(); }\n",
    )
    _commit_all(repo, "initial rs")

    idx = get_architectural_index(repo_root=repo, eidos_dir=eidos)
    idx.sync(force=True)
    assert _is_wildcard_barrel(idx, "src/lib.rs") is False

    old_int = internal.read_text(encoding="utf-8")
    new_int = (
        "pub fn secret_calc(x: i32, y: i32) -> i32 { x + y }\npub fn unused_helper(x: i32, y: i32) -> i32 { x + y }\n"
    )
    internal.write_text(new_int, encoding="utf-8")
    versions = {"src/internal.rs": (old_int, new_int)}
    smap = _SymbolMapCache(versions, repo_root=repo)

    consumers = find_untouched_consumers(
        idx=idx,
        code_files=["src/internal.rs"],
        versions=versions,
        smap=smap,
        symbol_diffs={"src/internal.rs": smap.diff("src/internal.rs")},
        all_changed_files=["src/internal.rs"],
    )
    assert not any(c["file"] == "src/main.rs" for c in consumers)

    # Even with an UNRELATED real `pub use public_mod::*;` and `pub(self) use crate::internal::*;`, internal.rs still does NOT leak!
    lib_rs.write_text(
        "mod internal;\npub mod public_mod;\n"
        "pub use crate::public_mod::*;\n"
        "pub(self) use crate::internal::*;\n"
        "use crate::internal::secret_calc;\n"
        "pub fn public_entry() -> i32 { secret_calc(1) }\n",
        encoding="utf-8",
    )
    idx.sync(force=True)
    assert _is_wildcard_barrel(idx, "src/lib.rs", target_file="src/public_mod.rs") is True
    assert _is_wildcard_barrel(idx, "src/lib.rs", target_file="src/internal.rs") is False
    consumers_unrelated_wc = find_untouched_consumers(
        idx=idx,
        code_files=["src/internal.rs"],
        versions=versions,
        smap=smap,
        symbol_diffs={"src/internal.rs": smap.diff("src/internal.rs")},
        all_changed_files=["src/internal.rs"],
    )
    assert not any(c["file"] == "src/main.rs" for c in consumers_unrelated_wc)

    # Positive: explicit `pub use crate::internal::secret_calc;` propagates ONLY secret_calc (never unused_helper)
    lib_rs.write_text(
        "mod internal;\npub use crate::internal::secret_calc;\npub use crate::internal::{secret_calc as calc_pub};\n",
        encoding="utf-8",
    )
    summary = _FileChangeSummary()
    summary.add_symbol("secret_calc", "secret_calc", "signature_changed")
    summary.add_symbol("unused_helper", "unused_helper", "signature_changed")
    prop = _resolve_barrel_propagated_symbols(
        idx=idx,
        idx_root=repo,
        mid_file="src/lib.rs",
        summary=summary,
        mid_binding=None,
        tokens_by_file={"src/lib.rs": {"secret_calc", "unused_helper"}},
        excluded_diff_files=set(),
        smap=None,
        py_rs_alias_cache={},
    )
    assert {p[:2] for p in prop} == {("secret_calc", "secret_calc"), ("secret_calc", "calc_pub")}

    # Nested scoped_use_list wildcard: `pub use crate::{public_mod::*};`
    lib_rs.write_text("pub mod public_mod;\npub use crate::{public_mod::*};\n", encoding="utf-8")
    assert _is_wildcard_barrel(idx, "src/lib.rs", target_file="src/public_mod.rs") is True


# ---------------------------------------------------------------------------
# VCS-8 (Mini-Refactor #4b): structural.py delegates wildcard expansion to consumers_barrels.py
# ---------------------------------------------------------------------------


def test_vcs8_structural_wildcard_expansion_delegates_py_rs_and_ts(tmp_path: Path) -> None:
    """VCS-8: Python relative `from .sub import *`, Rust `pub use sub::*;`, and TS path aliases expand identically."""
    root = tmp_path / "vcs8_repo"
    root.mkdir()

    # 1. Python relative wildcard refactor
    _write(root / "pkg" / "sub.py", "def compute_value(x: int) -> int:\n    return x * 2\n")
    py_old = "def compute_value(x: int) -> int:\n    return x * 2\n"
    py_new = "from .sub import *\n"
    smap_py = _SymbolMapCache({"pkg/__init__.py": (py_old, py_new), "pkg/sub.py": (None, py_old)}, repo_root=root)
    assert (
        _has_effective_structural_diff("pkg/__init__.py", smap_py, smap_py.diff("pkg/__init__.py"), repo_root=root)
        is False
    )

    # 2. Rust wildcard refactor
    _write(root / "rs" / "sub.rs", "pub fn compute_value(x: i32) -> i32 { x * 2 }\n")
    rs_old = "mod sub;\npub fn compute_value(x: i32) -> i32 { x * 2 }\n"
    rs_new = "mod sub;\npub use sub::*;\n"
    smap_rs = _SymbolMapCache(
        {"rs/lib.rs": (rs_old, rs_new), "rs/sub.rs": (None, "pub fn compute_value(x: i32) -> i32 { x * 2 }\n")},
        repo_root=root,
    )
    assert _has_effective_structural_diff("rs/lib.rs", smap_rs, smap_rs.diff("rs/lib.rs"), repo_root=root) is False

    # 3. TypeScript tsconfig path alias wildcard refactor
    _write(
        root / "tsconfig.json",
        '{"compilerOptions": {"baseUrl": ".", "paths": {"@app/*": ["src/*"]}}}\n',
    )
    ts_sub = "export function computeValue(x: number): number { return x * 2; }\n"
    _write(root / "src" / "sub.ts", ts_sub)
    ts_old = ts_sub
    ts_new = 'export * from "@app/sub";\n'
    smap_ts = _SymbolMapCache({"src/index.ts": (ts_old, ts_new), "src/sub.ts": (None, ts_sub)}, repo_root=root)
    assert (
        _has_effective_structural_diff("src/index.ts", smap_ts, smap_ts.diff("src/index.ts"), repo_root=root) is False
    )

    # Direct _expand_wildcard_reexports parity with by_spec output
    by_spec: dict[str, set[str]] = {}
    expanded_rs = _expand_wildcard_reexports("rs/lib.rs", {"sub::*"}, smap_rs, 1, repo_root=root, by_spec=by_spec)
    assert "compute_value" in expanded_rs
    assert by_spec.get("sub::*") == {"compute_value"}

    # Control: genuinely removing an un-re-exported symbol STILL returns True
    py_removed_old = "def compute_value(x: int) -> int:\n    return x\ndef dropped_fn() -> int:\n    return 0\n"
    smap_drop = _SymbolMapCache(
        {"pkg/__init__.py": (py_removed_old, py_new), "pkg/sub.py": (None, py_old)}, repo_root=root
    )
    assert (
        _has_effective_structural_diff("pkg/__init__.py", smap_drop, smap_drop.diff("pkg/__init__.py"), repo_root=root)
        is True
    )


# ---------------------------------------------------------------------------
# VCS-9: Explicit governed opt-ins under docs/ classify as code_files
# ---------------------------------------------------------------------------


def test_vcs9_docs_explicit_governed_opt_in_precedes_doc_classification() -> None:
    """VCS-9: docs/openapi.yaml opted in via structural_globs or owned_yaml_patterns classifies into code_files."""
    cfg = EidosConfig(drift=DriftConfig(structural_globs=("docs/openapi.yaml", "docs/theme.css")))
    cls = classify_changed_files(
        ["docs/openapi.yaml", "docs/guide.md", "docs/plain.yaml", "docs/theme.css", "docs/static.css"],
        repo_config=cfg,
        owned_yaml_patterns=("docs/openapi.yaml",),
    )
    assert cls.code_files == ["docs/openapi.yaml", "docs/theme.css"]
    assert cls.doc_files == ["docs/guide.md", "docs/plain.yaml", "docs/static.css"]

    # owned_yaml_patterns alone (without structural_globs) also classifies docs/openapi.yaml as code_files
    cls_owned = classify_changed_files(
        ["docs/openapi.yaml", "docs/guide.md"],
        repo_config=EidosConfig(),
        owned_yaml_patterns=("docs/openapi.yaml",),
    )
    assert cls_owned.code_files == ["docs/openapi.yaml"]
    assert cls_owned.doc_files == ["docs/guide.md"]

    # Broad structural_globs=("docs/**",) explicitly targeting docs/ promotes governed YAML while keeping .md in doc_files
    cls_broad = classify_changed_files(
        ["docs/openapi.yaml", "docs/guide.md"],
        repo_config=EidosConfig(drift=DriftConfig(structural_globs=("docs/**",))),
    )
    assert cls_broad.code_files == ["docs/openapi.yaml"]
    assert cls_broad.doc_files == ["docs/guide.md"]

    # Repo-wide **/*.yaml wildcard without explicit docs/ prefix still preserves INV-DRIFT-IAC-CONFIG-STRUCTURAL docs/** exclusion
    cls_repo_wide = classify_changed_files(
        ["docs/guide.yaml", "app/config.yaml"],
        repo_config=EidosConfig(drift=DriftConfig(structural_globs=("**/*.yaml",))),
    )
    assert cls_repo_wide.code_files == ["app/config.yaml"]
    assert cls_repo_wide.doc_files == ["docs/guide.yaml"]


# ---------------------------------------------------------------------------
# VCS-11: Qualified Parent.method / Parent::method filtering in find_references_in_db
# ---------------------------------------------------------------------------


def test_vcs11_find_references_qualified_parent_filtering(tmp_path: Path) -> None:
    """VCS-11: find_references_in_db('Alpha.process') excludes Beta().process() and keeps true Alpha callers."""
    repo = tmp_path / "vcs11_repo"
    _init_git_repo(repo)
    eidos = repo / "eidos"

    _write(eidos / "system.md", "---\ntype: product/system\nid: SYS-V11\ntitle: Sys\nstatus: active\n---\n# Sys\n")
    _write(
        eidos / "architecture" / "containers" / "core.md",
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\ncontainer_type: library\n"
        "runtime: Python 3.12\nsource_path: src\n---\n# Core\n",
    )
    _write(
        repo / "src" / "core" / "mod.py",
        "class Alpha:\n"
        "    def process(self) -> int:\n"
        "        return 1\n"
        "    def run_self(self) -> int:\n"
        "        return self.process()\n\n"
        "class Beta:\n"
        "    def process(self) -> int:\n"
        "        return 2\n"
        "    def run_beta(self) -> int:\n"
        "        return self.process()\n"
        "    def delegate_alpha(self) -> int:\n"
        "        return Alpha().process()\n",
    )
    _write(
        repo / "src" / "consumer" / "use_beta.py",
        "from src.core.mod import Beta\n\ndef invoke() -> int:\n    return Beta().process()\n",
    )
    _write(
        repo / "src" / "consumer" / "use_alpha.py",
        "from src.core.mod import Alpha\n\ndef invoke() -> int:\n    return Alpha().process()\n",
    )
    _write(
        repo / "src" / "consumer" / "use_alpha_static.py",
        "from src.core.mod import Alpha\n\ndef invoke_static() -> int:\n    return Alpha.process()\n",
    )
    _write(
        repo / "src" / "consumer" / "use_alpha.ts",
        'import { Alpha } from "../core/mod";\nexport function runAlpha() { return Alpha.process(); }\n',
    )
    _write(
        repo / "src" / "consumer" / "use_beta.ts",
        'import { Beta } from "../core/mod";\nexport function runBeta() { return new Beta().process(); }\n',
    )
    _write(
        repo / "tests" / "test_alpha.py",
        "from src.core.mod import Alpha\n\ndef test_alpha_process() -> None:\n    assert Alpha().process() == 1\n",
    )
    _commit_all(repo, "initial vcs11")

    idx = get_architectural_index(repo_root=repo, eidos_dir=eidos)
    idx.sync(force=True)
    conn = idx._get_connection()

    alpha_refs = find_references_in_db(conn, "Alpha.process", include_tests=True)
    alpha_sites = {(r["file"], r["caller_symbol"]) for r in alpha_refs}
    assert ("src/consumer/use_alpha.py", "invoke") in alpha_sites
    assert ("src/consumer/use_alpha_static.py", "invoke_static") in alpha_sites
    assert ("src/consumer/use_alpha.ts", "runAlpha") in alpha_sites
    assert ("src/core/mod.py", "Alpha.run_self") in alpha_sites
    assert ("src/core/mod.py", "Beta.delegate_alpha") in alpha_sites
    assert ("tests/test_alpha.py", "test_alpha_process") in alpha_sites
    assert all(r["file"] != "src/consumer/use_beta.py" for r in alpha_refs)
    assert all(r["file"] != "src/consumer/use_beta.ts" for r in alpha_refs)
    assert ("src/core/mod.py", "Beta.run_beta") not in alpha_sites

    # include_tests=False omits test_alpha.py
    alpha_no_tests = find_references_in_db(conn, "Alpha.process", include_tests=False)
    assert all(not r["is_test"] for r in alpha_no_tests)

    # Beta.process matches Beta callers and excludes Alpha callers
    beta_refs = find_references_in_db(conn, "Beta.process", include_tests=True)
    beta_files = {r["file"] for r in beta_refs}
    assert "src/consumer/use_beta.py" in beta_files
    assert "src/consumer/use_beta.ts" in beta_files
    assert "src/consumer/use_alpha.py" not in beta_files
    assert "src/consumer/use_alpha.ts" not in beta_files

    # In-memory synthetic DB: direct qualified match, PHP namespace suffix, and post-filter limit enforcement
    mem = sqlite3.connect(":memory:")
    mem.row_factory = sqlite3.Row
    try:
        ensure_cache_schema(mem)
        mem.executemany(
            "INSERT INTO symbol_references (source_file, entity_id, caller_symbol, referenced_symbol, ref_kind, line_num, is_test) "
            "VALUES (?, ?, ?, ?, ?, ?, ?);",
            [
                ("src/a_beta1.py", "CMP-1", "f", "process", "call", 1, 0),
                ("src/a_beta2.py", "CMP-1", "f", "process", "call", 2, 0),
                ("src/z_alpha.php", "CMP-2", "run", "Svc\\Alpha::process", "call", 10, 0),
                ("src/z_same.py", "CMP-2", "top_fn", "process", "call", 5, 0),
            ],
        )
        mem.execute(
            "INSERT INTO code_symbols (file_path, entity_id, symbol, kind, parent_symbol, line_start, line_end, is_test) "
            "VALUES ('src/z_same.py', 'CMP-2', 'Alpha', 'class', '', 1, 4, 0);"
        )
        mem.commit()
        # With limit=1, z_alpha.php must NOT be truncated behind a_beta1.py / a_beta2.py!
        php_hits = find_references_in_db(mem, "App\\Svc\\Alpha::process", limit=1)
        assert len(php_hits) == 1
        assert php_hits[0]["file"] == "src/z_alpha.php"

        same_hits = find_references_in_db(mem, "Alpha.process", limit=5)
        assert any(h["file"] == "src/z_same.py" for h in same_hits)
        assert all("beta" not in h["file"] for h in same_hits)
        # Empty qualified lookup and :: caller_symbol path
        assert find_references_in_db(mem, "Alpha.no_such_method") == []
        mem.execute(
            "INSERT INTO symbol_references (source_file, entity_id, caller_symbol, referenced_symbol, ref_kind, line_num, is_test) "
            "VALUES ('src/rs_call.rs', 'CMP-2', 'Alpha::run', 'process', 'call', 7, 0);"
        )
        mem.commit()
        rs_hits = find_references_in_db(mem, "Alpha::process", limit=5)
        assert any(h["file"] == "src/rs_call.rs" for h in rs_hits)
    finally:
        mem.close()


# ---------------------------------------------------------------------------
# VCS-12: Long component source_path lists stay strictly within tier token budgets
# ---------------------------------------------------------------------------


def test_vcs12_long_source_path_stays_within_anchor_and_guardrails_budgets() -> None:
    """VCS-12: single primary component with 25 source_path entries compacts to stay <= anchor 300-token budget."""
    long_paths = [f"src/eidos/services/billing/module_{i:02d}/handler_{i:02d}.py" for i in range(25)]
    sl = TieredContextSlice(
        tier="anchor",
        query={"files": [long_paths[0]]},
        components=[
            {
                "id": "CMP-0",
                "title": "Billing Handler Suite",
                "type": "tech/component",
                "container": "CNT-BILLING",
                "domain": "DOM-BILLING",
                "source_path": long_paths,
                "decisions": [
                    {
                        "id": "DEC-BILL-001",
                        "title": "Use idempotent ledger entries",
                        "decision": "Write append-only idempotent journal records for every charge.",
                    }
                ],
            }
        ],
        matched_reasons={"CMP-0": [f"Source file match on '{long_paths[0]}'"]},
    )
    sl._enforce_token_budget({"CMP-0"})

    md = sl.to_markdown()
    md_tok = TieredContextSlice._estimate_text_tokens(md)
    js_bytes = len(orjson.dumps(sl.to_dict(), option=orjson.OPT_INDENT_2))
    js_tok = js_bytes // 4
    anchor_budget = TIER_TOKEN_BUDGETS["anchor"]
    assert md_tok <= anchor_budget, f"Markdown exceeded anchor budget: {md_tok} > {anchor_budget}"
    assert js_tok <= anchor_budget, f"JSON exceeded anchor budget: {js_tok} > {anchor_budget}"
    assert sl.token_estimate <= anchor_budget

    proj_sp = sl.to_dict()["components"][0]["source_path"]
    assert isinstance(proj_sp, list)
    assert any(entry.startswith("... (+") and entry.endswith(" more)") for entry in proj_sp)
    assert "... (+" in md

    # Extreme case: 25 ultra-long 95-char paths hit minimal compaction level 2 and stay <= 300 tokens
    ultra_long = [
        f"src/platform/enterprise/very_deep_nested_subsystem_segment/module_{i:02d}/implementation_{i:02d}.py"
        for i in range(25)
    ]
    sl_ultra = TieredContextSlice(
        tier="anchor",
        query={"files": [ultra_long[0]]},
        components=[
            {
                "id": "CMP-0",
                "title": "Ultra Long Path Component",
                "type": "tech/component",
                "container": "CNT-CORE",
                "domain": "DOM-CORE",
                "source_path": ultra_long,
            }
        ],
        matched_reasons={"CMP-0": [f"Source file match on '{ultra_long[0]}'"]},
    )
    sl_ultra._enforce_token_budget({"CMP-0"})
    assert TieredContextSlice._estimate_text_tokens(sl_ultra.to_markdown()) <= anchor_budget
    assert len(orjson.dumps(sl_ultra.to_dict(), option=orjson.OPT_INDENT_2)) // 4 <= anchor_budget

    # Guardrails tier with 50 source_path entries also compacts within 1000-token budget
    sl_guard = TieredContextSlice(
        tier="guardrails",
        query={"component": "CMP-0"},
        components=[
            {
                "id": "CMP-0",
                "title": "Large Guardrails Component",
                "type": "tech/component",
                "container": "CNT-CORE",
                "domain": "DOM-CORE",
                "source_path": [f"src/pkg/sub_{i:02d}/very_long_module_name_{i:02d}.py" for i in range(60)],
            }
        ],
        matched_reasons={"CMP-0": ["Direct component lookup"]},
    )
    sl_guard._enforce_token_budget({"CMP-0"})
    assert TieredContextSlice._estimate_text_tokens(sl_guard.to_markdown()) <= TIER_TOKEN_BUDGETS["guardrails"]
    assert len(orjson.dumps(sl_guard.to_dict(), option=orjson.OPT_INDENT_2)) // 4 <= TIER_TOKEN_BUDGETS["guardrails"]

    # Control: short source_path list within budget stays completely unmodified (level 0)
    short_paths = ["src/a.py", "src/b.py"]
    sl_short = TieredContextSlice(
        tier="anchor",
        query={"files": ["src/a.py"]},
        components=[
            {
                "id": "CMP-SHORT",
                "title": "Short",
                "type": "tech/component",
                "container": "CNT-CORE",
                "source_path": short_paths,
            }
        ],
    )
    sl_short._enforce_token_budget({"CMP-SHORT"})
    assert sl_short.to_dict()["components"][0]["source_path"] == short_paths
    assert project_source_path("x" * 200, tier="anchor", compact_level=2).endswith("...")
    assert project_source_path(["x" * 200, "src/b.py"], tier="anchor", compact_level=2) == [
        "x" * 69 + "...",
        "... (+1 more)",
    ]
    assert project_source_path(["", ""], tier="anchor", compact_level=1) == []
