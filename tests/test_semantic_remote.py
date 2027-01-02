"""Unit and invariant tests for remote HTTP semantic embeddings (CMP-SEMANTIC-EMBEDDING-ENGINE)."""

from __future__ import annotations

import base64
import contextlib
import http.server
import importlib.util
import logging
import math
import socket
import struct
import threading
import time
from collections.abc import Callable, Generator, Sequence
from pathlib import Path
from typing import Any

import orjson
import pytest
from typer.testing import CliRunner

from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.index.graph.storage import EMBEDDING_SCHEMA_VERSION
from eidos.core.index.semantic import (
    HARRIER_EMBEDDING_DIM,
    HARRIER_MODEL_ID,
    REMOTE_EMBED_MAX_BATCH_SIZE,
    REMOTE_EMBED_MAX_BODY_BYTES,
    REMOTE_EMBED_MAX_TEXT_CHARS,
    RemoteEmbedConfig,
    RemoteEmbedError,
    _refresh_stale_embeddings_for_query,
    encode_remote_query,
    encode_remote_texts,
    encode_semantic_query,
    get_semantic_index_status,
    pack_embedding_f32,
    plan_remote_embed_batches,
    redact_token,
    resolve_remote_embed_config,
    sync_spec_embeddings,
    unpack_embedding_f32,
    validate_remote_embed_url,
)
from eidos.core.index.semantic import model as semantic_model
from eidos.core.index.semantic import remote as semantic_remote
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.lifecycle.scaffolder import create_spec


def _unit_vec_b64(axis: int = 0, *, dim: int = HARRIER_EMBEDDING_DIM, scale: float = 1.0) -> str:
    vals = [0.0] * dim
    vals[axis % dim] = scale
    raw = struct.pack(f"<{dim}f", *vals)
    return base64.b64encode(raw).decode("ascii")


def _vector_for_text_b64(text: str, *, dim: int = HARRIER_EMBEDDING_DIM) -> str:
    low = text.lower()
    vals = [0.0] * dim
    if any(kw in low for kw in ("hermetic", "airgapped", "vault", "egress", "isolation")):
        vals[0] = 0.95
        vals[1] = 0.31225
    elif any(kw in low for kw in ("invoice", "billing", "ledger", "payment")):
        vals[2] = 0.98
        vals[3] = 0.199
    else:
        vals[4] = 1.0
    raw = pack_embedding_f32(vals)
    return base64.b64encode(raw).decode("ascii")


class _RecordedRequest:
    def __init__(
        self,
        *,
        method: str,
        path: str,
        headers: dict[str, str],
        raw_body: bytes,
    ) -> None:
        self.method = method
        self.path = path
        self.headers = headers
        self.raw_body = raw_body
        self.json_body: Any = None
        with contextlib.suppress(ValueError):
            self.json_body = orjson.loads(raw_body)


@contextlib.contextmanager
def _fake_embed_server(
    handler_fn: Callable[[_RecordedRequest], tuple[int, dict[str, str], bytes]],
) -> Generator[tuple[str, list[_RecordedRequest]], None, None]:
    """Run an ephemeral localhost HTTP server recording every request."""
    recorded: list[_RecordedRequest] = []
    lock = threading.Lock()

    class _Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _dispatch(self) -> None:
            content_len = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(content_len) if content_len > 0 else b""
            req = _RecordedRequest(
                method=self.command,
                path=self.path,
                headers={k.lower(): v for k, v in self.headers.items()},
                raw_body=body,
            )
            with lock:
                recorded.append(req)
            status, resp_headers, resp_body = handler_fn(req)
            self.send_response(status)
            has_len = False
            for hk, hv in resp_headers.items():
                if hk.lower() == "content-length":
                    has_len = True
                self.send_header(hk, hv)
            if not has_len:
                self.send_header("Content-Length", str(len(resp_body)))
            self.send_header("Connection", "close")
            self.end_headers()
            if resp_body:
                self.wfile.write(resp_body)

        def do_POST(self) -> None:
            self._dispatch()

        def do_GET(self) -> None:
            self._dispatch()

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}", recorded
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


def _ok_embed_handler(req: _RecordedRequest) -> tuple[int, dict[str, str], bytes]:
    body = req.json_body
    assert isinstance(body, dict)
    texts = body["texts"]
    embeddings = [_vector_for_text_b64(str(t)) for t in texts]
    payload = orjson.dumps(
        {
            "model_id": HARRIER_MODEL_ID,
            "embedding_dim": HARRIER_EMBEDDING_DIM,
            "embeddings_b64": embeddings,
        }
    )
    return 200, {"Content-Type": "application/json"}, payload


def _scaffold_test_repo(tmp_path: Path, *, extra_components: int = 0) -> tuple[Path, Path]:
    init_repository(tmp_path, title="remote-embed-test-repo")
    eidos_dir = tmp_path / "eidos"
    create_spec(eidos_dir, "domain", "DOM-SECURITY", title="Security Governance Domain")
    create_spec(eidos_dir, "container", "CNT-REMOTE-EMBED-TEST-REPO", title="Remote Embed Test Container")
    cmp_vault = create_spec(eidos_dir, "component", "CMP-HERMETIC-VAULT", title="Hermetic Isolation Vault")
    cmp_vault.write_text(
        cmp_vault.read_text(encoding="utf-8") + "\nBlocks airgapped egress traffic.\n",
        encoding="utf-8",
    )
    cmp_bill = create_spec(eidos_dir, "component", "CMP-BILLING-LEDGER", title="Billing Invoice Ledger")
    cmp_bill.write_text(
        cmp_bill.read_text(encoding="utf-8") + "\nProcesses payment reconciliation and invoices.\n",
        encoding="utf-8",
    )
    for i in range(extra_components):
        create_spec(eidos_dir, "component", f"CMP-EXTRA-{i:02d}", title=f"Extra Component {i:02d}")
    return tmp_path, eidos_dir


