"""Wave A Portal Security regression tests (A11 Mermaid entity sentinels & A12 HTTP isolation)."""

from __future__ import annotations

import http.client
import socket
import threading
from pathlib import Path
from typing import Any

import pytest

from eidos.portal.mermaid_sanitize import (
    _decode_mermaid_entities,
    _is_unsafe_mermaid_click_statement,
    _sanitize_mermaid_block,
)
from eidos.portal.server import (
    EidosPortalHandler,
    PortalThreadingHTTPServer,
    _origin_matches_host,
    _parse_host_port,
)


def _make_minimal_eidos(tmp_path: Path) -> Path:
    eidos_dir = tmp_path / "eidos"
    eidos_dir.mkdir(parents=True, exist_ok=True)
    (eidos_dir / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-DEMO\ntitle: Demo System\n---\n# Demo System\n",
        encoding="utf-8",
    )
    return eidos_dir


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


# ---------------------------------------------------------------------------
# A11: Mermaid 12.4.1 internal entity sentinel bypasses
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "stmt",
    [
        # Exact 3 repros from Wave A / #44 #5
        'click A "javascript\ufb02\u00b0\u00b058\u00b6\u00dfalert(1)"',
        'click A "javascript\ufb02\u00b0colon\u00b6\u00dfalert(1)"',
        "link Alice: Go @ javascript\ufb02\u00b0\u00b058\u00b6\u00dfalert(1)",
        # Additional sentinel obfuscation variants across directives & schemes
        'click A href "javascript\ufb02\u00b0\u00b0x3a\u00b6\u00dfalert(1)" "Open"',
        'click A "j\ufb02\u00b0amp\u00b6\u00df#x61;vascript\ufb02\u00b0colon\u00b6\u00dfalert(1)"',
        'click A "javascript&#xFB02;&#xB0;&#xB0;58;&#xB6;&#xDF;alert(1)"',
        'click A "vbscript\ufb02\u00b0\u00b058\u00b6\u00dfmsgbox(1)"',
        'click A "data\ufb02\u00b0colon\u00b6\u00dftext/html,<script>alert(1)</script>"',
        'click A "file\ufb02\u00b0\u00b058\u00b6\u00df///etc/passwd"',
        'link UserClass "javascript\ufb02\u00b0colon\u00b6\u00dfalert(1)" "Open"',
        'links Alice: {"Safe": "https://example.com", "Bad": "javascript\ufb02\u00b0\u00b058\u00b6\u00dfalert(1)"}',
    ],
)
def test_a11_mermaid_sentinel_click_and_link_payloads_rejected(stmt: str) -> None:
    """A11: Mermaid 12.4.1 internal entity sentinels must not bypass Python click/link sanitizers."""
    assert _is_unsafe_mermaid_click_statement(stmt) is True
    diagram = f"flowchart LR\n  A[Start] --> B[End]\n  {stmt}\n"
    cleaned = _sanitize_mermaid_block(diagram)
    assert "A[Start] --> B[End]" in cleaned
    assert "alert(1)" not in cleaned
    assert "msgbox(1)" not in cleaned
    assert "/etc/passwd" not in cleaned
    assert "\ufb02\u00b0" not in cleaned


def test_a11_decode_mermaid_entities_iterative_and_safe_directives_preserved() -> None:
    """A11: _decode_mermaid_entities decodes nested sentinels cleanly while preserving benign links."""
    assert _decode_mermaid_entities("javascript\ufb02\u00b0\u00b058\u00b6\u00dfalert(1)") == "javascript:alert(1)"
    assert _decode_mermaid_entities("javascript\ufb02\u00b0colon\u00b6\u00dfalert(1)") == "javascript:alert(1)"
    assert _decode_mermaid_entities("javascript&#xFB02;&#xB0;&#xB0;58&#xB6;&#xDF;alert(1)") == "javascript:alert(1)"

    safe_diagram = "\n".join(
        [
            "flowchart LR",
            "  A[Portal] --> B[Docs]",
            '  click A "https://example.com/docs" "Open Docs" _blank',
            '  click B "/local/guide" "Guide"',
            "  link Alice: Docs @ https://example.com/api",
        ]
    )
    cleaned = _sanitize_mermaid_block(safe_diagram)
    assert 'click A "https://example.com/docs" "Open Docs" _blank' in cleaned
    assert 'click B "/local/guide" "Guide"' in cleaned
    assert "link Alice: Docs @ https://example.com/api" in cleaned


# ---------------------------------------------------------------------------
# A12: Portal HTTP Server Sec-Fetch-Site & Origin isolation
# ---------------------------------------------------------------------------


def test_a12_parse_host_port_and_origin_matching_unit() -> None:
    """A12: _parse_host_port and _origin_matches_host handle case, default ports, IPv6, and malformed values."""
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


def test_a12_portal_server_blocks_same_site_and_cross_origin_api_requests(tmp_path: Path) -> None:
    """A12: Live PortalThreadingHTTPServer rejects same-site Sec-Fetch-Site and mismatched/malformed Origin."""
    eidos_dir = _make_minimal_eidos(tmp_path)

    class _BoundHandler(EidosPortalHandler):
        pass

    _BoundHandler.eidos_dir = eidos_dir
    server = PortalThreadingHTTPServer(("127.0.0.1", 0), _BoundHandler)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:

        def _req(method: str, path: str, headers: dict[str, str], body: bytes = b"") -> int:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.request(method, path, body=body, headers=headers)
                resp = conn.getresponse()
                resp.read()
                return resp.status
            finally:
                conn.close()

        # Exact repro 1 from #44 #10: GET /api/data with Sec-Fetch-Site: same-site & evil.localhost Origin -> 403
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

        # Exact repro 2 from #44 #10: POST /api/validate with cross-origin Origin & NO Sec-Fetch-Site -> 403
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
    finally:
        server.shutdown()
        server.server_close()


def test_a12_check_request_isolation_plain_dict_headers_fallback() -> None:
    """A12: _get_header_values and _check_request_isolation work cleanly with plain dict headers."""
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
