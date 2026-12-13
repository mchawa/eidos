"""Regression tests for Track 3D: portal generator malformed draft frontmatter resilience & Mermaid guards."""

from __future__ import annotations

from pathlib import Path

from eidos.core.lifecycle.initializer import init_repository
from eidos.portal.generator import get_portal_data
from eidos.portal.mermaid import _generate_c4_component_mermaid, _generate_c4_containers_mermaid


def test_p2_portal_generator_survives_malformed_draft_frontmatter(tmp_path: Path) -> None:
    """P2: Malformed draft contracts, invariants, decisions, variants, states, and slots never crash get_portal_data."""
    repo = tmp_path / "repo"
    init_repository(repo, title="Draft Portal App", force=True)
    eidos_dir = repo / "eidos"

    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "containers" / "api.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-API\n"
        "title: API Service\n"
        "status: draft\n"
        "container_type: service\n"
        "runtime: Python\n"
        "source_path: src/api/\n"
        "contracts:\n"
        "  provides: null\n"
        "  consumes:\n"
        "    - id: CTR-BILLING\n"
        "    - null\n"
        "    - CTR-EVENTS\n"
        "invariants: 'not-a-list'\n"
        "decisions: 42\n"
        "---\n"
        "= Container: API Service\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "billing.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-BILLING\n"
        "title: Billing Service\n"
        "status: draft\n"
        "container_type: service\n"
        "runtime: Python\n"
        "source_path: src/billing/\n"
        "contracts:\n"
        "  provides: CTR-BILLING\n"
        "  consumes: null\n"
        "---\n"
        "= Container: Billing Service\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "components" / "handler.adoc").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-API-HANDLER\n"
        "title: API Handler\n"
        "container: CNT-API\n"
        "status: draft\n"
        "source_path: src/api/handler.py\n"
        "invariants: null\n"
        "decisions: 'scalar-decision'\n"
        "---\n"
        "= Component: API Handler\n",
        encoding="utf-8",
    )

    (eidos_dir / "design" / "ui-components").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "design" / "ui-components" / "btn.adoc").write_text(
        "---\n"
        "type: design/ui-component\n"
        "id: UIC-BUTTON\n"
        "title: Button\n"
        "status: draft\n"
        "variants: primary\n"
        "states: null\n"
        "invariants: 123\n"
        "---\n"
        "= UI Component: Button\n",
        encoding="utf-8",
    )

    clt_dir = eidos_dir / "design" / "clients" / "web"
    (clt_dir / "screens").mkdir(parents=True, exist_ok=True)
    (clt_dir / "screens" / "home.adoc").write_text(
        "---\n"
        "type: design/screen\n"
        "id: SCR-HOME\n"
        "title: Home\n"
        "status: draft\n"
        "route: /\n"
        "slots:\n"
        "  - not-a-mapping\n"
        "---\n"
        "= Screen: Home\n",
        encoding="utf-8",
    )

    data = get_portal_data(eidos_dir)
    by_cnt = {c["id"]: c for c in data["components"]}
    assert by_cnt["CNT-API"]["contracts"]["provides"] == []
    assert by_cnt["CNT-API"]["contracts"]["consumes"] == ["CTR-BILLING", "CTR-EVENTS"]
    assert by_cnt["CNT-API"]["invariants"] == []
    assert by_cnt["CNT-API"]["decisions"] == []
    assert by_cnt["CNT-BILLING"]["contracts"]["provides"] == ["CTR-BILLING"]
    assert by_cnt["CNT-BILLING"]["contracts"]["consumes"] == []

    sub_by_id = {ic["id"]: ic for ic in by_cnt["CNT-API"]["internal_components"]}
    assert sub_by_id["CMP-API-HANDLER"]["invariants"] == []
    assert sub_by_id["CMP-API-HANDLER"]["decisions"] == []

    by_uic = {u["id"]: u for u in data["ui_components"]}
    assert by_uic["UIC-BUTTON"]["variants"] == []
    assert by_uic["UIC-BUTTON"]["states"] == []
    assert by_uic["UIC-BUTTON"]["invariants"] == []

    by_scr = {s["id"]: s for s in data["screens"]}
    assert by_scr["SCR-HOME"]["slots"] == {}


def test_p2_mermaid_helpers_guard_malformed_contracts_directly() -> None:
    """P2: Direct mermaid helper calls survive None, scalar strings, and dict items inside contracts."""
    comps = [
        {
            "id": "CNT-API",
            "title": "API",
            "container_type": "service",
            "dependencies": {"internal_containers": ["CNT-BILLING"]},
            "contracts": {"provides": None, "consumes": [{"id": "CTR-BILLING"}, None]},
            "internal_components": [{"id": "CMP-A", "title": "A"}],
        },
        {
            "id": "CNT-BILLING",
            "title": "Billing",
            "container_type": "service",
            "dependencies": {"internal_containers": []},
            "contracts": {"provides": "CTR-BILLING", "consumes": None},
            "internal_components": [{"id": "CMP-B", "title": "B"}],
        },
    ]
    contracts = [{"id": "CTR-BILLING", "title": "Billing API", "protocol": "rest_http"}]
    l2 = _generate_c4_containers_mermaid(comps, contracts=contracts)
    assert "CNT_API" in l2
    assert "Billing API" in l2
    l3 = _generate_c4_component_mermaid(comps[1], comps, contracts=contracts)
    assert "Billing API" in l3


def test_inv_portal_handoff_chunks_and_draft_resilience(tmp_path: Path) -> None:
    """Verify INV-PORTAL-HANDOFF-CHUNKS-AND-DRAFT-RESILIENCE across backend portal generator and Mermaid guards."""
    test_p2_portal_generator_survives_malformed_draft_frontmatter(tmp_path / "p2_gen")
    test_p2_mermaid_helpers_guard_malformed_contracts_directly()
