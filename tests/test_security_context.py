"""Comprehensive tests for security scope graph expansion, budget-safe context slicing, and auditor --envelope mode (INV-SECURITY-GRAPH-CONTEXT-AND-ENVELOPE)."""

from __future__ import annotations

import ast
import sqlite3
from pathlib import Path
from typing import Any

import orjson

import eidos.core.index.context as context_facade
import eidos.core.index.context.security as security_mod
from eidos.core.index.context import (
    ArchitecturalContextSlice,
    SecurityEnvelopeSlice,
    TieredContextSlice,
    build_security_envelope_slice,
    expand_security_scope_targets,
    get_context_slice,
    match_security_boundaries,
)
from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.index.graph.storage import ensure_cache_schema
from eidos.core.lifecycle.initializer import init_repository

_INV_BILLING_SAFE = "INV-" + "BILLING-SAFE"
_INV_POL_INPUT_STRICT = "INV-" + "POL-INPUT-STRICT"
_INV_PORTAL_CSP = "INV-" + "PORTAL-CSP"
_INV_PARSE_1 = "INV-" + "PARSE-1"
_INV_PARSE_2 = "INV-" + "PARSE-2"


def _write_spec(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.lstrip("\n"), encoding="utf-8")


def _build_full_security_repo(
    tmp_path: Path, *, include_security: bool = True, sec_status: str = "active"
) -> tuple[Path, Path]:
    """Create a rich hermetic repository spanning all 12 security_target_ref prefixes plus security.md."""
    repo = tmp_path / "acme_repo"
    eidos_dir = repo / "eidos"

    _write_spec(
        eidos_dir / "system.md",
        """
---
type: product/system
id: SYS-ACME
title: "Acme Platform"
status: active
archetypes:
  - backend-service
---
# System: Acme Platform
""",
    )
    _write_spec(
        eidos_dir / "architecture" / "system-architecture.md",
        """
---
type: tech/architecture
id: ARCH-ACME
title: "Acme Architecture"
status: active
c4_context:
  actors: []
  external_systems: []
---
# Architecture: Acme Architecture
""",
    )
    _write_spec(
        eidos_dir / "domains" / "billing" / "domain.md",
        """
---
type: product/domain
id: DOM-BILLING
title: "Billing Domain"
status: active
classification: core
---
# Domain: Billing
""",
    )
    _write_spec(
        eidos_dir / "domains" / "portal" / "domain.md",
        """
---
type: product/domain
id: DOM-PORTAL
title: "Portal Domain"
status: active
classification: supporting
---
# Domain: Portal
""",
    )
    _write_spec(
        eidos_dir / "policies" / "input-validation.md",
        """
---
type: product/policy
id: POL-INPUT-VALIDATION
title: "Strict Untrusted Input Validation"
status: active
category: security
severity: blocking
invariants:
  - id: INV-POL-INPUT-STRICT
    rule: "All untrusted webhook payloads must be schema-validated before persistence."
    test_binding: "tests/test_api_ingest.py::test_ingest_validates_payload"
---
# Policy: Strict Untrusted Input Validation
""",
    )
    _write_spec(
        eidos_dir / "architecture" / "containers" / "api.md",
        """
---
type: tech/container
id: CNT-API
title: "Billing API Service"
status: active
container_type: service
runtime: "Python 3.12"
source_path: "src/api"
domain: DOM-BILLING
contracts:
  provides:
    - CTR-API-REST
  consumes: []
decisions:
  - id: DEC-API-INTERNAL-DESIGN
    title: "Use FastAPI dependency injection"
    decision: "Wire billing handlers with FastAPI Depends."
    rationale: "Keeps request lifecycles isolated."
---
# Container: Billing API Service
""",
    )
    _write_spec(
        eidos_dir / "architecture" / "containers" / "ledger.md",
        """
---
type: tech/container
id: CNT-LEDGER
title: "Internal Ledger Store"
status: active
container_type: library
runtime: "Python 3.12"
source_path: "src/ledger"
domain: DOM-BILLING
contracts:
  provides:
    - CTR-LEDGER-INTERNAL
  consumes: []
---
# Container: Internal Ledger Store
""",
    )
    _write_spec(
        eidos_dir / "architecture" / "containers" / "web.md",
        """
---
type: tech/container
id: CNT-WEB
title: "Customer Web Portal"
status: active
container_type: web_app
runtime: "TypeScript"
source_path: "src/web"
domain: DOM-PORTAL
---
# Container: Customer Web Portal
""",
    )
    _write_spec(
        eidos_dir / "architecture" / "containers" / "mobile.md",
        """
---
type: tech/container
id: CNT-MOBILE
title: "Customer Mobile App"
status: active
container_type: web_app
runtime: "TypeScript"
source_path: "src/mobile"
domain: DOM-PORTAL
contracts:
  provides: []
  consumes:
    - CTR-LEDGER-INTERNAL
---
# Container: Customer Mobile App
""",
    )
    _write_spec(
        eidos_dir / "architecture" / "components" / "api-ingest.md",
        """
---
type: tech/component
id: CMP-API-INGEST
title: "Webhook Ingest Controller"
container: CNT-API
status: active
source_path: "src/api/ingest.py"
domain: DOM-BILLING
---
# Component: Webhook Ingest Controller
""",
    )
    _write_spec(
        eidos_dir / "architecture" / "components" / "api-internal.md",
        """
---
type: tech/component
id: CMP-API-INTERNAL
title: "Internal Billing Calculator"
container: CNT-API
status: active
source_path: "src/api/calc.py"
domain: DOM-BILLING
---
# Component: Internal Billing Calculator
""",
    )
    _write_spec(
        eidos_dir / "architecture" / "components" / "ledger-core.md",
        """
---
type: tech/component
id: CMP-LEDGER-CORE
title: "Ledger Core Engine"
container: CNT-LEDGER
status: active
source_path: "src/ledger/core.py"
domain: DOM-BILLING
---
# Component: Ledger Core Engine
""",
    )
    _write_spec(
        eidos_dir / "architecture" / "contracts" / "api-rest.md",
        """
---
type: tech/contract
id: CTR-API-REST
title: "Public Billing Webhook REST API"
status: active
version: "1.0.0"
container: CNT-API
specification_file: "src/api/openapi.yaml"
protocol: openapi
---
# Contract: Public Billing Webhook REST API
""",
    )
    _write_spec(
        eidos_dir / "architecture" / "contracts" / "ledger-internal.md",
        """
---
type: tech/contract
id: CTR-LEDGER-INTERNAL
title: "Internal Ledger Contract"
status: active
version: "1.0.0"
container: CNT-LEDGER
specification_file: "src/ledger/core.py"
protocol: python_protocol
---
# Contract: Internal Ledger Contract
""",
    )
    _write_spec(
        eidos_dir / "design" / "systems" / "base" / "system.md",
        """
---
type: design/system
id: DS-BASE
title: "Acme Base Tokens"
status: active
tokens:
  spec_format: w3c_design_tokens
  manifest: tokens.json
---
# Design System: Base
""",
    )
    _write_spec(
        eidos_dir / "design" / "systems" / "app" / "system.md",
        """
---
type: design/system
id: DS-APP
title: "Acme App Design System"
status: active
extends: DS-BASE
tokens:
  spec_format: w3c_design_tokens
  manifest: tokens.json
---
# Design System: App
""",
    )
    _write_spec(
        eidos_dir / "design" / "systems" / "app" / "components" / "button.md",
        """
---
type: design/ui-component
id: UIC-BUTTON
title: "Primary Action Button"
design_system: DS-APP
status: active
---
# UI Component: Primary Action Button
""",
    )
    _write_spec(
        eidos_dir / "design" / "clients" / "web" / "screens" / "checkout.md",
        """
---
type: design/screen
id: SCR-CHECKOUT
title: "Checkout Screen"
route: "/checkout"
status: active
---
# Screen: Checkout
""",
    )
    _write_spec(
        eidos_dir / "design" / "flows" / "pay.md",
        """
---
type: design/flow
id: FLOW-PAY
title: "Payment Checkout Flow"
status: active
steps:
  - step: 1
    title: "Open checkout"
    screen: SCR-CHECKOUT
    client: CLT-WEB
    action: "Navigate"
    outcome: "Checkout rendered"
---
# Flow: Payment Checkout
""",
    )
    _write_spec(
        eidos_dir / "design" / "clients" / "web" / "client.md",
        """
---
type: design/client
id: CLT-WEB
title: "Acme Web Client"
status: active
platform: web
design_system: DS-APP
container: CNT-WEB
screens:
  - SCR-CHECKOUT
flows:
  - FLOW-PAY
---
# Client: Acme Web Client
""",
    )
    _write_spec(
        eidos_dir / "design" / "clients" / "mobile" / "client.md",
        """
---
type: design/client
id: CLT-MOBILE
title: "Acme Mobile Client"
status: active
platform: mobile-ios
design_system: DS-APP
container: CNT-MOBILE
---
# Client: Acme Mobile Client
""",
    )
    _write_spec(
        eidos_dir / "domains" / "billing" / "capabilities" / "webhook-billing.md",
        """
---
type: product/capability
id: CAP-BILLING
title: "Webhook Usage Billing"
domain: DOM-BILLING
status: active
version: "1.0.0"
business:
  personas: []
  policies:
    - eidos/policies/input-validation.md
technical:
  containers:
    - CNT-API
  components:
    - CMP-API-INGEST
  contracts:
    - CTR-API-REST
  invariants:
    - id: INV-BILLING-SAFE
      rule: "Webhook ingestion must reject unsigned payloads."
      test_binding: "tests/test_api_ingest.py::test_ingest_validates_payload"
---
# Capability: Webhook Usage Billing
""",
    )
    _write_spec(
        eidos_dir / "domains" / "portal" / "capabilities" / "checkout-ui.md",
        """
---
type: product/capability
id: CAP-CHECKOUT-UI
title: "Portal Checkout Experience"
domain: DOM-PORTAL
status: active
version: "1.0.0"
experience:
  clients:
    - CLT-WEB
  design_systems:
    - DS-APP
  screens:
    - SCR-CHECKOUT
  flows:
    - FLOW-PAY
  ui_components:
    - UIC-BUTTON
technical:
  containers:
    - CNT-WEB
  components: []
  contracts: []
  invariants:
    - id: INV-PORTAL-CSP
      rule: "Portal HTML must escape user-controlled labels."
      test_binding: "tests/test_web_portal.py::test_portal_escapes_labels"
---
# Capability: Portal Checkout Experience
""",
    )
    # Deprecated entity to verify inactive exclusion during expansion.
    _write_spec(
        eidos_dir / "architecture" / "containers" / "legacy.md",
        """
---
type: tech/container
id: CNT-LEGACY
title: "Deprecated Legacy Container"
status: deprecated
container_type: service
runtime: "Python 3.12"
source_path: "src/legacy"
domain: DOM-BILLING
---
# Container: Legacy
""",
    )

    # Source & test files
    (repo / "src" / "api").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "api" / "ingest.py").write_text(
        "def ingest_webhook(payload: dict) -> bool:\n    return bool(payload)\n",
        encoding="utf-8",
    )
    (repo / "src" / "api" / "calc.py").write_text(
        "def compute_total(units: int) -> int:\n    return units * 10\n",
        encoding="utf-8",
    )
    (repo / "src" / "api" / "openapi.yaml").write_text("openapi: 3.1.0\npaths: {}\n", encoding="utf-8")
    (repo / "src" / "ledger").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "ledger" / "core.py").write_text(
        "def append_entry(amount: int) -> int:\n    return amount\n",
        encoding="utf-8",
    )
    (repo / "src" / "web").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "web" / "app.ts").write_text(
        "export function renderCheckout() { return 'ok'; }\n", encoding="utf-8"
    )
    (repo / "src" / "mobile").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "mobile" / "app.ts").write_text(
        "export function renderMobile() { return 'ok'; }\n", encoding="utf-8"
    )
    (repo / "tests").mkdir(parents=True, exist_ok=True)
    (repo / "tests" / "test_api_ingest.py").write_text(
        'def test_ingest_validates_payload():\n    """INV-BILLING-SAFE INV-POL-INPUT-STRICT"""\n    assert True\n',
        encoding="utf-8",
    )
    (repo / "tests" / "test_web_portal.py").write_text(
        'def test_portal_escapes_labels():\n    """INV-PORTAL-CSP"""\n    assert True\n',
        encoding="utf-8",
    )

    if include_security:
        _write_spec(
            eidos_dir / "security.md",
            f"""
---
type: tech/security
id: SEC-ACME
title: "Acme Security Scope & Proportional Threat Model"
status: {sec_status}
version: "1.0.0"
operating_envelope:
  deployment_model:
    - service
    - static-portal
  privilege_model: "Single unprivileged service account with no setuid escalation."
  multi_tenant: false
  network_exposure: private-vpc
trusted:
  - id: TRUST-GLOBAL-HOST
    subject: "Managed container runtime"
    precondition: "Single-tenant VPC node managed by platform IAM."
  - id: TRUST-API-INTERNAL-NET
    subject: "Internal VPC callers"
    precondition: "mTLS enforced at ingress mesh."
    scope:
      - CNT-API
  - id: TRUST-WEB-CDN
    subject: "Static CDN asset integrity"
    precondition: "Assets signed at build time."
    scope:
      - eidos/architecture/containers/web.md
trust_boundaries:
  - id: TB-API-INGEST
    title: "External Webhook Ingestion Boundary"
    untrusted_inputs:
      - "External webhook JSON payloads"
      - "HTTP signature headers"
    targets:
      - CMP-API-INGEST
      - eidos/architecture/contracts/api-rest.md
    controls: "Verify HMAC signature and strict JSON schema before parsing."
    policies:
      - eidos/policies/input-validation.md
    invariants:
      - INV-BILLING-SAFE
      - INV-POL-INPUT-STRICT
  - id: TB-WEB-XSS
    title: "Web Portal Rendering Boundary"
    untrusted_inputs:
      - "User-supplied display titles"
    targets:
      - CNT-WEB
      - DS-BASE
    controls: "Strict HTML escaping and CSP headers."
    invariants:
      - INV-PORTAL-CSP
out_of_scope:
  - id: OOS-SAME-HOST-TOCTOU
    threat: "Same-UID local filesystem TOCTOU races"
    reason: "Single unprivileged service user shares full process privilege."
    delegated_to: "OS process isolation"
  - id: OOS-CUSTOM-WAF
    threat: "Application-layer regex WAF"
    reason: "Edge gateway handles volumetric filtering."
---
# Security Scope: Acme Security Scope & Proportional Threat Model
""",
        )

    return repo, eidos_dir


