"""Consolidated Living Web Portal backend, builder, Mermaid, and HTTP server regression tests."""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import socket
import threading
import time
import urllib.request
from collections.abc import Generator
from pathlib import Path
from typing import Any, cast

import jsonschema
import orjson
import pytest

from eidos.cli.main import app as cli_app
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.spec.mermaid_validator import validate_mermaid_diagram
from eidos.core.spec.parser import safe_load_yaml
from eidos.core.spec.validator import SpecValidator
from eidos.portal.builder import (
    _build_chunked_bootstrap_payload,
    _normalize_chunk_frontmatter,
    build_static_portal,
)
from eidos.portal.explorations import _coerce_portal_str, _coerce_portal_str_list
from eidos.portal.generator import (
    _coerce_mutation_entries,
    _coerce_optional_portal_str,
    _extract_exploration_fields,
    get_portal_data,
)
from eidos.portal.mermaid import (
    _FLOWCHART_MERMAID_RESERVED_IDS,
    _append_actor_edge,
    _extract_or_generate_flow_mermaid,
    _generate_c4_component_mermaid,
    _generate_c4_containers_mermaid,
    _generate_c4_context_mermaid,
    _generate_screen_state_mermaid,
    _humanize_explicit_mermaid_block,
    _sanitize_mermaid_node_id,
    _sanitize_state_transition_label,
)
from eidos.portal.server import (
    EidosPortalHandler,
    PortalThreadingHTTPServer,
    _compute_eidos_mtime_snapshot,
    _origin_matches_host,
    _parse_host_port,
    _resolve_governed_candidate_dirs,
)
from tests._helpers import commit_all, init_git_repo, inv_id, run_git, write_minimal_eidos, write_text

REPO_ROOT = Path(__file__).resolve().parent.parent
PORTAL_SCHEMA_PATH = REPO_ROOT / "assets" / "schemas" / "portal" / "portal-data.v1.schema.yaml"
SLUG_VECTORS_PATH = REPO_ROOT / "tests" / "fixtures" / "mermaid_node_slug_vectors.json"


def _reset_portal_handler_caches() -> None:
    for attr in (
        "_cache_key",
        "_cached_portal_data",
        "_cached_portal_json_bytes",
        "_cached_portal_gzip_bytes",
        "_cached_portal_bundle",
        "_cached_validation_key",
        "_cached_validation_res",
        "_cached_drift_key",
        "_cached_drift_res",
    ):
        setattr(EidosPortalHandler, attr, None)


@contextlib.contextmanager
def _portal_handler_scope(
    eidos_dir: Path,
    *,
    static_dir: Path | None = None,
    override_static: bool = False,
) -> Generator[None, None, None]:
    prev_eidos = EidosPortalHandler.eidos_dir
    prev_static = EidosPortalHandler.static_dir
    EidosPortalHandler.eidos_dir = eidos_dir
    if override_static:
        EidosPortalHandler.static_dir = static_dir
    _reset_portal_handler_caches()
    try:
        yield
    finally:
        EidosPortalHandler.eidos_dir = prev_eidos
        EidosPortalHandler.static_dir = prev_static
        _reset_portal_handler_caches()


@contextlib.contextmanager
def _running_portal_server(
    handler_cls: type[EidosPortalHandler] = EidosPortalHandler,
) -> Generator[tuple[PortalThreadingHTTPServer, int], None, None]:
    httpd = PortalThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    port = int(httpd.server_address[1])
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd, port
    finally:
        httpd._portal_shutting_down = True
        httpd.shutdown()
        httpd.server_close()


def _raw_http_request(port: int, payload: bytes) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(payload)
        chunks: list[bytes] = []
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks)


def _write_minimal_portal_policy_repo(root: Path, *, invalid_policy: bool = False) -> tuple[Path, Path]:
    eidos_dir = root / "eidos"
    category = "invalid_unknown_category" if invalid_policy else "security"
    pol_file = write_text(
        eidos_dir / "policies" / "pol-auth.md",
        "---\ntype: product/policy\nid: POL-AUTH\ntitle: Auth Policy\n"
        f"status: draft\ncategory: {category}\n"
        f"invariants:\n  - id: {inv_id('AUTH-001')}\n    rule: Require auth\n---\n# Auth Policy\n",
    )
    return eidos_dir, pol_file


def _make_minimal_portal_app_eidos(repo: Path, title: str = "Demo System") -> Path:
    eidos_dir = repo / "eidos"
    write_text(
        eidos_dir / "system.md",
        f"---\ntype: product/system\nid: SYS-DEMO\ntitle: {title}\n---\n= {title}\n",
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "app.md",
        "---\n"
        "type: tech/container\n"
        "id: CNT-APP\n"
        "title: App Service\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src\n"
        "---\n"
        "# App Service\n",
    )
    write_text(repo / "src" / "app.py", "VALUE = 1\n")
    return eidos_dir


def _load_portal_schema_validators() -> tuple[Any, Any]:
    schema = safe_load_yaml(PORTAL_SCHEMA_PATH.read_text(encoding="utf-8"))
    assert isinstance(schema, dict)
    root_validator = jsonschema.Draft202012Validator(schema)
    chunk_validator = jsonschema.Draft202012Validator(
        {
            "$schema": schema["$schema"],
            "$defs": schema["$defs"],
            "$ref": "#/$defs/SpecChunk",
        }
    )
    return root_validator, chunk_validator


def _assert_portal_schema_valid(
    validator: Any,
    instance: dict[str, Any],
    label: str,
) -> None:
    errors = sorted(validator.iter_errors(instance), key=lambda err: list(err.absolute_path))
    if errors:
        msg = "\n".join(f"  - {'.'.join(str(p) for p in e.absolute_path) or '<root>'}: {e.message}" for e in errors[:8])
        pytest.fail(f"{label} failed portal-data.v1.schema.yaml validation:\n{msg}")


# ---------------------------------------------------------------------------
# Mermaid Generation, Escaping, Sanitization & Shared Slug Parity
# ---------------------------------------------------------------------------


def test_screen_state_mermaid_prefixes_reserved_keywords_and_digits() -> None:
    """stateDiagram-v2 must prefix Mermaid v12 reserved keywords and digit-leading IDs."""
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


def test_cross_client_flow_mermaid_prefixes_reserved_sequence_keywords_and_digits() -> None:
    """cross_client sequenceDiagram must prefix Mermaid v12 reserved keywords and digit-leading IDs."""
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


def test_c4_containers_mermaid_sanitizes_pipe_and_quotes_in_contract_labels() -> None:
    """Pipe '|' and quotes in contract titles / custom protocols must not corrupt Mermaid edge syntax."""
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


def test_c4_and_flow_mermaid_escape_html_and_preserve_clean_entities() -> None:
    """C4 Level 2 contract edge labels and sibling edges HTML-escape tags without double-escaping or &#x27;."""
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


def test_humanize_explicit_mermaid_sanitizes_sequence_aliases_and_flowchart_labels() -> None:
    """_humanize_explicit_mermaid_block sanitizes sequenceDiagram aliases with Mermaid numeric entities."""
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
    assert "#60;img src=x#62;" in lines[3]
    assert "#34;Main#34;" in lines[3]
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
    body = "# Flow\n\n```mermaid\nsequenceDiagram\n  participant CLT_WEB as CLT-WEB\n  CLT_WEB->>CLT_WEB: Ping\n```\n"
    extracted = _extract_or_generate_flow_mermaid(
        "FLOW-EXPLICIT",
        "cross_client",
        [],
        body,
        clients_by_id={"CLT-WEB": "Ops; Portal #1 <v2>\nWeb"},
    )
    assert "participant CLT_WEB as Ops#59; Portal #35;1 #60;v2#62; Web" in extracted
    assert len(extracted.splitlines()) == 3


