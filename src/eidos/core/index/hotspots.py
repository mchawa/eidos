"""Cross-signal architectural hotspot scoring and bidirectional shadow boundary detection (CMP-GRAPH-TRAVERSAL-ENGINE)."""

from __future__ import annotations

import math
import sqlite3
from pathlib import Path
from typing import Any

import orjson

from eidos.core.index.code_graph import (
    _CodeOwnershipResolver,
    build_module_to_file_map,
    build_php_composer_context_from_db,
    discover_go_module_roots,
    discover_rust_crate_map,
    resolve_import_target_files,
)
from eidos.core.index.storage import build_spec_path_resolver
from eidos.core.workspace.project import _POLYGLOT_TEST_CODE_EXTS

_CODE_EXTS: frozenset[str] = frozenset(_POLYGLOT_TEST_CODE_EXTS)

DEFAULT_HOTSPOTS_LIMIT = 15
SHADOW_MIN_SUPPORT = 3
SHADOW_MIN_CONFIDENCE = 0.50
SHADOW_MIN_LIFT = 1.5
_SQLITE_IN_CHUNK = 400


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


def _risk_level_for_score(score: float) -> str:
    if score >= 65.0:
        return "high"
    if score >= 35.0:
        return "medium"
    return "low"


def _load_active_topology(
    conn: sqlite3.Connection,
) -> tuple[
    dict[str, dict[str, Any]],
    dict[str, dict[str, Any]],
    dict[str, str],
    list[tuple[str, dict[str, Any]]],
    set[str],
    Any,
]:
    """Load active components, containers, CMP->CNT parents, active ARCH-* boundaries, and active capability IDs."""
    resolve_ref = build_spec_path_resolver(conn)
    components: dict[str, dict[str, Any]] = {}
    containers: dict[str, dict[str, Any]] = {}
    arch_boundaries: list[tuple[str, dict[str, Any]]] = []
    active_capabilities: set[str] = set()
    cmp_to_cnt: dict[str, str] = {}

    for row in conn.execute(
        "SELECT id, type, title, status, data_json FROM entities "
        "WHERE type IN ('tech/component', 'tech/container', 'tech/architecture', 'product/capability') "
        "ORDER BY id ASC;"
    ).fetchall():
        if not _is_active_status(row["status"]):
            continue
        eid = str(row["id"] or "").strip()
        etype = str(row["type"] or "").strip()
        if not eid:
            continue
        if etype == "product/capability":
            active_capabilities.add(eid)
            continue
        data = _parse_json_dict(row["data_json"])
        title = str(row["title"] or data.get("title") or eid).strip()
        if etype == "tech/component":
            components[eid] = {"id": eid, "title": title, "data": data}
            raw_cnt = data.get("container")
            if raw_cnt:
                resolved_cnt = str(resolve_ref(raw_cnt) or "").strip()
                if resolved_cnt.startswith("CNT-"):
                    cmp_to_cnt[eid] = resolved_cnt
        elif etype == "tech/container":
            containers[eid] = {
                "id": eid,
                "title": title,
                "tier": str(data.get("tier") or "").strip().lower(),
                "data": data,
            }
        elif etype == "tech/architecture":
            raw_ib = data.get("import_boundaries")
            if isinstance(raw_ib, dict):
                arch_boundaries.append((eid, raw_ib))

    for row in conn.execute(
        "SELECT source_id, target_id FROM edges "
        "WHERE rel_type = 'part_of' AND source_id LIKE 'CMP-%' AND target_id LIKE 'CNT-%';"
    ).fetchall():
        src = str(row["source_id"] or "").strip()
        dst = str(row["target_id"] or "").strip()
        if src in components and dst in containers:
            cmp_to_cnt[src] = dst

    for cid in list(cmp_to_cnt):
        if cmp_to_cnt[cid] not in containers:
            cmp_to_cnt.pop(cid, None)

    return components, containers, cmp_to_cnt, arch_boundaries, active_capabilities, resolve_ref