def test_security_graph_edges_context_budget_and_envelope_mode(tmp_path: Path) -> None:
    """Verify INV-SECURITY-GRAPH-CONTEXT-AND-ENVELOPE: scoped security in guardrails/deep, anchor & Honest Empty omission, explicit SEC-*/security.md queries, Stage-0 compaction & headroom backfill with 0% invariant displacement, and design-free SecurityEnvelopeSlice JSON/Markdown contracts."""
    repo, eidos_dir = _build_full_security_repo(tmp_path, include_security=True, sec_status="active")
    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()

        # 0. Verify indexed declared_spec security edges (secures_boundary, trusts_scope, enforces_policy, enforces_invariant).
        sec_edges = {
            (r["source_id"], r["target_id"], r["rel_type"])
            for r in idx._get_connection()
            .execute("SELECT source_id, target_id, rel_type FROM edges WHERE source_id = 'SEC-ACME';")
            .fetchall()
        }
        assert {
            ("SEC-ACME", "CMP-API-INGEST", "secures_boundary"),
            ("SEC-ACME", "CTR-API-REST", "secures_boundary"),
            ("SEC-ACME", "CNT-WEB", "secures_boundary"),
            ("SEC-ACME", "CNT-API", "trusts_scope"),
            ("SEC-ACME", "CNT-WEB", "trusts_scope"),
            ("SEC-ACME", "POL-INPUT-VALIDATION", "enforces_policy"),
            ("SEC-ACME", _INV_BILLING_SAFE, "enforces_invariant"),
            ("SEC-ACME", _INV_PORTAL_CSP, "enforces_invariant"),
        } <= sec_edges

        # 1. Guardrails tier (ample headroom on CNT-WEB): full guardrails security payload (status, crossed_boundaries with controls, compact OOS without reason/delegated_to, no trusted).
        web_guard = idx.get_tiered_context_slice(files=["src/web/app.ts"], tier="guardrails", use_semantic=False)
        web_dict = web_guard.to_dict()
        assert "security" in web_dict
        sec_w = web_dict["security"]
        assert sec_w["id"] == "SEC-ACME"
        assert sec_w["status"] == "active"
        assert sec_w["file_path"] == "eidos/security.md"
        assert sec_w["operating_envelope"] == {
            "deployment_model": ["service", "static-portal"],
            "privilege_model": "Single unprivileged service account with no setuid escalation.",
            "multi_tenant": False,
            "network_exposure": "private-vpc",
        }
        assert [b["id"] for b in sec_w["crossed_boundaries"]] == ["TB-WEB-XSS"]
        assert sec_w["crossed_boundaries"][0]["matched_targets"] == ["CNT-WEB"]
        assert "CSP" in sec_w["crossed_boundaries"][0]["controls"]
        assert sec_w["out_of_scope"] == [
            {"id": "OOS-SAME-HOST-TOCTOU", "threat": "Same-UID local filesystem TOCTOU races"},
            {"id": "OOS-CUSTOM-WAF", "threat": "Application-layer regex WAF"},
        ]
        assert "trusted" not in sec_w
        web_md = web_guard.to_markdown()
        assert "## Security Scope (SEC-ACME)" in web_md
        assert "TB-WEB-XSS" in web_md
        assert "OOS-SAME-HOST-TOCTOU" in web_md

        # Richer component on guardrails stays strictly within 1,000-token budget (auto-compacting security in Stage 0 if needed without displacing invariants).
        guard_slice = idx.get_tiered_context_slice(files=["src/api/ingest.py"], tier="guardrails", use_semantic=False)
        guard_dict = guard_slice.to_dict()
        assert guard_slice.token_estimate <= 1000
        assert "security" in guard_dict
        sec_g = guard_dict["security"]
        assert sec_g["id"] == "SEC-ACME"
        assert [b["id"] for b in sec_g["crossed_boundaries"]] == ["TB-API-INGEST"]
        assert sec_g["crossed_boundaries"][0]["matched_targets"] == ["CMP-API-INGEST", "CTR-API-REST"]
        assert "trusted" not in sec_g
        guard_md = guard_slice.to_markdown()
        assert "## Security Scope (SEC-ACME)" in guard_md
        assert "TB-API-INGEST" in guard_md

        # 2. Deep tier: full out_of_scope (reason + optional delegated_to) AND scoped+global trusted.
        deep_slice = idx.get_tiered_context_slice(files=["src/api/ingest.py"], tier="deep", use_semantic=False)
        sec_d = deep_slice.to_dict()["security"]
        assert sec_d["status"] == "active"
        assert "HMAC" in sec_d["crossed_boundaries"][0]["controls"]
        assert sec_d["out_of_scope"][0]["reason"] == "Single unprivileged service user shares full process privilege."
        assert sec_d["out_of_scope"][0]["delegated_to"] == "OS process isolation"
        assert "delegated_to" not in sec_d["out_of_scope"][1]
        trusted_ids = [t["id"] for t in sec_d["trusted"]]
        assert trusted_ids == ["TRUST-GLOBAL-HOST", "TRUST-API-INTERNAL-NET"]
        assert "TRUST-WEB-CDN" not in trusted_ids
        assert "## Security Scope (SEC-ACME)" in deep_slice.to_markdown()
        assert "TRUST-GLOBAL-HOST" in deep_slice.to_markdown()

        # 3. Component with zero crossed boundaries still gets security (operating_envelope + out_of_scope) on guardrails & deep!
        ledger_slice = idx.get_tiered_context_slice(files=["src/ledger/core.py"], tier="guardrails", use_semantic=False)
        sec_ledger = ledger_slice.to_dict()["security"]
        assert sec_ledger["id"] == "SEC-ACME"
        assert sec_ledger["crossed_boundaries"] == []
        assert len(sec_ledger.get("out_of_scope") or sec_ledger.get("out_of_scope_ids") or []) == 2
        ledger_deep = idx.get_tiered_context_slice(files=["src/ledger/core.py"], tier="deep", use_semantic=False)
        sec_ledger_deep = ledger_deep.to_dict()["security"]
        assert sec_ledger_deep["crossed_boundaries"] == []
        assert len(sec_ledger_deep["out_of_scope"]) == 2
        assert [t["id"] for t in sec_ledger_deep["trusted"]] == ["TRUST-GLOBAL-HOST"]

        # 4. Anchor tier omits security on implicit queries.
        anchor_slice = idx.get_tiered_context_slice(files=["src/api/ingest.py"], tier="anchor", use_semantic=False)
        assert anchor_slice.security is None
        assert "security" not in anchor_slice.to_dict()
        assert "## Security Scope" not in anchor_slice.to_markdown()

        # 5. Honest Empty Slice omits security on unmatched files or nonexistent component IDs.
        empty_file_slice = idx.get_tiered_context_slice(
            files=["unowned/nowhere.py"], tier="guardrails", use_semantic=False
        )
        assert empty_file_slice.security is None
        assert "security" not in empty_file_slice.to_dict()
        empty_comp_slice = idx.get_tiered_context_slice(
            component="CNT-NO-SUCH-THING", tier="guardrails", use_semantic=False
        )
        assert empty_comp_slice.security is None
        assert "security" not in empty_comp_slice.to_dict()

        # 6. Explicit -c SEC-* and -f eidos/security.md ALWAYS attach security (even on anchor tier and with 0 components).
        exp_comp_anchor = idx.get_tiered_context_slice(component="SEC-ACME", tier="anchor", use_semantic=False)
        exp_comp_dict = exp_comp_anchor.to_dict()
        assert exp_comp_dict["security"]["id"] == "SEC-ACME"
        assert "SEC-ACME" in exp_comp_dict["matched_reasons"]
        # Explicit anchor under 300-token budget may compact, so check either full or compact keys.
        assert exp_comp_anchor.token_estimate <= 300

        exp_comp_guard = idx.get_tiered_context_slice(component="sec-ac", tier="guardrails", use_semantic=False)
        exp_guard_sec = exp_comp_guard.to_dict()["security"]
        assert exp_guard_sec["id"] == "SEC-ACME"
        assert [b["id"] for b in exp_guard_sec["crossed_boundaries"]] == ["TB-API-INGEST", "TB-WEB-XSS"]
        assert all(b["matched_targets"] == [] for b in exp_guard_sec["crossed_boundaries"])
        assert len(exp_guard_sec["trusted"]) == 3

        exp_file_guard = idx.get_tiered_context_slice(
            files=["eidos/security.md"], tier="guardrails", use_semantic=False
        )
        assert exp_file_guard.to_dict()["security"]["id"] == "SEC-ACME"
        assert len(exp_file_guard.to_dict()["security"]["trusted"]) == 3

        exp_file_combo = idx.get_tiered_context_slice(
            files=["eidos/security.md", "src/web/app.ts"], tier="guardrails", use_semantic=False
        )
        assert exp_file_combo.token_estimate <= 1000
        assert exp_file_combo.security is not None
        assert [t["id"] for t in exp_file_combo.security["trusted"]] == ["TRUST-GLOBAL-HOST", "TRUST-WEB-CDN"]
        combo_sec = exp_file_combo.to_dict()["security"]
        assert [b["id"] for b in combo_sec["crossed_boundaries"]] == ["TB-WEB-XSS"]

        exp_file_combo_deep = idx.get_tiered_context_slice(
            files=["eidos/security.md", "src/api/ingest.py"], tier="deep", use_semantic=False
        )
        combo_sec_deep = exp_file_combo_deep.to_dict()["security"]
        assert [b["id"] for b in combo_sec_deep["crossed_boundaries"]] == ["TB-API-INGEST"]
        assert [t["id"] for t in combo_sec_deep["trusted"]] == ["TRUST-GLOBAL-HOST", "TRUST-API-INTERNAL-NET"]

        # 7. Independent auditor --envelope mode (JSON + Markdown + bare + clean diff + zero design/DEC leakage).
        env_scoped = build_security_envelope_slice(idx, files=["src/api/ingest.py"])
        assert isinstance(env_scoped, SecurityEnvelopeSlice)
        env_dict = env_scoped.to_dict()
        assert set(env_dict.keys()) == {
            "query",
            "security_spec",
            "security_spec_path",
            "operating_envelope",
            "touched_entities",
            "crossed_boundaries",
            "trusted",
            "out_of_scope",
            "policies",
            "invariants",
        }
        assert env_dict["query"] == {"files": ["src/api/ingest.py"], "component": None, "task": None}
        assert env_dict["security_spec"] == {
            "id": "SEC-ACME",
            "title": "Acme Security Scope & Proportional Threat Model",
            "status": "active",
            "file_path": "eidos/security.md",
        }
        assert env_dict["security_spec_path"] == "eidos/security.md"
        assert env_dict["touched_entities"] == [
            {
                "id": "CMP-API-INGEST",
                "type": "tech/component",
                "title": "Webhook Ingest Controller",
                "container": "CNT-API",
            },
            {
                "id": "CNT-API",
                "type": "tech/container",
                "title": "Billing API Service",
            },
        ]
        assert len(env_dict["crossed_boundaries"]) == 1
        tb_env = env_dict["crossed_boundaries"][0]
        assert tb_env == {
            "id": "TB-API-INGEST",
            "title": "External Webhook Ingestion Boundary",
            "untrusted_inputs": ["External webhook JSON payloads", "HTTP signature headers"],
            "targets": ["CMP-API-INGEST", "CTR-API-REST"],
            "matched_targets": ["CMP-API-INGEST", "CTR-API-REST"],
            "controls": "Verify HMAC signature and strict JSON schema before parsing.",
            "policies": ["POL-INPUT-VALIDATION"],
            "invariants": [_INV_BILLING_SAFE, _INV_POL_INPUT_STRICT],
        }
        assert [t["id"] for t in env_dict["trusted"]] == ["TRUST-GLOBAL-HOST", "TRUST-API-INTERNAL-NET"]
        assert env_dict["policies"] == [
            {
                "id": "POL-INPUT-VALIDATION",
                "title": "Strict Untrusted Input Validation",
                "severity": "blocking",
                "file_path": "eidos/policies/input-validation.md",
            }
        ]
        assert env_dict["invariants"] == [
            {
                "id": _INV_BILLING_SAFE,
                "rule": "Webhook ingestion must reject unsigned payloads.",
                "test_binding": "tests/test_api_ingest.py::test_ingest_validates_payload",
                "owner_id": "CAP-BILLING",
            },
            {
                "id": _INV_POL_INPUT_STRICT,
                "rule": "All untrusted webhook payloads must be schema-validated before persistence.",
                "test_binding": "tests/test_api_ingest.py::test_ingest_validates_payload",
                "owner_id": "POL-INPUT-VALIDATION",
            },
        ]
        # Zero design/DEC/capability/memory/cochange leakage in JSON and Markdown!
        env_json = env_scoped.to_json()
        assert orjson.loads(env_json) == env_dict
        for forbidden in ("DEC-API-INTERNAL-DESIGN", "DEC-INGEST-JSON-PARSER", "FastAPI", "orjson", "co_changed_files"):
            assert forbidden not in env_json
        env_md = env_scoped.to_markdown()
        for expected_heading in (
            "# Security Envelope: SEC-ACME (active)",
            "## Operating Envelope",
            "## Touched Entities",
            "## Crossed Trust Boundaries (TB-*)",
            "## Explicit Trust Assumptions (TRUST-*)",
            "## Out-of-Scope Threats (OOS-*)",
            "## Bound Security Policies & Invariants",
            "> Source: eidos/security.md",
        ):
            assert expected_heading in env_md
        for forbidden in ("DEC-API-INTERNAL-DESIGN", "DEC-INGEST-JSON-PARSER", "FastAPI"):
            assert forbidden not in env_md

        # Bare envelope returns full repository envelope.
        bare_env = build_security_envelope_slice(idx)
        bare_dict = bare_env.to_dict()
        assert bare_dict["touched_entities"] == []
        assert [b["id"] for b in bare_dict["crossed_boundaries"]] == ["TB-API-INGEST", "TB-WEB-XSS"]
        assert all(b["matched_targets"] == [] for b in bare_dict["crossed_boundaries"])
        assert [t["id"] for t in bare_dict["trusted"]] == [
            "TRUST-GLOBAL-HOST",
            "TRUST-API-INTERNAL-NET",
            "TRUST-WEB-CDN",
        ]
        assert [p["id"] for p in bare_dict["policies"]] == ["POL-INPUT-VALIDATION"]
        assert [i["id"] for i in bare_dict["invariants"]] == [
            _INV_BILLING_SAFE,
            _INV_POL_INPUT_STRICT,
            _INV_PORTAL_CSP,
        ]

        # Clean single-repo diff returns SecurityEnvelopeSlice with unscoped trusted only and 0 crossed boundaries.
        clean_diff_env = build_security_envelope_slice(idx, files=[], diff_label="--uncommitted")
        clean_dict = clean_diff_env.to_dict()
        assert clean_dict["query"] == {"files": [], "component": None, "task": None, "diff": "--uncommitted"}
        assert clean_dict["touched_entities"] == []
        assert clean_dict["crossed_boundaries"] == []
        assert [t["id"] for t in clean_dict["trusted"]] == ["TRUST-GLOBAL-HOST"]
        assert len(clean_dict["out_of_scope"]) == 2
        assert clean_dict["policies"] == []
        assert clean_dict["invariants"] == []
        assert "**Diff:** `--uncommitted`" in clean_diff_env.to_markdown()
    finally:
        idx.close()


