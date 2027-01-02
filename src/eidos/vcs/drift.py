"""Drift detection, PR verification gate, and living spec reconciliation."""

from __future__ import annotations

import contextlib
import inspect
import logging
import os
import sqlite3
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from eidos.core.index.ast.iac import _EXCLUDED_CONFIG_FILENAMES
from eidos.core.index.context.memories import (
    _extract_target_lists,
    _normalize_target_path,
    resolve_memory_freshness_batch,
)
from eidos.core.index.graph.graph_index import get_architectural_index
from eidos.core.index.graph.storage import iter_sqlite_chunks
from eidos.core.index.sync.cochange import _bind_index_cochange_git_source
from eidos.core.index.sync.code_graph import resolve_unindexed_file_owners
from eidos.core.spec.parser import parse_spec_file
from eidos.core.spec.validator import ValidationReport
from eidos.core.workspace.config import (
    CONFIG_FILENAME,
    EidosConfig,
    load_repo_config_with_errors,
)
from eidos.core.workspace.project import (
    STANDARD_EXCLUDED_DIRS,
    WorkspaceContext,
    _has_symlink_loop,
    _safe_resolve_or_none,
    discover_container_package_paths,
    expand_brace_globs,
    find_git_root,
    find_symlink_ancestor,
    is_excluded_by_config,
    is_generated_or_vendored,
    match_path_pattern,
    normalize_rel_path,
)
from eidos.vcs.consumers import find_untouched_consumers
from eidos.vcs.cross_layer import find_cross_layer_review
from eidos.vcs.diff import (
    POLYGLOT_TEST_PATTERNS,
    ChangedFilesClassification,
    GitResolutionError,
    _discover_leaf_config_source_patterns,
    _get_file_versions,
    _get_files_versions_batch,
    _resolve_base_and_merge_base,
    batch_read_git_blobs,
    classify_changed_files,
    collect_polyglot_test_files,
    get_git_diff_files,
    map_code_to_components,
)
from eidos.vcs.diff import (
    _resolve_base_ref as _resolve_base_ref,
)
from eidos.vcs.diff import (
    _resolve_merge_base as _resolve_merge_base,
)
from eidos.vcs.drift_stages import (
    _ActiveDeltaTargetsStageResult,
    _classify_structural_and_design_code_files,
    _collect_active_delta_targets,
    _evaluate_spec_code_coverage,
    _InvariantTraceabilityStageResult,
    _run_invariant_traceability,
    _run_validation_applied_deltas_and_onboarding,
    _SpecCoverageStageResult,
)
from eidos.vcs.invariants import (
    InvariantTrace,
    detect_orphan_invariants,
    extract_invariants_and_verify,
    get_living_specs_catalog,
)
from eidos.vcs.report import build_drift_remediation, build_spec_coverage_warnings, generate_remediation_prompt
from eidos.vcs.security_impact import compute_security_impact
from eidos.vcs.snapshot import (
    DriftEvalContext,
    _load_head_commit_config,
    _materialize_head_snapshot,
    _remap_snapshot_str,
)
from eidos.vcs.snapshot import (
    _has_eidos_onboarding as _has_eidos_onboarding,
)
from eidos.vcs.structural import (
    SYSTEM_LEVEL_SPEC_PATHS,
    get_system_level_spec_paths,
)
from eidos.vcs.structural import (
    _path_in as _path_in,
)

_logger = logging.getLogger(__name__)

__all__ = [
    "POLYGLOT_TEST_PATTERNS",
    "SYSTEM_LEVEL_SPEC_PATHS",
    "ChangedFilesClassification",
    "DriftCheckResult",
    "DriftEvalContext",
    "GitResolutionError",
    "InvariantTrace",
    "batch_read_git_blobs",
    "build_drift_remediation",
    "classify_changed_files",
    "collect_polyglot_test_files",
    "compute_security_impact",
    "detect_drift",
    "detect_orphan_invariants",
    "extract_invariants_and_verify",
    "find_affected_memories",
    "find_cross_layer_review",
    "find_untouched_consumers",
    "generate_remediation_prompt",
    "get_git_diff_files",
    "get_living_specs_catalog",
    "get_system_level_spec_paths",
    "is_generated_or_vendored",
    "map_code_to_components",
]


@dataclass
class DriftCheckResult:
    """Consolidated outcome of the Eidos drift detection analysis."""

    is_clean: bool
    drift_detected: bool
    workflow_mode: str  # 'planned' (with SpecDelta) or 'direct' (without SpecDelta)
    classification: ChangedFilesClassification
    validation_report: ValidationReport
    touched_components: list[str] = field(default_factory=list)
    invariants: list[InvariantTrace] = field(default_factory=list)
    orphan_invariants: list[tuple[str, str]] = field(default_factory=list)
    structural_code_files: list[str] = field(default_factory=list)
    body_only_code_files: list[str] = field(default_factory=list)
    uncovered_design_files: list[str] = field(default_factory=list)
    unmapped_code_files: list[str] = field(default_factory=list)
    trivially_covered_files: list[dict[str, Any]] = field(default_factory=list)
    boundary_violations: list[dict[str, Any]] = field(default_factory=list)
    ratchet_shrink_candidates: list[dict[str, Any]] = field(default_factory=list)
    ready_to_apply_deltas: list[dict[str, Any]] = field(default_factory=list)
    untouched_consumers: list[dict[str, Any]] = field(default_factory=list)
    cross_layer_review: list[dict[str, Any]] = field(default_factory=list)
    affected_memories: list[dict[str, Any]] = field(default_factory=list)
    affected_tests: list[dict[str, Any]] = field(default_factory=list)
    unanalyzed_owned_files: list[dict[str, Any]] = field(default_factory=list)
    analysis_coverage: dict[str, Any] = field(default_factory=dict)
    security_impact: dict[str, Any] | None = None
    boundaries_only: bool = False
    remediation_suggestions: list[str] = field(default_factory=list)
    eval_config: EidosConfig | None = None
    eval_config_errors: list[str] = field(default_factory=list)

    @property
    def validation_passed(self) -> bool:
        """Whether living specification schema and reference validation passed."""
        return bool(self.validation_report.is_clean)

    @property
    def validation_errors(self) -> list[str]:
        """Flattened list of schema validation errors and broken reference messages."""
        errs: list[str] = []
        for path, messages in self.validation_report.schema_errors.items():
            for msg in messages:
                errs.append(f"{path}: {msg}")
        for ref in self.validation_report.broken_references:
            errs.append(f"Broken reference: {ref}")
        return errs

    @property
    def validation_warnings(self) -> list[str]:
        """Non-blocking advisory validation warnings from SpecValidator."""
        return list(self.validation_report.warnings)

    @property
    def uncovered_invariants(self) -> list[InvariantTrace]:
        """Invariants lacking a verified static test binding."""
        return [inv for inv in self.invariants if not inv.has_test_coverage]

    @property
    def code_files(self) -> list[str]:
        """Modified source code files in the evaluated diff."""
        return self.classification.code_files


