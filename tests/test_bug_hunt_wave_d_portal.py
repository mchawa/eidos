"""Wave D Living Web Portal backend & CLI hardening regression tests (D1, D5, D6, D16, D20)."""

from __future__ import annotations

import os
from pathlib import Path

import orjson
import pytest
from typer.testing import CliRunner

from eidos.cli.main import app as cli_app
from eidos.core.lifecycle.initializer import init_repository
from eidos.portal.builder import build_static_portal
from eidos.portal.explorations import _coerce_portal_str, _coerce_portal_str_list
from eidos.portal.generator import get_portal_data
from eidos.portal.mermaid import (
    _extract_or_generate_flow_mermaid,
    _generate_c4_component_mermaid,
    _generate_c4_containers_mermaid,
    _generate_c4_context_mermaid,
)


def _write_minimal_system(eidos_dir: Path, title: str = "Wave D Portal") -> None:
    eidos_dir.mkdir(parents=True, exist_ok=True)
    (eidos_dir / "system.md").write_text(
        f"---\ntype: product/system\nid: SYS-WAVED\ntitle: {title}\nstatus: active\n---\n# System: {title}\n",
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# D1 (#44 #2): Non-string YAML frontmatter scalar & string-list coercion
# ---------------------------------------------------------------------------


def test_d1_coerce_helpers_handle_scalars_booleans_and_containers() -> None:
    """D1: _coerce_portal_str and _coerce_portal_str_list normalize YAML scalars without container repr leaks."""
    assert _coerce_portal_str(400) == "400"
    assert _coerce_portal_str(0, "fallback") == "0"
    assert _coerce_portal_str(3.14) == "3.14"
    assert _coerce_portal_str(True) == "true"
    assert _coerce_portal_str(False) == "false"
    assert _coerce_portal_str(None, "fallback") == "fallback"
    assert _coerce_portal_str("   ", "fallback") == "fallback"
    assert _coerce_portal_str({"a": 1}, "fallback") == "fallback"
    assert _coerce_portal_str([1, 2], "fallback") == "fallback"
    assert _coerce_portal_str_list([123, False, True, "  ok ", None, {"x": 1}, "   "]) == [
        "123",
        "false",
        "true",
        "ok",
    ]
    assert _coerce_portal_str_list("not-a-list") == []


def test_d1_generator_coerces_non_string_yaml_scalars_across_all_spec_types(tmp_path: Path) -> None:
    """D1: Unquoted YAML int/float/bool scalars and list entries emit strictly string values in portal JSON."""
    repo = tmp_path / "repo"
    init_repository(repo, title="Draft Scalars", force=True)
    eidos_dir = repo / "eidos"

    (eidos_dir / "system.md").write_text(
        "---\n"
        "type: product/system\n"
        "id: SYS-SCALARS\n"
        "title: 12345\n"
        "status: active\n"
        "decisions:\n"
        "  - id: DEC-1\n"
        "    title: 400\n"
        "    decision: 500\n"
        "    rationale: true\n"
        "    graduated_from: 7\n"
        "    rejected_alternatives:\n"
        "      - option: 10\n"
        "        reason_rejected: false\n"
        "      - 99\n"
        "---\n"
        "# System: 12345\n",
        encoding="utf-8",
    )

    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "containers" / "api.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-API\n"
        "title: 500\n"
        "container_type: 1\n"
        "runtime: 3.12\n"
        "source_path:\n"
        "  - 100\n"
        "  - src/api.py\n"
        "tier: 2\n"
        "invariants:\n"
        "  - id: INV-SYN-API-1\n"  # eidos:fixture
        "    rule: 42\n"
        "    test_binding: 99\n"
        "decisions:\n"
        "  - id: DEC-CNT-1\n"
        "    title: 501\n"
        "    decision: false\n"
        "---\n"
        "# Container: 500\n",
        encoding="utf-8",
    )

    (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "components" / "handler.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-HANDLER\n"
        "title: 600\n"
        "container: CNT-API\n"
        "status: true\n"
        "source_path:\n"
        "  - src/handler.py\n"
        "  - 42\n"
        "invariants:\n"
        "  - id: INV-SYN-CMP-1\n"  # eidos:fixture
        "    rule: false\n"
        "    test_binding: 12\n"
        "decisions:\n"
        "  - id: DEC-CMP-1\n"
        "    title: 601\n"
        "    decision: 602\n"
        "---\n"
        "# Component: 600\n",
        encoding="utf-8",
    )

    (eidos_dir / "architecture" / "contracts").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "contracts" / "api-ctr.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-API\n"
        "title: 700\n"
        "protocol: 800\n"
        "custom_protocol: 900\n"
        "container: CNT-API\n"
        "specification_file: 1000\n"
        "---\n"
        "# Contract: 700\n",
        encoding="utf-8",
    )

    dom_dir = eidos_dir / "domains" / "billing"
    (dom_dir / "capabilities").mkdir(parents=True, exist_ok=True)
    (dom_dir / "domain.md").write_text(
        "---\n"
        "type: product/domain\n"
        "id: DOM-BILLING\n"
        "title: 101\n"
        "classification: true\n"
        "status: false\n"
        "boundaries:\n"
        "  responsibilities:\n"
        "    - 123\n"
        "    - true\n"
        "  out_of_scope:\n"
        "    - 456\n"
        "---\n"
        "# Domain: 101\n",
        encoding="utf-8",
    )
    (dom_dir / "capabilities" / "cap.md").write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-BILLING\n"
        "title: 202\n"
        "domain: DOM-BILLING\n"
        "status: false\n"
        "version: 1.5\n"
        "business:\n"
        "  jtbd: 303\n"
        "  policies:\n"
        "    - POL-SEC\n"
        "    - 404\n"
        "  personas:\n"
        "    - PER-ADMIN\n"
        "    - 505\n"
        "technical:\n"
        "  containers:\n"
        "    - 111\n"
        "  components:\n"
        "    - 222\n"
        "  contracts:\n"
        "    - 333\n"
        "  invariants:\n"
        "    - id: INV-SYN-CAP-1\n"  # eidos:fixture
        "      rule: 77\n"
        "      test_binding: false\n"
        "---\n"
        "# Capability: 202\n",
        encoding="utf-8",
    )

    (eidos_dir / "personas").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "personas" / "admin.md").write_text(
        "---\n"
        "type: product/persona\n"
        "id: PER-ADMIN\n"
        "title: 999\n"
        "role_type: 777\n"
        "goals:\n"
        "  - 123\n"
        "  - false\n"
        "pain_points:\n"
        "  - 456\n"
        "interaction_modes:\n"
        "  - true\n"
        "---\n"
        "# Persona: 999\n",
        encoding="utf-8",
    )

    (eidos_dir / "policies").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "policies" / "sec.md").write_text(
        "---\n"
        "type: product/policy\n"
        "id: POL-SEC\n"
        "title: 888\n"
        "category: 12\n"
        "severity: false\n"
        "status: 1\n"
        "invariants:\n"
        "  - id: INV-SYN-POL-1\n"  # eidos:fixture
        "    rule: 999\n"
        "---\n"
        "# Policy: 888\n",
        encoding="utf-8",
    )

    (eidos_dir / "deltas").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "deltas" / "dlt-2026-001.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-001\n"
        "title: 333\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: 444\n"
        "  motivation: 555\n"
        "vcs:\n"
        "  branch: 666\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CNT-API\n"
        "    title: 777\n"
        "    details: 888\n"
        "---\n"
        "# SpecDelta: 333\n",
        encoding="utf-8",
    )

    (eidos_dir / "explorations").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "explorations" / "exp-2026-001.md").write_text(
        "---\n"
        "type: product/exploration\n"
        "id: EXP-2026-001\n"
        "title: 111\n"
        "status: false\n"
        "exit_criteria:\n"
        "  - 123\n"
        "  - true\n"
        "decision:\n"
        "  outcome: 222\n"
        "  recommendation: 333\n"
        "  resulting_deltas:\n"
        "    - DLT-2026-001\n"
        "    - 444\n"
        "---\n"
        "# Exploration: 111\n",
        encoding="utf-8",
    )
    (eidos_dir / "explorations" / "exp-2026-002.md").write_text(
        "---\n"
        "type: product/exploration\n"
        "id: EXP-2026-002\n"
        "title: Scalar Criteria\n"
        "status: proposed\n"
        "exit_criteria: 42\n"
        "recommendation: 84\n"
        "---\n"
        "# Exploration: Scalar Criteria\n",
        encoding="utf-8",
    )

    # Design system / client / flow / UI component / screen with unquoted scalars
    ds_dir = eidos_dir / "design" / "systems" / "core"
    ds_dir.mkdir(parents=True, exist_ok=True)
    (ds_dir / "system.md").write_text(
        "---\ntype: design/system\nid: DS-CORE\ntitle: 1001\nbrand_name: 1002\nextends: 1003\n---\n# DS\n",
        encoding="utf-8",
    )
    clt_dir = eidos_dir / "design" / "clients" / "web"
    (clt_dir / "flows").mkdir(parents=True, exist_ok=True)
    (clt_dir / "screens").mkdir(parents=True, exist_ok=True)
    (clt_dir / "client.md").write_text(
        "---\n"
        "type: design/client\n"
        "id: CLT-WEB\n"
        "title: 2001\n"
        "platform: 2002\n"
        "design_system: DS-CORE\n"
        "container: CNT-API\n"
        "screens:\n"
        "  - 2003\n"
        "flows:\n"
        "  - true\n"
        "---\n# Client\n",
        encoding="utf-8",
    )
    (clt_dir / "flows" / "flow.md").write_text(
        "---\n"
        "type: design/flow\n"
        "id: FLOW-CHECKOUT\n"
        "title: 3001\n"
        "status: true\n"
        "flow_type: 3002\n"
        "steps:\n"
        "  - step: 1\n"
        "    title: 3003\n"
        "    action: 3004\n"
        "    outcome: false\n"
        "---\n# Flow\n",
        encoding="utf-8",
    )
    (clt_dir / "screens" / "home.md").write_text(
        "---\n"
        "type: design/screen\n"
        "id: SCR-HOME\n"
        "title: 4001\n"
        "route: 4002\n"
        "states:\n"
        "  - 4003\n"
        "  - name: 4004\n"
        "    description: true\n"
        "---\n# Screen\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "ui-components").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "design" / "ui-components" / "btn.md").write_text(
        "---\n"
        "type: design/ui-component\n"
        "id: UIC-BTN\n"
        "title: 5001\n"
        "category: 5002\n"
        "status: false\n"
        "variants:\n"
        "  - 5003\n"
        "  - name: 5004\n"
        "    description: 5005\n"
        "states:\n"
        "  - true\n"
        "invariants:\n"
        "  - id: INV-SYN-UIC-1\n"  # eidos:fixture
        "    rule: 5006\n"
        "    test_binding: 5007\n"
        "---\n# Button\n",
        encoding="utf-8",
    )

    data = get_portal_data(eidos_dir)

    assert data["overview"]["system_title"] == "12345"
    assert isinstance(data["overview"]["system_title"], str)

    dec_by_id = {d["id"]: d for d in data["decisions"]}
    assert dec_by_id["DEC-1"]["title"] == "400"
    assert dec_by_id["DEC-1"]["decision"] == "500"
    assert dec_by_id["DEC-1"]["rationale"] == "true"
    assert dec_by_id["DEC-1"]["graduated_from"] == "7"
    assert dec_by_id["DEC-1"]["rejected_alternatives"] == [
        {"option": "10", "reason_rejected": "false"},
        "99",
    ]
    assert dec_by_id["DEC-CNT-1"]["decision"] == "false"
    assert dec_by_id["DEC-CMP-1"]["decision"] == "602"

    comp = next(c for c in data["components"] if c["id"] == "CNT-API")
    assert comp["title"] == "500"
    assert comp["container_type"] == "1"
    assert comp["runtime"] == "3.12"
    assert comp["source_path"] == "100, src/api.py"
    assert comp["invariants"][0]["rule"] == "42"
    assert comp["invariants"][0]["test_binding"] == "99"

    sub = comp["internal_components"][0]
    assert sub["title"] == "600"
    assert sub["status"] == "true"
    assert sub["source_path"] == ["src/handler.py", "42"]
    assert sub["invariants"][0]["rule"] == "false"

    ctr = next(c for c in data["contracts"] if c["id"] == "CTR-API")
    assert ctr["title"] == "700"
    assert ctr["protocol"] == "800"
    assert ctr["custom_protocol"] == "900"
    assert ctr["specification_file"] == "1000"

    dom = next(d for d in data["domains"] if d["id"] == "DOM-BILLING")
    assert dom["title"] == "101"
    assert dom["classification"] == "true"
    assert dom["status"] == "false"
    assert dom["boundaries"]["responsibilities"] == ["123", "true"]
    assert dom["boundaries"]["out_of_scope"] == ["456"]

    cap = next(c for c in data["capabilities"] if c["id"] == "CAP-BILLING")
    assert cap["title"] == "202"
    assert cap["status"] == "false"
    assert cap["version"] == "1.5"
    assert cap["business"]["jtbd"] == "303"
    assert cap["business"]["policies"] == ["POL-SEC", "404"]
    assert cap["business"]["personas"] == ["PER-ADMIN", "505"]
    assert cap["technical"]["containers"] == ["111"]
    assert cap["invariants"][0]["rule"] == "77"
    assert cap["invariants"][0]["test_binding"] == "false"

    per = next(p for p in data["personas"] if p["id"] == "PER-ADMIN")
    assert per["title"] == "999"
    assert per["role_type"] == "777"
    assert per["goals"] == ["123", "false"]
    assert per["pain_points"] == ["456"]
    assert per["interaction_modes"] == ["true"]

    pol = next(p for p in data["policies"] if p["id"] == "POL-SEC")
    assert pol["title"] == "888"
    assert pol["category"] == "12"
    assert pol["severity"] == "false"
    assert pol["status"] == "1"
    assert pol["invariants"][0]["rule"] == "999"

    delta = next(d for d in data["deltas"]["proposed"] if d["id"] == "DLT-2026-001")
    assert delta["title"] == "333"
    assert delta["kind"] == "444"
    assert delta["motivation"] == "555"
    assert delta["vcs"]["branch"] == "666"
    assert delta["mutations"][0]["title"] == "777"
    assert delta["mutations"][0]["details"] == "888"

    exp1 = next(e for e in data["explorations"] if e["id"] == "EXP-2026-001")
    assert exp1["title"] == "111"
    assert exp1["status"] == "false"
    assert exp1["exit_criteria"] == ["123", "true"]
    assert exp1["decision"]["outcome"] == "222"
    assert exp1["decision"]["recommendation"] == "333"
    assert exp1["resulting_deltas"] == ["DLT-2026-001", "444"]

    exp2 = next(e for e in data["explorations"] if e["id"] == "EXP-2026-002")
    assert exp2["exit_criteria"] == ["42"]
    assert exp2["recommendation"] == "84"

    ds = next(s for s in data["design_systems"] if s["id"] == "DS-CORE")
    assert ds["title"] == "1001"
    assert ds["brand_name"] == "1002"
    assert ds["extends"] == "1003"

    clt = next(c for c in data["clients"] if c["id"] == "CLT-WEB")
    assert clt["title"] == "2001"
    assert clt["platform"] == "2002"
    assert clt["screens"] == ["2003"]
    assert clt["flows"] == ["true"]

    flow = next(f for f in data["flows"] if f["id"] == "FLOW-CHECKOUT")
    assert flow["title"] == "3001"
    assert flow["status"] == "true"
    assert flow["flow_type"] == "3002"
    assert flow["steps"][0]["title"] == "3003"
    assert flow["steps"][0]["action"] == "3004"
    assert flow["steps"][0]["outcome"] == "false"

    scr = next(s for s in data["screens"] if s["id"] == "SCR-HOME")
    assert scr["title"] == "4001"
    assert scr["route"] == "4002"
    assert scr["states"] == ["4003", {"name": "4004", "description": "true"}]

    uic = next(u for u in data["ui_components"] if u["id"] == "UIC-BTN")
    assert uic["title"] == "5001"
    assert uic["category"] == "5002"
    assert uic["status"] == "false"
    assert uic["variants"] == ["5003", {"name": "5004", "description": "5005"}]
    assert uic["states"] == ["true"]
    assert uic["invariants"][0]["rule"] == "5006"
    assert uic["invariants"][0]["test_binding"] == "5007"

    # End-to-end static build succeeds and serializes valid JSON
    out_dir = build_static_portal(eidos_dir, tmp_path / "site", single_file=False)
    payload = orjson.loads((out_dir / "data.json").read_bytes())
    assert payload["overview"]["system_title"] == "12345"


