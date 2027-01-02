"""Tests for Eidos Living Web Portal data generation, C4 diagrams, UI/governance views, and live SSE/drift."""

from __future__ import annotations

import os
import re
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

import orjson
import pytest

from eidos.cli.main import app
from eidos.portal.assets import PORTAL_HTML_TEMPLATE
from eidos.portal.generator import get_portal_data
from tests._helpers import init_git_repo, inv_id

# Single-file portal bundle budget: 5 MiB uncompressed (DLT-2026-041, INV-PORTAL-AIR-GAPPED-BUNDLE).
PORTAL_BUNDLE_BUDGET_BYTES = 5 * 1024 * 1024


def test_portal_data_generation(live_portal_data):
    """Verify portal data model synthesis across living specifications (INV-LIVING-PORTAL-VISUALIZATION, INV-PORTAL-ZERO-NODE-DEP, INV-W3C-DTCG-COMPLIANCE)."""
    data = live_portal_data

    ov = data["overview"]
    assert ov["total_specs"] >= 30
    assert ov["valid_specs"] == ov["total_specs"]
    assert ov["is_clean"] is True
    assert ov["components_count"] >= 5
    assert ov["deltas_count"] >= 9

    # Containers verification
    comp_ids = {c["id"] for c in data["components"]}
    assert "CNT-EIDOS-CORE" in comp_ids
    assert "CNT-EIDOS-CLI" in comp_ids
    assert "CNT-EIDOS-PLUGIN" in comp_ids
    assert "CNT-EIDOS-PORTAL" in comp_ids
    assert "CNT-EIDOS-DOCS" in comp_ids

    # Design systems, UI components, clients, flows, and screens verification
    assert ov["design_systems_count"] >= 1
    assert ov["ui_components_count"] >= 3
    assert ov["screens_count"] >= 6
    assert ov["clients_count"] >= 1
    assert ov["flows_count"] >= 2
    assert ov["explorations_count"] >= 1

    clt_ids = {c["id"] for c in data["clients"]}
    assert "CLT-WEB-PORTAL" in clt_ids

    flow_ids = {f["id"] for f in data["flows"]}
    assert "FLOW-PORTAL-EXPLORATION" in flow_ids
    assert "FLOW-CLI-SERVE-AND-BROWSE" in flow_ids

    uic_ids = {u["id"] for u in data["ui_components"]}
    assert "UIC-PORTAL-SHELL" in uic_ids
    assert "UIC-PORTAL-SIDEBAR" in uic_ids
    assert "UIC-PORTAL-METRIC-CARD" in uic_ids

    scr_ids = {s["id"] for s in data["screens"]}
    assert "SCR-PORTAL-HOME" in scr_ids
    assert "SCR-PORTAL-BUSINESS" in scr_ids
    assert "SCR-PORTAL-DESIGN" in scr_ids
    assert "SCR-PORTAL-ARCHITECTURE" in scr_ids
    assert "SCR-PORTAL-DELTAS" in scr_ids
    assert "SCR-PORTAL-CATALOG" in scr_ids

    # Mermaid diagrams verification
    assert data["diagrams"]["c4_context"].startswith("graph TD")
    assert data["diagrams"]["c4_containers"].startswith("graph TD")
    assert "CNT_EIDOS_CORE" in data["diagrams"]["c4_containers"]
    assert "CNT_EIDOS_PORTAL" in data["diagrams"]["c4_containers"]

    # C4 Level 3 Component Whitebox diagrams verification
    c4_components = data["diagrams"]["c4_components"]
    assert isinstance(c4_components, dict)
    assert len(c4_components) >= 5
    for cid in ["CNT-EIDOS-CORE", "CNT-EIDOS-CLI", "CNT-EIDOS-PORTAL", "CNT-EIDOS-PLUGIN"]:
        assert cid in c4_components
        assert c4_components[cid].startswith("graph TD")
        assert cid.replace("-", "_") in c4_components[cid]

    # Deltas status tracking
    deltas = data["deltas"]
    assert "applied" in deltas
    assert len(deltas["applied"]) >= 8


def test_portal_reading_ergonomics():
    """Verify reading-friendly design system tokens and prose reading ergonomics (INV-PORTAL-READING-ERGONOMICS)."""
    # 1. Verify W3C tokens in tokens.json
    tokens_path = Path("eidos/design/systems/core/tokens.json")
    tokens = orjson.loads(tokens_path.read_bytes())

    prose_tokens = tokens["typography"]["prose"]
    assert prose_tokens["body"]["$value"] == "16px"
    assert prose_tokens["line_height"]["$value"] == "1.75"
    assert prose_tokens["measure"]["$value"] == "90ch"
    assert prose_tokens["h1"]["$value"] == "30px"
    assert prose_tokens["h2"]["$value"] == "22px"

    # 2. Verify pre-compiled portal bundle includes reading ergonomics styles
    assert "prose-reading" in PORTAL_HTML_TEMPLATE
    assert "prose-measure" in PORTAL_HTML_TEMPLATE
    assert "spec-heading" in PORTAL_HTML_TEMPLATE


def test_c4_level2_container_hierarchy_and_connections(live_portal_data):
    """Verify C4 Level 2 Container Diagram hierarchy, tiers, and inter-container connections (INV-PORTAL-C4-CONTAINER-HIERARCHY)."""
    data = live_portal_data
    c4_containers = data["diagrams"]["c4_containers"]

    # 1. System Boundary and Tiers Hierarchy Verification
    assert "SYS_BOUNDARY" in c4_containers
    assert "System Boundary:" in c4_containers
    assert "SUB_TIER_PRESENTATION" in c4_containers
    assert "Tier 1: Presentation &amp; Interface Layer" in c4_containers
    assert "SUB_TIER_EXTENSIBILITY" in c4_containers
    assert "Tier 2: Extensibility &amp; Agent Integration Layer" in c4_containers
    assert "SUB_TIER_CORE" in c4_containers
    assert "Tier 3: Core Domain &amp; Specification Engine" in c4_containers
    assert "SUB_TIER_PERSISTENCE" in c4_containers
    assert "Tier 4: Knowledge Graph &amp; Persistence Layer" in c4_containers

    # 2. Component Tier Classifications in Data Model
    comps_by_id = {c["id"]: c for c in data["components"]}
    assert comps_by_id["CNT-EIDOS-CLI"]["tier"] == "tier_presentation"
    assert comps_by_id["CNT-EIDOS-PORTAL"]["tier"] == "tier_presentation"
    assert comps_by_id["CNT-EIDOS-DOCS"]["tier"] == "tier_presentation"
    assert comps_by_id["CNT-EIDOS-PLUGIN"]["tier"] == "tier_extensibility"
    assert comps_by_id["CNT-EIDOS-CORE"]["tier"] == "tier_core"
    assert comps_by_id["CNT-EIDOS-INDEX"]["tier"] == "tier_persistence"

    # 3. Explicit Inter-Container Connections Verification
    assert 'CNT_EIDOS_CLI -->|"In-Process Python API"| CNT_EIDOS_CORE' in c4_containers
    assert 'CNT_EIDOS_CLI -->|"Queries &amp; Stores Data"| CNT_EIDOS_INDEX' in c4_containers
    assert 'CNT_EIDOS_CLI -->|"In-Process Python API"| CNT_EIDOS_PLUGIN' in c4_containers
    assert (
        'CNT_EIDOS_CLI -->|"REST HTTP • Eidos Living Web Portal HTTP Interface Contract"| CNT_EIDOS_PORTAL'
        in c4_containers
    )
    assert 'CNT_EIDOS_PORTAL -->|"In-Process Python API"| CNT_EIDOS_CORE' in c4_containers
    assert 'CNT_EIDOS_PORTAL -->|"Queries &amp; Stores Data"| CNT_EIDOS_INDEX' in c4_containers
    assert (
        'CNT_EIDOS_DOCS -->|"REST HTTP • Eidos Living Web Portal HTTP Interface Contract"| CNT_EIDOS_PORTAL'
        in c4_containers
    )
    assert 'CNT_EIDOS_PLUGIN -->|"In-Process Python API"| CNT_EIDOS_CORE' in c4_containers
    assert 'CNT_EIDOS_INDEX -->|"In-Process Python API"| CNT_EIDOS_CORE' in c4_containers

    # 4. External Actors & System Context Boundaries dynamically derived
    assert 'PER_AUTONOMOUS_AGENT ==>|"Runs CLI Commands"| CNT_EIDOS_CLI' in c4_containers
    c4_context = data["diagrams"]["c4_context"]
    assert "Git CLI / Subprocess" in c4_context
    assert "CLI Subshell / JSON" in c4_context


def test_portal_bundle_size_budget():
    """INV-PORTAL-AIR-GAPPED-BUNDLE: the embedded single-file bundle stays within the 5 MiB uncompressed budget."""
    size = len(PORTAL_HTML_TEMPLATE.encode("utf-8"))
    assert size <= PORTAL_BUNDLE_BUDGET_BYTES, f"portal bundle is {size} bytes (budget {PORTAL_BUNDLE_BUDGET_BYTES})"


