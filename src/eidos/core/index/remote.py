"""Read-only remote Eidos index snapshot pull and cold auto-seed client (CMP-REMOTE-INDEX-CLIENT).

Uses Python stdlib only (``urllib.request``, ``gzip``, Python 3.14+ ``compression.zstd``, ``hashlib``,
``sqlite3``) plus ``safe_fs`` atomic/symlink-contained filesystem primitives so ``eidos-ai`` requires
zero extra HTTP client dependencies while negotiating compressed snapshots, verifying wire and
uncompressed SHA-256 digests, validating untrusted SQLite integrity/schema with ``trusted_schema=OFF``,
and installing ``eidos/.cache/index.db`` safely under ``index.db.lock``.
"""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import http.client
import io
import logging
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import orjson

from eidos.core.index.graph.storage import (
    EMBEDDING_SCHEMA_VERSION,
    SCHEMA_VERSION,
    _advisory_db_lock,
    _is_memory_db_path,
)
from eidos.core.workspace.safe_fs import safe_mkdir, safe_unlink, safe_write_bytes
from eidos.core.workspace.workspace_context import validate_contained_path

_logger = logging.getLogger(__name__)

DEFAULT_SNAPSHOT_MAX_UNCOMPRESSED_BYTES = 512 * 1024 * 1024
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_COMMIT_SHA_RE = re.compile(r"^(?:latest|[0-9a-fA-F]{7,64})$")
_CHUNK_SIZE = 256 * 1024
_ALLOWED_VIRTUAL_TABLES: frozenset[str] = frozenset({"specs_fts", "file_tokens_fts"})
_SQL_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_SQL_LINE_COMMENT_RE = re.compile(r"--[^\n]*")
_SQL_VIRTUAL_RE = re.compile(r"\bVIRTUAL\b")
_SQL_USING_FTS5_RE = re.compile(
    r'^CREATE VIRTUAL TABLE (?:IF NOT EXISTS )?["`\[]?(?:SPECS_FTS|FILE_TOKENS_FTS)["`\]]?\s+USING\s+FTS5\b'
)


class RemoteIndexError(RuntimeError):
    """Raised when an explicit remote index snapshot pull fails validation or transport."""


class _NoCrossOriginAuthRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Allow HTTP(S) redirects only, blocking HTTPS->HTTP downgrades, credentials, and cross-origin auth leaks."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        parsed_old = urllib.parse.urlparse(req.full_url)
        parsed_new = urllib.parse.urlparse(newurl)
        old_scheme = parsed_old.scheme.lower()
        new_scheme = parsed_new.scheme.lower()
        if new_scheme not in ("http", "https") or not parsed_new.netloc:
            raise RemoteIndexError("Blocked redirect to disallowed URL scheme.")
        if old_scheme == "https" and new_scheme == "http":
            raise RemoteIndexError("Blocked insecure HTTPS-to-HTTP redirect.")
        if parsed_new.username is not None or parsed_new.password is not None or "@" in parsed_new.netloc:
            raise RemoteIndexError("Blocked redirect to credential-bearing URL.")
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is None:
            return None
        if (old_scheme, parsed_old.netloc.lower()) != (new_scheme, parsed_new.netloc.lower()):
            new_req.remove_header("Authorization")
        return new_req


def _validate_http_url(url: str, *, label: str = "remote_url") -> str:
    cleaned = url.strip()
    if not cleaned or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise RemoteIndexError(f"Invalid {label}: URL must be non-empty without whitespace or control characters.")
    if "@" in cleaned:
        raise RemoteIndexError(f"Invalid {label}: embedded credentials in URL are forbidden.")
    if any(ch in cleaned for ch in ("?", "#", ";", "\\")):
        raise RemoteIndexError(
            f"Invalid {label}: query strings, fragments, path params, and backslashes are forbidden."
        )
    try:
        parsed = urllib.parse.urlparse(cleaned)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise RemoteIndexError(f"Invalid {label}: malformed URL ({exc}).") from exc
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise RemoteIndexError(f"Invalid {label}: embedded credentials in URL are forbidden.")
    if parsed.netloc.endswith(":"):
        raise RemoteIndexError(f"Invalid {label}: empty port specifier in URL.")
    if parsed.scheme.lower() not in ("http", "https") or not hostname:
        raise RemoteIndexError(f"Invalid {label}: expected http:// or https:// URL with a valid host.")
    if port is not None and not (1 <= port <= 65535):
        raise RemoteIndexError(f"Invalid {label}: port must be between 1 and 65535.")
    return cleaned.rstrip("/")


