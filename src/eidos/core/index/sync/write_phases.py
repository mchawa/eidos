"""Typed phase stages for the serialized incremental sync write transaction."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eidos.core.index.ast.iac import STRUCTURAL_CONFIG_EXTS
from eidos.core.index.ast.indexer import get_ast_indexer
from eidos.core.index.graph.fts_query import compound_identifier_subtokens, expand_architectural_synonyms
from eidos.core.index.graph.storage import get_cached_spec_document, json_dumps, parse_json_dict
from eidos.core.index.sync.cochange import _get_index_cochange_git_source, sync_git_cochange
from eidos.core.index.sync.code_graph import (
    _CODE_EXTS,
    _check_polyglot_manifests_dirty,
    _CodeOwnershipResolver,
    _derive_ast_import_edges,
    _upsert_file_tokens_fts,
    index_source_file,
    restore_code_mappings,
    store_code_symbols,
)
from eidos.core.index.sync.dirty import (
    IndexSyncStats,
    _check_php_composer_dirty,
    _declared_invariant_test_binding_files,
    _delete_test_binding_artifacts,
    _discover_sibling_test_dirs,
    _evict_spec_entity_cascade,
    _extract_test_include_targets,
)
from eidos.core.index.sync.polyglot_manifests import _refresh_test_manifest_digests
from eidos.core.index.sync.spec_edges import (
    _build_security_fts_fields,
    _is_allowed_test_binding_for_repo,
    _is_under_nested_prefixes,
    _iter_id_chunks,
    _load_contained_spec_updates,
    _project_design_client_edges,
    _read_file_stat_bytes,
    _reconcile_invariant_coverage,
    _resolve_and_prune_dangling_spec_edges,
    _resolve_contained_code_file,
    _resolve_contained_spec_file,
    _validate_contained_spec_path,
    index_test_bindings,
    prune_stale_test_binding_edges,
    rebuild_spec_edges,
)
from eidos.core.workspace.config import EidosConfig, _is_symlink_or_junction
from eidos.core.workspace.project import (
    STANDARD_EXCLUDED_DIRS,
    _is_dir_excluded_by_patterns,
    _safe_is_file,
    _safe_resolve_or_none,
    expand_brace_globs,
    extract_entity_paths,
    is_dotnet_bin_dir,
    is_excluded_by_config,
    is_polyglot_test_file,
    parse_test_binding,
)


def _is_spec_update_path(path: Path, ctx: _SyncWriteContext) -> bool:
    """Return True when ``path`` is a Markdown living spec located inside ``ctx.index.eidos_dir``."""
    if path.suffix.lower() != ".md":
        return False
    norm_p = Path(os.path.normpath(str(path)))
    for base in (Path(os.path.normpath(str(ctx.index.eidos_dir))), ctx.eidos_res):
        if base is not None and norm_p.is_relative_to(base):
            return True
    resolved_p = _safe_resolve_or_none(path)
    return resolved_p is not None and ctx.eidos_res is not None and resolved_p.is_relative_to(ctx.eidos_res)


@dataclass
class _SyncWriteContext:
    """Shared state threaded across phases of one incremental sync write transaction."""

    index: Any
    conn: sqlite3.Connection
    stats: IndexSyncStats
    cfg: EidosConfig
    ws_exclude: tuple[str, ...]
    current_cfg_sha: str
    config_changed: bool
    to_update: list[Path]
    deleted: list[Path]
    force: bool
    strict: bool
    root_res: Path
    eidos_res: Path | None
    nested_roots: set[Path]
    nested_dir_strs: set[str]
    nested_prefixes: tuple[str, ...]
    deleted_rel_paths: set[str]
    reconcile_code_ownership_fn: Callable[..., set[str] | None]
    project_ast_code_symbols_into_fts_fn: Callable[..., Any]
    specs_deleted: bool = False
    code_deleted: bool = False
    const_marker_missing: bool = False
    iac_marker_missing: bool = False
    needs_const_backfill: bool = False
    spec_updates: list[Path] = field(default_factory=list)
    code_updates: list[Path] = field(default_factory=list)
    parsed_specs: list[tuple[Path, str, float, str, Any]] = field(default_factory=list)
    updated_rel_paths: set[str] = field(default_factory=set)
    updated_spec_doc_ids: set[str] = field(default_factory=set)
    any_doc_id_renamed: bool = False
    fresh_base_symbols: dict[str, str] = field(default_factory=dict)
    ast_idx: Any = None
    resolver: _CodeOwnershipResolver | None = None
    pkg_dirs: set[str] = field(default_factory=set)
    processed_code: set[str] = field(default_factory=set)
    ownership_changed_ids: set[str] = field(default_factory=set)
    composer_changed: bool = False
    current_composer_sha: str = ""
    manifests_changed: bool = False
    current_manifests_sha: str = ""
    import_edges_rebuilt: bool = False


def _prune_deleted_entries(ctx: _SyncWriteContext) -> None:
    """Phase 1: Evict deleted code/test/spec rows and re-queue surviving duplicate spec files."""
    conn = ctx.conn
    for d in ctx.deleted:
        d_rel = str(d).replace("\\", "/")
        row = conn.execute("SELECT doc_id, doc_type FROM indexed_files WHERE rel_path = ?", (d_rel,)).fetchone()
        conn.execute("DELETE FROM file_tokens_fts WHERE rel_path = ?;", (d_rel,))
        if row and row["doc_type"] in ("code/source", "code/test"):
            ctx.code_deleted = True
            store_code_symbols(conn, d_rel, [], [])
            conn.execute(
                "DELETE FROM symbol_mappings WHERE symbol = ? AND kind IN ('source_path', 'inferred_path');",
                (d_rel,),
            )
            _delete_test_binding_artifacts(conn, d_rel)
            conn.execute("DELETE FROM indexed_files WHERE rel_path = ?", (d_rel,))
        elif row and row["doc_id"]:
            doc_id = row["doc_id"]
            ctx.specs_deleted = True
            if _evict_spec_entity_cascade(conn, doc_id, d_rel, evict_code_and_edges=True):
                surviving_rows = conn.execute(
                    """
                    SELECT rel_path FROM indexed_files
                    WHERE doc_id = ?
                      AND rel_path != ?
                      AND doc_type NOT IN ('code/source', 'code/test')
                    ORDER BY rel_path;
                    """,
                    (doc_id, d_rel),
                ).fetchall()
                for (surv_rel,) in surviving_rows:
                    norm_surv = str(surv_rel).replace("\\", "/")
                    if norm_surv in ctx.deleted_rel_paths or not norm_surv.lower().endswith(".md"):
                        continue
                    surv_path = Path(os.path.normpath(str(ctx.index.root / norm_surv)))
                    if _safe_is_file(surv_path) and surv_path not in ctx.to_update:
                        ctx.to_update.append(surv_path)
            conn.execute("DELETE FROM indexed_files WHERE rel_path = ?", (d_rel,))
        else:
            conn.execute("DELETE FROM indexed_files WHERE rel_path = ?", (d_rel,))
        ctx.stats.pruned_deleted += 1


def _collect_and_evict_spec_updates(ctx: _SyncWriteContext) -> None:
    """Phase 2: Partition updates, backfill missing AST constants, parse specs, and evict prior entity rows."""
    conn = ctx.conn
    if ctx.config_changed and not ctx.force:
        seen_spec_paths = {
            resolved
            for p in ctx.to_update
            if _is_spec_update_path(p, ctx) and (resolved := _safe_resolve_or_none(p)) is not None
        }
        for (spec_rel,) in conn.execute(
            "SELECT rel_path FROM indexed_files WHERE doc_type NOT IN ('code/source', 'code/test') ORDER BY rel_path;"
        ).fetchall():
            norm_s = str(spec_rel or "").replace("\\", "/")
            if norm_s in ctx.deleted_rel_paths or not norm_s.lower().endswith(".md"):
                continue
            sp = Path(os.path.normpath(str(ctx.index.root / norm_s)))
            if _safe_is_file(sp):
                res_sp = _safe_resolve_or_none(sp)
                if res_sp is not None and res_sp not in seen_spec_paths:
                    ctx.to_update.append(sp)
                    seen_spec_paths.add(res_sp)
    meta_rows = dict(
        conn.execute(
            "SELECT key, value FROM metadata WHERE key IN ('ast_constants_indexed', 'ast_iac_config_indexed');"
        ).fetchall()
    )
    ctx.const_marker_missing = meta_rows.get("ast_constants_indexed") != "1"
    ctx.iac_marker_missing = meta_rows.get("ast_iac_config_indexed") != "1"
    has_indexed_code_source = (
        conn.execute("SELECT 1 FROM indexed_files WHERE doc_type = 'code/source' LIMIT 1;").fetchone() is not None
    )
    ctx.needs_const_backfill = (ctx.const_marker_missing or ctx.iac_marker_missing) and has_indexed_code_source
    if ctx.needs_const_backfill and not ctx.force:
        seen_code_paths = {
            resolved
            for p in ctx.to_update
            if not _is_spec_update_path(p, ctx) and (resolved := _safe_resolve_or_none(p)) is not None
        }
        iac_only_backfill = ctx.iac_marker_missing and not ctx.const_marker_missing
        for (src_rel,) in conn.execute(
            "SELECT rel_path FROM indexed_files WHERE doc_type = 'code/source' ORDER BY rel_path;"
        ).fetchall():
            if iac_only_backfill and os.path.splitext(src_rel)[1].lower() not in STRUCTURAL_CONFIG_EXTS:
                continue
            src_path = ctx.index.root / src_rel
            if _safe_is_file(src_path):
                resolved_src = _safe_resolve_or_none(src_path)
                if resolved_src is not None and resolved_src not in seen_code_paths:
                    ctx.to_update.append(src_path)
                    seen_code_paths.add(resolved_src)

    ctx.spec_updates = [p for p in ctx.to_update if _is_spec_update_path(p, ctx)]
    ctx.code_updates = [p for p in ctx.to_update if not _is_spec_update_path(p, ctx)]

    ctx.stats.total_specs_scanned = len(ctx.spec_updates)
    cached_rows, ctx.parsed_specs = _load_contained_spec_updates(
        conn,
        ctx.spec_updates,
        ctx.index.root,
        ctx.root_res,
        ctx.index.eidos_dir,
        ctx.eidos_res,
        get_cached_spec_document,
    )

    queued_spec_rel_paths = {rel_p for _, rel_p, _, _, _ in ctx.parsed_specs}
    requeued_specs: list[tuple[Path, str, float, str, Any]] = []
    for _p, rel_p, _mtime, _sha, doc in ctx.parsed_specs:
        new_doc_id = doc.doc_id or _p.stem
        ctx.updated_spec_doc_ids.add(new_doc_id)
        existing_row = conn.execute(
            "SELECT doc_id FROM indexed_files WHERE rel_path = ?;",
            (rel_p,),
        ).fetchone()
        if existing_row is not None:
            ctx.updated_rel_paths.add(rel_p)
            old_doc_id = existing_row["doc_id"]
            if old_doc_id:
                ctx.updated_spec_doc_ids.add(old_doc_id)
                renamed_from_old = old_doc_id != new_doc_id
                if renamed_from_old:
                    ctx.any_doc_id_renamed = True
                was_sole_old = _evict_spec_entity_cascade(
                    conn,
                    old_doc_id,
                    rel_p,
                    evict_code_and_edges=renamed_from_old,
                )
                if was_sole_old and renamed_from_old:
                    surviving_dup_rows = conn.execute(
                        """
                        SELECT rel_path FROM indexed_files
                        WHERE doc_id = ?
                          AND rel_path != ?
                          AND doc_type NOT IN ('code/source', 'code/test')
                        ORDER BY rel_path;
                        """,
                        (old_doc_id, rel_p),
                    ).fetchall()
                    for (surv_rel,) in surviving_dup_rows:
                        if surv_rel in queued_spec_rel_paths or surv_rel in ctx.deleted_rel_paths:
                            continue
                        surv_p = Path(os.path.normpath(str(ctx.index.root / surv_rel)))
                        if (
                            surv_p.suffix.lower() != ".md"
                            or ctx.eidos_res is None
                            or _resolve_contained_spec_file(
                                surv_p, ctx.eidos_res, ctx.root_res, eidos_dir=ctx.index.eidos_dir
                            )
                            is None
                        ):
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
                ctx.any_doc_id_renamed = True
                _evict_spec_entity_cascade(conn, new_doc_id, rel_p, evict_code_and_edges=True)

    for surv_p, surv_rel, surv_mtime, surv_sha, surv_doc in requeued_specs:
        surv_doc_id = surv_doc.doc_id or surv_p.stem
        ctx.updated_spec_doc_ids.add(surv_doc_id)
        ctx.updated_rel_paths.add(surv_rel)
        ctx.parsed_specs.append((surv_p, surv_rel, surv_mtime, surv_sha, surv_doc))
        ctx.spec_updates.append(surv_p)
        ctx.stats.total_specs_scanned += 1


def _upsert_spec_invariants(
    ctx: _SyncWriteContext,
    *,
    doc_id: str,
    doc_type: str,
    title: str,
    domain: str,
    rel_p: str,
    fm: dict[str, Any],
    model: Any,
    spec_status: str = "",
) -> None:
    """Index invariant entities, FTS rows, and test_binding mappings for one parsed specification."""
    conn = ctx.conn
    inv_status = (
        str(spec_status or getattr(model, "status", None) or fm.get("status") or "").strip().lower() or "active"
    )
    invariants_to_index = []
    if (
        doc_type in ("product/capability", "product/domain", "product/policy", "tech/component", "tech/container")
        or model.invariants
        or model.technical.invariants
    ):
        invariants_to_index = model.all_invariants()

    for inv_model in invariants_to_index:
        iid = inv_model.id
        if not iid:
            continue
        inv_collision = conn.execute(
            "SELECT file_path FROM entities WHERE id = ? AND file_path != ?;", (iid, rel_p)
        ).fetchone()
        if inv_collision is not None:
            inv_msg = (
                f"Duplicate invariant ID '{iid}' in '{rel_p}' (already indexed from '{inv_collision['file_path']}')"
            )
            ctx.stats.duplicate_id_collisions.append(inv_msg)
            if ctx.strict:
                raise ValueError(inv_msg)
            continue
        rule = inv_model.rule or ""
        test = inv_model.effective_test_binding()
        parsed_tb = parse_test_binding(test, allow_bare_file=True) if test else None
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
                doc_id if doc_type == "tech/container" else (model.container if doc_type == "tech/component" else None)
            ),
            "component_id": doc_id if doc_type == "tech/component" else None,
            "has_test_coverage": False,
            "matching_tests": [],
        }
        test_str, rule_str = str(test or ""), str(rule or "")
        test_func = test_str.split("::", 1)[1] if "::" in test_str else ""
        inv_synonyms = expand_architectural_synonyms(rule_str)
        from eidos.core.index.semantic.model import build_spec_embedding_doc_and_sha256

        _, inv_embed_sha = build_spec_embedding_doc_and_sha256(
            entity_id=iid,
            entity_type="invariant",
            title=rule_str,
            domain=domain or "",
            jtbd_or_rule=rule_str,
            body_text=str(title or ""),
        )
        conn.execute(
            "INSERT OR REPLACE INTO entities (id, type, title, status, domain, file_path, data_json, embed_sha256) "
            "VALUES (?, 'invariant', ?, ?, ?, ?, ?, ?);",
            (iid, rule, inv_status, domain, rel_p, json_dumps(inv_data), inv_embed_sha),
        )
        conn.execute("DELETE FROM specs_fts WHERE entity_id = ?", (iid,))
        conn.execute(
            "INSERT INTO specs_fts (entity_id, title, jtbd_or_rule, body_text, keywords, symbols) VALUES (?, '', ?, ?, ?, ?);",
            (
                iid,
                rule_str,
                str(title or ""),
                " ".join(str(x) for x in (iid, "invariant", domain, doc_id, inv_synonyms) if x),
                " ".join(x for x in (test_str, compound_identifier_subtokens(f"{test_func} {rule_str}")) if x),
            ),
        )
        if parsed_tb is not None and test:
            tb_allowed, _, norm_tb_file = _is_allowed_test_binding_for_repo(
                parsed_tb[0],
                ctx.index.root,
                ctx.root_res,
                eidos_dir=ctx.index.eidos_dir,
                repo_config=ctx.cfg,
                nested_prefixes=ctx.nested_prefixes,
            )
            if tb_allowed and norm_tb_file:
                conn.execute(
                    "INSERT OR IGNORE INTO symbol_mappings VALUES (?, ?, 'test_binding');", (norm_tb_file, iid)
                )


def _build_spec_fts_fields(
    *,
    doc_id: str,
    doc_type: str,
    title: str,
    domain: str,
    container_type: str,
    source_path: str,
    fm: dict[str, Any],
    model: Any,
    doc_body: str,
) -> tuple[str, str, str, str]:
    """Compute ``(jtbd_or_rule, body_clean, keywords, symbols)`` for a spec's FTS row."""
    jtbd_parts: list[str] = []
    if doc_type == "product/policy":
        jtbd_parts.extend(inv.rule for inv in model.invariants if inv.rule)
    if doc_type == "agent/memory":
        mem_summary = str(fm.get("summary") or "").strip()
        if mem_summary:
            jtbd_parts.append(mem_summary)
    sec_jtbd, sec_kw = _build_security_fts_fields(fm) if doc_type == "tech/security" else ("", "")
    if sec_jtbd:
        jtbd_parts.append(sec_jtbd)
    if model.intent and model.intent.motivation:
        jtbd_parts.append(model.intent.motivation)
    jtbd_or_rule = " ".join(jtbd_parts)

    body_clean = re.sub(r"[{}\[\]=:#*`]", " ", doc_body or "")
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
            sec_kw,
            spec_synonyms,
        ]
        if x
    )
    decompounded = compound_identifier_subtokens(f"{title or ''} {jtbd_or_rule or ''} {body_clean}")
    symbols = decompounded.strip() if decompounded else ""
    return jtbd_or_rule, body_clean, keywords, symbols