_AFFECTED_MEMORY_FRESHNESS_ORDER: dict[str, int] = {
    "expired": 0,
    "stale": 1,
    "unverifiable": 2,
    "fresh": 3,
}


def find_affected_memories(
    *,
    eval_root: Path,
    eval_eidos: Path,
    changed_non_memory_paths: list[str],
    touched_components: list[str],
    idx: Any = None,
    catalog_ids: set[str] | None = None,
    git_repo_root: Path | None = None,
    head_ref: str = "HEAD",
    eval_config: EidosConfig | None = None,
    snap_root: Path | None = None,
) -> list[dict[str, Any]]:
    """Deterministically discover active non-archived ``agent/memory`` entries affected by diff paths or touched components.

    Strictly non-blocking advisory signal: never affects ``is_clean``, ``drift_detected``,
    or ``--fail-on-warnings``, and stays isolated to ``eval_root`` / ``eval_eidos`` on commit-range runs.
    """
    mem_dir = eval_eidos / "memory"
    if not mem_dir.is_dir() or mem_dir.is_symlink():
        return []

    norm_changed = list(
        dict.fromkeys(_normalize_target_path(p) for p in changed_non_memory_paths if isinstance(p, str) and p.strip())
    )
    norm_changed = [p for p in norm_changed if p]
    touched_set = {str(c).strip().upper() for c in touched_components if c and str(c).strip()}
    if not norm_changed and not touched_set:
        return []

    conn = None
    eff_catalog_ids = set(catalog_ids) if catalog_ids is not None else set()
    if idx is not None:
        try:
            conn = idx._get_connection()
            eff_catalog_ids.update(str(r[0]) for r in conn.execute("SELECT id FROM entities;").fetchall())
            if touched_set:
                for batch in iter_sqlite_chunks(sorted(touched_set)):
                    ph = ",".join("?" for _ in batch)
                    for row in conn.execute(
                        f"SELECT json_extract(data_json, '$.container') AS parent_cnt FROM entities WHERE UPPER(id) IN ({ph});",
                        tuple(batch),
                    ).fetchall():
                        parent_cnt = str(row["parent_cnt"] or "").strip().upper()
                        if parent_cnt:
                            touched_set.add(parent_cnt)
            spec_changed = [p for p in norm_changed if p.lower().endswith(".md")]
            if spec_changed:
                for batch in iter_sqlite_chunks(spec_changed):
                    ph = ",".join("?" for _ in batch)
                    for row in conn.execute(
                        f"SELECT id FROM entities WHERE replace(file_path, '\\', '/') IN ({ph}) AND type NOT IN ('agent/memory', 'delta/mutation', 'invariant');",
                        tuple(batch),
                    ).fetchall():
                        sid = str(row["id"] or "").strip().upper()
                        if sid:
                            touched_set.add(sid)
        except (sqlite3.Error, OSError) as exc:
            _logger.debug("Skipping index-backed entity expansion in memory drift matching: %s", exc)

    mem_root = mem_dir.resolve()
    eval_root_res = eval_root.resolve()
    matched: list[tuple[str, str, dict[str, Any], list[str], list[str]]] = []

    for p in sorted(mem_dir.glob("*.md")):
        if p.is_symlink() or not p.is_file():
            continue
        if p.name.startswith("_") or p.name.lower() == "readme.md":
            continue
        p_res = p.resolve()
        if not p_res.is_relative_to(mem_root):
            continue
        try:
            doc = parse_spec_file(p)
        except OSError:
            continue
        if doc.doc_type != "agent/memory":
            continue
        fm = doc.frontmatter or {}
        if str(fm.get("status") or "active").strip().lower() != "active":
            continue

        t_entities, t_paths = _extract_target_lists(fm)
        if not t_entities and not t_paths:
            continue

        hit_entities = sorted(dict.fromkeys(e.upper() for e in t_entities if e.upper() in touched_set))
        hit_paths: list[str] = []
        if norm_changed and t_paths:
            for cf in norm_changed:
                for raw_pat in t_paths:
                    norm_pat = _normalize_target_path(raw_pat)
                    if not norm_pat:
                        continue
                    if any(match_path_pattern(cf, var) > 0 for var in expand_brace_globs(norm_pat)):
                        if cf not in hit_paths:
                            hit_paths.append(cf)
                        break

        if not hit_entities and not hit_paths:
            continue

        mem_id = str(doc.doc_id or fm.get("id") or p.stem)
        try:
            rel_path = p_res.relative_to(eval_root_res).as_posix()
        except ValueError:
            rel_path = _remap_snapshot_str(p.as_posix(), snap_root)
        matched.append((mem_id, rel_path, fm, hit_entities, sorted(hit_paths)))

    if not matched:
        return []

    freshness_map = resolve_memory_freshness_batch(
        eval_root_res,
        [(mid, fm) for mid, _rp, fm, _he, _hp in matched],
        eff_catalog_ids,
        conn=conn,
        db_path=None if snap_root is not None else getattr(idx, "db_path", None),
        commit_drift_threshold=(eval_config.memory.commit_drift_threshold if eval_config is not None else None),
        eidos_dir=eval_eidos,
        git_repo_root=git_repo_root,
        head_ref=head_ref,
    )

    items: list[dict[str, Any]] = []
    for mem_id, rel_path, fm, hit_entities, hit_paths in matched:
        fresh, reason = freshness_map.get(mem_id, ("fresh", ""))
        items.append(
            {
                "id": mem_id,
                "title": str(fm.get("title") or mem_id),
                "category": str(fm.get("category") or "feedback"),
                "summary": str(fm.get("summary") or fm.get("title") or mem_id).strip(),
                "freshness": fresh,
                "freshness_reason": _remap_snapshot_str(reason, snap_root),
                "relative_path": rel_path,
                "matched_entities": hit_entities,
                "matched_paths": hit_paths,
            }
        )

    items.sort(key=lambda item: (_AFFECTED_MEMORY_FRESHNESS_ORDER.get(str(item["freshness"]), 9), str(item["id"])))
    return items


