"""Configuration, models, exceptions, and validators for remote snapshot pull (CMP-REMOTE-SNAPSHOT-PULL).

Supports the external ``eidos-factory`` ``api-index`` wire contract (``CTR-API-INDEX``):
- Precedence-ordered settings resolution (CLI flags > ``EIDOS_INDEX_REMOTE_*`` env > ``eidos/eidos.yaml``).
- Strict HTTP(S) base URL and redirect URL validation (including C0/DEL/C1 control-character rejection).
- Python 3.14+ stdlib ``compression.zstd`` detection with automatic ``gzip`` fallback.
- Secret redaction across exceptions, URLs, and ``RemotePullSettings.__repr__``.
"""

from __future__ import annotations

import importlib
import os
import re
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eidos.core.workspace.config import (
    DEFAULT_INDEX_TOKEN_ENV,
    INDEX_ENCODINGS,
    EidosConfig,
)
from eidos.core.workspace.project import is_safe_git_ref

_SQLITE_MAGIC = b"SQLite format 3\x00"
_REQUIRED_CORE_TABLES: frozenset[str] = frozenset({"metadata", "entities", "edges", "indexed_files"})
_HEX_SHA256_RE = re.compile(r"\A[0-9a-fA-F]{64}\Z")
_COMMIT_SHA_RE = re.compile(r"\A[0-9a-fA-F]{7,64}\Z")
_SHA_PARAM_RE = re.compile(r"\A(?:latest|[0-9a-fA-F]{7,64})\Z")
_TOKEN_ENV_RE = re.compile(r"\A[A-Z_][A-Z0-9_]*\Z")
_POSITIVE_INT_STR_RE = re.compile(r"\A[1-9][0-9]{0,17}\Z")
_BEARER_TOKEN_RE = re.compile(r"(?i)\bBearer\s+\S+")
_MAX_SAFE_INT = 9007199254740991
_MAX_BRANCH_LEN = 255
_MAX_ERROR_BODY_BYTES = 16 * 1024
_MAX_REPOS_BODY_BYTES = 4 * 1024 * 1024
_MAX_FIRST_PARENT_COMMITS = 10_000
_READ_CHUNK_SIZE = 64 * 1024
_DECOMPRESS_CHUNK_SIZE = 64 * 1024
_USER_AGENT = "eidos-ai/index-pull"
_PULL_STATE_FILENAME = "remote_pull_state.json"
_REDIRECT_STATUS_CODES: frozenset[int] = frozenset({301, 302, 303, 307, 308})
_DEFAULT_BASE_REFS: tuple[str, ...] = ("origin/main", "origin/master", "main", "master")

DEFAULT_HTTP_TIMEOUT_SECONDS: float = 60.0
DEFAULT_MAX_WIRE_BYTES: int = 512 * 1024 * 1024
DEFAULT_MAX_UNCOMPRESSED_BYTES: int = 2 * 1024 * 1024 * 1024
DEFAULT_MAX_REDIRECTS: int = 3


class RemotePullError(RuntimeError):
    """Raised when pulling or validating a remote Eidos SQLite snapshot fails."""


class RemotePullConfigError(RemotePullError, ValueError):
    """Raised when remote snapshot pull configuration, CLI parameters, or credentials are missing or invalid."""


class SnapshotIntegrityError(RemotePullError):
    """Raised when a downloaded snapshot fails cryptographic hash, size, decompression, or SQLite verification."""


@dataclass(frozen=True)
class RemotePullSettings:
    """Resolved and validated remote snapshot pull connection settings (token redacted in ``repr``)."""

    remote_url: str
    repo_id: int
    token_env: str
    token: str
    encoding: str
    encoding_fallback_reason: str | None = None
    timeout_seconds: float = DEFAULT_HTTP_TIMEOUT_SECONDS

    def __repr__(self) -> str:
        return (
            "RemotePullSettings("
            f"remote_url={self.remote_url!r}, "
            f"repo_id={self.repo_id!r}, "
            f"token_env={self.token_env!r}, "
            "token='[REDACTED]', "
            f"encoding={self.encoding!r}, "
            f"encoding_fallback_reason={self.encoding_fallback_reason!r}, "
            f"timeout_seconds={self.timeout_seconds!r})"
        )


