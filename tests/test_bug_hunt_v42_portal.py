"""Regression tests for v0.42 Portal backend bug hunt findings (Bugs 4, 5, 7, 8c)."""

from __future__ import annotations

from pathlib import Path

from eidos.portal.generator import _extract_exploration_fields, get_portal_data
from eidos.portal.mermaid import (
    _append_actor_edge,
    _extract_or_generate_flow_mermaid,
    _generate_c4_component_mermaid,
    _generate_c4_containers_mermaid,
    _generate_c4_context_mermaid,
    _generate_screen_state_mermaid,
    _humanize_explicit_mermaid_block,
)


def test_bug_4_c4_containers_contract_edge_labels_escape_html_and_preserve_clean_entities() -> None:
    """Bug 4: C4 Level 2 contract edge labels and sibling edges must HTML-escape tags without double-escaping."""
    components = [
        {
            "id": "CNT-WEB",
            "title": "Web Frontend",
            "container_type": "web_app",
            "dependencies": {
                "internal_containers": ["CNT-API", "CNT-SYNC", "CNT-DB"],
                "external_services": ['Git Repo (Tracks "Changes" & <Tags>)'],
            },
            "contracts": {"provides": [], "consumes": ["CTR-ORDERS", "CTR-STREAM"]},
        },
        {
            "id": "CNT-API",
            "title": "Orders API",
            "container_type": "service",
            "dependencies": {"internal_containers": []},
            "contracts": {"provides": ["CTR-ORDERS"], "consumes": []},
        },
        {
            "id": "CNT-SYNC",
            "title": "Stream Sync",
            "container_type": "worker",
            "dependencies": {"internal_containers": []},
            "contracts": {"provides": ["CTR-STREAM"], "consumes": []},
        },
        {
            "id": "CNT-DB",
            "title": "Ledger Store",
            "container_type": "database",
            "dependencies": {"internal_containers": []},
            "contracts": {"provides": [], "consumes": []},
        },
    ]
    contracts = [
        {
            "id": "CTR-ORDERS",
            "title": 'Orders <img src=x onerror=alert(1)> & <a href="https://evil.test">click</a> <v2>',
            "protocol": "rest_http",
        },
        {
            "id": "CTR-STREAM",
            "title": "O'Brien's <events> | Feed",
            "protocol": "other",
            "custom_protocol": "gRPC <v2> | <img src=x>",
        },
    ]

    diagram = _generate_c4_containers_mermaid(components, contracts=contracts)

    edge_api = [line for line in diagram.splitlines() if "CNT_WEB -->|" in line and line.endswith("CNT_API")]
    assert len(edge_api) == 1
    assert "<img" not in edge_api[0]
    assert "<a " not in edge_api[0]
    assert "<v2>" not in edge_api[0]
    assert "&lt;img src=x onerror=alert(1)&gt;" in edge_api[0]
    assert "&lt;a href='https://evil.test'&gt;click&lt;/a&gt;" in edge_api[0]
    assert "&lt;v2&gt;" in edge_api[0]
    assert "&amp;" in edge_api[0]
    assert "&#x27;" not in edge_api[0]

    edge_sync = [line for line in diagram.splitlines() if "CNT_WEB -->|" in line and line.endswith("CNT_SYNC")]
    assert len(edge_sync) == 1
    assert "<img" not in edge_sync[0]
    assert "<v2>" not in edge_sync[0]
    assert "<events>" not in edge_sync[0]
    assert "gRPC &lt;v2&gt; / &lt;img src=x&gt; • O'Brien's &lt;events&gt; / Feed" in edge_sync[0]
    assert "&#x27;" not in edge_sync[0]

    # Built-in database & git edges must remain single-escaped (&amp;, never &amp;amp;)
    edge_db = [line for line in diagram.splitlines() if "CNT_WEB -->|" in line and line.endswith("CNT_DB")]
    assert len(edge_db) == 1
    assert '"Queries &amp; Stores Data"' in edge_db[0]
    assert "&amp;amp;" not in diagram

    # Sibling edge helpers also escape HTML safely without &#x27;
    actor_edges: list[str] = []
    _append_actor_edge(actor_edges, "PER_DEV", {"id": "CNT-WEB"}, "Runs <script>x</script> | O'Brien's\nCLI")
    assert len(actor_edges) == 1
    assert "<script>" not in actor_edges[0]
    assert "&lt;script&gt;x&lt;/script&gt;" in actor_edges[0]
    assert "&#x27;" not in actor_edges[0]

    ctx_diag = _generate_c4_context_mermaid(
        personas=[{"id": "PER-DEV", "title": "O'Brien <Dev>", "role": "Engineer"}],
        system_id="SYS-ACME",
        system_title="Acme's <Core> Platform",
        external_systems=[
            {
                "name": 'Billing <img src=x> "Hub"',
                "role": "Payment's <Provider>",
                "protocol": "REST <v2> | O'Auth\nHTTP",
            }
        ],
    )
    assert "<img" not in ctx_diag
    assert "&lt;v2&gt; / O'Auth HTTP" in ctx_diag
    assert "&#x27;" not in ctx_diag

    # Single-client flow edge labels escape HTML and apostrophes safely
    flow_diag = _extract_or_generate_flow_mermaid(
        "FLOW-CHECKOUT",
        "client_internal",
        [
            {"step": 1, "title": "User's <Cart>", "action": "Submit <img src=x>"},
            {"step": 2, "title": "Done", "action": "Finish"},
        ],
        "",
    )
    assert "<img" not in flow_diag
    assert "&lt;img src=x&gt;" in flow_diag
    assert "&#x27;" not in flow_diag