def _collect_unresolved_js_ts_import_warnings(ctx: DriftEvalContext) -> list[str]:
    """Collect advisory warnings when JS/TS alias or local imports failed to resolve."""
    try:
        from eidos.core.index.sync.polyglot_imports import collect_unresolved_js_ts_imports
    except ImportError:
        return []
    conn = ctx.idx._get_connection() if ctx.idx is not None else None
    summary = collect_unresolved_js_ts_imports(
        ctx.eval_root,
        conn=conn,
        eidos_dir=ctx.eval_eidos,
        repo_config=ctx.eval_config,
    )
    warn = summary.format_warning()
    return [ctx.remap_path(warn)] if warn else []


_UNANALYZED_IGNORED_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".avif",
        ".ico",
        ".bmp",
        ".svg",
        ".woff",
        ".woff2",
        ".ttf",
        ".eot",
        ".otf",
        ".mp4",
        ".webm",
        ".mp3",
        ".wav",
        ".ogg",
        ".pdf",
    }
)
_UNANALYZED_IGNORED_FILENAMES: frozenset[str] = frozenset(
    {
        ".gitkeep",
        ".ds_store",
        ".gitignore",
        ".gitattributes",
        ".editorconfig",
        ".env.example",
        "bun.lock",
        "bun.lockb",
    }
)


def _find_unanalyzed_owned_files(
    ctx: DriftEvalContext,
    classification: ChangedFilesClassification,
) -> list[dict[str, Any]]:
    """Find changed non-AST files in ``other_files`` that fall inside an active container/component ``source_path``."""
    if ctx.eidos_symlink_or_escape or ctx.idx is None or not classification.other_files:
        return []

    eidos_parts = [seg.lower() for seg in Path(ctx.eidos_rel_prefix).parts if seg not in ("", ".")]
    ws_exclude = ctx.eval_config.workspace.exclude if ctx.eval_config is not None else ()
    ignore_paths = ctx.eval_config.drift.ignore_paths if ctx.eval_config is not None else ()
    eval_root_res = ctx.eval_root.resolve()
    repo_root_res = ctx.repo_root.resolve()

    candidates: list[str] = []
    seen_norm: set[str] = set()
    for raw_path in classification.other_files:
        raw_str = str(raw_path or "").replace("\\", "/").strip()
        if not raw_str:
            continue
        p_raw = Path(raw_str)
        if p_raw.is_absolute():
            rel_str = ""
            with contextlib.suppress(OSError, ValueError):
                res_p = p_raw.resolve()
                if res_p.is_relative_to(eval_root_res):
                    rel_str = res_p.relative_to(eval_root_res).as_posix()
                elif res_p.is_relative_to(repo_root_res):
                    rel_str = res_p.relative_to(repo_root_res).as_posix()
            norm_path = normalize_rel_path(rel_str or raw_str)
        else:
            norm_path = normalize_rel_path(raw_str)
        if not norm_path or norm_path in seen_norm:
            continue
        p = Path(norm_path)
        parts_low = [seg.lower() for seg in p.parts]
        if not parts_low:
            continue
        if eidos_parts and len(parts_low) >= len(eidos_parts) and parts_low[: len(eidos_parts)] == eidos_parts:
            continue
        name_low = p.name.lower()
        if (
            name_low in _UNANALYZED_IGNORED_FILENAMES
            or name_low in _EXCLUDED_CONFIG_FILENAMES
            or p.suffix.lower() in _UNANALYZED_IGNORED_EXTENSIONS
        ):
            continue
        if any(seg in STANDARD_EXCLUDED_DIRS for seg in parts_low[:-1]):
            continue
        if ws_exclude and is_excluded_by_config(norm_path, ws_exclude):
            continue
        if ignore_paths and is_excluded_by_config(norm_path, ignore_paths):
            continue
        seen_norm.add(norm_path)
        candidates.append(norm_path)

    if not candidates:
        return []

    if ctx.snap_git_root is not None or ctx.snap_source_ref is not None:
        vendored = is_generated_or_vendored(
            ctx.eval_root,
            candidates,
            git_repo_root=ctx.snap_git_root,
            source_ref=ctx.snap_source_ref,
        )
    else:
        vendored = is_generated_or_vendored(ctx.eval_root, candidates)

    components = ctx.idx.get_components()
    if not components:
        return []
    comp_by_id = {str(c.get("id") or ""): c for c in components if c.get("id")}

    results: list[dict[str, Any]] = []
    for norm_path in candidates:
        if norm_path in vendored:
            continue
        owner_ids = resolve_unindexed_file_owners(norm_path, components)
        if not owner_ids:
            continue
        owner_id = owner_ids[0]
        owner_doc = comp_by_id.get(owner_id, {})
        owner_name = str(owner_doc.get("title") or owner_id)
        p = Path(norm_path)
        ext = p.suffix.lower()
        ext_label = ext if ext else p.name
        results.append(
            {
                "path": norm_path,
                "extension": ext,
                "owner_id": owner_id,
                "owner_name": owner_name,
                "reason": (
                    f"File type '{ext_label}' is not AST-analyzed by Eidos; "
                    f"verify owning spec {owner_id} manually if behavior or schema changed."
                ),
            }
        )

    results.sort(key=lambda item: (str(item["path"]), str(item["owner_id"])))
    return results