def _sanitize_bearer_token(token: str) -> str:
    cleaned = token.strip()
    if any(ch in cleaned for ch in ("\r", "\n", "\x00")):
        raise RemoteIndexError("Remote index auth token contains forbidden control characters.")
    return cleaned


def resolve_remote_index_token(env: Mapping[str, str] | None = None) -> str:
    """Return read-only remote index Bearer token from env (never read from eidos.yaml)."""
    source = os.environ if env is None else env
    for key in ("EIDOS_INDEX_REMOTE_TOKEN", "EIDOS_FACTORY_INDEX_TOKEN"):
        val = str(source.get(key) or "").strip()
        if val:
            return val
    return ""


def parse_git_remote_slug(remote_url: str) -> str | None:
    """Extract normalized lowercase ``owner/repo`` (or GitLab group path) from an HTTPS or SSH Git URL."""
    raw = remote_url.strip()
    if not raw:
        return None
    path_part = ""
    if "://" in raw:
        parsed = urllib.parse.urlparse(raw)
        path_part = parsed.path
    elif ":" in raw and "@" in raw.split(":", 1)[0]:
        path_part = raw.split(":", 1)[1]
    else:
        return None
    cleaned = path_part.strip().strip("/")
    if cleaned.endswith(".git"):
        cleaned = cleaned[:-4]
    if "/" not in cleaned:
        return None
    return cleaned.lower()


def _detect_git_origin_slug(repo_root: Path) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return parse_git_remote_slug(proc.stdout)


def open_remote_http_url(
    req: urllib.request.Request,
    *,
    timeout: float,
    urlopen_fn: Callable[..., Any] | None = None,
) -> Any:
    """Open an HTTP(S) request with redirect downgrade/credential/cross-origin auth protection."""
    if urlopen_fn is not None:
        return urlopen_fn(req, timeout=timeout)
    opener = urllib.request.build_opener(_NoCrossOriginAuthRedirectHandler)
    return opener.open(req, timeout=timeout)


def resolve_remote_repo_id(
    remote_url: str,
    *,
    repo_root: Path,
    configured_repo_id: int | None = None,
    token: str = "",
    timeout: float = 10.0,
    urlopen_fn: Callable[..., Any] | None = None,
) -> int | None:
    """Resolve the remote integer ``repo_id`` via explicit config or ``GET /v1/repos`` origin slug matching."""
    if configured_repo_id is not None:
        if isinstance(configured_repo_id, bool) or configured_repo_id < 1:
            raise RemoteIndexError(f"repo_id must be a positive integer, got {configured_repo_id!r}.")
        return int(configured_repo_id)

    base = _validate_http_url(remote_url)
    safe_tok = _sanitize_bearer_token(token)
    origin_slug = _detect_git_origin_slug(repo_root)
    if not origin_slug:
        return None

    headers = {"Accept": "application/json"}
    if safe_tok:
        headers["Authorization"] = f"Bearer {safe_tok}"
    req = urllib.request.Request(f"{base}/v1/repos", headers=headers, method="GET")
    try:
        with open_remote_http_url(req, timeout=timeout, urlopen_fn=urlopen_fn) as resp:
            raw = resp.read(2 * 1024 * 1024)
    except (urllib.error.URLError, http.client.HTTPException, OSError, TimeoutError, ValueError) as exc:
        raise RemoteIndexError(f"Failed to query {base}/v1/repos: {exc}") from exc

    try:
        payload = orjson.loads(raw)
    except orjson.JSONDecodeError as exc:
        raise RemoteIndexError(f"Invalid JSON returned from {base}/v1/repos.") from exc

    items = payload.get("items") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        return None
    for item in items:
        if not isinstance(item, dict):
            continue
        slug = str(item.get("slug") or "").strip().lower()
        rid = item.get("repo_id", item.get("id"))
        if slug == origin_slug and isinstance(rid, int) and not isinstance(rid, bool) and rid >= 1:
            return rid
    return None


def _preferred_snapshot_encoding() -> str:
    if sys.version_info >= (3, 14):
        try:
            from compression import zstd as _zstd  # noqa: F401

            return "zstd"
        except ImportError:  # pragma: no cover
            pass
    return "gzip"