def test_bug_5_humanize_explicit_mermaid_sanitizes_sequence_aliases_and_flowchart_labels() -> None:
    """Bug 5: _humanize_explicit_mermaid_block must sanitize sequenceDiagram aliases with Mermaid numeric entities."""
    lookup = {
        "CLT-WEB": 'Ops; Admin #1 <v2> "Portal"\nLine2',
        "PER-DEV": "Lead; Engineer <Core> #9",
        "SCR-DASHBOARD": 'Billing <img src=x> | "Main"\nView',
    }

    seq_block = "\n".join(
        [
            "sequenceDiagram",
            "  participant CLT_WEB as CLT-WEB",
            "  actor PER_DEV as PER-DEV",
            '  PER_DEV->>CLT_WEB: Opens "SCR-DASHBOARD"',
        ]
    )
    humanized_seq = _humanize_explicit_mermaid_block(seq_block, lookup)
    lines = humanized_seq.splitlines()
    assert len(lines) == 4, "Newlines in entity titles must never split sequenceDiagram lines"
    assert lines[1] == "  participant CLT_WEB as Ops#59; Admin #35;1 #60;v2#62; #34;Portal#34; Line2"
    assert lines[2] == "  actor PER_DEV as Lead#59; Engineer #60;Core#62; #35;9"
    # Quoted message inside sequenceDiagram also uses Mermaid numeric entities
    assert "#60;img src=x#62;" in lines[3]
    assert "#34;Main#34;" in lines[3]
    # Must never emit raw HTML named entities in sequenceDiagram
    assert "&lt;" not in humanized_seq
    assert "&gt;" not in humanized_seq
    assert "&quot;" not in humanized_seq

    # Flowchart quoted labels HTML-escape resolved titles safely
    flow_block = "\n".join(
        [
            "flowchart LR",
            '  A["Open SCR-DASHBOARD"] -->|"Via CLT-WEB"| B["Done"]',
        ]
    )
    humanized_flow = _humanize_explicit_mermaid_block(flow_block, lookup)
    assert len(humanized_flow.splitlines()) == 2
    assert "<img" not in humanized_flow
    assert "&lt;img src=x&gt; / 'Main' View" in humanized_flow
    assert "&lt;v2&gt;" in humanized_flow
    assert "&#x27;" not in humanized_flow

    # End-to-end via _extract_or_generate_flow_mermaid on an authored sequenceDiagram body
    body = (
        "= Flow\n\n"
        "[mermaid]\n"
        "----\n"
        "sequenceDiagram\n"
        "  participant CLT_WEB as CLT-WEB\n"
        "  CLT_WEB->>CLT_WEB: Ping\n"
        "----\n"
    )
    extracted = _extract_or_generate_flow_mermaid(
        "FLOW-EXPLICIT",
        "cross_client",
        [],
        body,
        clients_by_id={"CLT-WEB": "Ops; Portal #1 <v2>\nWeb"},
    )
    assert "participant CLT_WEB as Ops#59; Portal #35;1 #60;v2#62; Web" in extracted
    assert len(extracted.splitlines()) == 3