def _build_drift_eval_context(
    repo_root: Path,
    base_ref: str | None,
    head_ref: str,
    eidos_dir: Path | None,
    uncommitted: bool,
    strict: bool | None,
    *,
    repo_config: EidosConfig | None,
    workspace: WorkspaceContext | None,
) -> tuple[DriftEvalContext, tempfile.TemporaryDirectory[str] | None]:
    """Resolve roots, materialize an isolated HEAD snapshot when comparing commit ranges, and build DriftEvalContext."""
    if workspace is not None:
        root = workspace.resolved_repo_root
        raw_root = workspace.raw_repo_root
        raw_eidos = workspace.raw_eidos_dir
        target_eidos = workspace.resolved_eidos_dir
        eidos_rel_prefix = workspace.eidos_rel_prefix
        git_root: Path | None = workspace.git_root
        if base_ref is None and workspace.base_ref is not None:
            base_ref = workspace.base_ref
        if head_ref == "HEAD" and workspace.head_ref:
            head_ref = workspace.head_ref
    else:
        root = repo_root.resolve()
        raw_root = repo_root if repo_root.is_absolute() else (Path.cwd() / repo_root)
        if eidos_dir is None:
            raw_eidos = raw_root / "eidos"
        elif not eidos_dir.is_absolute():
            raw_eidos = raw_root / eidos_dir
        else:
            raw_eidos = eidos_dir
        target_eidos = _safe_resolve_or_none(raw_eidos) or raw_eidos

        eidos_rel_prefix = ""
        norm_raw_root = Path(os.path.normpath(str(raw_root)))
        norm_raw_eidos = Path(os.path.normpath(str(raw_eidos)))
        for cand_eidos, cand_root in ((raw_eidos, raw_root), (norm_raw_eidos, norm_raw_root), (raw_eidos, root)):
            try:
                rel_cand = cand_eidos.relative_to(cand_root)
                if rel_cand.parts and ".." not in rel_cand.parts:
                    eidos_rel_prefix = str(rel_cand).replace("\\", "/").strip("/")
                    break
            except ValueError:
                continue
        if not eidos_rel_prefix:
            try:
                eidos_rel_prefix = str(target_eidos.relative_to(root)).replace("\\", "/").strip("/") or "eidos"
            except ValueError:
                eidos_rel_prefix = target_eidos.name or "eidos"
        git_root = find_git_root(root)

    norm_raw_root_chk = Path(os.path.normpath(str(raw_root if raw_root.is_absolute() else (Path.cwd() / raw_root))))
    norm_raw_eidos_chk = Path(os.path.normpath(str(raw_eidos if raw_eidos.is_absolute() else (Path.cwd() / raw_eidos))))
    raw_eidos_in_repo = workspace is not None and not workspace.is_symlink_or_escape
    if not raw_eidos_in_repo:
        for cand_eidos, cand_root in (
            (raw_eidos, raw_root),
            (norm_raw_eidos_chk, norm_raw_root_chk),
            (raw_eidos, root),
            (norm_raw_eidos_chk, root),
        ):
            try:
                rel_cand = cand_eidos.relative_to(cand_root)
                if ".." not in rel_cand.parts:
                    raw_eidos_in_repo = True
                    break
            except ValueError:
                continue
    if not raw_eidos_in_repo:
        raw_is_sym = False
        with contextlib.suppress(OSError):
            raw_is_sym = raw_eidos.is_symlink() or norm_raw_eidos_chk.is_symlink()
        if (
            not raw_is_sym
            and not _has_symlink_loop(raw_eidos)
            and find_symlink_ancestor(raw_eidos / CONFIG_FILENAME, repo_root=raw_root) is None
            and target_eidos.is_relative_to(root)
        ):
            raw_eidos_in_repo = True
    raw_eidos_outside_repo = not raw_eidos_in_repo
    system_spec_paths = get_system_level_spec_paths(eidos_rel_prefix)

    if repo_config is not None:
        pre_config = repo_config
    elif raw_eidos_outside_repo:
        pre_config = EidosConfig()
    elif workspace is not None and (uncommitted or git_root is None):
        pre_config = workspace.repo_config
    elif uncommitted or git_root is None:
        pre_config, _ = load_repo_config_with_errors(eidos_dir=raw_eidos, repo_root=raw_root)
    else:
        pre_config = _load_head_commit_config(git_root, root, eidos_rel_prefix, head_ref)

    resolved_base_ref: str | None = None
    resolved_mb: str | None = None
    effective_uncommitted = uncommitted
    if not uncommitted:
        resolved_base_ref, resolved_mb, fell_back = _resolve_base_and_merge_base(
            root,
            base_ref,
            head_ref,
            repo_config=pre_config,
            eidos_dir=target_eidos,
        )
        if fell_back:
            effective_uncommitted = True

    snap_tmpdir: tempfile.TemporaryDirectory[str] | None = None
    snap_root: Path | None = None
    git_sub_prefix = ""
    eval_root = root
    eval_eidos = target_eidos
    eval_config_root = raw_root
    eval_config_eidos = raw_eidos
    if not effective_uncommitted and git_root is not None and not raw_eidos_outside_repo:
        if root != git_root and root.is_relative_to(git_root):
            git_sub_prefix = str(root.relative_to(git_root)).replace("\\", "/").strip("/")
        snap_tmpdir = _materialize_head_snapshot(
            git_root=git_root,
            repo_root=root,
            target_eidos=target_eidos,
            eidos_rel_prefix=eidos_rel_prefix,
            head_ref=head_ref,
            fail_loudly=True,
        )
        if snap_tmpdir is not None:
            snap_root = Path(snap_tmpdir.name).resolve()
            eval_root = snap_root
            eval_config_root = snap_root
            eval_config_eidos = snap_root / eidos_rel_prefix
            eval_eidos = _safe_resolve_or_none(eval_config_eidos) or eval_config_eidos

    eval_config_errors: list[str] = []
    if repo_config is not None:
        eval_config = repo_config
    elif workspace is not None and snap_root is None:
        eval_config = workspace.repo_config
        eval_config_errors = list(workspace.config_errors)
    else:
        eval_config, eval_config_errors = load_repo_config_with_errors(
            eidos_dir=eval_config_eidos,
            repo_root=eval_config_root,
        )

    eidos_symlink_or_escape = False
    eidos_dir_error = ""
    if workspace is not None and snap_root is None and workspace.is_symlink_or_escape:
        eidos_symlink_or_escape = True
        eidos_dir_error = workspace.containment_error or (
            f"Specifications directory '{eval_config_eidos}' traverses a symbolic link or escapes repository root."
        )
    elif raw_eidos_outside_repo:
        eidos_symlink_or_escape = True
        eidos_dir_error = (
            f"Specifications directory '{eval_config_eidos}' resolves outside repository root '{root}'; "
            "specifications must reside in a real directory inside the repository."
        )
    else:
        norm_eval_config_eidos = Path(
            os.path.normpath(
                str(eval_config_eidos if eval_config_eidos.is_absolute() else (Path.cwd() / eval_config_eidos))
            )
        )
        is_eidos_sym = False
        with contextlib.suppress(OSError):
            is_eidos_sym = eval_config_eidos.is_symlink() or norm_eval_config_eidos.is_symlink()
        sym_parent = find_symlink_ancestor(eval_config_eidos / CONFIG_FILENAME, repo_root=eval_config_root)
        if is_eidos_sym:
            eidos_symlink_or_escape = True
            eidos_dir_error = (
                f"Specifications directory '{eval_config_eidos}' is a symbolic link; "
                "specifications must reside in a real directory inside the repository."
            )
        elif sym_parent is not None:
            eidos_symlink_or_escape = True
            eidos_dir_error = (
                f"Parent directory '{sym_parent}' of '{eval_config_eidos}' is a symbolic link; "
                "specifications must reside in a real directory inside the repository."
            )
        elif _has_symlink_loop(eval_config_eidos):
            eidos_symlink_or_escape = True
            eidos_dir_error = f"Specifications directory '{eval_config_eidos}' traverses a symbolic link loop."
        else:
            eval_root_res = _safe_resolve_or_none(eval_config_root)
            eval_eidos_res = _safe_resolve_or_none(eval_config_eidos)
            if eval_root_res is not None and (
                eval_eidos_res is None or not eval_eidos_res.is_relative_to(eval_root_res)
            ):
                eidos_symlink_or_escape = True
                eidos_dir_error = (
                    f"Specifications directory '{eval_config_eidos}' resolves outside repository root '{eval_root_res}'; "
                    "specifications must reside in a real directory inside the repository."
                )

    if eidos_symlink_or_escape:
        if not any(
            ("symbolic link" in err.lower() or "outside repository root" in err.lower()) for err in eval_config_errors
        ):
            eval_config_errors.append(eidos_dir_error)
        if eval_config.drift.warn_only:
            eval_config = replace(eval_config, drift=replace(eval_config.drift, warn_only=False))

    effective_strict = strict if strict is not None else eval_config.drift.strict
    ctx = DriftEvalContext(
        repo_root=root,
        raw_repo_root=raw_root,
        eidos_dir=target_eidos,
        raw_eidos_dir=raw_eidos,
        eval_root=eval_root,
        eval_eidos=eval_eidos,
        eval_config_root=eval_config_root,
        eval_config_eidos=eval_config_eidos,
        snap_root=snap_root,
        git_root=git_root,
        git_sub_prefix=git_sub_prefix,
        eidos_rel_prefix=eidos_rel_prefix,
        system_spec_paths=system_spec_paths,
        base_ref=base_ref,
        resolved_base_ref=resolved_base_ref,
        resolved_merge_base=resolved_mb,
        head_ref=head_ref,
        effective_uncommitted=effective_uncommitted,
        effective_strict=effective_strict,
        eval_config=eval_config,
        eval_config_errors=tuple(eval_config_errors),
        repo_config_override=repo_config,
        workspace=workspace,
        eidos_symlink_or_escape=eidos_symlink_or_escape,
        eidos_dir_error=eidos_dir_error,
    )
    return ctx, snap_tmpdir