@dataclass(frozen=True)
class LocalGitContext:
    """Local Git state used for merge-base resolution and closest-snapshot selection."""

    git_root: Path | None
    default_branch: str | None
    base_ref: str | None
    head_sha: str | None
    merge_base: str | None
    first_parent_ancestors: tuple[str, ...] = ()
    is_shallow: bool = False
    history_truncated: bool = False


@dataclass(frozen=True)
class SnapshotMetadata:
    """Authoritative ``X-Eidos-*`` verification headers extracted from a ``200``, ``302``, or ``304`` response."""

    repo_id: int | None
    branch: str
    commit_sha: str
    uncompressed_sha256: str
    wire_sha256: str
    encoding: str
    uncompressed_bytes: int
    schema_version: str
    embedding_schema_version: str
    has_embeddings: bool
    etag: str


@dataclass(frozen=True)
class SnapshotSelection:
    """Outcome of running the 4-step Closest Merge-Base Snapshot Selection algorithm."""

    commit_sha: str | None
    strategy: str
    compatible_count: int
    total_candidates: int
    matched_snapshot: dict[str, Any] | None = None
    excluded_compatible_count: int = 0


@dataclass(frozen=True)
class RemotePullResult:
    """Structured telemetry for one ``eidos index pull`` execution (guaranteed free of Bearer tokens)."""

    status: str
    db_path: str
    remote_url: str
    repo_id: int
    requested_sha: str
    selected_sha: str | None
    selection_strategy: str
    branch: str | None
    commit_sha: str | None
    schema_version: str
    embedding_schema_version: str
    has_embeddings: bool
    encoding: str
    encoding_fallback_reason: str | None
    etag: str | None
    uncompressed_sha256: str | None
    wire_sha256: str | None
    uncompressed_bytes: int | None
    wire_bytes: int | None
    redirected: bool
    skipped_reason: str | None
    synced: bool
    sync_stats: dict[str, Any] | None
    duration_ms: float

    def to_dict(self) -> dict[str, Any]:
        """Serialize pull telemetry to a JSON-safe dictionary."""
        return {
            "status": self.status,
            "db_path": self.db_path,
            "remote_url": self.remote_url,
            "repo_id": self.repo_id,
            "requested_sha": self.requested_sha,
            "selected_sha": self.selected_sha,
            "selection_strategy": self.selection_strategy,
            "branch": self.branch,
            "commit_sha": self.commit_sha,
            "schema_version": self.schema_version,
            "embedding_schema_version": self.embedding_schema_version,
            "has_embeddings": self.has_embeddings,
            "encoding": self.encoding,
            "encoding_fallback_reason": self.encoding_fallback_reason,
            "etag": self.etag,
            "uncompressed_sha256": self.uncompressed_sha256,
            "wire_sha256": self.wire_sha256,
            "uncompressed_bytes": self.uncompressed_bytes,
            "wire_bytes": self.wire_bytes,
            "redirected": self.redirected,
            "skipped_reason": self.skipped_reason,
            "synced": self.synced,
            "sync": self.sync_stats,
            "duration_ms": round(self.duration_ms, 2),
        }


def _get_zstd_module() -> Any | None:
    """Import stdlib ``compression.zstd`` on Python 3.14+ when libzstd is available, else return ``None``."""
    try:
        return importlib.import_module("compression.zstd")
    except ImportError:
        return None


def is_zstd_available() -> bool:
    """Return True when stdlib ``compression.zstd`` decompression is usable in this Python runtime."""
    return _get_zstd_module() is not None


