"""Regression tests for v0.43 Portal backend bug hunt findings (Bugs 1, 12, 58, 59, 64, 65, 66)."""

from __future__ import annotations

import http.client
import socket
import subprocess
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, cast

import orjson

from eidos.core.spec.mermaid_validator import validate_mermaid_diagram
from eidos.portal.generator import _extract_exploration_fields, get_portal_data
from eidos.portal.mermaid import (
    _extract_or_generate_flow_mermaid,
    _generate_c4_component_mermaid,
    _generate_c4_containers_mermaid,
    _generate_c4_context_mermaid,
    _generate_screen_state_mermaid,
    _sanitize_mermaid_block,
    _sanitize_state_transition_label,
)
from eidos.portal.server import (
    EidosPortalHandler,
    PortalThreadingHTTPServer,
    _compute_eidos_mtime_snapshot,
    _resolve_governed_candidate_dirs,
)


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def _init_git_repo(repo: Path) -> None:
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "tester@example.com")
    _git(repo, "config", "user.name", "Portal Tester")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "initial")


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


def _make_minimal_eidos(repo: Path, title: str = "Demo System") -> Path:
    eidos_dir = repo / "eidos"
    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "system.adoc").write_text(
        f"---\ntype: product/system\nid: SYS-DEMO\ntitle: {title}\n---\n= {title}\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "app.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-APP\n"
        "title: App Service\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src\n"
        "---\n"
        "= App Service\n",
        encoding="utf-8",
    )
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    return eidos_dir


def test_bug_1_http_response_splitting_and_non_ascii_404_reason_phrase(tmp_path: Path) -> None:
    """Bug 1: Reject CRLF/NUL paths with 400 and never interpolate raw/non-ASCII paths into HTTP status reason."""
    eidos_dir = _make_minimal_eidos(tmp_path)
    prev_eidos = EidosPortalHandler.eidos_dir
    prev_static = EidosPortalHandler.static_dir
    EidosPortalHandler.eidos_dir = eidos_dir
    EidosPortalHandler.static_dir = None
    _reset_portal_handler_caches()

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

    httpd = PortalThreadingHTTPServer(("127.0.0.1", 0), EidosPortalHandler)
    port = int(httpd.server_address[1])
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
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

        # 2. Non-Latin-1 UTF-8 404 path (emoji / CJK) must return 404 Not Found without UnicodeEncodeError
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

        # 3. Also verify static_dir 404 path does not echo raw path or crash on non-ASCII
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
    finally:
        httpd._portal_shutting_down = True
        httpd.shutdown()
        httpd.server_close()
        EidosPortalHandler.eidos_dir = prev_eidos
        EidosPortalHandler.static_dir = prev_static
        _reset_portal_handler_caches()


def test_bug_12_host_port_and_sse_max_events_unicode_and_oversized_int_guards(tmp_path: Path) -> None:
    """Bug 12: Unicode superscript digits and >4300-digit numbers must not raise ValueError."""
    dummy = EidosPortalHandler.__new__(EidosPortalHandler)
    cast(Any, dummy).server = type(
        "Srv", (), {"server_address": ("127.0.0.1", 3000), "portal_bound_host": "127.0.0.1"}
    )()

    # Malformed Unicode superscript digits, >4300-digit ports, and out-of-range ports -> False (never raise)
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
    eidos_dir = _make_minimal_eidos(tmp_path)
    _init_git_repo(tmp_path)
    prev_eidos = EidosPortalHandler.eidos_dir
    EidosPortalHandler.eidos_dir = eidos_dir
    _reset_portal_handler_caches()

    httpd = PortalThreadingHTTPServer(("127.0.0.1", 0), EidosPortalHandler)
    port = int(httpd.server_address[1])
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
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
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            req = f"GET /health HTTP/1.1\r\nHost: 127.0.0.1:{'9' * 5000}\r\nConnection: close\r\n\r\n"
            sock.sendall(req.encode("ascii"))
            raw_resp = sock.recv(4096).decode("latin-1", errors="replace")
            assert raw_resp.startswith("HTTP/1.0 403") or raw_resp.startswith("HTTP/1.1 403")
    finally:
        httpd._portal_shutting_down = True
        httpd.shutdown()
        httpd.server_close()
        EidosPortalHandler.eidos_dir = prev_eidos
        _reset_portal_handler_caches()


