"""Wave 4 Portal backend and SPA bundle deduplication tests (INV-PORTAL-UNIFIED-STAGE-DRAWER-AND-SELECTION)."""

from __future__ import annotations

import re
import subprocess
import threading
import urllib.request
from pathlib import Path

import orjson

from eidos.core.lifecycle.initializer import init_repository
from eidos.core.spec.validator import SpecValidator
from eidos.portal.assets import get_portal_html_template
from eidos.portal.frontend.scripts.build_assets import validate_bundle
from eidos.portal.generator import (
    _add_unique,
    _extract_exploration_fields,
    build_validation_summary,
    get_portal_data,
)
from eidos.portal.mermaid import (
    _clean_mermaid_summary,
    _extract_or_generate_flow_mermaid,
    _generate_c4_containers_mermaid,
    _humanize_token,
)
from eidos.portal.server import EidosPortalHandler, PortalThreadingHTTPServer


def test_inv_portal_unified_stage_drawer_and_selection(tmp_path: Path) -> None:
    """Verify INV-PORTAL-UNIFIED-STAGE-DRAWER-AND-SELECTION across PortalGenerator, PortalServer,
    Mermaid flow/prefix extraction, fence-aware AsciiDoc H2 summaries, and bundle.html.gz."""
    # 1. ARCH-* and MEM-* prefix recognition + _add_unique helper
    items: list[str] = []
    _add_unique(items, "CNT-BILLING")
    _add_unique(items, "CNT-BILLING")
    _add_unique(items, "")
    assert items == ["CNT-BILLING"]

    assert _humanize_token("ARCH-ACME") == "Acme"
    assert _humanize_token("MEM-CACHE-1234") == "Cache 1234"
    summary_prose = _clean_mermaid_summary("Coordinates ARCH-ACME topology and MEM-CACHE-1234 notes.")
    assert "ARCH-ACME" not in summary_prose
    assert "MEM-CACHE-1234" not in summary_prose
    assert "Acme" in summary_prose and "Cache 1234" in summary_prose

    # 2. _extract_or_generate_flow_mermaid delegates to extract_mermaid_blocks
    #    (ignores //// comments and [source,asciidoc] examples; supports [source,mermaid], .Title, .... and ----- fences)
    commented_and_titled_flow = "\n".join(
        [
            "////",
            "[mermaid]",
            "----",
            "flowchart LR",
            "  CommentedOut --> NeverUsed",
            "----",
            "////",
            "",
            "[source,asciidoc]",
            "----",
            "[mermaid]",
            "....",
            "flowchart LR",
            "  ExampleOnly --> Ignored",
            "....",
            "----",
            "",
            "[source,mermaid]",
            ".Checkout Sequence",
            "....",
            '%%{init: {"securityLevel": "loose"}}%%',
            "sequenceDiagram",
            "  participant Web as CLT-SHOP",
            '  Web->>Web: Inspect "ARCH-ACME" and "MEM-CACHE-1234"',
            '  click Web "javascript:alert(1)"',
            "....",
        ]
    )
    extracted_mermaid = _extract_or_generate_flow_mermaid(
        "FLOW-CHECKOUT",
        "cross_client",
        [],
        commented_and_titled_flow,
        clients_by_id={"CLT-SHOP": "Shopfront Web"},
    )
    assert "CommentedOut" not in extracted_mermaid
    assert "ExampleOnly" not in extracted_mermaid
    assert "securityLevel" not in extracted_mermaid
    assert "javascript:" not in extracted_mermaid
    assert "participant Web as Shopfront Web" in extracted_mermaid
    assert "ARCH-ACME" not in extracted_mermaid and "Acme" in extracted_mermaid
    assert "MEM-CACHE-1234" not in extracted_mermaid and "Cache 1234" in extracted_mermaid

    five_dash_flow = "[mermaid]\n-----\nflowchart TD\n  StartNode --> FinishNode\n-----\n"
    assert "StartNode --> FinishNode" in _extract_or_generate_flow_mermaid(
        "FLOW-FIVE-DASH",
        "client_internal",
        [],
        five_dash_flow,
    )

    directive_only_flow = '[mermaid]\n----\n%%{init: {"theme": "dark"}}%%\n----\n'
    assert _extract_or_generate_flow_mermaid("FLOW-EMPTY-DIR", "client_internal", [], directive_only_flow) == (
        "flowchart LR\n  Start --> End"
    )

    # 3. _append_actor_edge and collapsed chosen_ctrs contract-edge formatting in _generate_c4_containers_mermaid
    containers_fixture = [
        {
            "id": "CNT-CLI",
            "title": "Merchant CLI",
            "container_type": "cli_app",
            "tier": "tier_presentation",
            "dependencies": {"internal_containers": ["CNT-BILLING"]},
            "contracts": {"provides": [], "consumes": ["CTR-BILLING-HTTP"]},
        },
        {
            "id": "CNT-PORTAL",
            "title": "Merchant Portal",
            "container_type": "web_app",
            "tier": "tier_presentation",
            "dependencies": {"internal_containers": ["CNT-BILLING"]},
            "contracts": {"provides": [], "consumes": []},
        },
        {
            "id": "CNT-BILLING",
            "title": "Billing Core",
            "container_type": "service",
            "tier": "tier_service",
            "dependencies": {"internal_containers": []},
            "contracts": {"provides": ["CTR-BILLING-HTTP"], "consumes": []},
        },
    ]
    contracts_fixture = [
        {
            "id": "CTR-BILLING-HTTP",
            "title": "Billing HTTP API",
            "protocol": "rest_http",
            "container": "CNT-BILLING",
        }
    ]
    c4_with_personas = _generate_c4_containers_mermaid(
        containers_fixture,
        system_id="SYS-ACME",
        system_title="Acme Commerce",
        contracts=contracts_fixture,
        personas=[
            {"id": "PER-DEV", "title": "Platform Engineer", "role": "Developer"},
            {"id": "PER-AUDITOR", "title": "External Auditor", "role": "Compliance"},
        ],
    )
    assert 'PER_DEV ==>|"Runs CLI Commands"| CNT_CLI' in c4_with_personas
    assert 'PER_DEV ==>|"Browses Application"| CNT_PORTAL' in c4_with_personas
    assert 'PER_AUDITOR ==>|"Runs Commands"| CNT_CLI' in c4_with_personas
    assert 'CNT_CLI -->|"REST HTTP • Billing HTTP API"| CNT_BILLING' in c4_with_personas
    assert 'CNT_PORTAL -->|"REST HTTP • Billing HTTP API"| CNT_BILLING' in c4_with_personas

    c4_without_personas = _generate_c4_containers_mermaid(
        containers_fixture,
        system_id="SYS-ACME",
        system_title="Acme Commerce",
        contracts=contracts_fixture,
        personas=[],
    )
    assert 'ACTOR_USERS ==>|"Runs Commands"| CNT_CLI' in c4_without_personas
    assert 'ACTOR_USERS ==>|"Accesses Interface"| CNT_PORTAL' in c4_without_personas

    # 4. Fence-aware AsciiDoc H2 summaries, invariant lookup table, and shared build_validation_summary
    ws = tmp_path / "acme_repo"
    ws.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=str(ws), check=True)
    subprocess.run(["git", "config", "user.email", "dev@acme.example"], cwd=str(ws), check=True)
    subprocess.run(["git", "config", "user.name", "Acme Dev"], cwd=str(ws), check=True)
    init_repository(ws, title="Acme Commerce System")
    eidos_dir = ws / "eidos"

    for rel_dir in (
        "architecture/containers",
        "architecture/components",
        "domains/commerce/capabilities",
        "policies",
        "design/systems/acme/components",
        "explorations",
    ):
        (eidos_dir / rel_dir).mkdir(parents=True, exist_ok=True)
    (ws / "src" / "billing").mkdir(parents=True, exist_ok=True)
    (ws / "src" / "billing" / "ledger.py").write_text("LEDGER_VERSION = 1\n", encoding="utf-8")
    (ws / "tests").mkdir(parents=True, exist_ok=True)

    inv_pol = "INV-" + "SYNTH-POL-01"
    inv_cap = "INV-" + "SYNTH-CAP-01"
    inv_uic = "INV-" + "SYNTH-UIC-01"
    inv_cmp = "INV-" + "SYNTH-CMP-01"
    inv_cnt = "INV-" + "SYNTH-CNT-01"

    (ws / "tests" / "test_acme.py").write_text(
        f"def test_rules():\n    # {inv_pol} {inv_cap} {inv_uic} {inv_cmp} {inv_cnt}\n    assert True\n",
        encoding="utf-8",
    )

    (eidos_dir / "architecture" / "containers" / "billing.adoc").write_text(
        f"---\ntype: tech/container\nid: CNT-BILLING\ntitle: Billing Service\nstatus: active\n"
        f"container_type: service\nruntime: Python 3.12\nsource_path: src/billing\ndomain: DOM-COMMERCE\n"
        f"invariants:\n  - id: {inv_cnt}\n    rule: ''\n    test_binding: tests/test_acme.py::test_rules\n---\n"
        "= Container: Billing Service\n\n"
        "////\n== Architectural Boundary\nCommented out fake boundary.\n////\n\n"
        "----\n== Architectural Boundary\nFenced fake boundary.\n----\n\n"
        "== Architectural Boundary\nProcesses multi-currency invoices\nand reconciles settlements.\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "ledger.adoc").write_text(
        f"---\ntype: tech/component\nid: CMP-LEDGER\ntitle: Ledger Engine\ncontainer: CNT-BILLING\n"
        f"status: active\nsource_path: src/billing/ledger.py\n"
        f"invariants:\n  - id: {inv_cmp}\n    rule: ''\n    test_binding: tests/test_acme.py::test_rules\n---\n"
        "= Component: Ledger Engine\n\n"
        "----\n== Responsibility\nFenced fake responsibility.\n----\n\n"
        "== Responsibility\nAppends double-entry journal rows\nacross shards.\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "commerce" / "domain.adoc").write_text(
        "---\ntype: product/domain\nid: DOM-COMMERCE\ntitle: Commerce Domain\nstatus: active\nclassification: core\n---\n"
        "= Domain: Commerce Domain\n\n"
        "////\n== Domain Vision\nCommented fake vision.\n////\n\n"
        "== Domain Vision\nUnifies order capture\nand merchant settlement.\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "commerce" / "capabilities" / "invoicing.adoc").write_text(
        f"---\ntype: product/capability\nid: CAP-INVOICING\ntitle: Automated Invoicing\n"
        f"domain: DOM-COMMERCE\nstatus: active\nversion: '1.0.0'\n"
        f"technical:\n  containers:\n    - CNT-BILLING\n  invariants:\n"
        f"    - id: {inv_cap}\n      rule: Balance debits and credits.\n"
        f"      test_binding: tests/test_acme.py::test_rules\n---\n"
        "= Capability: Automated Invoicing\n\n"
        "----\n== Job To Be Done\nFenced fake JTBD.\n----\n\n"
        "== Job To Be Done (JTBD)\nIssue accurate tax invoices\non every billing cycle.\n",
        encoding="utf-8",
    )
    (eidos_dir / "policies" / "compliance.adoc").write_text(
        f"---\ntype: product/policy\nid: POL-COMPLIANCE\ntitle: Compliance Policy\nstatus: active\n"
        f"category: security\nseverity: warning\n"
        f"invariants:\n  - id: {inv_pol}\n    rule: ''\n    test_binding: tests/test_acme.py::test_rules\n---\n"
        "= Policy: Compliance Policy\n\n== Policy Statement\nEnforce audit trails.\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "systems" / "acme" / "system.adoc").write_text(
        "---\ntype: design/system\nid: DS-ACME\ntitle: Acme Design\nstatus: active\n---\n= Acme Design\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "systems" / "acme" / "components" / "card.adoc").write_text(
        f"---\ntype: design/ui-component\nid: UIC-INVOICE-CARD\ntitle: Invoice Card\n"
        f"design_system: DS-ACME\ncategory: data-display\nstatus: active\n"
        f"invariants:\n  - id: {inv_uic}\n    rule: ''\n    test_binding: tests/test_acme.py::test_rules\n---\n"
        "= UI Component: Invoice Card\n",
        encoding="utf-8",
    )
    (eidos_dir / "explorations" / "exp-2026-042.adoc").write_text(
        "---\ntype: product/exploration\nid: EXP-2026-042\ntitle: Batch Settlement Spike\nstatus: adopted\n"
        "decision:\n  outcome: adopted\n  resulting_deltas:\n    - DLT-2026-099\n---\n"
        "= Exploration: Batch Settlement Spike\n\n"
        "////\n* *Hypothesis*: Fake commented hypothesis.\n* *Exit Criteria*: Fake commented criterion.\n////\n\n"
        "----\n== Core Hypothesis\nFake fenced hypothesis.\n== Exit Criteria\n* Fake fenced criterion.\n"
        "== Outcome & Learnings\n* *Recommendation*: Fake fenced rec.\n----\n\n"
        "== 1. Scope\n* *Hypothesis*: Streaming settlement batches\ncuts lock contention.\n"
        "* *Exit Criteria*: p99 latency under 25ms.\n\n"
        "== Findings & Learnings\nBatching reduced write amplification\nby 68%.\n\n"
        "== Outcome & Learnings\n* *Recommendation*: Roll out streaming settlement.\n",
        encoding="utf-8",
    )
    # Add one intentionally invalid spec so schema_errors normalization is exercised end-to-end
    (eidos_dir / "policies" / "broken.adoc").write_text(
        "---\ntype: product/policy\nid: bad_id\n---\n= Broken\n",
        encoding="utf-8",
    )

    pdata = get_portal_data(eidos_dir)

    cnt_entry = next(c for c in pdata["components"] if c["id"] == "CNT-BILLING")
    assert cnt_entry["responsibility"] == "Processes multi-currency invoices and reconciles settlements."
    cmp_entry = cnt_entry["internal_components"][0]
    assert cmp_entry["responsibility"] == "Appends double-entry journal rows across shards."

    dom_entry = next(d for d in pdata["domains"] if d["id"] == "DOM-COMMERCE")
    assert dom_entry["mission"] == "Unifies order capture and merchant settlement."

    cap_entry = next(c for c in pdata["capabilities"] if c["id"] == "CAP-INVOICING")
    assert cap_entry["summary"] == "Issue accurate tax invoices on every billing cycle."

    exp_entry = next(e for e in pdata["explorations"] if e["id"] == "EXP-2026-042")
    assert exp_entry["hypothesis"] == "Streaming settlement batches cuts lock contention."
    assert exp_entry["exit_criteria"] == ["p99 latency under 25ms."]
    assert exp_entry["findings"] == "Batching reduced write amplification by 68%."
    assert exp_entry["recommendation"] == "Roll out streaming settlement."

    # Exercise section-based Exit Criteria (with fenced block ignored) directly on _extract_exploration_fields
    sec_ec, sec_find, sec_rec = _extract_exploration_fields(
        fm={},
        body=(
            "----\n== Exit Criteria\n* Fake fenced item\n----\n\n"
            "== Exit Criteria\nZero dropped settlement events.\n\n"
            "== Recommendation\n* Adopt partitioned queues.\n"
        ),
        decision_dict={},
        outcome="adopted",
        resulting_deltas=[],
        findings="",
    )
    assert sec_ec == ["Zero dropped settlement events."]
    assert sec_find == "Adopt partitioned queues."
    assert "Adopt partitioned queues." in sec_rec

    # Column-0 inline triple-backtick spans (```` ```inline``` ````) and unclosed fences must NOT swallow sections,
    # while closed Markdown fences (```` ```yaml ... ``` ````) still strip fenced decoys cleanly.
    inline_ec, inline_find, inline_rec = _extract_exploration_fields(
        fm={},
        body=(
            "```inline_token``` stays prose at column 0.\n"
            "```yaml\n"
            "=== Exit Criteria\n"
            "* Decoy inside closed markdown fence\n"
            "```\n"
            "```unclosed_fence_without_closing_marker\n\n"
            "=== Exit Criteria\n"
            "* Keep column-0 inline backtick spans intact.\n\n"
            "=== Outcome & Learnings\n"
            "* **Findings**: Preserved prose after unclosed fence.\n"
            "* **Recommendation**: Ship fence-safe parser.\n"
        ),
        decision_dict={},
        outcome="adopted",
        resulting_deltas=[],
        findings="",
    )
    assert inline_ec == ["Keep column-0 inline backtick spans intact."]
    assert inline_find == "Preserved prose after unclosed fence."
    assert inline_rec == "Ship fence-safe parser."

    # Verify 5-way invariant lookup defaults & policy severity preservation
    inv_by_id = {i["id"]: i for i in pdata["invariants"]}
    assert inv_by_id[inv_pol]["category"] == "security"
    assert inv_by_id[inv_pol]["severity"] == "warning"
    assert inv_by_id[inv_pol]["rule"] == "Policy invariant rule."
    assert inv_by_id[inv_pol]["source_type"] == "policy (POL-COMPLIANCE)"

    assert inv_by_id[inv_cap]["category"] == "capability"
    assert inv_by_id[inv_cap]["rule"] == "Balance debits and credits."
    assert "severity" not in inv_by_id[inv_cap]

    assert inv_by_id[inv_uic]["category"] == "design"
    assert inv_by_id[inv_uic]["rule"] == "UI component invariant."
    assert inv_by_id[inv_uic]["source_type"] == "ui_component (UIC-INVOICE-CARD)"

    assert inv_by_id[inv_cmp]["category"] == "architecture"
    assert inv_by_id[inv_cmp]["rule"] == "Component technical invariant."
    assert inv_by_id[inv_cmp]["source_type"] == "component (CMP-LEDGER)"

    assert inv_by_id[inv_cnt]["category"] == "architecture"
    assert inv_by_id[inv_cnt]["rule"] == "Container operational invariant."
    assert inv_by_id[inv_cnt]["source_type"] == "container (CNT-BILLING)"

    # Verify build_validation_summary parity across SpecValidator, get_portal_data, and live /api/validate
    direct_report = SpecValidator().validate_directory(eidos_dir)
    direct_summary = build_validation_summary(direct_report, ws.resolve())
    assert pdata["validation"] == direct_summary
    assert "eidos/policies/broken.adoc" in direct_summary["schema_errors"]

    orig_eidos_dir = EidosPortalHandler.eidos_dir
    EidosPortalHandler.eidos_dir = eidos_dir
    EidosPortalHandler._cache_key = None
    EidosPortalHandler._cached_portal_data = None
    EidosPortalHandler._cached_validation_key = None
    EidosPortalHandler._cached_validation_res = None
    httpd = PortalThreadingHTTPServer(("127.0.0.1", 0), EidosPortalHandler)
    port = int(httpd.server_address[1])
    srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    srv_thread.start()
    try:
        # Cold /api/validate (before /api/data cache is warm) uses build_validation_summary directly
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/validate", timeout=5.0) as resp:
            live_val_cold = orjson.loads(resp.read())
        assert live_val_cold == direct_summary

        # Warm /api/data then reset _cached_validation_key to test cached_data["validation"] reuse path
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/data", timeout=5.0) as resp_data:
            live_data = orjson.loads(resp_data.read())
        assert live_data["validation"] == direct_summary
        EidosPortalHandler._cached_validation_key = None
        EidosPortalHandler._cached_validation_res = None
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/validate", timeout=5.0) as resp_warm:
            live_val_warm = orjson.loads(resp_warm.read())
        assert live_val_warm == direct_summary
    finally:
        httpd.shutdown()
        httpd.server_close()
        EidosPortalHandler.eidos_dir = orig_eidos_dir

    # 5. Air-gapped bundle parity and consolidated primitive presence
    bundle_html = get_portal_html_template()
    assert validate_bundle(bundle_html) == []
    assert not re.search(r'<(?:script|link)\b[^>]+(?:src|href)=["\']https?://', bundle_html, re.IGNORECASE)
    assert "flowFullscreenDialog" in bundle_html
    assert "Open in Full Reader" in bundle_html


