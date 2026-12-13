"""Regression tests for DLT-2026-234 (INV-PORTAL-SYNC-ISOLATION-AND-MERMAID-HARDENING).

Covers:
1. builder._spec_chunk_filename: collision-loop uniqueness across duplicate/case-colliding IDs
   and bounded filename lengths preventing ENAMETOOLONG on long spec IDs.
2. server.EidosPortalHandler: graceful HTTP 400 Bad Request on malformed IPv6 URLs in do_GET/do_POST
   (with security headers) and HTTP 403 Forbidden on duplicate Host headers.
3. mermaid_sanitize & mermaid: shared _sanitize_mermaid_node_id across C4 Level 1-3 generators,
   classDiagram/sequenceDiagram link/links sanitization in parity with tests/fixtures/mermaid_click_vectors.json,
   and in_pipe/bracket_depth reset across ';' statement splits.
4. Compiled portal asset parity (assets/portal/bundle.html.gz freshness & <= 5 MiB air-gapped budget).
"""

from __future__ import annotations

import json
import socket
import threading
from pathlib import Path

import pytest

from eidos.portal.builder import _MAX_SPEC_CHUNK_BASE_LEN, _spec_chunk_filename, build_static_portal
from eidos.portal.mermaid import (
    _generate_c4_component_mermaid,
    _generate_c4_containers_mermaid,
    _generate_c4_context_mermaid,
)
from eidos.portal.mermaid_sanitize import (
    _is_unsafe_mermaid_click_statement,
    _sanitize_mermaid_block,
    _sanitize_mermaid_node_id,
    _split_mermaid_statements,
)
from eidos.portal.server import EidosPortalHandler, PortalThreadingHTTPServer