def test_bug_64_mtime_snapshot_tracks_linked_worktrees_and_monorepo_subprojects(tmp_path: Path) -> None:
    """Bug 64: _compute_eidos_mtime_snapshot uses resolve_git_dirs for linked worktrees and monorepo subprojects."""
    # 1. Linked Git worktree (.git is a file pointing into main/.git/worktrees/<name>)
    main_repo = tmp_path / "main_repo"
    main_repo.mkdir()
    _make_minimal_eidos(main_repo)
    _init_git_repo(main_repo)

    wt_dir = tmp_path / "linked_wt"
    _git(main_repo, "worktree", "add", "-q", "-b", "feat-wt", str(wt_dir))
    assert (wt_dir / ".git").is_file()

    wt_eidos = wt_dir / "eidos"
    snap0 = _compute_eidos_mtime_snapshot(wt_eidos)

    # Staging an untracked root file (outside governed eidos/src/tests) changes git_dir/index -> snapshot changes
    time.sleep(0.02)
    (wt_dir / "README.md").write_text("# Worktree README\n", encoding="utf-8")
    _git(wt_dir, "add", "README.md")
    snap1 = _compute_eidos_mtime_snapshot(wt_eidos)
    assert snap1 != snap0, "Staging in linked worktree must invalidate snapshot via git_dir/index"

    # Committing in worktree advances common_dir/refs/heads/feat-wt -> snapshot changes
    time.sleep(0.02)
    _git(wt_dir, "commit", "-q", "-m", "worktree commit")
    snap2 = _compute_eidos_mtime_snapshot(wt_eidos)
    assert snap2 != snap1, "Committing in linked worktree must invalidate snapshot via common_dir ref"

    # 2. Monorepo subproject (parent repo owns .git, subproject lives under services/billing/)
    mono_root = tmp_path / "monorepo"
    sub_root = mono_root / "services" / "billing"
    sub_root.mkdir(parents=True)
    sub_eidos = _make_minimal_eidos(sub_root, title="Billing Subproject")
    (mono_root / "ROOT_NOTE.txt").write_text("v1\n", encoding="utf-8")
    _init_git_repo(mono_root)
    assert not (sub_root / ".git").exists()

    sub_snap0 = _compute_eidos_mtime_snapshot(sub_eidos)
    time.sleep(0.02)
    (mono_root / "ROOT_NOTE.txt").write_text("v2 updated content\n", encoding="utf-8")
    _git(mono_root, "add", "ROOT_NOTE.txt")
    _git(mono_root, "commit", "-q", "-m", "root commit")
    sub_snap1 = _compute_eidos_mtime_snapshot(sub_eidos)
    assert sub_snap1 != sub_snap0, "Commits in enclosing monorepo .git must invalidate subproject snapshot"


