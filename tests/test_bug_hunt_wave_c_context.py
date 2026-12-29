"""Regression tests for Wave C Context Slicing, Graph Traversal, Memory & Semantic Search hardening (C1-C5, C23-C25)."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import os
import sqlite3
import struct
import urllib.request
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from eidos.core.index.context.models import TieredContextSlice
from eidos.core.index.graph.fts_query import execute_fts_query
from eidos.core.index.graph.graph_index import ArchitecturalIndex, get_architectural_index
from eidos.core.index.graph.storage import ensure_cache_schema
from eidos.core.index.graph.traversal import (
    execute_incoming_references,
    resolve_blast_radius_targets,
)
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
from eidos.core.lifecycle.memory import (
    add_memory,
    infer_memory_entities_for_paths,
    promote_memory,
    resolve_promotion_target,
    update_memory,
)
from eidos.core.lifecycle.memory.format import (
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


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _bootstrap_repo(repo: Path) -> Path:
    eidos_dir = repo / "eidos"
    _write(
        eidos_dir / "system.md",
        "---\ntype: tech/system\nid: SYS-TEST\ntitle: Test System\nstatus: active\n---\n# Test System\n",
    )
    _write(
        eidos_dir / "architecture" / "architecture.md",
        "---\ntype: tech/architecture\nid: ARCH-TEST\ntitle: Test Architecture\nstatus: active\n---\n# Architecture\n",
    )
    _write(
        eidos_dir / "domains" / "core" / "domain.md",
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core Domain\nstatus: active\nclassification: core\n---\n# Core\n",
    )
    return eidos_dir


# ---------------------------------------------------------------------------
# C1 (#45 #1): Bound query.files, query.task, and bloated matched_reasons
# ---------------------------------------------------------------------------


def test_c1_bounded_query_files_task_and_expanded_reasons_respect_tier_budgets() -> None:
    """Large file lists, long task prompts, and expanded matched_reasons stay strictly within tier budgets without evicting architectural entities."""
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
            "id": f"INV-MOD-{i}",  # eidos:fixture
            "rule": f"Module {i} must validate request schemas deterministically.",
            "has_test_coverage": True,
        }
        for i in range(8)
    ]

    # 1. Realistic 60-file guardrails slice must stay <= 1000 tokens and retain multiple invariants & components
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
    guard_json_tok = len(sl_guard.to_json()) // 4
    assert sl_guard.token_estimate <= 1000
    assert guard_json_tok <= 1000
    assert len(sl_guard.invariants) >= 4
    assert len(sl_guard.components) >= 2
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
        assert q_out["task_truncated"] is True
        assert len(q_out["task"]) <= 200

    # 4. Small normal query keeps exact backward-compatible JSON keys (no truncation metadata)
    sl_small = TieredContextSlice(
        tier="guardrails",
        query={"files": ["src/app.py"], "component": "CMP-APP", "task": "Fix auth bug"},
        components=list(components[:1]),
    )
    sl_small._enforce_token_budget({"CMP-MOD-0"})
    q_small = sl_small.to_dict()["query"]
    assert q_small == {"files": ["src/app.py"], "component": "CMP-APP", "task": "Fix auth bug"}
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
    assert q_ls["files_total"] == 1
    assert len(q_ls["files"][0]) <= 180
    assert len(q_ls["component"]) <= 80
    assert sl_long_single.token_estimate <= 300

    sl_long_tight = TieredContextSlice(
        tier="anchor",
        query={"files": [long_fp], "component": long_comp, "task": None},
        components=list(components[:1]),
    )
    sl_long_tight._enforce_token_budget({"CMP-MOD-0"}, tier_budgets={"anchor": 120})
    q_lt = sl_long_tight.to_dict()["query"]
    assert len(q_lt["files"][0]) <= 60
    assert len(q_lt["component"]) <= 48


# ---------------------------------------------------------------------------
# C2 (#45 #2): Inactive specs and their invariants never leak into context,
# memory promote, or overlap detection (even with stale-cache invariant rows)
# ---------------------------------------------------------------------------


def test_c2_inactive_specs_and_invariants_filtered_in_context_promote_and_overlaps(tmp_path: Path) -> None:
    """Retired/deprecated/archived/superseded/rejected specs and their invariants are excluded across context, promote, and overlaps."""
    repo = tmp_path / "c2_repo"
    eidos_dir = _bootstrap_repo(repo)
    _write(repo / "src" / "auth.py", "def verify_token(tok: str) -> bool:\n    return bool(tok)\n")
    _write(repo / "src" / "legacy.py", "def legacy_old_fn() -> None:\n    pass\n")

    _write(
        eidos_dir / "architecture" / "containers" / "app.md",
        "---\ntype: tech/container\nid: CNT-APP\ntitle: Active App\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/auth.py\ndomain: DOM-CORE\n"
        "decisions:\n  - id: DEC-ACTIVE-1\n    title: Active Decision\n    decision: Use strict token checks.\n"
        "    rationale: Security.\n  - id: DEC-SUPERSEDED-1\n    title: Old Decision\n"
        "    status: superseded\n    decision: Old rule.\n    rationale: Replaced.\n"
        "---\n# Active App\n",
    )
    inv_ret_cmp = "INV-RETIRED-CMP-1"  # eidos:fixture
    inv_ret_pol = "INV-RETIRED-POL-1"  # eidos:fixture
    inv_dep_pol = "INV-DEPRECATED-POL-1"  # eidos:fixture
    inv_act_pol = "INV-ACTIVE-POL-1"  # eidos:fixture

    _write(
        eidos_dir / "architecture" / "components" / "retired_cmp.md",
        "---\ntype: tech/component\nid: CMP-RETIRED\ntitle: Retired Auth Component\nstatus: retired\n"
        "container: CNT-APP\ndomain: DOM-CORE\nsource_path: src/legacy.py\n"
        "decisions:\n  - id: DEC-RETIRED-1\n    title: Retired Auth Rule\n    decision: Legacy auth.\n    rationale: Old.\n"
        f"invariants:\n  - id: {inv_ret_cmp}\n    rule: Retired component invariant about verify_token.\n"
        "---\n# Retired Component\n",
    )
    _write(
        eidos_dir / "policies" / "retired.md",
        "---\ntype: product/policy\nid: POL-RETIRED\ntitle: Retired Blocking Token Policy\nstatus: retired\n"
        "category: security\nseverity: blocking\ninvariants:\n"
        f"  - id: {inv_ret_pol}\n    rule: Always rotate retired session cookies every hour.\n"
        "---\n# Retired Policy\n",
    )
    _write(
        eidos_dir / "policies" / "deprecated.md",
        "---\ntype: product/policy\nid: POL-DEPRECATED\ntitle: Deprecated Blocking Policy\nstatus: deprecated\n"
        "category: security\nseverity: blocking\ninvariants:\n"
        f"  - id: {inv_dep_pol}\n    rule: Deprecated cookie policy.\n"
        "---\n# Deprecated Policy\n",
    )
    _write(
        eidos_dir / "policies" / "active.md",
        "---\ntype: product/policy\nid: POL-ACTIVE\ntitle: Active Advisory Policy\nstatus: active\n"
        "category: security\nseverity: advisory\ninvariants:\n"
        f"  - id: {inv_act_pol}\n    rule: Validate bearer authentication tokens strictly on every request.\n"
        "---\n# Active Policy\n",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        # Simulate stale index.db cache where invariant rows still have status='active' while parents are retired/deprecated
        with conn:
            conn.execute(
                "UPDATE entities SET status = 'active' WHERE id IN (?, ?, ?);",
                (inv_ret_pol, inv_dep_pol, inv_ret_cmp),
            )

        # 1. File context slice returns ONLY active policy and its invariant (never crowded out by retired/deprecated blocking policies)
        sl_file = idx.get_tiered_context_slice(files=["src/auth.py"], tier="guardrails", use_semantic=False)
        pol_ids = [p["id"] for p in sl_file.policies]
        inv_ids = [i["id"] for i in sl_file.invariants]
        assert pol_ids == ["POL-ACTIVE"]
        assert inv_act_pol in inv_ids
        assert "POL-RETIRED" not in pol_ids and "POL-DEPRECATED" not in pol_ids
        assert inv_ret_pol not in inv_ids and inv_dep_pol not in inv_ids

        # 2. File owned only by retired component returns empty components (no leak)
        sl_leg = idx.get_tiered_context_slice(files=["src/legacy.py"], tier="guardrails", use_semantic=False)
        assert [c["id"] for c in sl_leg.components] == []

        # 3. Unfiltered overview excludes CMP-RETIRED and retired policies
        sl_all = idx.get_tiered_context_slice(tier="guardrails", use_semantic=False)
        assert "CMP-RETIRED" not in {c["id"] for c in sl_all.components}
        assert "POL-RETIRED" not in {p["id"] for p in sl_all.policies}

        # 4. Partial and explicit component lookup excludes retired/deprecated specs and invariants
        sl_part = idx.get_tiered_context_slice(component="POL", tier="guardrails", use_semantic=False)
        assert [p["id"] for p in sl_part.policies] == ["POL-ACTIVE"]
        sl_ret = idx.get_tiered_context_slice(component="POL-RETIRED", tier="guardrails", use_semantic=False)
        assert sl_ret.policies == []
        sl_ret_inv = idx.get_tiered_context_slice(component=inv_ret_pol, tier="guardrails", use_semantic=False)
        assert sl_ret_inv.invariants == []

        # 5. Task query (FTS BM25 and semantic) excludes retired specs and stale-cached retired invariants
        sl_task = idx.get_tiered_context_slice(
            task="rotate retired session cookies legacy_old_fn", tier="guardrails", use_semantic=False
        )
        assert "POL-RETIRED" not in {p["id"] for p in sl_task.policies}
        assert "CMP-RETIRED" not in {c["id"] for c in sl_task.components}
        assert inv_ret_pol not in {i["id"] for i in sl_task.invariants}

        # 6. Memory promotion rejects retired policy, stale-cached retired invariant, retired DEC-*, and superseded DEC-*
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

        # Active promotion targets still resolve cleanly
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
        assert "POL-RETIRED" not in ov_ids
        assert inv_ret_pol not in ov_ids

        # Semantic overlap check ignores retired specs/invariants too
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

        # 8. infer_memory_entities_for_paths skips paths owned only by CMP-RETIRED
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
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# C3 (#45 #3): resolve_blast_radius_targets preserves contracts, invariants,
# and unrelated standalone containers while suppressing only parent containers
# ---------------------------------------------------------------------------


def test_c3_blast_radius_preserves_contracts_invariants_and_unrelated_containers(tmp_path: Path) -> None:
    """resolve_blast_radius_targets keeps tech/contract, invariant, and non-parent tech/container matches."""
    # 1. Live repo checks (mchawa/eidos)
    live_idx = get_architectural_index()
    assert live_idx.resolve_blast_radius_targets("src/eidos/cli/main.py") == ["CMP-CLI-APP", "CTR-EIDOS-CLI"]
    assert live_idx.resolve_blast_radius_targets("src/eidos/portal/server.py") == [
        "CMP-PORTAL-SERVER",
        "CTR-EIDOS-PORTAL",
    ]

    # 2. Synthetic repo with shared symbol across CMP-API (under CNT-API) and standalone CNT-WORKER, plus OpenAPI contract
    repo = tmp_path / "c3_repo"
    eidos_dir = _bootstrap_repo(repo)
    _write(repo / "src" / "api" / "handler.py", "class SharedClient:\n    pass\n")
    _write(repo / "src" / "api" / "openapi.yaml", "openapi: 3.1.0\ninfo:\n  title: API\n  version: 1.0.0\n")
    _write(repo / "src" / "worker" / "client.py", "class SharedClient:\n    pass\n")
    _write(
        eidos_dir / "architecture" / "containers" / "api.md",
        "---\ntype: tech/container\nid: CNT-API\ntitle: API Container\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/api\ndomain: DOM-CORE\n---\n# API\n",
    )
    _write(
        eidos_dir / "architecture" / "components" / "api_cmp.md",
        "---\ntype: tech/component\nid: CMP-API\ntitle: API Component\nstatus: active\n"
        "container: CNT-API\ndomain: DOM-CORE\nsource_path: src/api/**\n---\n# API Component\n",
    )
    _write(
        eidos_dir / "architecture" / "containers" / "worker.md",
        "---\ntype: tech/container\nid: CNT-WORKER\ntitle: Standalone Worker\nstatus: active\n"
        "container_type: worker\nruntime: Python\nsource_path: src/worker\ndomain: DOM-CORE\n---\n# Worker\n",
    )
    _write(
        eidos_dir / "architecture" / "contracts" / "openapi.md",
        "---\ntype: tech/contract\nid: CTR-OPENAPI\ntitle: OpenAPI Contract\nstatus: active\n"
        "protocol: openapi\ncontainer: CNT-API\nspecification_file: src/api/openapi.yaml\n---\n# OpenAPI\n",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        # Shared symbol across CMP-API and unrelated standalone CNT-WORKER keeps BOTH (never drops CNT-WORKER)
        assert set(resolve_blast_radius_targets(conn, "SharedClient")) == {"CMP-API", "CNT-WORKER"}
        # File under CMP-API suppresses its owning parent CNT-API
        assert resolve_blast_radius_targets(conn, "src/api/handler.py") == ["CMP-API"]
        # OpenAPI spec file matched by both CMP-API (src/api/**) and CTR-OPENAPI keeps BOTH
        assert resolve_blast_radius_targets(conn, "src/api/openapi.yaml") == ["CMP-API", "CTR-OPENAPI"]
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# C4 (#45 #4): context -c CTR-* / -f <contract.md> and context -c DOM-*
# ---------------------------------------------------------------------------


def test_c4_context_contract_and_domain_expand_components_contracts_and_capabilities(tmp_path: Path) -> None:
    """eidos context -c CTR-* (and -f contract.md) and -c DOM-* expand bound components, contracts, capabilities, and invariants."""
    # 1. Live repo check: CTR-EIDOS-CLI returns CNT-EIDOS-CLI, CMP-CLI-APP, capabilities, invariants, and governing policy
    live_idx = get_architectural_index()
    sl_cli_ctr = live_idx.get_tiered_context_slice(component="CTR-EIDOS-CLI", tier="guardrails", use_semantic=False)
    cli_comp_ids = {c["id"] for c in sl_cli_ctr.components}
    assert "CNT-EIDOS-CLI" in cli_comp_ids
    assert "CMP-CLI-APP" in cli_comp_ids
    assert any(c["id"] == "CTR-EIDOS-CLI" for c in sl_cli_ctr.contracts)
    assert sl_cli_ctr.capabilities
    assert sl_cli_ctr.invariants

    # 2. Synthetic repo with DOM-BILLING -> CAP-CHARGE -> (CMP-CHARGE, CTR-BILLING) and CNT-WEB consuming CTR-BILLING
    repo = tmp_path / "c4_repo"
    eidos_dir = _bootstrap_repo(repo)
    _write(repo / "src" / "billing" / "charge.py", "def charge_card() -> bool:\n    return True\n")
    _write(repo / "src" / "web" / "app.py", "def checkout() -> None:\n    pass\n")
    _write(
        eidos_dir / "domains" / "billing" / "domain.md",
        "---\ntype: product/domain\nid: DOM-BILLING\ntitle: Billing\nstatus: active\nclassification: core\n---\n# Billing\n",
    )
    _write(
        eidos_dir / "architecture" / "containers" / "billing.md",
        "---\ntype: tech/container\nid: CNT-BILLING\ntitle: Billing Service\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/billing\ndomain: DOM-CORE\n"
        "contracts:\n  provides:\n    - CTR-BILLING\n---\n# Billing Service\n",
    )
    _write(
        eidos_dir / "architecture" / "components" / "charge.md",
        "---\ntype: tech/component\nid: CMP-CHARGE\ntitle: Charge Engine\nstatus: active\n"
        "container: CNT-BILLING\ndomain: DOM-CORE\nsource_path: src/billing/charge.py\n---\n# Charge\n",
    )
    _write(
        eidos_dir / "architecture" / "containers" / "web.md",
        "---\ntype: tech/container\nid: CNT-WEB\ntitle: Web Frontend\nstatus: active\n"
        "container_type: web_app\nruntime: Python\nsource_path: src/web\ndomain: DOM-CORE\n"
        "contracts:\n  consumes:\n    - CTR-BILLING\n---\n# Web\n",
    )
    _write(
        eidos_dir / "architecture" / "contracts" / "billing.md",
        "---\ntype: tech/contract\nid: CTR-BILLING\ntitle: Billing API\nstatus: active\n"
        "protocol: openapi\ncontainer: CNT-BILLING\nspecification_file: src/billing/charge.py\n---\n# Billing API\n",
    )
    _write(
        eidos_dir / "domains" / "billing" / "capabilities" / "charge.md",
        "---\ntype: product/capability\nid: CAP-CHARGE\ntitle: Charge Card\ndomain: DOM-BILLING\nstatus: active\n"
        "technical:\n  components:\n    - CMP-CHARGE\n  contracts:\n    - CTR-BILLING\n"
        "  invariants:\n    - id: INV-CHARGE-IDEMPOTENT\n      rule: Charges must be idempotent.\n"  # eidos:fixture
        "---\n# Charge Card\n",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)

        # -c DOM-BILLING records domain, expands CAP-CHARGE -> CMP-CHARGE, and expands CAP-CHARGE --implements--> CTR-BILLING
        sl_dom = idx.get_tiered_context_slice(component="DOM-BILLING", tier="guardrails", use_semantic=False)
        assert "CMP-CHARGE" in {c["id"] for c in sl_dom.components}
        assert "CTR-BILLING" in {c["id"] for c in sl_dom.contracts}
        assert "CAP-CHARGE" in {c["id"] for c in sl_dom.capabilities}
        assert "INV-CHARGE-IDEMPOTENT" in {i["id"] for i in sl_dom.invariants}  # eidos:fixture

        # -c CTR-BILLING expands provider CNT-BILLING, spec-file owner CMP-CHARGE, consumer CNT-WEB, and CAP-CHARGE
        sl_ctr = idx.get_tiered_context_slice(component="CTR-BILLING", tier="deep", use_semantic=False)
        ctr_comps = {c["id"] for c in sl_ctr.components}
        assert {"CNT-BILLING", "CMP-CHARGE", "CNT-WEB"} <= ctr_comps
        assert "CAP-CHARGE" in {c["id"] for c in sl_ctr.capabilities}
        assert "INV-CHARGE-IDEMPOTENT" in {i["id"] for i in sl_ctr.invariants}  # eidos:fixture

        # -f eidos/architecture/contracts/billing.md yields the same bindings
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
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# C5 (#45 #5): Memory Markdown sanitization (nested generics, angle-bracket
# titles, multiline HTML, inline ~~~tilde~~~ spans, idempotency)
# ---------------------------------------------------------------------------


def test_c5_memory_markdown_sanitization_generics_multiline_html_tildes_and_titles(tmp_path: Path) -> None:
    """Memory creation and sanitization cleanly pass SpecValidator on nested generics, HTML titles, multiline HTML, and inline tilde spans."""
    repo = tmp_path / "c5_repo"
    eidos_dir = _bootstrap_repo(repo)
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
        assert sanitize_memory_markdown_body(san) == san  # idempotency
        rendered = _render_memory_body_from_sections(
            "Title <T>",
            san,
            sanitize_memory_markdown_body("Why <U>"),
            extra_sections=[("Notes <V>", san)],
            why_heading="Why <W>",
        )
        errs = _validate_mem_body(rendered)
        assert errs == [], f"Validation failed for {sample!r}: {errs}"

    # 3. Linear-time O(N) guarantee on adversarial backslash / dotted-tag / repeated-tag inputs (Wave F C5)
    import sys
    import time

    from eidos.core.lifecycle.memory.format import _escape_raw_html_outside_code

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
    assert rep_out.endswith("<a!")
    assert rep_out.startswith(r"\<a!")

    # Backtick-run ReDoS (previously O(N^3) in _INLINE_CODE_SPAN_RE) stays strictly O(N)
    bt_payload = "`" * 20_000 + "<a!>"
    t0 = time.perf_counter()
    bt_out = _escape_raw_html_outside_code(bt_payload)
    assert time.perf_counter() - t0 < budget_s
    assert bt_out == "`" * 20_000 + r"\<a!>"
    assert _escape_raw_html_outside_code("`` `<div>` `` and <span>") == r"`` `<div>` `` and \<span>"


# ---------------------------------------------------------------------------
# C23 (#45 #7): Stale embedding rejection in overlaps & model integrity checks
# ---------------------------------------------------------------------------


def test_c23_stale_overlaps_fallback_and_corrupt_semantic_model_detection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stale/mismatched embeddings fall back to BM25 in overlaps; corrupt/truncated model files never report model_ready=True."""
    # Part A: Memory overlaps reject stale spec_embeddings & wrong model_id
    repo = tmp_path / "c23_repo"
    eidos_dir = _bootstrap_repo(repo)
    mem = add_memory(
        eidos_dir,
        title="Database pool timeout warning",
        category="feedback",
        summary="Database pool timeout causes transaction rollback.",
        guidance="Keep connection pool timeout above 30s.",
        use_semantic=False,
        today=date(2026, 12, 1),
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()
        db_vec = pack_embedding_f32([1.0, 0.0, 0.0, 0.0])
        sync_spec_embeddings(conn, eidos_dir, force=True, encode_fn=lambda texts: [db_vec for _ in texts])
        assert _load_normalized_spec_embeddings(conn) is not None

        # Wrong model_id -> rejected (returns None -> BM25 fallback)
        with conn:
            conn.execute("UPDATE spec_embeddings SET model_id = 'other/model' WHERE entity_id = ?;", (mem["id"],))
        assert _load_normalized_spec_embeddings(conn) is None
        with conn:
            conn.execute("UPDATE spec_embeddings SET model_id = ? WHERE entity_id = ?;", (HARRIER_MODEL_ID, mem["id"]))
        assert _load_normalized_spec_embeddings(conn) is not None

        # Update memory in place without re-running semantic sync -> embed_sha256 changes -> stale -> returns None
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

        # _audit_overlaps_for_active_memories cleanly falls back to BM25 instead of using stale vector
        dups, spec_ovs = _audit_overlaps_for_active_memories(
            conn,
            [{"id": mem["id"], "title": "Redis cache TTL rule", "summary": "Always set explicit Redis cache TTL."}],
            use_semantic=True,
        )
        assert dups == [] and spec_ovs == []
    finally:
        idx.close()

    # Part B: Corrupt / truncated model artifacts never report model_ready=True or state="ready"
    monkeypatch.setattr(
        sem_model,
        "is_semantic_runtime_available",
        lambda: {"onnxruntime": True, "tokenizers": True, "numpy": True, "available": True},
    )
    import eidos.core.index.semantic as sem_pkg

    monkeypatch.setattr(
        sem_pkg,
        "is_semantic_runtime_available",
        lambda: {"onnxruntime": True, "tokenizers": True, "numpy": True, "available": True},
    )

    # 1. Garbage bytes without .manifest.json (corrupt tokenizer.json & >=16-byte garbage .onnx)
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

    # 2. Provisioned dir with .manifest.json: truncating OR overwriting .onnx_data or .onnx or tokenizer.json fails verification
    payloads = {
        "config.json": b'{"hidden_size": 1024}',
        "tokenizer.json": b'{"version": "1.0"}',
        "tokenizer_config.json": b'{"pad_token": "<|endoftext|>"}',
        "onnx/model_quantized.onnx": b"quant-onnx-bytes",
        "onnx/model_quantized.onnx_data": b"quant-weight-bytes-0123456789",
    }
    manifest = {k: (len(v), hashlib.sha256(v).hexdigest()) for k, v in payloads.items()}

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

    # Truncate .onnx_data -> rejected
    weights_path = prov_dir / "onnx" / "model_quantized.onnx_data"
    weights_path.write_bytes(b"short")
    assert _detect_installed_variant(prov_dir) is None

    # Restore exact size with tampered bytes and bumped mtime -> SHA-256 mismatch -> rejected
    weights_path.write_bytes(b"X" * len(payloads["onnx/model_quantized.onnx_data"]))
    st_w = weights_path.stat()
    os.utime(weights_path, ns=(st_w.st_atime_ns, st_w.st_mtime_ns + 1_000_000))
    assert _detect_installed_variant(prov_dir) is None

    # Restore weights, corrupt .manifest.json (non-JSON, non-dict, directory, missing entry, bad size) -> rejected
    weights_path.write_bytes(payloads["onnx/model_quantized.onnx_data"])
    (prov_dir / ".manifest.json").write_bytes(b"{corrupt")
    assert _detect_installed_variant(prov_dir) is None
    assert sem_model._is_tokenizer_ready(prov_dir) is False
    (prov_dir / ".manifest.json").write_bytes(b"[]")
    assert _detect_installed_variant(prov_dir) is None
    (prov_dir / ".manifest.json").write_bytes(b'{"config.json": {"size": 1}}')
    assert _detect_installed_variant(prov_dir) is None
    (prov_dir / ".manifest.json").write_bytes(b'{"onnx/model_quantized.onnx": {"size": true}}')
    assert _detect_installed_variant(prov_dir) is None
    (prov_dir / ".manifest.json").unlink()
    (prov_dir / ".manifest.json").mkdir()
    assert _detect_installed_variant(prov_dir) is None
    (prov_dir / ".manifest.json").rmdir()

    # Non-dict JSON in tokenizer.json -> rejected
    bad_tok_dir = tmp_path / "bad_tok_dir"
    (bad_tok_dir / "onnx").mkdir(parents=True)
    (bad_tok_dir / "tokenizer.json").write_text("[]", encoding="utf-8")
    assert sem_model._is_tokenizer_ready(bad_tok_dir) is False

    # _is_valid_onnx_protobuf across empty, wire_type 0/1/5, missing graph, truncated length, and missing file
    pb_dir = tmp_path / "pb_checks"
    pb_dir.mkdir()
    assert sem_model._is_valid_onnx_protobuf(pb_dir / "missing.onnx") is False
    empty_pb = pb_dir / "empty.onnx"
    empty_pb.write_bytes(b"")
    assert sem_model._is_valid_onnx_protobuf(empty_pb) is False
    no_graph_pb = pb_dir / "no_graph.onnx"
    # field 1 varint (ir_version=7), field 3 fixed64, field 4 fixed32 — valid framing but no graph field #7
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

    # 3. Without .manifest.json, a real Harrier-sized .onnx paired with truncated .onnx_data or truncated tokenizer.json is rejected
    legacy_dir = tmp_path / "legacy_harrier"
    (legacy_dir / "onnx").mkdir(parents=True)
    # Build valid protobuf padded to exact HARRIER_ARTIFACT_MANIFEST['onnx/model_quantized.onnx'][0]
    target_onnx_size = HARRIER_ARTIFACT_MANIFEST["onnx/model_quantized.onnx"][0]
    # Field 7 (graph, wire_type 2): tag=0x3a, 3-byte varint length -> payload fills exact target_onnx_size
    payload_len = target_onnx_size - 4
    varint_len = sem_model._encode_varint(payload_len)
    assert len(varint_len) == 3
    fake_harrier_onnx = bytes([0x3A]) + varint_len + (b"\x00" * payload_len)
    assert len(fake_harrier_onnx) == target_onnx_size
    (legacy_dir / "onnx" / "model_quantized.onnx").write_bytes(fake_harrier_onnx)
    (legacy_dir / "onnx" / "model_quantized.onnx_data").write_bytes(b"truncated")
    (legacy_dir / "tokenizer.json").write_text("{}", encoding="utf-8")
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


# ---------------------------------------------------------------------------
# C24 (#45 #8): fuse_hybrid_rrf accepted-rank counter & L2 doc normalization
# ---------------------------------------------------------------------------


def test_c24_rrf_accepted_rank_and_query_semantic_doc_normalization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """fuse_hybrid_rrf increments semantic_rank only on accepted unique hits, and query_semantic_embeddings/sync L2-normalize stored vectors."""
    # 1. Sub-tau_min entries and duplicates in both lex and sem inputs must NOT inflate ranks
    lex_inputs = [
        {"id": "LEX-1", "rank": -5.0},
        {"id": "LEX-1", "rank": -4.0},  # duplicate lex hit skipped
        {"id": "HIGH-2", "rank": -3.0},
    ]
    sem_inputs = [
        {"id": "LOW-1", "semantic_score": 0.20},
        {"id": "LOW-2", "semantic_score": 0.30},
        {"id": "HIGH-1", "semantic_score": 0.95},
        {"id": "HIGH-1", "semantic_score": 0.96},  # duplicate updates score without incrementing rank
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

    # 2. Unnormalized, zero-norm, and NaN stored document vectors in SQLite yield safe cosine scores in BOTH NumPy & stdlib paths
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        ensure_cache_schema(conn)
        with conn:
            conn.executemany(
                "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) "
                "VALUES (?, 'tech/component', ?, 'active', 'DOM-CORE', 'eidos/a.md', '{}');",
                [("CMP-BIG", "Big Vec"), ("CMP-ZERO", "Zero Vec"), ("CMP-NAN", "NaN Vec")],
            )
            unnorm_blob = struct.pack("<4f", 7.0, 0.0, 0.0, 0.0)
            zero_blob = struct.pack("<4f", 0.0, 0.0, 0.0, 0.0)
            nan_blob = struct.pack("<4f", float("nan"), 0.0, 0.0, 0.0)
            conn.executemany(
                "INSERT INTO spec_embeddings (entity_id, content_sha256, model_id, embedding) VALUES (?, ?, ?, ?);",
                [
                    ("CMP-BIG", "s1", HARRIER_MODEL_ID, unnorm_blob),
                    ("CMP-ZERO", "s2", HARRIER_MODEL_ID, zero_blob),
                    ("CMP-NAN", "s3", HARRIER_MODEL_ID, nan_blob),
                ],
            )
        q_blob = pack_embedding_f32([1.0, 0.0, 0.0, 0.0])

        # NumPy path
        hits_np = query_semantic_embeddings(conn, q_blob, limit=5, tau_min=0.5)
        assert len(hits_np) == 1 and hits_np[0]["id"] == "CMP-BIG"
        assert -1.0 <= hits_np[0]["semantic_score"] <= 1.0
        assert hits_np[0]["semantic_score"] == 1.0
        assert query_semantic_embeddings(conn, q_blob, limit=0) == []

        # Stdlib fallback path (including active_only=True)
        orig_find_spec = importlib.util.find_spec
        monkeypatch.setattr(
            importlib.util,
            "find_spec",
            lambda name, *a, **k: None if name == "numpy" else orig_find_spec(name, *a, **k),
        )
        hits_py = query_semantic_embeddings(conn, q_blob, limit=5, tau_min=0.5, active_only=True)
        assert len(hits_py) == 1 and hits_py[0]["id"] == "CMP-BIG"
        assert hits_py[0]["semantic_score"] == 1.0
    finally:
        conn.close()

    # 3. sync_spec_embeddings normalizes unnormalized vectors returned by custom encode_fn before persisting
    repo = tmp_path / "c24_sync_repo"
    eidos_dir = _bootstrap_repo(repo)
    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        sconn = idx._get_connection()
        raw_unnorm = struct.pack("<4f", 3.0, 4.0, 0.0, 0.0)
        sync_spec_embeddings(sconn, eidos_dir, force=True, encode_fn=lambda texts: [raw_unnorm for _ in texts])
        row = sconn.execute("SELECT embedding FROM spec_embeddings LIMIT 1;").fetchone()
        assert row is not None
        vals = unpack_embedding_f32(bytes(row["embedding"]))
        norm = sum(v * v for v in vals) ** 0.5
        assert abs(norm - 1.0) < 1e-5
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# C25 (#45 #9): Case-insensitive execute_incoming_references & limit <= 0
# guard in execute_fts_query
# ---------------------------------------------------------------------------


def test_c25_incoming_refs_case_insensitive_and_fts_nonpositive_limit() -> None:
    """execute_incoming_references resolves entity IDs case-insensitively and execute_fts_query returns [] on limit <= 0."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        ensure_cache_schema(conn)
        with conn:
            conn.executemany(
                "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) VALUES (?, ?, ?, 'active', 'DOM-CORE', ?, '{}');",
                [
                    ("CNT-API", "tech/container", "API Container", "eidos/api.md"),
                    ("CMP-AUTH", "tech/component", "API Auth", "eidos/auth.md"),
                    ("CMP-BILL", "tech/component", "API Billing", "eidos/bill.md"),
                ],
            )
            conn.executemany(
                "INSERT INTO specs_fts (entity_id, title, jtbd_or_rule, body_text, keywords, symbols) VALUES (?, ?, '', 'API service', '', '');",
                [("CNT-API", "API Container"), ("CMP-AUTH", "API Auth"), ("CMP-BILL", "API Billing")],
            )
            conn.executemany(
                "INSERT INTO edges (source_id, target_id, rel_type, provenance, evidence) VALUES (?, 'CNT-API', 'depends_on', 'declared_spec', 'spec');",
                [("CMP-AUTH",), ("CMP-BILL",)],
            )

        upper_refs = execute_incoming_references(conn, "CNT-API")
        lower_refs = execute_incoming_references(conn, "cnt-api")
        mixed_refs = execute_incoming_references(conn, "CnT-aPi")
        assert len(upper_refs) == 2
        assert lower_refs == upper_refs
        assert mixed_refs == upper_refs

        # execute_fts_query returns [] for limit=-1 and limit=0 (not N - 1)
        assert len(execute_fts_query(conn, "API", limit=5, use_semantic=False)) == 3
        assert execute_fts_query(conn, "API", limit=0, use_semantic=False) == []
        assert execute_fts_query(conn, "API", limit=-1, use_semantic=False) == []
        assert execute_fts_query(conn, "API", limit=-5, use_semantic=False) == []
    finally:
        conn.close()
