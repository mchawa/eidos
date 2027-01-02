"""Embedded SQLite Architectural Knowledge Graph & Hybrid Context Retrieval Index.

Implements EXP-2026-002 and DLT-2026-050:
- Standard library `sqlite3` backed graph store (eidos/.cache/index.db) via `storage.py`.
- Incremental dirty-checking, spec edge rebuilding, and code ownership resolution via `sync.py`.
- Column-weighted FTS5 BM25 search, recursive CTE graph traversal, and symbol lookup via `fts_query.py` and `traversal.py`.
- Tiered context output (Anchor, Guardrails, Deep) for optimal token compression via `context.py`.
"""

from __future__ import annotations

import atexit
import contextlib
import logging
import os
import sqlite3
import threading
import time
import weakref
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from eidos.core.index.ast.indexer import get_ast_indexer
from eidos.core.index.context import (
    TIER_TOKEN_BUDGETS,
    TieredContextSlice,
    build_tiered_context_slice,
)
from eidos.core.index.graph.fts_query import (
    FTS_COLUMN_WEIGHTS,
    TASK_SLICE_ENTITY_TYPES,
    build_fts_match_query,
    compound_identifier_subtokens,
    execute_fts_query,
    find_references_in_db,
    find_symbol_in_db,
    generate_repo_map_from_db,
    split_identifier,
)
from eidos.core.index.graph.storage import (
    EDGE_PROVENANCE_PRECEDENCE,
    INACTIVE_ENTITY_STATUSES,
    PROVENANCE_TO_CONFIDENCE,
    SCHEMA_VERSION,
    VALID_CONFIDENCE_LEVELS,
    ValidatedCacheDb,
    _is_memory_db_path,
    allowed_provenances_for_confidence,
    clone_spec_document,
    ensure_cache_schema,
    get_cached_spec_document,
    has_active_entity_views,
    load_spec_validation_cache,
    load_test_binding_cache,
    normalize_confidence_level,
    open_cache_connection,
    open_validated_cache_connection,
    parse_json_dict,
    provenance_to_confidence,
    save_spec_validation_cache,
    save_test_binding_cache,
    upsert_edge,
    validate_cache_db,
)
from eidos.core.index.graph.traversal import (
    compute_delta_impact_in_db,
    compute_governance_health,
    execute_incoming_references,
    execute_k_hop_traversal,
    query_spec_catalog_in_db,
    resolve_blast_radius_targets,
    resolve_symbol_or_path_in_db,
)
from eidos.core.index.sync import (
    IndexSyncStats,
    check_index_dirty,
    sync_index,
)
from eidos.core.workspace.config import _is_symlink_or_junction
from eidos.core.workspace.project import find_repo_root, resolve_spec_and_repo_roots

_logger = logging.getLogger(__name__)

__all__ = [
    "EDGE_PROVENANCE_PRECEDENCE",
    "FTS_COLUMN_WEIGHTS",
    "INACTIVE_ENTITY_STATUSES",
    "PROVENANCE_TO_CONFIDENCE",
    "SCHEMA_VERSION",
    "TASK_SLICE_ENTITY_TYPES",
    "TIER_TOKEN_BUDGETS",
    "VALID_CONFIDENCE_LEVELS",
    "ArchitecturalIndex",
    "IndexSyncStats",
    "TieredContextSlice",
    "ValidatedCacheDb",
    "allowed_provenances_for_confidence",
    "build_fts_match_query",
    "clone_spec_document",
    "close_cached_index",
    "compound_identifier_subtokens",
    "ensure_cache_schema",
    "get_architectural_index",
    "get_cached_spec_document",
    "has_active_entity_views",
    "load_spec_validation_cache",
    "load_test_binding_cache",
    "normalize_confidence_level",
    "open_cache_connection",
    "open_validated_cache_connection",
    "provenance_to_confidence",
    "save_spec_validation_cache",
    "save_test_binding_cache",
    "split_identifier",
    "upsert_edge",
    "validate_cache_db",
]