def _decompress_snapshot_bounded(
    wire_bytes: bytes,
    *,
    encoding: str,
    max_bytes: int,
) -> tuple[bytes, str]:
    """Decompress ``wire_bytes`` enforcing ``max_bytes`` and returning ``(raw_bytes, sha256)``."""
    norm_enc = encoding.strip().lower()
    hasher = hashlib.sha256()
    out = bytearray()

    def _copy_stream(reader: Any) -> None:
        while True:
            chunk = reader.read(_CHUNK_SIZE)
            if not chunk:
                break
            if len(out) + len(chunk) > max_bytes:
                raise RemoteIndexError(f"Decompressed snapshot exceeds limit ({max_bytes} bytes).")
            out.extend(chunk)
            hasher.update(chunk)

    if norm_enc == "zstd":
        if sys.version_info < (3, 14):
            raise RemoteIndexError("Received zstd snapshot on Python < 3.14 without compression.zstd.")
        from compression import zstd

        try:
            with zstd.open(io.BytesIO(wire_bytes), "rb") as zf:
                _copy_stream(zf)
        except Exception as exc:
            if isinstance(exc, RemoteIndexError):
                raise
            raise RemoteIndexError(f"Failed to decompress zstd snapshot: {exc}") from exc
    elif norm_enc == "gzip":
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(wire_bytes), mode="rb") as gf:
                _copy_stream(gf)
        except (OSError, EOFError, zlib.error) as exc:
            raise RemoteIndexError(f"Failed to decompress gzip snapshot: {exc}") from exc
    else:
        raise RemoteIndexError(f"Unsupported snapshot encoding '{encoding}'.")

    return bytes(out), hasher.hexdigest()


def _normalize_sql_ddl(sql_txt: str) -> str:
    """Strip SQL block/line comments, collapse whitespace, and uppercase for DDL inspection."""
    no_block = _SQL_BLOCK_COMMENT_RE.sub(" ", sql_txt)
    no_line = _SQL_LINE_COMMENT_RE.sub(" ", no_block)
    return " ".join(no_line.split()).upper()


def _verify_sqlite_snapshot(db_file: Path) -> tuple[str, str]:
    """Validate staged SQLite integrity, schema safety (no triggers/views/unknown vtabs), and compatibility."""
    uri = f"{db_file.resolve().as_uri()}?mode=ro&immutable=1"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    except sqlite3.Error as exc:
        raise RemoteIndexError(f"Downloaded snapshot is not a readable SQLite database: {exc}") from exc
    with contextlib.closing(conn):
        try:
            conn.execute("PRAGMA trusted_schema = OFF;")
            conn.execute("PRAGMA query_only = ON;")

            unsafe_objects = conn.execute(
                "SELECT type, name FROM sqlite_master WHERE type NOT IN ('table', 'index');"
            ).fetchall()
            if unsafe_objects:
                raise RemoteIndexError(f"Downloaded snapshot contains forbidden SQLite objects: {unsafe_objects[:3]}.")

            table_rows = conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table';").fetchall()
            table_map = {str(name): str(sql or "") for name, sql in table_rows}
            for name, sql_txt in table_map.items():
                norm_sql = _normalize_sql_ddl(sql_txt)
                if _SQL_VIRTUAL_RE.search(norm_sql):
                    if name not in _ALLOWED_VIRTUAL_TABLES:
                        raise RemoteIndexError(f"Downloaded snapshot contains unexpected virtual table '{name}'.")
                    if not _SQL_USING_FTS5_RE.search(norm_sql):
                        raise RemoteIndexError(f"Downloaded snapshot virtual table '{name}' must use the FTS5 module.")

            if "metadata" not in table_map:
                raise RemoteIndexError("Downloaded snapshot is missing the 'metadata' table.")
            if "entities" not in table_map:
                raise RemoteIndexError("Downloaded snapshot is missing the 'entities' table.")

            qc = conn.execute("PRAGMA quick_check;").fetchone()
            if not qc or str(qc[0]).lower() != "ok":
                raise RemoteIndexError(f"SQLite quick_check failed on downloaded snapshot: {qc}")

            rows = dict(conn.execute("SELECT key, value FROM metadata;").fetchall())
            schema_ver = str(rows.get("schema_version") or "").strip()
            emb_ver = str(rows.get("embedding_schema_ver") or "").strip()
            if not schema_ver:
                raise RemoteIndexError("Downloaded snapshot is missing metadata['schema_version'].")
            if schema_ver != SCHEMA_VERSION and emb_ver != EMBEDDING_SCHEMA_VERSION:
                raise RemoteIndexError(
                    f"Incompatible snapshot schema '{schema_ver}' (expected '{SCHEMA_VERSION}') "
                    f"and embedding schema '{emb_ver}' (expected '{EMBEDDING_SCHEMA_VERSION}')."
                )
            return schema_ver, emb_ver
        except sqlite3.Error as exc:
            raise RemoteIndexError(f"SQLite verification failed on downloaded snapshot: {exc}") from exc