def test_portal_promoted_components_invariants_decisions_and_explorations(tmp_path: Path, live_portal_data):
    """Verify promoted component resolution, container/component invariants, decisions, delta affects/blast_radius, and exploration normalization."""
    data = live_portal_data

    # 1. Container responsibility/summary and internal components on CNT-EIDOS-CORE (no bare ref stubs)
    core_container = next(c for c in data["components"] if c["id"] == "CNT-EIDOS-CORE")
    assert core_container.get("responsibility") or core_container.get("summary")
    internal_comps = core_container["internal_components"]
    assert all(ic.get("id") is not None for ic in internal_comps), (
        "No bare {'ref': ...} stub with id=None should remain"
    )
    parser_entries = [ic for ic in internal_comps if ic.get("id") == "CMP-SPEC-PARSER"]
    assert len(parser_entries) == 1

    # 2. Invariants extracted into data["invariants"]
    inv_ids = {inv["id"] for inv in data["invariants"]}
    assert "INV-PORTAL-ZERO-NODE-DEP" in inv_ids
    assert "INV-LIVING-PORTAL-VISUALIZATION" in inv_ids

    # 3. Architectural decisions extracted into data["decisions"]
    decision_ids = {d["id"] for d in data["decisions"]}
    assert "DEC-SYS-ZERO-AI-SUBSTRATE" in decision_ids
    assert "DEC-ARCH-CENTRALIZED-HYBRID-C4" in decision_ids
    assert len(data["decisions"]) >= 4

    # 4. Deltas preserve affects and blast_radius
    all_deltas = (
        data["deltas"]["proposed"]
        + data["deltas"]["in_review"]
        + data["deltas"]["approved"]
        + data["deltas"]["applied"]
        + data["deltas"]["rejected"]
    )
    dlt_054 = next((d for d in all_deltas if d["id"] == "DLT-2026-054"), None)
    assert dlt_054 is not None
    assert "containers" in dlt_054["affects"]
    assert "impacted_containers" in dlt_054["blast_radius"]

    # 5. Live explorations normalize resulting_deltas and findings
    exp_002 = next((e for e in data["explorations"] if e["id"] == "EXP-2026-002"), None)
    assert exp_002 is not None
    assert exp_002["resulting_deltas"] == ["DLT-2026-011"]
    assert exp_002["decision"]["resulting_deltas"] == ["DLT-2026-011"]

    exp_006 = next((e for e in data["explorations"] if e["id"] == "EXP-2026-006"), None)
    assert exp_006 is not None
    assert exp_006["status"] == "adopted"
    assert exp_006["resulting_deltas"] == ["DLT-2026-047"]

    # 6. Synthetic fixture: verify container-level invariants, bottom-up promoted component attachment, and top-level resulting_deltas/findings
    eidos_dir = tmp_path / "eidos"
    (eidos_dir / "architecture" / "containers").mkdir(parents=True)
    (eidos_dir / "architecture" / "components").mkdir(parents=True)
    (eidos_dir / "explorations").mkdir(parents=True)

    cnt_inv_id = "INV-" + "CNT-SYNTH-001"
    cmp_inv_id = "INV-" + "CMP-SYNTH-001"
    (eidos_dir / "architecture" / "containers" / "api.md").write_text(
        "---\n"
        "id: CNT-TEST-API\n"
        "type: tech/container\n"
        "title: Test API Container\n"
        "container_type: service\n"
        "runtime: python\n"
        "invariants:\n"
        f"  - id: {cnt_inv_id}\n"
        "    rule: Container must validate requests.\n"
        "    test_binding: tests/test_portal.py::test_portal_data_generation\n"
        "---\n"
        "# Test API\n\n"
        "## Architectural Boundary\n"
        "Serves test traffic.\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "auth.md").write_text(
        "---\n"
        "id: CMP-TEST-AUTH\n"
        "type: tech/component\n"
        "title: Auth Component\n"
        "container: CNT-TEST-API\n"
        "source_path: src/eidos/portal/generator.py\n"
        "invariants:\n"
        f"  - id: {cmp_inv_id}\n"
        "    rule: Tokens must be verified.\n"
        "    test_binding: tests/test_portal.py::test_portal_data_generation\n"
        "decisions:\n"
        "  - id: DEC-CMP-TEST-001\n"
        "    title: Stateless Tokens\n"
        "    decision: Use signed tokens.\n"
        "---\n"
        "# Auth Component\n\n"
        "## Responsibility\n"
        "Authenticates callers.\n",
        encoding="utf-8",
    )
    (eidos_dir / "explorations" / "exp-test.md").write_text(
        "---\n"
        "id: EXP-TEST-006\n"
        "type: product/exploration\n"
        "title: Synthetic Spike\n"
        "status: adopted\n"
        "decision:\n"
        "  outcome: adopted\n"
        "  resulting_deltas:\n"
        "    - DLT-2026-030\n"
        "    - DLT-2026-031\n"
        "    - DLT-2026-032\n"
        "---\n"
        "# Synthetic Spike\n\n"
        "## Core Hypothesis\n"
        "Validate synthetic spike hypothesis.\n\n"
        "## Findings & Learnings\n"
        "Finding A and Finding B confirmed.\n",
        encoding="utf-8",
    )

    syn_data = get_portal_data(eidos_dir)
    syn_cnt = syn_data["components"][0]
    assert syn_cnt["responsibility"] == "Serves test traffic."
    assert len(syn_cnt["internal_components"]) == 1
    syn_sub = syn_cnt["internal_components"][0]
    assert syn_sub["id"] == "CMP-TEST-AUTH"
    assert syn_sub["responsibility"] == "Authenticates callers."
    assert syn_sub["title"] == "Auth Component"
    assert len(syn_sub["invariants"]) == 1
    assert len(syn_sub["decisions"]) == 1

    syn_inv_ids = {i["id"] for i in syn_data["invariants"]}
    assert cnt_inv_id in syn_inv_ids
    assert cmp_inv_id in syn_inv_ids

    syn_dec_ids = {d["id"] for d in syn_data["decisions"]}
    assert "DEC-CMP-TEST-001" in syn_dec_ids

    syn_exp = syn_data["explorations"][0]
    assert syn_exp["hypothesis"] == "Validate synthetic spike hypothesis."
    assert syn_exp["findings"] == "Finding A and Finding B confirmed."
    assert syn_exp["decision"]["learnings"] == "Finding A and Finding B confirmed."
    assert syn_exp["decision"]["outcome"] == "adopted"
    assert syn_exp["resulting_deltas"] == ["DLT-2026-030", "DLT-2026-031", "DLT-2026-032"]
    assert syn_exp["decision"]["resulting_deltas"] == ["DLT-2026-030", "DLT-2026-031", "DLT-2026-032"]


def test_dlt_2026_074_portal_genericity_and_complete_extraction(tmp_path):
    """Verify DLT-2026-074: product/system & tech/architecture support, nested policy invariants, product DEC-* decisions, tokens.manifest & extends, dynamic external_systems C4 context, and dict internal_containers # eidos:fixture."""
    eidos_dir = tmp_path / "eidos"
    (eidos_dir / "policies").mkdir(parents=True)
    (eidos_dir / "domains" / "billing" / "capabilities").mkdir(parents=True)
    (eidos_dir / "architecture" / "containers").mkdir(parents=True)
    (eidos_dir / "design" / "systems" / "brand").mkdir(parents=True)

    (eidos_dir / "system.md").write_text(
        """---
type: product/system
id: SYS-ACME
title: Acme Cloud
---
# Acme Cloud
""",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "system-architecture.md").write_text(
        """---
type: tech/architecture
id: ARCH-ACME
title: Acme Cloud Architecture
c4_context:
  actors: []
  external_systems:
    - name: Stripe Gateway
      role: Processes card charges
      protocol: external_saas
---
# Acme Cloud Architecture
""",
        encoding="utf-8",
    )
    (eidos_dir / "policies" / "pol-sec.md").write_text(
        """---
type: product/policy
id: POL-SEC-01
title: Security Policy
category: security
invariants:
  - id: INV-POL-NESTED-01
    rule: All traffic uses TLS 1.3
    test_binding: tests/test_sec.py::test_tls
decisions:
  - id: DEC-POL-01
    title: Mandate TLS 1.3
    decision: Use TLS 1.3 everywhere
    rationale: Modern cipher suites
---
# Security Policy
""",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "billing" / "domain.md").write_text(
        """---
type: product/domain
id: DOM-BILLING
title: Billing Domain
decisions:
  - id: DEC-DOM-01
    title: Ledger Double Entry
    decision: Use immutable double-entry ledger
    rationale: Auditability
---
# Billing Domain

## Domain Vision
Manage subscriptions
""",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "billing" / "capabilities" / "invoicing.md").write_text(
        """---
type: product/capability
id: CAP-BILL-01
title: Invoicing
domain: DOM-BILLING
decisions:
  - id: DEC-CAP-01
    title: PDF Generation
    decision: Render invoices asynchronously
    rationale: Avoid blocking checkout
---
# Invoicing
""",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "db.md").write_text(
        """---
type: tech/container
id: CNT-DB
title: Database Service
container_type: database
runtime: PostgreSQL
contracts:
  provides:
    - CTR-DB
---
# Database Service
""",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "api.md").write_text(
        """---
type: tech/container
id: CNT-API
title: API Service
container_type: service
runtime: Go
source_path: cmd/api
contracts:
  consumes:
    - CTR-DB
---
# API Service
""",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "systems" / "brand" / "tokens.json").write_text(
        '{"color": {"brand": {"primary": {"$value": "#ff0055", "$type": "color"}}}}',
        encoding="utf-8",
    )
    (eidos_dir / "design" / "systems" / "brand" / "system.md").write_text(
        """---
type: design/system
id: DS-BRAND
title: Brand System
extends: DS-BASE
tokens:
  manifest: eidos/design/systems/brand/tokens.json
---
# Brand System
""",
        encoding="utf-8",
    )

    pdata = get_portal_data(eidos_dir)
    assert pdata["overview"]["system_id"] == "SYS-ACME"
    assert pdata["overview"]["system_title"] == "Acme Cloud"

    inv_ids = {i["id"] for i in pdata["invariants"]}
    assert "INV-POL-NESTED-01" in inv_ids

    dec_ids = {d["id"] for d in pdata["decisions"]}
    assert {"DEC-POL-01", "DEC-DOM-01", "DEC-CAP-01"}.issubset(dec_ids)

    ds = pdata["design_systems"][0]
    assert ds["id"] == "DS-BRAND"
    assert ds["extends"] == "DS-BASE"
    assert ds["tokens"]["color"]["brand"]["primary"]["$value"] == "#ff0055"

    c4_ctx = pdata["diagrams"]["c4_context"]
    assert "Stripe Gateway" in c4_ctx
    assert "Processes card charges" in c4_ctx
    assert "EXT_GIT" not in c4_ctx
    assert "EXT_IDE" not in c4_ctx

    c4_cnt = pdata["diagrams"]["c4_components"]["CNT-API"]
    assert "peer_CNT_DB" in c4_cnt


def test_portal_mermaid_diagram_generators_and_asset_fallbacks(tmp_path, monkeypatch):
    """Cover portal/generator.py Mermaid state/sequence/journey helpers, C4 container/component edge cases,
    and portal/assets.py fallback branches."""  # eidos:fixture
    import eidos.portal.assets as portal_assets
    from eidos.portal.generator import (
        _extract_or_generate_flow_mermaid,
        _generate_c4_component_mermaid,
        _generate_c4_containers_mermaid,
        _generate_screen_state_mermaid,
    )

    # 1. _generate_screen_state_mermaid: empty, states-only (no transitions), and full transitions
    empty_state = _generate_screen_state_mermaid("SCR-1", [], [])
    assert "[*] --> SCR_1" in empty_state
    states_only = _generate_screen_state_mermaid(
        "SCR-1",
        [{"name": "Idle", "description": "Waiting"}, "Loaded"],
        [],
    )
    assert "stateDiagram-v2" in states_only and "Idle --> Loaded" in states_only
    with_trans = _generate_screen_state_mermaid(
        "SCR-1",
        ["Idle", "Submitted"],
        [{"from_state": "Idle", "to_state": "Submitted", "action": "click_submit"}],
    )
    assert "Idle --> Submitted: click_submit" in with_trans

    # 2. _extract_or_generate_flow_mermaid: explicit mermaid block, empty steps, cross_client sequenceDiagram, user_journey flowchart
    explicit = _extract_or_generate_flow_mermaid("FLOW-1", "user_journey", [], "```mermaid\ngraph LR\n  A --> B\n```")
    assert "A --> B" in explicit
    assert "Start --> End" in _extract_or_generate_flow_mermaid("FLOW-1", "user_journey", [], "")

    seq_diag = _extract_or_generate_flow_mermaid(
        "FLOW-SEQ",
        "cross_client",
        [
            {"step": 1, "client": "CLT-WEB", "title": "Login", "action": "POST /auth"},
            {"step": 2, "client": "CNT-API", "title": "Verify", "action": "200 OK"},
        ],
        "",
    )
    assert "sequenceDiagram" in seq_diag and "POST /auth" in seq_diag and "200 OK" in seq_diag

    journey_diag = _extract_or_generate_flow_mermaid(
        "FLOW-JRN",
        "user_journey",
        [
            {"step": 1, "title": "Open Screen", "screen": "screens/home.md", "action": "x" * 35},
            {"step": 2, "title": "Done"},
        ],
        "",
    )
    assert "flowchart LR" in journey_diag and "Home" in journey_diag and "..." in journey_diag

    # 3. _generate_c4_containers_mermaid & _generate_c4_component_mermaid edge branches
    c4_cnts = _generate_c4_containers_mermaid(
        [
            {
                "id": "CNT-WEB",
                "title": "Web App",
                "container_type": "web_app",
                "runtime": "TypeScript",
                "dependencies": {
                    "internal_containers": ["CNT-API", "CNT-WORKER", "CNT-LIB-RS", "CNT-LIB-GO", "CNT-LIB-TS"]
                },
            },
            {
                "id": "CNT-API",
                "title": "API",
                "container_type": "service",
                "runtime": "Python",
                "dependencies": {"internal_containers": ["CNT-DB"], "external_services": ["S3 Storage"]},
            },
            {
                "id": "CNT-WORKER",
                "title": "Worker",
                "container_type": "worker",
                "runtime": "Python",
                "dependencies": {},
            },
            {
                "id": "CNT-LIB-RS",
                "title": "Rust Core",
                "container_type": "library",
                "runtime": "Rust",
                "dependencies": {},
            },
            {
                "id": "CNT-LIB-GO",
                "title": "Go SDK",
                "container_type": "sdk",
                "runtime": "Go",
                "dependencies": {},
            },
            {
                "id": "CNT-LIB-TS",
                "title": "TS SDK",
                "container_type": "package",
                "runtime": "TypeScript",
                "dependencies": {},
            },
            {
                "id": "CNT-DB",
                "title": "Database",
                "container_type": "database",
                "runtime": "PostgreSQL",
                "dependencies": {},
            },
        ],
        personas=[
            {"id": "PER-PM", "title": "PM", "role": "Product Manager", "archetype": "human_lead"},
            {"id": "PER-OPS", "title": "Ops", "role": "SRE", "archetype": "operator"},
        ],
    )
    assert (
        "In-Process Rust API" in c4_cnts and "In-Process Go API" in c4_cnts and "In-Process TypeScript API" in c4_cnts
    )

    c4_empty_cmp = _generate_c4_component_mermaid(
        {"id": "CNT-EMPTY", "title": "Empty", "internal_components": []},
        [{"id": "CNT-EMPTY", "title": "Empty"}],
    )
    assert "Core Logic" in c4_empty_cmp

    # 4. portal/assets.py FileNotFoundError fallback paths
    def _raise_fnf(_subpath=""):
        raise FileNotFoundError("simulated missing asset")

    monkeypatch.setattr(portal_assets, "get_assets_path", _raise_fnf)
    fake_pkg = tmp_path / "fake_portal_pkg"
    (fake_pkg / "frontend" / "public").mkdir(parents=True)
    (fake_pkg / "frontend" / "dist").mkdir(parents=True)
    (fake_pkg / "frontend" / "public" / "favicon.svg").write_text("<svg>fallback</svg>", encoding="utf-8")
    (fake_pkg / "frontend" / "dist" / "index.html").write_text("<html>fallback</html>", encoding="utf-8")
    monkeypatch.setattr(portal_assets, "__file__", str(fake_pkg / "assets.py"))
    monkeypatch.setattr(portal_assets, "_CACHED_HTML_BUNDLE_BYTES", None)
    assert portal_assets._load_portal_favicon() == "<svg>fallback</svg>"
    assert portal_assets._load_portal_html_template() == "<html>fallback</html>"
    assert portal_assets._get_portal_html_bundle_bytes()[0] == b"<html>fallback</html>"


