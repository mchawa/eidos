"""Incremental sync engine and serialized WAL synchronization coordinator (CMP-INCREMENTAL-SYNC-ENGINE)."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

from eidos.core.index.ast_indexer import get_ast_indexer
from eidos.core.index.cochange import is_cochange_dirty, sync_git_cochange
from eidos.core.index.code_graph import (
    _CODE_EXTS as _CODE_EXTS,
)
from eidos.core.index.code_graph import (
    _FILE_TOKEN_RE as _FILE_TOKEN_RE,
)
from eidos.core.index.code_graph import (
    _SOURCE_AST_MEM_CACHE as _SOURCE_AST_MEM_CACHE,
)
from eidos.core.index.code_graph import (
    _TEST_BINDING_MEM_CACHE as _TEST_BINDING_MEM_CACHE,
)
from eidos.core.index.code_graph import (
    _CodeOwnershipResolver,
    _derive_ast_import_edges,
    _upsert_file_tokens_fts,
    index_source_file,
    store_code_symbols,
)
from eidos.core.index.code_graph import (
    restore_code_mappings as restore_code_mappings,
)
from eidos.core.index.fts_query import compound_identifier_subtokens, expand_architectural_synonyms
from eidos.core.index.spec_edges import (
    _iter_id_chunks,
    _project_ast_code_symbols_into_fts,
    _reconcile_invariant_coverage,
    index_test_bindings,
    prune_stale_test_binding_edges,
    rebuild_spec_edges,
)
from eidos.core.index.spec_edges import (
    delete_spec_fts_rows as delete_spec_fts_rows,
)
from eidos.core.index.storage import (
    _advisory_db_lock,
    _immediate_write_transaction,
    _resolve_conn_db_path,
    get_cached_spec_document,
    json_dumps,
    parse_json_dict,
    upsert_edge,
)
from eidos.core.index.storage import (
    build_spec_path_resolver as build_spec_path_resolver,
)
from eidos.core.index.sync_dirty import (
    _BINARY_OR_ARCHIVE_EXTS as _BINARY_OR_ARCHIVE_EXTS,
)
from eidos.core.index.sync_dirty import (
    _EXCLUDED_FILENAMES as _EXCLUDED_FILENAMES,
)
from eidos.core.index.sync_dirty import (
    _GOVERNED_TEXT_EXTS as _GOVERNED_TEXT_EXTS,
)
from eidos.core.index.sync_dirty import (
    IndexSyncStats,
    _check_php_composer_dirty,
    _compute_repo_config_sha256,
    _declared_invariant_test_binding_files,
    _delete_test_binding_artifacts,
    _evict_spec_entity_cascade,
    reconcile_code_ownership,
)
from eidos.core.index.sync_dirty import (
    _compute_php_composer_manifests_sha256 as _compute_php_composer_manifests_sha256,
)
from eidos.core.index.sync_dirty import (
    _discover_sibling_test_dirs as _discover_sibling_test_dirs,
)
from eidos.core.index.sync_dirty import (
    _extract_test_include_targets as _extract_test_include_targets,
)
from eidos.core.index.sync_dirty import (
    _is_governed_source_file as _is_governed_source_file,
)
from eidos.core.index.sync_dirty import (
    check_index_dirty as check_index_dirty,
)
from eidos.core.workspace.config import EidosConfig, load_repo_config_with_errors
from eidos.core.workspace.project import (
    STANDARD_EXCLUDED_DIRS,
    _is_dir_excluded_by_patterns,
    _safe_is_file,
    _safe_resolve_or_none,
    discover_nested_subproject_prefixes,
    discover_nested_subproject_roots,
    expand_brace_globs,
    extract_entity_paths,
    is_dotnet_bin_dir,
    is_excluded_by_config,
    is_polyglot_test_file,
)

_ASCIIDOC_ATTR_LINE_RE = re.compile(r"^:[A-Za-z0-9_-]+:.*$", re.MULTILINE)
_json_dumps = json_dumps


def sync_index(
    index: Any,
    force: bool = False,
    dirty_state: tuple[bool, list[Path], list[Path]] | None = None,
    strict: bool = False,
    *,
    _pre_data_version: int | None = None,
) -> IndexSyncStats:
    """Incrementally synchronize the index with specifications and code on disk."""
    t0 = time.perf_counter()
    stats = IndexSyncStats()
    conn = index._get_connection()
    lock_db = _resolve_conn_db_path(conn, getattr(index, "db_path", None))
    cfg, _ = load_repo_config_with_errors(eidos_dir=index.eidos_dir, repo_root=index.root)

    with _advisory_db_lock(lock_db, non_blocking=True) as got_immediate_lock:
        contended = not got_immediate_lock
        with _advisory_db_lock(lock_db, non_blocking=False, notify_wait=contended):
            _sync_index_locked(
                index,
                conn,
                stats,
                force=force,
                dirty_state=dirty_state,
                strict=strict,
                contended=contended,
                _pre_data_version=_pre_data_version,
                repo_config=cfg,
            )

    stats.duration_ms = (time.perf_counter() - t0) * 1000
    index._last_synced_check = time.monotonic()
    return stats


def _sync_index_locked(
    index: Any,
    conn: sqlite3.Connection,
    stats: IndexSyncStats,
    *,
    force: bool = False,
    dirty_state: tuple[bool, list[Path], list[Path]] | None = None,
    strict: bool = False,
    contended: bool = False,
    _pre_data_version: int | None = None,
    repo_config: EidosConfig | None = None,
) -> None:
    """Execute one serialized sync pass while holding ``index.db.lock``."""
    cfg = (
        repo_config
        if repo_config is not None
        else load_repo_config_with_errors(eidos_dir=index.eidos_dir, repo_root=index.root)[0]
    )
    ws_exclude = cfg.workspace.exclude
    current_cfg_sha = _compute_repo_config_sha256(index.eidos_dir, index.root)
    cfg_meta_row = conn.execute("SELECT value FROM metadata WHERE key = 'repo_config_sha256';").fetchone()
    stored_cfg_sha = str(cfg_meta_row[0]) if cfg_meta_row is not None else None
    config_changed = (
        force
        or (stored_cfg_sha is None and current_cfg_sha != "")
        or (stored_cfg_sha is not None and stored_cfg_sha != current_cfg_sha)
    )

    if force:
        with _immediate_write_transaction(conn):
            conn.execute("DELETE FROM indexed_files;")
            conn.execute("DELETE FROM entities;")
            conn.execute("DELETE FROM edges;")
            conn.execute("DELETE FROM code_couplings;")
            conn.execute("DELETE FROM symbol_mappings;")
            conn.execute("DELETE FROM code_symbols;")
            conn.execute("DELETE FROM symbol_references;")
            conn.execute("DELETE FROM specs_fts;")
            conn.execute("DELETE FROM file_tokens_fts;")
            conn.execute("DELETE FROM memory_freshness_cache;")
            conn.execute("DELETE FROM git_cochange_state;")
            conn.execute("DELETE FROM git_file_commits;")
            conn.execute("DELETE FROM git_cochange_pairs;")
            # Content-addressed caches (spec_validation_cache, test_binding_cache, spec_embeddings)
            # are intentionally preserved across force rebuilds; orphaned spec_embeddings rows are
            # pruned after entity reconciliation.

    if force or dirty_state is None or contended:
        dirty, to_update, deleted = index.is_dirty()
    elif _pre_data_version is not None:
        post_dv_row = conn.execute("PRAGMA data_version;").fetchone()
        post_dv = int(post_dv_row[0]) if post_dv_row else _pre_data_version
        if post_dv != _pre_data_version:
            dirty, to_update, deleted = index.is_dirty()
        else:
            dirty, to_update, deleted = dirty_state
    else:
        dirty, to_update, deleted = dirty_state
    if not dirty and not force:
        stats.was_clean = True
        return

    stats.was_clean = False

    if not force and not to_update and not deleted and not config_changed:
        ti_row = conn.execute("SELECT value FROM metadata WHERE key = 'test_imports_indexed';").fetchone()
        needs_ti = (ti_row is None or ti_row[0] != "1") and conn.execute(
            "SELECT 1 FROM indexed_files WHERE doc_type = 'code/test' LIMIT 1;"
        ).fetchone() is not None
        fts_fast_row = conn.execute("SELECT value FROM metadata WHERE key = 'ast_fts_symbols_enriched';").fetchone()
        needs_fts_fast = (fts_fast_row is None or fts_fast_row[0] != "1") and conn.execute(
            "SELECT 1 FROM indexed_files WHERE doc_type = 'code/source' LIMIT 1;"
        ).fetchone() is not None
        const_fast_row = conn.execute("SELECT value FROM metadata WHERE key = 'ast_constants_indexed';").fetchone()
        needs_const_fast = (const_fast_row is None or const_fast_row[0] != "1") and conn.execute(
            "SELECT 1 FROM indexed_files WHERE doc_type = 'code/source' LIMIT 1;"
        ).fetchone() is not None
        composer_dirty, _ = _check_php_composer_dirty(conn, index.root, ws_exclude, repo_config=cfg)
        cc_cfg = cfg.context.cochange
        if (
            not needs_ti
            and not needs_fts_fast
            and not needs_const_fast
            and not composer_dirty
            and is_cochange_dirty(
                conn,
                index.root,
                enabled=cc_cfg.enabled,
                window_commits=cc_cfg.window_commits,
                max_files_per_commit=cc_cfg.max_files_per_commit,
                half_life_days=cc_cfg.half_life_days,
            )
        ):
            with _immediate_write_transaction(conn):
                sync_git_cochange(
                    conn,
                    index.root,
                    eidos_dir=index.eidos_dir,
                    enabled=cc_cfg.enabled,
                    window_commits=cc_cfg.window_commits,
                    max_files_per_commit=cc_cfg.max_files_per_commit,
                    half_life_days=cc_cfg.half_life_days,
                    ws_exclude=ws_exclude,
                    repo_config=cfg,
                )
            return

    with _immediate_write_transaction(conn):
        specs_deleted = False
        code_deleted = False
        for d in deleted:
            d_rel = str(d).replace("\\", "/")
            row = conn.execute("SELECT doc_id, doc_type FROM indexed_files WHERE rel_path = ?", (d_rel,)).fetchone()
            conn.execute("DELETE FROM file_tokens_fts WHERE rel_path = ?;", (d_rel,))
            if row and row["doc_type"] in ("code/source", "code/test"):
                code_deleted = True
                store_code_symbols(conn, d_rel, [], [])
                conn.execute(
                    "DELETE FROM symbol_mappings WHERE symbol = ? AND kind IN ('source_path', 'inferred_path');",
                    (d_rel,),
                )
                _delete_test_binding_artifacts(conn, d_rel)
                conn.execute("DELETE FROM indexed_files WHERE rel_path = ?", (d_rel,))
            elif row and row["doc_id"]:
                doc_id = row["doc_id"]
                specs_deleted = True
                if _evict_spec_entity_cascade(conn, doc_id, d_rel, evict_code_and_edges=True):
                    surviving_rows = conn.execute(
                        "SELECT rel_path FROM indexed_files WHERE doc_id = ? AND rel_path != ? ORDER BY rel_path;",
                        (doc_id, d_rel),
                    ).fetchall()
                    for (surv_rel,) in surviving_rows:
                        surv_path = index.root / surv_rel
                        if surv_path.is_file() and surv_path not in to_update:
                            to_update.append(surv_path)
                conn.execute("DELETE FROM indexed_files WHERE rel_path = ?", (d_rel,))
            else:
                conn.execute("DELETE FROM indexed_files WHERE rel_path = ?", (d_rel,))
            stats.pruned_deleted += 1

        const_meta_row = conn.execute("SELECT value FROM metadata WHERE key = 'ast_constants_indexed';").fetchone()
        const_marker_missing = const_meta_row is None or const_meta_row[0] != "1"
        has_indexed_code_source = (
            conn.execute("SELECT 1 FROM indexed_files WHERE doc_type = 'code/source' LIMIT 1;").fetchone() is not None
        )
        needs_const_backfill = const_marker_missing and has_indexed_code_source
        if needs_const_backfill and not force:
            seen_code_paths = {
                resolved
                for p in to_update
                if p.suffix != ".adoc" and (resolved := _safe_resolve_or_none(p)) is not None
            }
            for (src_rel,) in conn.execute(
                "SELECT rel_path FROM indexed_files WHERE doc_type = 'code/source' ORDER BY rel_path;"
            ).fetchall():
                src_path = index.root / src_rel
                if _safe_is_file(src_path):
                    resolved_src = _safe_resolve_or_none(src_path)
                    if resolved_src is not None and resolved_src not in seen_code_paths:
                        to_update.append(src_path)
                        seen_code_paths.add(resolved_src)

        spec_updates = [p for p in to_update if p.suffix == ".adoc"]
        code_updates = [p for p in to_update if p.suffix != ".adoc"]

        stats.total_specs_scanned = len(spec_updates)
        cached_rows: dict[str, sqlite3.Row] = {}
        if spec_updates:
            try:
                for row in conn.execute("SELECT file_path, mtime_ns, sha256, doc_json FROM spec_validation_cache"):
                    cached_rows[row["file_path"]] = row
            except sqlite3.Error:
                pass
        parsed_specs: list[tuple[Path, str, float, str, Any]] = []
        for p in spec_updates:
            try:
                rel_p = str(p.relative_to(index.root)).replace("\\", "/")
            except ValueError:
                rel_p = str(p).replace("\\", "/")

            try:
                st = p.stat()
                mtime = st.st_mtime
            except OSError:
                continue
            doc, sha, _ = get_cached_spec_document(
                p,
                mtime_ns=st.st_mtime_ns,
                st_size=st.st_size,
                cached_row=cached_rows.get(rel_p),
            )
            if doc is None or not sha:
                continue
            parsed_specs.append((p, rel_p, mtime, sha, doc))

        updated_rel_paths: set[str] = set()
        updated_spec_doc_ids: set[str] = set()
        any_doc_id_renamed = False
        queued_spec_rel_paths = {rel_p for _, rel_p, _, _, _ in parsed_specs}
        deleted_rel_paths = {str(d).replace("\\", "/") for d in deleted}
        requeued_specs: list[tuple[Path, str, float, str, Any]] = []
        for _p, rel_p, _mtime, _sha, doc in parsed_specs:
            new_doc_id = doc.doc_id or _p.stem
            updated_spec_doc_ids.add(new_doc_id)
            existing_row = conn.execute(
                "SELECT doc_id FROM indexed_files WHERE rel_path = ?;",
                (rel_p,),
            ).fetchone()
            if existing_row is not None:
                updated_rel_paths.add(rel_p)
                old_doc_id = existing_row["doc_id"]
                if old_doc_id:
                    updated_spec_doc_ids.add(old_doc_id)
                    renamed_from_old = old_doc_id != new_doc_id
                    if renamed_from_old:
                        any_doc_id_renamed = True
                    was_sole_old = _evict_spec_entity_cascade(
                        conn,
                        old_doc_id,
                        rel_p,
                        evict_code_and_edges=renamed_from_old,
                    )
                    if was_sole_old and renamed_from_old:
                        surviving_dup_rows = conn.execute(
                            "SELECT rel_path FROM indexed_files WHERE doc_id = ? AND rel_path != ? ORDER BY rel_path;",
                            (old_doc_id, rel_p),
                        ).fetchall()
                        for (surv_rel,) in surviving_dup_rows:
                            if surv_rel in queued_spec_rel_paths or surv_rel in deleted_rel_paths:
                                continue
                            surv_p = index.root / surv_rel
                            if not surv_p.is_file() or surv_p.suffix != ".adoc":
                                continue
                            try:
                                surv_st = surv_p.stat()
                            except OSError:
                                continue
                            surv_doc, surv_sha, _ = get_cached_spec_document(
                                surv_p,
                                mtime_ns=surv_st.st_mtime_ns,
                                st_size=surv_st.st_size,
                                cached_row=cached_rows.get(surv_rel),
                            )
                            if surv_doc is not None and surv_sha:
                                queued_spec_rel_paths.add(surv_rel)
                                requeued_specs.append((surv_p, surv_rel, surv_st.st_mtime, surv_sha, surv_doc))
                else:
                    _evict_spec_entity_cascade(conn, "", rel_p, evict_code_and_edges=True)
                if new_doc_id != old_doc_id:
                    any_doc_id_renamed = True
                    _evict_spec_entity_cascade(conn, new_doc_id, rel_p, evict_code_and_edges=True)

        for surv_p, surv_rel, surv_mtime, surv_sha, surv_doc in requeued_specs:
            surv_doc_id = surv_doc.doc_id or surv_p.stem
            updated_spec_doc_ids.add(surv_doc_id)
            updated_rel_paths.add(surv_rel)
            parsed_specs.append((surv_p, surv_rel, surv_mtime, surv_sha, surv_doc))
            spec_updates.append(surv_p)
            stats.total_specs_scanned += 1

        fresh_base_symbols: dict[str, str] = {}
        for p, rel_p, mtime, sha, doc in parsed_specs:
            doc_id = doc.doc_id or p.stem
            fm = doc.frontmatter or {}
            model = doc.model
            doc_type = doc.doc_type or "unknown"

            if rel_p in updated_rel_paths:
                stats.updated_modified += 1
            else:
                stats.indexed_new += 1

            try:
                spec_raw_text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                spec_raw_text = f"{_json_dumps(fm)}\n{doc.title or ''}\n{doc.body or ''}"

            collision = conn.execute(
                "SELECT file_path FROM entities WHERE id = ? AND file_path != ?;",
                (doc_id, rel_p),
            ).fetchone()
            if collision is not None:
                msg = f"Duplicate entity ID '{doc_id}' in '{rel_p}' (already indexed from '{collision['file_path']}')"
                stats.duplicate_id_collisions.append(msg)
                if strict:
                    raise ValueError(msg)
                conn.execute(
                    """
                    INSERT OR REPLACE INTO indexed_files (rel_path, mtime, sha256, doc_id, doc_type)
                    VALUES (?, ?, ?, ?, ?);
                    """,
                    (rel_p, mtime, sha, doc_id, doc_type),
                )
                _upsert_file_tokens_fts(conn, rel_p, doc_type, spec_raw_text)
                continue

            title = doc.title or model.title or doc_id
            status = model.status or "active"
            domain = model.effective_domain()
            pkg_list = model.source_paths()
            source_path = pkg_list[0] if pkg_list else ""
            container_type = model.container_type or ""

            conn.execute(
                """
                INSERT INTO entities
                (id, type, title, status, domain, file_path, data_json)
                VALUES (?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    doc_id,
                    doc_type,
                    title,
                    status,
                    domain,
                    rel_p,
                    _json_dumps(fm),
                ),
            )

            if doc_type == "tech/contract":
                spec_file = model.specification_file
                if spec_file:
                    conn.execute(
                        "INSERT OR IGNORE INTO symbol_mappings VALUES (?, ?, 'specification_file');",
                        (spec_file, doc_id),
                    )
                conn.execute("INSERT OR IGNORE INTO symbol_mappings VALUES (?, ?, 'contract_path');", (rel_p, doc_id))

            invariants_to_index = []
            if (
                doc_type
                in ("product/capability", "product/domain", "product/policy", "tech/component", "tech/container")
                or model.invariants
                or model.technical.invariants
            ):
                invariants_to_index = model.all_invariants()

            for inv_model in invariants_to_index:
                iid = inv_model.id
                if iid:
                    inv_collision = conn.execute(
                        "SELECT file_path FROM entities WHERE id = ? AND file_path != ?;",
                        (iid, rel_p),
                    ).fetchone()
                    if inv_collision is not None:
                        inv_msg = (
                            f"Duplicate invariant ID '{iid}' in '{rel_p}' "
                            f"(already indexed from '{inv_collision['file_path']}')"
                        )
                        stats.duplicate_id_collisions.append(inv_msg)
                        if strict:
                            raise ValueError(inv_msg)
                        continue
                    rule = inv_model.rule or ""
                    test = inv_model.effective_test_binding()
                    test_file = test.split("::")[0] if test else ""
                    inv_data = {
                        "id": iid,
                        "rule": rule,
                        "test_binding": test,
                        "source_id": doc_id,
                        "source_doc_type": doc_type,
                        "category": fm.get("category") if doc_type == "product/policy" else None,
                        "severity": fm.get("severity") if doc_type == "product/policy" else None,
                        "capability_id": doc_id if doc_type == "product/capability" else None,
                        "policy_id": doc_id if doc_type == "product/policy" else None,
                        "container_id": (
                            doc_id
                            if doc_type == "tech/container"
                            else (model.container if doc_type == "tech/component" else None)
                        ),
                        "component_id": doc_id if doc_type == "tech/component" else None,
                        "has_test_coverage": False,
                        "matching_tests": [],
                    }
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO entities
                        (id, type, title, status, domain, file_path, data_json)
                        VALUES (?, 'invariant', ?, 'active', ?, ?, ?);
                        """,
                        (iid, rule, domain, rel_p, _json_dumps(inv_data)),
                    )

                    test_str = str(test or "")
                    rule_str = str(rule or "")
                    test_func = test_str.split("::", 1)[1] if "::" in test_str else ""
                    inv_synonyms = expand_architectural_synonyms(rule_str)
                    conn.execute("DELETE FROM specs_fts WHERE entity_id = ?", (iid,))
                    conn.execute(
                        """
                        INSERT INTO specs_fts (entity_id, title, jtbd_or_rule, body_text, keywords, symbols)
                        VALUES (?, '', ?, ?, ?, ?);
                        """,
                        (
                            iid,
                            rule_str,
                            str(title or ""),
                            " ".join(str(x) for x in (iid, "invariant", domain, doc_id, inv_synonyms) if x),
                            " ".join(
                                x for x in (test_str, compound_identifier_subtokens(f"{test_func} {rule_str}")) if x
                            ),
                        ),
                    )

                    if test:
                        conn.execute(
                            "INSERT OR IGNORE INTO symbol_mappings VALUES (?, ?, 'test_binding');",
                            (test_file, iid),
                        )

            for pkg_entry in pkg_list:
                conn.execute(
                    "INSERT OR IGNORE INTO symbol_mappings VALUES (?, ?, 'package_path');", (pkg_entry, doc_id)
                )
            for owned_pat in extract_entity_paths(fm):
                conn.execute("INSERT OR IGNORE INTO symbol_mappings VALUES (?, ?, 'owned_path');", (owned_pat, doc_id))

            for pkg_item in pkg_list:
                for exp_pkg in expand_brace_globs(pkg_item):
                    if any(ch in exp_pkg for ch in "*?") or not (index.root / exp_pkg).is_file():
                        continue
                    conn.execute(
                        "INSERT OR IGNORE INTO symbol_mappings VALUES (?, ?, 'source_path');", (exp_pkg, doc_id)
                    )

            restore_code_mappings(conn, doc_id)

            jtbd_parts: list[str] = []
            if doc_type == "product/policy":
                jtbd_parts.extend(inv.rule for inv in model.invariants if inv.rule)
            if doc_type == "agent/memory":
                mem_summary = str(fm.get("summary") or "").strip()
                if mem_summary:
                    jtbd_parts.append(mem_summary)
            if model.intent and model.intent.motivation:
                jtbd_parts.append(model.intent.motivation)
            jtbd_or_rule = " ".join(jtbd_parts)
            body_no_attrs = _ASCIIDOC_ATTR_LINE_RE.sub(" ", doc.body or "")
            body_clean = re.sub(r"[{}\[\]=:#*`]", " ", body_no_attrs)
            decision_ids: list[str] = []
            decision_texts: list[str] = []
            for dec in model.all_decisions():
                did = str(dec.id or "").strip()
                if did:
                    decision_ids.append(did)
                grad_ref = str(dec.graduated_from or "").strip()
                if grad_ref:
                    decision_ids.append(grad_ref)
                for fval in (dec.title, dec.decision, dec.rationale):
                    if fval and str(fval).strip():
                        decision_texts.append(str(fval).strip())
                for alt in dec.rejected_alternatives:
                    for aval in (alt.option, alt.reason_rejected):
                        if aval and str(aval).strip():
                            decision_texts.append(str(aval).strip())
            if decision_texts:
                body_clean = f"{body_clean} " + re.sub(r"[{}\[\]=:#*`]", " ", " ".join(decision_texts))
            mem_keyword_parts: list[str] = []
            if doc_type == "agent/memory":
                mem_cat = str(fm.get("category") or "").strip()
                if mem_cat:
                    mem_keyword_parts.append(mem_cat)
                raw_mem_targets = fm.get("targets")
                mem_targets = raw_mem_targets if isinstance(raw_mem_targets, dict) else {}
                raw_ent_t = mem_targets.get("entities")
                for ent_t in raw_ent_t if isinstance(raw_ent_t, list) else []:
                    if isinstance(ent_t, str) and ent_t.strip():
                        mem_keyword_parts.append(ent_t.strip())
                raw_path_t = mem_targets.get("paths")
                for path_t in raw_path_t if isinstance(raw_path_t, list) else []:
                    if isinstance(path_t, str) and path_t.strip():
                        mem_keyword_parts.append(path_t.strip())
            spec_synonyms = expand_architectural_synonyms(f"{title or ''} {jtbd_or_rule or ''}")
            keywords = " ".join(
                x
                for x in [
                    doc_id,
                    doc_type,
                    domain,
                    container_type,
                    source_path,
                    *decision_ids,
                    *mem_keyword_parts,
                    spec_synonyms,
                ]
                if x
            )
            symbols = ""
            decompounded = compound_identifier_subtokens(f"{title or ''} {jtbd_or_rule or ''} {body_clean}")
            if decompounded:
                symbols = decompounded.strip()
            norm_rel_slash = f"/{rel_p.lstrip('/')}"
            is_archived_delta = doc_type == "delta/mutation" and "/deltas/archive/" in norm_rel_slash
            is_inactive_memory = doc_type == "agent/memory" and (
                str(status).strip().lower() != "active" or "/memory/archive/" in norm_rel_slash
            )
            if not is_archived_delta and not is_inactive_memory:
                fresh_base_symbols[doc_id] = symbols
                conn.execute(
                    """
                    INSERT INTO specs_fts (entity_id, title, jtbd_or_rule, body_text, keywords, symbols)
                    VALUES (?, ?, ?, ?, ?, ?);
                    """,
                    (doc_id, title, jtbd_or_rule, body_clean, keywords, symbols),
                )

            conn.execute(
                """
                INSERT OR REPLACE INTO indexed_files (rel_path, mtime, sha256, doc_id, doc_type)
                VALUES (?, ?, ?, ?, ?);
                """,
                (rel_p, mtime, sha, doc_id, doc_type),
            )
            _upsert_file_tokens_fts(conn, rel_p, doc_type, spec_raw_text)

        if spec_updates or specs_deleted:
            inc_ids = (
                updated_spec_doc_ids
                if (not force and not specs_deleted and not any_doc_id_renamed and updated_spec_doc_ids)
                else None
            )
            rebuild_spec_edges(conn, updated_doc_ids=inc_ids)

        ast_idx = get_ast_indexer()
        resolver = _CodeOwnershipResolver(conn)
        pkg_dirs = resolver.package_dirs()
        processed_code: set[str] = set()
        ownership_changed_ids: set[str] = set()
        if config_changed:
            conn.execute("DELETE FROM test_binding_cache;")
        explicit_test_bindings = _declared_invariant_test_binding_files(conn)
        for p in code_updates:
            if not p.is_file():
                continue
            try:
                rel_p = str(p.relative_to(index.root)).replace("\\", "/")
            except ValueError:
                rel_p = str(p).replace("\\", "/")

            st = p.stat()
            mtime = st.st_mtime
            raw_bytes = p.read_bytes()
            sha = hashlib.sha256(raw_bytes).hexdigest()

            is_explicit_tb = rel_p in explicit_test_bindings and not (
                cfg.workspace.tests.exclude and is_excluded_by_config(rel_p, cfg.workspace.tests.exclude)
            )
            is_test = is_explicit_tb or is_polyglot_test_file(
                rel_p,
                repo_root=index.root,
                eidos_dir=index.eidos_dir,
                package_paths=pkg_dirs,
                repo_config=cfg,
            )

            existing = conn.execute(
                "SELECT doc_id, doc_type FROM indexed_files WHERE rel_path = ?", (rel_p,)
            ).fetchone()
            if existing:
                stats.updated_modified += 1
            else:
                stats.indexed_new += 1

            prev_code_owners = {
                str(r[0])
                for r in conn.execute(
                    "SELECT DISTINCT entity_id FROM code_symbols WHERE file_path = ? AND is_test = 0;",
                    (rel_p,),
                ).fetchall()
                if r[0] and str(r[0]) not in ("source", "tests")
            }
            if (
                existing
                and existing["doc_type"] == "code/source"
                and existing["doc_id"]
                and str(existing["doc_id"]) not in ("source", "tests")
            ):
                prev_code_owners.add(str(existing["doc_id"]))

            if is_test:
                ownership_changed_ids.update(prev_code_owners)
                conn.execute("DELETE FROM symbol_mappings WHERE symbol = ? AND kind = 'source_path';", (rel_p,))
                index_test_bindings(conn, ast_idx, p, rel_p, sha=sha, raw_bytes=raw_bytes, mtime_ns=st.st_mtime_ns)
                conn.execute(
                    """
                    INSERT OR REPLACE INTO indexed_files (rel_path, mtime, sha256, doc_id, doc_type)
                    VALUES (?, ?, ?, 'tests', 'code/test');
                    """,
                    (rel_p, mtime, sha),
                )
            else:
                new_code_owners = {eid for eid in resolver.owners(rel_p) if eid and eid not in ("source", "tests")}
                if prev_code_owners != new_code_owners:
                    ownership_changed_ids.update(prev_code_owners | new_code_owners)
                _delete_test_binding_artifacts(conn, rel_p)
                index_source_file(conn, ast_idx, p, rel_p, mtime, sha, resolver, raw_bytes=raw_bytes)
                processed_code.add(rel_p)

        if force or spec_updates or specs_deleted or config_changed:
            reconciled_ids = reconcile_code_ownership(index, conn, ast_idx, resolver, processed_code, repo_config=cfg)
            if reconciled_ids:
                ownership_changed_ids.update(reconciled_ids)

        composer_changed_db, current_composer_sha = _check_php_composer_dirty(
            conn, index.root, ws_exclude, repo_config=cfg
        )
        composer_changed = force or composer_changed_db

        if (
            force
            or spec_updates
            or specs_deleted
            or processed_code
            or ownership_changed_ids
            or code_deleted
            or config_changed
            or composer_changed
        ):
            _derive_ast_import_edges(conn, resolver, repo_root=index.root, repo_config=cfg)

        if force or spec_updates or specs_deleted or processed_code or code_deleted or config_changed:
            conn.execute("DELETE FROM symbol_mappings WHERE kind = 'inferred_path';")
            conn.execute(
                """
                DELETE FROM edges
                WHERE rel_type = 'styles_container'
                   OR (
                       rel_type = 'styled_by'
                       AND source_id NOT LIKE 'CLT-%'
                       AND source_id NOT LIKE 'UIC-%'
                       AND source_id NOT IN (SELECT id FROM entities WHERE type IN ('design/client', 'design/ui-component'))
                   );
                """
            )
            client_cnt_rows = conn.execute(
                "SELECT source_id, target_id FROM edges WHERE rel_type = 'implemented_by' AND source_id LIKE 'CLT-%';"
            ).fetchall()
            for clt_id, cnt_id in client_cnt_rows:
                cnt_paths = [
                    r[0]
                    for r in conn.execute(
                        """
                        SELECT DISTINCT symbol FROM symbol_mappings
                        WHERE kind IN ('owned_path', 'package_path', 'source_path')
                          AND (entity_id = ? OR entity_id IN (
                              SELECT target_id FROM edges WHERE source_id = ? AND rel_type = 'contains_component'
                          ));
                        """,
                        (cnt_id, cnt_id),
                    ).fetchall()
                ]
                for pat in cnt_paths:
                    conn.execute(
                        "INSERT OR IGNORE INTO symbol_mappings VALUES (?, ?, 'inferred_path');",
                        (pat, clt_id),
                    )
                ds_rows = conn.execute(
                    """
                    WITH RECURSIVE ds_tree(ds_id) AS (
                        SELECT target_id FROM edges WHERE source_id = ? AND rel_type = 'styled_by'
                        UNION
                        SELECT e.target_id FROM edges e JOIN ds_tree d ON e.source_id = d.ds_id
                        WHERE e.rel_type = 'extends'
                    )
                    SELECT DISTINCT ds_id FROM ds_tree;
                    """,
                    (clt_id,),
                ).fetchall()
                for (ds_id,) in ds_rows:
                    upsert_edge(conn, cnt_id, ds_id, "styled_by", "declared_spec", f"client:{clt_id}")
                    upsert_edge(conn, ds_id, cnt_id, "styles_container", "declared_spec", f"client:{clt_id}")
                    for pat in cnt_paths:
                        conn.execute(
                            "INSERT OR IGNORE INTO symbol_mappings VALUES (?, ?, 'inferred_path');",
                            (pat, ds_id),
                        )

        fts_enrich_meta = conn.execute("SELECT value FROM metadata WHERE key = 'ast_fts_symbols_enriched';").fetchone()
        needs_fts_backfill = fts_enrich_meta is None or fts_enrich_meta[0] != "1"
        if (
            force
            or spec_updates
            or specs_deleted
            or processed_code
            or ownership_changed_ids
            or code_deleted
            or config_changed
            or needs_fts_backfill
            or needs_const_backfill
        ):
            fts_target_ids: set[str] | None = None
            if not (
                force
                or specs_deleted
                or code_deleted
                or any_doc_id_renamed
                or config_changed
                or needs_fts_backfill
                or needs_const_backfill
            ):
                fts_target_ids = set(updated_spec_doc_ids) | ownership_changed_ids
                if processed_code:
                    for fp in processed_code:
                        fts_target_ids.update(resolver.owners(fp))
                    for code_chunk in _iter_id_chunks(sorted(processed_code)):
                        ph_code = ",".join("?" for _ in code_chunk)
                        for (owner_id,) in conn.execute(
                            f"SELECT DISTINCT entity_id FROM code_symbols WHERE file_path IN ({ph_code});",
                            tuple(code_chunk),
                        ).fetchall():
                            if owner_id:
                                fts_target_ids.add(owner_id)
                if any(
                    conn.execute(
                        "SELECT 1 FROM entities WHERE id = ? AND type IN ('tech/container', 'tech/component', 'tech/contract');",
                        (uid,),
                    ).fetchone()
                    for uid in updated_spec_doc_ids
                ):
                    for (cid,) in conn.execute(
                        "SELECT id FROM entities WHERE type IN ('tech/container', 'tech/component', 'tech/contract');"
                    ).fetchall():
                        fts_target_ids.add(cid)
            _project_ast_code_symbols_into_fts(
                conn,
                target_entity_ids=fts_target_ids,
                fresh_base_symbols=fresh_base_symbols,
            )
            if needs_fts_backfill:
                conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('ast_fts_symbols_enriched', '1');")
            if const_marker_missing or force:
                conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('ast_constants_indexed', '1');")

        if spec_updates:
            conn.execute(
                """
                INSERT OR IGNORE INTO symbol_mappings (symbol, entity_id, kind)
                SELECT substr(source_id, 1, instr(source_id, '::') - 1), target_id, 'test_binding'
                FROM edges
                WHERE rel_type = 'asserts'
                  AND instr(source_id, '::') > 0
                  AND target_id IN (SELECT id FROM entities WHERE type = 'invariant');
                """
            )

        ti_meta_row = conn.execute("SELECT value FROM metadata WHERE key = 'test_imports_indexed';").fetchone()
        needs_test_import_backfill = ti_meta_row is None or ti_meta_row[0] != "1"
        needs_unindexed_test_scan = False
        if spec_updates and not force:
            for inv_json, inv_id in conn.execute(
                "SELECT data_json, id FROM entities WHERE type = 'invariant';"
            ).fetchall():
                idata = parse_json_dict(inv_json)
                tb_str = str(idata.get("test_binding") or "").strip()
                if not tb_str:
                    has_edge = conn.execute(
                        "SELECT 1 FROM edges WHERE rel_type = 'asserts' AND target_id = ? AND instr(source_id, '::') > 0 LIMIT 1;",
                        (inv_id,),
                    ).fetchone()
                    if not has_edge:
                        needs_unindexed_test_scan = True
                        break

        nested_roots = set(discover_nested_subproject_roots(index.root, repo_config=cfg))
        nested_dir_strs = {os.path.normpath(str(nr)) for nr in nested_roots}
        nested_prefixes = discover_nested_subproject_prefixes(index.root, repo_config=cfg)
        candidate_test_files: dict[str, Path] = {}
        pkg_abs_dirs = [(index.root / pd).resolve() for pd in sorted(pkg_dirs)]
        sibling_test_dirs = _discover_sibling_test_dirs(
            index.root,
            pkg_abs_dirs,
            nested_dir_strs,
            ws_exclude=ws_exclude,
        )
        inc_test_dirs, inc_test_files = _extract_test_include_targets(
            index.root,
            cfg.workspace.tests.include,
            nested_dir_strs,
            ws_exclude,
        )
        test_scan_roots: list[Path] = []
        seen_scan_roots: set[Path] = set()
        for cand_root in [
            *(index.root / std for std in ("tests", "test", *sorted(pkg_dirs))),
            *(Path(sd) for sd in sibling_test_dirs),
            *(Path(id_) for id_ in inc_test_dirs),
        ]:
            res_cand = cand_root.resolve()
            if res_cand not in seen_scan_roots and res_cand.is_dir() and res_cand not in nested_roots:
                if ws_exclude:
                    try:
                        rel_cand = res_cand.relative_to(index.root.resolve()).as_posix()
                    except ValueError:
                        rel_cand = ""
                    if rel_cand and _is_dir_excluded_by_patterns(rel_cand, ws_exclude):
                        continue
                seen_scan_roots.add(res_cand)
                test_scan_roots.append(res_cand)

        for inc_f in inc_test_files:
            tp = Path(inc_f)
            if tp.suffix.lower() in _CODE_EXTS and tp.is_file():
                try:
                    rel_t = str(tp.relative_to(index.root)).replace("\\", "/")
                except ValueError:
                    rel_t = str(tp).replace("\\", "/")
                if nested_prefixes and rel_t.startswith(nested_prefixes):
                    continue
                if ws_exclude and is_excluded_by_config(rel_t, ws_exclude):
                    continue
                if is_polyglot_test_file(
                    rel_t,
                    repo_root=index.root,
                    eidos_dir=index.eidos_dir,
                    package_paths=pkg_dirs,
                    repo_config=cfg,
                ):
                    candidate_test_files.setdefault(rel_t, tp)

        for tests_dir in test_scan_roots:
            for dirpath, dirnames, filenames in os.walk(str(tests_dir)):
                next_tdirs: list[str] = []
                for d in dirnames:
                    child = Path(dirpath) / d
                    if (
                        d in STANDARD_EXCLUDED_DIRS
                        or d.startswith(".")
                        or child.resolve() in nested_roots
                        or is_dotnet_bin_dir(child)
                    ):
                        continue
                    if ws_exclude:
                        try:
                            rel_td = child.relative_to(index.root).as_posix()
                        except ValueError:
                            rel_td = d
                        if _is_dir_excluded_by_patterns(rel_td, ws_exclude):
                            continue
                    next_tdirs.append(d)
                dirnames[:] = next_tdirs
                for fn in filenames:
                    tp = Path(dirpath) / fn
                    if tp.suffix.lower() not in _CODE_EXTS:
                        continue
                    try:
                        rel_t = str(tp.relative_to(index.root)).replace("\\", "/")
                    except ValueError:
                        rel_t = str(tp).replace("\\", "/")
                    if nested_prefixes and rel_t.startswith(nested_prefixes):
                        continue
                    if ws_exclude and is_excluded_by_config(rel_t, ws_exclude):
                        continue
                    if is_polyglot_test_file(
                        rel_t,
                        repo_root=index.root,
                        eidos_dir=index.eidos_dir,
                        package_paths=pkg_dirs,
                        repo_config=cfg,
                    ):
                        candidate_test_files.setdefault(rel_t, tp)

        root_res = index.root.resolve()
        for (tb_sym,) in conn.execute(
            "SELECT DISTINCT symbol FROM symbol_mappings WHERE kind = 'test_binding';"
        ).fetchall():
            if not tb_sym:
                continue
            abs_tb = _safe_resolve_or_none(index.root / str(tb_sym).strip())
            if abs_tb is None or not abs_tb.is_relative_to(root_res):
                continue
            rel_tb = abs_tb.relative_to(root_res).as_posix()
            if _safe_is_file(abs_tb) and abs_tb.suffix.lower() in _CODE_EXTS:
                if nested_prefixes and rel_tb.startswith(nested_prefixes):
                    continue
                if ws_exclude and is_excluded_by_config(rel_tb, ws_exclude):
                    continue
                if cfg.workspace.tests.exclude and is_excluded_by_config(rel_tb, cfg.workspace.tests.exclude):
                    continue
                candidate_test_files.setdefault(rel_tb, abs_tb)

        for rel_t, tp in sorted(candidate_test_files.items()):
            cached_entry = conn.execute(
                "SELECT mtime, sha256, doc_type FROM indexed_files WHERE rel_path = ?;",
                (rel_t,),
            ).fetchone()
            stat = tp.stat()
            if (
                not cached_entry
                or cached_entry["doc_type"] != "code/test"
                or abs(stat.st_mtime - cached_entry["mtime"]) > 1e-7
                or force
                or config_changed
                or needs_unindexed_test_scan
                or needs_test_import_backfill
            ):
                if cached_entry and cached_entry["doc_type"] != "code/test":
                    store_code_symbols(conn, rel_t, [], [])
                    conn.execute("DELETE FROM symbol_mappings WHERE symbol = ? AND kind = 'source_path';", (rel_t,))
                t_raw_bytes = tp.read_bytes()
                t_sha = hashlib.sha256(t_raw_bytes).hexdigest()
                conn.execute(
                    """
                    INSERT OR REPLACE INTO indexed_files (rel_path, mtime, sha256, doc_id, doc_type)
                    VALUES (?, ?, ?, 'tests', 'code/test');
                    """,
                    (rel_t, stat.st_mtime, t_sha),
                )
                index_test_bindings(
                    conn, ast_idx, tp, rel_t, sha=t_sha, raw_bytes=t_raw_bytes, mtime_ns=stat.st_mtime_ns
                )

        if any(rel_t.lower().endswith(".php") for rel_t in candidate_test_files):
            _, refreshed_composer_sha = _check_php_composer_dirty(
                conn,
                index.root,
                ws_exclude,
                nested_dir_strs=nested_dir_strs,
            )
            if refreshed_composer_sha != current_composer_sha:
                current_composer_sha = refreshed_composer_sha
                if not (
                    force
                    or spec_updates
                    or specs_deleted
                    or processed_code
                    or code_deleted
                    or config_changed
                    or composer_changed
                ):
                    _derive_ast_import_edges(conn, resolver, repo_root=index.root, repo_config=cfg)

        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('test_imports_indexed', '1');")
        conn.execute(
            "INSERT OR REPLACE INTO metadata (key, value) VALUES ('repo_config_sha256', ?);",
            (current_cfg_sha,),
        )
        conn.execute(
            "INSERT OR REPLACE INTO metadata (key, value) VALUES ('php_composer_manifests_sha256', ?);",
            (current_composer_sha,),
        )

        conn.execute(
            """
            UPDATE OR IGNORE edges
            SET target_id = (
                SELECT doc_id FROM indexed_files
                WHERE doc_type NOT IN ('code/source', 'code/test')
                  AND (
                      rel_path = edges.target_id
                      OR 'eidos/' || rel_path = edges.target_id
                      OR rel_path = 'eidos/' || edges.target_id
                      OR (
                          length(rel_path) > length(edges.target_id)
                          AND substr(rel_path, -(length(edges.target_id) + 1)) = '/' || edges.target_id
                      )
                  )
                ORDER BY length(rel_path) ASC
                LIMIT 1
            )
            WHERE target_id NOT IN (SELECT id FROM entities);
            """
        )
        conn.execute(
            """
            DELETE FROM edges
            WHERE target_id NOT IN (SELECT id FROM entities)
              AND rel_type NOT IN ('consumes_api', 'promoted_to');
            """
        )
        conn.execute(
            """
            UPDATE OR IGNORE edges
            SET source_id = (
                SELECT doc_id FROM indexed_files
                WHERE doc_type NOT IN ('code/source', 'code/test')
                  AND (
                      rel_path = edges.source_id
                      OR 'eidos/' || rel_path = edges.source_id
                      OR rel_path = 'eidos/' || edges.source_id
                      OR (
                          length(rel_path) > length(edges.source_id)
                          AND substr(rel_path, -(length(edges.source_id) + 1)) = '/' || edges.source_id
                      )
                  )
                ORDER BY length(rel_path) ASC
                LIMIT 1
            )
            WHERE source_id NOT IN (SELECT id FROM entities)
              AND rel_type != 'asserts';
            """
        )
        conn.execute(
            """
            DELETE FROM edges
            WHERE source_id NOT IN (SELECT id FROM entities)
              AND rel_type != 'asserts';
            """
        )
        conn.execute(
            """
            DELETE FROM spec_embeddings
            WHERE entity_id NOT IN (
                SELECT id FROM entities WHERE type NOT IN ('delta/mutation', 'product/exploration')
            )
               OR entity_id NOT IN (SELECT entity_id FROM specs_fts);
            """
        )
        if specs_deleted or code_deleted or config_changed:
            conn.execute("DELETE FROM memory_freshness_cache;")
        else:
            conn.execute(
                "DELETE FROM memory_freshness_cache WHERE memory_id NOT IN (SELECT id FROM entities WHERE type = 'agent/memory');"
            )
        prune_stale_test_binding_edges(conn)
        _reconcile_invariant_coverage(index, conn, ast_idx, repo_config=cfg)
        cc_cfg = cfg.context.cochange
        sync_git_cochange(
            conn,
            index.root,
            eidos_dir=index.eidos_dir,
            enabled=cc_cfg.enabled,
            window_commits=cc_cfg.window_commits,
            max_files_per_commit=cc_cfg.max_files_per_commit,
            half_life_days=cc_cfg.half_life_days,
            force=bool(force or config_changed),
            ws_exclude=ws_exclude,
            repo_config=cfg,
            reproject_edges=bool(
                force
                or spec_updates
                or specs_deleted
                or processed_code
                or code_deleted
                or config_changed
                or composer_changed
            ),
        )