def _install_verified_snapshot_locked(
    unpacked_tmp: Path,
    raw_bytes: bytes,
    raw_db_path: Path,
    *,
    containment_root: Path | None,
    require_contained: bool,
    actual_sha: str,
    force: bool,
    only_if_missing: bool,
) -> tuple[bool, bool]:
    """Install verified snapshot into ``raw_db_path`` under ``_advisory_db_lock`` using online SQLite backup on live DBs.

    Returns ``(pulled, up_to_date)``.
    """
    validated_db = validate_contained_path(
        raw_db_path,
        root=containment_root,
        require_contained=require_contained,
        error_cls=RemoteIndexError,
    )
    write_root = containment_root or validated_db.parent
    with _advisory_db_lock(validated_db):
        validated_db = validate_contained_path(
            raw_db_path,
            root=containment_root,
            require_contained=require_contained,
            error_cls=RemoteIndexError,
        )
        if validated_db.is_dir():
            raise RemoteIndexError(f"Snapshot destination '{raw_db_path}' is a directory.")
        if validated_db.exists():
            if only_if_missing:
                return False, True
            if not force:
                wal_path = validated_db.with_name(f"{validated_db.name}-wal")
                wal_has_data = False
                with contextlib.suppress(OSError):
                    wal_has_data = wal_path.exists() and wal_path.stat().st_size > 0
                if not wal_has_data:
                    existing_sha = ""
                    try:
                        with open(validated_db, "rb") as ef:
                            eh = hashlib.sha256()
                            while True:
                                blk = ef.read(_CHUNK_SIZE)
                                if not blk:
                                    break
                                eh.update(blk)
                            existing_sha = eh.hexdigest()
                    except OSError:
                        existing_sha = ""
                    if existing_sha == actual_sha:
                        return False, True
            # Live WAL-safe online replacement without unlinking active -wal/-shm sidecars
            src_uri = f"{unpacked_tmp.resolve().as_uri()}?mode=ro&immutable=1"
            try:
                with (
                    contextlib.closing(sqlite3.connect(src_uri, uri=True, timeout=5.0)) as src_conn,
                    contextlib.closing(sqlite3.connect(str(validated_db), timeout=10.0)) as dst_conn,
                ):
                    src_conn.execute("PRAGMA trusted_schema = OFF;")
                    src_conn.backup(dst_conn)
                return True, False
            except sqlite3.DatabaseError:
                if not force:
                    raise
                for sidecar in (
                    validated_db,
                    validated_db.with_name(f"{validated_db.name}-wal"),
                    validated_db.with_name(f"{validated_db.name}-shm"),
                ):
                    safe_unlink(sidecar, root=write_root, missing_ok=True, error_cls=RemoteIndexError)
                safe_write_bytes(raw_db_path, raw_bytes, root=write_root, error_cls=RemoteIndexError)
                return True, False

        safe_write_bytes(raw_db_path, raw_bytes, root=write_root, error_cls=RemoteIndexError)
        return True, False


def _load_remote_index_settings(
    eidos_dir: Path, *, env: Mapping[str, str] | None = None
) -> tuple[str | None, int | None, bool]:
    from eidos.core.workspace.config import load_repo_config_with_errors

    cfg, _errs = load_repo_config_with_errors(eidos_dir=Path(eidos_dir).resolve(), env=env)
    return cfg.context.index.remote_url, cfg.context.index.repo_id, bool(cfg.context.index.auto_seed)


