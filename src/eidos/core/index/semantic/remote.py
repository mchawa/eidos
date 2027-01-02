"""Remote HTTP semantic embedding client implementing ``POST /v1/embed`` (CMP-SEMANTIC-EMBEDDING-ENGINE).

Zero-extra-dependency client (Python stdlib ``urllib`` + ``orjson``) enabling:
- Remote document embedding during ``eidos index semantic sync`` (``remote_embed_docs=True``)
  without local ONNX weights or ``onnxruntime``/``tokenizers`` installed.
- Fail-open remote query embedding fallback inside ``encode_semantic_query`` when local ONNX
  runtime or model artifacts are unavailable.

Strictly enforces the external ``eidos-factory`` wire contracts (external ``CTR-API-INDEX`` / ``CTR-SVC-EMBED``):
- 1..16 texts per request, each capped to ``<= 16_384`` characters, dynamically split so each
  serialized JSON body stays strictly ``<= 256 KiB`` (262,144 bytes).
- Strict HTTP(S) URL validation (no embedded credentials, no whitespace/control chars, no query/fragment).
- Disabled HTTP redirects so ``Authorization: Bearer <token>`` is never forwarded across redirects.
- Complete Bearer token redaction across all exceptions and logs.
- Strict response validation (HTTP 200, JSON object, ``embedding_dim == 1024``, exact vector count,
  valid base64, exact ``1024 * 4`` byte length, finite little-endian float32 values).
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import http.client
import logging
import math
import os
import re
import struct
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

import orjson

_logger = logging.getLogger(__name__)

REMOTE_EMBED_ENDPOINT_PATH = "/v1/embed"
REMOTE_EMBED_MAX_BATCH_SIZE = 16
REMOTE_EMBED_MAX_TEXT_CHARS = 16_384
REMOTE_EMBED_MAX_BODY_BYTES = 256 * 1024  # 262,144 bytes (256 KiB)
REMOTE_EMBED_MAX_RESPONSE_BYTES = 4 * 1024 * 1024  # 4 MiB safety cap
REMOTE_EMBEDDING_DIM = 1024

DEFAULT_REMOTE_TOKEN_ENV = "EIDOS_INDEX_REMOTE_TOKEN"
DEFAULT_REMOTE_EMBED_TIMEOUT_SECONDS = 30.0
DEFAULT_REMOTE_EMBED_QUERY_TIMEOUT_SECONDS = 10.0

ENV_REMOTE_EMBED_URL = "EIDOS_SEMANTIC_REMOTE_EMBED_URL"
ENV_REMOTE_EMBED_DOCS = "EIDOS_SEMANTIC_REMOTE_EMBED_DOCS"
ENV_INDEX_REMOTE_URL = "EIDOS_INDEX_REMOTE_URL"

_BOOL_TRUE = frozenset({"1", "true", "yes", "on"})
_BOOL_FALSE = frozenset({"0", "false", "no", "off"})
_BEARER_PATTERN = re.compile(r"(?i)\bBearer\s+\S+")
_ERROR_BODY_SNIPPET_BYTES = 4096

_T = TypeVar("_T")


class RemoteEmbedError(RuntimeError):
    """Raised when a remote ``POST /v1/embed`` request fails validation, transport, or response checks."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retry_after: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after


