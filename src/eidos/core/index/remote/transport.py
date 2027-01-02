"""HTTP transport, manual redirect handling, and header parsing for remote snapshot pull (CMP-REMOTE-SNAPSHOT-PULL).

Implements the HTTP wire layer of the external ``eidos-factory`` ``api-index`` wire contract
(``CTR-API-INDEX``):
- Disables stdlib automatic redirect handling across 301/302/303/307/308 before ``urlparse`` runs.
- Manually validates presigned S3/RustFS redirect targets, stripping ``Authorization`` and ``If-None-Match``
  while preserving ``X-Eidos-*`` verification headers from the initial redirect response.
- Guarantees every opened HTTP response stream is closed on header/validation errors.
- Redacts Bearer tokens across network errors, response bodies, and ``Retry-After`` headers.
"""

from __future__ import annotations

import contextlib
import http.client
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from typing import Any

import orjson

from eidos.core.index.remote.config import (
    _HEX_SHA256_RE,
    _MAX_ERROR_BODY_BYTES,
    _MAX_REPOS_BODY_BYTES,
    _POSITIVE_INT_STR_RE,
    _READ_CHUNK_SIZE,
    _REDIRECT_STATUS_CODES,
    _SQLITE_MAGIC,
    _USER_AGENT,
    RemotePullError,
    RemotePullSettings,
    SnapshotIntegrityError,
    SnapshotMetadata,
    _redact_secret,
    _strip_url_query_and_fragment,
    validate_redirect_url,
)
from eidos.core.workspace.config import INDEX_ENCODINGS


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Disable urllib automatic redirect following so 3xx redirects are validated and stripped manually."""

    def http_error_302(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
    ) -> Any:
        # Return None directly so stdlib HTTPRedirectHandler never parses Location or touches fp
        # before our own validate_redirect_url runs; OpenerDirector delegates to HTTPDefaultErrorHandler.
        return None

    http_error_301 = http_error_302
    http_error_303 = http_error_302
    http_error_307 = http_error_302
    http_error_308 = http_error_302

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        return None


def _build_no_redirect_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_NoRedirectHandler())


def _header_get(headers: Mapping[str, str] | Any, name: str) -> str:
    if headers is None:
        return ""
    getter = getattr(headers, "get", None)
    if callable(getter):
        val = getter(name)
        if val is not None:
            return str(val).strip()
        val_lower = getter(name.lower())
        if val_lower is not None:
            return str(val_lower).strip()
    target = name.lower()
    if isinstance(headers, Mapping):
        for k, v in headers.items():
            if str(k).lower() == target and v is not None:
                return str(v).strip()
    return ""


def _parse_snapshot_headers(
    headers: Any,
    *,
    requested_encoding: str,
    require_download_fields: bool,
) -> SnapshotMetadata:
    """Parse and validate ``X-Eidos-*`` and ``ETag`` headers emitted on ``200``, ``302``, and ``304`` responses."""
    raw_repo_id = _header_get(headers, "X-Eidos-Repo-Id")
    repo_id: int | None = None
    if raw_repo_id:
        if _POSITIVE_INT_STR_RE.fullmatch(raw_repo_id):
            repo_id = int(raw_repo_id)
        elif require_download_fields:
            raise SnapshotIntegrityError(f"Invalid X-Eidos-Repo-Id header '{raw_repo_id}'.")

    branch = _header_get(headers, "X-Eidos-Branch")
    commit_sha = _header_get(headers, "X-Eidos-Commit-Sha").lower()
    uncompressed_sha256 = _header_get(headers, "X-Eidos-Snapshot-Sha256").lower()
    wire_sha256 = _header_get(headers, "X-Eidos-Snapshot-Wire-Sha256").lower()
    encoding = (_header_get(headers, "X-Eidos-Snapshot-Encoding") or requested_encoding).lower()
    raw_uncompressed_bytes = _header_get(headers, "X-Eidos-Snapshot-Uncompressed-Bytes")
    schema_version = _header_get(headers, "X-Eidos-Schema-Version")
    embedding_schema_version = _header_get(headers, "X-Eidos-Embedding-Schema-Version")
    has_embeddings = _header_get(headers, "X-Eidos-Has-Embeddings").lower() == "true"
    etag = _header_get(headers, "ETag") or (f'"{uncompressed_sha256}"' if uncompressed_sha256 else "")

    uncompressed_bytes = 0
    if raw_uncompressed_bytes:
        if not _POSITIVE_INT_STR_RE.fullmatch(raw_uncompressed_bytes):
            raise SnapshotIntegrityError(
                f"Invalid X-Eidos-Snapshot-Uncompressed-Bytes header '{raw_uncompressed_bytes}'."
            )
        uncompressed_bytes = int(raw_uncompressed_bytes)

    if require_download_fields:
        if not _HEX_SHA256_RE.fullmatch(uncompressed_sha256):
            raise SnapshotIntegrityError("Missing or invalid X-Eidos-Snapshot-Sha256 response header.")
        if not _HEX_SHA256_RE.fullmatch(wire_sha256):
            raise SnapshotIntegrityError("Missing or invalid X-Eidos-Snapshot-Wire-Sha256 response header.")
        if encoding not in INDEX_ENCODINGS:
            raise SnapshotIntegrityError(f"Unsupported X-Eidos-Snapshot-Encoding header '{encoding}'.")
        if uncompressed_bytes < len(_SQLITE_MAGIC):
            raise SnapshotIntegrityError(
                f"Missing or invalid X-Eidos-Snapshot-Uncompressed-Bytes header ({uncompressed_bytes})."
            )
        if not schema_version:
            raise SnapshotIntegrityError("Missing X-Eidos-Schema-Version response header.")

    return SnapshotMetadata(
        repo_id=repo_id,
        branch=branch,
        commit_sha=commit_sha,
        uncompressed_sha256=uncompressed_sha256,
        wire_sha256=wire_sha256,
        encoding=encoding,
        uncompressed_bytes=uncompressed_bytes,
        schema_version=schema_version,
        embedding_schema_version=embedding_schema_version,
        has_embeddings=has_embeddings,
        etag=etag,
    )


def _read_bounded_stream_bytes(stream: Any, *, max_bytes: int, secret_token: str | None = None) -> bytes:
    """Read up to ``max_bytes + 1`` bytes from an HTTP stream, raising if exceeded or interrupted."""
    if stream is None:
        return b""
    buf = bytearray()
    while True:
        try:
            chunk = stream.read(min(_READ_CHUNK_SIZE, max_bytes - len(buf) + 1))
        except (http.client.HTTPException, TimeoutError, OSError) as exc:
            detail = _redact_secret(str(exc), secret_token)
            raise RemotePullError(f"Connection interrupted while reading remote HTTP response: {detail}") from exc
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > max_bytes:
            raise RemotePullError(f"Remote response body exceeded safety bound ({max_bytes} bytes).")
    return bytes(buf)


def _parse_json_error_payload(raw_bytes: bytes) -> dict[str, Any]:
    if not raw_bytes:
        return {}
    with contextlib.suppress(orjson.JSONDecodeError, ValueError, TypeError):
        parsed = orjson.loads(raw_bytes)
        if isinstance(parsed, dict):
            return parsed
    return {}


def _open_http_raw(
    opener: urllib.request.OpenerDirector,
    req: urllib.request.Request,
    *,
    timeout: float,
    secret_token: str,
) -> tuple[int, Any, Any]:
    """Execute one HTTP request without auto-following redirects, returning ``(status, headers, stream)``."""
    try:
        resp = opener.open(req, timeout=timeout)
        status = int(getattr(resp, "status", getattr(resp, "code", 200)))
        return status, getattr(resp, "headers", {}), resp
    except urllib.error.HTTPError as err:
        return int(err.code), err.headers, err
    except urllib.error.URLError as exc:
        reason = _redact_secret(str(exc.reason), secret_token)
        safe_url = _redact_secret(_strip_url_query_and_fragment(req.full_url), secret_token)
        raise RemotePullError(f"Network error contacting '{safe_url}': {reason}") from exc
    except (http.client.HTTPException, TimeoutError, OSError) as exc:
        detail = _redact_secret(str(exc), secret_token)
        safe_url = _redact_secret(_strip_url_query_and_fragment(req.full_url), secret_token)
        raise RemotePullError(f"Connection error contacting '{safe_url}': {detail}") from exc


def _build_snapshot_url(
    base_url: str,
    *,
    repo_id: int,
    sha: str,
    schema_version: str,
    encoding: str,
    branch: str | None = None,
) -> str:
    params: list[tuple[str, str]] = [
        ("sha", sha),
        ("schema_version", schema_version),
        ("encoding", encoding),
    ]
    if branch:
        params.append(("branch", branch))
    query = urllib.parse.urlencode(params)
    return f"{base_url}/v1/repos/{repo_id}/index-snapshot?{query}"


def _close_http_stream(stream: Any) -> None:
    """Best-effort close of an HTTP response stream without masking prior errors."""
    if stream is None:
        return
    with contextlib.suppress(OSError, http.client.HTTPException, ValueError):
        stream.close()


def _fetch_available_snapshots_from_repos_endpoint(
    opener: urllib.request.OpenerDirector,
    settings: RemotePullSettings,
) -> list[dict[str, Any]] | None:
    """Optional fallback to ``GET /v1/repos`` when a ``404`` snapshot miss omits ``available_snapshots``."""
    repos_url = f"{settings.remote_url}/v1/repos?limit=500"
    req = urllib.request.Request(
        repos_url,
        method="GET",
        headers={
            "Authorization": f"Bearer {settings.token}",
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "User-Agent": _USER_AGENT,
        },
    )
    status, _headers, stream = _open_http_raw(
        opener,
        req,
        timeout=settings.timeout_seconds,
        secret_token=settings.token,
    )
    try:
        if status != 200:
            return None
        raw_body = _read_bounded_stream_bytes(
            stream,
            max_bytes=_MAX_REPOS_BODY_BYTES,
            secret_token=settings.token,
        )
    finally:
        _close_http_stream(stream)

    try:
        parsed = orjson.loads(raw_body)
    except (orjson.JSONDecodeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    items = parsed.get("items")
    if not isinstance(items, list):
        return None
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("id") == settings.repo_id or item.get("repo_id") == settings.repo_id:
            avail = item.get("available_snapshots")
            if isinstance(avail, list):
                return [entry for entry in avail if isinstance(entry, dict)]
    return None


def _parse_content_length(headers: Any) -> int | None:
    raw = _header_get(headers, "Content-Length")
    if not raw:
        return None
    if not re.fullmatch(r"\A(?:0|[1-9][0-9]{0,17})\Z", raw):
        raise SnapshotIntegrityError(f"Invalid Content-Length header '{raw}'.")
    return int(raw)


def _format_http_error(
    status: int,
    *,
    payload: Mapping[str, Any],
    headers: Any,
    settings: RemotePullSettings,
) -> str:
    raw_msg = str(payload.get("error") or "").strip()
    detail = _redact_secret(raw_msg, settings.token) if raw_msg else ""
    if status == 401:
        return f"Remote snapshot authentication failed (HTTP 401). Check token in '{settings.token_env}'" + (
            f": {detail}" if detail else "."
        )
    if status == 403:
        return f"Remote snapshot access denied for repo {settings.repo_id} (HTTP 403)" + (
            f": {detail}" if detail else "."
        )
    if status == 429:
        raw_retry_after = _header_get(headers, "Retry-After")
        retry_after = _redact_secret(raw_retry_after, settings.token) if raw_retry_after else ""
        if retry_after:
            unit = "s" if retry_after.isascii() and retry_after.isdigit() else ""
            suffix = f" (Retry-After: {retry_after}{unit})"
        else:
            suffix = ""
        return f"Remote snapshot server rate limited request (HTTP 429){suffix}" + (f": {detail}" if detail else ".")
    return f"Remote snapshot server returned HTTP {status}" + (f": {detail}" if detail else ".")


def _download_with_manual_redirects(
    opener: urllib.request.OpenerDirector,
    *,
    initial_url: str,
    settings: RemotePullSettings,
    if_none_match: str | None,
    max_redirects: int,
    expected_schema_version: str,
) -> tuple[str, Any, SnapshotMetadata | None, Any | None, dict[str, Any] | None, bool]:
    """Perform snapshot GET, manually following ``302`` redirects with ``Authorization`` stripped.

    Returns ``(kind, stream_or_none, metadata_or_none, response_headers_or_none, error_payload_or_none, redirected)``
    where ``kind`` is one of ``'stream'``, ``'not_modified'``, ``'not_found'``.
    """
    req_headers: dict[str, str] = {
        "Authorization": f"Bearer {settings.token}",
        "Accept": "application/octet-stream, application/json",
        "Accept-Encoding": "identity",
        "User-Agent": _USER_AGENT,
    }
    if if_none_match:
        req_headers["If-None-Match"] = if_none_match

    current_url = initial_url
    req = urllib.request.Request(current_url, method="GET", headers=req_headers)
    status, headers, stream = _open_http_raw(
        opener,
        req,
        timeout=settings.timeout_seconds,
        secret_token=settings.token,
    )

    if status == 304:
        try:
            meta = _parse_snapshot_headers(
                headers,
                requested_encoding=settings.encoding,
                require_download_fields=False,
            )
        finally:
            _close_http_stream(stream)
        if meta.repo_id is not None and meta.repo_id != settings.repo_id:
            raise SnapshotIntegrityError(
                f"Remote snapshot X-Eidos-Repo-Id '{meta.repo_id}' does not match requested repo_id '{settings.repo_id}'."
            )
        return "not_modified", None, meta, headers, None, False

    if status == 404:
        try:
            raw_err = _read_bounded_stream_bytes(
                stream,
                max_bytes=_MAX_ERROR_BODY_BYTES,
                secret_token=settings.token,
            )
        finally:
            _close_http_stream(stream)
        return "not_found", None, None, headers, _parse_json_error_payload(raw_err), False

    if status == 200:
        try:
            meta = _parse_snapshot_headers(
                headers,
                requested_encoding=settings.encoding,
                require_download_fields=True,
            )
            if meta.repo_id is not None and meta.repo_id != settings.repo_id:
                raise SnapshotIntegrityError(
                    f"Remote snapshot X-Eidos-Repo-Id '{meta.repo_id}' does not match requested repo_id '{settings.repo_id}'."
                )
            if meta.schema_version != expected_schema_version:
                raise SnapshotIntegrityError(
                    f"Remote snapshot schema_version '{meta.schema_version}' does not match local '{expected_schema_version}'."
                )
        except BaseException:
            _close_http_stream(stream)
            raise
        return "stream", stream, meta, headers, None, False

    if status in _REDIRECT_STATUS_CODES:
        # Preserve authoritative X-Eidos-* verification headers from the initial api-index 302 response!
        try:
            api_meta = _parse_snapshot_headers(
                headers,
                requested_encoding=settings.encoding,
                require_download_fields=True,
            )
            if api_meta.repo_id is not None and api_meta.repo_id != settings.repo_id:
                raise SnapshotIntegrityError(
                    f"Remote snapshot X-Eidos-Repo-Id '{api_meta.repo_id}' does not match requested repo_id '{settings.repo_id}'."
                )
            if api_meta.schema_version != expected_schema_version:
                raise SnapshotIntegrityError(
                    f"Remote snapshot schema_version '{api_meta.schema_version}' does not match local '{expected_schema_version}'."
                )
        except BaseException:
            _close_http_stream(stream)
            raise

        redirect_count = 0
        redirect_headers = headers
        redirect_stream = stream
        while True:
            try:
                location = _header_get(redirect_headers, "Location")
            finally:
                _close_http_stream(redirect_stream)
            redirect_count += 1
            if redirect_count > max_redirects:
                raise RemotePullError(f"Exceeded maximum redirect limit ({max_redirects}) while pulling snapshot.")
            next_url = validate_redirect_url(current_url, location)
            current_url = next_url
            # NEVER forward Authorization, Cookie, or If-None-Match to presigned S3/RustFS redirect targets!
            hop_req = urllib.request.Request(
                next_url,
                method="GET",
                headers={
                    "Accept-Encoding": "identity",
                    "User-Agent": _USER_AGENT,
                },
            )
            hop_status, hop_headers, hop_stream = _open_http_raw(
                opener,
                hop_req,
                timeout=settings.timeout_seconds,
                secret_token=settings.token,
            )
            if hop_status == 200:
                return "stream", hop_stream, api_meta, hop_headers, None, True
            if hop_status in _REDIRECT_STATUS_CODES:
                redirect_headers = hop_headers
                redirect_stream = hop_stream
                continue
            try:
                raw_hop_err = _read_bounded_stream_bytes(
                    hop_stream,
                    max_bytes=_MAX_ERROR_BODY_BYTES,
                    secret_token=settings.token,
                )
            finally:
                _close_http_stream(hop_stream)
            hop_payload = _parse_json_error_payload(raw_hop_err)
            raise RemotePullError(
                f"Redirected snapshot download failed with HTTP {hop_status}"
                + (
                    f": {_redact_secret(str(hop_payload['error']), settings.token)}"
                    if hop_payload.get("error")
                    else "."
                )
            )

    try:
        raw_err = _read_bounded_stream_bytes(
            stream,
            max_bytes=_MAX_ERROR_BODY_BYTES,
            secret_token=settings.token,
        )
    finally:
        _close_http_stream(stream)
    err_payload = _parse_json_error_payload(raw_err)
    raise RemotePullError(_format_http_error(status, payload=err_payload, headers=headers, settings=settings))