def test_bug_65_drift_includes_memory_files_and_governed_dirs_brace_and_bracket_roots(tmp_path: Path) -> None:
    """Bug 65: /api/drift includes cls.memory_files and _resolve_governed_candidate_dirs supports brace & [segment] roots."""
    # 1. _resolve_governed_candidate_dirs with leading brace globs and literal [segment] Next.js/SvelteKit dirs
    ws = tmp_path / "brace_bracket_ws"
    (ws / "apps" / "web").mkdir(parents=True)
    (ws / "packages" / "web").mkdir(parents=True)
    (ws / "[locale]" / "app" / "[id]").mkdir(parents=True)
    (ws / "[locale]" / "app" / "[id]" / "page.tsx").write_text("export default function Page() {}\n", encoding="utf-8")
    (ws / "src" / "routes" / "[slug]").mkdir(parents=True)

    brace_dirs = _resolve_governed_candidate_dirs("{apps,packages}/web/**", ws)
    assert brace_dirs == [(ws / "apps" / "web").resolve(), (ws / "packages" / "web").resolve()]

    partial_brace = _resolve_governed_candidate_dirs("{apps,nonexistent}/web/**", ws)
    assert partial_brace == [(ws / "apps" / "web").resolve()]

    bracket_root = _resolve_governed_candidate_dirs("[locale]/app/**", ws)
    assert bracket_root == [(ws / "[locale]" / "app").resolve()]

    bracket_file = _resolve_governed_candidate_dirs("[locale]/app/[id]/page.tsx", ws)
    assert bracket_file == [(ws / "[locale]" / "app" / "[id]").resolve()]

    nested_bracket = _resolve_governed_candidate_dirs("src/routes/[slug]/*.ts", ws)
    assert nested_bracket == [(ws / "src" / "routes" / "[slug]").resolve()]

    # Non-existent bracket character-class glob stops at parent dir or returns []
    char_class = _resolve_governed_candidate_dirs("src/mod_[0-9].py", ws)
    assert char_class == [(ws / "src").resolve()]
    assert _resolve_governed_candidate_dirs("[a-z]/*.py", ws) == []
    assert _resolve_governed_candidate_dirs("../../etc/passwd", ws) == []

    # 2. _get_cached_drift includes cls.memory_files in changed_files
    repo = tmp_path / "mem_drift_repo"
    repo.mkdir()
    eidos_dir = _make_minimal_eidos(repo)
    mem_dir = eidos_dir / "memory"
    mem_dir.mkdir(parents=True)
    mem_file = mem_dir / "mem-ops-note.adoc"
    mem_file.write_text(
        "---\n"
        "type: agent/memory\n"
        "id: MEM-OPS-NOTE\n"
        "title: Ops Note\n"
        "category: feedback\n"
        "status: active\n"
        "summary: Initial ops guidance.\n"
        "verified_at: '2026-12-01'\n"
        "---\n"
        "= Ops Note\n\n== Guidance\nInitial guidance.\n",
        encoding="utf-8",
    )
    _init_git_repo(repo)

    # Modify memory file in working tree
    mem_file.write_text(
        mem_file.read_text(encoding="utf-8") + "\nExtra operational note.\n",
        encoding="utf-8",
    )

    prev_eidos = EidosPortalHandler.eidos_dir
    EidosPortalHandler.eidos_dir = eidos_dir
    _reset_portal_handler_caches()
    try:
        handler = EidosPortalHandler.__new__(EidosPortalHandler)
        handler.eidos_dir = eidos_dir
        drift_payload = handler._get_cached_drift()
        assert "error" not in drift_payload, drift_payload
        assert "eidos/memory/mem-ops-note.adoc" in drift_payload["changed_files"]
    finally:
        EidosPortalHandler.eidos_dir = prev_eidos
        _reset_portal_handler_caches()