def _classify_drift_changes(base_ctx: DriftEvalContext, changed_files: list[str]) -> ChangedFilesClassification:
    """Classify changed files using snapshot-isolated container package paths and leaf YAML source patterns."""
    eval_eidos_ok = base_ctx.eval_eidos.exists() and not base_ctx.eidos_symlink_or_escape
    head_pkg_paths = discover_container_package_paths(base_ctx.eval_eidos) if eval_eidos_ok else None
    head_owned_yaml_patterns = (
        _discover_leaf_config_source_patterns(base_ctx.eval_eidos, repo_root=base_ctx.eval_root)
        if eval_eidos_ok
        else ()
    )
    cls_kwargs: dict[str, Any] = {
        "repo_root": base_ctx.eval_root,
        "eidos_dir": base_ctx.eval_eidos,
        "package_paths": head_pkg_paths,
        "repo_config": base_ctx.eval_config,
        "git_repo_root": base_ctx.snap_git_root,
        "source_ref": base_ctx.snap_source_ref,
    }
    if "owned_yaml_patterns" in inspect.signature(classify_changed_files).parameters:
        cls_kwargs["owned_yaml_patterns"] = head_owned_yaml_patterns
    return classify_changed_files(changed_files, **cls_kwargs)


def _resolve_spec_coverage_verdict(
    *,
    ctx: DriftEvalContext,
    classification: ChangedFilesClassification,
    code_stage: Any,
    coverage_stage: _SpecCoverageStageResult,
    validation_report: ValidationReport,
    has_pre_apply_deltas: bool,
    spec_coverage_sev: str,
) -> tuple[bool, bool, bool, bool, list[dict[str, Any]]]:
    """Resolve blocking spec-coverage booleans and route advisory warnings when ``spec_coverage == 'warn'``."""
    code_changed = len(code_stage.structural_code_files) > 0
    specs_changed = len(classification.spec_files) > 0
    strict_body_changed = (
        ctx.effective_strict and bool(code_stage.body_only_code_files) and not classification.test_files
    )
    raw_base_direct = ((code_changed or strict_body_changed) and not specs_changed and not has_pre_apply_deltas) or (
        not has_pre_apply_deltas and bool(coverage_stage.uncovered_direct_components)
    )
    raw_uncovered_delta = bool(coverage_stage.uncovered_components)
    raw_unmapped = coverage_stage.unmapped_drift
    raw_design = coverage_stage.design_drift

    if spec_coverage_sev == "error":
        return raw_base_direct, raw_uncovered_delta, raw_unmapped, raw_design, coverage_stage.trivial_records

    if spec_coverage_sev == "warn" and (
        raw_base_direct or raw_unmapped or raw_design or raw_uncovered_delta or coverage_stage.trivial_records
    ):
        for sc_warn in build_spec_coverage_warnings(
            base_direct_drift=raw_base_direct,
            unmapped_drift=raw_unmapped,
            design_drift=raw_design,
            uncovered_delta_drift=raw_uncovered_delta,
            classification=classification,
            structural_code_files=code_stage.structural_code_files,
            body_only_code_files=code_stage.body_only_code_files,
            strict=ctx.effective_strict,
            comp_mappings=code_stage.comp_mappings or code_stage.body_comp_mappings,
            uncovered_direct_components=coverage_stage.uncovered_direct_components,
            uncovered_components=coverage_stage.uncovered_components,
            uncovered_unmapped_code=coverage_stage.uncovered_unmapped_code,
            uncovered_design=coverage_stage.uncovered_design,
            trivial_records=coverage_stage.trivial_records,
            eidos_rel_prefix=ctx.eidos_rel_prefix,
        ):
            if sc_warn not in validation_report.warnings:
                validation_report.warnings.append(sc_warn)
    return False, False, False, False, []


