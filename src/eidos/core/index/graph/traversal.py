"""Bounded BFS k-hop blast-radius traversal, symbol/path resolution, catalog, delta impact, and governance health (CMP-GRAPH-TRAVERSAL-ENGINE)."""

from __future__ import annotations

import contextlib
import re
import sqlite3
from pathlib import Path
from typing import Any

from eidos.core.index.graph.hotspots import (
    DEFAULT_HOTSPOTS_LIMIT,
    compute_architectural_hotspots,
    detect_shadow_boundary_violations,
)
from eidos.core.index.graph.storage import (
    get_cached_spec_document,
    is_active_entity_status,
    is_conn_read_only,
    parse_json_dict,
)
from eidos.core.index.graph.traversal_impact import (
    _WALK_CERTAINTY_RANK as _WALK_CERTAINTY_RANK,
)
from eidos.core.index.graph.traversal_impact import (
    _extract_symbol_query_targets as _extract_symbol_query_targets,
)
from eidos.core.index.graph.traversal_impact import (
    _project_symbol_reference_callers as _project_symbol_reference_callers,
)
from eidos.core.index.graph.traversal_impact import (
    compute_delta_impact_in_db as compute_delta_impact_in_db,
)
from eidos.core.index.graph.traversal_impact import (
    execute_k_hop_traversal as execute_k_hop_traversal,
)
from eidos.core.index.graph.traversal_impact import (
    query_spec_catalog_in_db as query_spec_catalog_in_db,
)
from eidos.core.index.graph.traversal_resolve import (
    _DOUBLE_COLON_QUAL_SQL as _DOUBLE_COLON_QUAL_SQL,
)
from eidos.core.index.graph.traversal_resolve import (
    _FILE_QUERY_EXTS as _FILE_QUERY_EXTS,
)
from eidos.core.index.graph.traversal_resolve import (
    _IAC_KIND_SQL as _IAC_KIND_SQL,
)
from eidos.core.index.graph.traversal_resolve import (
    _NON_PATH_SYMBOL_KINDS as _NON_PATH_SYMBOL_KINDS,
)
from eidos.core.index.graph.traversal_resolve import (
    _alternate_qualified_symbol as _alternate_qualified_symbol,
)
from eidos.core.index.graph.traversal_resolve import (
    _code_symbols_has_file_path as _code_symbols_has_file_path,
)
from eidos.core.index.graph.traversal_resolve import (
    _is_exact_or_php_suffix_symbol_match as _is_exact_or_php_suffix_symbol_match,
)
from eidos.core.index.graph.traversal_resolve import (
    _php_namespace_suffixes as _php_namespace_suffixes,
)
from eidos.core.index.graph.traversal_resolve import (
    _resolve_php_fqcn_query as _resolve_php_fqcn_query,
)
from eidos.core.index.graph.traversal_resolve import (
    execute_incoming_references as execute_incoming_references,
)
from eidos.core.index.graph.traversal_resolve import (
    resolve_blast_radius_targets as resolve_blast_radius_targets,
)
from eidos.core.index.graph.traversal_resolve import (
    resolve_symbol_or_path_in_db as resolve_symbol_or_path_in_db,
)
from eidos.core.workspace.config import load_repo_config_with_errors
from eidos.core.workspace.project import (
    _PLACEHOLDER_PATHS,
    _POLYGLOT_TEST_CODE_EXTS,
    discover_nested_subproject_prefixes,
    expand_brace_globs,
    extract_entity_paths,
    is_test_binding_path_allowed,
    match_path_pattern,
    normalize_rel_path,
    parse_test_binding,
)

_PUBLIC_SURFACE_HEADING_RE = re.compile(r"^##+\s+Public\s+Surface\b", re.MULTILINE | re.IGNORECASE)


def _pct(numerator: int, denominator: int) -> float:
    return round(100.0 * numerator / denominator, 1) if denominator > 0 else 100.0