def test_bug_58_mermaid_v12_no_apostrophe_entities_and_state_transition_semicolon_safety() -> None:
    """Bug 58: All Mermaid generators avoid &#x27; and stateDiagram-v2 transitions never emit ';' entities."""
    # 1. Direct unit tests for _sanitize_state_transition_label
    assert _sanitize_state_transition_label("Save & continue") == "Save & continue"
    assert ";" not in _sanitize_state_transition_label('Step 1; Step 2 & <tag> "q"')
    assert "<" not in _sanitize_state_transition_label("Confirm user's <order>")
    assert ">" not in _sanitize_state_transition_label("Confirm user's <order>")
    assert "&#x27;" not in _sanitize_state_transition_label("Confirm user's <order>")
    assert ":" not in _sanitize_state_transition_label("Filter: active::v2")
    assert "%%" not in _sanitize_state_transition_label("100%% done")
    assert _sanitize_state_transition_label("") == "action"

    # 2. Screen state diagram with apostrophes, ampersands, semicolons, colons, angle tags, and quotes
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
    transition_lines = [ln for ln in state_diag.splitlines() if "-->" in ln and ":" in ln]
    assert len(transition_lines) == 1
    assert ";" not in transition_lines[0], f"Transition line must never contain ';': {transition_lines[0]}"
    assert "<order>" not in transition_lines[0].lower()
    assert "user's" in transition_lines[0].lower()

    # Validate with real Mermaid v12 QuickJS parser (catches bogus state / ';' syntax failures!)
    ok_state, err_state = validate_mermaid_diagram(state_diag)
    assert ok_state, f"stateDiagram-v2 failed Mermaid v12 validation: {err_state}\n{state_diag}"

    # 3. C4 Context, C4 Containers, C4 Component, and Flow diagrams avoid &#x27; and pass Mermaid v12 validation
    ctx_diag = _generate_c4_context_mermaid(
        personas=[{"id": "PER-OPS", "title": "O'Brien's <Ops>", "role": "Buyer's Lead"}],
        system_id="SYS-SHOP",
        system_title="Shop's <Core> Platform",
        external_systems=[{"name": "Stripe's <API>", "role": "Card's Gateway", "protocol": "HTTPS & O'Auth"}],
    )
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
            "title": "Merchant's <API>",
            "internal_components": [
                {
                    "id": "CMP-BILL",
                    "title": "Buyer's <Billing>",
                    "responsibility": "Computes buyer's <tax> & fee.",
                }
            ],
            "dependencies": {"internal_containers": ["CNT-WEB"]},
            "contracts": {"provides": ["CTR-PAY"]},
        },
        all_components=[{"id": "CNT-WEB", "title": "Buyer's <Web>"}],
        contracts=[{"id": "CTR-PAY", "title": "Buyer's <Payments> API"}],
    )
    flow_diag = _extract_or_generate_flow_mermaid(
        "FLOW-BUY",
        "client_internal",
        [
            {"step": 1, "title": "Buyer's <Cart>", "action": "Save & continue"},
            {"step": 2, "title": "Buyer's Receipt", "action": "Done"},
        ],
        "",
    )
    for name, diag in (("ctx", ctx_diag), ("cnt", cnt_diag), ("cmp", cmp_diag), ("flow", flow_diag)):
        assert "&#x27;" not in diag, f"Found &#x27; in {name}:\n{diag}"
        ok, err = validate_mermaid_diagram(diag)
        assert ok, f"Diagram {name} failed Mermaid v12 validation: {err}\n{diag}"

    # 4. _sanitize_mermaid_block strips bare-CR frontmatter, indented frontmatter, and unclosed directives
    indented = "  ---\n  config:\n    securityLevel: loose\n  ---\nflowchart TD\n  A --> B"
    assert _sanitize_mermaid_block(indented) == "flowchart TD\n  A --> B"
    cr_only = '---\rconfig:\r  securityLevel: loose\r---\rflowchart TD\r  A --> B\r  click A "javascript:alert(1)"'
    sanitized_cr = _sanitize_mermaid_block(cr_only)
    assert "securityLevel" not in sanitized_cr and "javascript:" not in sanitized_cr and "A --> B" in sanitized_cr
    unclosed = 'flowchart TD\n  A --> B\n%%{init: {"securityLevel": "loose"}}'
    sanitized_unclosed = _sanitize_mermaid_block(unclosed)
    assert "securityLevel" not in sanitized_unclosed and "A --> B" in sanitized_unclosed


def test_f4_mermaid_frontmatter_asymmetric_indent_bom_nbsp_and_click_smuggling() -> None:
    """F4: _sanitize_mermaid_block strips asymmetric-indent, BOM, NBSP, and click-smuggled YAML frontmatter."""
    payloads = [
        # Asymmetric opening indent (indented opening fence, zero-indented closing fence)
        "  ---\nconfig:\n  theme: forest\n  securityLevel: loose\n---\nflowchart TD\n  A --> B",
        # Asymmetric closing indent (zero-indented opening fence, indented closing fence)
        "---\nconfig:\n  theme: forest\n  securityLevel: loose\n  ---\nflowchart TD\n  A --> B",
        # Leading UTF-8 BOM before frontmatter
        "\ufeff---\nconfig:\n  theme: forest\n  securityLevel: loose\n---\nflowchart TD\n  A --> B",
        # Leading Unicode NBSP before frontmatter
        "\u00a0---\nconfig:\n  theme: forest\n  securityLevel: loose\n---\nflowchart TD\n  A --> B",
        # Click statement + BOM + NBSP smuggling frontmatter into line 1 after first pass
        '\ufeffclick A "javascript:alert(1)"\n\u00a0  ---\nconfig:\n  theme: forest\n  securityLevel: loose\n---\nflowchart TD\n  A --> B',
    ]
    for raw in payloads:
        sanitized = _sanitize_mermaid_block(raw)
        assert sanitized == "flowchart TD\n  A --> B", f"Failed to sanitize {raw!r} -> {sanitized!r}"
        assert "securityLevel" not in sanitized
        assert "theme: forest" not in sanitized
        assert "javascript:" not in sanitized
        ok, err = validate_mermaid_diagram(sanitized)
        assert ok, f"Sanitized Mermaid diagram failed validation: {err}\n{sanitized}"