def _has_control_chars(value: str) -> bool:
    """Return True when ``value`` contains C0 (0x00..0x1F), DEL (0x7F), or C1 (0x80..0x9F) control characters."""
    return any(ord(ch) < 32 or 0x7F <= ord(ch) <= 0x9F for ch in value)


def _redact_secret(text: str, secret: str | None) -> str:
    """Scrub generic ``Bearer <token>`` headers and any occurrence of ``secret`` (raw or URL-encoded)."""
    if not text:
        return text
    cleaned = _BEARER_TOKEN_RE.sub("Bearer [REDACTED]", text)
    if secret:
        cleaned = cleaned.replace(secret, "[REDACTED]")
        quoted = urllib.parse.quote(secret, safe="")
        if quoted and quoted != secret:
            cleaned = cleaned.replace(quoted, "[REDACTED]")
    return cleaned


def _strip_url_query_and_fragment(raw_url: str) -> str:
    """Remove query parameters and fragments from a URL before including it in logs or errors."""
    try:
        parsed = urllib.parse.urlparse(raw_url)
        return urllib.parse.urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", "", ""))
    except ValueError:
        return "<invalid-url>"


def validate_remote_base_url(raw_url: str, *, label: str = "remote_url") -> str:
    """Validate and normalize an HTTP(S) base URL for ``api-index`` (rejects credentials, query, fragment, control chars)."""
    if not isinstance(raw_url, str):
        raise RemotePullConfigError(f"Invalid {label}: expected a string URL.")
    if _has_control_chars(raw_url):
        raise RemotePullConfigError(f"Invalid {label}: URL must not contain control characters or newlines.")
    cleaned = raw_url.strip()
    if not cleaned:
        raise RemotePullConfigError(f"Invalid {label}: must be a non-empty http:// or https:// URL.")
    if any(ch.isspace() for ch in cleaned):
        raise RemotePullConfigError(f"Invalid {label}: URL must not contain whitespace.")
    if any(ch in cleaned for ch in ("?", "#", ";", "\\")):
        raise RemotePullConfigError(
            f"Invalid {label}: must be a clean base URL without query string, fragment, path parameters, or backslashes."
        )
    try:
        parsed = urllib.parse.urlparse(cleaned)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise RemotePullConfigError(f"Invalid {label}: malformed URL ({exc}).") from exc
    scheme = (parsed.scheme or "").lower()
    if "@" in (parsed.netloc or "") or parsed.username is not None or parsed.password is not None:
        raise RemotePullConfigError(f"Invalid {label}: embedded credentials in URL are forbidden.")
    if (parsed.netloc or "").endswith(":"):
        raise RemotePullConfigError(f"Invalid {label}: empty port specifier in URL.")
    if scheme not in ("http", "https") or not hostname:
        raise RemotePullConfigError(
            f"Invalid {label}: must use an 'https://' or 'http://' URL scheme with a valid host."
        )
    if port is not None and not (1 <= port <= 65535):
        raise RemotePullConfigError(f"Invalid {label}: port '{port}' out of range 1..65535.")
    return cleaned.rstrip("/")


