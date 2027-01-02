"""Remote prebuilt SQLite index snapshot pull client (CMP-REMOTE-SNAPSHOT-PULL).

Implements the read-only snapshot pull client against the external ``eidos-factory`` ``api-index``
wire contract (``CTR-API-INDEX``):
- Precedence-ordered settings resolution (CLI flags > ``EIDOS_INDEX_REMOTE_*`` env > ``eidos/eidos.yaml``).
- Python 3.14+ stdlib ``compression.zstd`` with automatic ``gzip`` fallback on Python 3.11-3.13 or builds lacking ``_zstd``.
- Conditional ``If-None-Match`` / ``304 Not Modified`` caching.
- Manual ``302 Found`` presigned S3/RustFS redirect handling that strips ``Authorization`` and ``If-None-Match``,
  validates redirect targets (blocking HTTPS->HTTP downgrades, non-HTTP(S) schemes, credentials, C0/C1 control chars,
  and redirect loops), and preserves ``X-Eidos-*`` verification headers from the ``302`` response.
- Four-step Closest Merge-Base Snapshot Selection on ``404 Not Found`` (using ``available_snapshots`` from the ``404``
  JSON body with ``GET /v1/repos`` fallback), failing closed when all schema-compatible candidates vanish.
- Single-pass streaming wire SHA-256 verification, bounded decompression bomb protection, uncompressed SHA-256 & byte-size
  checks, SQLite magic + ``PRAGMA quick_check`` + ``SCHEMA_VERSION`` inspection via ``open_validated_cache_connection``
  (honoring ``INV-SQLITE-CONNECT-CHOKEPOINT``), advisory-locked atomic replacement of ``eidos/.cache/index.db`` via
  ``safe_fs`` primitives with WAL/SHM/journal cleanup (honoring ``INV-SAFE-FS-ATOMIC-WRITE-GUARDRAIL``), concurrent
  cold-start ``skip_if_exists`` auto-seed support, and optional post-pull incremental ``sync_index``.

Internal pipeline stages are organized acyclically under ``DEC-ARCH-COMPONENT-SUBPACKAGES``:
- ``remote/config.py``: dataclasses, exceptions, URL/SHA/branch/token validators, secret redaction, zstd/gzip resolution.
- ``remote/selection.py``: local Git merge-base resolution and 4-step Closest Merge-Base Snapshot Selection.
- ``remote/transport.py``: no-redirect HTTP opener, header parsing, manual redirect following, and ``/v1/repos`` fallback.
- ``remote/install.py``: pull state JSON, streaming wire/decompression verification, SQLite inspection, and atomic install.
- ``remote/__init__.py``: package facade and ``pull_remote_index`` orchestration.
"""

from __future__ import annotations