def test_expand_security_scope_targets_all_12_prefixes_and_isolation(tmp_path: Path) -> None:
    """Verify expand_security_scope_targets across all 12 security_target_ref prefixes plus global TRUST-* and zero sideways/downward leakage."""
    repo, eidos_dir = _build_full_security_repo(tmp_path, include_security=True)
    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()

        # Empty seeds -> empty set (never injects SYS-*/ARCH-*).
        assert expand_security_scope_targets(conn, []) == set()
        assert expand_security_scope_targets(conn, ["", "   "]) == set()

        # 1. CMP-* -> owning CNT-*, DOM-*, implementing CAP-*, parent CNT-*'s provided CTR-*, SYS-*, ARCH-*.
        # Must NOT expand downward to sibling CMP-API-INTERNAL or into deprecated CNT-LEGACY.
        cmp_exp = expand_security_scope_targets(conn, ["CMP-API-INGEST"])
        assert {
            "CMP-API-INGEST",
            "CNT-API",
            "DOM-BILLING",
            "CAP-BILLING",
            "CTR-API-REST",
            "SYS-ACME",
            "ARCH-ACME",
        } <= cmp_exp
        assert "CMP-API-INTERNAL" not in cmp_exp
        assert "CNT-LEDGER" not in cmp_exp
        assert "CNT-LEGACY" not in cmp_exp

        # 2. CNT-* -> DOM-*, provided/consumed CTR-*, referencing CAP-*, SYS-*, ARCH-* (no downward CMP-* or sideways provider CNT-LEDGER).
        cnt_exp = expand_security_scope_targets(conn, ["CNT-API"])
        assert {"CNT-API", "DOM-BILLING", "CTR-API-REST", "CAP-BILLING", "SYS-ACME", "ARCH-ACME"} <= cnt_exp
        assert "CMP-API-INGEST" not in cnt_exp
        mobile_exp = expand_security_scope_targets(conn, ["CNT-MOBILE"])
        assert {"CNT-MOBILE", "DOM-PORTAL", "CTR-LEDGER-INTERNAL", "SYS-ACME", "ARCH-ACME"} <= mobile_exp
        assert "CNT-LEDGER" not in mobile_exp

        # 3. Direct CTR-* -> owning CNT-*, DOM-*, referencing CAP-*, SYS-*, ARCH-*.
        ctr_exp = expand_security_scope_targets(conn, ["CTR-API-REST"])
        assert {"CTR-API-REST", "CNT-API", "DOM-BILLING", "CAP-BILLING", "SYS-ACME", "ARCH-ACME"} <= ctr_exp

        # 4. CAP-* -> owning DOM-*, SYS-*, ARCH-*.
        cap_exp = expand_security_scope_targets(conn, ["CAP-BILLING"])
        assert {"CAP-BILLING", "DOM-BILLING", "SYS-ACME", "ARCH-ACME"} <= cap_exp

        # 5. DOM-* -> DOM-*, SYS-*, ARCH-* (no downward fan-out to containers).
        dom_exp = expand_security_scope_targets(conn, ["DOM-BILLING"])
        assert dom_exp == {"DOM-BILLING", "SYS-ACME", "ARCH-ACME"}

        # 6. UIC-* -> DS-APP -> DS-BASE (extends), CLT-WEB/CLT-MOBILE, CNT-WEB/CNT-MOBILE, DOM-PORTAL, CAP-CHECKOUT-UI.
        uic_exp = expand_security_scope_targets(conn, ["UIC-BUTTON"])
        assert {
            "UIC-BUTTON",
            "DS-APP",
            "DS-BASE",
            "CLT-WEB",
            "CNT-WEB",
            "DOM-PORTAL",
            "CAP-CHECKOUT-UI",
            "SYS-ACME",
            "ARCH-ACME",
        } <= uic_exp

        # 7. DS-* -> extends DS-BASE, CLT-WEB, CNT-WEB, DOM-PORTAL, CAP-CHECKOUT-UI.
        ds_exp = expand_security_scope_targets(conn, ["DS-APP"])
        assert {
            "DS-APP",
            "DS-BASE",
            "CLT-WEB",
            "CNT-WEB",
            "DOM-PORTAL",
            "CAP-CHECKOUT-UI",
            "SYS-ACME",
            "ARCH-ACME",
        } <= ds_exp

        # 8. SCR-* -> CLT-WEB, FLOW-PAY, DS-APP, DS-BASE, CNT-WEB, DOM-PORTAL, CAP-CHECKOUT-UI (NO sideways leak to CLT-MOBILE/CNT-MOBILE!).
        scr_exp = expand_security_scope_targets(conn, ["SCR-CHECKOUT"])
        assert {
            "SCR-CHECKOUT",
            "CLT-WEB",
            "FLOW-PAY",
            "DS-APP",
            "DS-BASE",
            "CNT-WEB",
            "DOM-PORTAL",
            "CAP-CHECKOUT-UI",
            "SYS-ACME",
            "ARCH-ACME",
        } <= scr_exp
        assert "CLT-MOBILE" not in scr_exp
        assert "CNT-MOBILE" not in scr_exp

        # 9. FLOW-* -> CLT-WEB, DS-APP, DS-BASE, CNT-WEB, CAP-CHECKOUT-UI (NO sideways leak to CLT-MOBILE/CNT-MOBILE!).
        flow_exp = expand_security_scope_targets(conn, ["FLOW-PAY"])
        assert {
            "FLOW-PAY",
            "CLT-WEB",
            "DS-APP",
            "DS-BASE",
            "CNT-WEB",
            "CAP-CHECKOUT-UI",
            "SYS-ACME",
            "ARCH-ACME",
        } <= flow_exp
        assert "CLT-MOBILE" not in flow_exp
        assert "CNT-MOBILE" not in flow_exp

        # 10. CLT-* -> DS-APP, DS-BASE, CNT-WEB, DOM-PORTAL, CAP-CHECKOUT-UI (NO sideways leak to CLT-MOBILE/CNT-MOBILE!).
        clt_exp = expand_security_scope_targets(conn, ["CLT-WEB"])
        assert {
            "CLT-WEB",
            "DS-APP",
            "DS-BASE",
            "CNT-WEB",
            "DOM-PORTAL",
            "CAP-CHECKOUT-UI",
            "SYS-ACME",
            "ARCH-ACME",
        } <= clt_exp
        assert "CLT-MOBILE" not in clt_exp
        assert "CNT-MOBILE" not in clt_exp

        # 11 & 12. SYS-* and ARCH-* -> active root SYS-*/ARCH-* plus .md path seed resolution.
        assert expand_security_scope_targets(conn, ["SYS-ACME"]) == {"SYS-ACME", "ARCH-ACME"}
        assert expand_security_scope_targets(conn, ["ARCH-ACME"]) == {"SYS-ACME", "ARCH-ACME"}
        assert "CNT-WEB" in expand_security_scope_targets(conn, ["eidos/architecture/containers/web.md"])

        # match_security_boundaries direct call (2-arg signature without resolve_ref) + unscoped global TRUST-*.
        raw_sec = {
            "id": "SEC-DIRECT",
            "file_path": "eidos/security.md",
            "trusted": [
                {"id": "TRUST-GLOBAL", "subject": "Host", "precondition": "Single user"},
                {"id": "TRUST-SCOPED", "subject": "Net", "precondition": "mTLS", "scope": ["CNT-API"]},
            ],
            "trust_boundaries": [
                {
                    "id": "TB-1",
                    "title": "API Boundary",
                    "untrusted_inputs": ["JSON"],
                    "targets": ["CTR-API-REST", "CMP-API-INGEST"],
                    "controls": "Validate",
                }
            ],
        }
        crossed, matched_tr = match_security_boundaries(raw_sec, {"CMP-API-INGEST", "CTR-API-REST"})
        assert [b["id"] for b in crossed] == ["TB-1"]
        assert crossed[0]["matched_targets"] == ["CMP-API-INGEST", "CTR-API-REST"]
        assert [t["id"] for t in matched_tr] == ["TRUST-GLOBAL"]

        crossed_empty, matched_tr_empty = match_security_boundaries(raw_sec, set())
        assert crossed_empty == []
        assert [t["id"] for t in matched_tr_empty] == ["TRUST-GLOBAL"]
    finally:
        idx.close()

    # Verify _active_tables fallback and frontmatter container/domain fallback on a minimal viewless SQLite DB.
    mem_conn = sqlite3.connect(":memory:")
    mem_conn.row_factory = sqlite3.Row
    ensure_cache_schema(mem_conn)
    mem_conn.execute("DROP VIEW active_entities;")
    mem_conn.execute("DROP VIEW active_invariants;")
    mem_conn.execute(
        "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) VALUES (?, ?, ?, ?, ?, ?, ?);",
        ("DOM-X", "product/domain", "Dom X", "active", "", "eidos/domains/x/domain.md", "{}"),
    )
    mem_conn.execute(
        "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) VALUES (?, ?, ?, ?, ?, ?, ?);",
        (
            "CNT-X",
            "tech/container",
            "Cnt X",
            "active",
            "DOM-X",
            "eidos/architecture/containers/x.md",
            '{"domain": "DOM-X"}',
        ),
    )
    mem_conn.execute(
        "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) VALUES (?, ?, ?, ?, ?, ?, ?);",
        (
            "CMP-X",
            "tech/component",
            "Cmp X",
            "active",
            "",
            "eidos/architecture/components/x.md",
            '{"container": "CNT-X"}',
        ),
    )
    mem_conn.execute(
        "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) VALUES (?, ?, ?, ?, ?, ?, ?);",
        (
            "CTR-X",
            "tech/contract",
            "Ctr X",
            "active",
            "",
            "eidos/architecture/contracts/x.md",
            '{"container": "CNT-X"}',
        ),
    )
    mem_conn.commit()
    try:
        assert {"CMP-X", "CNT-X", "DOM-X"} <= expand_security_scope_targets(mem_conn, ["CMP-X"])
        assert {"CTR-X", "CNT-X", "DOM-X"} <= expand_security_scope_targets(mem_conn, ["CTR-X"])
    finally:
        mem_conn.close()


