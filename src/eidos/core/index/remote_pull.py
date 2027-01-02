"""Remote prebuilt SQLite index snapshot pull client (CMP-GRAPH-STORAGE / CTR-API-INDEX).

Implements the read-only snapshot pull wire contract against ``eidos-factory`` ``api-index``:
- Precedence-ordered settings resolution (CLI flags > ``EIDOS_INDEX_REMOTE_*`` env > ``eidos/eidos.yaml``).
- Python 3.14+ stdlib ``compression.zstd`` with automatic ``gzip`` fallback on Python 3.11-3.13 or builds lacking ``_zstd``.
- Conditional ``If-None-Match`` / ``304 Not Modified`` caching.
- Manual ``302 Found`` presigned S3/RustFS redirect handling that strips ``Authorization``, validates redirect targets
  (blocking HTTPS->HTTP downgrades, non-HTTP(S) schemes, credentials, control chars, and redirect loops), and preserves
  ``X-Eidos-*`` verification headers from the ``302`` response.
- Four-step Closest Merge-Base Snapshot Selection on ``404 Not Found`` (using ``available_snapshots`` from the ``404``
  JSON body with ``GET /v1/repos`` fallback).
- Single-pass streaming wire SHA-256 verification, bounded decompression bomb protection, uncompressed SHA-256 & byte-size
  checks, SQLite magic + ``PRAGMA quick_check`` + ``SCHEMA_VERSION`` inspection via ``open_validated_cache_connection``
  (honoring ``INV-SQLITE-CONNECT-CHOKEPOINT``), advisory-locked atomic replacement of ``eidos/.cache/index.db`` with
  WAL/SHM/journal cleanup, and optional post-pull incremental ``sync_index``.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import http.client
import importlib
import logging
import os
import re
import secrets
import sqlite3
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import orjson

from eidos.core.index.graph.graph_index import (
    _INDEX_INSTANCES,
    _INDEX_LOCK,
    get_architectural_index,
)
from eidos.core.index.graph.storage import (
    SCHEMA_VERSION,
    _advisory_db_lock,
    _read_metadata_value_safe,
    open_validated_cache_connection,
    validate_cache_db,
)
from eidos.core.workspace.config import (
    DEFAULT_INDEX_TOKEN_ENV,
    INDEX_ENCODINGS,
    EidosConfig,
    load_repo_config,
)
from eidos.core.workspace.project import (
    find_git_root,
    is_safe_git_ref,
    is_shallow_git_repository,
    read_git_head_sha,
    resolve_git_dirs,
)
from eidos.core.workspace.safe_fs import safe_mkdir, safe_unlink, safe_write_text
from eidos.core.workspace.workspace_context import validate_contained_path

_logger = logging.getLogger(__name__)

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

__all__ = [
    "DEFAULT_HTTP_TIMEOUT_SECONDS",
    "DEFAULT_MAX_REDIRECTS",
    "DEFAULT_MAX_UNCOMPRESSED_BYTES",
    "DEFAULT_MAX_WIRE_BYTES",
    "LocalGitContext",
    "RemotePullConfigError",
    "RemotePullError",
    "RemotePullResult",
    "RemotePullSettings",
    "SnapshotIntegrityError",
    "SnapshotMetadata",
    "SnapshotSelection",
    "is_zstd_available",
    "pull_remote_index",
    "resolve_effective_encoding",
    "resolve_local_git_context",
    "resolve_remote_pull_settings",
    "select_closest_snapshot",
    "validate_redirect_url",
    "validate_remote_base_url",
]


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
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_url):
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
    if any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in location):
        raise RemotePullError("Blocked redirect with control characters or whitespace in Location header.")
    if "\\" in location:
        raise RemotePullError("Blocked redirect containing backslashes in Location header.")

    try:
        raw_dest = urllib.parse.urlparse(location)
    except ValueError as exc:
        raise RemotePullError(f"Blocked malformed redirect target URL ({exc}).") from exc
    resolved = location if raw_dest.scheme else urllib.parse.urljoin(current_url, location)
    if any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in resolved) or "\\" in resolved:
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

    raw_url: str | None
    if url is not None:
        raw_url = url
        url_label = "--url"
    elif env_url := env_map.get("EIDOS_INDEX_REMOTE_URL", "").strip():
        raw_url = env_url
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
    if any(ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F for ch in raw_token):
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


def _run_git_stdout(git_root: Path, args: Sequence[str], *, timeout: float = 10.0) -> str | None:
    """Run a read-only Git command under ``git_root`` and return stripped stdout on exit 0, else ``None``."""
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        res = subprocess.run(
            ["git", "-C", str(git_root), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        if res.returncode == 0:
            return res.stdout.strip()
    return None


def _read_shallow_graft_shas(git_root: Path) -> set[str]:
    """Read lowercased shallow boundary commit OIDs from ``.git/shallow`` (if present)."""
    dirs = resolve_git_dirs(git_root)
    if dirs is None:
        return set()
    roots: set[str] = set()
    for base_dir in dict.fromkeys(dirs):
        shallow_file = base_dir / "shallow"
        if not shallow_file.is_file():
            continue
        with contextlib.suppress(OSError):
            for line in shallow_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                tok = line.strip().lower()
                if _COMMIT_SHA_RE.fullmatch(tok):
                    roots.add(tok)
    return roots


def _git_commit_exists(git_root: Path, ref: str) -> bool:
    if not is_safe_git_ref(ref):
        return False
    peeled = ref if ref.endswith("^{commit}") else f"{ref}^{{commit}}"
    out = _run_git_stdout(git_root, ["rev-parse", "--verify", "--quiet", "--end-of-options", peeled])
    return bool(out and _COMMIT_SHA_RE.fullmatch(out))


def resolve_local_git_context(
    repo_root: Path,
    *,
    branch: str | None = None,
    base_ref_hint: str | None = None,
) -> LocalGitContext:
    """Resolve local ``merge_base``, default branch, first-parent ancestry, and shallow-clone status."""
    git_root = find_git_root(repo_root)
    if git_root is None:
        return LocalGitContext(
            git_root=None,
            default_branch=branch,
            base_ref=None,
            head_sha=None,
            merge_base=None,
            first_parent_ancestors=(),
            is_shallow=False,
            history_truncated=True,
        )

    is_shallow = is_shallow_git_repository(git_root)
    shallow_grafts = _read_shallow_graft_shas(git_root) if is_shallow else set()
    head_sha = read_git_head_sha(git_root)

    candidate_refs: list[str] = []
    detected_branch: str | None = branch
    if branch is not None:
        candidate_refs.extend((f"origin/{branch}", branch))
    else:
        origin_head = _run_git_stdout(git_root, ["symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"])
        if origin_head and is_safe_git_ref(origin_head):
            candidate_refs.append(origin_head)
            if origin_head.startswith("origin/"):
                detected_branch = origin_head[len("origin/") :]
        if base_ref_hint and is_safe_git_ref(base_ref_hint):
            candidate_refs.append(base_ref_hint)
        candidate_refs.extend(_DEFAULT_BASE_REFS)

    chosen_base_ref: str | None = None
    for cand in dict.fromkeys(candidate_refs):
        if _git_commit_exists(git_root, cand):
            chosen_base_ref = cand
            if detected_branch is None:
                detected_branch = cand[len("origin/") :] if cand.startswith("origin/") else cand
            break

    merge_base: str | None = None
    if chosen_base_ref is not None and head_sha is not None:
        mb_out = _run_git_stdout(git_root, ["merge-base", "--end-of-options", "HEAD", chosen_base_ref])
        if mb_out and _COMMIT_SHA_RE.fullmatch(mb_out):
            merge_base = mb_out.lower()

    ancestors: tuple[str, ...] = ()
    history_truncated = False
    if merge_base is not None:
        rev_out = _run_git_stdout(
            git_root,
            [
                "rev-list",
                "--first-parent",
                "--skip=1",
                f"--max-count={_MAX_FIRST_PARENT_COMMITS}",
                "--end-of-options",
                merge_base,
            ],
            timeout=15.0,
        )
        if rev_out:
            parsed_ancs = [
                line.strip().lower() for line in rev_out.splitlines() if _COMMIT_SHA_RE.fullmatch(line.strip())
            ]
            ancestors = tuple(parsed_ancs)
            if len(parsed_ancs) >= _MAX_FIRST_PARENT_COMMITS:
                history_truncated = True
        if is_shallow and (
            not ancestors or merge_base in shallow_grafts or (ancestors and ancestors[-1] in shallow_grafts)
        ):
            history_truncated = True
    elif is_shallow:
        history_truncated = True

    return LocalGitContext(
        git_root=git_root,
        default_branch=detected_branch,
        base_ref=chosen_base_ref,
        head_sha=head_sha,
        merge_base=merge_base,
        first_parent_ancestors=ancestors,
        is_shallow=is_shallow,
        history_truncated=history_truncated,
    )


def select_closest_snapshot(
    available_snapshots: Sequence[Mapping[str, Any]],
    *,
    schema_version: str,
    merge_base: str | None,
    first_parent_ancestors: Sequence[str] = (),
    is_shallow: bool = False,
    history_truncated: bool = False,
    exclude_shas: Sequence[str] = (),
) -> SnapshotSelection:
    """Select the closest compatible retained snapshot implementing the 4-step Closest Merge-Base Algorithm.

    Expects ``available_snapshots`` ordered newest -> oldest (matching ``api-index``).
    """
    excluded = {s.strip().lower() for s in exclude_shas if isinstance(s, str) and s.strip()}
    compatible: list[dict[str, Any]] = []
    by_sha: dict[str, dict[str, Any]] = {}
    for entry in available_snapshots:
        if not isinstance(entry, Mapping):
            continue
        entry_schema = str(entry.get("schema_version") or "").strip()
        raw_sha = str(entry.get("commit_sha") or "").strip()
        if entry_schema != schema_version or not _COMMIT_SHA_RE.fullmatch(raw_sha):
            continue
        sha_lower = raw_sha.lower()
        if sha_lower in excluded or sha_lower in by_sha:
            continue
        item = dict(entry)
        item["commit_sha"] = sha_lower
        compatible.append(item)
        by_sha[sha_lower] = item

    total_candidates = len(available_snapshots)
    if not compatible:
        return SnapshotSelection(
            commit_sha=None,
            strategy="no_compatible_schema",
            compatible_count=0,
            total_candidates=total_candidates,
            matched_snapshot=None,
        )

    norm_mb = merge_base.strip().lower() if isinstance(merge_base, str) and merge_base.strip() else None

    # 1. Exact merge_base match (applies even on shallow clones with truncated ancestry).
    if norm_mb is not None and norm_mb in by_sha:
        matched = by_sha[norm_mb]
        return SnapshotSelection(
            commit_sha=matched["commit_sha"],
            strategy="exact_match",
            compatible_count=len(compatible),
            total_candidates=total_candidates,
            matched_snapshot=matched,
        )

    # 2. Newest cached ancestor along first-parent history of merge_base.
    if norm_mb is not None and first_parent_ancestors:
        for anc in first_parent_ancestors:
            anc_lower = anc.strip().lower()
            if anc_lower in by_sha:
                matched = by_sha[anc_lower]
                return SnapshotSelection(
                    commit_sha=matched["commit_sha"],
                    strategy="newest_cached_ancestor",
                    compatible_count=len(compatible),
                    total_candidates=total_candidates,
                    matched_snapshot=matched,
                )

    # 4. Shallow-clone / unavailable-history fallback: newest compatible retained snapshot.
    if norm_mb is None or (is_shallow and (not first_parent_ancestors or history_truncated)):
        newest = compatible[0]
        return SnapshotSelection(
            commit_sha=newest["commit_sha"],
            strategy="shallow_clone_fallback",
            compatible_count=len(compatible),
            total_candidates=total_candidates,
            matched_snapshot=newest,
        )

    # 3. Stale branch strictly older than all retained snapshots: oldest compatible retained snapshot.
    oldest = compatible[-1]
    return SnapshotSelection(
        commit_sha=oldest["commit_sha"],
        strategy="oldest_compatible_retained",
        compatible_count=len(compatible),
        total_candidates=total_candidates,
        matched_snapshot=oldest,
    )


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Disable urllib automatic redirect following so 302 presigned redirects are validated and stripped manually."""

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