@pytest.mark.invariant("INV-SEMANTIC-REMOTE-EMBEDDING-CONTRACT")
def test_remote_semantic_embedding_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify INV-SEMANTIC-REMOTE-EMBEDDING-CONTRACT: wire-compliant POST /v1/embed batching (1..16 texts,
    <=16_384 char cap, <=256 KiB JSON body cap), strict URL & redirect security (Authorization never forwarded),
    Bearer token redaction, remote doc sync into EMBEDDING_SCHEMA_VERSION='1' without ONNX installed,
    and fail-open remote query fallback."""
    secret_token = "eidos_rk_super_secret_token_987654321"
    monkeypatch.setattr(importlib.util, "find_spec", lambda _name: None)

    # 1. Batch splitting (>16 texts, >256 KiB body cap, 16_384 char cap)
    batches_count = plan_remote_embed_batches([f"doc-{i}" for i in range(35)], is_query=False)
    assert [len(b) for b in batches_count] == [16, 16, 3]
    for b in batches_count:
        assert len(orjson.dumps({"texts": b, "is_query": False})) <= REMOTE_EMBED_MAX_BODY_BYTES

    # 16 max-length (16,384-char) texts exceed 256 KiB (262,220 > 262,144) and must split cleanly
    oversized_texts = ["a" * (REMOTE_EMBED_MAX_TEXT_CHARS + 500) for _ in range(16)]
    batches_cap = plan_remote_embed_batches(oversized_texts, is_query=False)
    assert len(batches_cap) == 2
    assert [len(b) for b in batches_cap] == [15, 1]
    for b in batches_cap:
        assert all(len(t) == REMOTE_EMBED_MAX_TEXT_CHARS for t in b)
        assert len(orjson.dumps({"texts": b, "is_query": False})) <= REMOTE_EMBED_MAX_BODY_BYTES

    # 2. Live HTTP server: remote doc sync without ONNX + remote query fallback + auth header verification
    repo_root, eidos_dir = _scaffold_test_repo(tmp_path, extra_components=18)
    with _fake_embed_server(_ok_embed_handler) as (base_url, recorded):
        monkeypatch.setenv("EIDOS_SEMANTIC_REMOTE_EMBED_URL", f"{base_url}/v1/embed")
        monkeypatch.setenv("EIDOS_SEMANTIC_REMOTE_EMBED_DOCS", "true")
        monkeypatch.setenv("EIDOS_INDEX_REMOTE_TOKEN", secret_token)

        idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo_root, eidos_dir=eidos_dir)
        try:
            idx.sync(force=True)
            conn = idx._get_connection()

            st_before = get_semantic_index_status(conn, eidos_dir)
            assert st_before["runtime_available"] is False
            assert st_before["remote_embed_configured"] is True
            assert st_before["remote_embed_docs"] is True
            assert st_before["state"] == "not_synced"

            res = sync_spec_embeddings(conn, eidos_dir, force=False)
            assert res["encoded_entities"] >= 21
            assert res["reused_entities"] == 0
            # Verify batches respected <=16 texts, is_query=False, <=256 KiB, and Authorization header
            assert len(recorded) >= 2
            for req in recorded:
                assert req.method == "POST"
                assert req.path == "/v1/embed"
                assert req.headers.get("content-type") == "application/json"
                assert req.headers.get("accept") == "application/json"
                assert req.headers.get("accept-encoding") == "identity"
                assert req.headers.get("authorization") == f"Bearer {secret_token}"
                assert len(req.raw_body) <= REMOTE_EMBED_MAX_BODY_BYTES
                assert req.json_body["is_query"] is False
                assert 1 <= len(req.json_body["texts"]) <= REMOTE_EMBED_MAX_BATCH_SIZE

            emb_ver = conn.execute("SELECT value FROM metadata WHERE key = 'embedding_schema_ver';").fetchone()
            assert emb_ver is not None and emb_ver[0] == EMBEDDING_SCHEMA_VERSION == "1"

            st_after = get_semantic_index_status(conn, eidos_dir)
            assert st_after["state"] == "ready"
            assert st_after["stale_or_missing_embeddings"] == 0

            # Subsequent sync reuses fresh vectors with 0 HTTP requests
            calls_after_first = len(recorded)
            res2 = sync_spec_embeddings(conn, eidos_dir, force=False)
            assert res2["encoded_entities"] == 0
            assert res2["reused_entities"] == res["encoded_entities"]
            assert len(recorded) == calls_after_first

            # Remote query fallback via encode_semantic_query + query_fts (no ONNX installed!)
            q_blob = encode_semantic_query("airgapped egress isolation", eidos_dir)
            assert q_blob is not None and len(q_blob) == HARRIER_EMBEDDING_DIM * 4
            assert len(recorded) == calls_after_first + 1
            q_req = recorded[-1]
            assert q_req.json_body == {"texts": ["airgapped egress isolation"], "is_query": True}
            assert q_req.headers.get("authorization") == f"Bearer {secret_token}"

            hits = idx.query_fts("airgapped egress isolation", limit=5, use_semantic=True)
            assert any(h["id"] == "CMP-HERMETIC-VAULT" for h in hits)
        finally:
            idx.close()

    # 3. Redirect blocked (Authorization NEVER forwarded) & token redaction on 503 fail-open
    redirect_target_hits: list[_RecordedRequest] = []

    def _redirect_handler(req: _RecordedRequest) -> tuple[int, dict[str, str], bytes]:
        if req.path == "/v1/embed":
            return 307, {"Location": "/redirected-sink"}, b""
        redirect_target_hits.append(req)
        return 200, {"Content-Type": "application/json"}, b"{}"

    with _fake_embed_server(_redirect_handler) as (base_url, _):
        cfg = RemoteEmbedConfig(endpoint_url=f"{base_url}/v1/embed", remote_embed_docs=True, token=secret_token)
        assert secret_token not in repr(cfg)
        with pytest.raises(RemoteEmbedError) as exc_info:
            encode_remote_texts(["hello"], config=cfg, is_query=False)
        assert exc_info.value.status_code == 307
        assert secret_token not in str(exc_info.value)
        assert redirect_target_hits == []

    def _err_503_handler(req: _RecordedRequest) -> tuple[int, dict[str, str], bytes]:
        # Echo token deliberately to verify redaction scrubs server error bodies too
        body = orjson.dumps({"error": f"Overloaded for Bearer {secret_token} ({secret_token})"})
        return 503, {"Content-Type": "application/json", "Retry-After": "5"}, body

    with _fake_embed_server(_err_503_handler) as (base_url, _):
        monkeypatch.setenv("EIDOS_SEMANTIC_REMOTE_EMBED_URL", f"{base_url}/v1/embed")
        monkeypatch.setenv("EIDOS_INDEX_REMOTE_TOKEN", secret_token)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="eidos.core.index.semantic.remote"):
            assert encode_semantic_query("query during outage", eidos_dir) is None
        assert caplog.records
        for rec in caplog.records:
            assert secret_token not in rec.getMessage()
            assert "[REDACTED]" in rec.getMessage()


def test_url_validation_and_normalization() -> None:
    """Validate strict HTTP(S) URL acceptance, /v1/embed normalization, and rejection of unsafe URLs."""
    assert validate_remote_embed_url("https://index.example.com") == "https://index.example.com/v1/embed"
    assert validate_remote_embed_url("https://index.example.com/") == "https://index.example.com/v1/embed"
    assert validate_remote_embed_url("https://index.example.com/api") == "https://index.example.com/api/v1/embed"
    assert validate_remote_embed_url("https://index.example.com/v1/embed") == "https://index.example.com/v1/embed"
    assert validate_remote_embed_url("https://index.example.com/v1/embed/") == "https://index.example.com/v1/embed"
    assert validate_remote_embed_url("HTTP://127.0.0.1:8082/v1/embed") == "http://127.0.0.1:8082/v1/embed"
    assert validate_remote_embed_url("http://[::1]:8082") == "http://[::1]:8082/v1/embed"

    bad_urls = [
        "",
        "   ",
        "file:///etc/passwd",
        "ftp://embed.example.com/v1/embed",
        "gopher://embed.example.com/1",
        "https://",
        "https://user:secret@embed.example.com/v1/embed",
        "https://token@embed.example.com/v1/embed",
        "https://embed.example.com:99999/v1/embed",
        "https://embed.example.com:0/v1/embed",
        "https://embed.example.com:/v1/embed",
        "https://embed.example.com/v1/embed?foo=bar",
        "https://embed.example.com/v1/embed#frag",
        "https://embed.example.com/v1/embed;param=1",
        "https://embed.example.com\\v1\\embed",
        "https://embed.example.com/has space",
        " https://embed.example.com/v1/embed",
        "https://embed.example.com/v1/embed\nX-Injected: 1",
        "https://embed.example.com/v1/embed\x00",
        "https://embed.example.com/v1/embed\x7f",
        "http://[::1/v1/embed",
    ]
    for bad in bad_urls:
        with pytest.raises(ValueError) as exc_info:
            validate_remote_embed_url(bad)
        # Embedded credentials must never be echoed into ValueError text
        assert "secret" not in str(exc_info.value)


def test_config_and_env_resolution_precedence(tmp_path: Path) -> None:
    """Verify env var precedence over eidos.yaml for URL, remote_embed_docs, and token_env."""
    _, eidos_dir = _scaffold_test_repo(tmp_path)
    config_file = eidos_dir / "eidos.yaml"
    config_file.write_text(
        "version: 1\n"
        "context:\n"
        "  index:\n"
        "    remote_url: https://index-yaml.example.com\n"
        "    token_env: CUSTOM_EIDOS_TOKEN\n"
        "  semantic:\n"
        "    remote_embed_url: null\n"
        "    remote_embed_docs: false\n",
        encoding="utf-8",
    )

    # Falls back to context.index.remote_url + appends /v1/embed, reads CUSTOM_EIDOS_TOKEN
    cfg1 = resolve_remote_embed_config(eidos_dir, env={"CUSTOM_EIDOS_TOKEN": "tok-custom"})
    assert cfg1.endpoint_url == "https://index-yaml.example.com/v1/embed"
    assert cfg1.remote_embed_docs is False
    assert cfg1.token_env == "CUSTOM_EIDOS_TOKEN"
    assert cfg1.token == "tok-custom"

    # EIDOS_INDEX_REMOTE_URL overrides context.index.remote_url when remote_embed_url is unset
    cfg2 = resolve_remote_embed_config(
        eidos_dir,
        env={"EIDOS_INDEX_REMOTE_URL": "https://index-env.example.com", "CUSTOM_EIDOS_TOKEN": "tok-2"},
    )
    assert cfg2.endpoint_url == "https://index-env.example.com/v1/embed"

    # context.semantic.remote_embed_url beats EIDOS_INDEX_REMOTE_URL and context.index.remote_url
    config_file.write_text(
        "version: 1\n"
        "context:\n"
        "  index:\n"
        "    remote_url: https://index-yaml.example.com\n"
        "    token_env: CUSTOM_EIDOS_TOKEN\n"
        "  semantic:\n"
        "    remote_embed_url: https://embed-yaml.example.com/v1/embed\n"
        "    remote_embed_docs: true\n",
        encoding="utf-8",
    )
    cfg3 = resolve_remote_embed_config(eidos_dir, env={"EIDOS_INDEX_REMOTE_URL": "https://index-env.example.com"})
    assert cfg3.endpoint_url == "https://embed-yaml.example.com/v1/embed"
    assert cfg3.remote_embed_docs is True
    assert cfg3.token is None

    # EIDOS_SEMANTIC_REMOTE_EMBED_URL & EIDOS_SEMANTIC_REMOTE_EMBED_DOCS override YAML
    for truthy in ("1", "true", "TRUE", "yes", "on"):
        cfg_t = resolve_remote_embed_config(
            eidos_dir,
            env={
                "EIDOS_SEMANTIC_REMOTE_EMBED_URL": "http://svc-embed:8082/v1/embed",
                "EIDOS_SEMANTIC_REMOTE_EMBED_DOCS": truthy,
            },
        )
        assert cfg_t.endpoint_url == "http://svc-embed:8082/v1/embed"
        assert cfg_t.remote_embed_docs is True

    for falsy in ("0", "false", "FALSE", "no", "off"):
        cfg_f = resolve_remote_embed_config(
            eidos_dir,
            env={"EIDOS_SEMANTIC_REMOTE_EMBED_DOCS": falsy},
        )
        assert cfg_f.remote_embed_docs is False

    # Invalid URL or bool fails closed when strict=True and fails open when strict=False
    with pytest.raises(ValueError):
        resolve_remote_embed_config(
            eidos_dir,
            env={"EIDOS_SEMANTIC_REMOTE_EMBED_URL": "file:///etc/passwd"},
            strict=True,
        )
    cfg_open = resolve_remote_embed_config(
        eidos_dir,
        env={"EIDOS_SEMANTIC_REMOTE_EMBED_URL": "file:///etc/passwd"},
        strict=False,
    )
    assert cfg_open.endpoint_url is None
    assert cfg_open.remote_embed_docs is False

    with pytest.raises(ValueError):
        resolve_remote_embed_config(eidos_dir, env={"EIDOS_SEMANTIC_REMOTE_EMBED_DOCS": "maybe"}, strict=True)
    cfg_bad_bool = resolve_remote_embed_config(
        eidos_dir, env={"EIDOS_SEMANTIC_REMOTE_EMBED_DOCS": "maybe"}, strict=False
    )
    assert cfg_bad_bool.remote_embed_docs is False

    # Malformed tokens (control chars / whitespace / non-ASCII / C1 controls) rejected without leaking secret
    for bad_tok in (
        "secret-line1\r\nX-Evil: 1",
        "secret-zwsp\u200btok",
        "secret-smart\u201cquote\u201d",
        "secret-c1\x85ctrl",
    ):
        with pytest.raises(RemoteEmbedError) as exc_bad_tok:
            resolve_remote_embed_config(
                eidos_dir,
                env={"CUSTOM_EIDOS_TOKEN": bad_tok, "EIDOS_SEMANTIC_REMOTE_EMBED_DOCS": "true"},
                strict=True,
            )
        assert "secret-" not in str(exc_bad_tok.value)

    # Direct encode_remote_texts also rejects non-ASCII token as redacted RemoteEmbedError (never UnicodeEncodeError)
    with pytest.raises(RemoteEmbedError) as exc_direct_tok:
        encode_remote_texts(
            ["hello"],
            config=RemoteEmbedConfig(
                endpoint_url="http://127.0.0.1:9/v1/embed",
                token="direct-secret-\u200b-tok",
            ),
            is_query=True,
        )
    assert "direct-secret" not in str(exc_direct_tok.value)

    cfg_tok_open = resolve_remote_embed_config(
        eidos_dir,
        env={"CUSTOM_EIDOS_TOKEN": "token with spaces"},
        strict=False,
    )
    assert cfg_tok_open.endpoint_url is None
    assert cfg_tok_open.token is None

    # worker-indexer env trio (EIDOS_SEMANTIC_REMOTE_EMBED_URL + EIDOS_SEMANTIC_REMOTE_EMBED_DOCS + EIDOS_INDEX_REMOTE_TOKEN)
    # on a repo declaring custom context.index.token_env prefers EIDOS_INDEX_REMOTE_TOKEN (even if custom token is also set)
    cfg_worker_only = resolve_remote_embed_config(
        eidos_dir,
        env={
            "EIDOS_SEMANTIC_REMOTE_EMBED_URL": "http://svc-embed:8082/v1/embed",
            "EIDOS_SEMANTIC_REMOTE_EMBED_DOCS": "true",
            "EIDOS_INDEX_REMOTE_TOKEN": "internal-worker-token",
        },
        strict=True,
    )
    assert cfg_worker_only.endpoint_url == "http://svc-embed:8082/v1/embed"
    assert cfg_worker_only.remote_embed_docs is True
    assert cfg_worker_only.token_env == "EIDOS_INDEX_REMOTE_TOKEN"
    assert cfg_worker_only.token == "internal-worker-token"

    cfg_worker_both = resolve_remote_embed_config(
        eidos_dir,
        env={
            "EIDOS_SEMANTIC_REMOTE_EMBED_URL": "http://svc-embed:8082/v1/embed",
            "EIDOS_SEMANTIC_REMOTE_EMBED_DOCS": "true",
            "EIDOS_INDEX_REMOTE_TOKEN": "internal-worker-token",
            "CUSTOM_EIDOS_TOKEN": "corp-workstation-token",
        },
        strict=True,
    )
    assert cfg_worker_both.token_env == "EIDOS_INDEX_REMOTE_TOKEN"
    assert cfg_worker_both.token == "internal-worker-token"

    # When EIDOS_SEMANTIC_REMOTE_EMBED_URL is set but EIDOS_INDEX_REMOTE_TOKEN is unset, fall back to custom token_env
    cfg_worker_fallback = resolve_remote_embed_config(
        eidos_dir,
        env={
            "EIDOS_SEMANTIC_REMOTE_EMBED_URL": "http://svc-embed:8082/v1/embed",
            "CUSTOM_EIDOS_TOKEN": "corp-workstation-token",
        },
        strict=True,
    )
    assert cfg_worker_fallback.token_env == "CUSTOM_EIDOS_TOKEN"
    assert cfg_worker_fallback.token == "corp-workstation-token"

    # End-to-end HTTP verification: worker-indexer env trio authenticates with EIDOS_INDEX_REMOTE_TOKEN
    # even when the repository's eidos/eidos.yaml declares custom context.index.token_env
    with _fake_embed_server(_ok_embed_handler) as (base_url, recorded):
        worker_cfg = resolve_remote_embed_config(
            eidos_dir,
            env={
                "EIDOS_SEMANTIC_REMOTE_EMBED_URL": f"{base_url}/v1/embed",
                "EIDOS_SEMANTIC_REMOTE_EMBED_DOCS": "true",
                "EIDOS_INDEX_REMOTE_TOKEN": "internal-worker-token",
            },
            strict=True,
        )
        blobs = encode_remote_texts(["worker doc"], config=worker_cfg, is_query=False)
        assert len(blobs) == 1
        assert len(recorded) == 1
        assert recorded[0].headers.get("authorization") == "Bearer internal-worker-token"


def test_batch_planning_multibyte_and_small_body_cap() -> None:
    """Verify UTF-8 multibyte/escaped JSON byte accounting and binary-search truncation under tight body caps."""
    # Empty input -> empty batches
    assert plan_remote_embed_batches([]) == []

    # 4-byte emoji characters expand in UTF-8 bytes; batches must stay <= 256 KiB
    emoji_docs = ["🔥" * 10_000 for _ in range(10)]
    batches = plan_remote_embed_batches(emoji_docs, is_query=False)
    assert sum(len(b) for b in batches) == 10
    assert len(batches) >= 2
    for b in batches:
        assert len(orjson.dumps({"texts": b, "is_query": False})) <= REMOTE_EMBED_MAX_BODY_BYTES

    # Escaped quotes and control chars expand in JSON
    escaped_docs = ['"' * 5000 for _ in range(30)]
    esc_batches = plan_remote_embed_batches(escaped_docs, is_query=False)
    assert sum(len(b) for b in esc_batches) == 30
    for b in esc_batches:
        assert 1 <= len(b) <= REMOTE_EMBED_MAX_BATCH_SIZE
        assert len(orjson.dumps({"texts": b, "is_query": False})) <= REMOTE_EMBED_MAX_BODY_BYTES

    # Tight custom max_body_bytes triggers single-item truncation while staying strictly <= cap
    tight = plan_remote_embed_batches(["x" * 200, "y" * 200], is_query=True, max_body_bytes=100)
    assert len(tight) == 2
    for b in tight:
        assert len(orjson.dumps({"texts": b, "is_query": True})) <= 100

    with pytest.raises(ValueError, match="too small"):
        plan_remote_embed_batches(["hello"], max_body_bytes=10)


def test_response_validation_rejects_malformed_payloads() -> None:
    """Verify strict rejection of bad JSON, dim, count, base64, byte length, NaN/Inf, and oversized responses."""
    good_b64 = _unit_vec_b64(0)
    nan_blob = struct.pack(f"<{HARRIER_EMBEDDING_DIM}f", float("nan"), *([0.0] * (HARRIER_EMBEDDING_DIM - 1)))
    inf_blob = struct.pack(f"<{HARRIER_EMBEDDING_DIM}f", float("inf"), *([0.0] * (HARRIER_EMBEDDING_DIM - 1)))
    ninf_blob = struct.pack(f"<{HARRIER_EMBEDDING_DIM}f", float("-inf"), *([0.0] * (HARRIER_EMBEDDING_DIM - 1)))
    short_blob = struct.pack("<10f", *([1.0] * 10))

    cases: list[tuple[str, bytes]] = [
        ("invalid json", b"not-json"),
        ("json list", b"[1, 2, 3]"),
        (
            "missing model_id",
            orjson.dumps({"embedding_dim": HARRIER_EMBEDDING_DIM, "embeddings_b64": [good_b64]}),
        ),
        (
            "empty model_id",
            orjson.dumps({"model_id": "  ", "embedding_dim": HARRIER_EMBEDDING_DIM, "embeddings_b64": [good_b64]}),
        ),
        (
            "wrong dim int",
            orjson.dumps({"model_id": HARRIER_MODEL_ID, "embedding_dim": 512, "embeddings_b64": [good_b64]}),
        ),
        (
            "bool dim",
            orjson.dumps({"model_id": HARRIER_MODEL_ID, "embedding_dim": True, "embeddings_b64": [good_b64]}),
        ),
        (
            "wrong vector count",
            orjson.dumps(
                {"model_id": HARRIER_MODEL_ID, "embedding_dim": HARRIER_EMBEDDING_DIM, "embeddings_b64": [good_b64] * 2}
            ),
        ),
        (
            "non-string item",
            orjson.dumps(
                {"model_id": HARRIER_MODEL_ID, "embedding_dim": HARRIER_EMBEDDING_DIM, "embeddings_b64": [123]}
            ),
        ),
        (
            "bad base64",
            orjson.dumps(
                {
                    "model_id": HARRIER_MODEL_ID,
                    "embedding_dim": HARRIER_EMBEDDING_DIM,
                    "embeddings_b64": ["!!!notb64!!!"],
                }
            ),
        ),
        (
            "short blob length",
            orjson.dumps(
                {
                    "model_id": HARRIER_MODEL_ID,
                    "embedding_dim": HARRIER_EMBEDDING_DIM,
                    "embeddings_b64": [base64.b64encode(short_blob).decode("ascii")],
                }
            ),
        ),
        (
            "NaN float32",
            orjson.dumps(
                {
                    "model_id": HARRIER_MODEL_ID,
                    "embedding_dim": HARRIER_EMBEDDING_DIM,
                    "embeddings_b64": [base64.b64encode(nan_blob).decode("ascii")],
                }
            ),
        ),
        (
            "+Inf float32",
            orjson.dumps(
                {
                    "model_id": HARRIER_MODEL_ID,
                    "embedding_dim": HARRIER_EMBEDDING_DIM,
                    "embeddings_b64": [base64.b64encode(inf_blob).decode("ascii")],
                }
            ),
        ),
        (
            "-Inf float32",
            orjson.dumps(
                {
                    "model_id": HARRIER_MODEL_ID,
                    "embedding_dim": HARRIER_EMBEDDING_DIM,
                    "embeddings_b64": [base64.b64encode(ninf_blob).decode("ascii")],
                }
            ),
        ),
    ]

    for _label, payload in cases:
        with _fake_embed_server(lambda _req, p=payload: (200, {"Content-Type": "application/json"}, p)) as (
            base_url,
            _,
        ):
            cfg = RemoteEmbedConfig(endpoint_url=f"{base_url}/v1/embed")
            with pytest.raises(RemoteEmbedError, match="Remote embedding"):
                encode_remote_texts(["hello"], config=cfg, is_query=True)

    # Non-unit finite vectors get L2-normalized cleanly
    unnorm_payload = orjson.dumps(
        {
            "model_id": HARRIER_MODEL_ID,
            "embedding_dim": HARRIER_EMBEDDING_DIM,
            "embeddings_b64": [_unit_vec_b64(0, scale=5.0)],
        }
    )
    with _fake_embed_server(lambda _req: (200, {"Content-Type": "application/json"}, unnorm_payload)) as (base_url, _):
        cfg = RemoteEmbedConfig(endpoint_url=f"{base_url}/v1/embed")
        blobs = encode_remote_texts(["hello"], config=cfg, is_query=True)
        assert len(blobs) == 1
        vals = unpack_embedding_f32(blobs[0])
        assert math.isclose(vals[0], 1.0, rel_tol=1e-5)

    # Empty text sequence sends 0 HTTP requests
    with _fake_embed_server(_ok_embed_handler) as (base_url, recorded):
        cfg = RemoteEmbedConfig(endpoint_url=f"{base_url}/v1/embed")
        assert encode_remote_texts([], config=cfg) == []
        assert recorded == []

    # Oversized response is rejected
    oversized = b" " * (semantic_remote.REMOTE_EMBED_MAX_RESPONSE_BYTES + 128)
    with _fake_embed_server(lambda _req: (200, {"Content-Type": "application/json"}, oversized)) as (base_url, _):
        cfg = RemoteEmbedConfig(endpoint_url=f"{base_url}/v1/embed")
        with pytest.raises(RemoteEmbedError, match="exceeded maximum size"):
            encode_remote_texts(["hello"], config=cfg, is_query=True)

    # Unconfigured endpoint_url raises cleanly
    with pytest.raises(RemoteEmbedError, match="not configured"):
        encode_remote_texts(["hello"], config=RemoteEmbedConfig(endpoint_url=None))


def test_http_error_codes_timeout_and_token_redaction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify fail-open behavior on 401/403/429/503, timeouts, connection errors, and full token redaction."""
    _, eidos_dir = _scaffold_test_repo(tmp_path)
    monkeypatch.setattr(importlib.util, "find_spec", lambda _name: None)
    secret = "eidos_rk_redact_me_42"

    # Direct redact_token unit checks
    assert secret not in redact_token(f"Authorization: Bearer {secret} raw={secret}", secret)
    assert "Bearer [REDACTED]" in redact_token("Failed with Bearer some-other-token here")

    for status_code in (401, 403, 429, 503):

        def _err_handler(req: _RecordedRequest, code: int = status_code) -> tuple[int, dict[str, str], bytes]:
            return (
                code,
                {"Content-Type": "application/json", "Retry-After": "3"},
                orjson.dumps({"error": f"denied {secret}"}),
            )

        with _fake_embed_server(_err_handler) as (base_url, _):
            cfg = RemoteEmbedConfig(endpoint_url=f"{base_url}/v1/embed", token=secret)
            with pytest.raises(RemoteEmbedError) as exc_info:
                encode_remote_texts(["q"], config=cfg, is_query=True)
            assert exc_info.value.status_code == status_code
            assert exc_info.value.retry_after == "3"
            assert secret not in str(exc_info.value)

            # encode_semantic_query fails open cleanly to None
            monkeypatch.setenv("EIDOS_SEMANTIC_REMOTE_EMBED_URL", f"{base_url}/v1/embed")
            monkeypatch.setenv("EIDOS_INDEX_REMOTE_TOKEN", secret)
            caplog.clear()
            with caplog.at_level(logging.WARNING, logger="eidos.core.index.semantic.remote"):
                assert encode_semantic_query("billing", eidos_dir) is None
            assert all(secret not in r.getMessage() for r in caplog.records)

    # Timeout fail-open
    def _slow_handler(_req: _RecordedRequest) -> tuple[int, dict[str, str], bytes]:
        time.sleep(0.4)
        return _ok_embed_handler(_req)

    with _fake_embed_server(_slow_handler) as (base_url, _):
        assert (
            encode_remote_query(
                "billing",
                eidos_dir,
                env={
                    "EIDOS_SEMANTIC_REMOTE_EMBED_URL": f"{base_url}/v1/embed",
                    "EIDOS_INDEX_REMOTE_TOKEN": secret,
                },
                timeout_seconds=0.1,
            )
            is None
        )

    # Connection refused fail-open (bind and close ephemeral port)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        unused_port = s.getsockname()[1]
    assert (
        encode_remote_query(
            "billing",
            eidos_dir,
            env={
                "EIDOS_SEMANTIC_REMOTE_EMBED_URL": f"http://127.0.0.1:{unused_port}/v1/embed",
                "EIDOS_INDEX_REMOTE_TOKEN": secret,
            },
            timeout_seconds=1.0,
        )
        is None
    )

    # Empty/whitespace query makes no network call
    assert encode_remote_query("   ", eidos_dir) is None
    # Unconfigured remote returns None cleanly with no warnings
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="eidos.core.index.semantic.remote"):
        assert encode_remote_query("billing", eidos_dir, env={}) is None
    assert caplog.records == []