def _resolve_validated_index_paths(
    repo_root: Path | None = None,
    eidos_dir: Path | None = None,
    db_path: Path | None = None,
) -> tuple[Path, Path, ValidatedCacheDb]:
    """Resolve canonical (repo_root, eidos_dir, ValidatedCacheDb) triples enforcing cache symlink containment."""
    from eidos.core.workspace.project_paths import _is_symlink_or_junction, _safe_resolve_or_none

    if repo_root is not None:
        raw_root = Path(repo_root)
        anchored_root = raw_root if raw_root.is_absolute() else (Path.cwd() / raw_root)
        norm_root = Path(os.path.normpath(str(anchored_root)))
        if eidos_dir is not None:
            ed = Path(eidos_dir)
            raw_eidos = ed if ed.is_absolute() else (anchored_root / ed)
            norm_eidos = Path(os.path.normpath(str(raw_eidos)))
            containment_root = (
                anchored_root
                if (
                    not ed.is_absolute()
                    or raw_eidos.is_relative_to(anchored_root)
                    or norm_eidos.is_relative_to(norm_root)
                )
                else raw_eidos
            )
        else:
            raw_eidos = anchored_root / "eidos"
            containment_root = anchored_root
        if db_path is None:
            validate_cache_db(raw_eidos / ".cache" / "index.db", containment_root=containment_root)
        target_root = anchored_root.resolve()
        target_eidos = raw_eidos.resolve()
    elif eidos_dir is not None:
        raw_eidos = Path(eidos_dir)
        anchored_eidos = raw_eidos if raw_eidos.is_absolute() else (Path.cwd() / raw_eidos)
        if db_path is None:
            if _is_symlink_or_junction(raw_eidos) or _is_symlink_or_junction(anchored_eidos):
                raise ValueError(
                    f"Specifications directory '{eidos_dir}' is a symbolic link; refusing to operate through symlink."
                )
            validate_cache_db(anchored_eidos / ".cache" / "index.db", containment_root=None)
        resolved_eidos_arg = anchored_eidos.resolve()
        spec_root, target_root = resolve_spec_and_repo_roots(resolved_eidos_arg)
        target_eidos = spec_root if spec_root.exists() else resolved_eidos_arg
        if db_path is None and target_eidos != resolved_eidos_arg:
            for child_name in ("eidos", ".spec", "specs"):
                cand_child = anchored_eidos / child_name
                if _safe_resolve_or_none(cand_child) == target_eidos or (
                    child_name == "eidos" and _is_symlink_or_junction(cand_child)
                ):
                    validate_cache_db(cand_child / ".cache" / "index.db", containment_root=anchored_eidos)
                    break
    else:
        raw_cwd = Path.cwd()
        target_root = find_repo_root(None)
        if db_path is None:
            raw_root_eidos = (
                raw_cwd / "eidos"
                if _safe_resolve_or_none(raw_cwd) == _safe_resolve_or_none(target_root)
                else target_root / "eidos"
            )
            validate_cache_db(raw_root_eidos / ".cache" / "index.db", containment_root=target_root)
        target_eidos = (target_root / "eidos").resolve()
    if db_path is not None:
        validated_db = validate_cache_db(Path(db_path))
    else:
        validated_db = validate_cache_db(target_eidos / ".cache" / "index.db", containment_root=target_eidos)
    return target_root, target_eidos, validated_db


def _resolve_index_paths(
    repo_root: Path | None = None,
    eidos_dir: Path | None = None,
    db_path: Path | None = None,
) -> tuple[Path, Path, Path]:
    """Resolve canonical (repo_root, eidos_dir, db_path) triples uniformly, enforcing cache symlink containment."""
    target_root, target_eidos, validated_db = _resolve_validated_index_paths(
        repo_root=repo_root,
        eidos_dir=eidos_dir,
        db_path=db_path,
    )
    return target_root, target_eidos, validated_db.resolved_path


def _hydrate_entity_rows(rows: Sequence[sqlite3.Row]) -> list[dict[str, Any]]:
    """Deserialize ``entities`` SQLite rows into canonical metadata dictionaries."""
    hydrated: list[dict[str, Any]] = []
    for r in rows:
        data = parse_json_dict(r["data_json"])
        data["id"] = r["id"]
        data["title"] = r["title"]
        data["type"] = r["type"]
        data["domain"] = r["domain"]
        data["file_path"] = r["file_path"]
        data["status"] = str(data.get("status") or r["status"] or "active").strip()
        hydrated.append(data)
    return hydrated