def _extract_ratchet_entries(
    arch_boundaries: list[tuple[str, dict[str, Any]]],
    resolve_ref: Any,
) -> list[tuple[str, str, int]]:
    entries: list[tuple[str, str, int]] = []
    for _arch_id, ib in arch_boundaries:
        raw_ratchet = ib.get("ratchet_baseline")
        if not isinstance(raw_ratchet, list):
            continue
        for item in raw_ratchet:
            if not isinstance(item, dict):
                continue
            src = str(resolve_ref(item.get("source") or "") or "").strip()
            dst = str(resolve_ref(item.get("target") or "") or "").strip()
            if not src or not dst:
                continue
            try:
                max_imp = int(item.get("max_imports") or 0)
            except (TypeError, ValueError):
                max_imp = 0
            if max_imp <= 0:
                continue
            entries.append((src, dst, max_imp))
    return entries


def _normalize_bound_test_file(raw_binding: Any) -> str:
    txt = str(raw_binding or "").strip().replace("\\", "/")
    if not txt or txt.upper() == "N/A":
        return ""
    file_part = txt.split("::", 1)[0].strip()
    while file_part.startswith("./"):
        file_part = file_part[2:]
    return file_part


def compute_architectural_hotspots(
    conn: sqlite3.Connection,
    repo_root: Path,
    eidos_dir: Path,
    *,
    limit: int = DEFAULT_HOTSPOTS_LIMIT,
) -> list[dict[str, Any]]:
    """Compute deterministic 0..100 governance risk hotspots across active components.

    Combines four existing signals with zero schema changes and zero AI calls:
    1. Historical churn (``git_file_commits`` weighted commits).
    2. Static incoming fan-in (distinct ``code_couplings`` incoming callers plus file-level
       ``ast_import``-scoped ``log1p(symbol_references)`` weight).
    3. Effective ``INV-*`` coverage (direct ``CMP-*`` invariants plus active ``CAP-*`` invariants
       whose capability binds the component or whose ``test_binding`` file imports the component's files).
    4. Active ``ratchet_baseline`` import-boundary debt (strictly ``max_imports > 0``).
    """
    _ = eidos_dir  # Accepted for parity with compute_governance_health
    components, containers, cmp_to_cnt, arch_boundaries, active_capabilities, resolve_ref = _load_active_topology(conn)
    if not components:
        return []

    root_res = repo_root.resolve()
    resolver = _CodeOwnershipResolver(conn)

    # 1. Map live governed production code files to their primary active component
    indexed_code_files: set[str] = set()
    for row in conn.execute("SELECT rel_path FROM indexed_files WHERE doc_type = 'code/source';").fetchall():
        fp = str(row["rel_path"] or "").strip().replace("\\", "/")
        if fp and Path(fp).suffix.lower() in _CODE_EXTS:
            indexed_code_files.add(fp)

    comp_files: dict[str, set[str]] = {cid: set() for cid in components}
    file_to_comp: dict[str, str] = {}
    for fp in sorted(indexed_code_files):
        owner = resolver.resolve(fp)
        if owner and owner in components:
            comp_files[owner].add(fp)
            file_to_comp[fp] = owner

    # 2. Churn from git_file_commits (restricted to live indexed production code files when index is populated)
    comp_commits: dict[str, int] = dict.fromkeys(components, 0)
    comp_weighted: dict[str, float] = dict.fromkeys(components, 0.0)
    try:
        commit_rows = conn.execute("SELECT file_path, commit_count, weighted_commits FROM git_file_commits;").fetchall()
    except sqlite3.OperationalError:
        commit_rows = []
    for row in commit_rows:
        fp = str(row["file_path"] or "").strip().replace("\\", "/")
        if not fp or Path(fp).suffix.lower() not in _CODE_EXTS:
            continue
        owner = file_to_comp.get(fp)
        if owner is None:
            if indexed_code_files:
                # Skip deleted, test, or unowned files whenever live indexed_files exist
                continue
            cand = resolver.resolve(fp)
            if cand and cand in components:
                owner = cand
                comp_files[owner].add(fp)
                file_to_comp[fp] = owner
        if owner is not None:
            comp_commits[owner] += max(0, int(row["commit_count"] or 0))
            comp_weighted[owner] += max(0.0, float(row["weighted_commits"] or 0.0))

    # 3. Incoming static fan-in (ast_import + ast_http) + file-level ast_import-scoped symbol_references
    incoming_caller_pairs: dict[str, set[tuple[str, str]]] = {cid: set() for cid in components}
    # Map src_file -> list of (target_component_id, target_file_path) strictly for ast_import couplings
    ast_import_edges_by_src: dict[str, set[tuple[str, str]]] = {}
    cnt_coupling_comps: dict[tuple[str, str], set[str]] = {}
    try:
        coupling_rows = conn.execute(
            """
            SELECT source_entity_id, target_entity_id, source_cnt_id, target_cnt_id, provenance, src_file, target_ref
            FROM code_couplings
            WHERE provenance IN ('ast_import', 'ast_http');
            """
        ).fetchall()
    except sqlite3.OperationalError:
        coupling_rows = []

    for row in coupling_rows:
        src_ent = str(row["source_entity_id"] or "").strip()
        dst_ent = str(row["target_entity_id"] or "").strip()
        src_cnt = str(row["source_cnt_id"] or "").strip()
        dst_cnt = str(row["target_cnt_id"] or "").strip()
        prov = str(row["provenance"] or "").strip()
        src_file = str(row["src_file"] or "").strip().replace("\\", "/")
        target_ref = str(row["target_ref"] or "").strip().replace("\\", "/")
        if dst_ent in components and src_ent and src_ent != dst_ent:
            incoming_caller_pairs[dst_ent].add((src_ent, src_file))
            if prov == "ast_import" and src_file and target_ref:
                ast_import_edges_by_src.setdefault(src_file, set()).add((dst_ent, target_ref))
        if src_cnt and dst_cnt and src_cnt != dst_cnt:
            if src_ent in components:
                cnt_coupling_comps.setdefault((src_cnt, dst_cnt), set()).add(src_ent)
            if dst_ent in components:
                cnt_coupling_comps.setdefault((src_cnt, dst_cnt), set()).add(dst_ent)

    # Strictly file-level ast_import-scoped symbol references (mirroring fts_query.py:665-683)
    comp_ref_ids: dict[str, set[int]] = {cid: set() for cid in components}
    if ast_import_edges_by_src:
        file_def_symbols: dict[str, set[str]] = {}
        try:
            sym_rows = conn.execute(
                """
                SELECT file_path, symbol FROM code_symbols
                WHERE is_test = 0 AND is_primary = 1
                  AND kind NOT IN ('import', 'namespace', 'http_endpoint', 'http_request');
                """
            ).fetchall()
        except sqlite3.OperationalError:
            sym_rows = []
        for row in sym_rows:
            fp = str(row["file_path"] or "").strip().replace("\\", "/")
            sym = str(row["symbol"] or "").strip().lower()
            if fp and sym:
                file_def_symbols.setdefault(fp, set()).add(sym)

        if file_def_symbols:
            try:
                imp_list = sorted(ast_import_edges_by_src)
                for chunk_start in range(0, len(imp_list), _SQLITE_IN_CHUNK):
                    chunk = imp_list[chunk_start : chunk_start + _SQLITE_IN_CHUNK]
                    ph = ",".join("?" for _ in chunk)
                    for r in conn.execute(
                        f"SELECT id, source_file, referenced_symbol FROM symbol_references "
                        f"WHERE is_test = 0 AND source_file IN ({ph});",
                        chunk,
                    ).fetchall():
                        sf = str(r["source_file"] or "").strip().replace("\\", "/")
                        sym_low = str(r["referenced_symbol"] or "").strip().lower()
                        rid = int(r["id"])
                        for target_cid, target_fp in ast_import_edges_by_src.get(sf, ()):
                            if sym_low in file_def_symbols.get(target_fp, ()):
                                comp_ref_ids[target_cid].add(rid)
            except sqlite3.OperationalError:
                pass

    # 4. Effective invariant coverage (direct CMP-* + active CAP-* via implements + bound test_binding file imports)
    comp_invariants: dict[str, set[str]] = {cid: set() for cid in components}
    cap_to_comps: dict[str, set[str]] = {}
    for row in conn.execute(
        "SELECT source_id, target_id FROM edges "
        "WHERE rel_type = 'implements' AND source_id LIKE 'CAP-%' AND target_id LIKE 'CMP-%';"
    ).fetchall():
        cap_id = str(row["source_id"] or "").strip()
        cid = str(row["target_id"] or "").strip()
        if cap_id in active_capabilities and cid in components:
            cap_to_comps.setdefault(cap_id, set()).add(cid)

    # Pre-parse invariants first so we only resolve test imports for the exact set of bound_test_files
    parsed_invariants: list[tuple[str, str, str, str, set[str]]] = []
    all_bound_test_files: set[str] = set()
    for row in conn.execute("SELECT id, data_json FROM entities WHERE type = 'invariant';").fetchall():
        inv_id = str(row["id"] or "").strip()
        if not inv_id:
            continue
        idata = _parse_json_dict(row["data_json"])
        src_id = str(idata.get("source_id") or "").strip()
        comp_id_field = str(idata.get("component_id") or "").strip()
        cap_id_field = str(idata.get("capability_id") or "").strip()
        cap_owner = cap_id_field or (src_id if src_id.startswith("CAP-") else "")
        # Skip invariants owned solely by deprecated/retired capabilities
        if (
            cap_owner
            and cap_owner not in active_capabilities
            and src_id not in components
            and comp_id_field not in components
        ):
            continue
        bound_test_files: set[str] = set()
        tb_file = _normalize_bound_test_file(idata.get("test_binding"))
        if tb_file:
            bound_test_files.add(tb_file)
        matching_tests = idata.get("matching_tests")
        if isinstance(matching_tests, list):
            for mt in matching_tests:
                mf = _normalize_bound_test_file(mt)
                if mf:
                    bound_test_files.add(mf)
        parsed_invariants.append((inv_id, src_id, comp_id_field, cap_owner, bound_test_files))
        all_bound_test_files.update(bound_test_files)

    # Resolve test files -> components ONLY for bound test files referenced by active invariants
    test_file_to_comps: dict[str, set[str]] = {}
    all_target_files = sorted(file_to_comp)
    if all_target_files and all_bound_test_files:
        test_import_rows: list[Any] = []
        try:
            btf_list = sorted(all_bound_test_files)
            for chunk_start in range(0, len(btf_list), _SQLITE_IN_CHUNK):
                chunk = btf_list[chunk_start : chunk_start + _SQLITE_IN_CHUNK]
                ph = ",".join("?" for _ in chunk)
                test_import_rows.extend(
                    conn.execute(
                        f"SELECT file_path, symbol FROM code_symbols "
                        f"WHERE is_test = 1 AND kind = 'import' AND file_path IN ({ph});",
                        chunk,
                    ).fetchall()
                )
        except sqlite3.OperationalError:
            test_import_rows = []
        if test_import_rows:
            known_files = set(all_target_files)
            mod_map = build_module_to_file_map(known_files)
            go_modules = discover_go_module_roots(root_res, known_files)
            go_files_by_dir: dict[str, list[str]] = {}
            for kf in all_target_files:
                if kf.endswith(".go") and not kf.endswith("_test.go"):
                    parent_dir = kf.rsplit("/", 1)[0] if "/" in kf else ""
                    go_files_by_dir.setdefault(parent_dir, []).append(kf)
            rust_crates = discover_rust_crate_map(root_res, known_files)
            php_ctx = build_php_composer_context_from_db(conn, root_res, known_files)
            for r in test_import_rows:
                tf = str(r["file_path"] or "").strip().replace("\\", "/")
                imp_sym = str(r["symbol"] or "").strip()
                if not tf or not imp_sym:
                    continue
                targets = resolve_import_target_files(
                    tf,
                    imp_sym,
                    known_files,
                    mod_map,
                    repo_root=root_res,
                    go_modules=go_modules,
                    go_files_by_dir=go_files_by_dir,
                    rust_crates=rust_crates,
                    php_context=php_ctx,
                )
                for tgt_f in targets:
                    owner_cid = file_to_comp.get(tgt_f.replace("\\", "/"))
                    if owner_cid:
                        test_file_to_comps.setdefault(tf, set()).add(owner_cid)

    for inv_id, src_id, comp_id_field, cap_owner, bound_test_files in parsed_invariants:
        has_binding = bool(bound_test_files)
        if src_id in components:
            comp_invariants[src_id].add(inv_id)
        if comp_id_field in components:
            comp_invariants[comp_id_field].add(inv_id)
        if cap_owner and cap_owner in active_capabilities and has_binding:
            for cid in cap_to_comps.get(cap_owner, ()):
                comp_invariants[cid].add(inv_id)
        for tf in bound_test_files:
            for cid in test_file_to_comps.get(tf, ()):
                comp_invariants[cid].add(inv_id)

    for row in conn.execute(
        "SELECT source_id, target_id FROM edges "
        "WHERE rel_type = 'asserts' AND source_id LIKE 'CMP-%' AND target_id LIKE 'INV-%';"
    ).fetchall():
        cid = str(row["source_id"] or "").strip()
        inv_id = str(row["target_id"] or "").strip()
        if cid in components and inv_id:
            comp_invariants[cid].add(inv_id)

    # 5. Active ratchet_baseline debt per component (strictly max_imports > 0)
    comp_debt: dict[str, int] = dict.fromkeys(components, 0)
    ratchet_entries = _extract_ratchet_entries(arch_boundaries, resolve_ref)
    for r_src, r_dst, max_imp in ratchet_entries:
        matched_direct = False
        if r_src in components:
            comp_debt[r_src] += max_imp
            matched_direct = True
        if r_dst in components:
            comp_debt[r_dst] += max_imp
            matched_direct = True
        if not matched_direct and r_src.startswith("CNT-") and r_dst.startswith("CNT-"):
            participating = cnt_coupling_comps.get((r_src, r_dst))
            if participating:
                for cid in participating:
                    if cid in comp_debt:
                        comp_debt[cid] += max_imp
            else:
                for cid, parent_cnt in cmp_to_cnt.items():
                    if parent_cnt == r_src:
                        comp_debt[cid] += max_imp

    # 6. Compute deterministic normalized composite risk score (0..100)
    fan_in_raw: dict[str, float] = {
        cid: float(len(incoming_caller_pairs[cid])) + math.log1p(len(comp_ref_ids[cid])) for cid in components
    }
    max_weighted = max(comp_weighted.values(), default=0.0)
    max_fan_in = max(fan_in_raw.values(), default=0.0)
    max_debt = max(comp_debt.values(), default=0)

    scored: list[dict[str, Any]] = []
    for cid, meta in components.items():
        w_commits = comp_weighted[cid]
        c_count = comp_commits[cid]
        fan_in_count = len(incoming_caller_pairs[cid])
        ref_count = len(comp_ref_ids[cid])
        inv_count = len(comp_invariants[cid])
        debt_count = comp_debt[cid]

        churn_norm = (math.log1p(w_commits) / math.log1p(max_weighted)) if max_weighted > 0.0 else 0.0
        fan_in_norm = (math.log1p(fan_in_raw[cid]) / math.log1p(max_fan_in)) if max_fan_in > 0.0 else 0.0
        inv_gap = 1.0 / (1.0 + float(inv_count))
        debt_norm = (math.log1p(debt_count) / math.log1p(max_debt)) if (max_debt > 0 and debt_count > 0) else 0.0

        risk_score = round(min(100.0, 35.0 * churn_norm + 30.0 * fan_in_norm + 20.0 * inv_gap + 15.0 * debt_norm), 1)
        parent_cnt = cmp_to_cnt.get(cid, "")
        scored.append(
            {
                "entity_id": cid,
                "title": meta["title"],
                "container_id": parent_cnt,
                "container_title": containers[parent_cnt]["title"] if parent_cnt in containers else "",
                "risk_score": risk_score,
                "risk_level": _risk_level_for_score(risk_score),
                "commit_count": c_count,
                "weighted_commits": round(w_commits, 2),
                "incoming_fan_in": fan_in_count,
                "incoming_ref_count": ref_count,
                "invariant_count": inv_count,
                "ratchet_debt_count": debt_count,
                "file_count": len(comp_files[cid]),
            }
        )

    scored.sort(
        key=lambda item: (
            -float(item["risk_score"]),
            -float(item["weighted_commits"]),
            -int(item["incoming_fan_in"]),
            str(item["entity_id"]),
        )
    )
    if limit > 0:
        return scored[:limit]
    return scored


