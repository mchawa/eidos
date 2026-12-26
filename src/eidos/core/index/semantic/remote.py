"""Optional remote Harrier ONNX HTTP embedding client (CMP-SEMANTIC-EMBEDDING-ENGINE).

Acyclic leaf module using Python stdlib ``urllib.request`` only (zero extra runtime
dependencies, zero imports from ``semantic/model.py``) to encode queries or bounded
document batches via a user-configured self-hosted ``POST /v1/embed`` endpoint,
returning ``None`` cleanly on HTTP errors, ``503`` responses, timeouts, redirects, or
malformed payloads so callers deterministically fall back to FTS5 BM25.
"""

from __future__ import annotations

import base64
import binascii
import http.client
import logging
import os
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import orjson

from eidos.core.index.remote import (
    RemoteIndexError,
    open_remote_http_url,
    resolve_remote_index_token,
)

_logger = logging.getLogger(__name__)
_MAX_EMBED_RESPONSE_BYTES = 16 * 1024 * 1024
DEFAULT_REMOTE_EMBEDDING_DIM = 1024


def _is_valid_embed_http_url(url: str) -> bool:
    """Validate an HTTP(S) URL with no credentials, query strings, fragments, or control chars."""
    cleaned = url.strip()
    if not cleaned or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        return False
    if "@" in cleaned or any(ch in cleaned for ch in ("?", "#", ";", "\\")):
        return False
    try:
        parsed = urllib.parse.urlparse(cleaned)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return False
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        return False
    if parsed.netloc.endswith(":"):
        return False
    if parsed.scheme.lower() not in ("http", "https") or not hostname:
        return False
    return port is None or (1 <= port <= 65535)


def resolve_remote_embed_settings(
    eidos_dir: Path | None,
    *,
    env: Mapping[str, str] | None = None,
) -> tuple[str | None, bool, str, bool]:
    """Return ``(embed_url, remote_embed_docs, token, explicit_embed_url)`` from config and env.

    When ``context.semantic.remote_embed_url`` is explicitly set, ``explicit_embed_url`` is True.
    Otherwise, if ``context.index.remote_url`` is configured, derives ``<remote_url>/v1/embed``
    with ``explicit_embed_url=False``. Auth tokens are strictly read from environment variables.
    Invalid or credential-bearing URLs are never returned.
    """
    source = os.environ if env is None else env
    token = resolve_remote_index_token(source)
    explicit_url: str | None = None
    index_url: str | None = None
    embed_docs = False
    loaded_ok = False

    if eidos_dir is not None:
        try:
            from eidos.core.workspace.config import load_repo_config_with_errors

            cfg, _errs = load_repo_config_with_errors(eidos_dir=Path(eidos_dir).resolve(), env=source)
            explicit_url = cfg.context.semantic.remote_embed_url
            embed_docs = bool(cfg.context.semantic.remote_embed_docs)
            index_url = cfg.context.index.remote_url
            loaded_ok = True
        except (OSError, ValueError) as exc:
            _logger.debug("Unable to load remote semantic config for %s: %s", eidos_dir, exc)

    if not loaded_ok:
        raw_emb = str(source.get("EIDOS_SEMANTIC_REMOTE_EMBED_URL") or "").strip()
        if raw_emb and _is_valid_embed_http_url(raw_emb):
            explicit_url = raw_emb
        raw_docs = str(source.get("EIDOS_SEMANTIC_REMOTE_EMBED_DOCS") or "").strip().lower()
        if raw_docs in {"1", "true", "yes", "on"}:
            embed_docs = True
        for key in ("EIDOS_INDEX_REMOTE_URL", "EIDOS_FACTORY_URL"):
            raw_idx = str(source.get(key) or "").strip()
            if raw_idx:
                if _is_valid_embed_http_url(raw_idx):
                    index_url = raw_idx
                break

    if explicit_url and _is_valid_embed_http_url(explicit_url):
        return explicit_url.strip().rstrip("/"), embed_docs, token, True
    if index_url and _is_valid_embed_http_url(index_url):
        return f"{index_url.strip().rstrip('/')}/v1/embed", embed_docs, token, False
    return None, embed_docs, token, False


def encode_texts_remote(
    texts: Sequence[str],
    *,
    embed_url: str,
    is_query: bool = False,
    token: str = "",
    timeout: float = 10.0,
    expected_dim: int = DEFAULT_REMOTE_EMBEDDING_DIM,
    urlopen_fn: Callable[..., Any] | None = None,
) -> list[bytes] | None:
    """POST ``texts`` to ``embed_url`` and decode base64 little-endian float32 vectors, failing open to ``None``."""
    if not texts:
        return []

    cleaned_url = embed_url.strip()
    if not _is_valid_embed_http_url(cleaned_url):
        _logger.warning("Ignoring invalid remote_embed_url; falling back to BM25.")
        return None

    safe_token = token.strip()
    if any(ch in safe_token for ch in ("\r", "\n", "\x00")):
        _logger.warning("Ignoring malformed remote embed auth token; falling back to BM25.")
        return None

    body = orjson.dumps({"texts": [str(t) for t in texts], "is_query": bool(is_query)})
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "eidos-ai/remote-embed",
    }
    if safe_token:
        headers["Authorization"] = f"Bearer {safe_token}"

    req = urllib.request.Request(cleaned_url, data=body, headers=headers, method="POST")
    try:
        with open_remote_http_url(req, timeout=timeout, urlopen_fn=urlopen_fn) as resp:
            raw = resp.read(_MAX_EMBED_RESPONSE_BYTES + 1)
    except (
        urllib.error.URLError,
        http.client.HTTPException,
        OSError,
        TimeoutError,
        ValueError,
        RemoteIndexError,
    ) as exc:
        _logger.debug("Remote embed request failed; falling back to BM25: %s", exc)
        return None

    if len(raw) > _MAX_EMBED_RESPONSE_BYTES:
        _logger.warning("Remote embed response exceeded size limit; falling back to BM25.")
        return None

    try:
        payload = orjson.loads(raw)
    except orjson.JSONDecodeError:
        _logger.warning("Remote embed response was not valid JSON; falling back to BM25.")
        return None

    if not isinstance(payload, dict):
        return None
    dim = payload.get("embedding_dim", expected_dim)
    if not isinstance(dim, int) or isinstance(dim, bool) or dim != expected_dim:
        _logger.warning("Remote embed dimension mismatch (got %r, expected %d); falling back.", dim, expected_dim)
        return None

    raw_items = payload.get("embeddings_b64")
    if not isinstance(raw_items, list) or len(raw_items) != len(texts):
        return None

    expected_bytes = expected_dim * 4
    blobs: list[bytes] = []
    for item in raw_items:
        if not isinstance(item, str):
            return None
        try:
            blob = base64.b64decode(item.encode("ascii"), validate=True)
        except (ValueError, binascii.Error):
            return None
        if len(blob) != expected_bytes:
            return None
        blobs.append(blob)
    return blobs


__all__ = [
    "DEFAULT_REMOTE_EMBEDDING_DIM",
    "encode_texts_remote",
    "resolve_remote_embed_settings",
]