def _pull_state_path(eidos_dir: Path) -> Path:
    return eidos_dir / ".cache" / _PULL_STATE_FILENAME


def _load_pull_state(eidos_dir: Path) -> dict[str, Any]:
    """Read local ``eidos/.cache/remote_pull_state.json`` safely without following symlinks."""
    state_path = _pull_state_path(eidos_dir)
    try:
        validated = validate_contained_path(state_path, root=eidos_dir, require_contained=True)
    except ValueError:
        return {}
    if not validated.is_file():
        return {}
    try:
        raw = validated.read_bytes()
        if len(raw) > 65536:
            return {}
        parsed = orjson.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (OSError, orjson.JSONDecodeError, ValueError):
        return {}


def _save_pull_state(
    eidos_dir: Path,
    *,
    meta: SnapshotMetadata,
    repo_id: int,
    remote_url: str,
    selection_strategy: str,
) -> None:
    """Atomically persist non-secret pull metadata for subsequent ``If-None-Match`` conditional requests."""
    payload = {
        "etag": meta.etag,
        "uncompressed_sha256": meta.uncompressed_sha256,
        "wire_sha256": meta.wire_sha256,
        "uncompressed_bytes": meta.uncompressed_bytes,
        "commit_sha": meta.commit_sha,
        "branch": meta.branch,
        "repo_id": repo_id,
        "remote_url": remote_url,
        "schema_version": meta.schema_version,
        "embedding_schema_version": meta.embedding_schema_version,
        "has_embeddings": meta.has_embeddings,
        "encoding": meta.encoding,
        "selection_strategy": selection_strategy,
        "pulled_at": datetime.now(UTC).isoformat(),
    }
    text = orjson.dumps(payload, option=orjson.OPT_INDENT_2 | orjson.OPT_SORT_KEYS).decode("utf-8") + "\n"
    safe_write_text(_pull_state_path(eidos_dir), text, root=eidos_dir)