def test_exploration_h3_subsection_fallback_ignores_fenced_and_commented_decoys(tmp_path: Path) -> None:
    """Verify generic EXP-2026-099 extracts H3+ (===) Exit Criteria, Hypothesis, Findings, and Outcome & Learnings while ignoring fenced and //// commented decoys."""
    ws = tmp_path / "acme_spike_repo"
    ws.mkdir()
    init_repository(ws, title="Acme Telemetry System")
    eidos_dir = ws / "eidos"
    exp_dir = eidos_dir / "explorations"
    exp_dir.mkdir(parents=True, exist_ok=True)

    (exp_dir / "exp-2026-099.adoc").write_text(
        "---\n"
        "type: product/exploration\n"
        "id: EXP-2026-099\n"
        "title: Adaptive Ring-Buffer Telemetry Spike\n"
        "status: adopted\n"
        "decision:\n"
        "  outcome: adopted\n"
        "  resulting_deltas:\n"
        "    - DLT-2026-088\n"
        "---\n"
        "= Exploration: Adaptive Ring-Buffer Telemetry Spike\n\n"
        "////\n"
        "=== Hypothesis\n"
        "Commented decoy hypothesis must be ignored.\n\n"
        "=== Exit Criteria\n"
        "* Commented decoy criterion.\n\n"
        "=== Findings\n"
        "Commented decoy finding.\n\n"
        "=== Outcome & Learnings\n"
        "* **Recommendation**: Commented decoy recommendation.\n"
        "////\n\n"
        "[source,asciidoc]\n"
        "----\n"
        "=== Hypothesis\n"
        "Fenced decoy hypothesis must be ignored.\n\n"
        "=== Exit Criteria\n"
        "* Fenced decoy criterion.\n\n"
        "=== Findings\n"
        "Fenced decoy finding.\n\n"
        "=== Outcome & Learnings\n"
        "* **Recommendation**: Fenced decoy recommendation.\n"
        "----\n\n"
        "== 1. Framing\n\n"
        "=== Hypothesis\n"
        "Lock-free per-core ring buffers cut p99 telemetry drop rates below 0.01%.\n\n"
        "== 2. Questions & Spikes\n\n"
        "=== Executed Spikes\n"
        "* Benchmarked 8-thread producer contention.\n\n"
        "=== Benchmark Table vs. Exit Criteria\n"
        '[cols="1,1", options="header"]\n'
        "|===\n"
        "| Metric | Target\n"
        "| Throughput\n"
        "* table cell line that must never leak as a bullet\n"
        "| 1M/s\n"
        "|===\n\n"
        "=== Exit Criteria Status\n"
        "* **Max duration (`3_days`)**: Met across all load profiles.\n"
        "* **Zero producer mutexes**: Met via atomic head/tail cursors.\n"
        "* **p99 enqueue latency `< 200ns`**: Met (`118ns` observed).\n\n"
        "=== Findings\n"
        "* **Findings**: Per-core ring buffers eliminated lock convoys under bursty workloads.\n\n"
        "=== Outcome & Learnings\n"
        "* **Recommendation**: Adopt per-core ring buffers in the collector agent.\n",
        encoding="utf-8",
    )

    pdata = get_portal_data(eidos_dir)
    exp99 = next(e for e in pdata["explorations"] if e["id"] == "EXP-2026-099")
    assert exp99["hypothesis"] == "Lock-free per-core ring buffers cut p99 telemetry drop rates below 0.01%."
    assert exp99["exit_criteria"] == [
        "**Max duration (`3_days`)**: Met across all load profiles.",
        "**Zero producer mutexes**: Met via atomic head/tail cursors.",
        "**p99 enqueue latency `< 200ns`**: Met (`118ns` observed).",
    ]
    assert exp99["findings"] == "Per-core ring buffers eliminated lock convoys under bursty workloads."
    assert exp99["recommendation"] == "Adopt per-core ring buffers in the collector agent."