def test_implicit_empty_draft_skip_vs_populated_draft_and_explicit_envelope(tmp_path: Path) -> None:
    """Verify fresh eidos init empty draft security.md is skipped on implicit context queries but surfaced on explicit SEC-*/security.md and --envelope, while populated drafts attach normally."""
    repo = tmp_path / "init_repo"
    repo.mkdir()
    eidos_dir = repo / "eidos"
    init_repository(eidos_dir, title="Draft Demo")

    _write_spec(
        eidos_dir / "architecture" / "containers" / "svc.md",
        """
---
type: tech/container
id: CNT-SVC
title: "Demo Service"
status: active
container_type: service
runtime: "Python 3.12"
source_path: "src/svc"
---
# Container: Demo Service
""",
    )
    (repo / "src" / "svc").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "svc" / "app.py").write_text("def run():\n    return 1\n", encoding="utf-8")

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()

        # Implicit queries MUST omit the empty draft stub.
        sl_guard = idx.get_tiered_context_slice(files=["src/svc/app.py"], tier="guardrails", use_semantic=False)
        assert sl_guard.security is None
        assert "security" not in sl_guard.to_dict()

        sl_deep = idx.get_tiered_context_slice(files=["src/svc/app.py"], tier="deep", use_semantic=False)
        assert sl_deep.security is None

        # Explicit -c SEC-* and -f eidos/security.md MUST surface the draft stub (including on anchor tier!).
        sl_exp_comp = idx.get_tiered_context_slice(component="SEC-DRAFT-DEMO", tier="anchor", use_semantic=False)
        assert sl_exp_comp.security is not None
        assert sl_exp_comp.security["id"] == "SEC-DRAFT-DEMO"
        assert sl_exp_comp.security["status"] == "draft"

        sl_exp_file = idx.get_tiered_context_slice(files=["eidos/security.md"], tier="guardrails", use_semantic=False)
        assert sl_exp_file.security is not None
        assert sl_exp_file.security["status"] == "draft"

        # --envelope ALWAYS surfaces the draft stub!
        env_draft = build_security_envelope_slice(idx)
        assert env_draft.security_spec is not None
        assert env_draft.security_spec["id"] == "SEC-DRAFT-DEMO"
        assert env_draft.security_spec["status"] == "draft"
        md_draft = env_draft.to_markdown()
        assert "# Security Envelope: SEC-DRAFT-DEMO (draft)" in md_draft
        assert "*No trust boundaries crossed.*" in md_draft
        assert "*None declared.*" in md_draft
        assert "*No bound policies or invariants for crossed boundaries.*" in md_draft

        # Populating out_of_scope on a status: draft spec enables implicit guardrails/deep attachment.
        sec_path = eidos_dir / "security.md"
        sec_text = sec_path.read_text(encoding="utf-8").replace(
            "out_of_scope: []",
            "out_of_scope:\n  - id: OOS-DRAFT-NOISE\n    threat: Local race\n    reason: Single user",
        )
        sec_path.write_text(sec_text, encoding="utf-8")
        idx.sync(force=True)

        sl_pop = idx.get_tiered_context_slice(files=["src/svc/app.py"], tier="guardrails", use_semantic=False)
        assert sl_pop.security is not None
        assert sl_pop.security["status"] == "draft"
        assert [o["id"] for o in sl_pop.security["out_of_scope"]] == ["OOS-DRAFT-NOISE"]
    finally:
        idx.close()