@dataclass(frozen=True)
class RemoteEmbedConfig:
    """Resolved remote embedding endpoint configuration (token excluded from ``repr``)."""

    endpoint_url: str | None = None
    remote_embed_docs: bool = False
    token_env: str = DEFAULT_REMOTE_TOKEN_ENV
    token: str | None = field(default=None, repr=False)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Disable all HTTP redirects for ``POST /v1/embed`` so ``Authorization`` is never forwarded."""

    def _reject_redirect(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
    ) -> Any:
        raise urllib.error.HTTPError(
            req.full_url,
            code,
            f"Redirects are disabled for remote embedding requests (HTTP {code})",
            headers,
            fp,
        )

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> Any:
        return self._reject_redirect(req, fp, code, msg, headers)

    def http_error_302(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
    ) -> Any:
        return self._reject_redirect(req, fp, code, msg, headers)

    http_error_301 = http_error_302
    http_error_303 = http_error_302
    http_error_307 = http_error_302
    http_error_308 = http_error_302


def redact_token(message: str, token: str | None = None) -> str:
    """Scrub any Bearer authorization value or explicit token string from error/log text."""
    text = _BEARER_PATTERN.sub("Bearer [REDACTED]", str(message or ""))
    if token:
        candidates = {token, token.strip()}
        quoted = urllib.parse.quote(token, safe="")
        if quoted:
            candidates.add(quoted)
        for secret in sorted((s for s in candidates if s), key=len, reverse=True):
            text = text.replace(secret, "[REDACTED]")
    return text


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or 0x7F <= ord(ch) <= 0x9F for ch in value)


def _parse_bool_flag(raw: str, *, label: str) -> bool:
    low = raw.strip().lower()
    if low in _BOOL_TRUE:
        return True
    if low in _BOOL_FALSE:
        return False
    raise ValueError(
        f"Invalid boolean value '{raw}' for {label} (expected one of: 1, true, yes, on, 0, false, no, off)."
    )


def validate_remote_embed_url(raw_url: str) -> str:
    """Validate an HTTP(S) remote embedding URL and normalize it to end with ``/v1/embed``.

    Rejects non-HTTP(S) schemes, missing host, invalid/empty port, embedded credentials,
    control characters, whitespace, query strings, fragments, path params, and backslashes.
    """
    if not isinstance(raw_url, str) or not raw_url:
        raise ValueError("Remote embedding URL must be a non-empty http:// or https:// URL.")
    if _has_control_chars(raw_url):
        raise ValueError("Remote embedding URL must not contain control characters or newlines.")
    if any(ch.isspace() for ch in raw_url):
        raise ValueError("Remote embedding URL must not contain whitespace.")
    if any(ch in raw_url for ch in ("?", "#", ";", "\\")):
        raise ValueError(
            "Remote embedding URL must be a clean endpoint/base URL without query string, fragment, or backslashes."
        )
    try:
        parsed = urllib.parse.urlparse(raw_url)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"Malformed remote embedding URL: {exc}") from exc

    scheme = (parsed.scheme or "").lower()
    netloc = parsed.netloc or ""
    if "@" in netloc or parsed.username is not None or parsed.password is not None:
        raise ValueError("Remote embedding URL must not embed credentials.")
    if netloc.endswith(":"):
        raise ValueError("Remote embedding URL has an empty port specifier.")
    if scheme not in ("http", "https") or not hostname:
        raise ValueError("Remote embedding URL must use an 'https://' or 'http://' scheme with a valid host.")
    if port is not None and not (1 <= port <= 65535):
        raise ValueError(f"Remote embedding URL has an invalid port: {port}.")

    path = (parsed.path or "").rstrip("/")
    if not path.endswith(REMOTE_EMBED_ENDPOINT_PATH):
        path = f"{path}{REMOTE_EMBED_ENDPOINT_PATH}"
    return urllib.parse.urlunparse((scheme, netloc, path, "", "", ""))


def _validate_token_value(raw_token: str | None, *, token_env: str) -> str | None:
    """Validate an optional Bearer token from the environment without echoing its value."""
    if raw_token is None:
        return None
    if _has_control_chars(raw_token):
        raise RemoteEmbedError(
            f"Remote embedding token in environment variable '{token_env}' contains invalid control characters."
        )
    cleaned = raw_token.strip()
    if not cleaned:
        return None
    if not all(0x21 <= ord(ch) <= 0x7E for ch in cleaned):
        raise RemoteEmbedError(
            f"Remote embedding token in environment variable '{token_env}' "
            "must contain only printable ASCII characters without whitespace."
        )
    return cleaned


def resolve_remote_embed_config(
    eidos_dir: Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
    strict: bool = False,
) -> RemoteEmbedConfig:
    """Resolve remote embedding endpoint, doc-sync flag, and Bearer token from env vars and ``eidos/eidos.yaml``.

    Precedence:
    - URL: ``EIDOS_SEMANTIC_REMOTE_EMBED_URL`` > ``context.semantic.remote_embed_url``
      > ``EIDOS_INDEX_REMOTE_URL`` > ``context.index.remote_url`` (appending ``/v1/embed`` when absent).
    - Doc sync flag: ``EIDOS_SEMANTIC_REMOTE_EMBED_DOCS`` > ``context.semantic.remote_embed_docs`` (default ``False``).
    - Token: when ``EIDOS_SEMANTIC_REMOTE_EMBED_URL`` and ``EIDOS_INDEX_REMOTE_TOKEN`` are both set
      (the ``worker-indexer`` env override), ``EIDOS_INDEX_REMOTE_TOKEN`` takes precedence over
      ``context.index.token_env``; otherwise ``env.get(token_env)`` uses ``context.index.token_env``
      (default ``"EIDOS_INDEX_REMOTE_TOKEN"``).
    """
    eff_env = os.environ if env is None else env

    cfg_sem_url: str | None = None
    cfg_sem_docs = False
    cfg_idx_url: str | None = None
    cfg_token_env = DEFAULT_REMOTE_TOKEN_ENV
    cfg_errors: list[str] = []

    if eidos_dir is not None:
        try:
            from eidos.core.workspace.config import load_repo_config_with_errors

            cfg, cfg_errors = load_repo_config_with_errors(eidos_dir=Path(eidos_dir).resolve(), env={})
            if not cfg_errors:
                sem_cfg = cfg.context.semantic
                if isinstance(sem_cfg.remote_embed_url, str) and sem_cfg.remote_embed_url.strip():
                    cfg_sem_url = sem_cfg.remote_embed_url
                cfg_sem_docs = bool(sem_cfg.remote_embed_docs)
                idx_cfg = cfg.context.index
                if isinstance(idx_cfg.remote_url, str) and idx_cfg.remote_url.strip():
                    cfg_idx_url = idx_cfg.remote_url
                if isinstance(idx_cfg.token_env, str) and idx_cfg.token_env.strip():
                    cfg_token_env = idx_cfg.token_env.strip()
        except (OSError, ValueError) as exc:
            if strict:
                raise ValueError(f"Unable to load repository configuration for '{eidos_dir}': {exc}") from exc
            _logger.debug("Unable to load repo config for remote semantic embeddings (%s): %s", eidos_dir, exc)

    if cfg_errors:
        if strict:
            raise ValueError(f"Invalid repository configuration in '{eidos_dir}': {'; '.join(cfg_errors)}")
        _logger.warning(
            "Ignoring invalid repository configuration in '%s' for remote semantic embeddings: %s",
            eidos_dir,
            "; ".join(cfg_errors),
        )

    # Resolve remote_embed_docs (env overrides YAML)
    remote_embed_docs = cfg_sem_docs
    raw_env_docs = eff_env.get(ENV_REMOTE_EMBED_DOCS)
    if raw_env_docs is not None and raw_env_docs.strip():
        try:
            remote_embed_docs = _parse_bool_flag(raw_env_docs, label=ENV_REMOTE_EMBED_DOCS)
        except ValueError as exc:
            if strict:
                raise
            _logger.warning("Ignoring invalid %s setting: %s", ENV_REMOTE_EMBED_DOCS, exc)
            remote_embed_docs = False

    # Resolve raw endpoint/base URL candidate by strict precedence.
    # Strip outer ASCII spaces AFTER checking for control characters so trailing \r/\n/C1 fail closed
    # while matching eidos.yaml / config.py / remote_pull outer-space normalization.
    def _pick_non_blank(val: str | None) -> str | None:
        if val is None or not val.strip(" \t"):
            return None
        if _has_control_chars(val):
            return val
        return val.strip(" ")

    env_embed_url = _pick_non_blank(eff_env.get(ENV_REMOTE_EMBED_URL))
    raw_url_candidate = (
        env_embed_url
        or _pick_non_blank(cfg_sem_url)
        or _pick_non_blank(eff_env.get(ENV_INDEX_REMOTE_URL))
        or _pick_non_blank(cfg_idx_url)
    )

    effective_token_env = cfg_token_env
    if env_embed_url is not None and _pick_non_blank(eff_env.get(DEFAULT_REMOTE_TOKEN_ENV)) is not None:
        effective_token_env = DEFAULT_REMOTE_TOKEN_ENV

    endpoint_url: str | None = None
    if raw_url_candidate is not None:
        try:
            endpoint_url = validate_remote_embed_url(raw_url_candidate)
        except ValueError as exc:
            if strict:
                raise
            _logger.warning("Disabling remote semantic embedding due to invalid endpoint URL: %s", exc)
            return RemoteEmbedConfig(
                endpoint_url=None,
                remote_embed_docs=False,
                token_env=effective_token_env,
                token=None,
            )

    token: str | None = None
    if endpoint_url is not None:
        raw_token = eff_env.get(effective_token_env)
        try:
            token = _validate_token_value(raw_token, token_env=effective_token_env)
        except RemoteEmbedError as exc:
            if strict and remote_embed_docs:
                raise
            if strict:
                # Non-doc sync should not fail on an unused malformed token when falling back to local ONNX.
                _logger.debug("Ignoring malformed unused remote token in '%s': %s", effective_token_env, exc)
                token = None
            else:
                _logger.warning("Disabling remote semantic query embedding: %s", exc)
                return RemoteEmbedConfig(
                    endpoint_url=None,
                    remote_embed_docs=False,
                    token_env=effective_token_env,
                    token=None,
                )

    return RemoteEmbedConfig(
        endpoint_url=endpoint_url,
        remote_embed_docs=remote_embed_docs,
        token_env=effective_token_env,
        token=token,
    )


def _truncate_text_to_body_limit(
    text: str,
    *,
    base_overhead: int,
    max_body_bytes: int,
) -> str:
    """Truncate a single text via binary search so ``{"texts":[text],"is_query":...}`` fits ``max_body_bytes``."""
    budget = max_body_bytes - base_overhead
    if budget < 2:
        raise ValueError(f"max_body_bytes ({max_body_bytes}) is too small for a valid JSON embed request.")
    if len(orjson.dumps(text)) <= budget:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if len(orjson.dumps(text[:mid])) <= budget:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo]


def _pack_remote_batches(
    items: Sequence[_T],
    *,
    text_getter: Any,
    is_query: bool = False,
    max_batch_size: int = REMOTE_EMBED_MAX_BATCH_SIZE,
    max_text_chars: int = REMOTE_EMBED_MAX_TEXT_CHARS,
    max_body_bytes: int = REMOTE_EMBED_MAX_BODY_BYTES,
) -> list[list[tuple[_T, str]]]:
    """Pack ``items`` into wire-safe batches obeying max count (1..16), char cap (<=16384), and body cap (<=256 KiB)."""
    if not items:
        return []
    eff_max_batch = min(max(1, int(max_batch_size)), REMOTE_EMBED_MAX_BATCH_SIZE)
    eff_max_chars = min(max(1, int(max_text_chars)), REMOTE_EMBED_MAX_TEXT_CHARS)
    eff_max_body = min(int(max_body_bytes), REMOTE_EMBED_MAX_BODY_BYTES)
    base_overhead = len(orjson.dumps({"texts": [], "is_query": bool(is_query)}))
    if eff_max_body < base_overhead + 2:
        raise ValueError(f"max_body_bytes ({max_body_bytes}) is too small for a valid JSON embed request.")

    batches: list[list[tuple[_T, str]]] = []
    current_batch: list[tuple[_T, str]] = []
    current_bytes = base_overhead

    for item in items:
        raw_text = str(text_getter(item))
        capped = raw_text[:eff_max_chars]
        capped = _truncate_text_to_body_limit(capped, base_overhead=base_overhead, max_body_bytes=eff_max_body)
        item_bytes = len(orjson.dumps(capped))
        added_bytes = item_bytes if not current_batch else (1 + item_bytes)

        if current_batch and (len(current_batch) + 1 > eff_max_batch or current_bytes + added_bytes > eff_max_body):
            batches.append(current_batch)
            current_batch = [(item, capped)]
            current_bytes = base_overhead + item_bytes
        else:
            current_batch.append((item, capped))
            current_bytes = (base_overhead + item_bytes) if len(current_batch) == 1 else (current_bytes + added_bytes)

    if current_batch:
        batches.append(current_batch)
    return batches


def plan_remote_embed_batches(
    texts: Sequence[str],
    *,
    is_query: bool = False,
    max_batch_size: int = REMOTE_EMBED_MAX_BATCH_SIZE,
    max_text_chars: int = REMOTE_EMBED_MAX_TEXT_CHARS,
    max_body_bytes: int = REMOTE_EMBED_MAX_BODY_BYTES,
) -> list[list[str]]:
    """Split and cap ``texts`` into batches conforming strictly to ``POST /v1/embed`` limits."""
    packed = _pack_remote_batches(
        texts,
        text_getter=lambda t: t,
        is_query=is_query,
        max_batch_size=max_batch_size,
        max_text_chars=max_text_chars,
        max_body_bytes=max_body_bytes,
    )
    return [[capped for _, capped in batch] for batch in packed]


def plan_remote_embed_record_batches(
    records: Sequence[dict[str, str]],
    *,
    max_batch_size: int = REMOTE_EMBED_MAX_BATCH_SIZE,
    max_text_chars: int = REMOTE_EMBED_MAX_TEXT_CHARS,
    max_body_bytes: int = REMOTE_EMBED_MAX_BODY_BYTES,
) -> list[list[dict[str, str]]]:
    """Split spec sync record dicts into wire-safe remote batches preserving record metadata."""
    packed = _pack_remote_batches(
        records,
        text_getter=lambda rec: rec.get("doc_text", ""),
        is_query=False,
        max_batch_size=max_batch_size,
        max_text_chars=max_text_chars,
        max_body_bytes=max_body_bytes,
    )
    return [[rec for rec, _ in batch] for batch in packed]


def _open_remote_embed_request(req: urllib.request.Request, *, timeout: float) -> Any:
    """Execute a ``POST /v1/embed`` request with HTTP redirects strictly disabled."""
    opener = urllib.request.build_opener(_NoRedirectHandler())
    return opener.open(req, timeout=timeout)


def _extract_http_error_detail(exc: urllib.error.HTTPError, *, token: str | None) -> str:
    raw_snippet = b""
    with contextlib.suppress(OSError, http.client.HTTPException):
        raw_snippet = exc.read(_ERROR_BODY_SNIPPET_BYTES)
    detail = ""
    if raw_snippet:
        with contextlib.suppress(UnicodeDecodeError, ValueError):
            parsed = orjson.loads(raw_snippet)
            if isinstance(parsed, dict):
                for key in ("error", "detail", "message"):
                    val = parsed.get(key)
                    if isinstance(val, str) and val.strip():
                        detail = val.strip()
                        break
        if not detail:
            detail = raw_snippet.decode("utf-8", errors="replace").strip()
    if not detail:
        detail = str(getattr(exc, "reason", "") or f"HTTP {exc.code}").strip()
    return redact_token(detail, token)[:300]


def _decode_and_validate_embed_response(
    raw_body: bytes,
    *,
    expected_count: int,
    expected_dim: int,
) -> list[bytes]:
    """Parse and validate a ``POST /v1/embed`` 200 OK JSON body into L2-normalized float32 BLOBs."""
    try:
        parsed = orjson.loads(raw_body)
    except (UnicodeDecodeError, ValueError) as exc:
        raise RemoteEmbedError("Remote embedding response is not valid JSON.") from exc

    if not isinstance(parsed, dict):
        raise RemoteEmbedError("Remote embedding response must be a JSON object.")

    resp_model_id = parsed.get("model_id")
    if not isinstance(resp_model_id, str) or not resp_model_id.strip():
        raise RemoteEmbedError("Remote embedding response is missing a valid 'model_id'.")

    resp_dim = parsed.get("embedding_dim")
    if not isinstance(resp_dim, int) or isinstance(resp_dim, bool) or resp_dim != expected_dim:
        raise RemoteEmbedError(
            f"Remote embedding response dimension mismatch: expected {expected_dim}, got {resp_dim!r}."
        )

    raw_b64_list = parsed.get("embeddings_b64")
    if not isinstance(raw_b64_list, list) or len(raw_b64_list) != expected_count:
        got_desc = len(raw_b64_list) if isinstance(raw_b64_list, list) else type(raw_b64_list).__name__
        raise RemoteEmbedError(
            f"Remote embedding response vector count mismatch: expected {expected_count}, got {got_desc}."
        )

    expected_bytes = expected_dim * 4
    struct_fmt = f"<{expected_dim}f"
    blobs: list[bytes] = []
    for idx, item in enumerate(raw_b64_list):
        if not isinstance(item, str) or not item:
            raise RemoteEmbedError(f"Remote embedding vector at index {idx} must be a non-empty base64 string.")
        try:
            blob = base64.b64decode(item, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise RemoteEmbedError(f"Remote embedding vector at index {idx} is invalid base64.") from exc
        if len(blob) != expected_bytes:
            raise RemoteEmbedError(
                f"Remote embedding vector at index {idx} has invalid byte length {len(blob)} "
                f"(expected {expected_bytes} bytes)."
            )
        vals = struct.unpack(struct_fmt, blob)
        if not all(math.isfinite(v) for v in vals):
            raise RemoteEmbedError(f"Remote embedding vector at index {idx} contains non-finite float32 values.")
        norm_sq = math.fsum(v * v for v in vals)
        if not math.isfinite(norm_sq):
            raise RemoteEmbedError(f"Remote embedding vector at index {idx} norm is non-finite.")
        if norm_sq > 1e-24 and abs(norm_sq - 1.0) > 1e-5:
            inv_norm = 1.0 / math.sqrt(norm_sq)
            blob = struct.pack(struct_fmt, *(v * inv_norm for v in vals))
        blobs.append(blob)
    return blobs


def _post_embed_batch(
    batch: Sequence[str],
    *,
    endpoint_url: str,
    token: str | None,
    is_query: bool,
    expected_dim: int,
    timeout_seconds: float,
    max_body_bytes: int,
) -> list[bytes]:
    """Send a single validated ``POST /v1/embed`` batch and return L2-normalized float32 BLOBs."""
    payload = orjson.dumps({"texts": list(batch), "is_query": bool(is_query)})
    if len(payload) > max_body_bytes:
        raise RemoteEmbedError(
            f"Serialized remote embedding batch ({len(payload)} bytes) exceeds {max_body_bytes}-byte limit."
        )

    headers: dict[str, str] = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Accept-Encoding": "identity",
        "User-Agent": "eidos-ai/remote-embed",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(endpoint_url, data=payload, headers=headers, method="POST")
    try:
        with _open_remote_embed_request(req, timeout=timeout_seconds) as resp:
            status = getattr(resp, "status", None)
            if status is None:
                status = getattr(resp, "code", 200)
            if int(status) != 200:
                raise RemoteEmbedError(
                    f"Remote embedding endpoint returned unexpected HTTP {status}.",
                    status_code=int(status),
                )
            raw_body = resp.read(REMOTE_EMBED_MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        try:
            code = int(exc.code)
            retry_after = exc.headers.get("Retry-After") if exc.headers is not None else None
            detail = _extract_http_error_detail(exc, token=token)
        finally:
            with contextlib.suppress(OSError, http.client.HTTPException):
                exc.close()
        raise RemoteEmbedError(
            f"Remote embedding request failed with HTTP {code}: {detail}",
            status_code=code,
            retry_after=retry_after,
        ) from None
    except RemoteEmbedError:
        raise
    except (urllib.error.URLError, TimeoutError, http.client.HTTPException, OSError) as exc:
        redacted = redact_token(str(exc), token)
        raise RemoteEmbedError(f"Remote embedding request failed: {redacted}") from None

    if len(raw_body) > REMOTE_EMBED_MAX_RESPONSE_BYTES:
        raise RemoteEmbedError(
            f"Remote embedding response exceeded maximum size of {REMOTE_EMBED_MAX_RESPONSE_BYTES} bytes."
        )
    return _decode_and_validate_embed_response(raw_body, expected_count=len(batch), expected_dim=expected_dim)


def encode_remote_texts(
    texts: Sequence[str],
    *,
    config: RemoteEmbedConfig,
    is_query: bool = False,
    expected_dim: int = REMOTE_EMBEDDING_DIM,
    timeout_seconds: float = DEFAULT_REMOTE_EMBED_TIMEOUT_SECONDS,
    max_batch_size: int = REMOTE_EMBED_MAX_BATCH_SIZE,
    max_text_chars: int = REMOTE_EMBED_MAX_TEXT_CHARS,
    max_body_bytes: int = REMOTE_EMBED_MAX_BODY_BYTES,
) -> list[bytes]:
    """Encode ``texts`` via remote ``POST /v1/embed`` with dynamic batching, capping, and strict validation."""
    if not texts:
        return []
    if not config.endpoint_url:
        raise RemoteEmbedError("Remote embedding endpoint URL is not configured.")
    endpoint_url = validate_remote_embed_url(config.endpoint_url)
    token = _validate_token_value(config.token, token_env=config.token_env)
    eff_timeout = max(0.1, float(timeout_seconds))
    eff_max_body = min(int(max_body_bytes), REMOTE_EMBED_MAX_BODY_BYTES)

    batches = plan_remote_embed_batches(
        texts,
        is_query=is_query,
        max_batch_size=max_batch_size,
        max_text_chars=max_text_chars,
        max_body_bytes=eff_max_body,
    )
    results: list[bytes] = []
    for batch in batches:
        results.extend(
            _post_embed_batch(
                batch,
                endpoint_url=endpoint_url,
                token=token,
                is_query=is_query,
                expected_dim=expected_dim,
                timeout_seconds=eff_timeout,
                max_body_bytes=eff_max_body,
            )
        )
    return results


def encode_remote_query(
    text: str,
    eidos_dir: Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
    expected_dim: int = REMOTE_EMBEDDING_DIM,
    timeout_seconds: float = DEFAULT_REMOTE_EMBED_QUERY_TIMEOUT_SECONDS,
) -> bytes | None:
    """Encode a single search query via remote ``POST /v1/embed`` (``is_query=True``), failing open to ``None``."""
    if not text or not text.strip():
        return None
    config = resolve_remote_embed_config(eidos_dir=eidos_dir, env=env, strict=False)
    if config.endpoint_url is None:
        return None
    try:
        blobs = encode_remote_texts(
            [text],
            config=config,
            is_query=True,
            expected_dim=expected_dim,
            timeout_seconds=timeout_seconds,
        )
        return blobs[0] if blobs else None
    except Exception as exc:
        _logger.warning(
            "Remote semantic query embedding failed; falling back to BM25: %s",
            redact_token(str(exc), config.token),
        )
        return None