def detect_shadow_boundary_violations(
    conn: sqlite3.Connection,
    *,
    repo_root: Path | None = None,
    min_support: int = SHADOW_MIN_SUPPORT,
    min_confidence: float = SHADOW_MIN_CONFIDENCE,
    min_lift: float = SHADOW_MIN_LIFT,
) -> list[dict[str, Any]]:
    """Detect strictly advisory Shadow Boundary Violations across mutually isolated code containers.

    Flags an unordered container pair ``(CNT-A, CNT-B)`` ONLY when:
    1. BOTH directions ``A -> B`` and ``B -> A`` are forbidden by ``ARCH-*.import_boundaries.tier_rules.{deny,allow}``
       or ``CNT-*.import_boundary.{deny,allow}`` (preventing false positives on legal one-way vertical co-evolution).
    2. Neither direction has an existing static ``ast_import``/``ast_http`` coupling or active ``ratchet_baseline`` entry.
    3. Live governed production code files (``_CODE_EXTS`` only, excluding docs/Markdown containers, tests, and deleted
       files) belonging to the two containers exhibit calibrated historical Git co-change coupling
       (``support >= min_support``, ``confidence >= min_confidence``, ``lift >= min_lift``).
    """
    try:
        state_rows = conn.execute("SELECT key, value FROM git_cochange_state;").fetchall()
    except sqlite3.OperationalError:
        return []
    state = {str(r["key"]): str(r["value"]) for r in state_rows}
    if state.get("status") != "ok":
        return []
    try:
        total_w = float(state.get("total_weighted_commits", "0.0"))
    except ValueError:
        return []
    if total_w <= 0.0:
        return []

    _components, containers, cmp_to_cnt, arch_boundaries, _active_caps, resolve_ref = _load_active_topology(conn)
    if len(containers) < 2:
        return []

    # Pre-parse per-container import_boundary allow/deny and ARCH-* tier_rules allow/deny
    cnt_bounds: dict[str, tuple[set[str], set[str]]] = {}
    for cid, cmeta in containers.items():
        raw_ib = cmeta["data"].get("import_boundary")
        if isinstance(raw_ib, dict):
            raw_allow = raw_ib.get("allow")
            raw_deny = raw_ib.get("deny")
            allow_ids = (
                {str(resolve_ref(x) or "").strip() for x in raw_allow if x} if isinstance(raw_allow, list) else set()
            )
            deny_ids = (
                {str(resolve_ref(x) or "").strip() for x in raw_deny if x} if isinstance(raw_deny, list) else set()
            )
            allow_ids.discard("")
            deny_ids.discard("")
            if allow_ids or deny_ids:
                cnt_bounds[cid] = (allow_ids, deny_ids)

    parsed_tier_rules: list[tuple[str, dict[str, tuple[set[str], set[str]]]]] = []
    for arch_id, ib in arch_boundaries:
        raw_tr = ib.get("tier_rules")
        if not isinstance(raw_tr, dict):
            continue
        tmap: dict[str, tuple[set[str], set[str]]] = {}
        for src_tier, rule_obj in raw_tr.items():
            st = str(src_tier or "").strip().lower()
            if not st or not isinstance(rule_obj, dict):
                continue
            r_allow = rule_obj.get("allow")
            r_deny = rule_obj.get("deny")
            allow_t = {str(x).strip().lower() for x in r_allow if x} if isinstance(r_allow, list) else set()
            deny_t = {str(x).strip().lower() for x in r_deny if x} if isinstance(r_deny, list) else set()
            if allow_t or deny_t:
                tmap[st] = (allow_t, deny_t)
        if tmap:
            parsed_tier_rules.append((arch_id, tmap))

    def _forbidden_rule(src_cnt: str, dst_cnt: str) -> str:
        if src_cnt in cnt_bounds:
            c_allow, c_deny = cnt_bounds[src_cnt]
            if dst_cnt in c_deny:
                return f"{src_cnt}.import_boundary.deny"
            if c_allow and dst_cnt not in c_allow:
                return f"{src_cnt}.import_boundary.allow"
        s_tier = containers[src_cnt]["tier"]
        d_tier = containers[dst_cnt]["tier"]
        if s_tier and d_tier:
            for arch_id, tmap in parsed_tier_rules:
                if s_tier in tmap:
                    t_allow, t_deny = tmap[s_tier]
                    if d_tier in t_deny:
                        return f"{arch_id}.tier_rules.{s_tier}.deny({d_tier})"
                    if t_allow and d_tier not in t_allow:
                        return f"{arch_id}.tier_rules.{s_tier}.allow({d_tier})"
        return ""

    # Collect existing static couplings and active ratchet_baseline pairs (unordered)
    excluded_pairs: set[tuple[str, str]] = set()
    try:
        for row in conn.execute(
            """
            SELECT DISTINCT source_cnt_id, target_cnt_id FROM code_couplings
            WHERE provenance IN ('ast_import', 'ast_http')
              AND source_cnt_id != '' AND target_cnt_id != '' AND source_cnt_id != target_cnt_id;
            """
        ).fetchall():
            sc = str(row["source_cnt_id"] or "").strip()
            dc = str(row["target_cnt_id"] or "").strip()
            if sc and dc and sc != dc:
                excluded_pairs.add((sc, dc) if sc < dc else (dc, sc))
    except sqlite3.OperationalError:
        pass

    for r_src, r_dst, _max_imp in _extract_ratchet_entries(arch_boundaries, resolve_ref):
        sc = r_src if r_src in containers else cmp_to_cnt.get(r_src, "")
        dc = r_dst if r_dst in containers else cmp_to_cnt.get(r_dst, "")
        if sc and dc and sc != dc:
            excluded_pairs.add((sc, dc) if sc < dc else (dc, sc))

    # Build mutually isolated candidate container pairs
    sorted_cnt_ids = sorted(containers)
    isolated_pairs: dict[tuple[str, str], tuple[str, str]] = {}
    for i, c1 in enumerate(sorted_cnt_ids):
        for c2 in sorted_cnt_ids[i + 1 :]:
            if (c1, c2) in excluded_pairs:
                continue
            r_12 = _forbidden_rule(c1, c2)
            if not r_12:
                continue
            r_21 = _forbidden_rule(c2, c1)
            if not r_21:
                continue
            isolated_pairs[(c1, c2)] = (r_12, r_21)

    if not isolated_pairs:
        return []

    # Map live governed production code files (_CODE_EXTS only) -> owning CNT-*
    indexed_code_files = {
        str(r["rel_path"] or "").strip().replace("\\", "/")
        for r in conn.execute("SELECT rel_path FROM indexed_files WHERE doc_type = 'code/source';").fetchall()
        if str(r["rel_path"] or "").strip()
    }
    root_res = repo_root.resolve() if repo_root is not None else None

    file_weights: dict[str, float] = {}
    try:
        weight_rows = conn.execute("SELECT file_path, weighted_commits FROM git_file_commits;").fetchall()
    except sqlite3.OperationalError:
        return []
    for row in weight_rows:
        fp = str(row["file_path"] or "").strip().replace("\\", "/")
        w = float(row["weighted_commits"] or 0.0)
        if not fp or w <= 0.0 or Path(fp).suffix.lower() not in _CODE_EXTS:
            continue
        if indexed_code_files:
            if fp not in indexed_code_files:
                continue
        elif root_res is not None and not (root_res / fp).is_file():
            continue
        file_weights[fp] = w
    if not file_weights:
        return []

    resolver = _CodeOwnershipResolver(conn)
    file_to_cnt: dict[str, str] = {}
    for fp in file_weights:
        owner = resolver.resolve(fp)
        if not owner:
            continue
        if owner in containers:
            file_to_cnt[fp] = owner
        elif owner in cmp_to_cnt:
            file_to_cnt[fp] = cmp_to_cnt[owner]

    if not file_to_cnt:
        return []

    # Evaluate calibrated co-change pairs across mutually isolated containers
    pair_evidence: dict[tuple[str, str], list[dict[str, Any]]] = {}
    try:
        cochange_rows = conn.execute(
            """
            SELECT file_a, file_b, cochange_count, weighted_score
            FROM git_cochange_pairs
            WHERE cochange_count >= ?;
            """,
            (int(min_support),),
        ).fetchall()
    except sqlite3.OperationalError:
        return []

    for row in cochange_rows:
        fa = str(row["file_a"] or "").strip().replace("\\", "/")
        fb = str(row["file_b"] or "").strip().replace("\\", "/")
        ca = file_to_cnt.get(fa)
        cb = file_to_cnt.get(fb)
        if not ca or not cb or ca == cb:
            continue
        key = (ca, cb) if ca < cb else (cb, ca)
        if key not in isolated_pairs:
            continue
        wa = file_weights.get(fa, 0.0)
        wb = file_weights.get(fb, 0.0)
        wab = float(row["weighted_score"] or 0.0)
        cnt = int(row["cochange_count"] or 0)
        if wa <= 0.0 or wb <= 0.0 or wab <= 0.0:
            continue

        best_conf = 0.0
        best_lift = 0.0
        for ws, wd in ((wa, wb), (wb, wa)):
            conf = min(1.0, wab / ws)
            p_dst = wd / total_w
            lift = (conf / p_dst) if p_dst > 0.0 else 0.0
            if conf >= min_confidence and lift >= min_lift and (conf, lift) > (best_conf, best_lift):
                best_conf = conf
                best_lift = lift

        if best_conf > 0.0:
            ordered_fa, ordered_fb = (fa, fb) if ca < cb else (fb, fa)
            pair_evidence.setdefault(key, []).append(
                {
                    "file_a": ordered_fa,
                    "file_b": ordered_fb,
                    "cochange_count": cnt,
                    "confidence": round(best_conf, 2),
                    "lift": round(best_lift, 2),
                }
            )

    violations: list[dict[str, Any]] = []
    for (c1, c2), items in pair_evidence.items():
        items.sort(
            key=lambda x: (
                -int(x["cochange_count"]),
                -float(x["confidence"]),
                -float(x["lift"]),
                x["file_a"],
                x["file_b"],
            )
        )
        top = items[0]
        r_12, r_21 = isolated_pairs[(c1, c2)]
        violations.append(
            {
                "container_a": c1,
                "container_b": c2,
                "container_a_title": containers[c1]["title"],
                "container_b_title": containers[c2]["title"],
                "rule_a_to_b": r_12,
                "rule_b_to_a": r_21,
                "support": int(top["cochange_count"]),
                "confidence": float(top["confidence"]),
                "lift": float(top["lift"]),
                "file_pair_count": len(items),
                "sample_file_pairs": items[:5],
            }
        )

    violations.sort(
        key=lambda v: (
            -int(v["support"]),
            -float(v["confidence"]),
            -float(v["lift"]),
            str(v["container_a"]),
            str(v["container_b"]),
        )
    )
    return violations