def test_security_envelope_absent_spec_and_multi_seed_modes(tmp_path: Path) -> None:
    """Verify build_security_envelope_slice with absent security.md, None index, globs, CSV files, test files, component/invariant/task seeds."""
    # 1. Index=None fallback (e.g. clean rootless monorepo)
    empty_none = build_security_envelope_slice(None, files="src/a.py", diff_label="--uncommitted")
    assert empty_none.security_spec is None
    assert empty_none.security_spec_path is None
    assert empty_none.operating_envelope is None
    assert empty_none.to_dict()["query"] == {
        "files": ["src/a.py"],
        "component": None,
        "task": None,
        "diff": "--uncommitted",
    }
    assert empty_none.to_markdown() == "No security specification (eidos/security.md) found."

    # 2. Repo without eidos/security.md
    repo_no_sec, eidos_no_sec = _build_full_security_repo(tmp_path / "no_sec", include_security=False)
    idx_no_sec = ArchitecturalIndex(repo_root=repo_no_sec, eidos_dir=eidos_no_sec)
    try:
        idx_no_sec.sync()
        env_absent = build_security_envelope_slice(idx_no_sec, files=["src/api/ingest.py"])
        assert env_absent.security_spec is None
        assert env_absent.security_spec_path is None
        assert env_absent.operating_envelope is None
        assert env_absent.touched_entities == []
        assert env_absent.crossed_boundaries == []
        assert env_absent.trusted == []
        assert env_absent.out_of_scope == []
        assert env_absent.policies == []
        assert env_absent.invariants == []
        assert env_absent.to_markdown() == "No security specification (eidos/security.md) found."
    finally:
        idx_no_sec.close()

    # 3. Multi-seed envelope modes with security.md present
    repo, eidos_dir = _build_full_security_repo(tmp_path / "with_sec", include_security=True)
    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()

        # Glob file pattern
        env_glob = build_security_envelope_slice(idx, files="src/api/*.py")
        assert {e["id"] for e in env_glob.touched_entities} >= {"CMP-API-INGEST", "CMP-API-INTERNAL"}
        assert [b["id"] for b in env_glob.crossed_boundaries] == ["TB-API-INGEST"]

        # Test file resolving invariant owner -> CAP-BILLING -> DOM-BILLING (global trust) + component spec .md file
        env_test = build_security_envelope_slice(idx, files=["tests/test_api_ingest.py"])
        assert any(e["id"] in ("CAP-BILLING", "POL-INPUT-VALIDATION") for e in env_test.touched_entities)

        # Spec .md file for component and for security.md alone
        env_spec_md = build_security_envelope_slice(idx, files=["eidos/architecture/components/api-ingest.md"])
        assert [e["id"] for e in env_spec_md.touched_entities] == ["CMP-API-INGEST"]
        assert [b["id"] for b in env_spec_md.crossed_boundaries] == ["TB-API-INGEST"]

        env_sec_md = build_security_envelope_slice(idx, files=["eidos/security.md"])
        assert env_sec_md.touched_entities == []
        assert [b["id"] for b in env_sec_md.crossed_boundaries] == ["TB-API-INGEST", "TB-WEB-XSS"]

        # Component exact, substring, invariant, and SEC-* seeds
        env_cmp = build_security_envelope_slice(idx, component="CMP-API-INGEST")
        assert [b["id"] for b in env_cmp.crossed_boundaries] == ["TB-API-INGEST"]
        assert "**Component:** `CMP-API-INGEST`" in env_cmp.to_markdown()

        env_sub = build_security_envelope_slice(idx, component="api-ing")
        assert [e["id"] for e in env_sub.touched_entities] == ["CMP-API-INGEST"]

        env_inv = build_security_envelope_slice(idx, component=_INV_BILLING_SAFE)
        assert any(e["id"] == "CAP-BILLING" for e in env_inv.touched_entities)

        env_sec_comp = build_security_envelope_slice(idx, component="SEC-ACME")
        assert [b["id"] for b in env_sec_comp.crossed_boundaries] == ["TB-API-INGEST", "TB-WEB-XSS"]

        # Task seed (lexical FTS, zero semantic cache writes)
        env_task = build_security_envelope_slice(idx, task="Webhook Ingest Controller")
        assert any(e["id"] == "CMP-API-INGEST" for e in env_task.touched_entities)
        assert [b["id"] for b in env_task.crossed_boundaries] == ["TB-API-INGEST"]
        assert '**Task:** *"Webhook Ingest Controller"*' in env_task.to_markdown()

        # Public get_context_slice entry point also attaches security cleanly
        pub_sl = get_context_slice(
            files=["src/api/ingest.py"],
            eidos_dir=eidos_dir,
            repo_root=repo,
            tier="guardrails",
        )
        assert pub_sl.security is not None and pub_sl.security["id"] == "SEC-ACME"
    finally:
        idx.close()