def test_dlt_2026_085_portal_graph_derived_affects_and_blast_radius(tmp_path: Path) -> None:
    """DLT-2026-085 (# eidos:fixture): Verify get_portal_data derives delta affects and blast_radius
    (including invariants_to_enforce) dynamically from mutations[].target_* and the living spec graph."""
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.portal.generator import get_portal_data

    repo = tmp_path / "portal_graph_ws"
    init_repository(repo, title="Portal Graph System")
    eidos_dir = repo / "eidos"

    src_core = repo / "src" / "core"
    src_core.mkdir(parents=True, exist_ok=True)
    (src_core / "target.py").write_text("def target_fn():\n    return 1\n", encoding="utf-8")
    (src_core / "caller.py").write_text(
        "from core.target import target_fn\n\ndef caller_fn():\n    return target_fn()\n",
        encoding="utf-8",
    )

    (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "containers" / "core.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CORE\n"
        "title: Core\n"
        "container_type: library\n"
        "runtime: Python 3.12\n"
        "source_path: src/core\n"
        "invariants:\n"
        "  - id: INV-CNT-001\n"
        "    rule: Container invariant.\n"
        "    test_binding: tests/test_core.py::test_cnt\n"
        "---\n"
        "# Core\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "target.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-TARGET\n"
        "title: Target\n"
        "container: CNT-CORE\n"
        "source_path: src/core/target.py\n"
        "invariants:\n"
        "  - id: INV-CMP-001\n"
        "    rule: Target invariant.\n"
        "    test_binding: tests/test_core.py::test_cmp\n"
        "---\n"
        "# Target\n\n## Responsibility\nDirect mutation target.\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "caller.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-CALLER\n"
        "title: Caller\n"
        "container: CNT-CORE\n"
        "source_path: src/core/caller.py\n"
        "---\n"
        "# Caller\n\n## Responsibility\nCalls CMP-TARGET.\n",
        encoding="utf-8",
    )

    (eidos_dir / "deltas" / "dlt-2026-099.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-099\n"
        "title: Mutate Target Component\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: refactor\n"
        "  motivation: Test graph-derived affects and blast_radius\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CMP-TARGET\n"
        "---\n"
        "# Mutate Target\n",
        encoding="utf-8",
    )

    data = get_portal_data(eidos_dir)
    dlt = next(d for d in data["deltas"]["proposed"] if d["id"] == "DLT-2026-099")
    assert dlt["affects"]["components"] == ["CMP-TARGET"]
    assert "CNT-CORE" in dlt["blast_radius"]["impacted_containers"]
    assert "CMP-CALLER" in dlt["blast_radius"]["impacted_components"]
    assert "INV-CMP-001" in dlt["blast_radius"]["invariants_to_enforce"]
    assert "INV-CNT-001" in dlt["blast_radius"]["invariants_to_enforce"]


def test_portal_live_drift_sse_c4_context_and_screen_hydration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, live_portal_data, cli_runner: Any
):
    """Verify INV-PORTAL-LIVE-DRIFT-SSE:
    - _compute_eidos_mtime_snapshot tracks governed src/ and tests/ trees alongside eidos/
    - _get_cached_drift fails closed (is_clean=False, drift_detected=True, error=...) on exceptions
    - GET /api/events streams text/event-stream SSE status frames on initial connect and live src/ edits
    - _generate_c4_context_mermaid formats {name, role, protocol} external_systems dicts cleanly
    - get_portal_data hydrates screen bodies, repo-relative schema_errors, and exploration exit_criteria/recommendations
    """
    import eidos.cli.portal_commands as portal_cmd_mod
    import eidos.vcs.drift as drift_mod
    from eidos.portal.generator import (
        _extract_exploration_fields,
        _generate_c4_context_mermaid,
        _to_repo_rel_posix,
    )
    from eidos.portal.server import (
        EidosPortalHandler,
        PortalThreadingHTTPServer,
        _compute_eidos_mtime_snapshot,
    )

    assert _compute_eidos_mtime_snapshot(tmp_path / "missing_eidos") == (0, 0, 0)
    assert _to_repo_rel_posix("./eidos/system.md", tmp_path.resolve()) == "eidos/system.md"
    assert (
        _to_repo_rel_posix(Path("/nonexistent_outside_root/x.md"), tmp_path.resolve())
        == "/nonexistent_outside_root/x.md"
    )

    ec_dict, f_dict, rec_dict = _extract_exploration_fields(
        {"exit_criteria": {"max_duration": "2d", "benchmark": "<50ms"}},
        "## Outcome & Learnings\n* *Recommendation*: Adopt chunked static export.\n* Zero regressions observed.\n",
        {},
        "adopted",
        [],
        "",
    )
    assert isinstance(ec_dict, dict) and ec_dict["max_duration"] == "2d"
    assert f_dict == "Zero regressions observed."
    assert rec_dict == "Adopt chunked static export."

    ec_list, _, rec_inline = _extract_exploration_fields(
        {"exit_criteria": ["p95 < 10ms"]},
        "* *Recommendation*: Keep strict mode.\n",
        {},
        "",
        ["DLT-2026-999"],
        "Fast",
    )
    assert ec_list == ["p95 < 10ms"]
    assert rec_inline == "Keep strict mode."

    # 1. Governed src/ and tests/ mtime snapshot invalidation
    ws = tmp_path / "live_ws"
    (ws / "eidos" / "explorations").mkdir(parents=True)
    (ws / "eidos" / "domains" / "core" / "capabilities").mkdir(parents=True)
    (ws / "eidos" / "architecture" / "containers").mkdir(parents=True)
    (ws / "src" / "pkg").mkdir(parents=True)
    (ws / "tests").mkdir(parents=True)
    inv_live_uncov = inv_id("PORTAL-LIVE-UNCOV")
    inv_live_orphan = inv_id("PORTAL-LIVE-ORPHAN")
    (ws / "eidos" / "system.md").write_text(
        '---\ntype: product/system\nid: SYS-LIVE-001\ntitle: "Live WS"\nstatus: active\n---\n# Live\n',
        encoding="utf-8",
    )
    (ws / "eidos" / "domains" / "core" / "domain.md").write_text(
        '---\ntype: product/domain\nid: DOM-LIVE\ntitle: "Live Domain"\nstatus: active\n---\n# Domain\n',
        encoding="utf-8",
    )
    (ws / "eidos" / "architecture" / "containers" / "live.md").write_text(
        '---\ntype: tech/container\nid: CNT-LIVE\ntitle: "Live Container"\nstatus: active\n'
        'container_type: service\nruntime: "Python 3.12"\ndomain: DOM-LIVE\nsource_path: src/pkg\n---\n# Live\n',
        encoding="utf-8",
    )
    (ws / "eidos" / "domains" / "core" / "capabilities" / "live-cap.md").write_text(
        f'---\ntype: product/capability\nid: CAP-LIVE-001\ntitle: "Live Cap"\nstatus: active\ndomain: DOM-LIVE\n'
        f"technical:\n  containers:\n    - CNT-LIVE\n  invariants:\n    - id: {inv_live_uncov}\n"
        f'      rule: "Must track live drift invariants."\n'
        f'      test_binding: "tests/test_mod.py::test_missing_live_binding"\n---\n# Live Cap\n',
        encoding="utf-8",
    )
    (ws / "eidos" / "explorations" / "exp-001.md").write_text(
        '---\ntype: product/exploration\nid: EXP-LIVE-001\ntitle: "Spike"\nstatus: adopted\n'
        'hypothesis: "Test SSE"\ndecision:\n  outcome: adopted\n  resulting_deltas:\n    - DLT-2026-001\n'
        '  learnings: "SSE works"\n---\n# Spike\n\n## 1. Scope\n* *Exit Criteria*: Sub-second drift push.\n\n'
        "## 4. Exit Criteria\n* Zero hanging daemon threads.\n",
        encoding="utf-8",
    )
    src_file = ws / "src" / "pkg" / "mod.py"
    test_file = ws / "tests" / "test_mod.py"
    src_file.write_text("VALUE = 1\n", encoding="utf-8")
    test_file.write_text(f"def test_v():\n    # {inv_live_orphan}\n    assert True\n", encoding="utf-8")
    init_git_repo(ws, commit_msg="init live ws")

    snap0 = _compute_eidos_mtime_snapshot(ws / "eidos")
    time.sleep(0.01)
    src_file.write_text("VALUE = 22\n", encoding="utf-8")
    snap1 = _compute_eidos_mtime_snapshot(ws / "eidos")
    assert snap1 != snap0

    time.sleep(0.01)
    test_file.write_text(f"def test_v():\n    # {inv_live_orphan}\n    assert 1 == 1\n", encoding="utf-8")
    snap2 = _compute_eidos_mtime_snapshot(ws / "eidos")
    assert snap2 != snap1
    (ws / "src" / "unmapped_live.py").write_text("EXTRA = 1\n", encoding="utf-8")

    # 2. _get_cached_drift fails closed on error & GET /api/events streams live SSE updates
    prev_eidos_dir = EidosPortalHandler.eidos_dir
    EidosPortalHandler.eidos_dir = ws / "eidos"
    EidosPortalHandler._cached_drift_key = None
    EidosPortalHandler._cached_drift_res = None

    httpd = PortalThreadingHTTPServer(("127.0.0.1", 0), EidosPortalHandler)
    port = httpd.server_address[1]
    srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    srv_thread.start()
    try:
        # Initial SSE frame via ?once=1
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/events?once=1", timeout=5) as sse_res:
            assert sse_res.status == 200
            assert "text/event-stream" in (sse_res.headers.get("Content-Type") or "")
            raw_sse = sse_res.read().decode("utf-8")
            assert "event: status" in raw_sse
            data_lines = [ln[6:] for ln in raw_sse.splitlines() if ln.startswith("data: ")]
            assert len(data_lines) == 1
            first_event = orjson.loads(data_lines[0])
            assert "version" in first_event and "drift" in first_event
            first_drift = first_event["drift"]
            assert first_drift["workflow_mode"] == "direct"
            assert "src/pkg/mod.py" in first_drift["changed_files"]
            assert "src/unmapped_live.py" in first_drift["unmapped_files"]
            assert inv_live_uncov in first_drift["uncovered_invariants"]
            assert any(
                o["invariant_id"] == inv_live_orphan and "test_mod.py" in o["test_id"]
                for o in first_drift["orphan_invariants"]
            )

        # Streaming SSE update when governed src/ file mutates (?max_events=2)
        def _mutate_src_soon() -> None:
            time.sleep(0.25)
            src_file.write_text("VALUE = 333\n", encoding="utf-8")

        mut_thread = threading.Thread(target=_mutate_src_soon, daemon=True)
        mut_thread.start()
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/events?max_events=2", timeout=5) as sse_stream:
            stream_body = sse_stream.read().decode("utf-8")
            frames = [ln[6:] for ln in stream_body.splitlines() if ln.startswith("data: ")]
            assert len(frames) == 2
            ev0 = orjson.loads(frames[0])
            ev1 = orjson.loads(frames[1])
            assert ev1["version"] != ev0["version"]

        # Fail-closed drift verification when detect_drift raises
        def _boom(*_a, **_kw):
            raise RuntimeError("simulated git failure")

        monkeypatch.setattr(drift_mod, "detect_drift", _boom)
        EidosPortalHandler._cached_drift_key = None
        EidosPortalHandler._cached_drift_res = None
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/drift", timeout=5) as drift_res:
            drift_json = orjson.loads(drift_res.read())
            assert drift_json["is_clean"] is False
            assert drift_json["drift_detected"] is True
            assert "simulated git failure" in drift_json.get("error", "")
            assert "summary_markdown" not in drift_json
    finally:
        httpd.shutdown()
        httpd.server_close()
        EidosPortalHandler.eidos_dir = prev_eidos_dir

    # 3. C4 Level 1 external_systems dict & string formatting without Python reprs
    c4_ctx = _generate_c4_context_mermaid(
        [{"id": "PER-USER", "title": "End User", "role": "Customer"}],
        "SYS-CTX-001",
        "Context Demo",
        [
            None,
            "",
            {
                "name": "Stripe Billing",
                "role": "Payment Gateway",
                "protocol": "HTTPS Webhook",
            },
            "Legacy Mainframe",
        ],
    )
    assert "{'name':" not in c4_ctx
    assert "Stripe Billing" in c4_ctx
    assert "Payment Gateway" in c4_ctx
    assert "HTTPS Webhook" in c4_ctx
    assert "Legacy Mainframe" in c4_ctx

    # 4. Exploration exit_criteria/recommendation extraction & Screen body hydration
    ws_portal = get_portal_data(ws / "eidos")
    exp = ws_portal["explorations"][0]
    assert exp["exit_criteria"]
    assert "Sub-second drift push." in exp["exit_criteria"]
    assert "DLT-2026-001" in exp["recommendation"]

    live_portal = live_portal_data
    assert len(live_portal["screens"]) >= 6
    assert all(isinstance(s.get("body"), str) and len(s["body"]) > 20 for s in live_portal["screens"])
    assert any(e.get("exit_criteria") for e in live_portal["explorations"])
    assert any(e.get("recommendation") for e in live_portal["explorations"])
    for err_key in live_portal["validation"]["schema_errors"]:
        assert not Path(err_key).is_absolute()

    # 5. CLI portal serve/build path validation & serve_cmd delegation
    missing_dir = tmp_path / "does_not_exist_eidos"
    res_bad_serve = cli_runner.invoke(app, ["portal", "serve", "--path", str(missing_dir)])
    assert res_bad_serve.exit_code == 1
    res_bad_build = cli_runner.invoke(app, ["portal", "build", "--path", str(missing_dir)])
    assert res_bad_build.exit_code == 1

    served_args: list[tuple[Path, str, int, bool]] = []
    monkeypatch.setattr(
        portal_cmd_mod,
        "run_portal_server",
        lambda eidos_dir, host, port, open_browser: served_args.append((eidos_dir, host, port, open_browser)),
    )
    res_ok_serve = cli_runner.invoke(
        app,
        ["portal", "serve", "--path", str(ws / "eidos"), "--host", "127.0.0.1", "--port", "3123"],
    )
    assert res_ok_serve.exit_code == 0, res_ok_serve.output
    assert len(served_args) == 1 and served_args[0][2] == 3123