def _resolve_local_etag_for_request(
    eidos_dir: Path,
    db_path: Path,
    *,
    repo_id: int,
    schema_version: str,
    force: bool,
) -> str | None:
    """Return a quoted ``If-None-Match`` ETag when ``index.db`` exists and matches ``(repo_id, schema_version)``."""
    if force or not db_path.is_file():
        return None
    state = _load_pull_state(eidos_dir)
    if state.get("repo_id") != repo_id:
        return None
    if str(state.get("schema_version") or "") != schema_version:
        return None
    sha256 = str(state.get("uncompressed_sha256") or "").strip().lower()
    if _HEX_SHA256_RE.fullmatch(sha256):
        return f'"{sha256}"'
    raw_etag = str(state.get("etag") or "").strip()
    if raw_etag.startswith('"') and raw_etag.endswith('"') and _HEX_SHA256_RE.fullmatch(raw_etag[1:-1]):
        return raw_etag
    return None


def _stream_verify_and_decompress_to_file(
    stream: Any,
    *,
    out_fh: Any,
    meta: SnapshotMetadata,
    declared_content_length: int | None,
    max_wire_bytes: int,
    max_uncompressed_bytes: int,
    secret_token: str | None = None,
) -> tuple[int, int]:
    """Stream-download, verify wire SHA-256, decompress with bomb protection, and verify uncompressed SHA-256/magic."""
    if declared_content_length is not None and declared_content_length > max_wire_bytes:
        raise SnapshotIntegrityError(
            f"Remote snapshot Content-Length ({declared_content_length} bytes) exceeds max_wire_bytes ({max_wire_bytes})."
        )
    if meta.uncompressed_bytes > max_uncompressed_bytes:
        raise SnapshotIntegrityError(
            f"Remote snapshot uncompressed size ({meta.uncompressed_bytes} bytes) exceeds max_uncompressed_bytes ({max_uncompressed_bytes})."
        )

    uncompressed_limit = min(meta.uncompressed_bytes, max_uncompressed_bytes)
    wire_hasher = hashlib.sha256()
    raw_hasher = hashlib.sha256()
    wire_bytes = 0
    raw_bytes = 0
    header_buf = bytearray()

    def _read_next_chunk() -> bytes:
        try:
            return bytes(stream.read(_READ_CHUNK_SIZE))
        except (http.client.HTTPException, TimeoutError, OSError) as exc:
            detail = _redact_secret(str(exc), secret_token)
            raise RemotePullError(f"Snapshot download interrupted while reading stream: {detail}") from exc

    def _emit_raw(piece: bytes) -> None:
        nonlocal raw_bytes
        if not piece:
            return
        raw_bytes += len(piece)
        if raw_bytes > uncompressed_limit:
            raise SnapshotIntegrityError(
                f"Decompressed snapshot exceeds expected uncompressed size ({meta.uncompressed_bytes} bytes); "
                "aborting potential decompression bomb."
            )
        if len(header_buf) < len(_SQLITE_MAGIC):
            need = len(_SQLITE_MAGIC) - len(header_buf)
            header_buf.extend(piece[:need])
            if len(header_buf) == len(_SQLITE_MAGIC) and bytes(header_buf) != _SQLITE_MAGIC:
                raise SnapshotIntegrityError("Decompressed snapshot does not start with valid SQLite 3 magic header.")
        raw_hasher.update(piece)
        out_fh.write(piece)

    if meta.encoding == "zstd":
        zstd_mod = _get_zstd_module()
        if zstd_mod is None:
            raise SnapshotIntegrityError(
                "Server returned zstd-encoded snapshot, but compression.zstd is unavailable on this Python runtime."
            )
        zstd_err_cls = getattr(zstd_mod, "ZstdError", Exception)
        decomp = zstd_mod.ZstdDecompressor()
        member_has_input = False
        saw_complete_frame = False
        try:
            while True:
                chunk = _read_next_chunk()
                if not chunk:
                    break
                wire_bytes += len(chunk)
                if wire_bytes > max_wire_bytes:
                    raise SnapshotIntegrityError(
                        f"Snapshot wire stream exceeded maximum allowed size ({max_wire_bytes} bytes)."
                    )
                wire_hasher.update(chunk)
                pending = chunk
                while pending:
                    member_has_input = True
                    remaining = uncompressed_limit - raw_bytes
                    step_max = min(_DECOMPRESS_CHUNK_SIZE, remaining + 1)
                    piece = decomp.decompress(pending, max_length=step_max)
                    _emit_raw(piece)
                    while not decomp.needs_input and not decomp.eof:
                        remaining = uncompressed_limit - raw_bytes
                        step_max = min(_DECOMPRESS_CHUNK_SIZE, remaining + 1)
                        piece = decomp.decompress(b"", max_length=step_max)
                        _emit_raw(piece)
                        if not piece and not decomp.eof and not decomp.needs_input:
                            break
                    if decomp.eof:
                        saw_complete_frame = True
                        pending = decomp.unused_data
                        decomp = zstd_mod.ZstdDecompressor()
                        member_has_input = False
                    else:
                        pending = b""
        except RemotePullError:
            raise
        except (zstd_err_cls, EOFError, ValueError) as exc:
            raise SnapshotIntegrityError(f"Corrupt zstd snapshot stream: {exc}") from exc

        if wire_bytes == 0 or member_has_input or not saw_complete_frame:
            raise SnapshotIntegrityError("Truncated or incomplete zstd snapshot stream.")
    elif meta.encoding == "gzip":
        gz_decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
        member_has_input = False
        saw_complete_member = False
        try:
            while True:
                chunk = _read_next_chunk()
                if not chunk:
                    break
                wire_bytes += len(chunk)
                if wire_bytes > max_wire_bytes:
                    raise SnapshotIntegrityError(
                        f"Snapshot wire stream exceeded maximum allowed size ({max_wire_bytes} bytes)."
                    )
                wire_hasher.update(chunk)
                pending = chunk
                while pending:
                    member_has_input = True
                    remaining = uncompressed_limit - raw_bytes
                    step_max = min(_DECOMPRESS_CHUNK_SIZE, remaining + 1)
                    piece = gz_decomp.decompress(pending, step_max)
                    _emit_raw(piece)
                    if gz_decomp.eof:
                        saw_complete_member = True
                        pending = gz_decomp.unused_data
                        gz_decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
                        member_has_input = False
                    else:
                        pending = gz_decomp.unconsumed_tail
        except RemotePullError:
            raise
        except zlib.error as exc:
            raise SnapshotIntegrityError(f"Corrupt gzip snapshot stream: {exc}") from exc

        if wire_bytes == 0 or member_has_input or not saw_complete_member:
            raise SnapshotIntegrityError("Truncated or incomplete gzip snapshot stream.")
    else:
        raise SnapshotIntegrityError(f"Unsupported snapshot encoding '{meta.encoding}'.")

    if declared_content_length is not None and wire_bytes != declared_content_length:
        raise SnapshotIntegrityError(
            f"Snapshot wire stream size mismatch: expected {declared_content_length} bytes, received {wire_bytes}."
        )

    actual_wire_sha = wire_hasher.hexdigest()
    if not hmac.compare_digest(actual_wire_sha, meta.wire_sha256):
        raise SnapshotIntegrityError(
            f"Snapshot wire SHA-256 mismatch: expected {meta.wire_sha256}, got {actual_wire_sha}."
        )

    if len(header_buf) < len(_SQLITE_MAGIC) or bytes(header_buf) != _SQLITE_MAGIC:
        raise SnapshotIntegrityError("Decompressed snapshot is truncated or missing SQLite 3 magic header.")

    if raw_bytes != meta.uncompressed_bytes:
        raise SnapshotIntegrityError(
            f"Decompressed snapshot size mismatch: expected {meta.uncompressed_bytes} bytes, got {raw_bytes}."
        )

    actual_raw_sha = raw_hasher.hexdigest()
    if not hmac.compare_digest(actual_raw_sha, meta.uncompressed_sha256):
        raise SnapshotIntegrityError(
            f"Decompressed snapshot SHA-256 mismatch: expected {meta.uncompressed_sha256}, got {actual_raw_sha}."
        )

    out_fh.flush()
    with contextlib.suppress(OSError):
        os.fsync(out_fh.fileno())
    return wire_bytes, raw_bytes


