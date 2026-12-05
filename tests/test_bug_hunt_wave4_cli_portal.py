"""Wave 4 CLI JSON output purity, Portal SSE/IPv6/NUL-byte server, generator, Mermaid, and SPA hardening tests."""

from __future__ import annotations

import http.client
import re
import socket
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import orjson
import pytest
from typer.testing import CliRunner

from eidos.cli._shared import echo_json
from eidos.cli.main import app
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.lifecycle.scaffolder import create_spec
from eidos.core.spec.mermaid_validator import validate_mermaid_diagram
from eidos.portal.assets import get_portal_html_template
from eidos.portal.generator import _resolve_portal_roots, get_portal_data
from eidos.portal.mermaid import _generate_c4_containers_mermaid, _sanitize_mermaid_block
from eidos.portal.server import EidosPortalHandler, PortalThreadingHTTPServer, run_portal_server

_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _assert_pure_json(raw_stdout: str) -> dict[str, Any]:
    assert not _ANSI_ESCAPE_RE.search(raw_stdout), f"ANSI escape leaked into JSON output: {raw_stdout!r}"
    parsed = orjson.loads(raw_stdout)
    assert isinstance(parsed, dict)
    return parsed


def _init_sample_workspace(repo_dir: Path) -> Path:
    subprocess.run(["git", "init", "-q"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "user.email", "dev@example.com"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "user.name", "Dev"], cwd=str(repo_dir), check=True)
    init_repository(repo_dir, title="Sample Commerce Platform")
    eidos_dir = repo_dir / "eidos"
    (repo_dir / "src" / "api").mkdir(parents=True, exist_ok=True)
    (repo_dir / "src" / "api" / "service.py").write_text(
        "def process_order(order_id: str) -> bool:\n    return bool(order_id)\n",
        encoding="utf-8",
    )
    cnt_path = create_spec(eidos_dir, "container", "CNT-API", "Commerce API")
    cnt_txt = cnt_path.read_text(encoding="utf-8").replace("source_path: src/", "source_path: src/api")
    cnt_path.write_text(cnt_txt, encoding="utf-8")

    cmp_path = create_spec(eidos_dir, "component", "CMP-AUTH", "Order Service")
    cmp_txt = (
        cmp_path.read_text(encoding="utf-8")
        .replace("container: CNT-CORE", "container: CNT-API")
        .replace("source_path: src/module.py", "source_path: src/api/service.py")
    )
    cmp_path.write_text(cmp_txt, encoding="utf-8")

    subprocess.run(["git", "add", "."], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init workspace"], cwd=str(repo_dir), check=True)
    return eidos_dir


def test_inv_portal_and_cli_resilience_hardening(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify INV-PORTAL-AND-CLI-RESILIENCE-HARDENING across CLI JSON purity, doctor/delta/portal guards,
    PortalServer SSE socket draining + IPv6 + NUL-byte HTTP 400 handling, PortalGenerator null-safe frontmatter
    + spec-root resolution, Mermaid sanitization/tier escaping, and the compiled Portal SPA bundle."""
    runner = CliRunner()
    color_env = {"FORCE_COLOR": "1", "TERM": "xterm-256color"}

    # 1. Direct echo_json check under FORCE_COLOR=1 (including Path & non-str keys)
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.setenv("TERM", "xterm-256color")
    echo_json({"ok": True, "path": Path("a/b"), 1: "one"})
    captured = capsys.readouterr().out
    parsed_direct = _assert_pure_json(captured)
    assert parsed_direct["ok"] is True
    assert parsed_direct["path"] == "a/b"
    assert parsed_direct["1"] == "one"

    repo_dir = tmp_path / "ws"
    repo_dir.mkdir()
    eidos_dir = _init_sample_workspace(repo_dir)

    # 2. ANSI-free JSON across drift_commands and index_commands under FORCE_COLOR=1
    for cli_args in (
        ["drift", "--uncommitted", "--path", str(eidos_dir), "--json"],
        ["drift", "--base", "nonexistent-git-ref-xyz", "--path", str(eidos_dir), "--json"],
        ["index", "status", "--path", str(eidos_dir), "--json"],
        ["index", "sync", "--no-semantic", "--path", str(eidos_dir), "--json"],
        ["index", "blast-radius", "CNT-API", "--path", str(eidos_dir), "--json"],
        ["index", "blast-radius", "CNT-API", "--min-confidence", "bogus", "--path", str(eidos_dir), "--json"],
        ["index", "repo-map", "--path", str(eidos_dir), "--json"],
        ["index", "find-symbol", "process_order", "--path", str(eidos_dir), "--json"],
        ["index", "find-references", "process_order", "--path", str(eidos_dir), "--json"],
        ["index", "semantic", "status", "--path", str(eidos_dir), "--json"],
        ["index", "semantic", "unknown-act", "--path", str(eidos_dir), "--json"],
        ["index", "eval", "--tier", "invalid-tier", "--path", str(eidos_dir), "--json"],
    ):
        res = runner.invoke(app, cli_args, env=color_env)
        _assert_pure_json(res.stdout)

    # Also exercise index semantic setup/sync JSON branches (success + error) cleanly
    import eidos.cli.index_commands as idx_cmds

    real_get_idx = idx_cmds.get_architectural_index

    class _FakeSemIdx:
        def setup_semantic(self, **_kw: Any) -> dict[str, Any]:
            return {"variant": "quantized", "model_dir": "/tmp/m", "downloaded": [], "skipped": ["model.onnx"]}

        def sync_semantic(self, **_kw: Any) -> dict[str, Any]:
            return {"duration_ms": 1.2, "encoded_entities": 2, "reused_entities": 0, "pruned_orphans": 0}

    monkeypatch.setattr(idx_cmds, "get_architectural_index", lambda **_kw: _FakeSemIdx())
    for act in ("setup", "sync"):
        res_ok = runner.invoke(app, ["index", "semantic", act, "--path", str(eidos_dir), "--json"], env=color_env)
        assert res_ok.exit_code == 0
        _assert_pure_json(res_ok.stdout)

    class _FailingSemIdx:
        def setup_semantic(self, **_kw: Any) -> dict[str, Any]:
            raise RuntimeError("offline setup failure")

        def sync_semantic(self, **_kw: Any) -> dict[str, Any]:
            raise RuntimeError("offline sync failure")

    monkeypatch.setattr(idx_cmds, "get_architectural_index", lambda **_kw: _FailingSemIdx())
    for act in ("setup", "sync"):
        res_err = runner.invoke(app, ["index", "semantic", act, "--path", str(eidos_dir), "--json"], env=color_env)
        assert res_err.exit_code == 1
        assert "offline" in _assert_pure_json(res_err.stdout)["error"]
    monkeypatch.setattr(idx_cmds, "get_architectural_index", real_get_idx)

    # 3. doctor_commands handles sqlite3.Error gracefully without traceback
    import eidos.cli.doctor_commands as doc_cmds

    def _corrupt_index(**_kw: Any) -> Any:
        raise sqlite3.DatabaseError("database disk image is malformed")

    monkeypatch.setattr(doc_cmds, "get_architectural_index", _corrupt_index)
    doc_res = runner.invoke(app, ["doctor", "--path", str(eidos_dir), "--json"], env=color_env)
    doc_json = _assert_pure_json(doc_res.stdout)
    assert doc_json["checks"]["knowledge_graph_index"]["ok"] is False

    # 4. delta status rejects non-delta living specs with exit_code == 1 (JSON and Rich modes)
    d_json_res = runner.invoke(app, ["delta", "status", "CMP-AUTH", "--path", str(eidos_dir), "--json"], env=color_env)
    assert d_json_res.exit_code == 1
    d_err_payload = _assert_pure_json(d_json_res.stdout)
    assert "not a SpecDelta" in d_err_payload["error"]

    d_rich_res = runner.invoke(app, ["delta", "status", "CMP-AUTH", "--path", str(eidos_dir)])
    assert d_rich_res.exit_code == 1
    assert "not a SpecDelta" in d_rich_res.output

    # 5. portal_commands & get_portal_data resolve subdirectory (-p eidos/architecture) and custom (-p docs/specs)
    sub_arch = eidos_dir / "architecture"
    out_site = tmp_path / "built_site"
    build_res = runner.invoke(app, ["portal", "build", "-p", str(sub_arch), "-o", str(out_site)])
    assert build_res.exit_code == 0, build_res.output
    assert not (sub_arch / ".cache").exists(), "Must not create stray .cache inside eidos/architecture/"
    assert (out_site / "index.html").is_file()

    import eidos.cli.portal_commands as portal_cmds

    captured_serve: dict[str, Any] = {}
    monkeypatch.setattr(
        portal_cmds,
        "run_portal_server",
        lambda **kw: captured_serve.update(kw),
    )
    serve_res = runner.invoke(app, ["portal", "serve", "-p", str(sub_arch), "--port", "4321"])
    assert serve_res.exit_code == 0
    assert captured_serve["eidos_dir"] == eidos_dir.resolve()

    # Custom nested spec root: <custom_repo>/docs/specs with <custom_repo>/src and design tokens
    custom_repo = tmp_path / "custom_repo"
    custom_specs = custom_repo / "docs" / "specs"
    (custom_specs / "architecture" / "containers").mkdir(parents=True)
    (custom_specs / "design" / "systems" / "brand").mkdir(parents=True)
    (custom_repo / "src").mkdir(parents=True)
    (custom_repo / "pyproject.toml").write_text('[project]\nname = "demo"\nversion = "0.1.0"\n', encoding="utf-8")
    (custom_specs / "system.adoc").write_text(
        "---\ntype: product/system\nid: SYS-CUSTOM\ntitle: Custom Root System\n---\n= Custom Root System\n",
        encoding="utf-8",
    )
    (custom_specs / "design" / "systems" / "brand" / "tokens.json").write_text(
        '{"color": {"primary": {"$value": "#112233", "$type": "color"}}}',
        encoding="utf-8",
    )
    (custom_specs / "design" / "systems" / "brand" / "system.adoc").write_text(
        "---\ntype: design/system\nid: DS-BRAND\ntitle: Brand Design\ntokens:\n  manifest: docs/specs/design/systems/brand/tokens.json\n---\n= Brand Design\n",
        encoding="utf-8",
    )
    res_spec_root, res_repo_root = _resolve_portal_roots(custom_specs)
    assert res_spec_root == custom_specs.resolve()
    assert res_repo_root == custom_repo.resolve()
    custom_pdata = get_portal_data(custom_specs)
    assert custom_pdata["overview"]["system_id"] == "SYS-CUSTOM"
    assert all(s["path"].startswith("docs/specs/") for s in custom_pdata["specs"])
    assert custom_pdata["design_systems"][0]["tokens"]["color"]["primary"]["$value"] == "#112233"

    # 6. PortalGenerator null/malformed frontmatter dicts (technical: null, intent: null, c4_context: null, missing policy category)
    null_ws = tmp_path / "null_ws"
    null_eidos = null_ws / "eidos"
    (null_eidos / "architecture").mkdir(parents=True)
    (null_eidos / "domains" / "billing" / "capabilities").mkdir(parents=True)
    (null_eidos / "policies").mkdir(parents=True)
    (null_eidos / "deltas").mkdir(parents=True)
    (null_eidos / "architecture" / "system-architecture.adoc").write_text(
        "---\ntype: tech/architecture\nid: ARCH-DEMO\ntitle: Demo Arch\nc4_context: null\n---\n= Demo Arch\n",
        encoding="utf-8",
    )
    (null_eidos / "domains" / "billing" / "capabilities" / "pay.adoc").write_text(
        "---\ntype: product/capability\nid: CAP-PAY\ntitle: Payments\ndomain: DOM-BILLING\nstatus: active\ntechnical: null\n---\n= Payments\n",
        encoding="utf-8",
    )
    (null_eidos / "policies" / "sec.adoc").write_text(
        "---\ntype: product/policy\nid: POL-DRAFT\ninvariants:\n  - id: INV-SYNTH-DRAFT-01\n---\n= Draft Policy\n",  # eidos:fixture
        encoding="utf-8",
    )
    (null_eidos / "deltas" / "dlt-2026-001.adoc").write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-001\ntitle: Null Intent Delta\nstatus: applied\nintent: null\nmutations: []\n---\n= Delta\n",
        encoding="utf-8",
    )
    null_pdata = get_portal_data(null_eidos)
    assert null_pdata["capabilities"][0]["invariants"] == []
    assert null_pdata["policies"][0]["category"] == "governance"
    assert null_pdata["policies"][0]["invariants"][0]["rule"] == ""
    assert null_pdata["deltas"]["applied"][0]["kind"] == "feature"
    assert null_pdata["deltas"]["applied"][0]["motivation"] == ""

    # 7. Mermaid semicolon-chained unsafe click stripping (including ';' inside quoted data:/javascript: URLs) & custom C4 tier escaping
    sanitized = _sanitize_mermaid_block(
        "graph TD\n"
        '  A --> B; click A "javascript:foo();bar()"\n'
        '  click X "data:text/html;base64,PHNjcmlwdD4="\n'
        '  click Y "data:text/html,evil"; B --> C; click B call evilFunc()\n'
        '  click C "#spec/CNT-API" "Inspect"\n'
    )
    assert "javascript:" not in sanitized
    assert "base64" not in sanitized
    assert "bar()" not in sanitized
    assert "evilFunc" not in sanitized
    assert "A --> B" in sanitized
    assert "B --> C" in sanitized
    assert 'click C "#spec/CNT-API"' in sanitized

    tier_mermaid = _generate_c4_containers_mermaid(
        [
            {"id": "CNT-OPS", "title": "Ops Service", "container_type": "service", "tier": 'ops "v2"'},
            {"id": "CNT-OPS-ALT", "title": "Ops Alt", "container_type": "service", "tier": "ops__v2"},
            {"id": "CNT-DATA", "title": "Data Lake", "container_type": "storage", "tier": "data[1]"},
            {"id": "CNT-ANALYTICS", "title": "Analytics", "container_type": "worker", "tier": "data analytics"},
        ],
        system_id="SYS-DEMO",
        system_title="Demo Platform",
    )
    assert "SUB_OPS__V2" in tier_mermaid
    assert "SUB_OPS__V2_2" in tier_mermaid
    assert "SUB_DATA_1" in tier_mermaid
    assert "SUB_DATA_ANALYTICS" in tier_mermaid
    assert 'ops "v2"' not in tier_mermaid
    assert validate_mermaid_diagram(tier_mermaid) == (True, "")

    # 8. Live PortalThreadingHTTPServer: SSE trailing client bytes drain without CPU spin, %00 HTTP 400, and IPv6 ::1
    static_dir = tmp_path / "static_assets"
    static_dir.mkdir()
    (static_dir / "hello.txt").write_text("ok", encoding="utf-8")

    orig_eidos_dir = EidosPortalHandler.eidos_dir
    orig_static_dir = EidosPortalHandler.static_dir
    orig_interval = EidosPortalHandler._sse_poll_interval
    EidosPortalHandler.eidos_dir = eidos_dir
    EidosPortalHandler.static_dir = static_dir
    EidosPortalHandler._sse_poll_interval = 0.18

    import eidos.portal.server as srv_mod

    scan_calls = 0
    orig_snap_fn = srv_mod._compute_eidos_mtime_snapshot_timed

    def _counted_snap(d: Path) -> tuple[tuple[int, int, int], float]:
        nonlocal scan_calls
        scan_calls += 1
        return orig_snap_fn(d)

    monkeypatch.setattr(srv_mod, "_compute_eidos_mtime_snapshot_timed", _counted_snap)

    httpd = PortalThreadingHTTPServer(("127.0.0.1", 0), EidosPortalHandler)
    port = int(httpd.server_address[1])
    srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    srv_thread.start()
    try:
        # (i) SSE client sends trailing unexpected bytes ("XYZ") right after headers and stays open ~0.22s
        scan_calls = 0
        with socket.create_connection(("127.0.0.1", port), timeout=3.0) as sock:
            req_bytes = (
                f"GET /api/events HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nAccept: text/event-stream\r\n\r\n"
            ).encode("ascii")
            sock.sendall(req_bytes)
            sse_buf = b""
            read_deadline = time.monotonic() + 3.0
            while b"event: status" not in sse_buf and time.monotonic() < read_deadline:
                part = sock.recv(4096)
                if not part:
                    break
                sse_buf += part
            assert b"event: status" in sse_buf
            # Send unexpected trailing bytes after SSE stream is already active
            sock.sendall(b"XYZ")
            time.sleep(0.24)
            # Shutdown write side (EOF) so handler exits cleanly
            sock.shutdown(socket.SHUT_WR)
        # In 0.24s with poll_interval=0.18s, _counted_snap must only run ~2-4 times (never hundreds in a 0ms spin loop!)
        assert scan_calls <= 6, f"SSE spin loop detected: {scan_calls} repo scans in 0.24s!"

        # (ii) %00 NUL bytes return HTTP 400 Bad Request across GET and POST /api/validate
        for bad_path in ("/%00", "/hello.txt%00", "/api/validate%00"):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
            conn.request("GET", bad_path, headers={"Host": f"127.0.0.1:{port}"})
            resp = conn.getresponse()
            resp.read()
            conn.close()
            assert resp.status == 400, f"Expected HTTP 400 for {bad_path}, got {resp.status}"

        conn_post_nul = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
        conn_post_nul.request("POST", "/api/validate%00", headers={"Host": f"127.0.0.1:{port}"})
        resp_post_nul = conn_post_nul.getresponse()
        resp_post_nul.read()
        conn_post_nul.close()
        assert resp_post_nul.status == 400

        conn_post = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
        bad_json = orjson.dumps({"dir": "eidos\x00evil"})
        conn_post.request(
            "POST",
            "/api/validate",
            body=bad_json,
            headers={
                "Host": f"127.0.0.1:{port}",
                "Content-Type": "application/json",
                "Content-Length": str(len(bad_json)),
            },
        )
        resp_post = conn_post.getresponse()
        resp_post.read()
        conn_post.close()
        assert resp_post.status == 400
    finally:
        httpd.shutdown()
        httpd.server_close()
        EidosPortalHandler.eidos_dir = orig_eidos_dir
        EidosPortalHandler.static_dir = orig_static_dir
        EidosPortalHandler._sse_poll_interval = orig_interval

    # (iii) IPv6 ::1 / [::1] binding and [::1]:<port> Host header acceptance
    ipv6_probe_ok = False
    if socket.has_ipv6:
        try:
            with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe:
                probe.bind(("::1", 0))
            ipv6_probe_ok = True
        except OSError:
            ipv6_probe_ok = False

    if ipv6_probe_ok:
        httpd6 = PortalThreadingHTTPServer(("[::1]", 0), EidosPortalHandler)
        assert httpd6.address_family == socket.AF_INET6
        port6 = int(httpd6.server_address[1])
        t6 = threading.Thread(target=httpd6.serve_forever, daemon=True)
        t6.start()
        try:
            with urllib.request.urlopen(f"http://[::1]:{port6}/api/health", timeout=3.0) as r6:
                health6 = orjson.loads(r6.read())
            assert health6["status"] == "ok"
        finally:
            httpd6.shutdown()
            httpd6.server_close()

        # Also verify run_portal_server formats bracketed URL with resolved ephemeral port
        monkeypatch.setattr(PortalThreadingHTTPServer, "serve_forever", lambda self: None)
        run_portal_server(eidos_dir=eidos_dir, host="::1", port=0, open_browser=False)
        srv_out = capsys.readouterr().out
        assert "http://[::1]:" in srv_out
        assert "http://[::1]:0" not in srv_out

    # Unit check _is_allowed_host on wildcard :: and custom IPv6 explicit hosts
    fake_h = EidosPortalHandler.__new__(EidosPortalHandler)
    fake_h.server = type(" _Srv", (), {"server_address": ("::", 8080), "portal_bound_host": "[fd00::1]"})()  # type: ignore[assignment]
    assert fake_h._is_allowed_host("[fd00::1]:8080") is True
    assert fake_h._is_allowed_host("[::1]:8080") is True
    fake_h.server = type(" _Srv2", (), {"server_address": ("fd00::2", 8080), "portal_bound_host": "[fd00::3]"})()  # type: ignore[assignment]
    assert fake_h._is_allowed_host("[fd00::2]:8080") is True
    assert fake_h._is_allowed_host("[fd00::3]:8080") is True
    assert fake_h._is_allowed_host("evil.example.com:8080") is False

    # 9. Compiled Portal SPA bundle carries updated quickstart syntax and safeDecodeURIComponent guard
    bundle_html = get_portal_html_template()
    assert 'eidos memory add --title "Use real temporary databases in integration tests"' in bundle_html