def test_bug_7_exploration_inline_double_star_exit_criteria_extracted() -> None:
    """Bug 7: Inline AsciiDoc bold `**Exit Criteria**` must populate exit_criteria (unit + real repo)."""
    body_double_star = (
        "= Exploration: Sidebar Layout\n\n"
        "== Questions & Spikes\n"
        "* **Questions to Answer**:\n"
        "  - Does a sidebar help?\n"
        "* **Exit Criteria**: Max duration `3_days`; Lighthouse Performance > 95.\n\n"
        "== Findings & Learnings\n"
        "Sidebar layout improved discovery.\n"
    )
    ec_double, _, _ = _extract_exploration_fields(
        fm={},
        body=body_double_star,
        decision_dict={},
        outcome="adopted",
        resulting_deltas=[],
        findings="",
    )
    assert ec_double == ["Max duration `3_days`; Lighthouse Performance > 95."]

    # Single-star inline form and nested bullet form continue to work
    body_single_nested = "== Questions\n* *Exit Criteria*:\n** Latency < 10ms\n** Zero regressions\n"
    ec_single, _, _ = _extract_exploration_fields(
        fm={},
        body=body_single_nested,
        decision_dict={},
        outcome="",
        resulting_deltas=[],
        findings="",
    )
    assert ec_single == ["Latency < 10ms", "Zero regressions"]

    # Dash bullet form with double-star bold
    body_dash = "== Plan\n- **Exit Criteria:** Ship prototype in 2 days.\n"
    ec_dash, _, _ = _extract_exploration_fields(
        fm={},
        body=body_dash,
        decision_dict={},
        outcome="",
        resulting_deltas=[],
        findings="",
    )
    assert ec_dash == ["Ship prototype in 2 days."]

    # Table cell containing `*Exit Criteria Verification*` must not false-match as inline Exit Criteria
    body_table_only = "== Notes\n|===\n| *Exit Criteria Verification*\n|===\n"
    ec_table, _, _ = _extract_exploration_fields(
        fm={},
        body=body_table_only,
        decision_dict={},
        outcome="",
        resulting_deltas=[],
        findings="",
    )
    assert ec_table == []

    # Real repository explorations EXP-2026-001, EXP-2026-010, EXP-2026-011 now populate non-empty exit_criteria
    repo_eidos = Path(__file__).resolve().parents[1] / "eidos"
    portal_data = get_portal_data(repo_eidos)
    by_id = {exp["id"]: exp for exp in portal_data["explorations"]}
    for exp_id in ("EXP-2026-001", "EXP-2026-010", "EXP-2026-011"):
        assert exp_id in by_id, f"Expected {exp_id} in repo explorations"
        ec = by_id[exp_id]["exit_criteria"]
        assert isinstance(ec, list) and len(ec) >= 1, f"{exp_id} should have non-empty exit_criteria"
        assert "Max duration" in ec[0]


def test_bug_8c_exploration_resulting_deltas_resolves_adoc_paths_to_canonical_ids(tmp_path: Path) -> None:
    """Bug 8c: decision.resulting_deltas .adoc path refs must resolve to canonical DLT-* IDs."""
    eidos_dir = tmp_path / "eidos"
    (eidos_dir / "deltas" / "archive").mkdir(parents=True)
    (eidos_dir / "explorations").mkdir(parents=True)

    (eidos_dir / "deltas" / "dlt-2026-001-billing.adoc").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-001-BILLING\n"
        "title: Add Billing Export\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: feature\n"
        "  motivation: Enable invoice export.\n"
        "mutations: []\n"
        "---\n"
        "= SpecDelta: Add Billing Export\n",
        encoding="utf-8",
    )
    (eidos_dir / "deltas" / "archive" / "dlt-2026-002-ledger.adoc").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-002-LEDGER\n"
        "title: Harden Ledger\n"
        "status: applied\n"
        "intent:\n"
        "  kind: enabler\n"
        "  motivation: Ensure ledger consistency.\n"
        "mutations: []\n"
        "---\n"
        "= SpecDelta: Harden Ledger\n",
        encoding="utf-8",
    )
    (eidos_dir / "explorations" / "exp-2026-001.adoc").write_text(
        "---\n"
        "type: product/exploration\n"
        "id: EXP-2026-001\n"
        "title: Billing Export Spike\n"
        "status: adopted\n"
        "decision:\n"
        "  outcome: adopted\n"
        "  resulting_deltas:\n"
        "    - ../deltas/dlt-2026-001-billing.adoc\n"
        "    - eidos/deltas/archive/dlt-2026-002-ledger.adoc\n"
        "    - DLT-2026-001-BILLING\n"
        "---\n"
        "= Exploration: Billing Export Spike\n\n"
        "== Core Hypothesis\n"
        "Exporting CSV ledgers reduces reconciliation time.\n",
        encoding="utf-8",
    )
    (eidos_dir / "explorations" / "exp-2026-002.adoc").write_text(
        "---\n"
        "type: product/exploration\n"
        "id: EXP-2026-002\n"
        "title: Single String Delta Ref Spike\n"
        "status: adopted\n"
        "decision:\n"
        "  outcome: adopted\n"
        "  resulting_deltas: ../deltas/dlt-2026-001-billing.adoc\n"
        "---\n"
        "= Exploration: Single String Delta Ref Spike\n\n"
        "== Core Hypothesis\n"
        "Single string path ref also resolves cleanly.\n",
        encoding="utf-8",
    )

    data = get_portal_data(eidos_dir)
    exps = {e["id"]: e for e in data["explorations"]}

    exp1 = exps["EXP-2026-001"]
    assert exp1["resulting_deltas"] == ["DLT-2026-001-BILLING", "DLT-2026-002-LEDGER"]
    assert exp1["decision"]["resulting_deltas"] == ["DLT-2026-001-BILLING", "DLT-2026-002-LEDGER"]
    assert "DLT-2026-001-BILLING" in exp1["recommendation"]
    assert "DLT-2026-002-LEDGER" in exp1["recommendation"]
    assert ".adoc" not in exp1["recommendation"]

    exp2 = exps["EXP-2026-002"]
    assert exp2["resulting_deltas"] == ["DLT-2026-001-BILLING"]
    assert exp2["decision"]["resulting_deltas"] == ["DLT-2026-001-BILLING"]
    assert ".adoc" not in exp2["recommendation"]