def _collect_drift_analysis_coverage(ctx: DriftEvalContext) -> dict[str, Any]:
    """Collect strictly non-blocking unified ``analysis_coverage`` telemetry for ``ctx``."""
    from eidos.core.index.sync.analysis_coverage import collect_analysis_coverage, empty_analysis_coverage

    if ctx.eidos_symlink_or_escape or ctx.idx is None:
        return empty_analysis_coverage()
    return collect_analysis_coverage(
        ctx.eval_root,
        conn=ctx.idx._get_connection(),
        eidos_dir=ctx.eval_eidos,
        repo_config=ctx.eval_config,
        git_repo_root=ctx.snap_git_root,
        source_ref=ctx.snap_source_ref,
    )


@dataclass(frozen=True)
class _DriftAdvisories:
    """Strictly non-blocking advisory signals attached to a drift evaluation."""

    untouched_consumers: list[dict[str, Any]]
    cross_layer_review: list[dict[str, Any]]
    affected_memories: list[dict[str, Any]]
    affected_tests: list[dict[str, Any]]
    unanalyzed_owned_files: list[dict[str, Any]]
    security_impact: dict[str, Any] | None


def _collect_drift_advisories(
    ctx: DriftEvalContext,
    classification: ChangedFilesClassification,
    code_stage: Any,
    validation_report: ValidationReport,
    changed_files: list[str],
) -> _DriftAdvisories:
    """Collect strictly non-blocking advisory drift signals."""
    untouched_consumers = find_untouched_consumers(
        idx=ctx.idx,
        code_files=classification.code_files,
        versions=code_stage.versions,
        smap=code_stage.smap,
        symbol_diffs=code_stage.symbol_diffs,
        all_changed_files=changed_files,
        git_repo_root=ctx.snap_git_root,
        source_ref=ctx.snap_source_ref,
    )
    cross_layer_review = (
        []
        if ctx.eidos_symlink_or_escape
        else find_cross_layer_review(
            idx=ctx.idx,
            spec_files=classification.spec_files,
            fetch_versions=ctx.fetch_versions,
            all_changed_files=changed_files,
            remap_path=ctx.remap_path,
        )
    )
    mem_dir_prefix_low = f"{ctx.eidos_rel_prefix.lower().strip('/')}/memory/"
    non_memory_changed_paths = [
        p
        for p in (
            *classification.code_files,
            *classification.test_files,
            *classification.spec_files,
            *classification.doc_files,
            *classification.other_files,
        )
        if not (
            normalize_rel_path(str(p)).lower().startswith(mem_dir_prefix_low)
            or normalize_rel_path(str(p)).lower() == mem_dir_prefix_low.rstrip("/")
        )
    ]
    doc_catalog_ids = {str(d.doc_id) for d in validation_report.documents if d.doc_id}
    affected_memories = (
        []
        if ctx.eidos_symlink_or_escape
        else find_affected_memories(
            eval_root=ctx.eval_root,
            eval_eidos=ctx.eval_eidos,
            changed_non_memory_paths=non_memory_changed_paths,
            touched_components=code_stage.touched_components,
            idx=ctx.idx,
            catalog_ids=doc_catalog_ids or None,
            git_repo_root=ctx.repo_root,
            head_ref=ctx.head_ref,
            eval_config=ctx.eval_config,
            snap_root=ctx.snap_root,
        )
    )
    affected_tests = (
        ctx.idx.get_affected_tests(
            changed_files,
            include_cochange=bool(ctx.eval_config.context.cochange.enabled) if ctx.eval_config is not None else True,
            repo_config=ctx.eval_config,
        )
        if ctx.idx is not None and changed_files
        else []
    )
    unanalyzed_owned_files = _find_unanalyzed_owned_files(ctx, classification)
    security_impact = (
        None
        if ctx.eidos_symlink_or_escape
        else compute_security_impact(
            idx=ctx.idx,
            eval_eidos=ctx.eval_eidos,
            eidos_rel_prefix=ctx.eidos_rel_prefix,
            touched_components=code_stage.touched_components,
            changed_spec_files=classification.spec_files,
            all_changed_files=changed_files,
            unanalyzed_owned_files=unanalyzed_owned_files,
            remap_path=ctx.remap_path,
        )
    )
    return _DriftAdvisories(
        untouched_consumers=untouched_consumers,
        cross_layer_review=cross_layer_review,
        affected_memories=affected_memories,
        affected_tests=affected_tests,
        unanalyzed_owned_files=unanalyzed_owned_files,
        security_impact=security_impact,
    )