class ArchitecturalIndex:
    """Embedded SQLite Architectural Knowledge Graph & Hybrid Retrieval Index."""

    SCHEMA_VERSION = SCHEMA_VERSION

    def __init__(
        self,
        db_path: Path | None = None,
        repo_root: Path | None = None,
        eidos_dir: Path | None = None,
    ) -> None:
        self.root, self.eidos_dir, self._validated_db = _resolve_validated_index_paths(
            repo_root=repo_root,
            eidos_dir=eidos_dir,
            db_path=db_path,
        )
        self.db_path = self._validated_db.resolved_path
        if db_path is None and not self.db_path.parent.is_dir():
            self.db_path.parent.mkdir(parents=True, exist_ok=True)

        self._local = threading.local()
        self._conns_lock = threading.Lock()
        self._conns: list[tuple[weakref.ref[threading.Thread], sqlite3.Connection]] = []
        self._closed: bool = False
        self._generation: int = 0
        self._last_synced_check: float = 0.0
        self._auto_seed_attempted: bool = False
        if not (self._is_standard_cache_db_path() and not self._db_path_exists_or_symlink()):
            self._init_db()

    @property
    def _conn(self) -> sqlite3.Connection | None:
        if self._closed:
            return None
        return self._get_connection()

    def _db_file_identity(self) -> tuple[int, int] | None:
        """Return ``(st_dev, st_ino)`` for ``self.db_path`` when backed by a live non-symlink file, else ``None``."""
        if _is_memory_db_path(self.db_path):
            return None
        if _is_symlink_or_junction(self.db_path) or _is_symlink_or_junction(self.db_path.parent):
            return None
        try:
            st = self.db_path.stat()
            return (st.st_dev, st.st_ino)
        except OSError:
            return None

    @_conn.setter
    def _conn(self, value: sqlite3.Connection | None) -> None:
        if value is None:
            self.close()
        else:
            with self._conns_lock:
                self._closed = False
                self._local._entry = (self._generation, value, self._db_file_identity())
                if not any(conn is value for _, conn in self._conns):
                    self._conns.append((weakref.ref(threading.current_thread()), value))

    def _prune_dead_connections(self) -> None:
        """Remove and close tracked SQLite connections belonging to exited threads."""
        stale_conns: list[sqlite3.Connection] = []
        with self._conns_lock:
            live_conns: list[tuple[weakref.ref[threading.Thread], sqlite3.Connection]] = []
            for owner_ref, existing_conn in self._conns:
                owner = owner_ref()
                if owner is None or not owner.is_alive():
                    stale_conns.append(existing_conn)
                else:
                    live_conns.append((owner_ref, existing_conn))
            self._conns = live_conns
        for stale in stale_conns:
            with contextlib.suppress(sqlite3.Error):
                stale.close()

    def _get_connection(self) -> sqlite3.Connection:
        entry = getattr(self._local, "_entry", None)
        if not self._closed and entry is not None and entry[0] == self._generation:
            recorded_id = entry[2] if len(entry) >= 3 else None
            if recorded_id is None or self._db_file_identity() == recorded_id:
                if len(self._conns) > 1:
                    self._prune_dead_connections()
                return entry[1]
        if entry is not None:
            with contextlib.suppress(sqlite3.Error):
                entry[1].close()
        target_db = self._validated_db if self.db_path == self._validated_db.resolved_path else self.db_path
        conn = open_validated_cache_connection(target_db)
        file_id = self._db_file_identity()
        cur_thread = threading.current_thread()
        cur_ref = weakref.ref(cur_thread)
        stale_conns: list[sqlite3.Connection] = []
        with self._conns_lock:
            self._closed = False
            self._local._entry = (self._generation, conn, file_id)
            live_conns: list[tuple[weakref.ref[threading.Thread], sqlite3.Connection]] = []
            for owner_ref, existing_conn in self._conns:
                owner = owner_ref()
                if owner is None or not owner.is_alive():
                    stale_conns.append(existing_conn)
                elif owner is cur_thread and entry is not None and existing_conn is entry[1]:
                    continue
                else:
                    live_conns.append((owner_ref, existing_conn))
            live_conns.append((cur_ref, conn))
            self._conns = live_conns
        for stale in stale_conns:
            with contextlib.suppress(sqlite3.Error):
                stale.close()
        return conn

    def _init_db(self) -> None:
        """Create tables, indexes, and FTS5 virtual tables with corruption recovery."""
        self._get_connection()

    def close(self) -> None:
        with self._conns_lock:
            self._closed = True
            self._generation += 1
            self._last_synced_check = 0.0
            conns_to_close = list(self._conns)
            self._conns.clear()
        self._local.__dict__.clear()
        cur_thread = threading.current_thread()
        for owner_ref, conn in conns_to_close:
            owner = owner_ref()
            # Never close another live thread's active sqlite3.Connection cross-thread (causes C-level SIGSEGV).
            if owner is None or owner is cur_thread or not owner.is_alive():
                with contextlib.suppress(sqlite3.Error):
                    conn.close()

    def __del__(self) -> None:
        with contextlib.suppress(Exception):
            self.close()

    def __enter__(self) -> ArchitecturalIndex:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    # ------------------------------------------------------------------
    # Incremental Sync & Code Ownership Delegation (sync.py)
    # ------------------------------------------------------------------

    def _is_standard_cache_db_path(self) -> bool:
        """Return True strictly when ``self.db_path`` targets ``<eidos_dir>/.cache/index.db`` (never ``:memory:`` or custom paths)."""
        if _is_memory_db_path(self.db_path):
            return False
        if _is_symlink_or_junction(self.eidos_dir):
            return False
        cache_dir = self.eidos_dir / ".cache"
        if _is_symlink_or_junction(cache_dir):
            return False
        expected_db = cache_dir / "index.db"
        if _is_symlink_or_junction(expected_db) or _is_symlink_or_junction(self.db_path):
            return False
        try:
            expected_norm = Path(os.path.normpath(str(expected_db)))
            actual_norm = Path(os.path.normpath(str(self.db_path)))
            if actual_norm == expected_norm:
                return True
            return self.db_path.resolve() == expected_db.resolve()
        except (OSError, ValueError):
            return False

    def _db_path_exists_or_symlink(self) -> bool:
        """Return True if ``self.db_path`` exists on disk or is a symlink/junction (fail-safe)."""
        if _is_symlink_or_junction(self.db_path):
            return True
        try:
            return self.db_path.exists()
        except (OSError, ValueError):
            return True

    def _maybe_auto_seed(self) -> bool:
        """Attempt a one-shot fail-open remote snapshot seed when ``index.db`` is missing and ``auto_seed`` is enabled."""
        if self._auto_seed_attempted:
            return False
        self._auto_seed_attempted = True

        if not self._is_standard_cache_db_path() or self._db_path_exists_or_symlink():
            return False

        try:
            from eidos.core.workspace.config import load_repo_config_with_errors

            cfg, cfg_errors = load_repo_config_with_errors(eidos_dir=self.eidos_dir, repo_root=self.root)
        except (OSError, ValueError) as exc:
            _logger.debug("Skipping remote index auto-seed (config load error): %s", exc)
            return False

        if cfg_errors:
            _logger.debug("Skipping remote index auto-seed due to configuration validation errors.")
            return False

        idx_cfg = cfg.context.index
        if idx_cfg.auto_seed is not True:
            return False
        if not idx_cfg.remote_url or idx_cfg.repo_id is None:
            return False

        token_env = idx_cfg.token_env
        raw_token = os.environ.get(token_env, "")
        token = raw_token.strip()
        if not token:
            return False

        from eidos.core.index.remote import (
            RemotePullConfigError,
            RemotePullError,
            SnapshotIntegrityError,
            pull_remote_index,
        )
        from eidos.core.index.semantic.remote import redact_token

        try:
            result = pull_remote_index(
                repo_root=self.root,
                eidos_dir=self.eidos_dir,
                repo_config=cfg,
                sync_after=False,
                skip_if_exists=True,
            )
        except (RemotePullError, RemotePullConfigError, SnapshotIntegrityError, OSError, ValueError) as exc:
            redacted = redact_token(str(exc), token)
            if raw_token != token:
                redacted = redact_token(redacted, raw_token)
            _logger.warning("Remote index auto-seed failed (falling back to local indexing): %s", redacted)
            return False

        return getattr(result, "status", None) == "pulled"

    def is_dirty(self) -> tuple[bool, list[Path], list[Path]]:
        """Perform sub-5ms dirty checking comparing filesystem mtime with indexed state."""
        return check_index_dirty(self)

    def _ensure_synced(self, *, bypass_debounce: bool = False) -> None:
        """Lazily ensure the index is synchronized (<2ms check when clean, 50ms in-process debounce)."""
        self._maybe_auto_seed()
        now = time.monotonic()
        if (
            not bypass_debounce
            and not self._closed
            and self._last_synced_check > 0.0
            and (now - self._last_synced_check) < 0.05
        ):
            entry = getattr(self._local, "_entry", None)
            if entry is not None and entry[0] == self._generation:
                recorded_id = entry[2] if len(entry) >= 3 else None
                if recorded_id is None or self._db_file_identity() == recorded_id:
                    return
        pre_dv_row = self._get_connection().execute("PRAGMA data_version;").fetchone()
        pre_dv = int(pre_dv_row[0]) if pre_dv_row else 0
        dirty_state = self.is_dirty()
        if dirty_state[0]:
            self.sync(dirty_state=dirty_state, _pre_data_version=pre_dv)
        self._last_synced_check = time.monotonic()

    def sync(
        self,
        force: bool = False,
        dirty_state: tuple[bool, list[Path], list[Path]] | None = None,
        strict: bool = False,
        *,
        _pre_data_version: int | None = None,
    ) -> IndexSyncStats:
        """Incrementally synchronize the index with specifications and code on disk."""
        if not force:
            self._maybe_auto_seed()
        return sync_index(
            self,
            force=force,
            dirty_state=dirty_state,
            strict=strict,
            _pre_data_version=_pre_data_version,
        )

    # ------------------------------------------------------------------
    # Query & Graph Traversal Delegation (query.py & context.py)
    # ------------------------------------------------------------------

    def query_fts(
        self,
        text: str,
        limit: int = 10,
        include_types: tuple[str, ...] | list[str] | None = None,
        exclude_types: tuple[str, ...] | list[str] = (),
        use_semantic: bool = True,
        query_embedding: Any | None = None,
    ) -> list[dict[str, Any]]:
        """Execute a column-weighted BM25 ranked full-text query using FTS5 with optional Hybrid RRF."""
        if not text or not text.strip():
            return []
        self._ensure_synced()
        return execute_fts_query(
            self._get_connection(),
            text=text,
            limit=limit,
            include_types=include_types,
            exclude_types=exclude_types,
            use_semantic=use_semantic,
            eidos_dir=self.eidos_dir,
            query_embedding=query_embedding,
        )

    def get_k_hop_neighborhood(
        self,
        entity_id: str | Sequence[str],
        max_depth: int = 2,
        min_confidence: str = "inferred",
    ) -> list[dict[str, Any]]:
        """Traverse graph up to k hops in both directions using recursive CTE."""
        self._ensure_synced()
        return execute_k_hop_traversal(
            self._get_connection(),
            entity_id=entity_id,
            max_depth=max_depth,
            min_confidence=min_confidence,
        )

    def resolve_blast_radius_targets(self, symbol_or_path: str) -> list[str]:
        """Resolve an entity ID, specification path, source file path, or AST symbol to target entity ID(s)."""
        self._ensure_synced()
        return resolve_blast_radius_targets(self._get_connection(), symbol_or_path)

    def resolve_symbol_or_path(self, query: str) -> list[dict[str, Any]]:
        """Find entity IDs matching source path or symbol."""
        self._ensure_synced()
        return resolve_symbol_or_path_in_db(self._get_connection(), query)

    def find_symbol(self, query: str, limit: int = 20) -> list[dict[str, Any]]:
        """Locate symbol matches and their associated living component specs across the Code Graph."""
        self._ensure_synced()
        return find_symbol_in_db(self._get_connection(), query, limit=limit)

    def find_references(
        self,
        symbol: str,
        limit: int = 50,
        include_tests: bool = True,
    ) -> list[dict[str, Any]]:
        """Locate AST call, instantiation, and inheritance reference sites for ``symbol``."""
        self._ensure_synced()
        return find_references_in_db(
            self._get_connection(),
            symbol=symbol,
            limit=limit,
            include_tests=include_tests,
        )

    def get_repo_map(self, max_tokens: int = 1500) -> str:
        """Generate a token-budgeted structural repo map outline across all indexed components for AI coding agents."""
        self._ensure_synced()
        return generate_repo_map_from_db(self._get_connection(), max_tokens=max_tokens)

    def get_tiered_context_slice(
        self,
        files: list[str] | str | None = None,
        component: str | None = None,
        task: str | None = None,
        tier: str | None = None,
        use_semantic: bool | None = None,
        include_cochange: bool | None = None,
    ) -> TieredContextSlice:
        """Extract a token-budgeted architectural context slice using hybrid indexed retrieval."""
        return build_tiered_context_slice(
            self,
            files=files,
            component=component,
            task=task,
            tier=tier,
            use_semantic=use_semantic,
            include_cochange=include_cochange,
        )

    def get_semantic_status(self) -> dict[str, Any]:
        """Return telemetry for the optional semantic embedding index (`eidos index semantic status`)."""
        from eidos.core.index.semantic import get_semantic_index_status

        self._ensure_synced()
        return get_semantic_index_status(self._get_connection(), self.eidos_dir)

    def setup_semantic(
        self,
        variant: str | None = None,
        force: bool = False,
        *,
        progress_cb: Any | None = None,
    ) -> dict[str, Any]:
        """Provision Harrier-OSS-v1-0.6B ONNX artifacts into ``eidos/.cache/models/harrier-oss-v1-0.6b/``."""
        from eidos.core.index.semantic import setup_semantic_model

        return setup_semantic_model(self.eidos_dir, variant=variant, force=force, progress_cb=progress_cb)

    def sync_semantic(
        self,
        force: bool = False,
        batch_size: int = 8,
        encode_fn: Any | None = None,
        *,
        progress_cb: Any | None = None,
    ) -> dict[str, Any]:
        """Synchronize ``spec_embeddings`` using spec-only ``content_sha256`` caching."""
        from eidos.core.index.semantic import sync_spec_embeddings

        self._ensure_synced()
        return sync_spec_embeddings(
            self._get_connection(),
            self.eidos_dir,
            force=force,
            batch_size=batch_size,
            encode_fn=encode_fn,
            progress_cb=progress_cb,
        )

    def get_incoming_references(self, target_id_or_path: str) -> list[dict[str, Any]]:
        """Find all incoming graph edges pointing to an entity ID or file path."""
        self._ensure_synced()
        conn = self._get_connection()
        return execute_incoming_references(conn, target_id_or_path)

    # ------------------------------------------------------------------
    # Catalog Inspection & Telemetry
    # ------------------------------------------------------------------

    def get_index_status(self) -> dict[str, Any]:
        """Return comprehensive health and statistics of the architectural index."""
        t0 = time.perf_counter()
        dirty, to_update, to_delete = self.is_dirty()
        dirty_ms = (time.perf_counter() - t0) * 1000

        conn = self._get_connection()
        cursor = conn.cursor()

        type_counts = {
            row[0]: row[1] for row in cursor.execute("SELECT type, COUNT(*) FROM entities GROUP BY type;").fetchall()
        }
        total_entities = sum(type_counts.values())

        symbol_counts = {
            row[0]: row[1]
            for row in cursor.execute(
                """
                WITH all_mappings(symbol, entity_id, kind) AS (
                    SELECT symbol, entity_id, kind FROM symbol_mappings
                    UNION
                    SELECT symbol, entity_id, kind FROM code_symbols WHERE kind NOT IN ('import', 'namespace')
                    UNION
                    SELECT parent_symbol || CASE WHEN file_path LIKE '%.php' OR (file_path LIKE '%.rb' AND kind = 'constant') THEN '::' ELSE '.' END || symbol,
                           entity_id,
                           CASE WHEN file_path LIKE '%.php' OR kind IN ('constant', 'property', 'enum_case') THEN kind ELSE 'method' END
                    FROM code_symbols
                    WHERE kind NOT IN ('import', 'namespace', 'http_endpoint', 'http_request') AND parent_symbol != ''
                )
                SELECT kind, COUNT(*) FROM all_mappings GROUP BY kind;
                """
            ).fetchall()
        }
        total_symbols = sum(symbol_counts.values())

        total_edges, total_files = cursor.execute(
            "SELECT (SELECT COUNT(*) FROM edges), (SELECT COUNT(*) FROM indexed_files);"
        ).fetchone()

        edge_counts_by_provenance = {
            row[0]: row[1]
            for row in cursor.execute(
                "SELECT provenance, COUNT(*) FROM edges GROUP BY provenance ORDER BY provenance;"
            ).fetchall()
        }

        test_assert_filter = (
            "rel_type = 'asserts' AND instr(source_id, '::') > 0 AND source_id NOT IN (SELECT id FROM entities)"
        )
        test_invariant_assertions, tested_invariants = cursor.execute(
            f"SELECT COUNT(*), COUNT(DISTINCT target_id) FROM edges WHERE {test_assert_filter};"
        ).fetchone()

        ast_idx = get_ast_indexer()
        try:
            total_references = int(cursor.execute("SELECT COUNT(*) FROM symbol_references;").fetchone()[0])
        except sqlite3.OperationalError:
            total_references = 0

        ast_telemetry = {
            "engine": "ast-grep (Native AST)",
            "engine_class": ast_idx.__class__.__name__,
            "total_symbols": total_symbols,
            "total_references": total_references,
            "classes": symbol_counts.get("class", 0),
            "functions": symbol_counts.get("function", 0),
            "methods": symbol_counts.get("method", 0),
            "test_bindings": symbol_counts.get("test_binding", 0),
            "symbols_by_kind": symbol_counts,
            "test_invariant_assertions": test_invariant_assertions,
            "tested_invariants": tested_invariants,
        }

        db_size_bytes = self.db_path.stat().st_size if self.db_path.exists() else 0

        from eidos.core.index.semantic import get_semantic_index_status
        from eidos.core.index.sync.cochange import get_git_cochange_status

        cochange_summary = get_git_cochange_status(conn)
        sem_full = get_semantic_index_status(conn, self.eidos_dir)
        semantic_summary = {
            "state": sem_full["state"],
            "enabled": sem_full["enabled"],
            "runtime_available": sem_full["runtime_available"],
            "model_ready": sem_full["model_ready"],
            "active_variant": sem_full["active_variant"],
            "is_complete": sem_full["is_complete"],
            "sync_in_progress": sem_full["sync_in_progress"],
            "max_inline_refresh": sem_full["max_inline_refresh"],
            "remote_embed_configured": bool(sem_full.get("remote_embed_configured", False)),
            "remote_embed_docs": bool(sem_full.get("remote_embed_docs", False)),
            "embedded_entities": sem_full["embedded_entities"],
            "total_embeddable_entities": sem_full["total_embeddable_entities"],
            "fresh_entities": sem_full["fresh_entities"],
            "stale_or_missing_entities": sem_full["stale_or_missing_entities"],
        }

        return {
            "db_path": str(self.db_path),
            "schema_version": self.SCHEMA_VERSION,
            "total_entities": total_entities,
            "total_edges": total_edges,
            "total_symbols": total_symbols,
            "total_indexed_files": total_files,
            "db_size_bytes": db_size_bytes,
            "is_dirty": dirty,
            "pending_updates": len(to_update),
            "pending_deletions": len(to_delete),
            "dirty_check_latency_ms": round(dirty_ms, 2),
            "entity_counts_by_type": type_counts,
            "edge_counts_by_provenance": edge_counts_by_provenance,
            "ast": ast_telemetry,
            "cochange": cochange_summary,
            "semantic": semantic_summary,
        }

    def get_components(self) -> list[dict[str, Any]]:
        """Retrieve all C4 containers and components from the knowledge graph index."""
        self._ensure_synced()
        conn = self._get_connection()
        rows = conn.execute(
            "SELECT id, title, type, status, domain, file_path, data_json FROM entities WHERE type IN ('tech/container', 'tech/component') ORDER BY id;"
        ).fetchall()
        return _hydrate_entity_rows(rows)

    def get_containers(self) -> list[dict[str, Any]]:
        """Retrieve all C4 containers (Level 2) from the knowledge graph index."""
        return self.get_entities(entity_type="tech/container")

    def get_entities(
        self,
        entity_type: str | None = None,
        status: str | None = None,
        *,
        bypass_debounce: bool = False,
    ) -> list[dict[str, Any]]:
        """Retrieve entities from the knowledge graph with optional type and status filtering."""
        self._ensure_synced(bypass_debounce=bypass_debounce)
        query = "SELECT id, title, type, status, domain, file_path, data_json FROM entities WHERE 1=1"
        params: list[Any] = []
        if entity_type:
            query += " AND type = ?"
            params.append(entity_type)
        if status:
            query += " AND LOWER(COALESCE(NULLIF(TRIM(status), ''), 'active')) = LOWER(?)"
            params.append(status.strip())
        query += " ORDER BY type, id;"
        conn = self._get_connection()
        rows = conn.execute(query, params).fetchall()
        return _hydrate_entity_rows(rows)

    def get_spec_catalog(
        self,
        eidos_dir: Path | None = None,
        *,
        bypass_debounce: bool = False,
    ) -> tuple[dict[str, tuple[Path, str, dict[str, Any]]], dict[str, tuple[Path, dict[str, Any]]]]:
        """Retrieve (specs_by_id, invariant_map) from the synchronized knowledge graph."""
        self._ensure_synced(bypass_debounce=bypass_debounce)
        return query_spec_catalog_in_db(
            self._get_connection(),
            eidos_dir=eidos_dir or self.eidos_dir,
            repo_root=self.root,
        )

    def compute_delta_impact(
        self,
        mutations: list[dict[str, Any]],
        sync: bool = True,
    ) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
        """Compute SpecDelta (affects, blast_radius) from the synchronized knowledge graph."""
        if sync:
            self._ensure_synced()
        return compute_delta_impact_in_db(
            self._get_connection(),
            mutations=mutations,
        )

    def get_governance_health(self, *, validation_report: Any = None) -> dict[str, Any]:
        """Compute deterministic architecture governance health metrics from the synchronized knowledge graph."""
        self._ensure_synced()
        return compute_governance_health(
            self._get_connection(),
            repo_root=self.root,
            eidos_dir=self.eidos_dir,
            validation_report=validation_report,
        )

    def get_affected_tests(
        self,
        changed_files: Sequence[str],
        *,
        include_cochange: bool = True,
        repo_config: Any = None,
    ) -> list[dict[str, Any]]:
        """Compute deterministic 4-tier affected test targets for ``changed_files`` from the synced graph."""
        from eidos.core.index.graph.affected_tests import compute_affected_tests

        self._ensure_synced()
        return compute_affected_tests(
            self._get_connection(),
            repo_root=self.root,
            eidos_dir=self.eidos_dir,
            changed_files=changed_files,
            include_cochange=include_cochange,
            repo_config=repo_config,
        )

    def evaluate_retrieval(
        self,
        *,
        window_commits: int = 100,
        max_files_per_commit: int = 15,
        top_k: int = 5,
        tier: str = "guardrails",
        use_semantic: bool | None = None,
        compare_semantic: bool = False,
        sync: bool = True,
        encode_fn: Any | None = None,
    ) -> dict[str, Any]:
        """Replay local Git commit history in read-only mode to score retrieval localization quality."""
        from eidos.core.index.eval_harness import evaluate_retrieval_from_git_history

        if sync:
            self._ensure_synced()
        report = evaluate_retrieval_from_git_history(
            self,
            window_commits=window_commits,
            max_files_per_commit=max_files_per_commit,
            top_k=top_k,
            tier=tier,
            use_semantic=use_semantic,
            compare_semantic=compare_semantic,
            encode_fn=encode_fn,
        )
        return report.to_dict()