def _verify_staged_sqlite_snapshot(
    staged_db: Path,
    *,
    eidos_dir: Path,
    expected_schema_version: str,
) -> None:
    """Validate staged SQLite DB via ``open_validated_cache_connection`` (``PRAGMA quick_check`` + ``SCHEMA_VERSION``)."""
    try:
        conn = open_validated_cache_connection(
            staged_db,
            containment_root=eidos_dir,
            read_only=True,
            require_current_schema=False,
        )
    except (sqlite3.Error, OSError, ValueError) as exc:
        raise SnapshotIntegrityError(f"Staged SQLite snapshot could not be opened: {exc}") from exc

    try:
        qc_rows = conn.execute("PRAGMA quick_check;").fetchall()
        if not qc_rows or any(str(row[0]).strip().lower() != "ok" for row in qc_rows):
            raise SnapshotIntegrityError(f"Staged SQLite snapshot failed PRAGMA quick_check: {qc_rows!r}")
        tables = {
            str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table';").fetchall()
        }
        missing_tables = sorted(_REQUIRED_CORE_TABLES - tables)
        if missing_tables:
            raise SnapshotIntegrityError(
                f"Staged SQLite snapshot is missing required Eidos index tables: {', '.join(missing_tables)}."
            )
        db_schema = _read_metadata_value_safe(conn, "schema_version")
        if db_schema != expected_schema_version:
            raise SnapshotIntegrityError(
                f"Staged SQLite snapshot schema_version '{db_schema}' does not match local '{expected_schema_version}'."
            )
    except SnapshotIntegrityError:
        raise
    except sqlite3.Error as exc:
        raise SnapshotIntegrityError(f"Staged SQLite snapshot integrity check failed: {exc}") from exc
    finally:
        with contextlib.suppress(sqlite3.Error):
            conn.close()