def _gitignored_paths(repo_root: Path, rel_paths: list[str]) -> set[str]:
    """Return subset of ``rel_paths`` ignored by Git (``.gitignore`` / exclude rules)."""
    from eidos.core.workspace.project import find_git_root

    if not rel_paths or find_git_root(repo_root) is None:
        return set()
    import subprocess

    ignored: set[str] = set()
    try:
        res = subprocess.run(
            ["git", "check-ignore", "--stdin", "-z"],
            cwd=repo_root,
            input="\0".join(p.replace("\\", "/") for p in rel_paths),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if res.returncode in (0, 1) and res.stdout:
            for item in res.stdout.split("\0"):
                if item:
                    ignored.add(item.replace("\\", "/"))
    except OSError:
        pass
    return ignored


def compute_governance_health(
    conn: sqlite3.Connection,
    repo_root: Path,
    eidos_dir: Path,
    *,
    validation_report: Any = None,
    hotspots_limit: int = DEFAULT_HOTSPOTS_LIMIT,
) -> dict[str, Any]:
    """Compute a deterministic architecture governance health scorecard from the synced knowledge graph."""
    from eidos.core.workspace.project import is_generated_or_vendored

    root_res = repo_root.resolve()
    eidos_res = eidos_dir.resolve()
    repo_cfg, _ = load_repo_config_with_errors(eidos_dir=eidos_res, repo_root=root_res)
    nested_prefixes = discover_nested_subproject_prefixes(root_res, repo_config=repo_cfg)

    def _in_nested_subproject(rel_path: str) -> bool:
        return bool(
            rel_path
            and nested_prefixes
            and any(
                rel_path == (np := pref.rstrip("/")) or rel_path.startswith(f"{np}/")
                for pref in nested_prefixes
                if pref.rstrip("/")
            )
        )

    if validation_report is None:
        from eidos.core.spec.validator import SpecValidator

        validation_report = SpecValidator().validate_directory(eidos_res)

    # 1. Active entities by type
    ent_rows = conn.execute(
        "SELECT id, type, status, file_path, data_json FROM entities WHERE type != 'invariant';"
    ).fetchall()

    owned_patterns: list[str] = []
    comp_total = 0
    comp_documented = 0
    cnt_total = 0
    cnt_documented = 0
    contracts_total = 0
    contracts_verified = 0
    caps_total = 0
    caps_with_bound = 0
    cap_invs_total = 0
    cap_invs_bound = 0
    ratchet_entries = 0
    ratchet_max_imports = 0

    for r in ent_rows:
        etype = str(r["type"] or "")
        if not is_active_entity_status(r["status"]):
            continue
        data = parse_json_dict(r["data_json"])

        if etype in ("tech/container", "tech/component"):
            for raw_pat in extract_entity_paths(data):
                owned_patterns.extend(expand_brace_globs(raw_pat))
            is_component = etype == "tech/component"
            if is_component:
                comp_total += 1
            else:
                cnt_total += 1
            raw_fp = str(r["file_path"] or "").strip()
            spec_p = Path(raw_fp)
            if not spec_p.is_absolute():
                cand = root_res / spec_p
                spec_p = cand if cand.is_file() else (eidos_res / spec_p)
            if spec_p.is_file():
                doc, _, _ = get_cached_spec_document(spec_p)
                body_txt = (doc.body if doc is not None else "") or ""
                if _PUBLIC_SURFACE_HEADING_RE.search(body_txt):
                    if is_component:
                        comp_documented += 1
                    else:
                        cnt_documented += 1

        elif etype == "tech/contract":
            contracts_total += 1
            if extract_entity_paths({"specification_file": data.get("specification_file")}):
                contracts_verified += 1

        elif etype == "product/capability":
            caps_total += 1
            raw_tech = data.get("technical")
            tech = raw_tech if isinstance(raw_tech, dict) else {}
            raw_invs = tech.get("invariants")
            invs = raw_invs if isinstance(raw_invs, list) else []
            has_bound = False
            for inv in invs:
                if not isinstance(inv, dict):
                    continue
                cap_invs_total += 1
                tb = str(inv.get("test_binding") or "").strip()
                parsed_tb = (
                    parse_test_binding(tb, allow_bare_file=True)
                    if tb and tb.upper() not in _PLACEHOLDER_PATHS
                    else None
                )
                if parsed_tb is not None:
                    tb_ok, tb_abs = is_test_binding_path_allowed(
                        parsed_tb[0],
                        root_res,
                        eidos_dir=eidos_res,
                        repo_config=repo_cfg,
                    )
                    if tb_ok and tb_abs is not None:
                        tb_rel = tb_abs.relative_to(root_res).as_posix()
                        tb_in = normalize_rel_path(parsed_tb[0])
                        if not _in_nested_subproject(tb_rel) and not _in_nested_subproject(tb_in):
                            cap_invs_bound += 1
                            has_bound = True
            if has_bound:
                caps_with_bound += 1

        elif etype == "tech/architecture":
            raw_ib = data.get("import_boundaries")
            ib = raw_ib if isinstance(raw_ib, dict) else {}
            raw_ratchet = ib.get("ratchet_baseline")
            ratchet = raw_ratchet if isinstance(raw_ratchet, list) else []
            for entry in ratchet:
                if isinstance(entry, dict):
                    ratchet_entries += 1
                    with contextlib.suppress(TypeError, ValueError):
                        ratchet_max_imports += int(entry.get("max_imports") or 0)

    # 2. Source file ownership across indexed production code files (excluding gitignored & linguist-generated/vendored)
    code_rows = conn.execute(
        "SELECT rel_path FROM indexed_files WHERE doc_type = 'code/source' ORDER BY rel_path ASC;"
    ).fetchall()
    candidate_code_paths = [
        str(cr["rel_path"] or "").strip().replace("\\", "/")
        for cr in code_rows
        if str(cr["rel_path"] or "").strip()
        and Path(str(cr["rel_path"]).strip()).suffix.lower() in _POLYGLOT_TEST_CODE_EXTS
    ]
    excluded_code_paths = _gitignored_paths(root_res, candidate_code_paths) | is_generated_or_vendored(
        root_res, candidate_code_paths
    )
    total_code_files = 0
    owned_code_files = 0
    unowned_files: list[str] = []
    for rel_p in candidate_code_paths:
        if rel_p in excluded_code_paths:
            continue
        total_code_files += 1
        if any(match_path_pattern(rel_p, pat) > 0 for pat in owned_patterns):
            owned_code_files += 1
        else:
            unowned_files.append(rel_p)

    surface_total = comp_total + cnt_total
    surface_documented = comp_documented + cnt_documented
    surface_pct = _pct(comp_documented, comp_total) if comp_total > 0 else _pct(surface_documented, surface_total)

    schema_errs = getattr(validation_report, "schema_errors", None) or {}
    broken_refs = getattr(validation_report, "broken_references", None) or []
    warnings = getattr(validation_report, "warnings", None) or []
    error_count = sum(len(v) for v in schema_errs.values()) + len(broken_refs)

    # 3. Non-blocking team operational memory audit summary (strictly isolated from validation)
    from eidos.core.index.context.memories import resolve_memory_freshness_batch

    mem_rows = conn.execute(
        "SELECT id, status, file_path, data_json FROM entities WHERE type = 'agent/memory' ORDER BY id ASC;"
    ).fetchall()
    mem_total = len(mem_rows)
    mem_active_batch: list[tuple[str, dict[str, Any]]] = []
    mem_draft = 0
    mem_promoted = 0
    mem_archived = 0
    for mr in mem_rows:
        m_status = str(mr["status"] or "active").strip().lower()
        m_fp = str(mr["file_path"] or "").replace("\\", "/")
        is_arch = "/memory/archive/" in f"/{m_fp.lstrip('/')}"
        if m_status == "promoted":
            mem_promoted += 1
        elif m_status == "draft":
            mem_draft += 1
        elif m_status == "archived" or is_arch:
            mem_archived += 1
        else:
            mem_active_batch.append((str(mr["id"]), parse_json_dict(mr["data_json"])))

    mem_fresh = 0
    mem_stale = 0
    mem_expired = 0
    mem_unverifiable = 0
    if mem_active_batch:
        catalog_ids = {str(r[0]) for r in conn.execute("SELECT id FROM entities;").fetchall()}
        freshness_map = resolve_memory_freshness_batch(
            root_res,
            mem_active_batch,
            catalog_ids,
            conn=conn,
            eidos_dir=eidos_res,
            persist_cache=not is_conn_read_only(conn),
        )
        for mid, _ in mem_active_batch:
            verdict = freshness_map.get(mid, ("fresh", ""))[0]
            if verdict == "stale":
                mem_stale += 1
            elif verdict == "expired":
                mem_expired += 1
            elif verdict == "unverifiable":
                mem_unverifiable += 1
            else:
                mem_fresh += 1

    from eidos.core.index.sync.analysis_coverage import collect_analysis_coverage

    hotspots = compute_architectural_hotspots(conn, root_res, eidos_res, limit=hotspots_limit)
    shadow_boundary_violations = detect_shadow_boundary_violations(conn, repo_root=root_res)
    analysis_coverage = collect_analysis_coverage(
        root_res,
        conn=conn,
        eidos_dir=eidos_res,
        repo_config=repo_cfg,
    )

    return {
        "source_ownership": {
            "total_code_files": total_code_files,
            "owned_code_files": owned_code_files,
            "coverage_pct": _pct(owned_code_files, total_code_files),
            "unowned_files": unowned_files,
        },
        "public_surface": {
            "total_components": comp_total,
            "documented_components": comp_documented,
            "total_containers": cnt_total,
            "documented_containers": cnt_documented,
            "total_entities": surface_total,
            "documented_entities": surface_documented,
            "coverage_pct": surface_pct,
        },
        "contracts": {
            "total_active": contracts_total,
            "verified_with_spec_file": contracts_verified,
            "coverage_pct": _pct(contracts_verified, contracts_total),
        },
        "capabilities": {
            "total_active": caps_total,
            "with_bound_invariants": caps_with_bound,
            "total_invariants": cap_invs_total,
            "bound_invariants": cap_invs_bound,
            "coverage_pct": _pct(caps_with_bound, caps_total),
        },
        "validation": {
            "is_clean": bool(getattr(validation_report, "is_clean", False)),
            "error_count": error_count,
            "warning_count": len(warnings),
        },
        "ratchet_debt": {
            "entry_count": ratchet_entries,
            "total_max_imports": ratchet_max_imports,
        },
        "memory_audit": {
            "total": mem_total,
            "active": len(mem_active_batch),
            "draft": mem_draft,
            "promoted": mem_promoted,
            "archived": mem_archived,
            "fresh": mem_fresh,
            "stale": mem_stale,
            "expired": mem_expired,
            "unverifiable": mem_unverifiable,
        },
        "hotspots": hotspots,
        "shadow_boundary_violations": shadow_boundary_violations,
        "analysis_coverage": analysis_coverage,
    }