def test_portal_human_readable_ui_and_slug_free_diagrams(live_portal_data):
    """Verify INV-PORTAL-HUMAN-READABLE-UI: slug-free, jargon-free portal UI bundle, humanized invariants, and human-readable Mermaid labels with stable component-ID-derived node IDs."""
    from eidos.portal.mermaid import (
        _extract_or_generate_flow_mermaid,
        _generate_c4_component_mermaid,
        _generate_screen_state_mermaid,
        _humanize_container_type,
        _humanize_protocol,
        _humanize_token,
    )

    # 1. Unit checks for mermaid humanization helpers and backward-compatible optional kwargs
    assert _humanize_token("") == ""
    assert _humanize_token("mobile_drawer_open") == "Mobile Drawer Open"
    assert _humanize_token("CMP-PORTAL-ASSETS") == "Portal Assets"
    assert _humanize_token("http_json") == "HTTP JSON"
    assert _humanize_container_type("web_app") == "Web App"
    assert _humanize_container_type("custom_daemon") == "Custom Daemon"
    assert _humanize_protocol("python_protocol") == "Python API"
    assert _humanize_protocol("rest_http") == "REST HTTP"
    assert _humanize_protocol("other", "NATS JetStream") == "NATS JetStream"
    assert _humanize_protocol("grpc_stream") == "Grpc Stream"

    # Component diagram fallback without contracts kwarg + with contracts kwarg
    sample_comp = {
        "id": "CNT-SAMPLE",
        "title": "Sample Service",
        "dependencies": {"internal_containers": ["CNT-PEER"]},
        "contracts": {"provides": ["CTR-SAMPLE-API"], "consumes": []},
        "internal_components": [
            {
                "id": "CMP-SAMPLE-ENGINE",
                "title": "SampleEngine",
                "responsibility": "Processes requests cleanly.",
                "file_path": "src/sample/engine.py",
                "contracts_provided": ["CTR-SAMPLE-API"],
                "contracts_consumed": [],
            },
            {
                "title": "Fallback Module",
                "responsibility": "Handles fallback without explicit ID.",
                "contracts_provided": [],
                "contracts_consumed": [],
            },
        ],
    }
    comp_mermaid_no_kwarg = _generate_c4_component_mermaid(
        sample_comp,
        [{"id": "CNT-PEER", "title": "Peer Service"}],
    )
    assert "mod_CMP_SAMPLE_ENGINE[" in comp_mermaid_no_kwarg
    assert "<b>Sample Engine</b>" in comp_mermaid_no_kwarg
    assert "src/sample/engine.py" not in comp_mermaid_no_kwarg
    assert "CMP-SAMPLE-ENGINE" not in comp_mermaid_no_kwarg
    assert "CNT-PEER" not in comp_mermaid_no_kwarg
    assert "Peer Service" in comp_mermaid_no_kwarg
    assert "CTR-SAMPLE-API" not in comp_mermaid_no_kwarg
    assert "Sample API" in comp_mermaid_no_kwarg

    comp_mermaid_with_contracts = _generate_c4_component_mermaid(
        sample_comp,
        [{"id": "CNT-PEER", "title": "Peer Service"}],
        contracts=[{"id": "CTR-SAMPLE-API", "title": "Sample HTTP Interface", "protocol": "rest_http"}],
    )
    assert "Sample HTTP Interface" in comp_mermaid_with_contracts
    assert "Interface Contract" in comp_mermaid_with_contracts

    # Screen state Mermaid uses readable state aliases
    state_diagram = _generate_screen_state_mermaid(
        "SCR-SAMPLE",
        [
            {"name": "mobile_drawer_open", "description": "Drawer visible"},
            "ready_state",
        ],
        [],
    )
    assert 'state "Mobile Drawer Open" as mobile_drawer_open' in state_diagram
    assert 'state "Ready State" as ready_state' in state_diagram

    # Flow Mermaid resolves client & screen titles and falls back gracefully when lookup maps are omitted
    seq_steps = [
        {"step": 1, "client": "CLT-WEB-PORTAL", "title": "Browse", "action": "Open overview"},
        {"step": 2, "client": "CLT-CLI", "title": "Serve", "action": "Start portal"},
    ]
    flow_seq_resolved = _extract_or_generate_flow_mermaid(
        "FLOW-TEST",
        "cross_client",
        seq_steps,
        "",
        clients_by_id={"CLT-WEB-PORTAL": "Web Living Documentation Portal"},
    )
    assert "participant CLT_WEB_PORTAL as Web Living Documentation Portal" in flow_seq_resolved
    assert "participant CLT_CLI as CLI" in flow_seq_resolved

    journey_steps = [
        {"step": 1, "title": "Inspect", "screen": "eidos/design/clients/web-portal/screens/portal-home.md"},
        {"step": 2, "title": "Review"},
    ]
    flow_jrn_resolved = _extract_or_generate_flow_mermaid(
        "FLOW-JRN",
        "user_journey",
        journey_steps,
        "",
        screens_by_id={"portal-home": "Portal Overview Screen"},
    )
    assert "Portal Overview Screen" in flow_jrn_resolved
    assert "[portal-home]" not in flow_jrn_resolved

    flow_jrn_fallback = _extract_or_generate_flow_mermaid("FLOW-JRN", "user_journey", journey_steps, "")
    assert "Portal Home" in flow_jrn_fallback

    # 2. Live repository get_portal_data() verification
    data = live_portal_data
    c4_context = data["diagrams"]["c4_context"]
    assert "SYS[" in c4_context
    assert "SYS-EIDOS" not in c4_context

    c4_containers = data["diagrams"]["c4_containers"]
    assert "CNT_EIDOS_PORTAL[" in c4_containers
    assert "Web App" in c4_containers
    assert "CLI App" in c4_containers
    assert "web_app" not in c4_containers
    assert "cli_app" not in c4_containers
    assert "[CTR-EIDOS-PORTAL]" not in c4_containers
    assert "<b>CNT-EIDOS-PORTAL</b>" not in c4_containers

    portal_l3 = data["diagrams"]["c4_components"]["CNT-EIDOS-PORTAL"]
    assert "mod_CMP_PORTAL_ASSETS[" in portal_l3
    assert "mod_CMP_PORTAL_GENERATOR[" in portal_l3
    assert "Level 2 Container: CNT-EIDOS-PORTAL" not in portal_l3
    assert "<b>CMP-PORTAL-ASSETS</b>" not in portal_l3

    # Every live Level 3 diagram omits literal backticks and raw internal IDs inside visible labels
    raw_inline_re = re.compile(
        r"\b(?:SYS|DOM|CAP|POL|PER|INV|DEC|CNT|CMP|CTR|DS|CLT|SCR|UIC|FLOW|DLT|EXP)-[A-Z0-9_-]+\b"
    )
    for cid, diag in data["diagrams"]["c4_components"].items():
        for lbl in re.findall(r'"([^"]+)"', diag):
            assert "`" not in lbl, f"Backtick leaked in c4_components[{cid}]: {lbl}"
            assert not raw_inline_re.search(lbl), f"Raw Eidos ID leaked in c4_components[{cid}]: {lbl}"

    # Live flow diagrams (including explicit [mermaid] blocks) resolve CLT-* and SCR-* IDs to human titles
    flows_by_id = {f["id"]: f for f in data.get("flows", [])}
    assert "SCR-PORTAL-HOME" not in flows_by_id["FLOW-PORTAL-EXPLORATION"]["mermaid"]
    assert "SCR-PORTAL-CATALOG" not in flows_by_id["FLOW-PORTAL-EXPLORATION"]["mermaid"]
    assert "Portal Executive Dashboard" in flows_by_id["FLOW-PORTAL-EXPLORATION"]["mermaid"]
    assert "CLT-WEB-PORTAL" not in flows_by_id["FLOW-CLI-SERVE-AND-BROWSE"]["mermaid"]
    assert "Web Living Documentation Portal" in flows_by_id["FLOW-CLI-SERVE-AND-BROWSE"]["mermaid"]

    # Invariants have humanized titles and resolved source_title
    invariants = data["invariants"]
    assert invariants
    for inv in invariants:
        assert not str(inv.get("title", "")).startswith("INV-"), f"Raw INV title leaked: {inv}"
        assert inv.get("source_title"), f"Missing source_title on invariant: {inv}"
        assert not str(inv.get("source_title", "")).startswith(("POL-", "CAP-", "CNT-", "CMP-"))

    # 3. Compiled air-gapped portal bundle excludes removed slugs and technical jargon
    for banned in (
        "SCR-PORTAL-BUSINESS",
        "DDD Strategic Layer",
        "SSE Live Stream",
        "POL-002 Traceability",
        "1\u20132 Hop Graph BFS",
        "Zero ADR Policy",
        "Recursive W3C Token Tree",
        "Show More Deltas",
        "Inspect Raw YAML",
        "Synthesizing Living Specifications...",
    ):
        assert banned not in PORTAL_HTML_TEMPLATE, f"Removed UI copy still present in portal bundle: {banned}"


