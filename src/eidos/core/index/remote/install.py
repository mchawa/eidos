"""Streaming verification, SQLite inspection, and atomic DB installation (CMP-REMOTE-SNAPSHOT-PULL).

Implements the storage and integrity verification stage of the external ``eidos-factory`` ``api-index``
wire contract (``CTR-API-INDEX``):
- Contained pull state JSON persistence (``eidos/.cache/remote_pull_state.json``) and ``If-None-Match`` ETag resolution.
- Single-pass streaming wire SHA-256 verification and bounded zstd/gzip decompression bomb protection.
- SQLite magic + ``PRAGMA quick_check`` + ``SCHEMA_VERSION`` inspection routed exclusively through
  ``storage_conn.py`` (``INV-SQLITE-CONNECT-CHOKEPOINT``) with guaranteed WAL sidecar cleanup.
- Advisory-locked atomic installation over ``eidos/.cache/index.db`` using ``safe_fs`` primitives
  (``INV-SAFE-FS-ATOMIC-WRITE-GUARDRAIL``) and ``close_cached_index``.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import http.client
import os
import secrets
import sqlite3
import zlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import orjson

import eidos.core.index.remote.config as _remote_config
from eidos.core.index.graph.graph_index import close_cached_index
from eidos.core.index.graph.storage import (
    _advisory_db_lock,
    _read_metadata_value_safe,
    open_validated_cache_connection,
    validate_cache_db,
)
from eidos.core.index.remote.config import (
    _DECOMPRESS_CHUNK_SIZE,
    _HEX_SHA256_RE,
    _PULL_STATE_FILENAME,
    _READ_CHUNK_SIZE,
    _REQUIRED_CORE_TABLES,
    _SQLITE_MAGIC,
    RemotePullError,
    SnapshotIntegrityError,
    SnapshotMetadata,
    _redact_secret,
)
from eidos.core.workspace.safe_fs import _replace_with_nt_readonly_retry, safe_unlink, safe_write_text
from eidos.core.workspace.workspace_context import validate_contained_path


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
        zstd_mod = _remote_config._get_zstd_module()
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


def _unlink_sqlite_sidecars(target_db: Path, *, eidos_dir: Path) -> None:
    """Remove stale ``-wal``, ``-shm``, and ``-journal`` sidecars via ``safe_unlink``."""
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(f"{target_db}{suffix}")
        with contextlib.suppress(OSError, ValueError):
            safe_unlink(sidecar, root=eidos_dir, missing_ok=True)


def _verify_staged_sqlite_snapshot(
    staged_db: Path,
    *,
    eidos_dir: Path,
    expected_schema_version: str,
) -> None:
    """Validate staged SQLite DB via ``open_validated_cache_connection`` (``PRAGMA quick_check`` + ``SCHEMA_VERSION``)."""
    conn: sqlite3.Connection | None = None
    try:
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
        if conn is not None:
            with contextlib.suppress(sqlite3.Error):
                conn.close()
        _unlink_sqlite_sidecars(staged_db, eidos_dir=eidos_dir)


def _atomic_install_snapshot(
    staged_db: Path,
    *,
    target_db: Path,
    eidos_dir: Path,
    meta: SnapshotMetadata,
    repo_id: int,
    remote_url: str,
    selection_strategy: str,
    skip_if_exists: bool = False,
) -> bool:
    """Atomically install verified ``staged_db`` over ``eidos/.cache/index.db`` under advisory DB lock.

    Returns ``True`` when the snapshot was installed, or ``False`` when ``skip_if_exists=True`` and
    ``target_db`` already exists under the advisory lock (leaving the existing DB untouched).
    """
    if not skip_if_exists:
        close_cached_index(eidos_dir)
    with _advisory_db_lock(target_db, non_blocking=False, notify_wait=True):
        validated_target = validate_cache_db(target_db, containment_root=eidos_dir).resolved_path
        if skip_if_exists and validated_target.is_file():
            return False
        _unlink_sqlite_sidecars(validated_target, eidos_dir=eidos_dir)
        _replace_with_nt_readonly_retry(staged_db, validated_target, existing_mode=None)
        _unlink_sqlite_sidecars(validated_target, eidos_dir=eidos_dir)
        _save_pull_state(
            eidos_dir,
            meta=meta,
            repo_id=repo_id,
            remote_url=remote_url,
            selection_strategy=selection_strategy,
        )
        return True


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
