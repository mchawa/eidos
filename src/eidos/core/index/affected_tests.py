"""Deterministic 4-tier diff-scoped affected test selection and runner formatting (CMP-GRAPH-TRAVERSAL-ENGINE).

Strictly free of ``eidos.vcs.*`` imports to preserve acyclic container boundaries
between the index and VCS layers, and strictly static/read-only (never invokes user
test runners).
"""

from __future__ import annotations

import posixpath
import shlex
import sqlite3
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import orjson

from eidos.core.index.cochange import query_cochanged_files
from eidos.core.index.code_graph import (
    _CodeOwnershipResolver,
    build_module_to_file_map,
    build_php_composer_context_from_db,
    discover_go_module_roots,
    discover_rust_crate_map,
    resolve_import_target_files,
)
from eidos.core.index.storage import allowed_provenances_for_confidence, build_spec_path_resolver
from eidos.core.index.traversal import execute_k_hop_traversal
from eidos.core.workspace.config import DEFAULT_CONFIG, load_repo_config_with_errors
from eidos.core.workspace.project import is_polyglot_test_file, normalize_rel_path

TIER_DIRECT_INVARIANT = "direct_invariant"
TIER_AST_TEST_CONSUMER = "ast_test_consumer"
TIER_DOWNSTREAM_INVARIANT = "downstream_invariant"
TIER_GIT_COCHANGE_SIBLING_TESTS = "git_cochange_sibling_tests"

AFFECTED_TEST_TIER_ORDER: dict[str, int] = {
    TIER_DIRECT_INVARIANT: 1,
    TIER_AST_TEST_CONSUMER: 2,
    TIER_DOWNSTREAM_INVARIANT: 3,
    TIER_GIT_COCHANGE_SIBLING_TESTS: 4,
}

SUPPORTED_AFFECTED_TEST_FORMATS: frozenset[str] = frozenset({"json", "paths", "pytest", "vitest", "go"})

_SQLITE_IN_CHUNK = 400
_PYTHON_EXTS = frozenset({".py"})
_JS_TS_EXTS = frozenset({".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"})
_NAMESPACE_EXTS = (".cs", ".java", ".kt", ".kts")