def test_review_finding_07_all_mermaid_generators_avoid_html_apostrophe_entity() -> None:
    """Finding 7: All Mermaid generators escape HTML via _escape_mermaid_html_text and never emit &#x27;."""
    # 1. C4 Level 2 Containers: system title, persona title/role, container title/custom type
    containers_diag = _generate_c4_containers_mermaid(
        components=[
            {
                "id": "CNT-API",
                "title": "O'Brien's <API> \"Core\"",
                "container_type": "partner's_gateway",
                "tier": "tier_partner's_edge",
                "dependencies": {"internal_containers": []},
                "contracts": {"provides": [], "consumes": []},
            }
        ],
        system_id="SYS-ACME",
        system_title='Acme\'s <Billing> "Platform"',
        personas=[
            {
                "id": "PER-OPS",
                "title": 'Maya\'s <Ops> "Lead"',
                "role": "Platform's <Admin>",
            }
        ],
    )
    assert "&#x27;" not in containers_diag
    assert "<API>" not in containers_diag and "&lt;API&gt;" in containers_diag
    assert "<Billing>" not in containers_diag and "&lt;Billing&gt;" in containers_diag
    assert "<Ops>" not in containers_diag and "&lt;Ops&gt;" in containers_diag
    assert "O'Brien's" in containers_diag
    assert "Acme's" in containers_diag
    assert "Maya's" in containers_diag

    # 2. C4 Level 3 Component: container title, module title/responsibility, peer container, provided contract
    component_diag = _generate_c4_component_mermaid(
        component={
            "id": "CNT-API",
            "title": "O'Brien's <Orders> \"Service\"",
            "internal_components": [
                {
                    "id": "CMP-TAX",
                    "title": "Buyer's <Tax> Engine",
                    "responsibility": 'Calculates customer\'s <VAT> & "duties"',
                }
            ],
            "dependencies": {"internal_containers": ["CNT-LEDGER"]},
            "contracts": {"provides": ["CTR-INVOICE"]},
        },
        all_components=[
            {"id": "CNT-LEDGER", "title": "Account's <Ledger> Store"},
        ],
        contracts=[
            {"id": "CTR-INVOICE", "title": "Seller's <Invoice> API"},
        ],
    )
    assert "&#x27;" not in component_diag
    assert "<Orders>" not in component_diag and "&lt;Orders&gt;" in component_diag
    assert "<Tax>" not in component_diag and "&lt;Tax&gt;" in component_diag
    assert "<VAT>" not in component_diag and "&lt;VAT&gt;" in component_diag
    assert "<Ledger>" not in component_diag and "&lt;Ledger&gt;" in component_diag
    assert "<Invoice>" not in component_diag and "&lt;Invoice&gt;" in component_diag
    assert "O'Brien's" in component_diag
    assert "Buyer's" in component_diag
    assert "Account's" in component_diag
    assert "Seller's" in component_diag

    # 3. Screen state machine: fallback screen title, state label, and transition trigger
    empty_state_diag = _generate_screen_state_mermaid("O'Brien's <Checkout>", [], [])
    assert "&#x27;" not in empty_state_diag
    assert "<checkout>" not in empty_state_diag.lower()
    assert "&lt;checkout&gt;" in empty_state_diag.lower()
    assert "o'brien's" in empty_state_diag.lower()

    state_diag = _generate_screen_state_mermaid(
        "SCR-CHECKOUT",
        [{"name": "User's <Cart>"}, {"name": "Order's <Receipt>"}],
        [{"from_state": "User's <Cart>", "to_state": "Order's <Receipt>", "action": "Confirm user's <order>"}],
    )
    assert "&#x27;" not in state_diag
    assert "<cart>" not in state_diag.lower() and "&lt;cart&gt;" in state_diag.lower()
    # Transition labels in stateDiagram-v2 must not contain raw <order> or ';'-bearing HTML entities
    # (which Mermaid v12's transition lexer splits into bogus state nodes).
    transition_line = state_diag.splitlines()[-1]
    assert "<order>" not in transition_line.lower()
    assert ";" not in transition_line
    assert "user's" in state_diag.lower()
    assert "confirm user's" in state_diag.lower()