def test_portal_inspector_full_specification_ergonomics() -> None:
    """Verify INV-PORTAL-INSPECTOR-FULL-SPEC-READING: #c4InspectorDrawer renders uncramped Full Specification prose
    for both containers (CNT-*) and focused internal components (CMP-*) without nested max-h-[360px] scroll traps,
    honors MarkdownRenderer measure='full', exposes 'Open in Full Reader' with mode='reader' into CatalogView/SpecReader,
    and preserves INV-PORTAL-READING-ERGONOMICS and #c4InspectorDrawer hooks."""
    from eidos.portal.assets import get_portal_html_template

    frontend_src = Path(__file__).resolve().parent.parent / "src" / "eidos" / "portal" / "frontend" / "src"
    arch_views_dir = frontend_src / "components" / "views"
    arch_src = "\n".join(
        p.read_text(encoding="utf-8")
        for p in (arch_views_dir / "ArchitectureView.tsx", *sorted((arch_views_dir / "architecture").glob("*.ts*")))
    )
    md_src = (frontend_src / "components" / "ui" / "MarkdownRenderer.tsx").read_text(encoding="utf-8")
    nav_src = (frontend_src / "lib" / "specNav.ts").read_text(encoding="utf-8")
    app_src = (frontend_src / "App.tsx").read_text(encoding="utf-8")

    # 1. No nested max-h-[360px] scroll trap around Full Specification in ArchitectureView
    assert "max-h-[360px]" not in arch_src
    assert 'id="c4InspectorDrawer"' in arch_src
    assert 'measure="full"' in arch_src
    assert "Open in Full Reader" in arch_src
    assert 'mode: "reader"' in arch_src
    assert 'data-focused-component-section="true"' in arch_src

    # 2. MarkdownRenderer honors measure prop while preserving default prose measure
    assert 'measure = "prose"' in md_src
    assert 'measure === "full"' in md_src
    assert "max-w-4xl xl:max-w-5xl" in md_src

    # 3. specNav and App route mode === "reader" to CatalogView / SpecReader
    assert 'mode?: "entity" | "reader"' in nav_src
    assert 'mode === "reader" ? "catalog"' in app_src

    # 4. Compiled air-gapped portal bundle reflects uncramped inspector and preserves ergonomics hooks
    bundle_html = get_portal_html_template()
    assert "c4InspectorDrawer" in bundle_html
    assert "Open in Full Reader" in bundle_html
    assert "Full Specification" in bundle_html
    assert "max-h-[360px]" not in bundle_html
    assert "prose-reading" in bundle_html


def test_portal_c4_fullpage_and_connection_highlighting() -> None:
    """Verify INV-PORTAL-C4-FULLPAGE-AND-CONNECTION-HIGHLIGHT: ArchitectureView provides an in-place z-[45]
    Full-Page zoomed C4 diagram stage (#btnC4FullPage / #btnC4ExitFullPage, 25%-400% zoom) and underscore-safe
    client-side SVG highlighting of component connections (c4Highlight.ts, #c4HighlightSelect, #btnC4FocusMode,
    data-c4-highlight, data-c4-edge-state) under Mermaid securityLevel 'strict' while preserving existing hooks."""
    from eidos.portal.assets import get_portal_html_template

    frontend_src = Path(__file__).resolve().parent.parent / "src" / "eidos" / "portal" / "frontend" / "src"
    arch_views_dir = frontend_src / "components" / "views"
    arch_src = "\n".join(
        p.read_text(encoding="utf-8")
        for p in (arch_views_dir / "ArchitectureView.tsx", *sorted((arch_views_dir / "architecture").glob("*.ts*")))
    )
    hl_src = (frontend_src / "lib" / "c4Highlight.ts").read_text(encoding="utf-8")
    css_src = (frontend_src / "theme" / "theme.css").read_text(encoding="utf-8")
    mermaid_src = (frontend_src / "lib" / "mermaid.ts").read_text(encoding="utf-8")

    # 1. Pure highlight engine exports and underscore-safe edge/node resolution
    for symbol in (
        "parseMermaidEdges",
        "resolveSvgNodeId",
        "matchSvgEdgeEndpoints",
        "restoreC4SvgStyles",
        "applyC4ConnectionHighlight",
        "applyC4BlastRadiusEdges",
        "computeFullPageZoom",
        "data-c4-highlight",
        "data-c4-edge-state",
    ):
        assert symbol in hl_src

    # 2. Full-page z-[45] in-place stage, extended zoom bounds, focus controls, and preserved C4 hooks
    for token in (
        'id="btnC4FullPage"',
        'id="btnC4ExitFullPage"',
        'id="c4HighlightSelect"',
        'id="btnC4FocusMode"',
        'id="c4DiagramStage"',
        'id="c4DiagramContainer"',
        'id="c4ActiveDiagram"',
        'id="c4LevelSwitcher"',
        'id="c4InspectorDrawer"',
        "z-[45]",
        "Highlight on Diagram",
        "Focus Connections",
        "Exit Full Page",
    ):
        assert token in arch_src

    # 3. High-contrast CSS rules for nodes, incoming/outgoing edges, and edge labels
    for cls in (
        ".c4-node-selected",
        ".c4-node-connected",
        ".c4-node-dimmed",
        ".c4-edge-incoming",
        ".c4-edge-outgoing",
        ".c4-edge-dimmed",
        ".c4-edge-label-connected",
        ".c4-edge-label-dimmed",
    ):
        assert cls in css_src

    # 4. Mermaid strict security preserved and compiled bundle updated within budget
    assert 'securityLevel: "strict"' in mermaid_src
    bundle_html = get_portal_html_template()
    for token in (
        "btnC4FullPage",
        "c4HighlightSelect",
        "btnC4FocusMode",
        "data-c4-edge-state",
        "data-c4-highlight",
        "z-[45]",
    ):
        assert token in bundle_html