import contextlib
import os
import time
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from eidos.core.index.graph.graph_index import get_architectural_index
from eidos.core.index.graph.storage import SCHEMA_VERSION, validate_cache_db
from eidos.core.index.remote.config import (
    DEFAULT_HTTP_TIMEOUT_SECONDS,
    DEFAULT_MAX_REDIRECTS,
    DEFAULT_MAX_UNCOMPRESSED_BYTES,
    DEFAULT_MAX_WIRE_BYTES,
    LocalGitContext,
    RemotePullConfigError,
    RemotePullError,
    RemotePullResult,
    RemotePullSettings,
    SnapshotIntegrityError,
    SnapshotMetadata,
    SnapshotSelection,
    _validate_branch_param,
    _validate_sha_param,
    is_zstd_available,
    resolve_effective_encoding,
    resolve_remote_pull_settings,
    validate_redirect_url,
    validate_remote_base_url,
)
from eidos.core.index.remote.config import (
    _get_zstd_module as _get_zstd_module,
)
from eidos.core.index.remote.config import (
    _has_control_chars as _has_control_chars,
)
from eidos.core.index.remote.config import (
    _redact_secret as _redact_secret,
)
from eidos.core.index.remote.install import (
    _allocate_staged_temp_file,
    _load_pull_state,
)
from eidos.core.index.remote.install import (
    _atomic_install_snapshot as _atomic_install_snapshot,
)
from eidos.core.index.remote.install import (
    _resolve_local_etag_for_request as _resolve_local_etag_for_request,
)
from eidos.core.index.remote.install import (
    _stream_verify_and_decompress_to_file as _stream_verify_and_decompress_to_file,
)
from eidos.core.index.remote.install import (
    _unlink_sqlite_sidecars as _unlink_sqlite_sidecars,
)
from eidos.core.index.remote.install import (
    _verify_staged_sqlite_snapshot as _verify_staged_sqlite_snapshot,
)
from eidos.core.index.remote.selection import (
    resolve_local_git_context,
    select_closest_snapshot,
)
from eidos.core.index.remote.transport import (
    _build_no_redirect_opener,
    _build_snapshot_url,
    _close_http_stream,
    _download_with_manual_redirects,
    _fetch_available_snapshots_from_repos_endpoint,
)
from eidos.core.index.remote.transport import (
    _format_http_error as _format_http_error,
)
from eidos.core.index.remote.transport import (
    _NoRedirectHandler as _NoRedirectHandler,
)
from eidos.core.index.remote.transport import (
    _parse_content_length as _parse_content_length,
)
from eidos.core.index.remote.transport import (
    _parse_snapshot_headers as _parse_snapshot_headers,
)
from eidos.core.index.remote.transport import (
    _read_bounded_stream_bytes as _read_bounded_stream_bytes,
)
from eidos.core.workspace.config import EidosConfig, load_repo_config
from eidos.core.workspace.safe_fs import safe_mkdir, safe_unlink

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
    sync_after: bool | None = None,
    skip_if_exists: bool = False,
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

    effective_no_sync = (not sync_after) if sync_after is not None else no_sync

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

    if skip_if_exists and db_path.is_file():
        synced, sync_stats = _run_optional_post_pull_sync(
            resolved_root,
            resolved_eidos,
            no_sync=effective_no_sync,
            open_index_fn=open_index_fn,
        )
        return RemotePullResult(
            status="skipped",
            db_path=str(db_path),
            remote_url=settings.remote_url,
            repo_id=settings.repo_id,
            requested_sha=explicit_sha or "latest",
            selected_sha=None,
            selection_strategy="local_index_already_exists",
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
            skipped_reason="local_index_already_exists",
            synced=synced,
            sync_stats=sync_stats,
            duration_ms=(time.perf_counter() - t0) * 1000.0,
        )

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
    saw_compatible_candidate = False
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
                no_sync=effective_no_sync,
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
            staged_path: Path | None = None
            installed = False
            try:
                cache_dir = safe_mkdir(db_path.parent, root=resolved_eidos)
                declared_len = _parse_content_length(resp_headers)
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
                installed = _atomic_install_snapshot(
                    staged_path,
                    target_db=db_path,
                    eidos_dir=resolved_eidos,
                    meta=meta,
                    repo_id=settings.repo_id,
                    remote_url=settings.remote_url,
                    selection_strategy=selection_strategy,
                    skip_if_exists=skip_if_exists,
                )
                if installed:
                    staged_path = None
            finally:
                _close_http_stream(stream)
                if staged_path is not None:
                    with contextlib.suppress(OSError, ValueError):
                        safe_unlink(staged_path, root=resolved_eidos, missing_ok=True)

            if not installed:
                synced, sync_stats = _run_optional_post_pull_sync(
                    resolved_root,
                    resolved_eidos,
                    no_sync=effective_no_sync,
                    open_index_fn=open_index_fn,
                )
                return RemotePullResult(
                    status="skipped",
                    db_path=str(db_path),
                    remote_url=settings.remote_url,
                    repo_id=settings.repo_id,
                    requested_sha=initial_sha,
                    selected_sha=None,
                    selection_strategy="local_index_already_exists",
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
                    redirected=redirected,
                    skipped_reason="local_index_already_exists",
                    synced=synced,
                    sync_stats=sync_stats,
                    duration_ms=(time.perf_counter() - t0) * 1000.0,
                )

            synced, sync_stats = _run_optional_post_pull_sync(
                resolved_root,
                resolved_eidos,
                no_sync=effective_no_sync,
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
                    no_sync=effective_no_sync,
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
            if selection.strategy == "all_candidates_exhausted" or saw_compatible_candidate:
                raise RemotePullError(
                    "Unable to pull a healthy compatible snapshot: all compatible candidate snapshots "
                    f"returned HTTP 404 after retrying ({len(attempted_shas)} attempt(s))."
                )
            reason = (
                "No retained snapshots are available on the remote server."
                if selection.total_candidates == 0
                else f"No compatible remote snapshot found for schema_version '{local_schema_version}' "
                f"({selection.total_candidates} incompatible candidate(s) skipped)."
            )
            synced, sync_stats = _run_optional_post_pull_sync(
                resolved_root,
                resolved_eidos,
                no_sync=effective_no_sync,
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

        saw_compatible_candidate = True
        current_sha = selection.commit_sha
        selection_strategy = selection.strategy
        # Pinned fallback SHA resolves across branches per external CTR-API-INDEX step 4.
        current_branch = None

    raise RemotePullError("Unable to pull a healthy compatible snapshot after retrying available fallback candidates.")