# ---------------------------------------------------------------------------
# D5 (#44 #4): Applied/rejected SpecDelta Markdown H1 heading (not AsciiDoc `=`)
# ---------------------------------------------------------------------------


def test_d5_applied_and_rejected_deltas_emit_markdown_h1_heading(tmp_path: Path) -> None:
    """D5: Applied and rejected SpecDeltas emit Markdown '# SpecDelta:' instead of legacy AsciiDoc '= SpecDelta:'."""
    eidos_dir = tmp_path / "eidos"
    _write_minimal_system(eidos_dir)
    deltas_dir = eidos_dir / "deltas"
    deltas_dir.mkdir(parents=True, exist_ok=True)

    (deltas_dir / "dlt-2026-001.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-001\n"
        "title: Relocate Schemas\n"
        "status: applied\n"
        "intent:\n"
        "  kind: enabler\n"
        "  motivation: Consolidate schema files under assets.\n"
        "---\n"
        "# SpecDelta: Relocate Schemas\n",
        encoding="utf-8",
    )
    (deltas_dir / "dlt-2026-002.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-002\n"
        "title: Drop Unused Cache\n"
        "status: rejected\n"
        "intent:\n"
        "  kind: enabler\n"
        "---\n"
        "# SpecDelta: Drop Unused Cache\n",
        encoding="utf-8",
    )

    data = get_portal_data(eidos_dir)
    spec_by_id = {s["id"]: s for s in data["specs"]}
    assert spec_by_id["DLT-2026-001"]["body"] == (
        "# SpecDelta: Relocate Schemas\n\nConsolidate schema files under assets.\n"
    )
    assert spec_by_id["DLT-2026-002"]["body"] == "# SpecDelta: Drop Unused Cache\n"
    for did in ("DLT-2026-001", "DLT-2026-002"):
        assert not spec_by_id[did]["body"].startswith("= SpecDelta:")