def detect_drift(
    repo_root: Path,
    base_ref: str | None = None,
    head_ref: str = "HEAD",
    eidos_dir: Path | None = None,
    uncommitted: bool = False,
    strict: bool | None = None,
    *,
    boundaries_only: bool = False,
    repo_config: EidosConfig | None = None,
    workspace: WorkspaceContext | None = None,
) -> DriftCheckResult:
    """Run drift detection: evaluate spec-code synchronization, schema validation, and invariant check."""
    import eidos.core.index.graph.graph_index as gi

    base_ctx, snap_tmpdir = _build_drift_eval_context(
        repo_root,
        base_ref,
        head_ref,
        eidos_dir,
        uncommitted,
        strict,
        repo_config=repo_config,
        workspace=workspace,
    )

    try:
        diff_sig_params = inspect.signature(get_git_diff_files).parameters
        if "repo_config" in diff_sig_params and "eidos_dir" in diff_sig_params:
            diff_kwargs: dict[str, Any] = {
                "base_ref": base_ctx.resolved_base_ref,
                "head_ref": base_ctx.head_ref,
                "uncommitted": base_ctx.effective_uncommitted,
                "merge_base": base_ctx.resolved_merge_base,
                "repo_config": base_ctx.eval_config,
                "eidos_dir": base_ctx.eval_eidos,
            }
            if "snapshot_root" in diff_sig_params:
                diff_kwargs["snapshot_root"] = base_ctx.eval_root
            changed_files = get_git_diff_files(base_ctx.repo_root, **diff_kwargs)
        else:
            changed_files = get_git_diff_files(
                base_ctx.repo_root,
                base_ref=base_ctx.resolved_base_ref,
                head_ref=base_ctx.head_ref,
                uncommitted=base_ctx.effective_uncommitted,
                merge_base=base_ctx.resolved_merge_base,
            )

        classification = _classify_drift_changes(base_ctx, changed_files)

        prefetched_versions: dict[str, tuple[str | None, str | None]] = {}
        pref_low = base_ctx.eidos_rel_prefix.lower().strip("/")
        deltas_prefix_low = f"{pref_low}/deltas/" if pref_low else "deltas/"
        migrated_legacy_deltas = [
            p
            for p in classification.other_files
            if p.replace("\\", "/").lower().startswith(deltas_prefix_low) and p.lower().endswith(".adoc")
        ]
        batch_candidates = list(
            dict.fromkeys(
                [
                    *classification.code_files,
                    *classification.spec_files,
                    *classification.delta_files,
                    *classification.onboarding_files,
                    *migrated_legacy_deltas,
                ]
            )
        )
        if batch_candidates:
            prefetched_versions = _get_files_versions_batch(
                base_ctx.repo_root,
                batch_candidates,
                base_ref=base_ctx.resolved_base_ref,
                head_ref=base_ctx.head_ref,
                uncommitted=base_ctx.effective_uncommitted,
                merge_base=base_ctx.resolved_merge_base,
            )

        def _fetch_versions(rel_p: str) -> tuple[str | None, str | None]:
            if rel_p in prefetched_versions:
                return prefetched_versions[rel_p]
            norm_rel_p = rel_p.replace("\\", "/")
            if norm_rel_p in prefetched_versions:
                return prefetched_versions[norm_rel_p]
            res_ver = _get_file_versions(
                base_ctx.repo_root,
                rel_p,
                base_ref=base_ctx.resolved_base_ref,
                head_ref=base_ctx.head_ref,
                uncommitted=base_ctx.effective_uncommitted,
                merge_base=base_ctx.resolved_merge_base,
            )
            prefetched_versions[rel_p] = res_ver
            return res_ver

        idx = (
            get_architectural_index(repo_root=base_ctx.eval_root, eidos_dir=base_ctx.eval_eidos)
            if (base_ctx.eval_eidos.exists() and not base_ctx.eidos_symlink_or_escape)
            else None
        )
        if idx is not None:
            if base_ctx.snap_root is not None:
                _bind_index_cochange_git_source(idx, git_repo_root=base_ctx.repo_root, head_ref=base_ctx.head_ref)
                idx.sync()
            elif hasattr(idx, "_ensure_synced"):
                idx._ensure_synced(bypass_debounce=True)

        ctx = replace(base_ctx, idx=idx, _fetch_versions_fn=_fetch_versions)

        # Stage 1: Structural vs body-only classification, design diffing, and component mapping
        code_stage = _classify_structural_and_design_code_files(ctx, classification)

        # Stage 2: Active / pre-apply / newly applied SpecDelta target resolution
        delta_stage = (
            _ActiveDeltaTargetsStageResult(set(), set(), [], [], [], [])
            if boundaries_only
            else _collect_active_delta_targets(ctx, classification)
        )
        has_pre_apply_deltas = len(delta_stage.pre_apply_delta_files) > 0
        workflow_mode = "planned" if delta_stage.active_delta_files else "direct"

        # Stage 3: Scoped 1-hop spec coverage, unmapped code drift, and design subgraph drift
        spec_coverage_sev = "off" if boundaries_only else ctx.eval_config.drift.checks.spec_coverage
        coverage_stage = (
            _SpecCoverageStageResult([], [], [], False, [], False, [], [])
            if spec_coverage_sev == "off"
            else _evaluate_spec_code_coverage(ctx, classification, code_stage, delta_stage)
        )

        # Stage 4: Schema validation, import boundaries, applied/ready deltas, and onboarding governance
        validation_stage = _run_validation_applied_deltas_and_onboarding(
            ctx,
            classification,
            delta_stage,
            boundaries_only=boundaries_only,
        )
        boundary_check_sev = "error" if boundaries_only else ctx.eval_config.drift.checks.import_boundaries
        if boundary_check_sev != "off" and ctx.eval_eidos.exists() and not ctx.eidos_symlink_or_escape:
            for unresolved_warn in _collect_unresolved_js_ts_import_warnings(ctx):
                if unresolved_warn not in validation_stage.validation_report.warnings:
                    validation_stage.validation_report.warnings.append(unresolved_warn)

        base_direct_drift, uncovered_delta_drift, unmapped_drift, design_drift, blocking_trivial_records = (
            _resolve_spec_coverage_verdict(
                ctx=ctx,
                classification=classification,
                code_stage=code_stage,
                coverage_stage=coverage_stage,
                validation_report=validation_stage.validation_report,
                has_pre_apply_deltas=has_pre_apply_deltas,
                spec_coverage_sev=spec_coverage_sev,
            )
        )
        drift_detected = (
            base_direct_drift
            or design_drift
            or uncovered_delta_drift
            or unmapped_drift
            or validation_stage.applied_delta_drift
            or validation_stage.onboarding_drift
            or validation_stage.boundary_drift
            or ctx.eidos_symlink_or_escape
        )

        # Stage 5: Invariant traceability & orphan invariant detection
        inv_stage = (
            _InvariantTraceabilityStageResult([], [], []) if boundaries_only else _run_invariant_traceability(ctx)
        )
        is_clean = (
            (not drift_detected)
            and validation_stage.validation_report.is_clean
            and len(inv_stage.uncovered_invariants) == 0
            and len(inv_stage.orphan_invariants) == 0
        )

        # Advisory signals (strictly non-blocking)
        advisories = _collect_drift_advisories(
            ctx, classification, code_stage, validation_stage.validation_report, changed_files
        )
        analysis_coverage = _collect_drift_analysis_coverage(ctx)

        remediation = build_drift_remediation(
            base_direct_drift=base_direct_drift,
            unmapped_drift=unmapped_drift,
            design_drift=design_drift,
            uncovered_delta_drift=uncovered_delta_drift,
            classification=classification,
            structural_code_files=code_stage.structural_code_files,
            body_only_code_files=code_stage.body_only_code_files,
            strict=ctx.effective_strict,
            comp_mappings=code_stage.comp_mappings or code_stage.body_comp_mappings,
            uncovered_direct_components=coverage_stage.uncovered_direct_components,
            uncovered_components=coverage_stage.uncovered_components,
            uncovered_unmapped_code=coverage_stage.uncovered_unmapped_code,
            uncovered_design=coverage_stage.uncovered_design,
            trivial_records=blocking_trivial_records,
            validation_report=validation_stage.validation_report,
            uncovered_invariants=inv_stage.uncovered_invariants,
            orphan_invariants=inv_stage.orphan_invariants,
            eidos_rel_prefix=ctx.eidos_rel_prefix,
            boundary_violations=validation_stage.boundary_violations,
        )

        all_eval_cfg_errors = list(dict.fromkeys(ctx.remap_path(em) for em in ctx.eval_config_errors))
        for err_path, errs in validation_stage.validation_report.schema_errors.items():
            if err_path == "eidos.yaml" or err_path.endswith("/eidos.yaml"):
                for em in errs:
                    if em not in all_eval_cfg_errors:
                        all_eval_cfg_errors.append(em)

        return DriftCheckResult(
            is_clean=is_clean,
            drift_detected=drift_detected,
            workflow_mode=workflow_mode,
            classification=classification,
            validation_report=validation_stage.validation_report,
            touched_components=code_stage.touched_components,
            invariants=inv_stage.invariants,
            orphan_invariants=inv_stage.orphan_invariants,
            structural_code_files=code_stage.structural_code_files,
            body_only_code_files=code_stage.body_only_code_files,
            uncovered_design_files=coverage_stage.frontend_code_files,
            unmapped_code_files=coverage_stage.uncovered_unmapped_code,
            trivially_covered_files=coverage_stage.trivial_records,
            boundary_violations=validation_stage.boundary_violations,
            ratchet_shrink_candidates=validation_stage.ratchet_shrink_candidates,
            ready_to_apply_deltas=validation_stage.ready_to_apply_deltas,
            untouched_consumers=advisories.untouched_consumers,
            cross_layer_review=advisories.cross_layer_review,
            affected_memories=advisories.affected_memories,
            affected_tests=advisories.affected_tests,
            unanalyzed_owned_files=advisories.unanalyzed_owned_files,
            analysis_coverage=analysis_coverage,
            security_impact=advisories.security_impact,
            boundaries_only=boundaries_only,
            remediation_suggestions=remediation,
            eval_config=ctx.eval_config,
            eval_config_errors=all_eval_cfg_errors,
        )
    finally:
        if base_ctx.snap_root is not None:
            snap_key = _safe_resolve_or_none(base_ctx.eval_eidos) or base_ctx.eval_eidos
            with gi._INDEX_LOCK:
                snap_idx = gi._INDEX_INSTANCES.pop(snap_key, None)
                if gi._INDEX_INSTANCE is not None and (
                    gi._INDEX_INSTANCE is snap_idx or gi._INDEX_INSTANCE.root == base_ctx.snap_root
                ):
                    snap_idx = snap_idx or gi._INDEX_INSTANCE
                    gi._INDEX_INSTANCE = None
            if snap_idx is not None:
                snap_idx.close()
        if snap_tmpdir is not None:
            snap_tmpdir.cleanup()