def validate_redirect_url(current_url: str, location: str) -> str:
    """Validate a ``302`` redirect target against scheme downgrade, non-HTTP(S) schemes, credentials, and control chars."""
    if not isinstance(location, str) or not location:
        raise RemotePullError("Redirect response is missing a valid 'Location' header.")
    if _has_control_chars(location) or any(ch.isspace() for ch in location):
        raise RemotePullError("Blocked redirect with control characters or whitespace in Location header.")
    if "\\" in location:
        raise RemotePullError("Blocked redirect containing backslashes in Location header.")

    try:
        raw_dest = urllib.parse.urlparse(location)
    except ValueError as exc:
        raise RemotePullError(f"Blocked malformed redirect target URL ({exc}).") from exc
    resolved = location if raw_dest.scheme else urllib.parse.urljoin(current_url, location)
    if _has_control_chars(resolved) or any(ch.isspace() for ch in resolved) or "\\" in resolved:
        raise RemotePullError("Blocked malformed redirect target URL.")

    try:
        orig = urllib.parse.urlparse(current_url)
        dest = urllib.parse.urlparse(resolved)
        hostname = dest.hostname
        port = dest.port
    except ValueError as exc:
        raise RemotePullError(f"Blocked malformed redirect target URL ({exc}).") from exc

    orig_scheme = (orig.scheme or "").lower()
    dest_scheme = (dest.scheme or "").lower()
    if dest_scheme not in ("http", "https"):
        raise RemotePullError(f"Blocked redirect to unsupported URL scheme '{dest_scheme}'.")
    if orig_scheme == "https" and dest_scheme == "http":
        raise RemotePullError("Blocked insecure HTTPS-to-HTTP redirect downgrade.")
    if not hostname:
        raise RemotePullError("Blocked redirect target with empty host.")
    if "@" in (dest.netloc or "") or dest.username is not None or dest.password is not None:
        raise RemotePullError("Blocked redirect target containing embedded credentials.")
    if (dest.netloc or "").endswith(":"):
        raise RemotePullError("Blocked redirect target with empty port specifier.")
    if port is not None and not (1 <= port <= 65535):
        raise RemotePullError(f"Blocked redirect target with invalid port '{port}'.")
    return resolved


def resolve_effective_encoding(requested: str | None) -> tuple[str, str | None]:
    """Validate snapshot wire encoding and fall back cleanly from ``zstd`` to ``gzip`` when ``compression.zstd`` is unavailable."""
    raw = (requested if requested is not None else "zstd").strip().lower()
    if raw not in INDEX_ENCODINGS:
        raise RemotePullConfigError(f"Invalid encoding '{requested}'. Expected one of: {', '.join(INDEX_ENCODINGS)}.")
    if raw == "zstd" and not is_zstd_available():
        return (
            "gzip",
            "compression.zstd is unavailable in this Python runtime (requires Python 3.14+ with libzstd); fell back to gzip.",
        )
    return raw, None


def _validate_sha_param(raw_sha: str) -> str:
    cleaned = raw_sha.strip()
    if not _SHA_PARAM_RE.fullmatch(cleaned):
        raise RemotePullConfigError(
            f"Invalid --sha '{raw_sha}': expected 'latest' or a 7..64 character hex Git commit SHA."
        )
    return "latest" if cleaned.lower() == "latest" else cleaned.lower()


def _validate_branch_param(raw_branch: str) -> str:
    cleaned = raw_branch.strip()
    if (
        not cleaned
        or len(cleaned) > _MAX_BRANCH_LEN
        or not is_safe_git_ref(cleaned)
        or not all(0x21 <= ord(ch) <= 0x7E for ch in cleaned)
        or ".." in cleaned
        or "@{" in cleaned
        or "\\" in cleaned
        or cleaned.startswith("/")
        or cleaned.endswith("/")
        or cleaned.endswith(".lock")
    ):
        raise RemotePullConfigError(
            f"Invalid --branch '{raw_branch}': expected a safe printable ASCII Git branch name."
        )
    return cleaned


def _parse_repo_id(raw: int | str, *, source_label: str) -> int:
    if isinstance(raw, bool):
        raise RemotePullConfigError(f"Invalid {source_label}: expected a positive integer repository ID.")
    if isinstance(raw, int):
        if raw < 1 or raw > _MAX_SAFE_INT:
            raise RemotePullConfigError(
                f"Invalid {source_label} '{raw}': expected an integer between 1 and {_MAX_SAFE_INT}."
            )
        return raw
    cleaned = str(raw).strip()
    if not (cleaned.isascii() and cleaned.isdigit()):
        raise RemotePullConfigError(f"Invalid {source_label} '{raw}': expected a positive integer repository ID.")
    stripped = cleaned.lstrip("0") or "0"
    parsed = int(stripped) if len(stripped) <= 16 else None
    if parsed is None or parsed < 1 or parsed > _MAX_SAFE_INT:
        raise RemotePullConfigError(
            f"Invalid {source_label} '{raw}': expected an integer between 1 and {_MAX_SAFE_INT}."
        )
    return parsed