def _parse_json_dict(raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = orjson.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


def _is_active_status(status: Any) -> bool:
    return str(status or "active").strip().lower() not in ("deprecated", "retired")


def _normalize_test_binding(raw_binding: Any) -> tuple[str, str, str | None] | None:
    """Return ``(canonical_target, file_path, test_name_or_none)`` for a non-empty test binding."""
    txt = str(raw_binding or "").strip().replace("\\", "/")
    if not txt or txt.upper() == "N/A":
        return None
    while txt.startswith("./"):
        txt = txt[2:]
    if "::" in txt:
        file_part, func_part = txt.split("::", 1)
        file_norm = normalize_rel_path(file_part)
        func_clean = func_part.strip()
        if not file_norm:
            return None
        target = f"{file_norm}::{func_clean}" if func_clean else file_norm
        return target, file_norm, (func_clean or None)
    file_norm = normalize_rel_path(txt)
    if not file_norm:
        return None
    return file_norm, file_norm, None


def _is_pytest_runnable_file(file_path: str) -> bool:
    p = Path(file_path)
    if p.suffix.lower() not in _PYTHON_EXTS:
        return False
    stem = p.stem.lower()
    return stem.startswith("test_") or stem.endswith("_test")


def _is_vitest_runnable_file(file_path: str) -> bool:
    p = Path(file_path)
    if p.suffix.lower() not in _JS_TS_EXTS:
        return False
    low = p.name.lower()
    return ".test." in low or ".spec." in low


def _build_reverse_test_import_map(
    conn: sqlite3.Connection,
    repo_root: Path,
    known_source_files: set[str],
) -> dict[str, set[str]]:
    """Map each production source file to test files statically importing it (``code_symbols`` ``is_test = 1``)."""
    importers_by_target: dict[str, set[str]] = {}
    if not known_source_files:
        return importers_by_target

    try:
        test_import_rows = conn.execute(
            "SELECT file_path, symbol FROM code_symbols WHERE is_test = 1 AND kind = 'import';"
        ).fetchall()
    except sqlite3.OperationalError:
        return importers_by_target
    if not test_import_rows:
        return importers_by_target

    sorted_known = sorted(known_source_files)
    mod_map = build_module_to_file_map(known_source_files)
    go_modules = discover_go_module_roots(repo_root, known_source_files)
    go_files_by_dir: dict[str, list[str]] = {}
    for kf in sorted_known:
        if kf.endswith(".go") and not kf.endswith("_test.go"):
            go_files_by_dir.setdefault(posixpath.dirname(kf), []).append(kf)
    rust_crates = discover_rust_crate_map(repo_root, known_source_files)
    php_ctx = build_php_composer_context_from_db(conn, repo_root, known_source_files)

    # Namespace index for C#/Java/Kotlin test imports
    ns_to_files: dict[str, set[str]] = {}
    try:
        for row in conn.execute(
            "SELECT symbol, file_path FROM code_symbols WHERE kind = 'namespace' AND is_primary = 1 AND is_test = 0;"
        ).fetchall():
            ns_name = str(row["symbol"] or "").strip()
            ns_file = normalize_rel_path(str(row["file_path"] or ""))
            if ns_name and ns_file and ns_file in known_source_files:
                ns_to_files.setdefault(ns_name, set()).add(ns_file)
    except sqlite3.OperationalError:
        pass

    for r in test_import_rows:
        tf = normalize_rel_path(str(r["file_path"] or ""))
        imp_sym = str(r["symbol"] or "").strip()
        if not tf or not imp_sym:
            continue
        targets = resolve_import_target_files(
            tf,
            imp_sym,
            known_source_files,
            mod_map,
            repo_root=repo_root,
            go_modules=go_modules,
            go_files_by_dir=go_files_by_dir,
            rust_crates=rust_crates,
            php_context=php_ctx,
        )
        if not targets and tf.endswith(_NAMESPACE_EXTS) and ns_to_files:
            probe = imp_sym[:-2] if imp_sym.endswith(".*") else imp_sym
            while probe:
                if probe in ns_to_files:
                    targets = sorted(ns_to_files[probe])
                    break
                if "." not in probe:
                    break
                probe = probe.rsplit(".", 1)[0]
        for tgt in targets:
            ntgt = normalize_rel_path(str(tgt))
            if ntgt and ntgt != tf:
                importers_by_target.setdefault(ntgt, set()).add(tf)

    return importers_by_target


def compute_affected_tests(
    conn: sqlite3.Connection,
    repo_root: Path,
    eidos_dir: Path,
    changed_files: Sequence[str],
    *,
    include_cochange: bool = True,
    repo_config: Any = None,
) -> list[dict[str, Any]]:
    """Compute a deterministic, deduplicated, 4-tier ranked list of affected tests for ``changed_files``.

    Tiers (highest priority wins when deduplicating):
    1. ``direct_invariant``: ``INV-*`` ``test_binding`` targets on owning ``CMP-*``/``CNT-*``/``CAP-*``/``POL-*``.
    2. ``ast_test_consumer``: directly changed live test files, test files resolving imports to changed files via
       ``code_symbols WHERE kind='import' AND is_test=1`` (plus same-package Go ``*_test.go`` files), and
       ``symbol_references WHERE is_test=1`` matches scoped to importing test files or uniquely defined top-level symbols.
    3. ``downstream_invariant``: ``INV-*`` ``test_binding`` targets on 1-hop downstream dependent entities
       at ``min_confidence='derived'``.
    4. ``git_cochange_sibling_tests`` (opt-out via ``include_cochange=False``): 2-step bridge via
       ``query_cochanged_files`` mapping co-changed production siblings to their direct ``INV-*`` bindings
       and reverse-importing ``is_test=1`` test files (gracefully empty when co-change tables are absent).
    """
    norm_changed: list[str] = []
    seen_changed: set[str] = set()
    for raw in changed_files or ():
        n = normalize_rel_path(str(raw or ""))
        if n and n not in seen_changed:
            seen_changed.add(n)
            norm_changed.append(n)
    if not norm_changed:
        return []

    root_res = repo_root.resolve()
    eidos_res = eidos_dir.resolve()
    if repo_config is not None:
        eff_cfg = repo_config
    else:
        eff_cfg, cfg_errs = load_repo_config_with_errors(eidos_dir=eidos_res, repo_root=root_res)
        if cfg_errs:
            eff_cfg = DEFAULT_CONFIG
    ws_exclude = tuple(eff_cfg.workspace.exclude) if eff_cfg is not None else ()
    try:
        eidos_prefix = eidos_res.relative_to(root_res).as_posix().strip("/")
    except ValueError:
        eidos_prefix = eidos_res.name or "eidos"

    # Load indexed files metadata (source, test, and specs)
    indexed_source_files: set[str] = set()
    indexed_test_files: set[str] = set()
    spec_path_to_doc_id: dict[str, str] = {}
    try:
        for row in conn.execute("SELECT rel_path, doc_type, doc_id FROM indexed_files;").fetchall():
            rp = normalize_rel_path(str(row["rel_path"] or ""))
            dt = str(row["doc_type"] or "").strip()
            did = str(row["doc_id"] or "").strip()
            if not rp:
                continue
            if dt == "code/source":
                indexed_source_files.add(rp)
            elif dt == "code/test":
                indexed_test_files.add(rp)
            elif did:
                spec_path_to_doc_id[rp] = did
                if eidos_prefix and not rp.startswith(f"{eidos_prefix}/"):
                    spec_path_to_doc_id[f"{eidos_prefix}/{rp}"] = did
    except sqlite3.OperationalError:
        pass

    # Load active entities and parent/governance edges
    active_entities: dict[str, str] = {}
    cmp_to_cnt: dict[str, str] = {}
    try:
        resolve_ref = build_spec_path_resolver(conn)
        for row in conn.execute("SELECT id, type, status, data_json FROM entities;").fetchall():
            if not _is_active_status(row["status"]):
                continue
            eid = str(row["id"] or "").strip()
            etype = str(row["type"] or "").strip()
            if not eid:
                continue
            active_entities[eid] = etype
            if etype == "tech/component":
                data = _parse_json_dict(row["data_json"])
                raw_cnt = data.get("container")
                if raw_cnt:
                    rcnt = str(resolve_ref(raw_cnt) or "").strip()
                    if rcnt.startswith("CNT-"):
                        cmp_to_cnt[eid] = rcnt
    except sqlite3.OperationalError:
        return []

    entity_to_caps: dict[str, set[str]] = {}
    entity_to_pols: dict[str, set[str]] = {}
    entity_to_asserted_invs: dict[str, set[str]] = {}
    derived_provs = set(allowed_provenances_for_confidence("derived"))
    downstream_dependents: dict[str, set[str]] = {}
    try:
        for row in conn.execute("SELECT source_id, target_id, rel_type, provenance FROM edges;").fetchall():
            src = str(row["source_id"] or "").strip()
            dst = str(row["target_id"] or "").strip()
            rel = str(row["rel_type"] or "").strip()
            prov = str(row["provenance"] or "declared_spec").strip()
            if not src or not dst:
                continue
            if rel == "part_of" and src.startswith("CMP-") and dst.startswith("CNT-") and dst in active_entities:
                cmp_to_cnt[src] = dst
            elif rel == "implements" and src.startswith("CAP-") and src in active_entities:
                entity_to_caps.setdefault(dst, set()).add(src)
            elif rel == "governed_by" and dst.startswith("POL-") and dst in active_entities:
                entity_to_pols.setdefault(src, set()).add(dst)
            elif rel == "governs" and src.startswith("POL-") and src in active_entities:
                entity_to_pols.setdefault(dst, set()).add(src)
            elif rel == "asserts" and dst.startswith("INV-") and src in active_entities:
                entity_to_asserted_invs.setdefault(src, set()).add(dst)
            elif (
                rel in ("consumes_api", "depends_on")
                and prov in derived_provs
                and src != dst
                and src in active_entities
            ):
                downstream_dependents.setdefault(dst, set()).add(src)
    except sqlite3.OperationalError:
        pass

    # Load all active invariants attributed strictly to their declaring active owner
    # (never leaking child component invariants onto parent CNT-* via container_id!)
    inv_bindings_by_id: dict[str, list[tuple[str, str, str | None]]] = {}
    entity_to_invs: dict[str, set[str]] = {k: set(v) for k, v in entity_to_asserted_invs.items()}
    try:
        for row in conn.execute("SELECT id, data_json FROM entities WHERE type = 'invariant';").fetchall():
            inv_id = str(row["id"] or "").strip()
            if not inv_id:
                continue
            idata = _parse_json_dict(row["data_json"])
            declaring_owner = str(idata.get("source_id") or "").strip()
            owners: set[str] = set()
            if declaring_owner:
                if declaring_owner not in active_entities:
                    continue
                owners.add(declaring_owner)
            else:
                # Fallback strictly in priority order when source_id is absent (synthetic DB fixtures)
                for key in ("component_id", "capability_id", "policy_id", "container_id"):
                    val = str(idata.get(key) or "").strip()
                    if val:
                        if val in active_entities:
                            owners.add(val)
                        break
            if not owners:
                continue
            parsed_bindings: list[tuple[str, str, str | None]] = []
            primary = _normalize_test_binding(idata.get("test_binding"))
            if primary is not None:
                parsed_bindings.append(primary)
            else:
                raw_matching = idata.get("matching_tests")
                if isinstance(raw_matching, list):
                    for mt in raw_matching:
                        pm = _normalize_test_binding(mt)
                        if pm is not None and pm not in parsed_bindings:
                            parsed_bindings.append(pm)
            if not parsed_bindings:
                continue
            inv_bindings_by_id[inv_id] = parsed_bindings
            for owner_id in owners:
                entity_to_invs.setdefault(owner_id, set()).add(inv_id)
    except sqlite3.OperationalError:
        pass

    def _expand_owner_governance_entities(seed_entities: set[str]) -> set[str]:
        """Expand seed entities to owning CMP/CNT, directly implementing CAP-*, and directly governing POL-*.

        Avoids hub fan-out through parent CNT-* to unrelated sibling capabilities or sibling components.
        """
        expanded = set(seed_entities)
        for eid in list(seed_entities):
            expanded.update(entity_to_caps.get(eid, ()))
            expanded.update(entity_to_pols.get(eid, ()))
            parent_cnt = cmp_to_cnt.get(eid)
            if parent_cnt and parent_cnt in active_entities:
                expanded.add(parent_cnt)
                expanded.update(entity_to_pols.get(parent_cnt, ()))
        return expanded

    # Accumulator keyed by canonical target string; highest-priority tier wins
    records: dict[str, dict[str, Any]] = {}

    def _add_record(
        *,
        target: str,
        file_path: str,
        test_name: str | None,
        tier: str,
        reason: str,
        invariant_id: str | None = None,
        entity_id: str | None = None,
        triggered_by: str | None = None,
    ) -> None:
        rank = AFFECTED_TEST_TIER_ORDER[tier]
        existing = records.get(target)
        if existing is None:
            records[target] = {
                "target": target,
                "file": file_path,
                "test_name": test_name,
                "tier": tier,
                "tier_rank": rank,
                "invariant_ids": [invariant_id] if invariant_id else [],
                "entities": [entity_id] if entity_id else [],
                "triggered_by": [triggered_by] if triggered_by else [],
                "reasons": [reason] if reason else [],
            }
            return
        if rank < int(existing["tier_rank"]):
            existing["tier"] = tier
            existing["tier_rank"] = rank
        if invariant_id and invariant_id not in existing["invariant_ids"]:
            existing["invariant_ids"].append(invariant_id)
        if entity_id and entity_id not in existing["entities"]:
            existing["entities"].append(entity_id)
        if triggered_by and triggered_by not in existing["triggered_by"]:
            existing["triggered_by"].append(triggered_by)
        if reason and reason not in existing["reasons"]:
            existing["reasons"].append(reason)

    # Partition changed files into test files, spec files, and production source files
    resolver = _CodeOwnershipResolver(conn)
    changed_test_files: list[str] = []
    changed_source_files: list[str] = []
    direct_seed_entities: dict[str, set[str]] = {}  # entity_id -> set of triggering changed files

    for cf in norm_changed:
        if cf in spec_path_to_doc_id:
            doc_id = spec_path_to_doc_id[cf]
            if doc_id in active_entities:
                direct_seed_entities.setdefault(doc_id, set()).add(cf)
            continue
        if cf.lower().endswith(".adoc"):
            # Skip deleted or unindexed AsciiDoc specs so they don't pollute changed_source_files
            continue
        is_test = cf in indexed_test_files or is_polyglot_test_file(
            cf,
            repo_root=root_res,
            eidos_dir=eidos_res,
            repo_config=eff_cfg,
        )
        if is_test:
            # Exclude deleted test files so formatters never emit nonexistent runnable targets
            if cf in indexed_test_files or (root_res / cf).is_file():
                changed_test_files.append(cf)
            continue
        changed_source_files.append(cf)
        owner = resolver.resolve(cf)
        if owner and owner in active_entities:
            direct_seed_entities.setdefault(owner, set()).add(cf)

    # --- Tier 1: direct_invariant ---
    direct_entity_triggers: dict[str, set[str]] = {}
    for seed_eid, trig_files in direct_seed_entities.items():
        for gov_eid in _expand_owner_governance_entities({seed_eid}):
            direct_entity_triggers.setdefault(gov_eid, set()).update(trig_files)

    for gov_eid, trig_files in sorted(direct_entity_triggers.items()):
        for inv_id in sorted(entity_to_invs.get(gov_eid, ())):
            for target, fp, tname in inv_bindings_by_id.get(inv_id, ()):
                for tf_trig in sorted(trig_files):
                    _add_record(
                        target=target,
                        file_path=fp,
                        test_name=tname,
                        tier=TIER_DIRECT_INVARIANT,
                        reason=f"Bound invariant {inv_id} on {gov_eid}",
                        invariant_id=inv_id,
                        entity_id=gov_eid,
                        triggered_by=tf_trig,
                    )

    # --- Tier 2: ast_test_consumer ---
    for ctf in changed_test_files:
        _add_record(
            target=ctf,
            file_path=ctf,
            test_name=None,
            tier=TIER_AST_TEST_CONSUMER,
            reason="Changed test file",
            triggered_by=ctf,
        )

    known_source_files = indexed_source_files | set(changed_source_files)
    reverse_test_imports = _build_reverse_test_import_map(conn, root_res, known_source_files)

    # Same-package Go whitebox tests (*_test.go in the same directory do not import their own package)
    go_tests_by_dir: dict[str, set[str]] = {}
    for tf in indexed_test_files:
        if tf.endswith("_test.go"):
            go_tests_by_dir.setdefault(posixpath.dirname(tf), set()).add(tf)

    importing_tests_for_changed: dict[str, set[str]] = {}  # test_file -> set of changed_source_files it imports
    for cf in changed_source_files:
        cf_owner = resolver.resolve(cf) or None
        for tf in sorted(reverse_test_imports.get(cf, ())):
            importing_tests_for_changed.setdefault(tf, set()).add(cf)
            _add_record(
                target=tf,
                file_path=tf,
                test_name=None,
                tier=TIER_AST_TEST_CONSUMER,
                reason=f"Imports {cf}",
                entity_id=cf_owner,
                triggered_by=cf,
            )
        if cf.endswith(".go") and not cf.endswith("_test.go"):
            for go_tf in sorted(go_tests_by_dir.get(posixpath.dirname(cf), ())):
                importing_tests_for_changed.setdefault(go_tf, set()).add(cf)
                _add_record(
                    target=go_tf,
                    file_path=go_tf,
                    test_name=None,
                    tier=TIER_AST_TEST_CONSUMER,
                    reason=f"Same-package Go test for {cf}",
                    entity_id=cf_owner,
                    triggered_by=cf,
                )

    # Enrich / extend Tier 2 via indexed symbol_references WHERE is_test = 1 (using idx_symrefs_symbol_test)
    if changed_source_files:
        changed_set = set(changed_source_files)
        sym_to_changed_files: dict[str, set[str]] = {}
        sym_has_toplevel_in_changed: set[str] = set()
        sym_to_other_files: dict[str, set[str]] = {}
        try:
            for row in conn.execute(
                """
                SELECT file_path, symbol, parent_symbol FROM code_symbols
                WHERE is_test = 0 AND is_primary = 1
                  AND kind NOT IN ('import', 'namespace', 'http_endpoint', 'http_request');
                """
            ).fetchall():
                fp = normalize_rel_path(str(row["file_path"] or ""))
                sym_low = str(row["symbol"] or "").strip().lower()
                parent_sym = str(row["parent_symbol"] or "").strip()
                if not fp or not sym_low or len(sym_low) < 3:
                    continue
                if fp in changed_set:
                    sym_to_changed_files.setdefault(sym_low, set()).add(fp)
                    if not parent_sym:
                        sym_has_toplevel_in_changed.add(sym_low)
                else:
                    sym_to_other_files.setdefault(sym_low, set()).add(fp)
        except sqlite3.OperationalError:
            sym_to_changed_files = {}

        if sym_to_changed_files:
            sym_list = sorted(sym_to_changed_files)
            try:
                for chunk_start in range(0, len(sym_list), _SQLITE_IN_CHUNK):
                    chunk = sym_list[chunk_start : chunk_start + _SQLITE_IN_CHUNK]
                    ph = ",".join("?" for _ in chunk)
                    for r in conn.execute(
                        f"SELECT DISTINCT source_file, referenced_symbol FROM symbol_references "
                        f"WHERE is_test = 1 AND referenced_symbol COLLATE NOCASE IN ({ph});",
                        chunk,
                    ).fetchall():
                        tf = normalize_rel_path(str(r["source_file"] or ""))
                        raw_sym = str(r["referenced_symbol"] or "").strip()
                        sym_low = raw_sym.lower()
                        if not tf or not raw_sym:
                            continue
                        defining_files = sym_to_changed_files.get(sym_low, set())
                        is_unique_toplevel = (
                            len(sym_low) >= 5
                            and sym_low in sym_has_toplevel_in_changed
                            and sym_low not in sym_to_other_files
                        )
                        imported_match = importing_tests_for_changed.get(tf, set()) & defining_files
                        if imported_match or is_unique_toplevel:
                            matched_files = sorted(imported_match or defining_files)
                            for mf in matched_files:
                                _add_record(
                                    target=tf,
                                    file_path=tf,
                                    test_name=None,
                                    tier=TIER_AST_TEST_CONSUMER,
                                    reason=f"References symbol '{raw_sym}' from {mf}",
                                    entity_id=resolver.resolve(mf) or None,
                                    triggered_by=mf,
                                )
            except sqlite3.OperationalError:
                pass

    # --- Tier 3: downstream_invariant (1-hop downstream dependents at min_confidence='derived') ---
    seed_comp_cnt = {
        eid for eid in direct_seed_entities if active_entities.get(eid) in ("tech/component", "tech/container")
    }
    if seed_comp_cnt:
        derived_neighbors = execute_k_hop_traversal(
            conn,
            sorted(seed_comp_cnt),
            max_depth=1,
            min_confidence="derived",
        )
        hop1_derived_ids = {str(n["id"]) for n in derived_neighbors if int(n.get("depth", 0)) == 1}
        downstream_triggers: dict[str, set[str]] = {}
        for seed_id in seed_comp_cnt:
            seed_files = direct_seed_entities.get(seed_id, set())
            for dep_id in downstream_dependents.get(seed_id, ()):
                if dep_id in hop1_derived_ids and dep_id not in direct_seed_entities:
                    for gov_eid in _expand_owner_governance_entities({dep_id}):
                        if gov_eid not in direct_entity_triggers:
                            downstream_triggers.setdefault(gov_eid, set()).update(seed_files)
        for dep_eid, trig_files in sorted(downstream_triggers.items()):
            for inv_id in sorted(entity_to_invs.get(dep_eid, ())):
                for target, fp, tname in inv_bindings_by_id.get(inv_id, ()):
                    for tf_trig in sorted(trig_files) or [None]:
                        _add_record(
                            target=target,
                            file_path=fp,
                            test_name=tname,
                            tier=TIER_DOWNSTREAM_INVARIANT,
                            reason=f"1-hop downstream dependent invariant {inv_id} on {dep_eid}",
                            invariant_id=inv_id,
                            entity_id=dep_eid,
                            triggered_by=tf_trig,
                        )

    # --- Tier 4: git_cochange_sibling_tests (2-step bridge via query_cochanged_files) ---
    if include_cochange and changed_source_files:
        try:
            cochanged_siblings = query_cochanged_files(
                conn,
                changed_source_files,
                repo_root=root_res,
                limit=10,
                ws_exclude=ws_exclude,
            )
        except sqlite3.OperationalError:
            cochanged_siblings = []

        for sib in cochanged_siblings:
            sib_file = normalize_rel_path(str(sib.get("file") or ""))
            if not sib_file or sib_file in seen_changed:
                continue
            # Step 2a: direct INV-* bindings on sibling's owning entity
            sib_owner = resolver.resolve(sib_file)
            if sib_owner and sib_owner in active_entities:
                for gov_eid in sorted(_expand_owner_governance_entities({sib_owner})):
                    for inv_id in sorted(entity_to_invs.get(gov_eid, ())):
                        for target, fp, tname in inv_bindings_by_id.get(inv_id, ()):
                            _add_record(
                                target=target,
                                file_path=fp,
                                test_name=tname,
                                tier=TIER_GIT_COCHANGE_SIBLING_TESTS,
                                reason=f"Co-changed production sibling {sib_file} ({gov_eid}: {inv_id})",
                                invariant_id=inv_id,
                                entity_id=gov_eid,
                                triggered_by=sib_file,
                            )
            # Step 2b: reverse-importing is_test=1 test files for sibling
            for tf in sorted(reverse_test_imports.get(sib_file, ())):
                _add_record(
                    target=tf,
                    file_path=tf,
                    test_name=None,
                    tier=TIER_GIT_COCHANGE_SIBLING_TESTS,
                    reason=f"Tests co-changed production sibling {sib_file}",
                    entity_id=sib_owner or None,
                    triggered_by=sib_file,
                )
            if sib_file.endswith(".go") and not sib_file.endswith("_test.go"):
                for go_tf in sorted(go_tests_by_dir.get(posixpath.dirname(sib_file), ())):
                    _add_record(
                        target=go_tf,
                        file_path=go_tf,
                        test_name=None,
                        tier=TIER_GIT_COCHANGE_SIBLING_TESTS,
                        reason=f"Same-package Go test for co-changed production sibling {sib_file}",
                        entity_id=sib_owner or None,
                        triggered_by=sib_file,
                    )

    ordered = sorted(
        records.values(),
        key=lambda item: (
            int(item["tier_rank"]),
            str(item["file"]),
            str(item["target"]),
        ),
    )
    return ordered


def format_affected_tests(
    affected: Sequence[dict[str, Any]],
    fmt: str,
    *,
    changed_files: Sequence[str] = (),
    include_cochange: bool = True,
) -> str:
    """Format affected test records for ``json``, ``paths``, ``pytest``, ``vitest``, or ``go``."""
    norm_fmt = (fmt or "paths").strip().lower()
    if norm_fmt not in SUPPORTED_AFFECTED_TEST_FORMATS:
        valid = ", ".join(sorted(SUPPORTED_AFFECTED_TEST_FORMATS))
        raise ValueError(f"Unsupported format '{fmt}'. Expected one of: {valid}.")

    unique_files = list(dict.fromkeys(str(item["file"]) for item in affected if item.get("file")))
    if norm_fmt == "json":
        tier_counts = {t: 0 for t in AFFECTED_TEST_TIER_ORDER}
        for item in affected:
            t = str(item.get("tier") or "")
            if t in tier_counts:
                tier_counts[t] += 1
        payload = {
            "changed_files": list(changed_files),
            "include_cochange": include_cochange,
            "count": len(affected),
            "file_count": len(unique_files),
            "tier_counts": tier_counts,
            "files": unique_files,
            "tests": list(affected),
        }
        return orjson.dumps(payload, option=orjson.OPT_INDENT_2).decode("utf-8")

    if norm_fmt == "paths":
        return "\n".join(unique_files)

    if norm_fmt == "pytest":
        # Prefer whole-file runnable targets when present; otherwise emit exact node IDs (file::func).
        # Skip non-test Python helpers such as conftest.py unless bound by an explicit ::test_name.
        py_items = [
            item
            for item in affected
            if Path(str(item.get("file") or "")).suffix.lower() in _PYTHON_EXTS
            and (bool(item.get("test_name")) or _is_pytest_runnable_file(str(item.get("file") or "")))
        ]
        whole_files = {str(item["file"]) for item in py_items if not item.get("test_name")}
        targets: list[str] = []
        seen: set[str] = set()
        for item in py_items:
            fp = str(item["file"])
            cand = fp if fp in whole_files else str(item["target"])
            if cand not in seen:
                seen.add(cand)
                targets.append(cand)
        return ("pytest " + " ".join(shlex.quote(t) for t in targets)) if targets else ""

    if norm_fmt == "vitest":
        js_files = list(
            dict.fromkeys(
                str(item["file"]) for item in affected if _is_vitest_runnable_file(str(item.get("file") or ""))
            )
        )
        return ("vitest run " + " ".join(shlex.quote(f) for f in js_files)) if js_files else ""

    # norm_fmt == "go"
    go_pkgs: list[str] = []
    seen_pkgs: set[str] = set()
    for item in affected:
        fp = str(item.get("file") or "")
        if fp.endswith("_test.go"):
            parent = posixpath.dirname(fp)
            pkg = f"./{parent}" if parent and parent != "." else "."
            if pkg not in seen_pkgs:
                seen_pkgs.add(pkg)
                go_pkgs.append(pkg)
    return ("go test " + " ".join(shlex.quote(p) for p in go_pkgs)) if go_pkgs else ""