# ---------------------------------------------------------------------------
# D6 (#44 #6): Prune stale spec chunks & old hashed portal assets on rebuild
# ---------------------------------------------------------------------------


def test_d6_rebuild_prunes_stale_chunks_hashed_assets_and_single_file_dirs(tmp_path: Path) -> None:
    """D6: Rebuilding prunes deleted specs/*.json and old assets/portal-*.{js,css}, and removes stale dirs on single_file=True."""
    eidos_dir = tmp_path / "eidos"
    _write_minimal_system(eidos_dir)
    dom_dir = eidos_dir / "domains" / "payments"
    dom_dir.mkdir(parents=True, exist_ok=True)
    deleted_dom = dom_dir / "domain.md"
    deleted_dom.write_text(
        "---\ntype: product/domain\nid: DOM-PAYMENTS\ntitle: Payments\n---\n# Domain: Payments\n",
        encoding="utf-8",
    )
    deltas_dir = eidos_dir / "deltas"
    deltas_dir.mkdir(parents=True, exist_ok=True)
    deleted_delta = deltas_dir / "dlt-2026-002.md"
    deleted_delta.write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-002\ntitle: Temp Delta\nstatus: proposed\n---\n# SpecDelta: Temp Delta\n",
        encoding="utf-8",
    )

    site_dir = tmp_path / "site"
    build_static_portal(eidos_dir, site_dir, single_file=False)

    assert (site_dir / "specs" / "DOM-PAYMENTS.json").is_file()
    assert (site_dir / "specs" / "DLT-2026-002.json").is_file()
    first_data_assets = sorted(p.name for p in (site_dir / "assets").glob("portal-data-*.js"))
    assert len(first_data_assets) == 1

    # Plant synthetic prior hashed portal JS/CSS and an unrelated custom file
    stale_js = site_dir / "assets" / "portal-deadbeef1234.js"
    stale_css = site_dir / "assets" / "portal-deadbeef1234.css"
    custom_file = site_dir / "assets" / "custom-keep.txt"
    stale_js.write_text("stale", encoding="utf-8")
    stale_css.write_text("stale", encoding="utf-8")
    custom_file.write_text("keep", encoding="utf-8")

    # Delete specs and rebuild chunked site in place
    deleted_dom.unlink()
    deleted_delta.unlink()
    build_static_portal(eidos_dir, site_dir, single_file=False)

    assert not (site_dir / "specs" / "DOM-PAYMENTS.json").exists()
    assert not (site_dir / "specs" / "DLT-2026-002.json").exists()
    assert (site_dir / "specs" / "SYS-WAVED.json").is_file()
    assert not stale_js.exists()
    assert not stale_css.exists()
    assert custom_file.is_file()
    second_data_assets = sorted(p.name for p in (site_dir / "assets").glob("portal-data-*.js"))
    assert len(second_data_assets) == 1
    assert second_data_assets != first_data_assets

    # Remove custom file, then rebuild with single_file=True -> specs/ and assets/ both cleaned & removed
    custom_file.unlink()
    build_static_portal(eidos_dir, site_dir, single_file=True)
    assert not (site_dir / "specs").exists()
    assert not (site_dir / "assets").exists()
    assert (site_dir / "index.html").is_file()
    assert (site_dir / "data.json").is_file()

    # Symlink refusal on single_file=True when specs/ or assets/ is a symlink
    if os.name != "nt":
        outside = tmp_path / "outside"
        outside.mkdir()
        sentinel = outside / "keep.json"
        sentinel.write_text("{}", encoding="utf-8")
        (site_dir / "specs").symlink_to(outside)
        with pytest.raises(ValueError, match=r"symbolic link"):
            build_static_portal(eidos_dir, site_dir, single_file=True)
        assert sentinel.is_file()