# Thread-safe registry keyed by resolved eidos_dir so secondary worktrees never close active instances
_INDEX_INSTANCES: dict[Path, ArchitecturalIndex] = {}
_INDEX_INSTANCE: ArchitecturalIndex | None = None
_INDEX_LOCK = threading.Lock()


def get_architectural_index(
    repo_root: Path | None = None,
    eidos_dir: Path | None = None,
    db_path: Path | None = None,
    force_new: bool = False,
) -> ArchitecturalIndex:
    """Get or create a thread-safe ArchitecturalIndex instance keyed by resolved ``eidos_dir``."""
    global _INDEX_INSTANCE
    target_root, target_eidos, target_db = _resolve_index_paths(
        repo_root=repo_root,
        eidos_dir=eidos_dir,
        db_path=db_path,
    )
    key = target_eidos.resolve()
    with _INDEX_LOCK:
        existing = _INDEX_INSTANCES.get(key)
        if (
            force_new
            or existing is None
            or existing._closed
            or existing.root != target_root
            or existing.db_path != target_db
        ):
            if existing is not None:
                existing.close()
            existing = ArchitecturalIndex(db_path=db_path, repo_root=target_root, eidos_dir=target_eidos)
            _INDEX_INSTANCES[key] = existing
        _INDEX_INSTANCE = existing
        return existing


def close_cached_index(eidos_dir: Path) -> None:
    """Pop and close any cached ``ArchitecturalIndex`` instance keyed by ``eidos_dir``."""
    global _INDEX_INSTANCE
    try:
        key = Path(eidos_dir).resolve()
    except (OSError, ValueError):
        return
    with _INDEX_LOCK:
        inst = _INDEX_INSTANCES.pop(key, None)
        if inst is not None and _INDEX_INSTANCE is inst:
            _INDEX_INSTANCE = None
    if inst is not None:
        with contextlib.suppress(OSError, sqlite3.Error, ValueError):
            inst.close()


def _close_singleton_index() -> None:
    global _INDEX_INSTANCE
    with _INDEX_LOCK:
        instances = list(_INDEX_INSTANCES.values())
        _INDEX_INSTANCES.clear()
        if _INDEX_INSTANCE is not None and _INDEX_INSTANCE not in instances:
            instances.append(_INDEX_INSTANCE)
        _INDEX_INSTANCE = None
    for inst in instances:
        inst.close()


atexit.register(_close_singleton_index)