def test_security_stage0_budget_compaction_stashing_and_backfill_edge_cases() -> None:
    """Verify Stage-0 security compaction/stashing, post-Stage-3 headroom backfill ahead of co_changed_files, and 0% primary/invariant/memory displacement."""
    # ArchitecturalContextSlice omits security when None and includes it when set.
    base_empty = ArchitecturalContextSlice()
    assert "security" not in base_empty.to_dict()
    base_with_sec = ArchitecturalContextSlice(security={"id": "SEC-BASE"})
    assert base_with_sec.to_dict()["security"] == {"id": "SEC-BASE"}

    def _make_sample_security() -> dict[str, Any]:
        return {
            "id": "SEC-BUDGET",
            "status": "active",
            "file_path": "eidos/security.md",
            "operating_envelope": {
                "deployment_model": ["local-cli", "ci-runner"],
                "privilege_model": "Single local OS user with full repository access and no privilege escalation.",
                "multi_tenant": False,
                "network_exposure": "loopback-only",
            },
            "crossed_boundaries": [
                {
                    "id": "TB-PR-INPUTS",
                    "title": "Fork PR Untrusted Input Boundary",
                    "matched_targets": ["CNT-CORE", "CMP-PARSER"],
                    "controls": "Enforce strict YAML schema validation, symlink containment, and linear-time regex scanning across all untrusted repository inputs.",
                }
            ],
            "out_of_scope": [
                {
                    "id": "OOS-TOCTOU",
                    "threat": "Same-user kernel filesystem TOCTOU race conditions during local CLI execution",
                    "reason": "Same-UID processes already hold equivalent read/write filesystem access.",
                    "delegated_to": "Host OS UID isolation",
                },
                {
                    "id": "OOS-WAF",
                    "threat": "Custom parser-level application firewalling for local developer workflows",
                    "reason": "Not applicable to local developer CLI threat model.",
                },
            ],
            "trusted": [
                {
                    "id": "TRUST-DEV-HOST",
                    "subject": "Developer workstation",
                    "precondition": "Single local OS user owns the repository and shell environment.",
                }
            ],
        }

    def _make_slice(
        *, include_security: bool, include_globals: bool = False, extra_1hop: int = 0
    ) -> TieredContextSlice:
        comps: list[dict[str, Any]] = [
            {
                "id": "CMP-PARSER",
                "title": "Spec Parser",
                "type": "tech/component",
                "container": "CNT-CORE",
                "source_path": "src/core/parser.py",
                "file_path": "eidos/architecture/components/parser.md",
            }
        ]
        reasons: dict[str, list[str]] = {"CMP-PARSER": ["Source file match on 'src/core/parser.py'"]}
        for i in range(extra_1hop):
            cid = f"CNT-DEP-{i}"
            comps.append(
                {
                    "id": cid,
                    "title": f"Secondary Dependency {i} " + ("detail " * 12),
                    "type": "tech/container",
                    "container_type": "library",
                    "runtime": "Python 3.12",
                    "source_path": f"src/dep_{i}",
                    "file_path": f"eidos/architecture/containers/dep_{i}.md",
                }
            )
            reasons[cid] = ["Internal dependency"]
        mems: list[dict[str, Any]] = [
            {
                "id": "MEM-ANCHORED-1",
                "category": "gotcha",
                "summary": "Keep parser linear-time to avoid catastrophic backtracking.",
                "guidance": "Use deterministic linear scans.",
                "freshness": "fresh",
                "match_scope": "anchored",
            }
        ]
        if include_globals:
            mems.append(
                {
                    "id": "MEM-GLOBAL-1",
                    "category": "feedback",
                    "summary": "Global repo convention note " + ("padding " * 25),
                    "guidance": "Global guidance " + ("detail " * 25),
                    "freshness": "fresh",
                    "match_scope": "global",
                }
            )
        invs = [
            {
                "id": _INV_PARSE_1,
                "rule": "Parser must reject malformed frontmatter deterministically without crashes.",
                "has_test_coverage": True,
                "test_binding": "tests/test_parser.py::test_malformed",
            },
            {
                "id": _INV_PARSE_2,
                "rule": "Parser must normalize CRLF line endings without shifting line counts.",
                "has_test_coverage": True,
                "test_binding": "tests/test_parser.py::test_crlf",
            },
        ]
        pols = [
            {
                "id": "POL-GIT-SOT",
                "title": "Git Source of Truth",
                "severity": "blocking",
                "file_path": "eidos/policies/git.md",
            }
        ]
        if include_security:
            reasons["SEC-BUDGET"] = ["Explicit security scope"]
        return TieredContextSlice(
            tier="guardrails",
            query={"files": ["src/core/parser.py"], "component": None, "task": None},
            components=comps,
            invariants=invs,
            policies=pols,
            memories=mems,
            security=_make_sample_security() if include_security else None,
            matched_reasons=reasons,
            provenance_tags={"SEC-BUDGET": {"provenance": "declared_spec", "confidence": "observed"}}
            if include_security
            else {},
        )

    # Measure exact baseline token size without security, with compact security, and with full security.
    sl_base = _make_slice(include_security=False)
    base_toks = sl_base._estimate_tokens()
    sl_full_probe = _make_slice(include_security=True)
    full_toks = sl_full_probe._estimate_tokens()
    full_json_toks = (len(orjson.dumps(sl_full_probe.to_dict(), option=orjson.OPT_INDENT_2)) + 24) // 4
    sl_compact_probe = _make_slice(include_security=True)
    sl_compact_probe._compact_security = True
    compact_toks = sl_compact_probe._estimate_tokens()
    compact_json_toks = (len(orjson.dumps(sl_compact_probe.to_dict(), option=orjson.OPT_INDENT_2)) + 24) // 4
    assert max(compact_toks, compact_json_toks) < max(full_toks, full_json_toks)

    # _state_signature distinguishes security presence and _compact_security state.
    sig_full = sl_full_probe._state_signature(1000)
    sig_compact = sl_compact_probe._state_signature(1000)
    sig_none = sl_base._state_signature(1000)
    assert sig_full != sig_compact != sig_none

    # Case 1: Global memory drops first so full security survives untouched when headroom opens.
    sl_glob = _make_slice(include_security=True, include_globals=True)
    glob_budget = max(full_toks, full_json_toks) + 15
    sl_glob._enforce_token_budget({"CMP-PARSER"}, tier_budgets={"guardrails": glob_budget})
    assert sl_glob.security is not None
    assert sl_glob._compact_security is False
    assert all(m["id"] != "MEM-GLOBAL-1" for m in sl_glob.memories)
    assert [m["id"] for m in sl_glob.memories] == ["MEM-ANCHORED-1"]

    # Case 2: Full security overflows budget, compact security fits -> Stage 0 sets _compact_security=True with 0% displacement!
    compact_budget = max(compact_toks, compact_json_toks) + 10
    assert compact_budget < max(full_toks, full_json_toks)
    sl_cmp = _make_slice(include_security=True)
    sl_cmp._enforce_token_budget({"CMP-PARSER"}, tier_budgets={"guardrails": compact_budget})
    assert sl_cmp.security is not None
    assert sl_cmp._compact_security is True
    assert [i["id"] for i in sl_cmp.invariants] == [_INV_PARSE_1, _INV_PARSE_2]
    assert [m["id"] for m in sl_cmp.memories] == ["MEM-ANCHORED-1"]
    cmp_sec_proj = sl_cmp.to_dict()["security"]
    assert set(cmp_sec_proj.keys()) == {
        "id",
        "file_path",
        "operating_envelope",
        "crossed_boundaries",
        "out_of_scope_ids",
    }
    assert cmp_sec_proj["out_of_scope_ids"] == ["OOS-TOCTOU", "OOS-WAF"]
    assert "controls" not in cmp_sec_proj["crossed_boundaries"][0]
    assert "OOS-TOCTOU" in sl_cmp.to_markdown()

    # Case 3: Tight budget where even compact security overflows initially -> Stage 0 stashes security BEFORE anchored memory/invariants -> 0% displacement!
    base_json_toks = (len(orjson.dumps(sl_base.to_dict(), option=orjson.OPT_INDENT_2)) + 24) // 4
    tight_budget = max(base_toks, base_json_toks) + 10
    assert tight_budget < max(compact_toks, compact_json_toks)
    sl_no_sec = _make_slice(include_security=False)
    sl_with_sec = _make_slice(include_security=True)
    sl_no_sec._enforce_token_budget({"CMP-PARSER"}, tier_budgets={"guardrails": tight_budget})
    sl_with_sec._enforce_token_budget({"CMP-PARSER"}, tier_budgets={"guardrails": tight_budget})
    assert sl_with_sec.security is None
    assert "security" not in sl_with_sec.to_dict()
    assert [c["id"] for c in sl_with_sec.components] == [c["id"] for c in sl_no_sec.components]
    assert [i["id"] for i in sl_with_sec.invariants] == [i["id"] for i in sl_no_sec.invariants]
    assert [p["id"] for p in sl_with_sec.policies] == [p["id"] for p in sl_no_sec.policies]
    assert [m["id"] for m in sl_with_sec.memories] == [m["id"] for m in sl_no_sec.memories]

    # Case 4a: Stage 0 stashes security due to a bulky 1-hop dependency; Stage 1b drops the 1-hop dep, and
    # post-Stage-3 backfill restores compact security AHEAD of co_changed_files!
    sl_backfill = _make_slice(include_security=True, extra_1hop=1)
    sl_backfill.components[-1]["title"] = "Huge Secondary Dependency " + ("padding " * 110)
    cochange_cands = [
        {
            "file": "src/core/sibling_a.py",
            "count": 5,
            "confidence": 0.8,
            "lift": 6.0,
            "source_file": "src/core/parser.py",
        },
        {
            "file": "src/core/sibling_b.py",
            "count": 4,
            "confidence": 0.7,
            "lift": 5.5,
            "source_file": "src/core/parser.py",
        },
    ]
    sl_backfill._enforce_token_budget(
        {"CMP-PARSER"},
        direct_inv_ids={_INV_PARSE_1},
        tier_budgets={"guardrails": compact_budget},
        cochanged_candidates=cochange_cands,
    )
    assert sl_backfill.security is not None
    assert sl_backfill._compact_security is True
    assert sl_backfill.co_changed_files == []
    assert sl_backfill.token_estimate <= compact_budget
    assert [i["id"] for i in sl_backfill.invariants] == [_INV_PARSE_1, _INV_PARSE_2]
    assert [m["id"] for m in sl_backfill.memories] == ["MEM-ANCHORED-1"]
    assert "SEC-BUDGET" in sl_backfill.matched_reasons

    # Case 4b: When Stage 1b frees enough headroom for FULL security, post-Stage-3 backfill restores full security!
    sl_backfill_full = _make_slice(include_security=True, extra_1hop=1)
    sl_backfill_full.components[-1]["title"] = "Huge Secondary Dependency " + ("padding " * 180)
    full_budget = max(full_toks, full_json_toks) + 25
    sl_backfill_full._enforce_token_budget(
        {"CMP-PARSER"},
        direct_inv_ids={_INV_PARSE_1},
        tier_budgets={"guardrails": full_budget},
    )
    assert sl_backfill_full.security is not None
    assert sl_backfill_full._compact_security is False
    assert sl_backfill_full.token_estimate <= full_budget
    assert "SEC-BUDGET" in sl_backfill_full.matched_reasons

    # Case 5: Anchor tier explicit security compaction & pre-compacted out_of_scope_ids projection fallback.
    sl_anchor = TieredContextSlice(
        tier="anchor",
        query={"component": "SEC-BUDGET"},
        security=_make_sample_security(),
        matched_reasons={"SEC-BUDGET": ["Explicit component parameter 'SEC-BUDGET'"]},
    )
    sl_anchor._enforce_token_budget(set(), tier_budgets={"anchor": 300})
    assert sl_anchor.token_estimate <= 300
    assert sl_anchor.security is not None
    assert sl_anchor._compact_security is True

    sl_precompact = TieredContextSlice(
        tier="guardrails",
        security={
            "id": "SEC-PRE",
            "file_path": "eidos/security.md",
            "operating_envelope": {},
            "out_of_scope_ids": ["OOS-1"],
        },
        _compact_security=True,
    )
    assert sl_precompact._project_security()["out_of_scope_ids"] == ["OOS-1"]
    assert TieredContextSlice(tier="guardrails", security=None)._project_security() is None