# ---------------------------------------------------------------------------
# D16 (#43 #12): Reject empty/whitespace --out and repo-root --out in CLI
# ---------------------------------------------------------------------------


def test_d16_portal_build_rejects_empty_whitespace_and_repo_root_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D16: `eidos portal build` rejects empty/whitespace --out and repo-root --out via fail_cli without polluting repo root."""
    repo = tmp_path / "repo"
    init_repository(repo, title="CLI Guard Repo", force=True)
    sub_dir = repo / "nested"
    sub_dir.mkdir()
    runner = CliRunner()

    monkeypatch.chdir(repo)
    for bad_out in ("", "   ", ".", "./nested/..", str(repo), "site\x00bad"):
        res = runner.invoke(cli_app, ["portal", "build", "-o", bad_out])
        assert res.exit_code != 0, f"Expected failure for -o {bad_out!r}, got rc=0: {res.output}"
        assert not (repo / "index.html").exists(), f"index.html written into repo root for -o {bad_out!r}"
        assert not (repo / "data.json").exists(), f"data.json written into repo root for -o {bad_out!r}"

    # Running from subdirectory with `-o ..` (resolves to repo root) or `-o ""` is also rejected
    monkeypatch.chdir(sub_dir)
    for bad_sub_out in ("", ".."):
        res = runner.invoke(cli_app, ["portal", "build", "-p", str(repo / "eidos"), "-o", bad_sub_out])
        assert res.exit_code != 0, f"Expected failure from sub_dir for -o {bad_sub_out!r}: {res.output}"
        assert not (repo / "index.html").exists()

    # Positive control: dedicated subdirectory builds cleanly
    monkeypatch.chdir(repo)
    ok_res = runner.invoke(cli_app, ["portal", "build", "-o", "site"])
    assert ok_res.exit_code == 0, ok_res.output
    assert (repo / "site" / "index.html").is_file()
    assert not (repo / "index.html").exists()


# ---------------------------------------------------------------------------
# D20 (#44 #11): Single-file favicon, flow step collisions/newlines, empty eidos system_id
# ---------------------------------------------------------------------------


def test_d20_single_file_rewrites_favicon_to_inline_svg_data_uri(tmp_path: Path) -> None:
    """D20(2): --single-file rewrites root-absolute /favicon.ico to an inline data:image/svg+xml URI."""
    eidos_dir = tmp_path / "eidos"
    _write_minimal_system(eidos_dir)

    out_single = build_static_portal(eidos_dir, tmp_path / "single", single_file=True)
    html = (out_single / "index.html").read_text(encoding="utf-8")
    assert 'href="/favicon.ico"' not in html
    assert 'rel="alternate icon" href="data:image/svg+xml,' in html


def test_d20_flow_step_id_collisions_and_multiline_titles_sanitized() -> None:
    """D20(3): Colliding flow step IDs (1-2 vs 1_2) get unique node IDs with zero self-loops, and CR/LF is stripped."""
    steps = [
        {"step": "1-2", "title": "First\nLine", "action": "Proceed\r\nNow", "outcome": "Ok\nDone"},
        {"step": "1_2", "title": "Second\rLine", "action": "Verify"},
        {"step": "1-2", "title": "Third", "action": "Complete"},
        {"step": "2\n3", "title": "Fourth", "action": "End"},
    ]
    mermaid = _extract_or_generate_flow_mermaid("FLOW-COLLIDE", "client_internal", steps, "")
    assert "step1_2[" in mermaid
    assert "step1_2_2[" in mermaid
    assert "step1_2_3[" in mermaid
    assert 'step1_2 -->|"Proceed Now"| step1_2_2' in mermaid
    assert 'step1_2_2 -->|"Verify"| step1_2_3' in mermaid
    assert 'step1_2 -->|"Proceed Now"| step1_2\n' not in mermaid
    assert "Step 2 3: Fourth" in mermaid
    # Every line must be a complete single-line Mermaid statement (no raw newlines inside quoted labels)
    for line in mermaid.splitlines():
        assert line.count('"') % 2 == 0, f"Unbalanced quotes (broken multiline label): {line!r}"

    # C4 diagrams strip CR/LF from system, persona, and container titles
    ctx = _generate_c4_context_mermaid(
        [{"id": "PER-1", "title": "Admin\nUser", "role": "Ops\r\nLead"}],
        "SYS-1",
        "Line 1\r\nLine 2",
    )
    assert "Line 1 Line 2" in ctx
    assert "Admin User" in ctx
    for line in ctx.splitlines():
        assert line.count('"') % 2 == 0, f"Broken C4 context line: {line!r}"

    c2 = _generate_c4_containers_mermaid(
        [{"id": "CNT-1", "title": "API\nGateway", "container_type": "service"}],
        system_id="SYS-1",
        system_title="Core\nSystem",
        personas=[{"id": "PER-1", "title": "Dev\nLead", "role": "Engineer"}],
    )
    assert "API Gateway" in c2
    assert "Dev Lead" in c2
    for line in c2.splitlines():
        assert line.count('"') % 2 == 0, f"Broken C4 containers line: {line!r}"

    c3 = _generate_c4_component_mermaid(
        {
            "id": "CNT-1",
            "title": "API\nGateway",
            "internal_components": [{"id": "CMP-1", "title": "Auth\nFilter", "responsibility": "Checks\ntokens"}],
        },
        [],
    )
    assert "API Gateway" in c3
    assert "Auth Filter" in c3
    for line in c3.splitlines():
        assert line.count('"') % 2 == 0, f"Broken C4 component line: {line!r}"


def test_d20_empty_eidos_defaults_overview_system_id(tmp_path: Path) -> None:
    """D20(4): Empty eidos/ emits overview.system_id == 'SYS-001' instead of None."""
    empty_eidos = tmp_path / "eidos"
    empty_eidos.mkdir()
    data = get_portal_data(empty_eidos)
    assert data["overview"]["system_id"] == "SYS-001"
    assert isinstance(data["overview"]["system_title"], str)
    assert data["overview"]["system_title"]