def test_remote_embed_docs_false_preserves_local_onnx_and_inline_refresh_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify remote_embed_docs=False keeps local ONNX sync unchanged and skips remote doc pushes."""
    repo_root, eidos_dir = _scaffold_test_repo(tmp_path)
    monkeypatch.setattr(importlib.util, "find_spec", lambda _name: None)

    with _fake_embed_server(_ok_embed_handler) as (base_url, recorded):
        monkeypatch.setenv("EIDOS_SEMANTIC_REMOTE_EMBED_URL", f"{base_url}/v1/embed")
        monkeypatch.setenv("EIDOS_SEMANTIC_REMOTE_EMBED_DOCS", "false")
        monkeypatch.delenv("EIDOS_INDEX_REMOTE_TOKEN", raising=False)

        idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo_root, eidos_dir=eidos_dir)
        try:
            idx.sync(force=True)
            conn = idx._get_connection()

            # With remote_embed_docs=False and no local ONNX, sync_spec_embeddings still raises RuntimeError
            with pytest.raises(RuntimeError, match="Harrier ONNX runtime or model artifacts are not available"):
                sync_spec_embeddings(conn, eidos_dir, force=False)
            assert recorded == []

            # Populate spec_embeddings (simulating a pulled snapshot) and mark 1 entity stale
            unit_blob = pack_embedding_f32([1.0] + [0.0] * (HARRIER_EMBEDDING_DIM - 1))
            sync_spec_embeddings(conn, eidos_dir, force=True, encode_fn=lambda texts: [unit_blob for _ in texts])
            semantic_model._CUSTOM_ENCODE_FNS.pop(str(eidos_dir.resolve()), None)
            conn.execute("UPDATE spec_embeddings SET content_sha256 = 'stale' WHERE entity_id = 'CMP-HERMETIC-VAULT';")
            conn.commit()

            # Inline query refresh must NOT call remote doc embedding when remote_embed_docs=False
            assert _refresh_stale_embeddings_for_query(conn, eidos_dir) == 0
            assert recorded == []

            # Status reports 'stale' (not 'not_installed') because pulled embeddings + remote query endpoint exist
            st = get_semantic_index_status(conn, eidos_dir)
            assert st["remote_embed_configured"] is True
            assert st["remote_embed_docs"] is False
            assert st["state"] == "stale"

            # Enabling remote_embed_docs=True lets bounded inline refresh re-embed the single stale spec remotely
            monkeypatch.setenv("EIDOS_SEMANTIC_REMOTE_EMBED_DOCS", "true")
            assert _refresh_stale_embeddings_for_query(conn, eidos_dir) == 1
            assert len(recorded) == 1
            assert recorded[0].json_body["is_query"] is False
        finally:
            idx.close()


def test_local_engine_takes_precedence_over_remote_query_and_cli_remote_sync(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify local ONNX engine takes priority over remote query fallback, and CLI `eidos index semantic sync --json` works remotely."""
    _repo_root, eidos_dir = _scaffold_test_repo(tmp_path)
    local_blob = pack_embedding_f32([0.0, 1.0] + [0.0] * (HARRIER_EMBEDDING_DIM - 2))

    class _FakeLocalEngine(semantic_model.SemanticEmbeddingEngine):
        def __init__(self) -> None:
            super().__init__(model_dir=tmp_path)

        def encode_texts(self, texts: Sequence[str], is_query: bool = False) -> list[bytes]:
            assert is_query is True
            return [local_blob for _ in texts]

    with _fake_embed_server(_ok_embed_handler) as (base_url, recorded):
        monkeypatch.setenv("EIDOS_SEMANTIC_REMOTE_EMBED_URL", f"{base_url}/v1/embed")
        monkeypatch.setenv("EIDOS_SEMANTIC_REMOTE_EMBED_DOCS", "true")
        monkeypatch.delenv("EIDOS_INDEX_REMOTE_TOKEN", raising=False)

        # When local engine is available, encode_semantic_query uses local engine and makes 0 remote calls
        got = semantic_model.encode_semantic_query(
            "airgapped vault",
            eidos_dir,
            _get_engine_fn=lambda _d: _FakeLocalEngine(),
        )
        assert got == local_blob
        assert recorded == []

        # CLI `eidos index semantic sync --json` works end-to-end without ONNX installed
        monkeypatch.setattr(importlib.util, "find_spec", lambda _name: None)
        from eidos.cli.main import app

        runner = CliRunner()
        res_sync = runner.invoke(app, ["index", "sync", "--no-semantic", "--json", "--path", str(eidos_dir)])
        assert res_sync.exit_code == 0, res_sync.output

        res_sem = runner.invoke(app, ["index", "semantic", "sync", "--json", "--path", str(eidos_dir)])
        assert res_sem.exit_code == 0, res_sem.output
        payload = orjson.loads(res_sem.output)
        assert payload["model_id"] == HARRIER_MODEL_ID
        assert payload["encoded_entities"] >= 3
        assert len(recorded) == 1
        assert recorded[0].headers.get("authorization") is None
        assert recorded[0].json_body["is_query"] is False


