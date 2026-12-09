"""Regression tests for v0.41 Portal backend bug hunt findings (Bugs 7.2, 7.4, 7.5, 7.9)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from eidos.portal.mermaid import (
    _extract_or_generate_flow_mermaid,
    _generate_c4_containers_mermaid,
    _generate_screen_state_mermaid,
    _sanitize_mermaid_block,
    _split_mermaid_statements,
)
from eidos.portal.server import EidosPortalHandler, _compute_eidos_mtime_snapshot


def _reset_portal_handler_caches() -> None:
    EidosPortalHandler._cached_portal_bundle = None
    EidosPortalHandler._cache_key = None
    EidosPortalHandler._cached_portal_data = None
    EidosPortalHandler._cached_portal_json_bytes = None
    EidosPortalHandler._cached_portal_gzip_bytes = None
    EidosPortalHandler._cached_validation_key = None
    EidosPortalHandler._cached_validation_res = None
    EidosPortalHandler._cached_drift_key = None
    EidosPortalHandler._cached_drift_res = None


def _write_minimal_portal_repo(root: Path, *, invalid_policy: bool = False) -> tuple[Path, Path]:
    eidos_dir = root / "eidos"
    pol_dir = eidos_dir / "policies"
    pol_dir.mkdir(parents=True, exist_ok=True)
    pol_file = pol_dir / "pol-auth.adoc"
    if invalid_policy:
        pol_file.write_text(
            "---\ntype: product/policy\nid: POL-AUTH\ntitle: Auth Policy\n"
            "status: draft\ncategory: invalid_unknown_category\n"
            "invariants:\n  - id: INV-AUTH-001\n    rule: Require auth\n---\n= Auth Policy\n",  # eidos:fixture
            encoding="utf-8",
        )
    else:
        pol_file.write_text(
            "---\ntype: product/policy\nid: POL-AUTH\ntitle: Auth Policy\n"
            "status: draft\ncategory: security\n"
            "invariants:\n  - id: INV-AUTH-001\n    rule: Require auth\n---\n= Auth Policy\n",  # eidos:fixture
            encoding="utf-8",
        )
    return eidos_dir, pol_file


def test_bug_7_2_screen_state_mermaid_prefixes_reserved_keywords_and_digits() -> None:
    """Bug 7.2: stateDiagram-v2 must prefix Mermaid v12 reserved keywords and digit-leading IDs."""
    reserved_states = [
        {"name": "default"},
        {"name": "state"},
        {"name": "note"},
        {"name": "class"},
        {"name": "classDef"},
        {"name": "style"},
        {"name": "click"},
        {"name": "end"},
        {"name": "direction"},
        {"name": "as"},
        {"name": "accTitle"},
        {"name": "accDescr"},
        {"name": "href"},
        {"name": "scale"},
        {"name": "DEFAULT"},
        {"name": "404"},
    ]
    transitions = [
        {"from_state": "default", "to_state": "state", "action": "init"},
        {"from_state": "state", "to_state": "note", "action": "annotate"},
        {"from_state": "note", "to_state": "404", "action": "not_found"},
    ]
    diagram = _generate_screen_state_mermaid("SCR-DASHBOARD", reserved_states, transitions)
    assert diagram.startswith("stateDiagram-v2")
    assert 'state "Default" as st_default' in diagram
    assert 'state "State" as st_state' in diagram
    assert 'state "Note" as st_note' in diagram
    assert 'state "Class" as st_class' in diagram
    assert 'state "Class Def" as st_classDef' in diagram
    assert 'state "Style" as st_style' in diagram
    assert 'state "Click" as st_click' in diagram
    assert 'state "End" as st_end' in diagram
    assert 'state "Direction" as st_direction' in diagram
    assert 'state "As" as st_as' in diagram
    assert 'state "Href" as st_href' in diagram
    assert 'state "Scale" as st_scale' in diagram
    assert 'state "404" as st_404' in diagram
    assert "[*] --> st_default" in diagram
    assert "st_default --> st_state: init" in diagram
    assert "st_state --> st_note: annotate" in diagram
    assert "st_note --> st_404: not_found" in diagram
    # Bare unprefixed reserved keywords must never appear as transition endpoints
    assert "[*] --> default\n" not in diagram
    assert "\n  default -->" not in diagram
    assert "\n  state -->" not in diagram

    # Empty states with reserved screen_id
    empty_reserved = _generate_screen_state_mermaid("default", [], [])
    assert "[*] --> st_default" in empty_reserved

    # Collision between reserved keyword "default" and explicit "st_default"
    colliding = _generate_screen_state_mermaid(
        "SCR-COLLIDE",
        ["default", "st_default"],
        [{"from_state": "default", "to_state": "st_default", "action": "promote"}],
    )
    assert 'state "Default" as st_default' in colliding
    assert 'state "St Default" as st_default_2' in colliding
    assert "st_default --> st_default_2: promote" in colliding

    # Non-reserved state names remain cleanly unprefixed
    normal = _generate_screen_state_mermaid("SCR-LOGIN", ["Idle", "Loaded"], [])
    assert 'state "Idle" as Idle' in normal
    assert "Idle --> Loaded" in normal


def test_bug_7_2_cross_client_flow_prefixes_reserved_sequence_keywords_and_digits() -> None:
    """Bug 7.2: cross_client sequenceDiagram must prefix Mermaid v12 reserved keywords and digit-leading IDs."""
    reserved_clients = [
        "Box",
        "End",
        "Note",
        "Loop",
        "Actor",
        "Title",
        "Opt",
        "Alt",
        "Else",
        "Par",
        "par_over",
        "And",
        "Critical",
        "Option",
        "Break",
        "Rect",
        "Activate",
        "Deactivate",
        "Create",
        "Destroy",
        "Autonumber",
        "Participant",
        "Over",
        "Off",
        "sequenceDiagram",
        "accTitle",
        "accDescr",
        "404",
    ]
    steps = [
        {"step": idx + 1, "client": clt, "title": f"Step {idx + 1}", "action": f"Run {clt}"}
        for idx, clt in enumerate(reserved_clients)
    ]
    diagram = _extract_or_generate_flow_mermaid("FLOW-STORAGE", "cross_client", steps, "")
    assert diagram.startswith("sequenceDiagram")
    for clt in ("Box", "End", "Note", "Loop", "Alt", "Par", "par_over", "Off", "sequenceDiagram", "404"):
        expected_id = f"clt_{clt}"
        assert f"participant {expected_id} as " in diagram
        assert f"Note over {expected_id}:" in diagram
        assert f"{expected_id}->>{expected_id}:" in diagram
        assert f"participant {clt} as " not in diagram

    # Collision between reserved "Box" and literal "clt_Box"
    colliding = _extract_or_generate_flow_mermaid(
        "FLOW-COLLIDE",
        "cross_client",
        [
            {"step": 1, "client": "Box", "title": "Upload", "action": "PUT /file"},
            {"step": 2, "client": "clt_Box", "title": "Mirror", "action": "SYNC /file"},
        ],
        "",
    )
    assert "participant clt_Box as Box" in colliding
    assert "participant clt_Box_2 as clt_Box" in colliding
    assert "clt_Box->>clt_Box: PUT /file" in colliding
    assert "clt_Box_2->>clt_Box_2: SYNC /file" in colliding

    # Non-reserved clients remain cleanly unprefixed
    normal = _extract_or_generate_flow_mermaid(
        "FLOW-NORMAL",
        "cross_client",
        [{"step": 1, "client": "CLT-WEB", "title": "Open", "action": "GET /"}],
        "",
        clients_by_id={"CLT-WEB": "Web Portal"},
    )
    assert "participant CLT_WEB as Web Portal" in normal


def test_bug_7_4_apostrophe_does_not_bypass_mermaid_statement_splitting_or_xss_stripping() -> None:
    """Bug 7.4: Unquoted apostrophes must not disable ';' statement splitting in Mermaid sanitizers."""
    # Basic XSS bypass repro from bug report
    payload = 'graph TD\n  A[User\'s Profile]; click A "javascript:alert(1)"'
    sanitized = _sanitize_mermaid_block(payload)
    assert "User's Profile" in sanitized
    assert "javascript:" not in sanitized
    assert "click A" not in sanitized

    # Multiple statements after apostrophe: unsafe click stripped, trailing safe edge preserved
    mixed = "graph TD\n  A[O'Brien's App] --> B[API]; click A call evilFn(); B --> C[DB]"
    sanitized_mixed = _sanitize_mermaid_block(mixed)
    assert "O'Brien's App" in sanitized_mixed
    assert "evilFn" not in sanitized_mixed
    assert "B --> C[DB]" in sanitized_mixed

    # Semicolons inside double-quoted strings with single-quoted CSS attributes stay intact
    # while trailing semicolon-delimited unsafe click is still stripped
    html_node = (
        "graph TD\n  A[\"<div style='padding:10px;color:#fff;'>User's App</div>\"] --> B;"
        ' click A "data:text/html,<script>alert(1)</script>"'
    )
    sanitized_html = _sanitize_mermaid_block(html_node)
    assert "style='padding:10px;color:#fff;'" in sanitized_html
    assert "User's App" in sanitized_html
    assert "data:text/html" not in sanitized_html
    assert "click A" not in sanitized_html

    # HTML / Mermaid entity semicolons remain unsplit even alongside unquoted apostrophes
    entity_parts = _split_mermaid_statements("A[User's &amp; Admin's App #59;]; click A call evil()")
    assert len(entity_parts) == 2
    assert entity_parts[0] == "A[User's &amp; Admin's App #59;]"
    assert "click A call evil()" in entity_parts[1]


def test_bug_7_5_c4_containers_mermaid_sanitizes_pipe_and_quotes_in_contract_labels() -> None:
    """Bug 7.5: Pipe '|' and quotes in contract titles / custom protocols must not corrupt Mermaid edge syntax."""
    components = [
        {
            "id": "CNT-WEB",
            "title": "Web Frontend",
            "container_type": "web_app",
            "dependencies": {"internal_containers": ["CNT-API", "CNT-SYNC"]},
            "contracts": {"provides": [], "consumes": ["CTR-GATEWAY", "CTR-SYNC"]},
        },
        {
            "id": "CNT-API",
            "title": "API Service",
            "container_type": "service",
            "dependencies": {"internal_containers": []},
            "contracts": {"provides": ["CTR-GATEWAY"], "consumes": []},
        },
        {
            "id": "CNT-SYNC",
            "title": "Sync Worker",
            "container_type": "worker",
            "dependencies": {"internal_containers": []},
            "contracts": {"provides": ["CTR-SYNC"], "consumes": []},
        },
    ]
    contracts = [
        {
            "id": "CTR-GATEWAY",
            "title": 'Auth | "Billing"\nAPI',
            "protocol": "rest_http",
        },
        {
            "id": "CTR-SYNC",
            "title": "Event | Stream",
            "protocol": "other",
            "custom_protocol": "gRPC | Protobuf",
        },
    ]
    diagram = _generate_c4_containers_mermaid(components, contracts=contracts)

    edge_api = [line for line in diagram.splitlines() if "CNT_WEB -->|" in line and line.endswith("CNT_API")]
    assert len(edge_api) == 1
    assert "CNT_WEB -->|\"REST HTTP • Auth / 'Billing' API\"| CNT_API" in edge_api[0]

    edge_sync = [line for line in diagram.splitlines() if "CNT_WEB -->|" in line and line.endswith("CNT_SYNC")]
    assert len(edge_sync) == 1
    assert 'CNT_WEB -->|"gRPC / Protobuf • Event / Stream"| CNT_SYNC' in edge_sync[0]


def test_bug_7_9_cached_validation_immune_to_torn_read_race(tmp_path: Path, monkeypatch: Any) -> None:
    """Bug 7.9: _get_cached_validation must read an immutable bundle atomically and never cache torn S1/S2 pairs."""
    eidos_dir, pol_file = _write_minimal_portal_repo(tmp_path, invalid_policy=False)
    prev_dir = EidosPortalHandler.eidos_dir
    EidosPortalHandler.eidos_dir = eidos_dir
    _reset_portal_handler_caches()

    try:
        handler = EidosPortalHandler.__new__(EidosPortalHandler)
        handler.eidos_dir = eidos_dir

        # 1. Warm portal bundle at S1 (valid policy)
        data_s1 = handler._get_cached_portal_data()
        assert data_s1["validation"]["is_clean"] is True
        snap_s1 = EidosPortalHandler._cache_key
        assert snap_s1 is not None
        assert EidosPortalHandler._cached_portal_bundle is not None
        assert EidosPortalHandler._cached_portal_bundle[0] == snap_s1

        # 2. Mutate policy to schema-invalid (S2), ensure snapshot changes
        pol_file.write_text(
            "---\ntype: product/policy\nid: POL-AUTH\ntitle: Auth Policy Broken\n"
            "category: invalid_unknown_category\n---\n= Auth Policy Broken\n",
            encoding="utf-8",
        )
        snap_s2 = (str(eidos_dir.resolve()), *_compute_eidos_mtime_snapshot(eidos_dir))
        assert snap_s2 != snap_s1

        # Simulate a torn intermediate state where legacy _cache_key was updated to S2
        # while _cached_portal_data / _cached_portal_bundle still hold S1.
        EidosPortalHandler._cache_key = snap_s2
        EidosPortalHandler._cached_validation_key = None
        EidosPortalHandler._cached_validation_res = None

        val_s2 = handler._get_cached_validation()
        assert val_s2["is_clean"] is False, "Torn S1 validation must never be cached under S2"
        assert EidosPortalHandler._cached_validation_key == snap_s2
        assert EidosPortalHandler._cached_validation_res is not None
        assert EidosPortalHandler._cached_validation_res["is_clean"] is False

        # 3. Verify warm bundle reuse path works without re-invoking SpecValidator,
        # and legacy test cache-clear pattern (_cache_key = None; _cached_portal_data = None)
        # still invalidates both bundle and validation reuse paths cleanly.
        val_calls = {"count": 0}
        from eidos.core.spec.validator import SpecValidator

        orig_validate_dir = SpecValidator.validate_directory

        def _counted_validate(self: SpecValidator, target: Path) -> Any:
            val_calls["count"] += 1
            return orig_validate_dir(self, target)

        monkeypatch.setattr(SpecValidator, "validate_directory", _counted_validate)
        handler._get_cached_portal_bundle()
        EidosPortalHandler._cached_validation_key = None
        EidosPortalHandler._cached_validation_res = None
        val_calls["count"] = 0
        val_warm = handler._get_cached_validation()
        assert val_warm["is_clean"] is False
        assert val_calls["count"] == 0, "Matching atomic bundle should satisfy validation without re-running validator"

        EidosPortalHandler._cache_key = None
        EidosPortalHandler._cached_portal_data = None
        EidosPortalHandler._cached_validation_key = None
        EidosPortalHandler._cached_validation_res = None
        val_after_clear = handler._get_cached_validation()
        assert val_after_clear["is_clean"] is False
        assert val_calls["count"] >= 1

        # 4. Concurrent /api/data + /api/validate stress test across S1 <-> S2 transitions
        _reset_portal_handler_caches()
        stop_evt = threading.Event()
        errors: list[str] = []

        def _bundle_writer() -> None:
            h = EidosPortalHandler.__new__(EidosPortalHandler)
            h.eidos_dir = eidos_dir
            while not stop_evt.is_set():
                try:
                    h._get_cached_portal_bundle()
                except Exception as exc:  # pragma: no cover - defensive
                    errors.append(f"writer error: {exc}")

        def _validation_reader() -> None:
            h = EidosPortalHandler.__new__(EidosPortalHandler)
            h.eidos_dir = eidos_dir
            while not stop_evt.is_set():
                try:
                    h._get_cached_validation()
                except Exception as exc:  # pragma: no cover - defensive
                    errors.append(f"reader error: {exc}")

        t1 = threading.Thread(target=_bundle_writer)
        t2 = threading.Thread(target=_validation_reader)
        t1.start()
        t2.start()
        try:
            for i in range(6):
                _write_minimal_portal_repo(tmp_path, invalid_policy=(i % 2 == 0))
                time.sleep(0.02)
            # Final state: valid policy (i=5 -> invalid_policy=False)
            _write_minimal_portal_repo(tmp_path, invalid_policy=False)
            time.sleep(0.05)
        finally:
            stop_evt.set()
            t1.join(timeout=5.0)
            t2.join(timeout=5.0)

        assert errors == []
        # After settling on valid policy, validation MUST report is_clean=True (never permanently poisoned!)
        final_val = handler._get_cached_validation()
        assert final_val["is_clean"] is True
    finally:
        EidosPortalHandler.eidos_dir = prev_dir
        _reset_portal_handler_caches()
