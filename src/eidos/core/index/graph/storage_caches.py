"""In-memory SpecDocument cache and non-blocking opportunistic SQLite cache pairs (CMP-GRAPH-STORAGE).

Layer 3 module (imports ``storage_locks``, ``storage_schema``, and ``storage_conn`` only;
zero filesystem mutations, zero ``sqlite3.connect`` calls).
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import sqlite3
from collections.abc import Generator, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import orjson

from eidos.core.index.graph.storage_conn import open_cache_connection
from eidos.core.index.graph.storage_locks import (
    _advisory_db_lock,
    _immediate_write_transaction,
    _is_memory_db_path,
    _resolve_storage_facade,
)
from eidos.core.index.graph.storage_schema import _TEST_BINDING_CACHE_VERSION

if TYPE_CHECKING:
    from eidos.core.spec.models import SpecDocument

# In-process parsed SpecDocument cache keyed by resolved Path -> (mtime_ns, st_size, sha256, SpecDocument)
_PARSED_SPEC_MEM_CACHE: dict[Path, tuple[int, int, str, SpecDocument]] = {}


def clone_spec_document(doc: SpecDocument, file_path: Path | None = None) -> SpecDocument:
    """Return a defensive copy of ``doc`` with isolated frontmatter dict and error list."""
    from eidos.core.spec.models import SpecDocument as _SpecDocument

    cloned = _SpecDocument(
        file_path=file_path if file_path is not None else doc.file_path,
        frontmatter=copy.deepcopy(doc.frontmatter),
        body=doc.body,
        doc_type=doc.doc_type,
        doc_id=doc.doc_id,
        schema_ref=doc.schema_ref,
        title=doc.title,
        errors=list(doc.errors),
        _model=None,
    )
    return cloned


def _reconstruct_spec_doc_from_json(file_path: Path, raw_doc_json: str) -> SpecDocument | None:
    """Reconstruct a base SpecDocument (with parse-only errors) from a serialized spec_validation_cache payload."""
    from eidos.core.spec.models import SpecDocument as _SpecDocument

    with contextlib.suppress(ValueError, TypeError, KeyError):
        doc_data = orjson.loads(raw_doc_json)
        if not isinstance(doc_data, dict):
            return None
        parse_errs = list(doc_data.get("parse_errors", []))
        doc = _SpecDocument(
            file_path=file_path,
            frontmatter=doc_data.get("frontmatter") or {},
            body=doc_data.get("body") or "",
            doc_type=doc_data.get("doc_type") or "unknown",
            doc_id=doc_data.get("doc_id") or "unknown",
            schema_ref=doc_data.get("schema_ref"),
            title=doc_data.get("title"),
            errors=parse_errs,
        )
        _ = doc.model
        return doc
    return None


def get_cached_spec_document(
    file_path: Path,
    *,
    mtime_ns: int | None = None,
    st_size: int | None = None,
    sha256: str | None = None,
    raw_bytes: bytes | None = None,
    cached_row: sqlite3.Row | dict[str, Any] | None = None,
) -> tuple[SpecDocument | None, str, int]:
    """Return ``(SpecDocument, sha256, mtime_ns)`` using unified in-memory and SQLite spec_validation_cache state."""
    from eidos.core.spec.parser import SpecDocument, _parse_spec_content, is_root_system_spec_file
    from eidos.core.workspace.project_paths import _safe_resolve_or_none

    res_fp = _safe_resolve_or_none(file_path)
    if res_fp is None:
        return None, "", 0
    try:
        if mtime_ns is None or st_size is None:
            st = file_path.stat()
            mtime_ns = st.st_mtime_ns
            st_size = st.st_size
    except (OSError, ValueError):
        return None, "", 0

    mem_hit = _PARSED_SPEC_MEM_CACHE.get(res_fp)
    if raw_bytes is None and sha256 is None:
        if mem_hit is not None and mem_hit[0] == mtime_ns and mem_hit[1] == st_size:
            return clone_spec_document(mem_hit[3], file_path), mem_hit[2], mtime_ns
        if cached_row is not None and cached_row["mtime_ns"] == mtime_ns:
            raw_json = cached_row["doc_json"]
            with contextlib.suppress(ValueError, TypeError, KeyError):
                row_meta = orjson.loads(raw_json)
                if isinstance(row_meta, dict) and row_meta.get("st_size") == st_size:
                    reconstructed = _reconstruct_spec_doc_from_json(res_fp, raw_json)
                    if reconstructed is not None:
                        row_sha = str(cached_row["sha256"])
                        _PARSED_SPEC_MEM_CACHE[res_fp] = (mtime_ns, st_size, row_sha, reconstructed)
                        return clone_spec_document(reconstructed, file_path), row_sha, mtime_ns

    if st_size == 0 and not raw_bytes:
        empty_sha = hashlib.sha256(b"").hexdigest()
        is_root_system = is_root_system_spec_file(file_path)
        empty_doc = (
            SpecDocument(
                file_path=file_path,
                frontmatter={},
                body="",
                doc_type="product/system",
                doc_id="SYS-UNINITIALIZED",
            )
            if is_root_system
            else SpecDocument(
                file_path=file_path,
                frontmatter={},
                body="",
                doc_type="unknown",
                doc_id=file_path.stem,
                errors=["Missing YAML frontmatter block (delimited by '---')"],
            )
        )
        _PARSED_SPEC_MEM_CACHE[res_fp] = (mtime_ns, 0, empty_sha, clone_spec_document(empty_doc, res_fp))
        return empty_doc, empty_sha, mtime_ns

    if raw_bytes is None:
        try:
            raw_bytes = file_path.read_bytes()
        except OSError:
            return None, "", 0
    if not sha256:
        sha256 = hashlib.sha256(raw_bytes).hexdigest()

    if mem_hit is not None and mem_hit[2] == sha256:
        _PARSED_SPEC_MEM_CACHE[res_fp] = (mtime_ns, st_size, sha256, mem_hit[3])
        return clone_spec_document(mem_hit[3], file_path), sha256, mtime_ns

    if cached_row is not None and cached_row["sha256"] == sha256:
        reconstructed = _reconstruct_spec_doc_from_json(res_fp, cached_row["doc_json"])
        if reconstructed is not None:
            _PARSED_SPEC_MEM_CACHE[res_fp] = (mtime_ns, st_size, sha256, reconstructed)
            return clone_spec_document(reconstructed, file_path), sha256, mtime_ns

    content = raw_bytes.decode("utf-8", errors="replace")
    doc = _parse_spec_content(file_path, content)
    _PARSED_SPEC_MEM_CACHE[res_fp] = (mtime_ns, st_size, sha256, clone_spec_document(doc, res_fp))
    return doc, sha256, mtime_ns


@contextlib.contextmanager
def _opportunistic_cache_read(db_path: Path | None) -> Generator[sqlite3.Connection | None, None, None]:
    """Open a non-blocking read-only SQLite cache connection, or yield ``None`` if ``:memory:``, missing, or contended."""
    if _is_memory_db_path(db_path):
        yield None
        return
    assert db_path is not None
    open_conn = _resolve_storage_facade("open_cache_connection", open_cache_connection)
    yielded = False
    try:
        with contextlib.closing(open_conn(db_path, allow_ddl=False, sqlite_timeout=0.5)) as conn:
            yielded = True
            yield conn
    except (OSError, sqlite3.Error):
        if not yielded:
            yield None


@contextlib.contextmanager
def _opportunistic_cache_write(db_path: Path | None) -> Generator[sqlite3.Connection | None, None, None]:
    """Acquire non-blocking advisory DB lock and open an immediate write transaction, or yield ``None``."""
    if _is_memory_db_path(db_path):
        yield None
        return
    assert db_path is not None
    advisory_lock = _resolve_storage_facade("_advisory_db_lock", _advisory_db_lock)
    open_conn = _resolve_storage_facade("open_cache_connection", open_cache_connection)
    write_tx = _resolve_storage_facade("_immediate_write_transaction", _immediate_write_transaction)
    yielded = False
    try:
        with advisory_lock(db_path, non_blocking=True) as acquired:
            if not acquired:
                yielded = True
                yield None
                return
            with (
                contextlib.closing(open_conn(db_path, sqlite_timeout=0.5)) as conn,
                write_tx(conn),
            ):
                yielded = True
                yield conn
    except (OSError, sqlite3.Error):
        if not yielded:
            yield None


def load_spec_validation_cache(db_path: Path) -> dict[str, sqlite3.Row]:
    """Load cached spec validation rows from ``db_path`` without blocking on DDL locks (falls back to live disk parsing)."""
    cached_rows: dict[str, sqlite3.Row] = {}
    with _opportunistic_cache_read(db_path) as conn:
        if conn is not None:
            for row in conn.execute(
                "SELECT file_path, mtime_ns, sha256, schema_hash, doc_json FROM spec_validation_cache;"
            ):
                cached_rows[row["file_path"]] = row
    return cached_rows


def save_spec_validation_cache(
    db_path: Path,
    to_upsert: list[tuple[str, int, str, str, str]],
    deleted_keys: list[str] | None = None,
) -> None:
    """Opportunistically upsert and prune ``spec_validation_cache`` entries without blocking on contended locks."""
    if not to_upsert and not deleted_keys:
        return
    with _opportunistic_cache_write(db_path) as conn:
        if conn is None:
            return
        if deleted_keys:
            conn.executemany(
                "DELETE FROM spec_validation_cache WHERE file_path = ?;",
                [(k,) for k in deleted_keys],
            )
        if to_upsert:
            conn.executemany(
                """
                INSERT OR REPLACE INTO spec_validation_cache
                (file_path, mtime_ns, sha256, schema_hash, doc_json)
                VALUES (?, ?, ?, ?, ?);
                """,
                to_upsert,
            )


def load_test_binding_cache(db_path: Path) -> dict[str, sqlite3.Row]:
    """Load cached test binding rows from ``db_path`` without blocking on DDL locks (falls back to live disk parsing)."""
    cached_rows: dict[str, sqlite3.Row] = {}
    with _opportunistic_cache_read(db_path) as conn:
        if conn is not None:
            for row in conn.execute(
                "SELECT file_path, mtime_ns, sha256, functions_json, file_tokens_json FROM test_binding_cache;"
            ):
                cached_rows[row["file_path"]] = row
    return cached_rows


def save_test_binding_cache(
    db_path: Path,
    to_upsert: list[tuple[str, int, str, str, str]],
    deleted_keys: list[str] | None = None,
) -> None:
    """Opportunistically upsert and prune ``test_binding_cache`` entries without blocking on contended locks."""
    if not to_upsert and not deleted_keys:
        return
    with _opportunistic_cache_write(db_path) as conn:
        if conn is None:
            return
        if deleted_keys:
            conn.executemany(
                "DELETE FROM test_binding_cache WHERE file_path = ?;",
                [(k,) for k in deleted_keys],
            )
        if to_upsert:
            conn.executemany(
                """
                INSERT OR REPLACE INTO test_binding_cache
                (file_path, mtime_ns, sha256, functions_json, file_tokens_json)
                VALUES (?, ?, ?, ?, ?);
                """,
                to_upsert,
            )
        conn.execute(
            "INSERT OR REPLACE INTO metadata (key, value) VALUES ('test_binding_cache_ver', ?);",
            (_TEST_BINDING_CACHE_VERSION,),
        )


def load_public_surface_cache(
    db_path: Path,
    *,
    extractor_version: str | None = None,
) -> dict[str, tuple[int, int, str, str, str]]:
    """Load cached Public Surface AST symbol rows from ``db_path`` without blocking on DDL locks."""
    cached_rows: dict[str, tuple[int, int, str, str, str]] = {}
    with _opportunistic_cache_read(db_path) as conn:
        if conn is not None:
            try:
                if extractor_version is not None:
                    cursor = conn.execute(
                        "SELECT file_path, mtime_ns, st_size, extractor_version, payload_json, sha256 "
                        "FROM public_surface_cache WHERE extractor_version = ?;",
                        (extractor_version,),
                    )
                else:
                    cursor = conn.execute(
                        "SELECT file_path, mtime_ns, st_size, extractor_version, payload_json, sha256 "
                        "FROM public_surface_cache;"
                    )
                for row in cursor:
                    cached_rows[str(row["file_path"])] = (
                        int(row["mtime_ns"]),
                        int(row["st_size"]),
                        str(row["extractor_version"]),
                        str(row["payload_json"]),
                        str(row["sha256"] or ""),
                    )
            except sqlite3.OperationalError as exc:
                if "no such column" not in str(exc).lower():
                    raise
                if extractor_version is not None:
                    cursor = conn.execute(
                        "SELECT file_path, mtime_ns, st_size, extractor_version, payload_json "
                        "FROM public_surface_cache WHERE extractor_version = ?;",
                        (extractor_version,),
                    )
                else:
                    cursor = conn.execute(
                        "SELECT file_path, mtime_ns, st_size, extractor_version, payload_json FROM public_surface_cache;"
                    )
                for row in cursor:
                    cached_rows[str(row["file_path"])] = (
                        int(row["mtime_ns"]),
                        int(row["st_size"]),
                        str(row["extractor_version"]),
                        str(row["payload_json"]),
                        "",
                    )
    return cached_rows


def save_public_surface_cache(
    db_path: Path,
    to_upsert: Sequence[tuple[str, int, int, str, str] | tuple[str, int, int, str, str, str]],
    deleted_keys: list[str] | None = None,
) -> None:
    """Opportunistically upsert and prune ``public_surface_cache`` entries without blocking on contended locks."""
    if not to_upsert and not deleted_keys:
        return
    normalized: list[tuple[str, int, int, str, str, str]] = [
        (r[0], r[1], r[2], r[3], r[4], r[5] if len(r) >= 6 else "") for r in to_upsert
    ]
    with _opportunistic_cache_write(db_path) as conn:
        if conn is None:
            return
        if deleted_keys:
            conn.executemany(
                "DELETE FROM public_surface_cache WHERE file_path = ?;",
                [(k,) for k in deleted_keys],
            )
        if normalized:
            conn.executemany(
                """
                INSERT OR REPLACE INTO public_surface_cache
                (file_path, mtime_ns, st_size, extractor_version, payload_json, sha256)
                VALUES (?, ?, ?, ?, ?, ?);
                """,
                normalized,
            )


def load_memory_freshness_cache(
    db_path: Path,
) -> dict[str, tuple[str, str, str, str, str]]:
    """Load cached HEAD-keyed team memory freshness verdicts from ``db_path`` without blocking on DDL locks."""
    cached_rows: dict[str, tuple[str, str, str, str, str]] = {}
    with _opportunistic_cache_read(db_path) as conn:
        if conn is not None:
            for row in conn.execute(
                "SELECT memory_id, head_sha, mem_sha256, freshness, reason, checked_at FROM memory_freshness_cache;"
            ):
                cached_rows[str(row["memory_id"])] = (
                    str(row["head_sha"]),
                    str(row["mem_sha256"]),
                    str(row["freshness"]),
                    str(row["reason"]),
                    str(row["checked_at"]),
                )
    return cached_rows


def save_memory_freshness_cache(
    db_path: Path,
    to_upsert: list[tuple[str, str, str, str, str, str]],
    deleted_keys: list[str] | None = None,
) -> None:
    """Opportunistically upsert and prune ``memory_freshness_cache`` entries without blocking on contended locks."""
    if not to_upsert and not deleted_keys:
        return
    with _opportunistic_cache_write(db_path) as conn:
        if conn is None:
            return
        if deleted_keys:
            conn.executemany(
                "DELETE FROM memory_freshness_cache WHERE memory_id = ?;",
                [(k,) for k in deleted_keys],
            )
        if to_upsert:
            conn.executemany(
                """
                INSERT OR REPLACE INTO memory_freshness_cache
                (memory_id, head_sha, mem_sha256, freshness, reason, checked_at)
                VALUES (?, ?, ?, ?, ?, ?);
                """,
                to_upsert,
            )


def load_mermaid_validation_cache(
    db_path: Path,
    engine_version: str,
) -> dict[str, tuple[bool, str]]:
    """Load cached Mermaid syntax validation verdicts from ``db_path`` without blocking on DDL locks."""
    cached_rows: dict[str, tuple[bool, str]] = {}
    with _opportunistic_cache_read(db_path) as conn:
        if conn is not None:
            for row in conn.execute(
                "SELECT diagram_sha256, is_valid, error_message FROM mermaid_validation_cache WHERE engine_version = ?;",
                (engine_version,),
            ):
                cached_rows[str(row["diagram_sha256"])] = (bool(row["is_valid"]), str(row["error_message"] or ""))
    return cached_rows


def save_mermaid_validation_cache(
    db_path: Path,
    rows: list[tuple[str, str, int, str]],
) -> None:
    """Opportunistically persist ``mermaid_validation_cache`` verdicts without blocking on contended locks."""
    if not rows:
        return
    with _opportunistic_cache_write(db_path) as conn:
        if conn is None:
            return
        conn.executemany(
            """
            INSERT OR REPLACE INTO mermaid_validation_cache
            (diagram_sha256, engine_version, is_valid, error_message)
            VALUES (?, ?, ?, ?);
            """,
            rows,
        )