def test_portal_team_memory_payload_crosslinks_and_empty_state(tmp_path: Path) -> None:
    """Verify INV-PORTAL-TEAM-MEMORY-SURFACE: get_portal_data() emits memories[] (repo-relative paths
    and computed freshness) and isolated non-blocking memory_audit diagnostics for both empty and populated
    catalogs without mutating validation.warnings/is_clean, deduplicates memory bodies across chunked and
    --single-file static exports, exposes live /api/data & /api/overview memory fields, and compiles
    SCR-PORTAL-MEMORY (#/memory), HomeView summary, and inline C4/Domain cross-links into bundle.html.gz."""
    from http.server import HTTPServer

    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.memory import add_memory, archive_memory, promote_memory
    from eidos.portal.assets import get_portal_html_template
    from eidos.portal.builder import build_static_portal
    from eidos.portal.server import EidosPortalHandler

    repo = tmp_path / "portal-memory-repo"
    init_repository(repo, title="Portal Memory Repo")
    eidos_dir = repo / "eidos"

    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "auth.py").write_text("def verify_token() -> bool:\n    return True\n", encoding="utf-8")
    (repo / "tests").mkdir(parents=True, exist_ok=True)
    (repo / "tests" / "test_auth.py").write_text(
        "def test_verify_token() -> None:\n    assert True\n", encoding="utf-8"
    )

    (eidos_dir / "domains" / "core").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "domains" / "core" / "domain.md").write_text(
        "---\n"
        "type: product/domain\n"
        "id: DOM-CORE\n"
        "title: Core Platform Domain\n"
        "classification: core\n"
        "status: active\n"
        "---\n"
        "# Domain: Core Platform\n\n## Domain Vision\nCore platform rules.\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "core" / "capabilities").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "domains" / "core" / "capabilities" / "auth.md").write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-AUTH\n"
        "title: Token Authentication\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "technical:\n"
        "  containers:\n"
        "    - CNT-API\n"
        "  components:\n"
        "    - CMP-AUTH\n"
        "---\n"
        "# Capability: Token Authentication\n",
        encoding="utf-8",
    )
    inv_sec_baseline = inv_id("SEC-BASELINE")
    (eidos_dir / "policies" / "pol-sec.md").write_text(
        "---\n"
        "type: product/policy\n"
        "id: POL-SEC\n"
        "title: Security Baseline Policy\n"
        "category: security\n"
        "severity: blocking\n"
        "status: active\n"
        "invariants:\n"
        f"  - id: {inv_sec_baseline}\n"
        "    rule: All tokens must be signed.\n"
        "    test_binding: tests/test_auth.py::test_verify_token\n"
        "---\n"
        "# Policy: Security Baseline\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "api.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-API\n"
        "title: API Service\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src\n"
        "domain: DOM-CORE\n"
        "---\n"
        "# Container: API Service\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "auth.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-AUTH\n"
        "title: Auth Verifier\n"
        "container: CNT-API\n"
        "status: active\n"
        "source_path: src/auth.py\n"
        "---\n"
        "# Component: Auth Verifier\n\n## Responsibility\nVerifies tokens.\n\n## Public Surface\n* `verify_token()`\n",
        encoding="utf-8",
    )

    init_git_repo(repo, commit_msg="initial")

    # 1. Empty state (N = 0): zero memories, zero warnings, clean audit counters
    empty_data = get_portal_data(eidos_dir)
    assert empty_data["memories"] == []
    assert empty_data["overview"]["memories_count"] == 0
    assert empty_data["overview"]["active_memories_count"] == 0
    assert empty_data["memory_audit"]["total"] == 0
    assert empty_data["memory_audit"]["active"] == 0
    assert empty_data["validation"]["is_clean"] is True
    assert empty_data["validation"]["warnings"] == []

    # 2. Populate fresh, stale, expired, promoted, and archived team memories
    m_fresh = add_memory(
        eidos_dir,
        title="Use real token verifier in auth integration tests",
        category="feedback",
        summary="Run real token verification against temporary keys rather than mocking.",
        guidance="Call verify_token with ephemeral test keys.",
        why="Mocks hid signature expiry parsing regressions.",
        entities=["CNT-API", "CMP-AUTH", "DOM-CORE", "CAP-AUTH"],
        paths=["src/auth.py"],
    )
    m_stale = add_memory(
        eidos_dir,
        title="Legacy cache warmup workaround",
        category="feedback",
        summary="Legacy cache module requires pre-warming before request burst.",
        guidance="Warm cache before tests.",
        entities=["CMP-NONEXISTENT-TARGET"],
        paths=["src/deleted_cache.py"],
    )
    m_expired = add_memory(
        eidos_dir,
        title="Temporary auth migration freeze",
        category="project",
        summary="Hold schema refactors while auth tokens migrate.",
        guidance="Coordinate schema edits with platform team.",
        expires_at="2020-01-01",
    )
    m_promoted = add_memory(
        eidos_dir,
        title="Enforce strict token signing baseline",
        category="feedback",
        summary="All tokens must satisfy the security baseline policy.",
        guidance="Verify against POL-SEC rules.",
    )
    promote_memory(eidos_dir, m_promoted["id"], to_kind="policy", spec_id="POL-SEC", archive=True)

    m_archived = add_memory(
        eidos_dir,
        title="Old staging endpoint pointer",
        category="reference",
        summary="Legacy staging dashboard URL retired after migration.",
        guidance="Retired pointer.",
    )
    archive_memory(eidos_dir, m_archived["id"])

    # 3. Portal payload exports memories & non-blocking memory_audit without mutating validation.warnings
    pdata = get_portal_data(eidos_dir)
    assert pdata["validation"]["is_clean"] is True
    assert pdata["validation"]["warnings"] == []
    assert pdata["validation"]["warning_count"] == 0

    mems_by_id = {m["id"]: m for m in pdata["memories"]}
    assert len(mems_by_id) == 5
    assert pdata["overview"]["memories_count"] == 5
    assert pdata["overview"]["active_memories_count"] == 3

    for m in pdata["memories"]:
        assert not m["path"].startswith("/")
        assert not m["relative_path"].startswith("/")
        assert str(tmp_path) not in m["path"]

    assert mems_by_id[m_fresh["id"]]["freshness"] == "fresh"
    assert set(mems_by_id[m_fresh["id"]]["targets"]["entities"]) == {"CNT-API", "CMP-AUTH", "DOM-CORE", "CAP-AUTH"}
    assert mems_by_id[m_stale["id"]]["freshness"] == "stale"
    assert mems_by_id[m_expired["id"]]["freshness"] == "expired"
    assert mems_by_id[m_promoted["id"]]["status"] == "promoted"
    assert mems_by_id[m_promoted["id"]]["promoted_to"] == "POL-SEC"
    assert mems_by_id[m_promoted["id"]]["is_archived"] is True
    assert mems_by_id[m_archived["id"]]["is_archived"] is True

    audit = pdata["memory_audit"]
    assert audit["total"] == 5
    assert audit["active"] == 3
    assert audit["fresh"] == 1
    assert audit["stale"] == 1
    assert audit["expired"] == 1
    assert audit["promoted"] == 1
    assert audit["archived"] == 1
    assert any(item["id"] == m_stale["id"] for item in audit["stale_memories"])
    assert any(item["id"] == m_expired["id"] for item in audit["expired_memories"])

    # 4. Static exports (chunked default + --single-file) deduplicate memories[].body and emit lazy chunks
    out_chunked = tmp_path / "portal-chunked"
    build_static_portal(eidos_dir, out_chunked, single_file=False)
    chunked_data = orjson.loads((out_chunked / "data.json").read_bytes())
    assert len(chunked_data["memories"]) == 5
    for m in chunked_data["memories"]:
        assert "body" not in m
    chunk_file = out_chunked / "specs" / f"{m_fresh['id']}.json"
    assert chunk_file.exists()
    chunk_json = orjson.loads(chunk_file.read_bytes())
    assert "ephemeral test keys" in chunk_json["body"]

    out_single = tmp_path / "portal-single"
    build_static_portal(eidos_dir, out_single, single_file=True)
    single_html = (out_single / "index.html").read_text(encoding="utf-8")
    assert '"memory_audit":' in single_html
    assert m_fresh["id"] in single_html

    # 5. Live portal server /api/data & /api/overview expose memories and memory_audit
    prev_eidos_dir = EidosPortalHandler.eidos_dir
    EidosPortalHandler.eidos_dir = eidos_dir
    EidosPortalHandler._cache_key = None
    EidosPortalHandler._cached_portal_data = None
    EidosPortalHandler._cached_portal_json_bytes = None
    EidosPortalHandler._cached_portal_gzip_bytes = None
    httpd = HTTPServer(("127.0.0.1", 0), EidosPortalHandler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/data", timeout=5) as resp:
            api_data = orjson.loads(resp.read())
        assert len(api_data["memories"]) == 5
        assert api_data["memory_audit"]["stale"] == 1
        assert api_data["validation"]["warnings"] == []

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/overview", timeout=5) as resp:
            api_overview = orjson.loads(resp.read())
        assert api_overview["memories_count"] == 5
        assert api_overview["active_memories_count"] == 3
    finally:
        httpd.shutdown()
        httpd.server_close()
        EidosPortalHandler.eidos_dir = prev_eidos_dir

    # 6. Compiled air-gapped portal bundle contains MemoryView, HomeView summary, and inline cross-links
    bundle_html = get_portal_html_template()
    for marker in (
        "teamMemoryView",
        "teamMemorySummaryCard",
        "memoryEmptyState",
        "data-entity-memories-strip",
        "Team Operational Memory",
        "tab-memory",
    ):
        assert marker in bundle_html


def test_portal_document_mermaid_rendering() -> None:
    """Verify INV-PORTAL-DOCUMENT-MERMAID-RENDERING: MarkdownRenderer (UIC-PORTAL-READER) extracts
    embedded fenced ```mermaid Markdown blocks at the markdown-it (html: false) token level into
    deterministic .md-mermaid-slot placeholders, preserves untouched DOMPurify SANITIZE_DOM=true and
    FORBID_TAGS (svg/style/button), mounts interactive DocumentMermaidBlock cards post-DOMPurify via
    sibling React portals and one serialized securityLevel='strict' renderMermaidSvg queue shared
    with ArchitectureView, provides modifier-wheel zoom and View Source / Copy / role='alert'
    fallbacks with .md-mermaid-slot CSS resets, and stays within the 5 MiB raw / 2 MiB gzip
    air-gapped bundle budget."""
    import gzip

    from eidos.portal.assets import get_portal_html_template

    frontend_src = Path(__file__).resolve().parent.parent / "src" / "eidos" / "portal" / "frontend" / "src"
    markdown_src = (frontend_src / "lib" / "markdown.ts").read_text(encoding="utf-8")
    mermaid_src = (frontend_src / "lib" / "mermaid.ts").read_text(encoding="utf-8")
    theme_src = (frontend_src / "lib" / "theme.ts").read_text(encoding="utf-8")
    arch_src = (frontend_src / "components" / "views" / "ArchitectureView.tsx").read_text(encoding="utf-8")
    diagram_src = (frontend_src / "components" / "ui" / "MermaidDiagram.tsx").read_text(encoding="utf-8")
    doc_mermaid_src = (frontend_src / "components" / "ui" / "DocumentMermaidBlock.tsx").read_text(encoding="utf-8")
    renderer_src = (frontend_src / "components" / "ui" / "MarkdownRenderer.tsx").read_text(encoding="utf-8")
    css_src = (frontend_src / "theme" / "theme.css").read_text(encoding="utf-8")

    # 1. Token extraction, html: false raw-HTML slot spoofing prevention, and untouched DOMPurify SANITIZE_CONFIG
    for token in (
        "MarkdownMermaidBlock",
        "mermaidBlocks",
        "md-mermaid-slot",
        "data-mermaid-index",
        "html: false",
        "SANITIZE_DOM: true",
        '"svg"',
        '"style"',
        '"button"',
        "`spec-${",
    ):
        assert token in markdown_src

    # 2. Unified serialized strict Mermaid queue shared by ArchitectureView and MermaidDiagram
    for token in (
        "export function renderMermaidSvg",
        'securityLevel: "strict"',
        "dompurifyConfig",
        "timeoutMs",
        "lastInitializedDark",
        "eidos-mermaid-",
        "getConfiguredMermaid",
    ):
        assert token in mermaid_src
    assert "renderMermaidSvg(" in arch_src
    assert "renderMermaidSvg(" in diagram_src

    # 3. Reactive SSR-safe dark mode hook and hardened MermaidDiagram modifier-wheel zoom
    assert "export function useDarkMode" in theme_src
    assert "MutationObserver" in theme_src
    for token in (
        'wheelZoom?: "always" | "modifier"',
        'emptyBehavior?: "fallback" | "error"',
        "hideErrorFallback",
        "ResizeObserver",
        "e.ctrlKey || e.metaKey",
        "useDarkMode",
    ):
        assert token in diagram_src

    # 4. DocumentMermaidBlock card & sibling createPortal mounting in MarkdownRenderer
    for token in (
        'role="figure"',
        'data-document-mermaid="true"',
        'wheelZoom="modifier"',
        'emptyBehavior="error"',
        "hideErrorFallback",
        "View Source",
        "View Diagram",
        'role="alert"',
        "Unable to render diagram.",
    ):
        assert token in doc_mermaid_src
    assert "md-copy-btn" not in doc_mermaid_src
    assert "createPortal(" in renderer_src
    assert "DocumentMermaidBlock" in renderer_src
    assert ".md-mermaid-slot[data-mermaid-index]" in renderer_src

    # 5. Scoped .md-mermaid-slot CSS typography & SVG title cascade resets
    for rule in (
        ".md-mermaid-slot",
        "overflow-wrap: normal",
        "line-height: normal",
        "letter-spacing: normal",
        ".md-mermaid-slot svg .title",
    ):
        assert rule in css_src

    # 6. Compiled air-gapped portal bundle reflects embedded Mermaid rendering within budget
    bundle_html = get_portal_html_template()
    for marker in (
        "md-mermaid-slot",
        "data-mermaid-index",
        "data-document-mermaid",
        "View Source",
        "View Diagram",
        "Unable to render diagram.",
        "Ctrl/",
    ):
        assert marker in bundle_html

    raw_bytes = bundle_html.encode("utf-8")
    gzip_bytes = gzip.compress(raw_bytes)
    assert len(raw_bytes) <= 5 * 1024 * 1024, f"Raw bundle exceeds 5 MiB: {len(raw_bytes)}"
    assert len(gzip_bytes) <= 2048 * 1024, f"Gzipped bundle exceeds 2 MiB: {len(gzip_bytes)}"


def test_portal_docs_reader_decarded_views_and_flow_fullscreen() -> None:
    """Verify INV-PORTAL-DOCS-READER-AND-FLOW-FULLSCREEN: CatalogView defaults to the borderless 3-pane
    Docs Reader (#catalogDocsReader) with deduplicated SpecReader titles, 90ch narrative prose measure,
    and Prev/Next navigation; Business/Deltas/Explorations/Memory views render de-carded lists and
    responsive tables with native <details> disclosures; and DesignView User Flows plus MermaidDiagram
    expose native <dialog> Full Screen expansion (data-flow-fullscreen, #flowFullscreenDialog)."""
    from eidos.portal.assets import get_portal_html_template

    frontend_src = Path(__file__).resolve().parent.parent / "src" / "eidos" / "portal" / "frontend" / "src"
    views_dir = frontend_src / "components" / "views"

    def _read_view_bundle(entry: str, subdir: str) -> str:
        return "\n".join(
            p.read_text(encoding="utf-8") for p in [views_dir / entry, *sorted((views_dir / subdir).glob("*.ts*"))]
        )

    catalog_src = _read_view_bundle("CatalogView.tsx", "catalog")
    reader_src = (frontend_src / "components" / "ui" / "SpecReader.tsx").read_text(encoding="utf-8")
    md_src = (frontend_src / "components" / "ui" / "MarkdownRenderer.tsx").read_text(encoding="utf-8")
    business_src = _read_view_bundle("BusinessView.tsx", "business")
    deltas_src = (frontend_src / "components" / "views" / "DeltasView.tsx").read_text(encoding="utf-8")
    exp_src = (frontend_src / "components" / "views" / "ExplorationsView.tsx").read_text(encoding="utf-8")
    mem_src = (frontend_src / "components" / "views" / "MemoryView.tsx").read_text(encoding="utf-8")
    design_src = _read_view_bundle("DesignView.tsx", "design")
    diagram_src = (frontend_src / "components" / "ui" / "MermaidDiagram.tsx").read_text(encoding="utf-8")
    css_src = (frontend_src / "theme" / "theme.css").read_text(encoding="utf-8")

    # 1. Phase 1: 3-pane borderless Docs Reader & optimal 90ch narrative prose with wide breakouts
    assert 'useState<"reader" | "hierarchy" | "flat">("reader")' in catalog_src
    assert 'id="catalogDocsReader"' in catalog_src
    assert "prevSpec" in reader_src and "nextSpec" in reader_src
    assert "hideLeadingTitle" in md_src
    assert "prose-measure-narrative" in md_src and ".prose-measure-narrative" in css_src
    assert "max-width: 90ch;" in css_src
    assert "md-hide-leading-h1" in md_src and ".md-hide-leading-h1" in css_src

    # 2. Phase 2: De-carded content views, responsive Rules table, Timeline default, native <details>
    assert 'id="businessRulesTable"' in business_src
    assert "portal-disclosure" in business_src
    assert 'useState<"kanban" | "timeline">("timeline")' in deltas_src
    assert "portal-disclosure" in deltas_src
    assert "Open in Full Reader" in exp_src
    assert "data-memory-card" in mem_src
    assert "dialog:modal" in css_src and "overscroll-behavior: contain" in css_src

    # 3. Full-screen flow & Mermaid diagram native <dialog> expansion
    assert "data-flow-fullscreen" in design_src
    assert 'id="flowFullscreenDialog"' in design_src
    assert "showModal" in design_src and "showModal" in diagram_src
    assert "allowFullscreen" in diagram_src
    assert "Expand diagram to full screen" in diagram_src

    # 4. Compiled air-gapped portal bundle reflects all new UI surfaces
    bundle_html = get_portal_html_template()
    for marker in (
        "catalogDocsReader",
        "businessRulesTable",
        "flowFullscreenDialog",
        "data-flow-fullscreen",
        "prose-measure-narrative",
        "Expand diagram to full screen",
    ):
        assert marker in bundle_html


def test_portal_data_resilient_to_concurrent_index_eviction_and_catalog_bypass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression test for sqlite3.ProgrammingError ('Cannot operate on a closed database.') when
    /api/data (get_portal_data) runs concurrently with /api/events or /api/drift delta verification:
    1) _build_spec_catalog_with_invariants and list_specs reuse the shared ArchitecturalIndex via
       bypass_debounce=True instead of calling force_new=True (which closes the live singleton).
    2) Even if another thread explicitly closes/evicts the active ArchitecturalIndex mid-flight,
       get_portal_data never reuses a rotated local sqlite3.Connection across arch_idx calls."""
    import threading

    from eidos.core.index.graph import graph_index as gi
    from eidos.core.lifecycle.catalog import _build_spec_catalog_with_invariants
    from eidos.core.lifecycle.scaffolder import list_specs
    from eidos.portal.generator import get_portal_data

    eidos_dir = tmp_path / "eidos"
    (eidos_dir / "domains" / "billing").mkdir(parents=True)
    (eidos_dir / "design" / "systems" / "acme").mkdir(parents=True)
    (eidos_dir / "memory").mkdir(parents=True)
    (eidos_dir / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-RACE\ntitle: Race Test System\n---\n# Race Test System\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "billing" / "domain.md").write_text(
        "---\ntype: product/domain\nid: DOM-BILLING\ntitle: Billing\n---\n# Billing\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "systems" / "acme" / "system.md").write_text(
        "---\ntype: design/system\nid: DS-ACME\ntitle: Acme Design\nstatus: active\n---\n# Acme Design\n",
        encoding="utf-8",
    )
    (eidos_dir / "memory" / "mem-race-note.md").write_text(
        (
            "---\n"
            "type: agent/memory\n"
            "id: MEM-RACE-NOTE\n"
            "title: Race Memory Note\n"
            "category: feedback\n"
            "status: active\n"
            "summary: Ensure portal memory audit survives concurrent index eviction.\n"
            "verified_at: '2026-11-27'\n"
            "targets:\n"
            "  entities:\n"
            "    - DOM-BILLING\n"
            "---\n"
            "# Race Memory Note\n\n"
            "## Guidance\nKeep concurrent SQLite connections fresh.\n"
        ),
        encoding="utf-8",
    )

    idx = gi.get_architectural_index(eidos_dir=eidos_dir, repo_root=tmp_path, force_new=True)
    gen_before = idx._generation

    # Adding a brand-new spec within the 50ms debounce window must still be visible immediately
    # via _build_spec_catalog_with_invariants and list_specs WITHOUT closing/replacing the singleton.
    (eidos_dir / "domains" / "billing" / "extra.md").write_text(
        "---\ntype: product/domain\nid: DOM-EXTRA\ntitle: Extra Domain\n---\n# Extra Domain\n",
        encoding="utf-8",
    )
    specs_by_id, _ = _build_spec_catalog_with_invariants(eidos_dir)
    assert "DOM-EXTRA" in specs_by_id
    listed_ids = {item["id"] for item in list_specs(eidos_dir)}
    assert "DOM-EXTRA" in listed_ids
    assert gi.get_architectural_index(eidos_dir=eidos_dir, repo_root=tmp_path) is idx
    assert idx._generation == gen_before
    assert not idx._closed

    # Even if another thread forcibly evicts/closes the singleton mid-flight right before
    # arch_idx.get_entities() rotates the thread-local SQLite connection, get_portal_data succeeds.
    orig_get_entities = idx.get_entities
    evicted = False

    def _evicting_get_entities(*args, **kwargs):
        nonlocal evicted
        if not evicted:
            evicted = True
            t = threading.Thread(
                target=lambda: gi.get_architectural_index(
                    eidos_dir=eidos_dir,
                    repo_root=tmp_path,
                    force_new=True,
                )
            )
            t.start()
            t.join()
        return orig_get_entities(*args, **kwargs)

    monkeypatch.setattr(idx, "get_entities", _evicting_get_entities)

    payload = get_portal_data(eidos_dir)
    assert evicted is True
    assert payload["overview"]["system_id"] == "SYS-RACE"
    assert len(payload["design_systems"]) == 1
    assert len(payload["memories"]) == 1
    assert isinstance(payload["edges"], list)
    assert isinstance(payload["governance_health"], dict)

    # Even if eidos/.cache/index.db is deleted externally on POSIX, _get_connection() detects
    # the changed/missing inode and reopens a fresh cache instead of querying an unlinked inode.
    # Windows NTFS forbids unlinking an open SQLite handle (WinError 32).
    if os.name != "nt":
        live_idx = gi.get_architectural_index(eidos_dir=eidos_dir, repo_root=tmp_path)
        live_idx.db_path.unlink()
        reopened_specs, _ = _build_spec_catalog_with_invariants(eidos_dir)
        assert "DOM-EXTRA" in reopened_specs
        assert live_idx.db_path.is_file()


def test_portal_hotspot_payload_and_c4_heatmap_bundle(tmp_path: Path) -> None:
    """INV-PORTAL-C4-HOTSPOT-HEATMAP: portal payload exports enriched hotspots/shadow boundaries without git_cochange edges and bundle stays <= 5 MiB."""
    import gzip

    from eidos.portal.assets import _get_portal_html_bundle_bytes
    from tests.test_hotspots import _build_hotspot_fixture_repo

    repo = tmp_path / "portal_heatmap_repo"
    repo.mkdir()
    eidos_dir = _build_hotspot_fixture_repo(repo, with_git=True)
    payload = get_portal_data(eidos_dir)

    # Top-level edges must stay 100% free of git_cochange edges
    edges = payload["edges"]
    assert all(e.get("type") != "co_changed_with" for e in edges)

    gh = payload["governance_health"]
    hotspots = gh["hotspots"]
    shadows = gh["shadow_boundary_violations"]
    assert len(hotspots) >= 4
    assert all(h.get("title") and h["title"] != h["entity_id"] for h in hotspots)
    assert all(h.get("container_title") and h["container_title"] != h["container_id"] for h in hotspots)
    assert len(shadows) == 1
    assert shadows[0]["container_a_title"] == "Billing Service"
    assert shadows[0]["container_b_title"] == "Identity Service"

    # Compiled air-gapped portal bundle stays <= 5 MiB uncompressed / <= 2 MiB gzip and contains heatmap hooks
    raw_bytes, gz_bytes = _get_portal_html_bundle_bytes()
    assert len(raw_bytes) <= 5 * 1024 * 1024, f"Portal bundle exceeded 5 MiB raw cap: {len(raw_bytes)} bytes"
    assert len(gz_bytes) <= 2 * 1024 * 1024, f"Portal bundle exceeded 2 MiB gzip cap: {len(gz_bytes)} bytes"
    html_text = gzip.decompress(gz_bytes).decode("utf-8")
    assert "c4HeatmapToggle" in html_text
    assert "c4-heatmap-node" in html_text
    assert "data-risk-level" in html_text


def test_portal_architecture_view_modular_decomposition() -> None:
    """Verify INV-PORTAL-ARCHITECTURE-VIEW-MODULARITY: ArchitectureView.tsx and its five views/architecture/
    submodules stay strictly < 750 LOC each, acyclic, preserve named re-exports, and compile into bundle.html.gz <= 5 MiB."""
    import gzip

    from eidos.portal.assets import _get_portal_html_bundle_bytes

    frontend_src = Path(__file__).resolve().parent.parent / "src" / "eidos" / "portal" / "frontend" / "src"
    views_dir = frontend_src / "components" / "views"
    arch_dir = views_dir / "architecture"
    expected_submodules = (
        "c4NodeResolver.ts",
        "ArchitectureHeader.tsx",
        "C4DiagramCanvas.tsx",
        "ArchitectureCatalogCards.tsx",
        "ArchitectureInspectorDrawer.tsx",
    )

    arch_root = views_dir / "ArchitectureView.tsx"
    assert arch_root.is_file()
    root_text = arch_root.read_text(encoding="utf-8")
    assert len(root_text.splitlines()) < 750

    for sym in (
        "extractContainerDepIds",
        "extractMermaidNodeCoreId",
        "resolveC4DiagramNode",
        "C4ResolvedNodeMatch",
    ):
        assert sym in root_text

    for fname in expected_submodules:
        sub_path = arch_dir / fname
        assert sub_path.is_file(), f"Missing decomposed ArchitectureView submodule: {sub_path}"
        sub_text = sub_path.read_text(encoding="utf-8")
        loc = len(sub_text.splitlines())
        assert loc < 750, f"{sub_path.name} has {loc} LOC (must be < 750)"
        assert "../ArchitectureView" not in sub_text, f"Circular import back to ArchitectureView in {sub_path.name}"

    raw_bytes, gz_bytes = _get_portal_html_bundle_bytes()
    assert len(raw_bytes) <= 5 * 1024 * 1024
    assert len(gz_bytes) <= 2 * 1024 * 1024
    html_text = gzip.decompress(gz_bytes).decode("utf-8")
    for hook in ("c4InspectorDrawer", "c4HeatmapToggle", "btnC4FullPage", "c4HighlightSelect", "btnC4FocusMode"):
        assert hook in html_text


def test_portal_security_spec_decisions_and_catalog_compatibility(tmp_path: Path) -> None:
    """Verify INV-PORTAL-SECURITY-SPEC-COMPATIBILITY: tech/security (SEC-*) inclusion, DEC-* decision collection with source_type='security', SEC|TRUST|TB|OOS Mermaid humanization without broken sub-item links, Draft 2020-12 portal schema validity, and compiled air-gapped bundle <= 5 MiB."""
    import gzip

    import jsonschema

    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.spec.mermaid_validator import validate_mermaid_diagram
    from eidos.core.spec.parser import safe_load_yaml
    from eidos.portal.assets import _get_portal_html_bundle_bytes
    from eidos.portal.builder import build_static_portal
    from eidos.portal.mermaid import (
        _clean_mermaid_summary,
        _humanize_explicit_mermaid_block,
        _humanize_token,
    )

    repo = tmp_path / "portal_security_repo"
    repo.mkdir()
    ok, msg, _ = init_repository(repo, title="Acme Platform")
    assert ok, msg
    eidos_dir = repo / "eidos"
    assert (eidos_dir / "security.md").is_file()

    # Populate a valid active container + active singleton eidos/security.md with DEC-*, TRUST-*, TB-*, OOS-*, and Mermaid
    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "containers" / "api.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-ACME-API\n"
        'title: "Acme API Service"\n'
        "status: active\n"
        'container_type: "service"\n'
        'runtime: "Python 3.12"\n'
        'source_path: "src/acme"\n'
        "---\n"
        "# Container: Acme API Service\n\n"
        "## Architectural Boundary\n"
        "Handles external requests under TB-API-INGRESS.\n",
        encoding="utf-8",
    )
    (repo / "src" / "acme").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "acme" / "__init__.py").write_text('"""Acme API package."""\n', encoding="utf-8")

    (eidos_dir / "security.md").write_text(
        "---\n"
        "type: tech/security\n"
        "id: SEC-ACME\n"
        'title: "Acme Security Scope"\n'
        "status: active\n"
        'version: "1.0.0"\n'
        "operating_envelope:\n"
        "  deployment_model:\n"
        "    - local-cli\n"
        '  privilege_model: "Single unprivileged developer workstation user."\n'
        "  multi_tenant: false\n"
        '  network_exposure: "loopback-only"\n'
        "trusted:\n"
        "  - id: TRUST-DEVELOPER-WORKSTATION\n"
        '    subject: "Local developer workstation"\n'
        '    precondition: "Single-user OS session with no shared multi-tenant shell."\n'
        "    scope:\n"
        "      - SYS-ACME-PLATFORM\n"
        "trust_boundaries:\n"
        "  - id: TB-API-INGRESS\n"
        '    title: "API Ingress Validation"\n'
        "    untrusted_inputs:\n"
        '      - "HTTP JSON payloads"\n'
        "    targets:\n"
        "      - CNT-ACME-API\n"
        '    controls: "Strict JSON schema validation and loopback binding."\n'
        "out_of_scope:\n"
        "  - id: OOS-SAME-USER-TOCTOU\n"
        '    threat: "Same-user local filesystem symlink race conditions"\n'
        '    reason: "Equivalent to same-user arbitrary code execution."\n'
        '    delegated_to: "OS user isolation"\n'
        "decisions:\n"
        "  - id: DEC-SEC-PROPORTIONAL-ENVELOPE\n"
        '    title: "Adopt Proportional Security Envelope"\n'
        '    decision: "Focus reviews on declared trust boundaries rather than same-user threats."\n'
        '    rationale: "Eliminates false-positive findings without weakening boundary controls."\n'
        "    rejected_alternatives:\n"
        '      - option: "Treat local CLI as multi-tenant network daemon"\n'
        '        reason_rejected: "Creates high-noise defensive complexity."\n'
        "---\n"
        "# Security Scope: Acme Security Scope\n\n"
        "## Trust Boundary Architecture\n\n"
        "```mermaid\n"
        "flowchart LR\n"
        '  IN["Untrusted Input"] --> TB["TB-API-INGRESS"]\n'
        '  TB --> API["CNT-ACME-API"]\n'
        "```\n",
        encoding="utf-8",
    )

    payload = get_portal_data(eidos_dir)

    # 1. Validation clean and SEC-* present in specs[]
    assert payload["validation"]["is_clean"] is True
    sec_specs = [s for s in payload["specs"] if s.get("type") == "tech/security"]
    assert len(sec_specs) == 1
    assert sec_specs[0]["id"] == "SEC-ACME"
    assert sec_specs[0]["title"] == "Acme Security Scope"
    assert sec_specs[0]["path"] == "eidos/security.md"
    assert sec_specs[0]["is_valid"] is True
    assert "```mermaid" in sec_specs[0]["body"]

    # 2. Embedded DEC-* from tech/security collected with source_type="security"
    sec_decs = [d for d in payload["decisions"] if d.get("id") == "DEC-SEC-PROPORTIONAL-ENVELOPE"]
    assert len(sec_decs) == 1
    assert sec_decs[0]["source_entity"] == "SEC-ACME"
    assert sec_decs[0]["source_id"] == "SEC-ACME"
    assert sec_decs[0]["source_type"] == "security"
    assert payload["overview"]["decisions_count"] == len(payload["decisions"])

    # 3. Portal payload validates strictly against unchanged portal-data.v1.schema.yaml (Draft 2020-12)
    repo_root = Path(__file__).resolve().parent.parent
    schema = safe_load_yaml(
        (repo_root / "assets" / "schemas" / "portal" / "portal-data.v1.schema.yaml").read_text(encoding="utf-8")
    )
    validator = jsonschema.Draft202012Validator(schema)
    schema_errors = [f"{list(err.path)}: {err.message}" for err in validator.iter_errors(payload)]
    assert schema_errors == [], f"Portal payload failed portal-data.v1.schema.yaml: {schema_errors}"

    # Static portal chunked build succeeds cleanly with SEC-ACME chunk
    out_dir = tmp_path / "static_site"
    build_static_portal(eidos_dir, out_dir)
    assert (out_dir / "index.html").is_file()
    assert (out_dir / "data.json").is_file()
    assert any(p.name.startswith("SEC-ACME") and p.suffix == ".json" for p in (out_dir / "specs").iterdir())

    # 4. Mermaid prefix stripping & inline humanization for SEC|TRUST|TB|OOS without broken links or false boundary matches
    assert _humanize_token("SEC-ACME") == "Acme"
    assert _humanize_token("TRUST-DEVELOPER-WORKSTATION") == "Developer Workstation"
    assert _humanize_token("TB-API-INGRESS") == "API Ingress"
    assert _humanize_token("OOS-SAME-USER-TOCTOU") == "Same User Toctou"

    summary = _clean_mermaid_summary(
        "Enforces TB-API-INGRESS and TRUST-DEVELOPER-WORKSTATION under SEC-ACME; excludes OOS-SAME-USER-TOCTOU while keeping 10-TB-DISK intact."
    )
    for raw_id in ("SEC-ACME", "TB-API-INGRESS", "TRUST-DEVELOPER-WORKSTATION", "OOS-SAME-USER-TOCTOU"):
        assert raw_id not in summary
    assert "API Ingress" in summary
    assert "Developer Workstation" in summary
    assert "Same User Toctou" in summary
    assert "10-TB-DISK" in summary

    raw_flow = (
        "flowchart LR\n"
        '  A["SEC-ACME"] --> B["TB-API-INGRESS"]\n'
        '  B --> C["TRUST-DEVELOPER-WORKSTATION"]\n'
        '  C -.-> D["OOS-SAME-USER-TOCTOU"]'
    )
    humanized_flow = _humanize_explicit_mermaid_block(raw_flow, {"SEC-ACME": "Acme Security Scope"})
    assert '"Acme Security Scope"' in humanized_flow
    assert '"API Ingress"' in humanized_flow
    assert '"Developer Workstation"' in humanized_flow
    assert '"Same User Toctou"' in humanized_flow
    for raw_id in ("SEC-ACME", "TB-API-INGRESS", "TRUST-DEVELOPER-WORKSTATION", "OOS-SAME-USER-TOCTOU"):
        assert raw_id not in humanized_flow
    assert "click " not in humanized_flow.lower()
    assert "href" not in humanized_flow.lower()
    ok_flow, err_flow = validate_mermaid_diagram(humanized_flow)
    assert ok_flow, err_flow

    raw_seq = (
        "sequenceDiagram\n"
        "  participant SEC_ACME as SEC-ACME\n"
        "  participant TB_API as TB-API-INGRESS\n"
        "  SEC_ACME->>TB_API: Validate input"
    )
    humanized_seq = _humanize_explicit_mermaid_block(raw_seq, {"SEC-ACME": "Acme Security Scope"})
    assert "participant SEC_ACME as Acme Security Scope" in humanized_seq
    assert "participant TB_API as API Ingress" in humanized_seq
    ok_seq, err_seq = validate_mermaid_diagram(humanized_seq)
    assert ok_seq, err_seq

    # 5. Compiled air-gapped portal bundle stays <= 5 MiB uncompressed and includes Security Scope hooks
    raw_bytes, gz_bytes = _get_portal_html_bundle_bytes()
    assert len(raw_bytes) <= 5 * 1024 * 1024
    assert len(gz_bytes) <= 2 * 1024 * 1024
    html_text = gzip.decompress(gz_bytes).decode("utf-8")
    assert "tech/security" in html_text
    assert "Security Scope" in html_text