def resolve_remote_pull_settings(
    repo_config: EidosConfig,
    *,
    url: str | None = None,
    repo_id: int | None = None,
    token_env: str | None = None,
    encoding: str | None = None,
    env: Mapping[str, str] | None = None,
    timeout_seconds: float = DEFAULT_HTTP_TIMEOUT_SECONDS,
) -> RemotePullSettings:
    """Resolve remote snapshot pull settings with precedence: CLI flags > env vars > ``eidos/eidos.yaml`` > defaults."""
    env_map: Mapping[str, str] = os.environ if env is None else env
    idx_cfg = repo_config.context.index

    raw_env_url = env_map.get("EIDOS_INDEX_REMOTE_URL", "")
    raw_url: str | None
    if url is not None:
        raw_url = url
        url_label = "--url"
    elif raw_env_url.strip(" \t"):
        raw_url = raw_env_url
        url_label = "EIDOS_INDEX_REMOTE_URL"
    else:
        raw_url = idx_cfg.remote_url
        url_label = "context.index.remote_url"

    if not raw_url:
        raise RemotePullConfigError(
            "Remote snapshot URL is not configured. Pass --url, set EIDOS_INDEX_REMOTE_URL, "
            "or configure context.index.remote_url in eidos/eidos.yaml."
        )
    validated_url = validate_remote_base_url(raw_url, label=url_label)

    resolved_repo_id: int
    if repo_id is not None:
        resolved_repo_id = _parse_repo_id(repo_id, source_label="--repo-id")
    elif env_repo_id := env_map.get("EIDOS_INDEX_REMOTE_REPO_ID", "").strip():
        resolved_repo_id = _parse_repo_id(env_repo_id, source_label="EIDOS_INDEX_REMOTE_REPO_ID")
    elif idx_cfg.repo_id is not None:
        resolved_repo_id = _parse_repo_id(idx_cfg.repo_id, source_label="context.index.repo_id")
    else:
        raise RemotePullConfigError(
            "Remote repository ID is not configured. Pass --repo-id, set EIDOS_INDEX_REMOTE_REPO_ID, "
            "or configure context.index.repo_id in eidos/eidos.yaml."
        )

    eff_token_env = (token_env if token_env is not None else idx_cfg.token_env or DEFAULT_INDEX_TOKEN_ENV).strip()
    if not _TOKEN_ENV_RE.fullmatch(eff_token_env):
        raise RemotePullConfigError(
            f"Invalid token environment variable name '{eff_token_env}': expected ^[A-Z_][A-Z0-9_]*$."
        )

    raw_token = env_map.get(eff_token_env, "")
    if _has_control_chars(raw_token):
        raise RemotePullConfigError(
            f"Bearer token in environment variable '{eff_token_env}' contains invalid control characters."
        )
    token = raw_token.strip()
    if not token:
        raise RemotePullConfigError(
            f"Remote snapshot authentication token is missing. Export a read-only token in '{eff_token_env}'."
        )
    if not all(0x21 <= ord(ch) <= 0x7E for ch in token):
        raise RemotePullConfigError(
            f"Bearer token in environment variable '{eff_token_env}' must contain printable ASCII characters "
            "without whitespace or control characters."
        )

    raw_encoding = encoding if encoding is not None else idx_cfg.encoding
    eff_encoding, fallback_reason = resolve_effective_encoding(raw_encoding)

    if timeout_seconds <= 0:
        raise RemotePullConfigError("timeout_seconds must be > 0.")

    return RemotePullSettings(
        remote_url=validated_url,
        repo_id=resolved_repo_id,
        token_env=eff_token_env,
        token=token,
        encoding=eff_encoding,
        encoding_fallback_reason=fallback_reason,
        timeout_seconds=float(timeout_seconds),
    )