def _close_cached_singleton_for_eidos_dir(eidos_dir: Path) -> None:
    """Close any in-process cached ArchitecturalIndex handle for ``eidos_dir`` before replacing ``index.db``."""
    resolved_key = eidos_dir.resolve()
    existing = None
    with _INDEX_LOCK:
        existing = _INDEX_INSTANCES.pop(resolved_key, None)
    if existing is not None:
        with contextlib.suppress(OSError, sqlite3.Error, ValueError):
            existing.close()


def _unlink_sqlite_sidecars(target_db: Path, *, eidos_dir: Path) -> None:
    """Remove stale ``-wal``, ``-shm``, and ``-journal`` sidecars via ``safe_unlink``."""
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(f"{target_db}{suffix}")
        with contextlib.suppress(OSError, ValueError):
            safe_unlink(sidecar, root=eidos_dir, missing_ok=True)


def _atomic_install_snapshot(
    staged_db: Path,
    *,
    target_db: Path,
    eidos_dir: Path,
    meta: SnapshotMetadata,
    repo_id: int,
    remote_url: str,
    selection_strategy: str,
) -> None:
    """Atomically install verified ``staged_db`` over ``eidos/.cache/index.db`` under advisory DB lock."""
    _close_cached_singleton_for_eidos_dir(eidos_dir)
    with _advisory_db_lock(target_db, non_blocking=False, notify_wait=True):
        validated_target = validate_cache_db(target_db, containment_root=eidos_dir).resolved_path
        _unlink_sqlite_sidecars(validated_target, eidos_dir=eidos_dir)
        os.replace(staged_db, validated_target)
        _unlink_sqlite_sidecars(validated_target, eidos_dir=eidos_dir)
        _save_pull_state(
            eidos_dir,
            meta=meta,
            repo_id=repo_id,
            remote_url=remote_url,
            selection_strategy=selection_strategy,
        )