def _upsert_parsed_specs_and_invariants(ctx: _SyncWriteContext) -> None:
    """Phase 3: Upsert parsed spec entities, invariants, path mappings, FTS rows, and spec edges."""
    conn = ctx.conn
    for p, rel_p, mtime, sha, doc in ctx.parsed_specs:
        doc_id = doc.doc_id or p.stem
        fm = doc.frontmatter or {}
        model = doc.model
        doc_type = doc.doc_type or "unknown"

        if rel_p in ctx.updated_rel_paths:
            ctx.stats.updated_modified += 1
        else:
            ctx.stats.indexed_new += 1

        try:
            spec_raw_text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            spec_raw_text = f"{json_dumps(fm)}\n{doc.title or ''}\n{doc.body or ''}"

        collision = conn.execute(
            "SELECT file_path FROM entities WHERE id = ? AND file_path != ?;",
            (doc_id, rel_p),
        ).fetchone()
        if collision is not None:
            msg = f"Duplicate entity ID '{doc_id}' in '{rel_p}' (already indexed from '{collision['file_path']}')"
            ctx.stats.duplicate_id_collisions.append(msg)
            if ctx.strict:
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

        jtbd_or_rule, body_clean, keywords, symbols = _build_spec_fts_fields(
            doc_id=doc_id,
            doc_type=doc_type,
            title=title,
            domain=domain,
            container_type=container_type,
            source_path=source_path,
            fm=fm,
            model=model,
            doc_body=doc.body or "",
        )
        norm_rel_slash = f"/{rel_p.lstrip('/')}"
        is_archived_delta = doc_type == "delta/mutation" and "/deltas/archive/" in norm_rel_slash
        is_inactive_memory = doc_type == "agent/memory" and (
            str(status).strip().lower() != "active" or "/memory/archive/" in norm_rel_slash
        )
        is_fts_indexed = not is_archived_delta and not is_inactive_memory
        embed_sha = ""
        if is_fts_indexed and doc_type not in ("delta/mutation", "product/exploration"):
            from eidos.core.index.semantic.model import build_spec_embedding_doc_and_sha256

            _, embed_sha = build_spec_embedding_doc_and_sha256(
                entity_id=doc_id,
                entity_type=doc_type,
                title=title,
                domain=domain or "",
                jtbd_or_rule=jtbd_or_rule,
                body_text=body_clean,
            )

        conn.execute(
            """
            INSERT INTO entities
            (id, type, title, status, domain, file_path, data_json, embed_sha256)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (doc_id, doc_type, title, status, domain, rel_p, json_dumps(fm), embed_sha),
        )

        if doc_type == "tech/contract":
            spec_file = model.specification_file
            if spec_file:
                norm_spec = _validate_contained_spec_path(
                    spec_file,
                    ctx.root_res,
                    allow_glob=False,
                    ws_exclude=ctx.ws_exclude,
                    nested_prefixes=ctx.nested_prefixes,
                    preserve_symlink=True,
                )
                if norm_spec:
                    conn.execute(
                        "INSERT OR IGNORE INTO symbol_mappings VALUES (?, ?, 'specification_file');",
                        (norm_spec, doc_id),
                    )
            conn.execute("INSERT OR IGNORE INTO symbol_mappings VALUES (?, ?, 'contract_path');", (rel_p, doc_id))

        _upsert_spec_invariants(
            ctx,
            doc_id=doc_id,
            doc_type=doc_type,
            title=title,
            domain=domain,
            rel_p=rel_p,
            fm=fm,
            model=model,
            spec_status=status,
        )

        for pkg_entry in pkg_list:
            norm_pkg = _validate_contained_spec_path(
                pkg_entry,
                ctx.root_res,
                allow_glob=True,
                ws_exclude=ctx.ws_exclude,
                nested_prefixes=ctx.nested_prefixes,
            )
            if norm_pkg:
                conn.execute("INSERT OR IGNORE INTO symbol_mappings VALUES (?, ?, 'package_path');", (norm_pkg, doc_id))
        for owned_pat in extract_entity_paths(fm):
            norm_owned = _validate_contained_spec_path(
                owned_pat,
                ctx.root_res,
                allow_glob=True,
                ws_exclude=ctx.ws_exclude,
                nested_prefixes=ctx.nested_prefixes,
            )
            if norm_owned:
                conn.execute("INSERT OR IGNORE INTO symbol_mappings VALUES (?, ?, 'owned_path');", (norm_owned, doc_id))

        for pkg_item in pkg_list:
            for exp_pkg in expand_brace_globs(pkg_item):
                if any(ch in exp_pkg for ch in "*?"):
                    continue
                norm_src = _validate_contained_spec_path(
                    exp_pkg,
                    ctx.root_res,
                    allow_glob=False,
                    ws_exclude=ctx.ws_exclude,
                    nested_prefixes=ctx.nested_prefixes,
                    preserve_symlink=True,
                )
                if not norm_src:
                    continue
                abs_src = _safe_resolve_or_none(ctx.root_res / norm_src)
                if abs_src is None or not abs_src.is_relative_to(ctx.root_res) or not _safe_is_file(abs_src):
                    continue
                conn.execute("INSERT OR IGNORE INTO symbol_mappings VALUES (?, ?, 'source_path');", (norm_src, doc_id))

        restore_code_mappings(conn, doc_id)

        if is_fts_indexed:
            ctx.fresh_base_symbols[doc_id] = symbols
            conn.execute(
                "INSERT INTO specs_fts (entity_id, title, jtbd_or_rule, body_text, keywords, symbols) VALUES (?, ?, ?, ?, ?, ?);",
                (doc_id, title, jtbd_or_rule, body_clean, keywords, symbols),
            )

        conn.execute(
            "INSERT OR REPLACE INTO indexed_files (rel_path, mtime, sha256, doc_id, doc_type) VALUES (?, ?, ?, ?, ?);",
            (rel_p, mtime, sha, doc_id, doc_type),
        )
        _upsert_file_tokens_fts(conn, rel_p, doc_type, spec_raw_text)

    if ctx.spec_updates or ctx.specs_deleted:
        inc_ids = (
            ctx.updated_spec_doc_ids
            if (not ctx.force and not ctx.specs_deleted and not ctx.any_doc_id_renamed and ctx.updated_spec_doc_ids)
            else None
        )
        rebuild_spec_edges(conn, updated_doc_ids=inc_ids, derive_imports=False)


def _lexical_contained_rel_path(
    p: Path,
    res_p: Path,
    rel_p: str,
    ctx: _SyncWriteContext,
) -> tuple[Path, str]:
    """Preserve repo-contained lexical symlink path and ``rel_path`` matching Phase 4 and Phase 6 walks."""
    if (p.is_symlink() or res_p != p) and ".." not in p.parts:
        for base in (ctx.root_res, ctx.index.root):
            if p.is_relative_to(base):
                return p, p.relative_to(base).as_posix()
    return res_p, rel_p


def _index_code_and_test_updates(ctx: _SyncWriteContext) -> None:
    """Phase 4: Parse modified source and test files and reconcile code ownership mappings."""
    conn = ctx.conn
    ctx.ast_idx = get_ast_indexer()
    ctx.resolver = _CodeOwnershipResolver(conn)
    ctx.pkg_dirs = ctx.resolver.package_dirs()
    if ctx.config_changed:
        conn.execute("DELETE FROM test_binding_cache;")
    explicit_test_bindings = _declared_invariant_test_binding_files(
        conn, ctx.index.root, eidos_dir=ctx.index.eidos_dir, repo_config=ctx.cfg, nested_prefixes=ctx.nested_prefixes
    )
    for p in ctx.code_updates:
        contained = _resolve_contained_code_file(
            p, ctx.root_res, ws_exclude=ctx.ws_exclude, nested_prefixes=ctx.nested_prefixes
        )
        if contained is None:
            continue
        res_p, rel_p = contained
        _, rel_p = _lexical_contained_rel_path(p, res_p, rel_p, ctx)
        if ctx.nested_prefixes and rel_p.startswith(ctx.nested_prefixes):
            continue
        if ctx.ws_exclude and is_excluded_by_config(rel_p, ctx.ws_exclude):
            continue

        if (loaded_code := _read_file_stat_bytes(p)) is None:
            continue
        st, raw_bytes = loaded_code
        mtime, sha = st.st_mtime, hashlib.sha256(raw_bytes).hexdigest()

        is_explicit_tb = rel_p in explicit_test_bindings and not (
            ctx.cfg.workspace.tests.exclude and is_excluded_by_config(rel_p, ctx.cfg.workspace.tests.exclude)
        )
        is_test = is_explicit_tb or is_polyglot_test_file(
            rel_p,
            repo_root=ctx.index.root,
            eidos_dir=ctx.index.eidos_dir,
            package_paths=ctx.pkg_dirs,
            repo_config=ctx.cfg,
        )

        existing = conn.execute("SELECT doc_id, doc_type FROM indexed_files WHERE rel_path = ?", (rel_p,)).fetchone()
        if existing:
            ctx.stats.updated_modified += 1
        else:
            ctx.stats.indexed_new += 1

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
            ctx.ownership_changed_ids.update(prev_code_owners)
            if prev_code_owners or (existing and existing["doc_type"] != "code/test"):
                store_code_symbols(conn, rel_p, [], [])
            conn.execute("DELETE FROM symbol_mappings WHERE symbol = ? AND kind = 'source_path';", (rel_p,))
            index_test_bindings(conn, ctx.ast_idx, p, rel_p, sha=sha, raw_bytes=raw_bytes, mtime_ns=st.st_mtime_ns)
            conn.execute(
                "INSERT OR REPLACE INTO indexed_files (rel_path, mtime, sha256, doc_id, doc_type) "
                "VALUES (?, ?, ?, 'tests', 'code/test');",
                (rel_p, mtime, sha),
            )
        else:
            new_code_owners = {eid for eid in ctx.resolver.owners(rel_p) if eid and eid not in ("source", "tests")}
            if prev_code_owners != new_code_owners:
                ctx.ownership_changed_ids.update(prev_code_owners | new_code_owners)
            _delete_test_binding_artifacts(conn, rel_p)
            index_source_file(
                conn, ctx.ast_idx, p, rel_p, mtime, sha, ctx.resolver, raw_bytes=raw_bytes, repo_config=ctx.cfg
            )
            ctx.processed_code.add(rel_p)

    if ctx.force or ctx.spec_updates or ctx.specs_deleted or ctx.config_changed or ctx.iac_marker_missing:
        reconciled_ids = ctx.reconcile_code_ownership_fn(
            ctx.index, conn, ctx.ast_idx, ctx.resolver, ctx.processed_code, repo_config=ctx.cfg
        )
        if reconciled_ids:
            ctx.ownership_changed_ids.update(reconciled_ids)


def _rebuild_graphs_and_fts_projection(ctx: _SyncWriteContext) -> None:
    """Phase 5: Recompute AST import edges, design client edges, FTS code symbol projections, and asserts mappings."""
    conn = ctx.conn
    resolver = ctx.resolver
    assert resolver is not None

    composer_changed_db, ctx.current_composer_sha = _check_php_composer_dirty(
        conn, ctx.index.root, ctx.ws_exclude, repo_config=ctx.cfg
    )
    ctx.composer_changed = ctx.force or composer_changed_db
    manifests_changed_db, ctx.current_manifests_sha = _check_polyglot_manifests_dirty(
        conn, ctx.root_res, ctx.ws_exclude, nested_dir_strs=ctx.nested_dir_strs, repo_config=ctx.cfg
    )
    ctx.manifests_changed = ctx.force or manifests_changed_db

    if (
        ctx.force
        or ctx.spec_updates
        or ctx.specs_deleted
        or ctx.processed_code
        or ctx.ownership_changed_ids
        or ctx.code_deleted
        or ctx.config_changed
        or ctx.composer_changed
        or ctx.manifests_changed
    ):
        _derive_ast_import_edges(conn, resolver, repo_root=ctx.index.root, repo_config=ctx.cfg)
        ctx.import_edges_rebuilt = True

    if (
        ctx.force
        or ctx.spec_updates
        or ctx.specs_deleted
        or ctx.processed_code
        or ctx.code_deleted
        or ctx.config_changed
    ):
        _project_design_client_edges(conn)

    fts_enrich_meta = conn.execute("SELECT value FROM metadata WHERE key = 'ast_fts_symbols_enriched';").fetchone()
    needs_fts_backfill = fts_enrich_meta is None or fts_enrich_meta[0] != "1"
    full_fts_rebuild = bool(
        ctx.force
        or ctx.specs_deleted
        or ctx.code_deleted
        or ctx.config_changed
        or needs_fts_backfill
        or ctx.needs_const_backfill
        or ctx.iac_marker_missing
    )
    if full_fts_rebuild or ctx.spec_updates or ctx.processed_code or ctx.ownership_changed_ids:
        fts_target_ids: set[str] | None = None
        if not (full_fts_rebuild or ctx.any_doc_id_renamed):
            fts_target_ids = set(ctx.updated_spec_doc_ids) | ctx.ownership_changed_ids
            if ctx.processed_code:
                for fp in ctx.processed_code:
                    fts_target_ids.update(resolver.owners(fp))
                for code_chunk in _iter_id_chunks(sorted(ctx.processed_code)):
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
                for uid in ctx.updated_spec_doc_ids
            ):
                for (cid,) in conn.execute(
                    "SELECT id FROM entities WHERE type IN ('tech/container', 'tech/component', 'tech/contract');"
                ).fetchall():
                    fts_target_ids.add(cid)
        ctx.project_ast_code_symbols_into_fts_fn(
            conn,
            target_entity_ids=fts_target_ids,
            fresh_base_symbols=ctx.fresh_base_symbols,
        )
        if needs_fts_backfill:
            conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('ast_fts_symbols_enriched', '1');")
        if ctx.const_marker_missing or ctx.force:
            conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('ast_constants_indexed', '1');")
        if ctx.iac_marker_missing or ctx.force:
            conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('ast_iac_config_indexed', '1');")

    if ctx.spec_updates:
        prune_stale_test_binding_edges(conn)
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


def _discover_and_sync_test_files(ctx: _SyncWriteContext) -> None:
    """Phase 6: Discover workspace and bound test files, re-index stale ones, and refresh PHP composer metadata."""
    conn = ctx.conn
    resolver = ctx.resolver
    assert resolver is not None

    ti_meta_row = conn.execute("SELECT value FROM metadata WHERE key = 'test_imports_indexed';").fetchone()
    needs_test_import_backfill = ti_meta_row is None or ti_meta_row[0] != "1"
    needs_unindexed_test_scan = False
    if ctx.spec_updates and not ctx.force:
        for inv_json, inv_id in conn.execute("SELECT data_json, id FROM entities WHERE type = 'invariant';").fetchall():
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

    should_walk_test_roots = bool(
        ctx.force
        or ctx.config_changed
        or ctx.spec_updates
        or ctx.specs_deleted
        or needs_test_import_backfill
        or needs_unindexed_test_scan
        or (not ctx.code_updates and not ctx.code_deleted)
    )

    def _is_test_rel(rel_p: str, *, skip_fs_resolve: bool) -> bool:
        return is_polyglot_test_file(
            rel_p,
            repo_root=ctx.index.root,
            eidos_dir=ctx.index.eidos_dir,
            package_paths=ctx.pkg_dirs,
            repo_config=ctx.cfg,
            _resolved_root=ctx.root_res,
            _skip_fs_resolve=skip_fs_resolve,
        )

    candidate_test_files: dict[str, Path] = {}
    if should_walk_test_roots:
        pkg_abs_dirs = [
            r
            for pd in sorted(ctx.pkg_dirs)
            if (r := _safe_resolve_or_none(ctx.index.root / pd)) is not None and r.is_relative_to(ctx.root_res)
        ]
        sibling_test_dirs = _discover_sibling_test_dirs(
            ctx.index.root,
            pkg_abs_dirs,
            ctx.nested_dir_strs,
            ws_exclude=ctx.ws_exclude,
        )
        inc_test_dirs, inc_test_files = _extract_test_include_targets(
            ctx.index.root,
            ctx.cfg.workspace.tests.include,
            ctx.nested_dir_strs,
            ctx.ws_exclude,
            nested_prefixes=ctx.nested_prefixes,
        )
        raw_scan_roots: list[Path] = []
        seen_scan_roots: set[Path] = set()
        for cand_root in [
            *(ctx.index.root / std for std in ("tests", "test", *sorted(ctx.pkg_dirs))),
            *(Path(sd) for sd in sibling_test_dirs),
            *(Path(id_) for id_ in inc_test_dirs),
        ]:
            res_cand = _safe_resolve_or_none(cand_root)
            if (
                res_cand is not None
                and res_cand.is_relative_to(ctx.root_res)
                and res_cand not in seen_scan_roots
                and res_cand.is_dir()
                and res_cand not in ctx.nested_roots
            ):
                rel_cand = res_cand.relative_to(ctx.root_res).as_posix() if res_cand != ctx.root_res else ""
                if _is_under_nested_prefixes(rel_cand, ctx.nested_prefixes):
                    continue
                if ctx.ws_exclude and rel_cand and _is_dir_excluded_by_patterns(rel_cand, ctx.ws_exclude):
                    continue
                seen_scan_roots.add(res_cand)
                raw_scan_roots.append(res_cand)

        test_scan_roots: list[Path] = []
        for sr in sorted(raw_scan_roots, key=lambda p: os.path.normcase(str(p))):
            sr_s = os.path.normcase(str(sr))
            if any(
                sr_s == (ps := os.path.normcase(str(parent)))
                or sr_s.startswith(ps if ps.endswith(("/", "\\")) else ps + os.sep)
                for parent in test_scan_roots
            ):
                continue
            test_scan_roots.append(sr)

        for inc_f in inc_test_files:
            inc_p = Path(inc_f)
            contained_inc = _resolve_contained_code_file(
                inc_p, ctx.root_res, ws_exclude=ctx.ws_exclude, nested_prefixes=ctx.nested_prefixes
            )
            if contained_inc is None:
                continue
            tp, rel_t = _lexical_contained_rel_path(inc_p, contained_inc[0], contained_inc[1], ctx)
            if tp.suffix.lower() in _CODE_EXTS and _is_test_rel(rel_t, skip_fs_resolve=not tp.is_symlink()):
                candidate_test_files.setdefault(rel_t, tp)

        for tests_dir in test_scan_roots:
            for dirpath, dirnames, filenames in os.walk(str(tests_dir)):
                next_tdirs: list[str] = []
                for d in dirnames:
                    child = Path(dirpath) / d
                    if (
                        d in STANDARD_EXCLUDED_DIRS
                        or d.startswith(".")
                        or _is_symlink_or_junction(child)
                        or (res_child := _safe_resolve_or_none(child)) is None
                        or res_child in ctx.nested_roots
                        or is_dotnet_bin_dir(child)
                    ):
                        continue
                    if ctx.ws_exclude:
                        try:
                            rel_td = child.relative_to(ctx.root_res).as_posix()
                        except ValueError:
                            rel_td = d
                        if _is_dir_excluded_by_patterns(rel_td, ctx.ws_exclude):
                            continue
                    next_tdirs.append(d)
                dirnames[:] = next_tdirs
                for fn in filenames:
                    tp = Path(dirpath) / fn
                    if tp.suffix.lower() not in _CODE_EXTS:
                        continue
                    if (
                        _resolve_contained_code_file(
                            tp, ctx.root_res, ws_exclude=ctx.ws_exclude, nested_prefixes=ctx.nested_prefixes
                        )
                        is None
                    ):
                        continue
                    try:
                        rel_t = tp.relative_to(ctx.root_res).as_posix()
                    except ValueError:
                        continue
                    if _is_test_rel(rel_t, skip_fs_resolve=not tp.is_symlink()):
                        candidate_test_files.setdefault(rel_t, tp)
    else:
        for p_c in ctx.code_updates:
            if p_c.suffix.lower() not in _CODE_EXTS:
                continue
            contained_c = _resolve_contained_code_file(
                p_c, ctx.root_res, ws_exclude=ctx.ws_exclude, nested_prefixes=ctx.nested_prefixes
            )
            if contained_c is not None:
                tp_c, rel_tc = _lexical_contained_rel_path(p_c, contained_c[0], contained_c[1], ctx)
                if ctx.nested_prefixes and rel_tc.startswith(ctx.nested_prefixes):
                    continue
                if ctx.ws_exclude and is_excluded_by_config(rel_tc, ctx.ws_exclude):
                    continue
                if _is_test_rel(rel_tc, skip_fs_resolve=not tp_c.is_symlink()):
                    candidate_test_files.setdefault(rel_tc, tp_c)
        for (rel_src,) in conn.execute("SELECT rel_path FROM indexed_files WHERE doc_type = 'code/source';").fetchall():
            if not rel_src or Path(rel_src).suffix.lower() not in _CODE_EXTS:
                continue
            if _is_test_rel(rel_src, skip_fs_resolve=True):
                src_p = ctx.index.root / rel_src
                contained_s = _resolve_contained_code_file(
                    src_p, ctx.root_res, ws_exclude=ctx.ws_exclude, nested_prefixes=ctx.nested_prefixes
                )
                if contained_s is not None:
                    tp_s, rel_ts = _lexical_contained_rel_path(src_p, contained_s[0], contained_s[1], ctx)
                    candidate_test_files.setdefault(rel_ts, tp_s)

    for (tb_sym,) in conn.execute(
        "SELECT DISTINCT symbol FROM symbol_mappings WHERE kind = 'test_binding';"
    ).fetchall():
        if not tb_sym:
            continue
        tb_p = ctx.index.root / str(tb_sym).strip()
        contained_tb = _resolve_contained_code_file(
            tb_p,
            ctx.root_res,
            ws_exclude=ctx.ws_exclude,
            nested_prefixes=ctx.nested_prefixes,
        )
        if contained_tb is None:
            continue
        abs_tb, rel_tb = _lexical_contained_rel_path(tb_p, contained_tb[0], contained_tb[1], ctx)
        if abs_tb.suffix.lower() in _CODE_EXTS and not (
            ctx.cfg.workspace.tests.exclude and is_excluded_by_config(rel_tb, ctx.cfg.workspace.tests.exclude)
        ):
            candidate_test_files.setdefault(rel_tb, abs_tb)

    for rel_t, tp in sorted(candidate_test_files.items()):
        cached_entry = conn.execute(
            "SELECT mtime, sha256, doc_type FROM indexed_files WHERE rel_path = ?;", (rel_t,)
        ).fetchone()
        try:
            stat = tp.stat()
        except OSError:
            continue
        needs_reindex = (
            not cached_entry
            or cached_entry["doc_type"] != "code/test"
            or abs(stat.st_mtime - cached_entry["mtime"]) > 1e-7
            or ctx.force
            or ctx.config_changed
            or needs_unindexed_test_scan
            or needs_test_import_backfill
        )
        preloaded_t: tuple[os.stat_result, bytes] | None = None
        if not needs_reindex and tp.is_symlink():
            preloaded_t = _read_file_stat_bytes(tp)
            if preloaded_t is None:
                continue
            if hashlib.sha256(preloaded_t[1]).hexdigest() != cached_entry["sha256"]:
                needs_reindex = True
        if needs_reindex:
            loaded_t = preloaded_t if preloaded_t is not None else _read_file_stat_bytes(tp)
            if loaded_t is None:
                continue
            stat, t_raw_bytes = loaded_t
            if cached_entry and cached_entry["doc_type"] != "code/test":
                store_code_symbols(conn, rel_t, [], [])
                conn.execute("DELETE FROM symbol_mappings WHERE symbol = ? AND kind = 'source_path';", (rel_t,))
            t_sha = hashlib.sha256(t_raw_bytes).hexdigest()
            conn.execute(
                "INSERT OR REPLACE INTO indexed_files (rel_path, mtime, sha256, doc_id, doc_type) "
                "VALUES (?, ?, ?, 'tests', 'code/test');",
                (rel_t, stat.st_mtime, t_sha),
            )
            index_test_bindings(
                conn, ctx.ast_idx, tp, rel_t, sha=t_sha, raw_bytes=t_raw_bytes, mtime_ns=stat.st_mtime_ns
            )

    ctx.current_composer_sha, ctx.current_manifests_sha, composer_refreshed = _refresh_test_manifest_digests(
        conn,
        ctx.index.root,
        ctx.root_res,
        ctx.ws_exclude,
        candidate_test_files,
        current_composer_sha=ctx.current_composer_sha,
        current_manifests_sha=ctx.current_manifests_sha,
        nested_dir_strs=ctx.nested_dir_strs,
        repo_config=ctx.cfg,
    )
    if composer_refreshed and not ctx.import_edges_rebuilt:
        _derive_ast_import_edges(conn, resolver, repo_root=ctx.index.root, repo_config=ctx.cfg)


def _finalize_sync_metadata_and_cochange(ctx: _SyncWriteContext) -> None:
    """Phase 7: Persist metadata markers, prune dangling rows, reconcile invariant coverage, and sync co-change."""
    conn = ctx.conn
    conn.executemany(
        "INSERT OR REPLACE INTO metadata (key, value) VALUES (?, ?);",
        [
            ("test_imports_indexed", "1"),
            ("repo_config_sha256", ctx.current_cfg_sha),
            ("php_composer_manifests_sha256", ctx.current_composer_sha),
            ("polyglot_manifests_sha256", ctx.current_manifests_sha),
        ],
    )

    _resolve_and_prune_dangling_spec_edges(conn)
    conn.execute(
        """
        DELETE FROM spec_embeddings
        WHERE entity_id NOT IN (
            SELECT id FROM entities WHERE type NOT IN ('delta/mutation', 'product/exploration')
        )
           OR entity_id NOT IN (SELECT entity_id FROM specs_fts);
        """
    )
    if ctx.specs_deleted or ctx.code_deleted or ctx.config_changed:
        conn.execute("DELETE FROM memory_freshness_cache;")
    else:
        conn.execute(
            "DELETE FROM memory_freshness_cache WHERE memory_id NOT IN (SELECT id FROM entities WHERE type = 'agent/memory');"
        )
    prune_stale_test_binding_edges(conn)
    _reconcile_invariant_coverage(
        ctx.index, conn, ctx.ast_idx, repo_config=ctx.cfg, nested_prefixes=ctx.nested_prefixes
    )
    cc_cfg = ctx.cfg.context.cochange
    cc_git_root, cc_head_ref = _get_index_cochange_git_source(ctx.index)
    sync_git_cochange(
        conn,
        ctx.index.root,
        eidos_dir=ctx.index.eidos_dir,
        enabled=cc_cfg.enabled,
        window_commits=cc_cfg.window_commits,
        max_files_per_commit=cc_cfg.max_files_per_commit,
        half_life_days=cc_cfg.half_life_days,
        force=bool(ctx.force or ctx.config_changed),
        ws_exclude=ctx.ws_exclude,
        repo_config=ctx.cfg,
        reproject_edges=bool(
            ctx.force
            or ctx.spec_updates
            or ctx.specs_deleted
            or ctx.processed_code
            or ctx.code_deleted
            or ctx.config_changed
            or ctx.composer_changed
            or ctx.manifests_changed
        ),
        git_repo_root=cc_git_root,
        head_ref=cc_head_ref,
    )