def test_mermaid_v12_no_apostrophe_entities_and_state_transition_semicolon_safety() -> None:
    """All Mermaid generators escape HTML without &#x27;, keep state transitions ';'-free, and pass Mermaid v12 validation."""
    # 1. Direct unit tests for _sanitize_state_transition_label
    assert _sanitize_state_transition_label("Save & continue") == "Save & continue"
    assert ";" not in _sanitize_state_transition_label('Step 1; Step 2 & <tag> "q"')
    assert "<" not in _sanitize_state_transition_label("Confirm user's <order>")
    assert ">" not in _sanitize_state_transition_label("Confirm user's <order>")
    assert "&#x27;" not in _sanitize_state_transition_label("Confirm user's <order>")
    assert ":" not in _sanitize_state_transition_label("Filter: active::v2")
    assert "%%" not in _sanitize_state_transition_label("100%% done")
    assert _sanitize_state_transition_label("") == "action"

    # 2. Screen state machine: empty fallback + complex transitions with apostrophes, HTML, semicolons, colons
    empty_state_diag = _generate_screen_state_mermaid("O'Brien's <Checkout>", [], [])
    assert "&#x27;" not in empty_state_diag
    assert "<checkout>" not in empty_state_diag.lower()
    assert "&lt;checkout&gt;" in empty_state_diag.lower()
    assert "o'brien's" in empty_state_diag.lower()

    state_diag = _generate_screen_state_mermaid(
        "SCR-CHECKOUT",
        [{"name": "User's <Cart>"}, {"name": "Order's <Receipt>"}],
        [
            {
                "from_state": "User's <Cart>",
                "to_state": "Order's <Receipt>",
                "action": 'Confirm user\'s <order> & pay; retry: "fast"\nnow',
            }
        ],
    )
    assert "&#x27;" not in state_diag
    assert "<cart>" not in state_diag.lower() and "&lt;cart&gt;" in state_diag.lower()
    transition_lines = [ln for ln in state_diag.splitlines() if "-->" in ln and ":" in ln]
    assert len(transition_lines) == 1
    assert ";" not in transition_lines[0], f"Transition line must never contain ';': {transition_lines[0]}"
    assert "<order>" not in transition_lines[0].lower()
    assert "user's" in transition_lines[0].lower()

    # Validate with real Mermaid v12 QuickJS parser (catches bogus state / ';' syntax failures)
    ok_state, err_state = validate_mermaid_diagram(state_diag)
    assert ok_state, f"stateDiagram-v2 failed Mermaid v12 validation: {err_state}\n{state_diag}"
    ok_empty, err_empty = validate_mermaid_diagram(empty_state_diag)
    assert ok_empty, f"empty stateDiagram-v2 failed Mermaid v12 validation: {err_empty}\n{empty_state_diag}"

    # 3. C4 Context, C4 Containers (standard + custom container_type/tier), C4 Component, and Flow diagrams
    ctx_diag = _generate_c4_context_mermaid(
        personas=[{"id": "PER-OPS", "title": "O'Brien's <Ops>", "role": "Buyer's Lead"}],
        system_id="SYS-SHOP",
        system_title="Shop's <Core> Platform",
        external_systems=[{"name": "Stripe's <API>", "role": "Card's Gateway", "protocol": "HTTPS & O'Auth"}],
    )
    cnt_custom_diag = _generate_c4_containers_mermaid(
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
    assert "<API>" not in cnt_custom_diag and "&lt;API&gt;" in cnt_custom_diag
    assert "<Billing>" not in cnt_custom_diag and "&lt;Billing&gt;" in cnt_custom_diag
    assert "<Ops>" not in cnt_custom_diag and "&lt;Ops&gt;" in cnt_custom_diag
    assert "O'Brien's" in cnt_custom_diag
    assert "Acme's" in cnt_custom_diag
    assert "Maya's" in cnt_custom_diag

    cnt_diag = _generate_c4_containers_mermaid(
        components=[
            {
                "id": "CNT-WEB",
                "title": "Buyer's <Web> App",
                "container_type": "web_app",
                "dependencies": {"internal_containers": ["CNT-API"]},
                "contracts": {"provides": [], "consumes": ["CTR-PAY"]},
            },
            {
                "id": "CNT-API",
                "title": "Merchant's <API>",
                "container_type": "service",
                "dependencies": {"internal_containers": []},
                "contracts": {"provides": ["CTR-PAY"], "consumes": []},
            },
        ],
        system_id="SYS-SHOP",
        system_title="Shop's <Core>",
        contracts=[{"id": "CTR-PAY", "title": "Buyer's <Payments> API", "protocol": "rest_http"}],
        personas=[{"id": "PER-OPS", "title": "O'Brien's Lead", "role": "Team's Ops"}],
    )
    cmp_diag = _generate_c4_component_mermaid(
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
        all_components=[{"id": "CNT-LEDGER", "title": "Account's <Ledger> Store"}],
        contracts=[{"id": "CTR-INVOICE", "title": "Seller's <Invoice> API"}],
    )
    assert "<Orders>" not in cmp_diag and "&lt;Orders&gt;" in cmp_diag
    assert "<Tax>" not in cmp_diag and "&lt;Tax&gt;" in cmp_diag
    assert "<VAT>" not in cmp_diag and "&lt;VAT&gt;" in cmp_diag
    assert "<Ledger>" not in cmp_diag and "&lt;Ledger&gt;" in cmp_diag
    assert "<Invoice>" not in cmp_diag and "&lt;Invoice&gt;" in cmp_diag
    assert "O'Brien's" in cmp_diag
    assert "Buyer's" in cmp_diag
    assert "Account's" in cmp_diag
    assert "Seller's" in cmp_diag

    flow_diag = _extract_or_generate_flow_mermaid(
        "FLOW-BUY",
        "client_internal",
        [
            {"step": 1, "title": "Buyer's <Cart>", "action": "Save & continue"},
            {"step": 2, "title": "Buyer's Receipt", "action": "Done"},
        ],
        "",
    )
    for name, diag in (
        ("ctx", ctx_diag),
        ("cnt_custom", cnt_custom_diag),
        ("cnt", cnt_diag),
        ("cmp", cmp_diag),
        ("flow", flow_diag),
    ):
        assert "&#x27;" not in diag, f"Found &#x27; in {name}:\n{diag}"
        ok, err = validate_mermaid_diagram(diag)
        assert ok, f"Diagram {name} failed Mermaid v12 validation: {err}\n{diag}"


def test_flow_step_id_collisions_and_multiline_titles_sanitized() -> None:
    """Colliding flow step IDs (1-2 vs 1_2) get unique node IDs with zero self-loops, and CR/LF is stripped."""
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


def test_shared_mermaid_node_slug_fixture_completeness_and_c4_parity() -> None:
    """tests/fixtures/mermaid_node_slug_vectors.json covers all reserved keywords and matches Python sanitizer."""
    assert SLUG_VECTORS_PATH.is_file()
    fixture = json.loads(SLUG_VECTORS_PATH.read_text(encoding="utf-8"))
    vectors = fixture["vectors"]
    assert len(vectors) >= 25

    covered_reserved = {entry["raw_id"].lower() for entry in vectors}
    missing_reserved = _FLOWCHART_MERMAID_RESERVED_IDS - covered_reserved
    assert not missing_reserved, f"Shared slug fixture missing Mermaid reserved keywords: {sorted(missing_reserved)}"

    for entry in vectors:
        raw_id = entry["raw_id"]
        expected = entry["expected_slug"]
        assert _sanitize_mermaid_node_id(raw_id) == expected, f"Mismatch for {raw_id!r}"

    # Verify C4 Level 2 Mermaid emitter uses the exact fixture slugs for every vector
    sample = vectors[:10]
    comps = [
        {
            "id": entry["raw_id"],
            "title": f"Demo Service {i}",
            "container_type": "service",
            "runtime": "Python",
            "dependencies": {"internal_containers": [], "external_services": []},
            "contracts": {"provides": [], "consumes": []},
        }
        for i, entry in enumerate(sample)
    ]
    diagram = _generate_c4_containers_mermaid(comps, system_id="SYS-DEMO", system_title="Demo System")
    for entry in sample:
        assert f"      {entry['expected_slug']}[" in diagram


# ---------------------------------------------------------------------------
# Portal Data Generation, Explorations, Relative Refs & YAML Scalar Coercion
# ---------------------------------------------------------------------------


def test_exploration_inline_double_star_exit_criteria_extracted(live_portal_data: dict[str, Any]) -> None:
    """Inline Markdown bold `**Exit Criteria**` populates exit_criteria (unit + real repo)."""
    body_double_star = (
        "# Exploration: Sidebar Layout\n\n"
        "## Questions & Spikes\n"
        "- **Questions to Answer**:\n"
        "  - Does a sidebar help?\n"
        "- **Exit Criteria**: Max duration `3_days`; Lighthouse Performance > 95.\n\n"
        "## Findings & Learnings\n"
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

    # Nested Markdown bullet form continues to work
    body_single_nested = "## Questions\n- **Exit Criteria**:\n  - Latency < 10ms\n  - Zero regressions\n"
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
    body_dash = "## Plan\n- **Exit Criteria:** Ship prototype in 2 days.\n"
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
    body_table_only = "## Notes\n| *Exit Criteria Verification* |\n| --- |\n"
    ec_table, _, _ = _extract_exploration_fields(
        fm={},
        body=body_table_only,
        decision_dict={},
        outcome="",
        resulting_deltas=[],
        findings="",
    )
    assert ec_table == []

    # Real repository explorations EXP-2026-001, EXP-2026-010, EXP-2026-011 populate non-empty exit_criteria
    by_id = {exp["id"]: exp for exp in live_portal_data["explorations"]}
    for exp_id in ("EXP-2026-001", "EXP-2026-010", "EXP-2026-011"):
        assert exp_id in by_id, f"Expected {exp_id} in repo explorations"
        ec = by_id[exp_id]["exit_criteria"]
        assert isinstance(ec, list) and len(ec) >= 1, f"{exp_id} should have non-empty exit_criteria"
        assert "Max duration" in ec[0]


def test_exploration_resulting_deltas_resolves_path_refs_to_canonical_ids(tmp_path: Path) -> None:
    """decision.resulting_deltas .md path refs resolve to canonical DLT-* IDs."""
    eidos_dir = tmp_path / "eidos"
    write_text(
        eidos_dir / "deltas" / "dlt-2026-001-billing.md",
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
        "# SpecDelta: Add Billing Export\n",
    )
    write_text(
        eidos_dir / "deltas" / "archive" / "dlt-2026-002-ledger.md",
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
        "# SpecDelta: Harden Ledger\n",
    )
    write_text(
        eidos_dir / "explorations" / "exp-2026-001.md",
        "---\n"
        "type: product/exploration\n"
        "id: EXP-2026-001\n"
        "title: Billing Export Spike\n"
        "status: adopted\n"
        "decision:\n"
        "  outcome: adopted\n"
        "  resulting_deltas:\n"
        "    - ../deltas/dlt-2026-001-billing.md\n"
        "    - eidos/deltas/archive/dlt-2026-002-ledger.md\n"
        "    - DLT-2026-001-BILLING\n"
        "---\n"
        "# Exploration: Billing Export Spike\n\n"
        "## Core Hypothesis\n"
        "Exporting CSV ledgers reduces reconciliation time.\n",
    )
    write_text(
        eidos_dir / "explorations" / "exp-2026-002.md",
        "---\n"
        "type: product/exploration\n"
        "id: EXP-2026-002\n"
        "title: Single String Delta Ref Spike\n"
        "status: adopted\n"
        "decision:\n"
        "  outcome: adopted\n"
        "  resulting_deltas: ../deltas/dlt-2026-001-billing.md\n"
        "---\n"
        "# Exploration: Single String Delta Ref Spike\n\n"
        "## Core Hypothesis\n"
        "Single string path ref also resolves cleanly.\n",
    )

    data = get_portal_data(eidos_dir)
    exps = {e["id"]: e for e in data["explorations"]}

    exp1 = exps["EXP-2026-001"]
    assert exp1["resulting_deltas"] == ["DLT-2026-001-BILLING", "DLT-2026-002-LEDGER"]
    assert exp1["decision"]["resulting_deltas"] == ["DLT-2026-001-BILLING", "DLT-2026-002-LEDGER"]
    assert "DLT-2026-001-BILLING" in exp1["recommendation"]
    assert "DLT-2026-002-LEDGER" in exp1["recommendation"]
    assert ".md" not in exp1["recommendation"]

    exp2 = exps["EXP-2026-002"]
    assert exp2["resulting_deltas"] == ["DLT-2026-001-BILLING"]
    assert exp2["decision"]["resulting_deltas"] == ["DLT-2026-001-BILLING"]
    assert ".md" not in exp2["recommendation"]


def test_exploration_col0_exit_criteria_dash_recommendation_and_persona_decisions(tmp_path: Path) -> None:
    """Unbulleted Exit Criteria column-0 bullets, dash Recommendation bullets, and product/persona decisions."""
    body_star = (
        "# Spike\n\n"
        "**Exit Criteria**:\n"
        "* Latency below 25ms\n"
        "* Zero schema regressions\n"
        "* **Recommendation**: Adopt WAL indexing\n"
    )
    ec_star, _, rec_star = _extract_exploration_fields({}, body_star, {}, "", [], "")
    assert ec_star == ["Latency below 25ms", "Zero schema regressions"]
    assert rec_star == "Adopt WAL indexing"

    body_dash = (
        "# Spike 2\n\n"
        "*Exit Criteria*:\n\n"
        "- Bundle stays under 4 MiB\n"
        "- Passes all Vitest checks\n"
        "- **Status**: Completed\n\n"
        "- **Recommendation**: Ship incremental chunking.\n"
    )
    ec_dash, _, rec_dash = _extract_exploration_fields({}, body_dash, {}, "", [], "")
    assert ec_dash == ["Bundle stays under 4 MiB", "Passes all Vitest checks"]
    assert rec_dash == "Ship incremental chunking."

    body_bulleted = (
        "# Spike 3\n\n"
        "* **Exit Criteria**: Complete benchmark in 2 days.\n"
        "* **Other**: Sibling bullet should not be consumed.\n"
        "- *Decision*: Proceed with rollout.\n"
    )
    ec_bul, _, rec_bul = _extract_exploration_fields({}, body_bulleted, {}, "", [], "")
    assert ec_bul == ["Complete benchmark in 2 days."]
    assert rec_bul == "Proceed with rollout."

    # product/persona decisions collected in get_portal_data()["decisions"]
    eidos_dir = _make_minimal_portal_app_eidos(tmp_path)
    write_text(
        eidos_dir / "personas" / "buyer.md",
        "---\n"
        "type: product/persona\n"
        "id: PER-BUYER\n"
        "title: Enterprise Buyer\n"
        "role_type: human_buyer\n"
        "decisions:\n"
        "  - id: DEC-PER-SSO-01\n"
        "    title: Require Enterprise SSO\n"
        "    decision: Mandate SAML 2.0 for enterprise buyers.\n"
        "    rationale: Security compliance.\n"
        "---\n"
        "# Enterprise Buyer\n",
    )
    portal_data: dict[str, Any] = get_portal_data(eidos_dir)
    per_decs = [d for d in portal_data["decisions"] if d.get("id") == "DEC-PER-SSO-01"]
    assert len(per_decs) == 1
    assert per_decs[0]["source_id"] == "PER-BUYER"
    assert per_decs[0]["source_type"] == "persona"


def test_source_file_path_resolution_client_refs_and_colliding_screen_stems(tmp_path: Path) -> None:
    """Relative refs resolve with source_file_path, client screens/flows resolve to IDs, colliding stems stay isolated."""
    eidos_dir = tmp_path / "eidos"
    write_text(
        eidos_dir / "system.md",
        "---\ntype: product/system\nid: SYS-MULTI\ntitle: Multi-Client Suite\n---\n# Multi-Client Suite\n",
    )
    write_text(
        eidos_dir / "domains" / "billing" / "domain.md",
        "---\ntype: product/domain\nid: DOM-BILLING\ntitle: Billing Domain\n---\n# Billing Domain\n",
    )
    write_text(
        eidos_dir / "domains" / "identity" / "domain.md",
        "---\ntype: product/domain\nid: DOM-IDENTITY\ntitle: Identity Domain\n---\n# Identity Domain\n",
    )
    write_text(
        eidos_dir / "domains" / "billing" / "capabilities" / "invoice.md",
        "---\ntype: product/capability\nid: CAP-BILL-INV\ntitle: Invoicing\ndomain: ../domain.md\n---\n# Invoicing\n",
    )
    write_text(
        eidos_dir / "domains" / "identity" / "capabilities" / "login.md",
        "---\ntype: product/capability\nid: CAP-ID-LOGIN\ntitle: Login\ndomain: ../domain.md\n---\n# Login\n",
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "web.md",
        "---\n"
        "type: tech/container\n"
        "id: CNT-WEB\n"
        "title: Web Container\n"
        "container_type: web_app\n"
        "runtime: TypeScript\n"
        "domain: ../../domains/billing/domain.md\n"
        "contracts:\n"
        "  provides:\n"
        "    - ../contracts/web-api.md\n"
        "---\n"
        "# Web Container\n",
    )
    write_text(
        eidos_dir / "architecture" / "contracts" / "web-api.md",
        "---\n"
        "type: tech/contract\n"
        "id: CTR-WEB-API\n"
        "title: Web API\n"
        "protocol: rest_http\n"
        "container: ../containers/web.md\n"
        "---\n"
        "# Web API\n",
    )
    write_text(
        eidos_dir / "design" / "systems" / "web" / "system.md",
        "---\ntype: design/system\nid: DS-WEB\ntitle: Web Design System\nstatus: active\n---\n# Web DS\n",
    )
    write_text(
        eidos_dir / "design" / "systems" / "mobile" / "system.md",
        "---\ntype: design/system\nid: DS-MOBILE\ntitle: Mobile Design System\nstatus: active\n---\n# Mobile DS\n",
    )
    write_text(
        eidos_dir / "design" / "systems" / "web" / "components" / "button.md",
        "---\ntype: design/ui-component\nid: UIC-WEB-BTN\ntitle: Web Button\ndesign_system: ../system.md\n---\n# Web Button\n",
    )
    write_text(
        eidos_dir / "design" / "systems" / "mobile" / "components" / "button.md",
        "---\ntype: design/ui-component\nid: UIC-MOBILE-BTN\ntitle: Mobile Button\ndesign_system: ../system.md\n---\n# Mobile Button\n",
    )
    write_text(
        eidos_dir / "design" / "clients" / "web" / "screens" / "settings.md",
        "---\ntype: design/screen\nid: SCR-WEB-SETTINGS\ntitle: Web Settings\nroute: /settings\n---\n# Web Settings\n",
    )
    write_text(
        eidos_dir / "design" / "clients" / "mobile" / "screens" / "settings.md",
        "---\ntype: design/screen\nid: SCR-MOBILE-SETTINGS\ntitle: Mobile Settings\nroute: /mobile/settings\n---\n# Mobile Settings\n",
    )
    write_text(
        eidos_dir / "design" / "clients" / "web" / "flows" / "manage.md",
        "---\n"
        "type: design/flow\n"
        "id: FLOW-WEB-MANAGE\n"
        "title: Web Manage Flow\n"
        "flow_type: client_internal\n"
        "steps:\n"
        "  - step: 1\n"
        "    title: Open Settings\n"
        "    screen: ../screens/settings.md\n"
        "    action: Click gear\n"
        "---\n"
        "# Web Manage Flow\n",
    )
    write_text(
        eidos_dir / "design" / "clients" / "mobile" / "flows" / "manage.md",
        "---\n"
        "type: design/flow\n"
        "id: FLOW-MOBILE-MANAGE\n"
        "title: Mobile Manage Flow\n"
        "flow_type: client_internal\n"
        "steps:\n"
        "  - step: 1\n"
        "    title: Open Settings\n"
        "    screen: ../screens/settings.md\n"
        "    action: Tap gear\n"
        "---\n"
        "# Mobile Manage Flow\n",
    )
    write_text(
        eidos_dir / "design" / "clients" / "web" / "client.md",
        "---\n"
        "type: design/client\n"
        "id: CLT-WEB\n"
        "title: Web App\n"
        "platform: web\n"
        "design_system: ../../systems/web/system.md\n"
        "container: ../../../architecture/containers/web.md\n"
        "screens:\n"
        "  - ./screens/settings.md\n"
        "flows:\n"
        "  - ./flows/manage.md\n"
        "---\n"
        "# Web App\n",
    )
    write_text(
        eidos_dir / "design" / "clients" / "mobile" / "client.md",
        "---\n"
        "type: design/client\n"
        "id: CLT-MOBILE\n"
        "title: Mobile App\n"
        "platform: ios\n"
        "design_system: ../../systems/mobile/system.md\n"
        "screens:\n"
        "  - ./screens/settings.md\n"
        "flows:\n"
        "  - ./flows/manage.md\n"
        "---\n"
        "# Mobile App\n",
    )

    data = get_portal_data(eidos_dir)

    caps = {c["id"]: c for c in data["capabilities"]}
    assert caps["CAP-BILL-INV"]["domain"] == "DOM-BILLING"
    assert caps["CAP-ID-LOGIN"]["domain"] == "DOM-IDENTITY"

    ctrs = {ct["id"]: ct for ct in data["contracts"]}
    assert ctrs["CTR-WEB-API"]["container"] == "CNT-WEB"

    cnts = {c["id"]: c for c in data["components"]}
    assert cnts["CNT-WEB"]["domain"] == "DOM-BILLING"
    assert cnts["CNT-WEB"]["contracts"]["provides"] == ["CTR-WEB-API"]

    uics = {u["id"]: u for u in data["ui_components"]}
    assert uics["UIC-WEB-BTN"]["design_system"] == "DS-WEB"
    assert uics["UIC-MOBILE-BTN"]["design_system"] == "DS-MOBILE"

    clients = {cl["id"]: cl for cl in data["clients"]}
    assert clients["CLT-WEB"]["design_system"] == "DS-WEB"
    assert clients["CLT-WEB"]["container"] == "CNT-WEB"
    assert clients["CLT-WEB"]["screens"] == ["SCR-WEB-SETTINGS"]
    assert clients["CLT-WEB"]["flows"] == ["FLOW-WEB-MANAGE"]
    assert clients["CLT-MOBILE"]["design_system"] == "DS-MOBILE"
    assert clients["CLT-MOBILE"]["screens"] == ["SCR-MOBILE-SETTINGS"]
    assert clients["CLT-MOBILE"]["flows"] == ["FLOW-MOBILE-MANAGE"]

    flows = {f["id"]: f for f in data["flows"]}
    assert "Web Settings" in flows["FLOW-WEB-MANAGE"]["mermaid"]
    assert "Mobile Settings" not in flows["FLOW-WEB-MANAGE"]["mermaid"]
    assert "Mobile Settings" in flows["FLOW-MOBILE-MANAGE"]["mermaid"]
    assert "Web Settings" not in flows["FLOW-MOBILE-MANAGE"]["mermaid"]


def test_portal_scalar_and_list_coercion_helpers() -> None:
    """_coerce_portal_str and _coerce_portal_str_list normalize YAML scalars without container repr leaks."""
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


def test_portal_generator_coerces_non_string_yaml_scalars_across_all_spec_types(tmp_path: Path) -> None:
    """Unquoted YAML int/float/bool scalars and list entries emit strictly string values in portal JSON."""
    repo = tmp_path / "repo"
    init_repository(repo, title="Draft Scalars", force=True)
    eidos_dir = repo / "eidos"

    write_text(
        eidos_dir / "system.md",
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
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "api.md",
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
        f"  - id: {inv_id('SYN-API-1')}\n"
        "    rule: 42\n"
        "    test_binding: 99\n"
        "decisions:\n"
        "  - id: DEC-CNT-1\n"
        "    title: 501\n"
        "    decision: false\n"
        "---\n"
        "# Container: 500\n",
    )
    write_text(
        eidos_dir / "architecture" / "components" / "handler.md",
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
        f"  - id: {inv_id('SYN-CMP-1')}\n"
        "    rule: false\n"
        "    test_binding: 12\n"
        "decisions:\n"
        "  - id: DEC-CMP-1\n"
        "    title: 601\n"
        "    decision: 602\n"
        "---\n"
        "# Component: 600\n",
    )
    write_text(
        eidos_dir / "architecture" / "contracts" / "api-ctr.md",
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
    )
    dom_dir = eidos_dir / "domains" / "billing"
    write_text(
        dom_dir / "domain.md",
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
    )
    write_text(
        dom_dir / "capabilities" / "cap.md",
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
        f"    - id: {inv_id('SYN-CAP-1')}\n"
        "      rule: 77\n"
        "      test_binding: false\n"
        "---\n"
        "# Capability: 202\n",
    )
    write_text(
        eidos_dir / "personas" / "admin.md",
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
    )
    write_text(
        eidos_dir / "policies" / "sec.md",
        "---\n"
        "type: product/policy\n"
        "id: POL-SEC\n"
        "title: 888\n"
        "category: 12\n"
        "severity: false\n"
        "status: 1\n"
        "invariants:\n"
        f"  - id: {inv_id('SYN-POL-1')}\n"
        "    rule: 999\n"
        "---\n"
        "# Policy: 888\n",
    )
    write_text(
        eidos_dir / "deltas" / "dlt-2026-001.md",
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
    )
    write_text(
        eidos_dir / "explorations" / "exp-2026-001.md",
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
    )
    write_text(
        eidos_dir / "explorations" / "exp-2026-002.md",
        "---\n"
        "type: product/exploration\n"
        "id: EXP-2026-002\n"
        "title: Scalar Criteria\n"
        "status: proposed\n"
        "exit_criteria: 42\n"
        "recommendation: 84\n"
        "---\n"
        "# Exploration: Scalar Criteria\n",
    )
    write_text(
        eidos_dir / "design" / "systems" / "core" / "system.md",
        "---\ntype: design/system\nid: DS-CORE\ntitle: 1001\nbrand_name: 1002\nextends: 1003\n---\n# DS\n",
    )
    clt_dir = eidos_dir / "design" / "clients" / "web"
    write_text(
        clt_dir / "client.md",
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
    )
    write_text(
        clt_dir / "flows" / "flow.md",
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
    )
    write_text(
        clt_dir / "screens" / "home.md",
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
    )
    write_text(
        eidos_dir / "design" / "ui-components" / "btn.md",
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
        f"  - id: {inv_id('SYN-UIC-1')}\n"
        "    rule: 5006\n"
        "    test_binding: 5007\n"
        "---\n# Button\n",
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


def test_portal_optional_str_mutation_and_chunk_frontmatter_coercion() -> None:
    """Direct unit checks for _coerce_optional_portal_str, _coerce_mutation_entries, and _normalize_chunk_frontmatter."""
    assert _coerce_optional_portal_str(None) is None
    assert _coerce_optional_portal_str("   ") is None
    assert _coerce_optional_portal_str({"nested": 1}) is None
    assert _coerce_optional_portal_str([1, 2]) is None
    assert _coerce_optional_portal_str(1234567) == "1234567"
    assert _coerce_optional_portal_str(True) == "true"
    assert _coerce_optional_portal_str(False) == "false"
    assert _coerce_optional_portal_str("abcdef1") == "abcdef1"

    assert _coerce_mutation_entries("not-a-list") == []
    coerced_muts = _coerce_mutation_entries(
        [
            "not-a-dict",
            42,
            {
                "operation": False,
                "target": 404,
                "title": 101,
                "details": 3.14,
                "entity_type": True,
                "expect": "not-an-object",
            },
            {
                "operation": "MODIFY",
                "target": "CNT-CORE",
                "details": True,
                "expect": {"status": "active"},
            },
        ]
    )
    assert len(coerced_muts) == 2
    assert coerced_muts[0] == {
        "operation": "false",
        "target": "404",
        "title": "101",
        "details": "3.14",
        "entity_type": "true",
    }
    assert coerced_muts[1]["operation"] == "modify"
    assert coerced_muts[1]["target"] == "CNT-CORE"
    assert coerced_muts[1]["details"] == "true"
    assert coerced_muts[1]["expect"] == {"status": "active"}

    normalized_fm = _normalize_chunk_frontmatter(
        {
            "type": "delta/mutation",
            "status": True,
            "vcs": {"branch": 2026, "base_commit": 1234567},
            "mutations": [
                {
                    "operation": "modify",
                    "target": 9001,
                    "title": False,
                    "details": 2.71,
                    "entity_type": 7,
                    "expect": None,
                }
            ],
            "decisions": [
                {
                    "id": 101,
                    "title": True,
                    "decision": 42,
                    "rationale": 3.14,
                    "rejected_alternatives": [{"option": 1, "reason_rejected": False}],
                }
            ],
            "invariants": [
                {
                    "id": inv_id("DEMO-CHUNK"),
                    "rule": 555,
                    "test_binding": False,
                }
            ],
            "technical": {
                "invariants": [
                    {
                        "id": inv_id("DEMO-TECH"),
                        "rule": True,
                        "test_binding": 999,
                    }
                ]
            },
        }
    )
    assert normalized_fm["status"] == "true"
    assert normalized_fm["vcs"] == {"branch": "2026", "base_commit": "1234567"}
    assert normalized_fm["mutations"] == [
        {
            "operation": "modify",
            "target": "9001",
            "title": "false",
            "details": "2.71",
            "entity_type": "7",
        }
    ]
    assert normalized_fm["decisions"][0]["id"] == "101"
    assert normalized_fm["decisions"][0]["title"] == "true"
    assert normalized_fm["decisions"][0]["decision"] == "42"
    assert normalized_fm["decisions"][0]["rationale"] == "3.14"
    assert normalized_fm["invariants"][0]["rule"] == "555"
    assert normalized_fm["invariants"][0]["test_binding"] == "false"
    assert normalized_fm["technical"]["invariants"][0]["rule"] == "true"
    assert normalized_fm["technical"]["invariants"][0]["test_binding"] == "999"


def test_portal_backend_coercion_passes_schema_validation_end_to_end(tmp_path: Path) -> None:
    """Verify persona status, numeric SHAs, memory dates, and draft chunk scalars pass portal-data.v1.schema.yaml."""
    root_validator, chunk_validator = _load_portal_schema_validators()
    repo = tmp_path / "demo_148"
    init_repository(repo, title="Demo Coercion Check", force=True)
    eidos_dir = repo / "eidos"

    write_text(
        eidos_dir / "personas" / "per-bool.md",
        "---\n"
        "type: product/persona\n"
        "id: PER-BOOL\n"
        "title: Bool Status Operator\n"
        "status: true\n"
        "role_type: human_operator\n"
        "goals:\n"
        "  - 100\n"
        "---\n"
        "# Persona: Bool Status Operator\n",
    )
    write_text(
        eidos_dir / "personas" / "per-int.md",
        "---\n"
        "type: product/persona\n"
        "id: PER-INT\n"
        "title: Int Status Operator\n"
        "status: 2026\n"
        "role_type: automated_agent\n"
        "---\n"
        "# Persona: Int Status Operator\n",
    )
    write_text(
        eidos_dir / "deltas" / "dlt-2026-148.md",
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-148\n"
        "title: Numeric SHA & Draft Chunk Scalars\n"
        "status: applied\n"
        "intent:\n"
        "  kind: bug\n"
        "  motivation: Coerce numeric git SHAs and draft mutation scalars.\n"
        "vcs:\n"
        "  branch: 2026\n"
        "  base_commit: 1234567\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: 404\n"
        "    title: 101\n"
        "    details: 3.14\n"
        "    entity_type: false\n"
        "    expect: null\n"
        "  - operation: create\n"
        "    target: CNT-CORE\n"
        "    title: true\n"
        "    details: true\n"
        "decisions:\n"
        "  - id: DEC-DEMO-148\n"
        "    title: 8080\n"
        "    decision: true\n"
        "    rationale: 1.5\n"
        "---\n"
        "# SpecDelta: Numeric SHA & Draft Chunk Scalars\n\nBody text.\n",
    )
    write_text(
        eidos_dir / "memory" / "mem-148-a.md",
        "---\n"
        "type: agent/memory\n"
        "id: MEM-DEMO-148A\n"
        "title: Numeric Commit Memory\n"
        "category: project\n"
        "status: active\n"
        "summary: Verify numeric SHA and YAML date coercion.\n"
        "verified_at: 2026-01-15\n"
        "verified_commit: 1234567\n"
        "expires_at: 2027-06-30\n"
        "promoted_to: 42\n"
        "targets:\n"
        "  entities: [PER-BOOL]\n"
        "---\n"
        "# Memory: Numeric Commit\n",
    )
    write_text(
        eidos_dir / "memory" / "mem-148-b.md",
        "---\n"
        "type: agent/memory\n"
        "id: MEM-DEMO-148B\n"
        "title: Null Optional Memory\n"
        "category: feedback\n"
        "status: active\n"
        "summary: Verify None stays None while bool promoted_to coerces.\n"
        "verified_at: '2026-01-15'\n"
        "verified_commit: null\n"
        "expires_at: null\n"
        "promoted_to: true\n"
        "targets:\n"
        "  entities: [PER-INT]\n"
        "---\n"
        "# Memory: Null Optional\n",
    )

    # 1. Validate raw get_portal_data()
    payload = get_portal_data(eidos_dir)
    _assert_portal_schema_valid(root_validator, payload, "get_portal_data() #148")

    per_by_id = {p["id"]: p for p in payload["personas"]}
    assert per_by_id["PER-BOOL"]["status"] == "true"
    assert per_by_id["PER-INT"]["status"] == "2026"

    dlt_148 = next(d for d in payload["deltas"]["applied"] if d["id"] == "DLT-2026-148")
    assert dlt_148["vcs"]["branch"] == "2026"
    assert dlt_148["vcs"]["base_commit"] == "1234567"
    assert dlt_148["mutations"][0]["target"] == "404"
    assert dlt_148["mutations"][0]["title"] == "101"
    assert dlt_148["mutations"][0]["details"] == "3.14"
    assert dlt_148["mutations"][0]["entity_type"] == "false"
    assert "expect" not in dlt_148["mutations"][0]

    mem_by_id = {m["id"]: m for m in payload["memories"]}
    assert mem_by_id["MEM-DEMO-148A"]["verified_commit"] == "1234567"
    assert mem_by_id["MEM-DEMO-148A"]["expires_at"] == "2027-06-30"
    assert mem_by_id["MEM-DEMO-148A"]["promoted_to"] == "42"
    assert mem_by_id["MEM-DEMO-148B"]["verified_commit"] is None
    assert mem_by_id["MEM-DEMO-148B"]["expires_at"] is None
    assert mem_by_id["MEM-DEMO-148B"]["promoted_to"] == "true"

    # 2. Build chunked static site and strictly validate data.json and specs/*.json
    site_dir = build_static_portal(eidos_dir, tmp_path / "site_chunked", single_file=False)
    data_json = json.loads((site_dir / "data.json").read_text(encoding="utf-8"))
    _assert_portal_schema_valid(root_validator, data_json, "chunked data.json #148")

    chunk_by_id: dict[str, dict[str, Any]] = {}
    for chunk_path in sorted((site_dir / "specs").glob("*.json")):
        chunk_obj = json.loads(chunk_path.read_text(encoding="utf-8"))
        _assert_portal_schema_valid(chunk_validator, chunk_obj, f"specs/{chunk_path.name}")
        chunk_by_id[chunk_obj["id"]] = chunk_obj

    dlt_chunk = chunk_by_id["DLT-2026-148"]
    assert dlt_chunk["frontmatter"]["vcs"]["base_commit"] == "1234567"
    assert dlt_chunk["frontmatter"]["mutations"][0]["target"] == "404"
    assert dlt_chunk["frontmatter"]["mutations"][0]["title"] == "101"
    assert dlt_chunk["frontmatter"]["mutations"][0]["details"] == "3.14"
    assert dlt_chunk["frontmatter"]["mutations"][0]["entity_type"] == "false"
    assert "expect" not in dlt_chunk["frontmatter"]["mutations"][0]
    assert dlt_chunk["frontmatter"]["mutations"][1]["title"] == "true"
    assert dlt_chunk["frontmatter"]["mutations"][1]["details"] == "true"
    assert dlt_chunk["frontmatter"]["decisions"][0]["title"] == "8080"
    assert dlt_chunk["frontmatter"]["decisions"][0]["decision"] == "true"
    assert dlt_chunk["frontmatter"]["decisions"][0]["rationale"] == "1.5"

    # 3. Direct builder historical compaction coerces unquoted mutation scalars too
    compacted = _build_chunked_bootstrap_payload(
        {
            "specs": [],
            "deltas": {
                "applied": [
                    {
                        "id": "DLT-DEMO-COMPACT",
                        "is_archived": True,
                        "mutations": [{"operation": True, "target": 404, "title": 101, "details": 3.14}],
                    }
                ]
            },
        },
        tmp_path / "direct_specs",
    )
    assert compacted["deltas"]["applied"][0]["mutations"] == [{"operation": "true", "target": "404", "title": "101"}]


def test_applied_and_rejected_deltas_emit_markdown_h1_heading(tmp_path: Path) -> None:
    """Applied and rejected SpecDeltas emit Markdown '# SpecDelta:' instead of legacy AsciiDoc '= SpecDelta:'."""
    eidos_dir = write_minimal_eidos(tmp_path, system_id="SYS-WAVED", title="Wave D Portal", include_arch=False)
    write_text(
        eidos_dir / "deltas" / "dlt-2026-001.md",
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
    )
    write_text(
        eidos_dir / "deltas" / "dlt-2026-002.md",
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-002\n"
        "title: Drop Unused Cache\n"
        "status: rejected\n"
        "intent:\n"
        "  kind: enabler\n"
        "---\n"
        "# SpecDelta: Drop Unused Cache\n",
    )

    data = get_portal_data(eidos_dir)
    spec_by_id = {s["id"]: s for s in data["specs"]}
    assert spec_by_id["DLT-2026-001"]["body"] == (
        "# SpecDelta: Relocate Schemas\n\nConsolidate schema files under assets.\n"
    )
    assert spec_by_id["DLT-2026-002"]["body"] == "# SpecDelta: Drop Unused Cache\n"
    for did in ("DLT-2026-001", "DLT-2026-002"):
        assert not spec_by_id[did]["body"].startswith("= SpecDelta:")


def test_empty_eidos_defaults_overview_system_id(tmp_path: Path) -> None:
    """Empty eidos/ emits overview.system_id == 'SYS-001' instead of None."""
    empty_eidos = tmp_path / "eidos"
    empty_eidos.mkdir()
    data = get_portal_data(empty_eidos)
    assert data["overview"]["system_id"] == "SYS-001"
    assert isinstance(data["overview"]["system_title"], str)
    assert data["overview"]["system_title"]


# ---------------------------------------------------------------------------
# Static Portal Builder & CLI Build Guardrails
# ---------------------------------------------------------------------------


def test_static_portal_rebuild_prunes_stale_chunks_hashed_assets_and_single_file_dirs(tmp_path: Path) -> None:
    """Rebuilding prunes deleted specs/*.json and old assets/portal-*.{js,css}, and removes stale dirs on single_file=True."""
    eidos_dir = write_minimal_eidos(tmp_path, system_id="SYS-WAVED", title="Wave D Portal", include_arch=False)
    deleted_dom = write_text(
        eidos_dir / "domains" / "payments" / "domain.md",
        "---\ntype: product/domain\nid: DOM-PAYMENTS\ntitle: Payments\n---\n# Domain: Payments\n",
    )
    deleted_delta = write_text(
        eidos_dir / "deltas" / "dlt-2026-002.md",
        "---\ntype: delta/mutation\nid: DLT-2026-002\ntitle: Temp Delta\nstatus: proposed\n---\n# SpecDelta: Temp Delta\n",
    )

    site_dir = tmp_path / "site"
    build_static_portal(eidos_dir, site_dir, single_file=False)

    assert (site_dir / "specs" / "DOM-PAYMENTS.json").is_file()
    assert (site_dir / "specs" / "DLT-2026-002.json").is_file()
    first_data_assets = sorted(p.name for p in (site_dir / "assets").glob("portal-data-*.js"))
    assert len(first_data_assets) == 1

    # Plant synthetic prior hashed portal JS/CSS and an unrelated custom file
    stale_js = write_text(site_dir / "assets" / "portal-deadbeef1234.js", "stale")
    stale_css = write_text(site_dir / "assets" / "portal-deadbeef1234.css", "stale")
    custom_file = write_text(site_dir / "assets" / "custom-keep.txt", "keep")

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
        sentinel = write_text(outside / "keep.json", "{}")
        (site_dir / "specs").symlink_to(outside)
        with pytest.raises(ValueError, match=r"symbolic link"):
            build_static_portal(eidos_dir, site_dir, single_file=True)
        assert sentinel.is_file()


def test_single_file_portal_rewrites_favicon_to_inline_svg_data_uri(tmp_path: Path) -> None:
    """--single-file rewrites root-absolute /favicon.ico to an inline data:image/svg+xml URI."""
    eidos_dir = write_minimal_eidos(tmp_path, system_id="SYS-WAVED", title="Wave D Portal", include_arch=False)
    out_single = build_static_portal(eidos_dir, tmp_path / "single", single_file=True)
    html = (out_single / "index.html").read_text(encoding="utf-8")
    assert 'href="/favicon.ico"' not in html
    assert 'rel="alternate icon" href="data:image/svg+xml,' in html


def test_portal_build_cli_rejects_empty_whitespace_and_repo_root_out(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_runner: Any,
) -> None:
    """`eidos portal build` rejects empty/whitespace --out and repo-root --out without polluting repo root."""
    repo = tmp_path / "repo"
    init_repository(repo, title="CLI Guard Repo", force=True)
    sub_dir = repo / "nested"
    sub_dir.mkdir()

    monkeypatch.chdir(repo)
    for bad_out in ("", "   ", ".", "./nested/..", str(repo), "site\x00bad"):
        res = cli_runner.invoke(cli_app, ["portal", "build", "-o", bad_out])
        assert res.exit_code != 0, f"Expected failure for -o {bad_out!r}, got rc=0: {res.output}"
        assert not (repo / "index.html").exists(), f"index.html written into repo root for -o {bad_out!r}"
        assert not (repo / "data.json").exists(), f"data.json written into repo root for -o {bad_out!r}"

    # Running from subdirectory with `-o ..` (resolves to repo root) or `-o ""` is also rejected
    monkeypatch.chdir(sub_dir)
    for bad_sub_out in ("", ".."):
        res = cli_runner.invoke(cli_app, ["portal", "build", "-p", str(repo / "eidos"), "-o", bad_sub_out])
        assert res.exit_code != 0, f"Expected failure from sub_dir for -o {bad_sub_out!r}: {res.output}"
        assert not (repo / "index.html").exists()

    # Positive control: dedicated subdirectory builds cleanly
    monkeypatch.chdir(repo)
    ok_res = cli_runner.invoke(cli_app, ["portal", "build", "-o", "site"])
    assert ok_res.exit_code == 0, ok_res.output
    assert (repo / "site" / "index.html").is_file()
    assert not (repo / "index.html").exists()


# ---------------------------------------------------------------------------
# Portal HTTP Server Security, Caching, Mtime Snapshots & Drift API
# ---------------------------------------------------------------------------


def test_portal_server_cached_validation_immune_to_torn_read_race(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_get_cached_validation reads an immutable bundle atomically and never caches torn S1/S2 pairs."""
    eidos_dir, pol_file = _write_minimal_portal_policy_repo(tmp_path, invalid_policy=False)
    with _portal_handler_scope(eidos_dir):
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
            "category: invalid_unknown_category\n---\n# Auth Policy Broken\n",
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

        # 3. Verify warm bundle reuse path avoids re-invoking SpecValidator,
        # and legacy cache-clear pattern still invalidates both bundle and validation reuse paths cleanly.
        val_calls = {"count": 0}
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
                _write_minimal_portal_policy_repo(tmp_path, invalid_policy=(i % 2 == 0))
                time.sleep(0.02)
            _write_minimal_portal_policy_repo(tmp_path, invalid_policy=False)
            time.sleep(0.05)
        finally:
            stop_evt.set()
            t1.join(timeout=5.0)
            t2.join(timeout=5.0)

        assert errors == []
        final_val = handler._get_cached_validation()
        assert final_val["is_clean"] is True


def test_portal_server_http_response_splitting_and_non_ascii_404_reason_phrase(tmp_path: Path) -> None:
    """Reject CRLF/NUL paths with 400 and never interpolate raw/non-ASCII paths into HTTP status reason."""
    eidos_dir = _make_minimal_portal_app_eidos(tmp_path)

    # Unit check: _safe_send_error strips CR/LF and non-ASCII characters before invoking send_error
    captured: list[tuple[int, str | None]] = []
    dummy = EidosPortalHandler.__new__(EidosPortalHandler)
    cast(Any, dummy).send_error = lambda code, msg=None: captured.append((int(code), msg))
    dummy._safe_send_error(404, "Bad\r\nSet-Cookie: pwn=1 🔥")
    assert len(captured) == 1
    assert captured[0][0] == 404
    sanitized_msg = captured[0][1] or ""
    assert "\r" not in sanitized_msg and "\n" not in sanitized_msg
    sanitized_msg.encode("ascii")

    with _portal_handler_scope(eidos_dir, static_dir=None, override_static=True), _running_portal_server() as (_, port):
        # 1. Percent-encoded CRLF / LF / NUL on GET and POST -> 400 Bad Request, zero header injection
        for method, target in (
            ("GET", "/%0d%0aSet-Cookie:%20pwn=1"),
            ("GET", "/missing%0aX-Injected:%201"),
            ("GET", "/%00null"),
            ("POST", "/%0d%0aSet-Cookie:%20pwn=1"),
            ("POST", "/api/%00null"),
        ):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request(method, target, headers={"Host": f"127.0.0.1:{port}"})
            resp = conn.getresponse()
            resp.read()
            assert resp.status == 400, f"{method} {target} should return 400"
            assert resp.reason == "Bad Request"
            assert resp.getheader("Set-Cookie") is None
            assert resp.getheader("X-Injected") is None
            conn.close()

        # 2. Non-Latin-1 UTF-8 404 path (emoji / CJK) returns 404 Not Found without UnicodeEncodeError
        for method, target in (
            ("GET", "/%F0%9F%94%A5-missing"),
            ("GET", "/%E6%97%A5%E6%9C%AC%E8%AA%9E"),
            ("POST", "/%F0%9F%94%A5-missing"),
        ):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request(method, target, headers={"Host": f"127.0.0.1:{port}"})
            resp = conn.getresponse()
            resp.read()
            assert resp.status == 404, f"{method} {target} should return 404"
            assert resp.reason == "Not Found"
            resp.reason.encode("ascii")
            conn.close()

        # 3. static_dir 404 path does not echo raw path or crash on non-ASCII
        static_root = tmp_path / "static"
        static_root.mkdir()
        EidosPortalHandler.static_dir = static_root
        conn_st = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn_st.request("GET", "/%F0%9F%94%A5-asset.png", headers={"Host": f"127.0.0.1:{port}"})
        resp_st = conn_st.getresponse()
        resp_st.read()
        assert resp_st.status == 404
        assert resp_st.reason == "Not Found"
        conn_st.close()


def test_portal_server_host_port_and_sse_max_events_unicode_and_oversized_int_guards(tmp_path: Path) -> None:
    """Unicode superscript digits and >4300-digit numbers must not raise ValueError."""
    dummy = EidosPortalHandler.__new__(EidosPortalHandler)
    cast(Any, dummy).server = type(
        "Srv", (), {"server_address": ("127.0.0.1", 3000), "portal_bound_host": "127.0.0.1"}
    )()

    for bad_host in (
        "127.0.0.1:\xb2",
        "[::1]:\xb2",
        "localhost:\u00b3",
        f"127.0.0.1:{'9' * 5000}",
        f"[::1]:{'9' * 5000}",
        "127.0.0.1:0",
        "127.0.0.1:65536",
        "[::1]:99999",
        "localhost:3000\r\nX-Evil: 1",
    ):
        assert dummy._is_allowed_host(bad_host) is False, f"Should reject {bad_host!r}"

    assert dummy._is_allowed_host("127.0.0.1:3000") is True
    assert dummy._is_allowed_host("[::1]:3000") is True
    assert dummy._is_allowed_host("localhost") is True

    # Live SSE endpoint with Unicode superscript & 5000-digit max_events must not raise ValueError
    eidos_dir = _make_minimal_portal_app_eidos(tmp_path)
    init_git_repo(tmp_path, commit_msg="initial")

    with _portal_handler_scope(eidos_dir), _running_portal_server() as (_, port):
        for query in (
            "once=1&max_events=%C2%B2",
            f"once=1&max_events={'9' * 5000}",
            "max_events=1",
        ):
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/events?{query}", timeout=5) as resp:
                assert resp.status == 200
                body = resp.read().decode("utf-8")
                assert "event: status" in body
                data_lines = [ln[6:] for ln in body.splitlines() if ln.startswith("data: ")]
                assert len(data_lines) == 1
                parsed = orjson.loads(data_lines[0])
                assert "version" in parsed and "drift" in parsed

        # Live socket test sending Host with 5000-digit port -> clean 403, never 500/dropped
        raw_resp = _raw_http_request(
            port,
            f"GET /health HTTP/1.1\r\nHost: 127.0.0.1:{'9' * 5000}\r\nConnection: close\r\n\r\n".encode("ascii"),
        ).decode("latin-1", errors="replace")
        assert raw_resp.startswith("HTTP/1.0 403") or raw_resp.startswith("HTTP/1.1 403")


def test_portal_mtime_snapshot_tracks_linked_worktrees_and_monorepo_subprojects(tmp_path: Path) -> None:
    """_compute_eidos_mtime_snapshot uses resolve_git_dirs for linked worktrees and monorepo subprojects."""
    # 1. Linked Git worktree (.git is a file pointing into main/.git/worktrees/<name>)
    main_repo = tmp_path / "main_repo"
    _make_minimal_portal_app_eidos(main_repo)
    init_git_repo(main_repo, commit_msg="initial")

    wt_dir = tmp_path / "linked_wt"
    run_git(main_repo, "worktree", "add", "-q", "-b", "feat-wt", str(wt_dir))
    assert (wt_dir / ".git").is_file()

    wt_eidos = wt_dir / "eidos"
    snap0 = _compute_eidos_mtime_snapshot(wt_eidos)

    # Staging an untracked root file (outside governed eidos/src/tests) changes git_dir/index -> snapshot changes
    time.sleep(0.02)
    write_text(wt_dir / "README.md", "# Worktree README\n")
    run_git(wt_dir, "add", "README.md")
    snap1 = _compute_eidos_mtime_snapshot(wt_eidos)
    assert snap1 != snap0, "Staging in linked worktree must invalidate snapshot via git_dir/index"

    # Committing in worktree advances common_dir/refs/heads/feat-wt -> snapshot changes
    time.sleep(0.02)
    run_git(wt_dir, "commit", "-q", "-m", "worktree commit")
    snap2 = _compute_eidos_mtime_snapshot(wt_eidos)
    assert snap2 != snap1, "Committing in linked worktree must invalidate snapshot via common_dir ref"

    # 2. Monorepo subproject (parent repo owns .git, subproject lives under services/billing/)
    mono_root = tmp_path / "monorepo"
    sub_root = mono_root / "services" / "billing"
    sub_eidos = _make_minimal_portal_app_eidos(sub_root, title="Billing Subproject")
    write_text(mono_root / "ROOT_NOTE.txt", "v1\n")
    init_git_repo(mono_root, commit_msg="initial")
    assert not (sub_root / ".git").exists()

    sub_snap0 = _compute_eidos_mtime_snapshot(sub_eidos)
    time.sleep(0.02)
    write_text(mono_root / "ROOT_NOTE.txt", "v2 updated content\n")
    commit_all(mono_root, "root commit")
    sub_snap1 = _compute_eidos_mtime_snapshot(sub_eidos)
    assert sub_snap1 != sub_snap0, "Commits in enclosing monorepo .git must invalidate subproject snapshot"


def test_portal_drift_includes_memory_files_and_governed_dirs_brace_and_bracket_roots(tmp_path: Path) -> None:
    """/api/drift includes cls.memory_files and _resolve_governed_candidate_dirs supports brace & [segment] roots."""
    # 1. _resolve_governed_candidate_dirs with leading brace globs and literal [segment] Next.js/SvelteKit dirs
    ws = tmp_path / "brace_bracket_ws"
    (ws / "apps" / "web").mkdir(parents=True)
    (ws / "packages" / "web").mkdir(parents=True)
    write_text(ws / "[locale]" / "app" / "[id]" / "page.tsx", "export default function Page() {}\n")
    (ws / "src" / "routes" / "[slug]").mkdir(parents=True)

    assert _resolve_governed_candidate_dirs("{apps,packages}/web/**", ws) == [
        (ws / "apps" / "web").resolve(),
        (ws / "packages" / "web").resolve(),
    ]
    assert _resolve_governed_candidate_dirs("{apps,nonexistent}/web/**", ws) == [(ws / "apps" / "web").resolve()]
    assert _resolve_governed_candidate_dirs("[locale]/app/**", ws) == [(ws / "[locale]" / "app").resolve()]
    assert _resolve_governed_candidate_dirs("[locale]/app/[id]/page.tsx", ws) == [
        (ws / "[locale]" / "app" / "[id]").resolve()
    ]
    assert _resolve_governed_candidate_dirs("src/routes/[slug]/*.ts", ws) == [
        (ws / "src" / "routes" / "[slug]").resolve()
    ]

    # Non-existent bracket character-class glob stops at parent dir or returns []
    assert _resolve_governed_candidate_dirs("src/mod_[0-9].py", ws) == [(ws / "src").resolve()]
    assert _resolve_governed_candidate_dirs("[a-z]/*.py", ws) == []
    assert _resolve_governed_candidate_dirs("../../etc/passwd", ws) == []

    # 2. _get_cached_drift includes cls.memory_files in changed_files
    repo = tmp_path / "mem_drift_repo"
    eidos_dir = _make_minimal_portal_app_eidos(repo)
    mem_file = write_text(
        eidos_dir / "memory" / "mem-ops-note.md",
        "---\n"
        "type: agent/memory\n"
        "id: MEM-OPS-NOTE\n"
        "title: Ops Note\n"
        "category: feedback\n"
        "status: active\n"
        "summary: Initial ops guidance.\n"
        "verified_at: '2026-12-01'\n"
        "---\n"
        "# Ops Note\n\n## Guidance\nInitial guidance.\n",
    )
    init_git_repo(repo, commit_msg="initial")

    mem_file.write_text(
        mem_file.read_text(encoding="utf-8") + "\nExtra operational note.\n",
        encoding="utf-8",
    )

    with _portal_handler_scope(eidos_dir):
        handler = EidosPortalHandler.__new__(EidosPortalHandler)
        handler.eidos_dir = eidos_dir
        drift_payload = handler._get_cached_drift()
        assert "error" not in drift_payload, drift_payload
        assert "eidos/memory/mem-ops-note.md" in drift_payload["changed_files"]


def test_portal_parse_host_port_and_origin_matching() -> None:
    """_parse_host_port and _origin_matches_host handle case, default ports, IPv6, and malformed values."""
    assert _parse_host_port("LOCALHOST:8090") == ("localhost", 8090)
    assert _parse_host_port("[::1]:8090") == ("[::1]", 8090)
    assert _parse_host_port("[::1]") == ("[::1]", None)
    assert _parse_host_port("127.0.0.1") == ("127.0.0.1", None)

    for bad in (
        None,
        "",
        "   ",
        "localhost/evil",
        "user@localhost:80",
        "localhost:80?x=1",
        "localhost:80#frag",
        "localhost:80\r\n",
        "[]",
        "[]:80",
        "[::1",
        "[::1]extra",
        "[::1]:abc",
        "[::1]:0",
        "[::1]:65536",
        ":80",
        "::1:80",
        "localhost:",
        "localhost:0",
        "localhost:70000",
        "localhost:\xb2",
    ):
        assert _parse_host_port(bad) is None, f"Expected None for {bad!r}"

    # Valid matches (case-insensitive, default port 80/443, IPv6)
    assert _origin_matches_host("http://localhost:3000", "localhost", 3000) is True
    assert _origin_matches_host("HTTP://LOCALHOST:3000", "localhost", 3000) is True
    assert _origin_matches_host("http://localhost", "localhost", 80) is True
    assert _origin_matches_host("http://localhost:80", "localhost", None) is True
    assert _origin_matches_host("https://localhost", "localhost", 443) is True
    assert _origin_matches_host("https://localhost:443", "localhost", None) is True
    assert _origin_matches_host("http://[::1]:3000", "[::1]", 3000) is True
    assert _origin_matches_host("http://[::1]", "[::1]", 80) is True

    # Mismatches & malformed origins
    for bad_origin, host, port in (
        (None, "localhost", 3000),
        ("", "localhost", 3000),
        ("   ", "localhost", 3000),
        ("null", "localhost", 3000),
        ("NULL", "localhost", 3000),
        ("http://evil.localhost:8080", "localhost", 3000),
        ("http://localhost:8080", "localhost", 3000),
        ("http://localhost", "localhost", 3000),
        ("https://localhost", "localhost", 80),
        ("http://localhost", "localhost", 443),
        ("http://127.0.0.1:3000", "localhost", 3000),
        ("https://evil.example", "localhost", 3000),
        ("ftp://localhost:3000", "localhost", 3000),
        ("javascript://localhost:3000", "localhost", 3000),
        ("http://", "localhost", 3000),
        ("localhost:3000", "localhost", 3000),
        ("http://localhost:3000/path", "localhost", 3000),
        ("http://user@localhost:3000", "localhost", 3000),
        ("http://localhost:3000?a=1", "localhost", 3000),
        ("http://localhost:3000#x", "localhost", 3000),
        ("http://localhost:3000 extra", "localhost", 3000),
        ("http://localhost:3000\n", "localhost", 3000),
        ("http://localhost:", "localhost", 3000),
        ("http://localhost:99999", "localhost", 3000),
        ("http://[invalid", "[::1]", 3000),
        ("http://[::1]:8080", "[::1]", 3000),
    ):
        assert _origin_matches_host(bad_origin, host, port) is False, (
            f"Expected False for origin={bad_origin!r} vs {host}:{port}"
        )


def test_portal_server_blocks_same_site_and_cross_origin_api_requests(tmp_path: Path) -> None:
    """Live PortalThreadingHTTPServer rejects same-site Sec-Fetch-Site and mismatched/malformed Origin."""
    eidos_dir = write_minimal_eidos(tmp_path, system_id="SYS-DEMO", title="Demo System", include_arch=False)

    class _BoundHandler(EidosPortalHandler):
        pass

    _BoundHandler.eidos_dir = eidos_dir
    with _running_portal_server(_BoundHandler) as (_, port):

        def _req(method: str, path: str, headers: dict[str, str], body: bytes = b"") -> int:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.request(method, path, body=body, headers=headers)
                resp = conn.getresponse()
                resp.read()
                return resp.status
            finally:
                conn.close()

        # GET /api/data with Sec-Fetch-Site: same-site & evil.localhost Origin -> 403
        assert (
            _req(
                "GET",
                "/api/data",
                {
                    "Host": f"localhost:{port}",
                    "Origin": "http://evil.localhost:8080",
                    "Sec-Fetch-Site": "same-site",
                },
            )
            == 403
        )

        # POST /api/validate with cross-origin Origin & NO Sec-Fetch-Site -> 403
        assert (
            _req(
                "POST",
                "/api/validate",
                {
                    "Host": f"localhost:{port}",
                    "Origin": "https://evil.example",
                    "Content-Length": "0",
                },
            )
            == 403
        )

        # Sec-Fetch-Site: same-site alone (without Origin) on /api/* -> 403
        assert (
            _req(
                "GET",
                "/api/data",
                {"Host": f"localhost:{port}", "Sec-Fetch-Site": "same-site"},
            )
            == 403
        )

        # Sec-Fetch-Site: cross-site and unknown/blank values on /api/* -> 403
        for bad_sfs in ("cross-site", "same-site", "invalid-token", ""):
            assert (
                _req(
                    "GET",
                    "/api/health",
                    {"Host": f"localhost:{port}", "Sec-Fetch-Site": bad_sfs},
                )
                == 403
            ), f"Expected 403 for Sec-Fetch-Site={bad_sfs!r}"

        # Mismatched port, alias, null, and malformed Origin on GET /api/* and POST -> 403
        for bad_origin in (
            "null",
            "",
            "http://localhost:8080",
            f"http://127.0.0.1:{port}",
            f"http://localhost:{port}/extra",
            f"ftp://localhost:{port}",
            "http://[invalid",
        ):
            assert (
                _req(
                    "GET",
                    "/api/health",
                    {"Host": f"localhost:{port}", "Origin": bad_origin},
                )
                == 403
            ), f"Expected 403 for GET Origin={bad_origin!r}"
            assert (
                _req(
                    "POST",
                    "/api/validate",
                    {"Host": f"localhost:{port}", "Origin": bad_origin, "Content-Length": "0"},
                )
                == 403
            ), f"Expected 403 for POST Origin={bad_origin!r}"

        # Legitimate same-origin, none, IPv6, and non-browser (no Origin/Sec-Fetch-Site) requests -> 200
        assert (
            _req(
                "GET",
                "/api/data",
                {
                    "Host": f"localhost:{port}",
                    "Origin": f"http://localhost:{port}",
                    "Sec-Fetch-Site": "same-origin",
                },
            )
            == 200
        )
        assert (
            _req(
                "GET",
                "/api/health",
                {"Host": f"localhost:{port}", "Sec-Fetch-Site": "none"},
            )
            == 200
        )
        assert (
            _req(
                "POST",
                "/api/validate",
                {
                    "Host": f"localhost:{port}",
                    "Origin": f"HTTP://LOCALHOST:{port}",
                    "Sec-Fetch-Site": "same-origin",
                    "Content-Length": "0",
                },
            )
            == 200
        )
        assert (
            _req(
                "GET",
                "/api/health",
                {
                    "Host": f"[::1]:{port}",
                    "Origin": f"http://[::1]:{port}",
                    "Sec-Fetch-Site": "same-origin",
                },
            )
            == 200
        )
        assert (
            _req(
                "GET",
                "/api/health",
                {"Host": f"[::1]:{port}", "Origin": "http://[::1]:8080"},
            )
            == 403
        )
        assert _req("GET", "/api/health", {"Host": f"127.0.0.1:{port}"}) == 200

        # Duplicate Origin or mixed Sec-Fetch-Site headers via raw socket -> 403
        raw_dup_origin = _raw_http_request(
            port,
            (
                f"GET /api/health HTTP/1.1\r\n"
                f"Host: localhost:{port}\r\n"
                f"Origin: http://localhost:{port}\r\n"
                f"Origin: https://evil.example\r\n"
                f"Connection: close\r\n\r\n"
            ).encode(),
        )
        assert raw_dup_origin.startswith((b"HTTP/1.0 403", b"HTTP/1.1 403"))

        raw_dup_sfs = _raw_http_request(
            port,
            (
                f"GET /api/health HTTP/1.1\r\n"
                f"Host: localhost:{port}\r\n"
                f"Sec-Fetch-Site: same-origin\r\n"
                f"Sec-Fetch-Site: same-site\r\n"
                f"Connection: close\r\n\r\n"
            ).encode(),
        )
        assert raw_dup_sfs.startswith((b"HTTP/1.0 403", b"HTTP/1.1 403"))


def test_portal_check_request_isolation_plain_dict_headers_fallback() -> None:
    """_get_header_values and _check_request_isolation work cleanly with plain dict headers."""
    handler: Any = object.__new__(EidosPortalHandler)
    handler.server = type("Srv", (), {"server_address": ("127.0.0.1", 3000), "portal_bound_host": "127.0.0.1"})()
    errors: list[tuple[int, str | None]] = []
    handler._safe_send_error = lambda code, msg=None: errors.append((int(code), msg))

    handler.command = "GET"
    handler.headers = {"Host": "localhost:3000", "Origin": "http://localhost:3000", "Sec-Fetch-Site": "same-origin"}
    assert handler._check_request_isolation("/api/data") is True
    assert errors == []

    handler.command = "POST"
    handler.headers = {"Host": "localhost:3000", "Origin": "https://evil.example"}
    assert handler._check_request_isolation("/custom-post") is False
    assert errors[-1][0] == 403