def _allocate_staged_temp_file(cache_dir: Path) -> tuple[Path, int]:
    """Create a unique exclusive temporary file inside ``cache_dir`` without following symlinks."""
    open_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    for _ in range(32):
        cand = cache_dir / f".index.db.pull.{secrets.token_hex(8)}.tmp"
        try:
            fd = os.open(str(cand), open_flags, 0o600)
            return cand, fd
        except FileExistsError:
            continue
    raise RemotePullError(f"Could not allocate temporary staging file in '{cache_dir}'.")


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
        retry_after = _header_get(headers, "Retry-After")
        suffix = f" (Retry-After: {retry_after}s)" if retry_after else ""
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
        meta = _parse_snapshot_headers(headers, requested_encoding=settings.encoding, require_download_fields=False)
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
        meta = _parse_snapshot_headers(headers, requested_encoding=settings.encoding, require_download_fields=True)
        if meta.repo_id is not None and meta.repo_id != settings.repo_id:
            _close_http_stream(stream)
            raise SnapshotIntegrityError(
                f"Remote snapshot X-Eidos-Repo-Id '{meta.repo_id}' does not match requested repo_id '{settings.repo_id}'."
            )
        if meta.schema_version != expected_schema_version:
            _close_http_stream(stream)
            raise SnapshotIntegrityError(
                f"Remote snapshot schema_version '{meta.schema_version}' does not match local '{expected_schema_version}'."
            )
        return "stream", stream, meta, headers, None, False

    if status in _REDIRECT_STATUS_CODES:
        # Preserve authoritative X-Eidos-* verification headers from the initial api-index 302 response!
        api_meta = _parse_snapshot_headers(headers, requested_encoding=settings.encoding, require_download_fields=True)
        if api_meta.repo_id is not None and api_meta.repo_id != settings.repo_id:
            _close_http_stream(stream)
            raise SnapshotIntegrityError(
                f"Remote snapshot X-Eidos-Repo-Id '{api_meta.repo_id}' does not match requested repo_id '{settings.repo_id}'."
            )
        if api_meta.schema_version != expected_schema_version:
            _close_http_stream(stream)
            raise SnapshotIntegrityError(
                f"Remote snapshot schema_version '{api_meta.schema_version}' does not match local '{expected_schema_version}'."
            )

        redirect_count = 0
        redirect_headers = headers
        redirect_stream = stream
        while True:
            location = _header_get(redirect_headers, "Location")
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


def _run_optional_post_pull_sync(
    repo_root: Path,
    eidos_dir: Path,
    *,
    no_sync: bool,
    open_index_fn: Callable[[], Any] | None,
) -> tuple[bool, dict[str, Any] | None]:
    """Run fast incremental ``sync_index`` after installing or confirming ``304`` unless ``--no-sync``."""
    if no_sync:
        return False, None
    idx = (
        open_index_fn()
        if open_index_fn is not None
        else get_architectural_index(repo_root=repo_root, eidos_dir=eidos_dir)
    )
    stats = idx.sync(force=False)
    return True, {
        "was_clean": bool(stats.was_clean),
        "duration_ms": round(float(stats.duration_ms), 2),
        "indexed_new": int(stats.indexed_new),
        "updated_modified": int(stats.updated_modified),
        "pruned_deleted": int(stats.pruned_deleted),
        "total_specs_scanned": int(stats.total_specs_scanned),
    }