def pull_remote_index_snapshot(
    eidos_dir: Path,
    *,
    repo_root: Path | None = None,
    db_path: Path | None = None,
    remote_url: str | None = None,
    repo_id: int | None = None,
    sha: str = "latest",
    token: str | None = None,
    force: bool = False,
    only_if_missing: bool = False,
    timeout: float = 30.0,
    max_uncompressed_bytes: int = DEFAULT_SNAPSHOT_MAX_UNCOMPRESSED_BYTES,
    env: Mapping[str, str] | None = None,
    urlopen_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Download, verify (wire + uncompressed SHA-256 + SQLite check), and safely install a remote snapshot."""
    resolved_eidos = Path(eidos_dir).resolve()
    resolved_root = Path(repo_root).resolve() if repo_root is not None else resolved_eidos.parent

    cfg_url, cfg_repo_id, _auto_seed = _load_remote_index_settings(resolved_eidos, env=env)
    eff_url = remote_url if remote_url is not None else cfg_url
    if not eff_url:
        raise RemoteIndexError(
            "No remote index URL configured. Pass --remote-url or configure context.index.remote_url / EIDOS_FACTORY_URL."
        )
    base = _validate_http_url(eff_url)

    norm_sha = (sha or "latest").strip()
    if not _COMMIT_SHA_RE.fullmatch(norm_sha):
        raise RemoteIndexError(f"Invalid snapshot sha '{sha}'. Expected 'latest' or hex commit SHA.")

    eff_token = _sanitize_bearer_token(resolve_remote_index_token(env) if token is None else token)
    eff_repo_id = resolve_remote_repo_id(
        base,
        repo_root=resolved_root,
        configured_repo_id=repo_id if repo_id is not None else cfg_repo_id,
        token=eff_token,
        timeout=min(timeout, 15.0),
        urlopen_fn=urlopen_fn,
    )
    if eff_repo_id is None:
        raise RemoteIndexError(
            "Could not resolve remote repo_id. Pass --repo-id or set context.index.repo_id / EIDOS_FACTORY_REPO_ID."
        )

    raw_target_db = (resolved_eidos / ".cache" / "index.db") if db_path is None else Path(db_path)
    norm_raw_db = Path(
        os.path.normpath(str(raw_target_db if raw_target_db.is_absolute() else Path.cwd() / raw_target_db))
    )
    lexically_under_eidos = norm_raw_db == resolved_eidos or norm_raw_db.is_relative_to(resolved_eidos)
    if db_path is None or lexically_under_eidos:
        containment_root: Path | None = resolved_eidos
        require_contained = True
    else:
        containment_root = raw_target_db.parent
        require_contained = True
    target_db = validate_contained_path(
        raw_target_db,
        root=containment_root,
        require_contained=require_contained,
        error_cls=RemoteIndexError,
    )
    if target_db.is_dir():
        raise RemoteIndexError(f"Snapshot destination '{raw_target_db}' is a directory.")
    try:
        safe_mkdir(raw_target_db.parent, root=containment_root, error_cls=RemoteIndexError)
    except OSError as exc:
        raise RemoteIndexError(f"Unable to prepare cache directory '{raw_target_db.parent}': {exc}") from exc
    write_root = containment_root or target_db.parent
    req_encoding = _preferred_snapshot_encoding()
    qs = urllib.parse.urlencode({"sha": norm_sha, "encoding": req_encoding})
    snapshot_url = f"{base}/v1/repos/{eff_repo_id}/index-snapshot?{qs}"

    headers = {"Accept": "application/octet-stream"}
    if eff_token:
        headers["Authorization"] = f"Bearer {eff_token}"
    req = urllib.request.Request(snapshot_url, headers=headers, method="GET")

    nonce = f"{os.getpid()}.{secrets.token_hex(4)}"
    unpacked_tmp = target_db.with_name(f"index.db.unpacked.{nonce}.part")
    try:
        wire_buf = bytearray()
        wire_hasher = hashlib.sha256()
        try:
            with open_remote_http_url(req, timeout=timeout, urlopen_fn=urlopen_fn) as resp:
                resp_headers = {str(k).lower(): str(v).strip() for k, v in getattr(resp, "headers", {}).items()}
                while True:
                    chunk = resp.read(_CHUNK_SIZE)
                    if not chunk:
                        break
                    if len(wire_buf) + len(chunk) > max_uncompressed_bytes:
                        raise RemoteIndexError(f"Compressed snapshot exceeds limit ({max_uncompressed_bytes} bytes).")
                    wire_buf.extend(chunk)
                    wire_hasher.update(chunk)
        except urllib.error.HTTPError as exc:
            raise RemoteIndexError(f"Snapshot request failed with HTTP {exc.code} from {snapshot_url}.") from exc
        except (urllib.error.URLError, http.client.HTTPException, OSError, TimeoutError, ValueError) as exc:
            raise RemoteIndexError(f"Snapshot request failed for {snapshot_url}: {exc}") from exc

        wire_bytes = len(wire_buf)
        actual_wire_sha = wire_hasher.hexdigest()
        expected_wire_sha = resp_headers.get("x-eidos-snapshot-wire-sha256", "").lower()
        if expected_wire_sha and (not _SHA256_RE.fullmatch(expected_wire_sha) or actual_wire_sha != expected_wire_sha):
            raise RemoteIndexError(f"Wire SHA-256 mismatch: expected {expected_wire_sha}, got {actual_wire_sha}.")

        expected_sha = resp_headers.get("x-eidos-snapshot-sha256", "").lower()
        if not _SHA256_RE.fullmatch(expected_sha):
            raise RemoteIndexError("Snapshot response missing valid X-Eidos-Snapshot-Sha256 header.")

        actual_encoding = resp_headers.get("x-eidos-snapshot-encoding", req_encoding).lower()
        raw_bytes, actual_sha = _decompress_snapshot_bounded(
            bytes(wire_buf),
            encoding=actual_encoding,
            max_bytes=max_uncompressed_bytes,
        )
        uncompressed_bytes = len(raw_bytes)
        if actual_sha != expected_sha:
            raise RemoteIndexError(
                f"Uncompressed snapshot SHA-256 mismatch: expected {expected_sha}, got {actual_sha}."
            )

        try:
            safe_write_bytes(unpacked_tmp, raw_bytes, root=write_root, error_cls=RemoteIndexError)
            schema_ver, emb_ver = _verify_sqlite_snapshot(unpacked_tmp)
            commit_sha = resp_headers.get("x-eidos-commit-sha", norm_sha)
            pulled, up_to_date = _install_verified_snapshot_locked(
                unpacked_tmp,
                raw_bytes,
                raw_target_db,
                containment_root=containment_root,
                require_contained=require_contained,
                actual_sha=actual_sha,
                force=force,
                only_if_missing=only_if_missing,
            )
        except (OSError, sqlite3.Error) as exc:
            raise RemoteIndexError(f"Failed to install remote snapshot into '{target_db}': {exc}") from exc

        return {
            "pulled": pulled,
            "up_to_date": up_to_date,
            "repo_id": eff_repo_id,
            "commit_sha": commit_sha,
            "encoding": actual_encoding,
            "wire_bytes": wire_bytes,
            "uncompressed_bytes": uncompressed_bytes,
            "sha256": actual_sha,
            "schema_version": schema_ver,
            "embedding_schema_version": emb_ver,
            "db_path": str(target_db),
        }
    finally:
        with contextlib.suppress(OSError, RemoteIndexError):
            safe_unlink(unpacked_tmp, root=write_root, missing_ok=True, error_cls=RemoteIndexError)


def maybe_auto_seed_remote_snapshot(
    eidos_dir: Path,
    db_path: Path,
    *,
    repo_root: Path | None = None,
    timeout: float = 10.0,
    env: Mapping[str, str] | None = None,
    urlopen_fn: Callable[..., Any] | None = None,
) -> bool:
    """Fail-open cold auto-seed of ``db_path`` from configured ``context.index.remote_url``."""
    if _is_memory_db_path(db_path) or db_path.exists():
        return False
    try:
        remote_url, repo_id, auto_seed = _load_remote_index_settings(eidos_dir, env=env)
        if not remote_url or not auto_seed:
            return False
        res = pull_remote_index_snapshot(
            eidos_dir,
            repo_root=repo_root,
            db_path=db_path,
            remote_url=remote_url,
            repo_id=repo_id,
            sha="latest",
            only_if_missing=True,
            timeout=timeout,
            env=env,
            urlopen_fn=urlopen_fn,
        )
        return bool(res.get("pulled"))
    except Exception as exc:
        _logger.debug("Fail-open skipping remote index snapshot auto-seed for %s: %s", eidos_dir, exc)
        return False


__all__ = [
    "DEFAULT_SNAPSHOT_MAX_UNCOMPRESSED_BYTES",
    "RemoteIndexError",
    "maybe_auto_seed_remote_snapshot",
    "open_remote_http_url",
    "parse_git_remote_slug",
    "pull_remote_index_snapshot",
    "resolve_remote_index_token",
    "resolve_remote_repo_id",
]