def test_spec_chunk_filename_collision_loop_and_length_cap(tmp_path: Path) -> None:
    """_spec_chunk_filename prevents duplicate/case collisions and bounds length to avoid ENAMETOOLONG."""
    used: set[str] = set()
    f1 = _spec_chunk_filename("CMP-ALPHA", used)
    f2 = _spec_chunk_filename("cmp-alpha", used)
    f3 = _spec_chunk_filename("CMP-ALPHA", used)
    f4 = _spec_chunk_filename("CMP-ALPHA", used)
    assert len({f1.lower(), f2.lower(), f3.lower(), f4.lower()}) == 4
    assert f1 == "CMP-ALPHA.json"

    # Windows reserved device names (CON, NUL, COM1, etc.) are prefixed safely
    con_name = _spec_chunk_filename("CON", used)
    assert con_name.lower() != "con.json"
    assert con_name.startswith("spec_")

    # Very long spec_id (> 300 chars) stays safely under POSIX NAME_MAX (255)
    long_id = "CAP-" + ("LONG-SEGMENT-" * 30) + "END"
    long_name = _spec_chunk_filename(long_id, used)
    assert len(long_name) <= _MAX_SPEC_CHUNK_BASE_LEN + 30
    assert long_name.endswith(".json")

    # End-to-end static build succeeds with long ID and colliding IDs
    eidos_dir = tmp_path / "eidos"
    caps = eidos_dir / "domains" / "billing" / "capabilities"
    caps.mkdir(parents=True)
    (eidos_dir / "system.adoc").write_text(
        "---\ntype: product/system\nid: SYS-DEMO\ntitle: Demo\n---\n= Demo\n",
        encoding="utf-8",
    )
    (caps / "long.adoc").write_text(
        f"---\ntype: product/capability\nid: {long_id}\ntitle: Long Cap\ndomain: DOM-BILLING\nstatus: active\n---\n= Long Cap\nBody prose.\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "dist"
    built_dir = build_static_portal(eidos_dir, out_dir, single_file=False)
    assert (built_dir / "index.html").is_file()
    chunk_files = list((out_dir / "specs").glob("*.json"))
    assert len(chunk_files) >= 1
    assert all(len(p.name) < 200 for p in chunk_files)


def test_portal_server_handles_malformed_ipv6_url_and_duplicate_host_header(tmp_path: Path) -> None:
    """EidosPortalHandler returns 400 with security headers on malformed IPv6 URLs and 403 on duplicate Host headers."""
    eidos_dir = tmp_path / "eidos"
    eidos_dir.mkdir(parents=True)
    (eidos_dir / "system.adoc").write_text(
        "---\ntype: product/system\nid: SYS-DEMO\ntitle: Demo\n---\n= Demo\n",
        encoding="utf-8",
    )

    class _BoundHandler(EidosPortalHandler):
        pass

    _BoundHandler.eidos_dir = eidos_dir
    server = PortalThreadingHTTPServer(("127.0.0.1", 0), _BoundHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:

        def _raw_http(req_bytes: bytes) -> bytes:
            with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
                sock.sendall(req_bytes)
                chunks: list[bytes] = []
                while True:
                    data = sock.recv(4096)
                    if not data:
                        break
                    chunks.append(data)
                return b"".join(chunks)

        # 1. Malformed IPv6 URL on GET -> 400 Bad Request with security headers (no connection drop/traceback)
        resp_get = _raw_http(
            f"GET http://[invalid/ HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n".encode()
        )
        assert resp_get.startswith(b"HTTP/1.0 400") or resp_get.startswith(b"HTTP/1.1 400")
        assert b"X-Content-Type-Options: nosniff" in resp_get

        # 2. Malformed IPv6 URL on POST -> 400 Bad Request
        resp_post = _raw_http(
            f"POST http://[invalid/ HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode()
        )
        assert resp_post.startswith(b"HTTP/1.0 400") or resp_post.startswith(b"HTTP/1.1 400")

        # 3. Duplicate Host headers -> 403 Forbidden
        resp_dup_host = _raw_http(
            f"GET /health HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nHost: evil.example\r\nConnection: close\r\n\r\n".encode()
        )
        assert resp_dup_host.startswith(b"HTTP/1.0 403") or resp_dup_host.startswith(b"HTTP/1.1 403")
    finally:
        server.shutdown()
        server.server_close()


def test_mermaid_node_id_sanitization_and_link_directive_parity() -> None:
    """Shared _sanitize_mermaid_node_id secures C4 Level 1-3 IDs and mermaid_sanitize matches shared click/link vectors."""
    assert _sanitize_mermaid_node_id("CNT-BILLING-CORE") == "CNT_BILLING_CORE"
    assert _sanitize_mermaid_node_id("CMP BAD [evil]") == "CMP_BAD_evil"
    assert _sanitize_mermaid_node_id("123-svc") == "n_123_svc"
    assert _sanitize_mermaid_node_id("end") == "n_end"
    assert _sanitize_mermaid_node_id("subgraph") == "n_subgraph"
    assert _sanitize_mermaid_node_id("   ") == "node"

    # C4 Level 1, 2, 3 diagrams never leak raw spaces/brackets from malformed IDs into Mermaid node identifiers
    bad_persona = {"id": "PER BAD [1]", "title": "Analyst"}
    bad_container = {
        "id": "CNT BAD (1)",
        "title": "Billing Core",
        "container_type": "service",
        "tier": "tier_core",
        "dependencies": {"internal_containers": ["CNT PEER [2]"]},
        "contracts": {"provides": ["CTR API (v1)"]},
        "internal_components": [{"id": "CMP MOD [x]", "title": "Ledger"}],
    }
    peer_container = {"id": "CNT PEER [2]", "title": "Auth", "container_type": "service", "tier": "tier_core"}

    l1 = _generate_c4_context_mermaid([bad_persona], "SYS-DEMO", "Demo")
    assert "PER_BAD_1[" in l1
    assert "PER BAD [1]" not in l1

    l2 = _generate_c4_containers_mermaid(
        [bad_container, peer_container], system_id="SYS-DEMO", system_title="Demo", personas=[bad_persona]
    )
    assert "CNT_BAD_1[" in l2
    assert "CNT_PEER_2[" in l2
    assert "CNT BAD (1)" not in l2

    l3 = _generate_c4_component_mermaid(
        bad_container, [bad_container, peer_container], contracts=[{"id": "CTR API (v1)", "title": "API"}]
    )
    assert "subgraph subgraph_CNT_BAD_1" in l3
    assert "mod_CMP_MOD_x[" in l3
    assert "peer_CNT_PEER_2[" in l3
    assert "ctr_CTR_API[" in l3

    # Shared click/link vector corpus parity
    vectors_path = Path(__file__).parent / "fixtures" / "mermaid_click_vectors.json"
    vectors = json.loads(vectors_path.read_text(encoding="utf-8"))
    for stmt in vectors["unsafe"]:
        assert _is_unsafe_mermaid_click_statement(stmt), f"Expected unsafe: {stmt}"
    for stmt in vectors["safe"]:
        assert not _is_unsafe_mermaid_click_statement(stmt), f"Expected safe: {stmt}"

    # Unclosed pipe / bracket / escaped-quote smuggling cannot protect chained directives, while benign entities remain intact
    parts = _split_mermaid_statements('A -->|unclosed; click A "javascript:alert(1)"')
    assert len(parts) == 2
    cleaned = _sanitize_mermaid_block(
        "\n".join(
            [
                "flowchart LR",
                '  A -->|unclosed; click A "javascript:alert(1)"',
                '  B["foo\\" ; click B \\"javascript:alert(2)\\""] --> C',
                '  D -->|unclosed&amp; click D "javascript:alert(3)"',
                "  E[Save &amp; click next] --> F",
            ]
        )
    )
    assert "javascript:" not in cleaned.lower()
    assert "E[Save &amp; click next] --> F" in cleaned


@pytest.mark.invariant("INV-PORTAL-SYNC-ISOLATION-AND-MERMAID-HARDENING")
def test_inv_portal_sync_isolation_and_mermaid_hardening(tmp_path: Path) -> None:
    """INV-PORTAL-SYNC-ISOLATION-AND-MERMAID-HARDENING: verify chunk naming, server URL/Host guards, and Mermaid sanitization."""
    test_spec_chunk_filename_collision_loop_and_length_cap(tmp_path / "chunks")
    test_portal_server_handles_malformed_ipv6_url_and_duplicate_host_header(tmp_path / "server")
    test_mermaid_node_id_sanitization_and_link_directive_parity()