def pull_remote_index(
    repo_root: Path,
    eidos_dir: Path,
    *,
    repo_config: EidosConfig | None = None,
    url: str | None = None,
    repo_id: int | None = None,
    branch: str | None = None,
    sha: str | None = None,
    encoding: str | None = None,
    token_env: str | None = None,
    force: bool = False,
    no_sync: bool = False,
    env: Mapping[str, str] | None = None,
    timeout_seconds: float = DEFAULT_HTTP_TIMEOUT_SECONDS,
    max_wire_bytes: int = DEFAULT_MAX_WIRE_BYTES,
    max_uncompressed_bytes: int = DEFAULT_MAX_UNCOMPRESSED_BYTES,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    open_index_fn: Callable[[], Any] | None = None,
    opener: urllib.request.OpenerDirector | None = None,
) -> RemotePullResult:
    """Pull a verified prebuilt SQLite index snapshot from ``api-index`` and optionally sync local edits."""
    t0 = time.perf_counter()
    raw_eidos = Path(eidos_dir)
    validated_db = validate_cache_db(raw_eidos / ".cache" / "index.db", containment_root=raw_eidos)
    resolved_root = Path(repo_root).resolve()
    resolved_eidos = raw_eidos.resolve()
    db_path = validated_db.resolved_path

    cfg = (
        repo_config
        if repo_config is not None
        else load_repo_config(eidos_dir=resolved_eidos, repo_root=resolved_root, env=env)
    )
    settings = resolve_remote_pull_settings(
        cfg,
        url=url,
        repo_id=repo_id,
        token_env=token_env,
        encoding=encoding,
        env=env,
        timeout_seconds=timeout_seconds,
    )

    validated_branch = _validate_branch_param(branch) if branch is not None else None
    explicit_sha = _validate_sha_param(sha) if sha is not None else None
    local_schema_version = SCHEMA_VERSION

    git_ctx = (
        LocalGitContext(
            git_root=None,
            default_branch=validated_branch,
            base_ref=None,
            head_sha=None,
            merge_base=None,
        )
        if explicit_sha is not None
        else resolve_local_git_context(
            resolved_root,
            branch=validated_branch,
            base_ref_hint=cfg.drift.base_ref,
        )
    )

    if explicit_sha is not None:
        initial_sha = explicit_sha
        selection_strategy = "explicit_sha"
    elif git_ctx.merge_base is not None:
        initial_sha = git_ctx.merge_base
        selection_strategy = "exact_match"
    else:
        initial_sha = "latest"
        selection_strategy = "shallow_clone_fallback"

    if_none_match = _resolve_local_etag_for_request(
        resolved_eidos,
        db_path,
        repo_id=settings.repo_id,
        schema_version=local_schema_version,
        force=force,
    )

    http_opener = opener if opener is not None else _build_no_redirect_opener()

    current_sha = initial_sha
    current_branch = validated_branch
    attempted_shas: set[str] = set()
    max_attempts = 3

    for _attempt in range(max_attempts):
        attempted_shas.add(current_sha.lower())
        request_url = _build_snapshot_url(
            settings.remote_url,
            repo_id=settings.repo_id,
            sha=current_sha,
            schema_version=local_schema_version,
            encoding=settings.encoding,
            branch=current_branch,
        )

        kind, stream, meta, resp_headers, err_payload, redirected = _download_with_manual_redirects(
            http_opener,
            initial_url=request_url,
            settings=settings,
            if_none_match=if_none_match,
            max_redirects=max_redirects,
            expected_schema_version=local_schema_version,
        )

        if kind == "not_modified":
            assert meta is not None
            prev_state = _load_pull_state(resolved_eidos)
            eff_commit = meta.commit_sha or str(prev_state.get("commit_sha") or "") or None
            eff_branch = (
                meta.branch or str(prev_state.get("branch") or "") or validated_branch or git_ctx.default_branch
            )
            eff_etag = meta.etag or if_none_match
            eff_sha256 = meta.uncompressed_sha256 or str(prev_state.get("uncompressed_sha256") or "") or None
            eff_wire_sha = meta.wire_sha256 or str(prev_state.get("wire_sha256") or "") or None
            eff_uncomp_bytes = meta.uncompressed_bytes or (
                int(prev_state["uncompressed_bytes"]) if isinstance(prev_state.get("uncompressed_bytes"), int) else None
            )
            eff_emb_ver = meta.embedding_schema_version or str(prev_state.get("embedding_schema_version") or "")
            eff_has_emb = meta.has_embeddings or bool(prev_state.get("has_embeddings", False))
            synced, sync_stats = _run_optional_post_pull_sync(
                resolved_root,
                resolved_eidos,
                no_sync=no_sync,
                open_index_fn=open_index_fn,
            )
            return RemotePullResult(
                status="not_modified",
                db_path=str(db_path),
                remote_url=settings.remote_url,
                repo_id=settings.repo_id,
                requested_sha=initial_sha,
                selected_sha=current_sha,
                selection_strategy=selection_strategy,
                branch=eff_branch,
                commit_sha=eff_commit,
                schema_version=local_schema_version,
                embedding_schema_version=eff_emb_ver,
                has_embeddings=eff_has_emb,
                encoding=settings.encoding,
                encoding_fallback_reason=settings.encoding_fallback_reason,
                etag=eff_etag,
                uncompressed_sha256=eff_sha256,
                wire_sha256=eff_wire_sha,
                uncompressed_bytes=eff_uncomp_bytes,
                wire_bytes=0,
                redirected=False,
                skipped_reason=None,
                synced=synced,
                sync_stats=sync_stats,
                duration_ms=(time.perf_counter() - t0) * 1000.0,
            )

        if kind == "stream":
            assert stream is not None and meta is not None
            cache_dir = safe_mkdir(db_path.parent, root=resolved_eidos)
            declared_len = _parse_content_length(resp_headers)
            staged_path: Path | None = None
            try:
                staged_path, fd = _allocate_staged_temp_file(cache_dir)
                with os.fdopen(fd, "wb") as out_fh:
                    wire_bytes, raw_bytes = _stream_verify_and_decompress_to_file(
                        stream,
                        out_fh=out_fh,
                        meta=meta,
                        declared_content_length=declared_len,
                        max_wire_bytes=max_wire_bytes,
                        max_uncompressed_bytes=max_uncompressed_bytes,
                        secret_token=settings.token,
                    )
                _verify_staged_sqlite_snapshot(
                    staged_path,
                    eidos_dir=resolved_eidos,
                    expected_schema_version=local_schema_version,
                )
                _atomic_install_snapshot(
                    staged_path,
                    target_db=db_path,
                    eidos_dir=resolved_eidos,
                    meta=meta,
                    repo_id=settings.repo_id,
                    remote_url=settings.remote_url,
                    selection_strategy=selection_strategy,
                )
                staged_path = None
            finally:
                _close_http_stream(stream)
                if staged_path is not None:
                    with contextlib.suppress(OSError, ValueError):
                        safe_unlink(staged_path, root=resolved_eidos, missing_ok=True)

            synced, sync_stats = _run_optional_post_pull_sync(
                resolved_root,
                resolved_eidos,
                no_sync=no_sync,
                open_index_fn=open_index_fn,
            )
            return RemotePullResult(
                status="pulled",
                db_path=str(db_path),
                remote_url=settings.remote_url,
                repo_id=settings.repo_id,
                requested_sha=initial_sha,
                selected_sha=meta.commit_sha or current_sha,
                selection_strategy=selection_strategy,
                branch=meta.branch or validated_branch or git_ctx.default_branch,
                commit_sha=meta.commit_sha or current_sha,
                schema_version=meta.schema_version,
                embedding_schema_version=meta.embedding_schema_version,
                has_embeddings=meta.has_embeddings,
                encoding=meta.encoding,
                encoding_fallback_reason=settings.encoding_fallback_reason,
                etag=meta.etag,
                uncompressed_sha256=meta.uncompressed_sha256,
                wire_sha256=meta.wire_sha256,
                uncompressed_bytes=raw_bytes,
                wire_bytes=wire_bytes,
                redirected=redirected,
                skipped_reason=None,
                synced=synced,
                sync_stats=sync_stats,
                duration_ms=(time.perf_counter() - t0) * 1000.0,
            )

        # kind == "not_found"
        err_dict = err_payload or {}
        avail_raw = err_dict.get("available_snapshots")
        available_snapshots: list[dict[str, Any]] | None
        if isinstance(avail_raw, list):
            available_snapshots = [entry for entry in avail_raw if isinstance(entry, dict)]
        else:
            available_snapshots = _fetch_available_snapshots_from_repos_endpoint(http_opener, settings)

        if available_snapshots is None:
            detail = _redact_secret(str(err_dict.get("error") or "Repository or snapshot not found."), settings.token)
            raise RemotePullError(f"Remote snapshot pull failed (HTTP 404): {detail}")

        # Explicit pinned hex SHA missing on server: distinguish incompatible schema skip vs missing commit.
        if explicit_sha is not None and explicit_sha != "latest":
            compatible_exists = any(
                str(item.get("schema_version") or "").strip() == local_schema_version for item in available_snapshots
            )
            if not compatible_exists:
                synced, sync_stats = _run_optional_post_pull_sync(
                    resolved_root,
                    resolved_eidos,
                    no_sync=no_sync,
                    open_index_fn=open_index_fn,
                )
                return RemotePullResult(
                    status="skipped",
                    db_path=str(db_path),
                    remote_url=settings.remote_url,
                    repo_id=settings.repo_id,
                    requested_sha=initial_sha,
                    selected_sha=None,
                    selection_strategy="no_compatible_schema",
                    branch=validated_branch,
                    commit_sha=None,
                    schema_version=local_schema_version,
                    embedding_schema_version="",
                    has_embeddings=False,
                    encoding=settings.encoding,
                    encoding_fallback_reason=settings.encoding_fallback_reason,
                    etag=None,
                    uncompressed_sha256=None,
                    wire_sha256=None,
                    uncompressed_bytes=None,
                    wire_bytes=None,
                    redirected=False,
                    skipped_reason=(
                        f"No compatible remote snapshot found for schema_version '{local_schema_version}'."
                    ),
                    synced=synced,
                    sync_stats=sync_stats,
                    duration_ms=(time.perf_counter() - t0) * 1000.0,
                )
            detail = _redact_secret(str(err_dict.get("error") or "Snapshot not found."), settings.token)
            raise RemotePullError(
                f"Requested snapshot SHA '{explicit_sha}' (schema_version='{local_schema_version}') not found: {detail}"
            )

        selection = select_closest_snapshot(
            available_snapshots,
            schema_version=local_schema_version,
            merge_base=git_ctx.merge_base,
            first_parent_ancestors=git_ctx.first_parent_ancestors,
            is_shallow=git_ctx.is_shallow,
            history_truncated=git_ctx.history_truncated,
            exclude_shas=sorted(attempted_shas),
        )
        if selection.commit_sha is None:
            reason = (
                "No retained snapshots are available on the remote server."
                if selection.total_candidates == 0
                else f"No compatible remote snapshot found for schema_version '{local_schema_version}' "
                f"({selection.total_candidates} incompatible candidate(s) skipped)."
            )
            synced, sync_stats = _run_optional_post_pull_sync(
                resolved_root,
                resolved_eidos,
                no_sync=no_sync,
                open_index_fn=open_index_fn,
            )
            return RemotePullResult(
                status="skipped",
                db_path=str(db_path),
                remote_url=settings.remote_url,
                repo_id=settings.repo_id,
                requested_sha=initial_sha,
                selected_sha=None,
                selection_strategy=selection.strategy,
                branch=validated_branch or git_ctx.default_branch,
                commit_sha=None,
                schema_version=local_schema_version,
                embedding_schema_version="",
                has_embeddings=False,
                encoding=settings.encoding,
                encoding_fallback_reason=settings.encoding_fallback_reason,
                etag=None,
                uncompressed_sha256=None,
                wire_sha256=None,
                uncompressed_bytes=None,
                wire_bytes=None,
                redirected=False,
                skipped_reason=reason,
                synced=synced,
                sync_stats=sync_stats,
                duration_ms=(time.perf_counter() - t0) * 1000.0,
            )

        current_sha = selection.commit_sha
        selection_strategy = selection.strategy
        # Pinned fallback SHA resolves across branches per CTR-API-INDEX step 4.
        current_branch = None

    raise RemotePullError("Unable to pull a healthy compatible snapshot after retrying available fallback candidates.")