def test_bug_59_source_file_path_resolution_client_refs_and_colliding_screen_stems(tmp_path: Path) -> None:
    """Bug 59: Relative refs resolve with source_file_path, client screens/flows resolve to IDs, colliding stems stay isolated."""
    eidos_dir = tmp_path / "eidos"
    for rel in (
        "domains/billing/capabilities",
        "domains/identity/capabilities",
        "architecture/containers",
        "architecture/components",
        "architecture/contracts",
        "design/systems/web/components",
        "design/systems/mobile/components",
        "design/clients/web/screens",
        "design/clients/web/flows",
        "design/clients/mobile/screens",
        "design/clients/mobile/flows",
    ):
        (eidos_dir / rel).mkdir(parents=True, exist_ok=True)

    (eidos_dir / "system.adoc").write_text(
        "---\ntype: product/system\nid: SYS-MULTI\ntitle: Multi-Client Suite\n---\n= Multi-Client Suite\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "billing" / "domain.adoc").write_text(
        "---\ntype: product/domain\nid: DOM-BILLING\ntitle: Billing Domain\n---\n= Billing Domain\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "identity" / "domain.adoc").write_text(
        "---\ntype: product/domain\nid: DOM-IDENTITY\ntitle: Identity Domain\n---\n= Identity Domain\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "billing" / "capabilities" / "invoice.adoc").write_text(
        "---\ntype: product/capability\nid: CAP-BILL-INV\ntitle: Invoicing\ndomain: ../domain.adoc\n---\n= Invoicing\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "identity" / "capabilities" / "login.adoc").write_text(
        "---\ntype: product/capability\nid: CAP-ID-LOGIN\ntitle: Login\ndomain: ../domain.adoc\n---\n= Login\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "web.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-WEB\n"
        "title: Web Container\n"
        "container_type: web_app\n"
        "runtime: TypeScript\n"
        "domain: ../../domains/billing/domain.adoc\n"
        "contracts:\n"
        "  provides:\n"
        "    - ../contracts/web-api.adoc\n"
        "---\n"
        "= Web Container\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "contracts" / "web-api.adoc").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-WEB-API\n"
        "title: Web API\n"
        "protocol: rest_http\n"
        "container: ../containers/web.adoc\n"
        "---\n"
        "= Web API\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "systems" / "web" / "system.adoc").write_text(
        "---\ntype: design/system\nid: DS-WEB\ntitle: Web Design System\nstatus: active\n---\n= Web DS\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "systems" / "mobile" / "system.adoc").write_text(
        "---\ntype: design/system\nid: DS-MOBILE\ntitle: Mobile Design System\nstatus: active\n---\n= Mobile DS\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "systems" / "web" / "components" / "button.adoc").write_text(
        "---\ntype: design/ui-component\nid: UIC-WEB-BTN\ntitle: Web Button\ndesign_system: ../system.adoc\n---\n= Web Button\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "systems" / "mobile" / "components" / "button.adoc").write_text(
        "---\ntype: design/ui-component\nid: UIC-MOBILE-BTN\ntitle: Mobile Button\ndesign_system: ../system.adoc\n---\n= Mobile Button\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "clients" / "web" / "screens" / "settings.adoc").write_text(
        "---\ntype: design/screen\nid: SCR-WEB-SETTINGS\ntitle: Web Settings\nroute: /settings\n---\n= Web Settings\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "clients" / "mobile" / "screens" / "settings.adoc").write_text(
        "---\ntype: design/screen\nid: SCR-MOBILE-SETTINGS\ntitle: Mobile Settings\nroute: /mobile/settings\n---\n= Mobile Settings\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "clients" / "web" / "flows" / "manage.adoc").write_text(
        "---\n"
        "type: design/flow\n"
        "id: FLOW-WEB-MANAGE\n"
        "title: Web Manage Flow\n"
        "flow_type: client_internal\n"
        "steps:\n"
        "  - step: 1\n"
        "    title: Open Settings\n"
        "    screen: ../screens/settings.adoc\n"
        "    action: Click gear\n"
        "---\n"
        "= Web Manage Flow\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "clients" / "mobile" / "flows" / "manage.adoc").write_text(
        "---\n"
        "type: design/flow\n"
        "id: FLOW-MOBILE-MANAGE\n"
        "title: Mobile Manage Flow\n"
        "flow_type: client_internal\n"
        "steps:\n"
        "  - step: 1\n"
        "    title: Open Settings\n"
        "    screen: ../screens/settings.adoc\n"
        "    action: Tap gear\n"
        "---\n"
        "= Mobile Manage Flow\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "clients" / "web" / "client.adoc").write_text(
        "---\n"
        "type: design/client\n"
        "id: CLT-WEB\n"
        "title: Web App\n"
        "platform: web\n"
        "design_system: ../../systems/web/system.adoc\n"
        "container: ../../../architecture/containers/web.adoc\n"
        "screens:\n"
        "  - ./screens/settings.adoc\n"
        "flows:\n"
        "  - ./flows/manage.adoc\n"
        "---\n"
        "= Web App\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "clients" / "mobile" / "client.adoc").write_text(
        "---\n"
        "type: design/client\n"
        "id: CLT-MOBILE\n"
        "title: Mobile App\n"
        "platform: ios\n"
        "design_system: ../../systems/mobile/system.adoc\n"
        "screens:\n"
        "  - ./screens/settings.adoc\n"
        "flows:\n"
        "  - ./flows/manage.adoc\n"
        "---\n"
        "= Mobile App\n",
        encoding="utf-8",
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


def test_bug_66_exploration_col0_exit_criteria_dash_recommendation_and_persona_decisions(tmp_path: Path) -> None:
    """Bug 66: Unbulleted Exit Criteria column-0 bullets, dash Recommendation bullets, and product/persona decisions."""
    # 1. Unbulleted **Exit Criteria**: with column-0 * bullets must stop before sibling * **Recommendation**:
    body_star = (
        "= Spike\n\n"
        "**Exit Criteria**:\n"
        "* Latency below 25ms\n"
        "* Zero schema regressions\n"
        "* **Recommendation**: Adopt WAL indexing\n"
    )
    ec_star, _, rec_star = _extract_exploration_fields({}, body_star, {}, "", [], "")
    assert ec_star == ["Latency below 25ms", "Zero schema regressions"]
    assert rec_star == "Adopt WAL indexing"

    # 2. Unbulleted *Exit Criteria*: with blank line + column-0 - bullets and - **Recommendation**:
    body_dash = (
        "= Spike 2\n\n"
        "*Exit Criteria*:\n\n"
        "- Bundle stays under 4 MiB\n"
        "- Passes all Vitest checks\n"
        "- **Status**: Completed\n\n"
        "- **Recommendation**: Ship incremental chunking.\n"
    )
    ec_dash, _, rec_dash = _extract_exploration_fields({}, body_dash, {}, "", [], "")
    assert ec_dash == ["Bundle stays under 4 MiB", "Passes all Vitest checks"]
    assert rec_dash == "Ship incremental chunking."

    # 3. Bulleted * **Exit Criteria**: must NOT swallow sibling top-level * **Other**: items
    body_bulleted = (
        "= Spike 3\n\n"
        "* **Exit Criteria**: Complete benchmark in 2 days.\n"
        "* **Other**: Sibling bullet should not be consumed.\n"
        "- *Decision*: Proceed with rollout.\n"
    )
    ec_bul, _, rec_bul = _extract_exploration_fields({}, body_bulleted, {}, "", [], "")
    assert ec_bul == ["Complete benchmark in 2 days."]
    assert rec_bul == "Proceed with rollout."

    # 4. product/persona decisions collected in get_portal_data()["decisions"]
    eidos_dir = _make_minimal_eidos(tmp_path)
    (eidos_dir / "personas").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "personas" / "buyer.adoc").write_text(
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
        "= Enterprise Buyer\n",
        encoding="utf-8",
    )
    portal_data: dict[str, Any] = get_portal_data(eidos_dir)
    per_decs = [d for d in portal_data["decisions"] if d.get("id") == "DEC-PER-SSO-01"]
    assert len(per_decs) == 1
    assert per_decs[0]["source_id"] == "PER-BUYER"
    assert per_decs[0]["source_type"] == "persona"