def test_security_context_facade_reexports_and_acyclicity() -> None:
    """Verify facade identity re-exports, strictly acyclic leaf imports on context/security.py, and < 1,200 LOC across all context modules."""
    for sym in (
        "SecurityEnvelopeSlice",
        "expand_security_scope_targets",
        "match_security_boundaries",
        "attach_security_context",
        "build_security_envelope_slice",
        "render_security_envelope_markdown",
    ):
        assert getattr(context_facade, sym) is getattr(security_mod, sym)

    repo_root = Path(__file__).resolve().parent.parent
    ctx_dir = repo_root / "src" / "eidos" / "core" / "index" / "context"
    for py_file in sorted(ctx_dir.glob("*.py")):
        loc = len(py_file.read_text(encoding="utf-8").splitlines())
        assert loc < 1200, f"{py_file.name} has {loc} LOC (must be < 1200)"

    sec_tree = ast.parse((ctx_dir / "security.py").read_text(encoding="utf-8"))
    forbidden_prefixes = (
        "eidos.core.index.context.resolve",
        "eidos.core.index.context.expand",
        "eidos.core.index.context.rank",
        "eidos.core.index.context.models",
        "eidos.core.index.context.render",
    )
    for node in ast.walk(sec_tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert node.module != "eidos.core.index.context", "security.py must never import context facade"
            assert not node.module.startswith(forbidden_prefixes), f"Forbidden import in security.py: {node.module}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name != "eidos.core.index.context"
                assert not alias.name.startswith(forbidden_prefixes)


def test_security_audit_regressions_envelope_budget_priority_and_tokens(tmp_path: Path) -> None:
    """Regression coverage for audit findings: non-target spec filtering in --envelope, sole security budget retention, exact SEC-* priority over LIKE, tokens.manifest resolution in --envelope, and strict bool multi_tenant."""
    # Nit #1: _normalize_operating_envelope must not coerce non-bool strings like "false" to True.
    norm_str_false = security_mod._normalize_operating_envelope(
        {"deployment_model": ["local-cli"], "privilege_model": "Single user", "multi_tenant": "false"}
    )
    assert "multi_tenant" not in norm_str_false
    assert (
        security_mod._normalize_operating_envelope(
            {"deployment_model": ["service"], "privilege_model": "Svc", "multi_tenant": False}
        )["multi_tenant"]
        is False
    )
    assert (
        security_mod._normalize_operating_envelope(
            {"deployment_model": ["service"], "privilege_model": "Svc", "multi_tenant": True}
        )["multi_tenant"]
        is True
    )

    # Seed repo with SYS-*-targeted TB, delta/memory/exploration specs, CMP-SEC-AUTH-GW, and DS-CORE tokens.manifest.
    _inv_sec_auth_rule = "INV-" + "SEC-AUTH-RULE"
    repo, eidos_dir = _build_full_security_repo(tmp_path / "audit_reg", include_security=False)
    _write_spec(
        eidos_dir / "security.md",
        f"""
---
type: tech/security
id: SEC-AUTH
title: "Auth Platform Security Scope"
status: active
version: "1.0.0"
operating_envelope:
  deployment_model:
    - local-cli
    - service
    - ci-runner
    - static-portal
  privilege_model: "Single local developer or CI runner user with full workspace read/write access and zero setuid daemon privilege escalation."
  multi_tenant: false
  network_exposure: loopback-only
trusted:
  - id: TRUST-GLOBAL-HOST
    subject: "Managed host"
    precondition: "Single-user OS isolation holds."
  - id: TRUST-API-NET
    subject: "Internal API VPC"
    precondition: "mTLS enforced at ingress."
    scope:
      - CNT-API
trust_boundaries:
  - id: TB-API-INGEST
    title: "External Webhook Ingestion Boundary"
    untrusted_inputs:
      - "Webhook JSON"
    targets:
      - CMP-API-INGEST
    controls: "Validate HMAC and JSON schema."
    policies:
      - POL-INPUT-VALIDATION
    invariants:
      - {_INV_BILLING_SAFE}
  - id: TB-SYS-ROOT
    title: "Root System Platform Boundary"
    untrusted_inputs:
      - "Untrusted workspace inputs"
    targets:
      - SYS-ACME
      - ARCH-ACME
    controls: "Enforce containment and strict parsing."
  - id: TB-TOKENS
    title: "Design System Token Manifest Boundary"
    untrusted_inputs:
      - "W3C DTCG JSON manifests"
    targets:
      - DS-CORE
    controls: "Sanitize token CSS variables before portal injection."
  - id: TB-WEB-XSS
    title: "Static Portal Rendering Boundary"
    untrusted_inputs:
      - "User-authored Markdown and token labels"
    targets:
      - CNT-WEB
    controls: "Escape HTML and enforce strict CSP."
out_of_scope:
  - id: OOS-SAME-USER-TOCTOU
    threat: "Same-UID local filesystem TOCTOU races"
    reason: "Equivalent OS user privilege."
  - id: OOS-CUSTOM-WAF
    threat: "Application-layer regex WAF"
    reason: "Handled at edge gateway."
  - id: OOS-SHELL-SMUGGLING
    threat: "Compromised shell environment variables"
    reason: "Developer shell is trusted."
  - id: OOS-MULTI-TENANT
    threat: "Multi-tenant sandboxing"
    reason: "Single-tenant deployment."
---
# Security Scope: Auth Platform Security Scope
""",
    )
    _write_spec(
        eidos_dir / "architecture" / "components" / "sec-auth-gw.md",
        f"""
---
type: tech/component
id: CMP-SEC-AUTH-GW
title: "Security Auth Gateway"
container: CNT-API
status: active
source_path: "src/api/auth_gw.py"
domain: DOM-BILLING
invariants:
  - id: {_inv_sec_auth_rule}
    rule: "Gateway rejects unsigned auth tokens."
    test_binding: "tests/test_api_ingest.py::test_ingest_validates_payload"
---
# Component: Security Auth Gateway
""",
    )
    (repo / "src" / "api" / "auth_gw.py").write_text("def check_auth() -> bool:\n    return True\n", encoding="utf-8")

    # Design system with external repo-root token manifest + in-source-path token manifest
    _write_spec(
        eidos_dir / "design" / "systems" / "core" / "system.md",
        """
---
type: design/system
id: DS-CORE
title: "Core Design Tokens"
status: active
tokens:
  spec_format: w3c_design_tokens
  manifest: tokens/design.json
---
# Design System: Core
""",
    )
    (repo / "tokens").mkdir(parents=True, exist_ok=True)
    (repo / "tokens" / "design.json").write_text('{"color": {"primary": {"$value": "#112233"}}}\n', encoding="utf-8")
    _write_spec(
        eidos_dir / "design" / "systems" / "web" / "system.md",
        """
---
type: design/system
id: DS-WEB-SRC
title: "Web Inline Tokens"
status: active
tokens:
  spec_format: w3c_design_tokens
  manifest: src/web/tokens.json
---
# Design System: Web Inline
""",
    )
    (repo / "src" / "web" / "tokens.json").write_text('{"spacing": {"sm": {"$value": "4px"}}}\n', encoding="utf-8")

    # Non-target operational specs (delta/mutation, agent/memory, product/exploration)
    _write_spec(
        eidos_dir / "deltas" / "dlt-2027-050-sec-plan.md",
        """
---
type: delta/mutation
id: DLT-2027-050-SEC-PLAN
title: "Planned Security Scope Update"
status: proposed
intent:
  kind: feature
  motivation: "Update security scope."
mutations:
  - operation: modify
    target: SEC-AUTH
---
# SpecDelta: Planned Security Scope Update
""",
    )
    _write_spec(
        eidos_dir / "memory" / "mem-2027-note.md",
        """
---
type: agent/memory
id: MEM-2027-NOTE
title: "Operational CI note"
category: project
status: active
summary: "Always run pytest with -q in CI."
verified_at: "2027-01-01"
targets:
  entities:
    - CNT-API
---
# Memory: Operational CI note

## Guidance
Run pytest -q.
""",
    )
    _write_spec(
        eidos_dir / "explorations" / "exp-2027-spike.md",
        """
---
type: product/exploration
id: EXP-2027-SPIKE
title: "Prototype Spike"
status: proposed
hypothesis: "Evaluate caching strategy."
---
# Exploration: Prototype Spike
""",
    )

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()

        # Blocker #1a: Planned Mode diff (security.md + delta) MUST surface all TB-* boundaries and all TRUST-*.
        env_planned = build_security_envelope_slice(
            idx, files=["eidos/security.md", "eidos/deltas/dlt-2027-050-sec-plan.md"]
        )
        assert env_planned.touched_entities == []
        assert [b["id"] for b in env_planned.crossed_boundaries] == [
            "TB-API-INGEST",
            "TB-SYS-ROOT",
            "TB-TOKENS",
            "TB-WEB-XSS",
        ]
        assert [t["id"] for t in env_planned.trusted] == ["TRUST-GLOBAL-HOST", "TRUST-API-NET"]

        # Blocker #1b: Delta/memory/exploration-only diffs MUST NOT populate touched_entities or fire SYS-*/ARCH-* boundaries.
        for non_target_file in (
            "eidos/deltas/dlt-2027-050-sec-plan.md",
            "eidos/memory/mem-2027-note.md",
            "eidos/explorations/exp-2027-spike.md",
        ):
            env_nt = build_security_envelope_slice(idx, files=[non_target_file])
            assert env_nt.touched_entities == [], (
                f"Unexpected touched_entities for {non_target_file}: {env_nt.touched_entities}"
            )
            assert env_nt.crossed_boundaries == [], (
                f"False boundary fired for {non_target_file}: {env_nt.crossed_boundaries}"
            )
            assert [t["id"] for t in env_nt.trusted] == ["TRUST-GLOBAL-HOST"]

        for non_target_id in ("DLT-2027-050-SEC-PLAN", "MEM-2027-NOTE", "EXP-2027-SPIKE"):
            env_nt_c = build_security_envelope_slice(idx, component=non_target_id)
            assert env_nt_c.touched_entities == [], f"Unexpected touched_entities for {non_target_id}"
            assert env_nt_c.crossed_boundaries == [], f"False boundary fired for {non_target_id}"

        # Warning #2: Exact -c SEC-AUTH MUST NOT be shadowed by CMP-SEC-AUTH-GW or sibling invariants.
        sl_exact_anchor = idx.get_tiered_context_slice(component="SEC-AUTH", tier="anchor", use_semantic=False)
        assert sl_exact_anchor.components == []
        assert sl_exact_anchor.security is not None
        assert sl_exact_anchor.security["id"] == "SEC-AUTH"
        assert "SEC-AUTH" in sl_exact_anchor.matched_reasons
        assert sl_exact_anchor.token_estimate <= 300
        assert (len(orjson.dumps(sl_exact_anchor.to_dict(), option=orjson.OPT_INDENT_2)) + 24) // 4 <= 300
        assert "## Security Scope (SEC-AUTH)" in sl_exact_anchor.to_markdown()

        sl_exact_guard = idx.get_tiered_context_slice(component="SEC-AUTH", tier="guardrails", use_semantic=False)
        assert sl_exact_guard.components == []
        assert sl_exact_guard.security is not None
        assert sl_exact_guard.security["id"] == "SEC-AUTH"
        assert "SEC-AUTH" in sl_exact_guard.matched_reasons

        # Warning #1: Explicit -f eidos/security.md on anchor tier MUST also preserve compact security within 300 tok.
        sl_file_anchor = idx.get_tiered_context_slice(files=["eidos/security.md"], tier="anchor", use_semantic=False)
        assert sl_file_anchor.security is not None
        assert sl_file_anchor.security["id"] == "SEC-AUTH"
        assert "SEC-AUTH" in sl_file_anchor.matched_reasons
        assert sl_file_anchor.token_estimate <= 300
        assert (len(orjson.dumps(sl_file_anchor.to_dict(), option=orjson.OPT_INDENT_2)) + 24) // 4 <= 300

        # Warning #3: --envelope -f tokens/design.json resolves DS-CORE and crosses TB-TOKENS (and handles in-source .json too).
        env_tok = build_security_envelope_slice(idx, files=["tokens/design.json"])
        assert [e["id"] for e in env_tok.touched_entities] == ["DS-CORE"]
        assert [b["id"] for b in env_tok.crossed_boundaries] == ["TB-SYS-ROOT", "TB-TOKENS"]
        assert env_tok.crossed_boundaries[1]["matched_targets"] == ["DS-CORE"]

        env_web_tok = build_security_envelope_slice(idx, files=["src/web/tokens.json"])
        touched_web_ids = {e["id"] for e in env_web_tok.touched_entities}
        assert {"CNT-WEB", "DS-WEB-SRC"} <= touched_web_ids
        assert "TB-WEB-XSS" in [b["id"] for b in env_web_tok.crossed_boundaries]
    finally:
        idx.close()

    # Warning #1b: Sole explicit security with 15 TB-* entries on guardrails (and tiny custom budget + memories) never drops to None.
    many_tbs = [
        {
            "id": f"TB-BOUNDARY-{i:02d}",
            "title": f"Untrusted External Ingress Surface Number {i:02d} With Long Descriptive Title",
            "matched_targets": [],
            "controls": f"Enforce strict schema validation and containment checks for surface {i:02d}.",
        }
        for i in range(1, 16)
    ]
    many_oos = [
        {
            "id": f"OOS-THREAT-{i:02d}",
            "threat": f"Excluded threat class {i:02d}",
            "reason": "Out of operating envelope.",
        }
        for i in range(1, 9)
    ]
    bulky_sec = {
        "id": "SEC-HUGE",
        "status": "active",
        "file_path": "eidos/security.md",
        "operating_envelope": {
            "deployment_model": ["local-cli", "service", "ci-runner", "static-portal"],
            "privilege_model": "Single unprivileged OS account with full local repository access and no privilege escalation across processes.",
            "multi_tenant": False,
            "network_exposure": "loopback-only",
        },
        "crossed_boundaries": many_tbs,
        "out_of_scope": many_oos,
        "trusted": [{"id": "TRUST-HOST", "subject": "Host", "precondition": "Single user"}],
    }
    sl_huge_guard = TieredContextSlice(
        tier="guardrails",
        query={"component": "SEC-HUGE"},
        security=dict(bulky_sec),
        memories=[
            {
                "id": "MEM-ANCHOR-SEC",
                "category": "project",
                "summary": "Secondary memory note " + ("detail " * 15),
                "guidance": "Guidance text " + ("padding " * 15),
                "freshness": "fresh",
                "match_scope": "anchored",
            }
        ],
        matched_reasons={"SEC-HUGE": ["Explicit component parameter 'SEC-HUGE'"]},
    )
    sl_huge_guard._enforce_token_budget(set(), tier_budgets={"guardrails": 1000})
    assert sl_huge_guard.security is not None
    assert sl_huge_guard.security["id"] == "SEC-HUGE"
    assert sl_huge_guard._compact_security is True
    assert sl_huge_guard.token_estimate <= 1000
    assert (len(orjson.dumps(sl_huge_guard.to_dict(), option=orjson.OPT_INDENT_2)) + 24) // 4 <= 1000
    assert "SEC-HUGE" in sl_huge_guard.matched_reasons

    # Extreme tiny custom budget trims boundaries, out_of_scope_ids, privilege_model, and deployment_model while keeping security non-None.
    sl_tiny = TieredContextSlice(
        tier="anchor",
        query={"component": "SEC-HUGE"},
        security=dict(bulky_sec),
        matched_reasons={"SEC-HUGE": ["Explicit component parameter 'SEC-HUGE'"]},
    )
    sl_tiny._enforce_token_budget(set(), tier_budgets={"anchor": 140})
    assert sl_tiny.security is not None
    assert sl_tiny.security["id"] == "SEC-HUGE"
    assert sl_tiny._compact_security is True
    assert sl_tiny.token_estimate <= 140