def test_long_spec_truncation_redirects_non_200_and_remote_hook_fail_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify >16_384-char spec sync preserves content_sha256 reuse, all 3xx redirects are blocked,
    non-200 2xx responses are rejected, and _remote_encode_fn hook fails open cleanly."""
    repo_root, eidos_dir = _scaffold_test_repo(tmp_path)
    huge_cmp = create_spec(eidos_dir, "component", "CMP-HUGE-SPEC", title="Huge Specification")
    huge_cmp.write_text(
        huge_cmp.read_text(encoding="utf-8") + "\n" + ("detailed architecture prose " * 900) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(importlib.util, "find_spec", lambda _name: None)

    # 1. >16_384-char spec is truncated on the wire to <=16_384 chars yet reused cleanly on second sync
    with _fake_embed_server(_ok_embed_handler) as (base_url, recorded):
        monkeypatch.setenv("EIDOS_SEMANTIC_REMOTE_EMBED_URL", f"{base_url}/v1/embed")
        monkeypatch.setenv("EIDOS_SEMANTIC_REMOTE_EMBED_DOCS", "true")
        monkeypatch.delenv("EIDOS_INDEX_REMOTE_TOKEN", raising=False)

        idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo_root, eidos_dir=eidos_dir)
        try:
            idx.sync(force=True)
            conn = idx._get_connection()
            res1 = sync_spec_embeddings(conn, eidos_dir, force=False)
            assert res1["encoded_entities"] >= 4
            sent_texts = [t for req in recorded for t in req.json_body["texts"]]
            assert any(len(t) == REMOTE_EMBED_MAX_TEXT_CHARS for t in sent_texts)
            assert all(len(t) <= REMOTE_EMBED_MAX_TEXT_CHARS for t in sent_texts)

            calls_before = len(recorded)
            res2 = sync_spec_embeddings(conn, eidos_dir, force=False)
            assert res2["encoded_entities"] == 0
            assert res2["reused_entities"] == res1["encoded_entities"]
            assert len(recorded) == calls_before
        finally:
            idx.close()

    # 2. All 3xx redirect codes blocked without forwarding Authorization
    secret = "eidos_rk_no_redirect_leak"
    for code in (301, 302, 303, 307, 308):
        target_hits: list[_RecordedRequest] = []

        def _redir(
            req: _RecordedRequest,
            c: int = code,
            hits: list[_RecordedRequest] = target_hits,
        ) -> tuple[int, dict[str, str], bytes]:
            if req.path == "/v1/embed":
                return c, {"Location": "/stolen"}, b""
            hits.append(req)
            return 200, {"Content-Type": "application/json"}, b"{}"

        with _fake_embed_server(_redir) as (base_url, _):
            cfg = RemoteEmbedConfig(endpoint_url=f"{base_url}/v1/embed", token=secret)
            with pytest.raises(RemoteEmbedError) as exc_info:
                encode_remote_texts(["hello"], config=cfg, is_query=True)
            assert exc_info.value.status_code == code
            assert secret not in str(exc_info.value)
            assert target_hits == []

    # 3. Unexpected 201 / 204 status rejected
    with _fake_embed_server(lambda _req: (204, {}, b"")) as (base_url, _):
        cfg = RemoteEmbedConfig(endpoint_url=f"{base_url}/v1/embed")
        with pytest.raises(RemoteEmbedError, match="unexpected HTTP 204"):
            encode_remote_texts(["hello"], config=cfg, is_query=True)

    # 4. _remote_encode_fn hook in encode_semantic_query (success and fail-open exception)
    sentinel = pack_embedding_f32([0.0, 0.0, 1.0] + [0.0] * (HARRIER_EMBEDDING_DIM - 3))
    assert (
        semantic_model.encode_semantic_query(
            "test query",
            eidos_dir,
            _get_engine_fn=lambda _d: None,
            _remote_encode_fn=lambda _q, _d: sentinel,
        )
        == sentinel
    )
    assert (
        semantic_model.encode_semantic_query(
            "test query",
            eidos_dir,
            _get_engine_fn=lambda _d: None,
            _remote_encode_fn=lambda _q, _d: (_ for _ in ()).throw(RuntimeError("boom")),
        )
        is None
    )

    # 5. remote_embed_docs=true without URL fails with helpful error message when local ONNX is absent
    monkeypatch.delenv("EIDOS_SEMANTIC_REMOTE_EMBED_URL", raising=False)
    monkeypatch.delenv("EIDOS_INDEX_REMOTE_URL", raising=False)
    monkeypatch.setenv("EIDOS_SEMANTIC_REMOTE_EMBED_DOCS", "true")
    idx2 = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo_root, eidos_dir=eidos_dir)
    try:
        with pytest.raises(RuntimeError, match="EIDOS_SEMANTIC_REMOTE_EMBED_URL"):
            sync_spec_embeddings(idx2._get_connection(), eidos_dir, force=False)
    finally:
        idx2.close()
