"""Deterministic Git-history retrieval evaluation harness (`CMP-RETRIEVAL-EVAL-HARNESS`).

Replays recent local non-merge Git commits against the current synced SQLite index
under a strictly read-only SQLite connection (``PRAGMA query_only = ON``) as an
upper-bound vocabulary-alignment and localization diagnostic—with zero external LLM
calls (``POL-ZERO-AI-CALL-DEPENDENCY``) and zero mutations to ``index.db`` or the
working tree during replay.
"""

from __future__ import annotations

import re
import sqlite3
import subprocess
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import orjson

from eidos.core.index.cochange import read_git_head_sha
from eidos.core.index.context import build_tiered_context_slice
from eidos.core.index.fts_query import execute_fts_query
from eidos.core.workspace.config import load_repo_config_with_errors
from eidos.core.workspace.project import (
    discover_nested_subproject_roots,
    extract_entity_paths,
    find_git_root,
    is_excluded_by_config,
    is_polyglot_test_file,
    matches_owned_paths,
    normalize_rel_path,
)

DEFAULT_EVAL_WINDOW_COMMITS = 100
DEFAULT_EVAL_MAX_FILES = 15
DEFAULT_EVAL_TOP_K = 5
DEFAULT_EVAL_MIN_HISTORY = 5

EVAL_SEARCH_EXCLUDE_TYPES: tuple[str, ...] = (
    "delta/mutation",
    "agent/memory",
    "product/exploration",
)

_CONVENTIONAL_PREFIX_RE = re.compile(
    r"^(?:feat|fix|chore|refactor|perf|docs|style|test|build|ci|revert)(?:\(([^)]+)\))?!?:\s*",
    re.IGNORECASE,
)
_TRIVIAL_SUBJECT_RE = re.compile(
    r"^(?:merge\b|revert\b|bump\s+version\b|release\s+v?\d|chore\(release\)|wip\b|fixup!|squash!|initial\s+commit\b)",
    re.IGNORECASE,
)


@dataclass
class RetrievalEvalReport:
    """Structured result of deterministic Git-history retrieval evaluation."""

    status: str  # "ok" | "not_git_repo" | "insufficient_history" | "git_error" | "no_evaluative_commits"
    window_commits: int
    max_files_per_commit: int
    top_k: int
    tier: str
    mode: str  # "lexical" | "hybrid_rrf"
    commits_scanned: int = 0
    commits_evaluated: int = 0
    commits_skipped_by_reason: dict[str, int] = field(default_factory=dict)
    search_recall_at_k: float = 0.0
    search_mrr: float = 0.0
    context_hit_rate: float = 0.0
    context_component_recall: float = 0.0
    context_file_recall: float = 0.0
    mean_context_tokens: float = 0.0
    blind_spot_components: list[dict[str, Any]] = field(default_factory=list)
    semantic_comparison: dict[str, Any] | None = None
    duration_ms: float = 0.0
    note: str = (
        "Single-index Git replay measures upper-bound vocabulary alignment against the current synced specs "
        "(subject to hindsight vocabulary from post-commit prose and symbols)."
    )

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "status": self.status,
            "window_commits": self.window_commits,
            "max_files_per_commit": self.max_files_per_commit,
            "top_k": self.top_k,
            "tier": self.tier,
            "mode": self.mode,
            "commits_scanned": self.commits_scanned,
            "commits_evaluated": self.commits_evaluated,
            "commits_skipped_by_reason": dict(self.commits_skipped_by_reason),
            "search_recall_at_k": round(self.search_recall_at_k, 4),
            "search_mrr": round(self.search_mrr, 4),
            "context_hit_rate": round(self.context_hit_rate, 4),
            "context_component_recall": round(self.context_component_recall, 4),
            "context_file_recall": round(self.context_file_recall, 4),
            "mean_context_tokens": round(self.mean_context_tokens, 1),
            "blind_spot_components": list(self.blind_spot_components),
            "duration_ms": round(self.duration_ms, 2),
            "note": self.note,
        }
        if self.semantic_comparison is not None:
            payload["semantic_comparison"] = self.semantic_comparison
        return payload


def normalize_eval_query(subject: str) -> str:
    """Normalize a commit subject into a retrieval query while preserving conventional-commit scope tokens."""
    text = " ".join((subject or "").strip().split())
    if not text:
        return ""
    m = _CONVENTIONAL_PREFIX_RE.match(text)
    if m:
        scope = (m.group(1) or "").strip()
        rest = text[m.end() :].strip()
        if scope:
            scope_tokens = re.sub(r"[,/]+", " ", scope).strip()
            return f"{scope_tokens} {rest}".strip() if rest else scope_tokens
        return rest
    return text


def _is_trivial_subject(raw_subject: str, normalized_query: str) -> bool:
    if not raw_subject or _TRIVIAL_SUBJECT_RE.match(raw_subject.strip()):
        return True
    compact = re.sub(r"\s+", "", normalized_query)
    return len(compact) < 12


def _mine_git_eval_commits(
    repo_root: Path,
    git_root: Path,
    *,
    window_commits: int,
    nested_prefixes: tuple[str, ...],
) -> tuple[str, list[tuple[str, str, list[str]]]]:
    """Mine recent non-merge commits as ``(sha, subject, repo_relative_files)`` with monorepo prefix stripping."""
    resolved_root = repo_root.resolve()
    try:
        sub_rel = resolved_root.relative_to(git_root.resolve()).as_posix()
        subproject_prefix = "" if sub_rel == "." else sub_rel
    except ValueError:
        subproject_prefix = ""

    cmd = [
        "git",
        "-c",
        "core.quotepath=false",
        "-c",
        "diff.relative=false",
        "log",
        "--no-merges",
        f"--max-count={int(window_commits)}",
        "--format=EIDOS_EVAL_COMMIT%x00%H%x00%s",
        "--name-only",
        "HEAD",
        "--",
        ".",
    ]
    try:
        res = subprocess.run(
            cmd,
            cwd=resolved_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError:
        return "git_error", []

    if res.returncode != 0:
        return "git_error", []

    commits: list[tuple[str, str, list[str]]] = []
    cur_sha = ""
    cur_subject = ""
    cur_files: list[str] = []
    seen_files: set[str] = set()

    def _flush() -> None:
        if cur_sha:
            commits.append((cur_sha, cur_subject, list(cur_files)))

    prefix_slash = f"{subproject_prefix}/" if subproject_prefix else ""

    for raw_line in res.stdout.split("\n"):
        line = raw_line.rstrip("\r")
        if line.startswith("EIDOS_EVAL_COMMIT\x00"):
            _flush()
            parts = line.split("\x00", 2)
            cur_sha = parts[1].strip() if len(parts) > 1 else ""
            cur_subject = parts[2].strip() if len(parts) > 2 else ""
            cur_files = []
            seen_files = set()
            continue
        raw_path = line.strip()
        if not raw_path or not cur_sha:
            continue
        rel = raw_path.replace("\\", "/")
        if prefix_slash:
            if not rel.startswith(prefix_slash):
                continue
            rel = rel[len(prefix_slash) :]
        rel = normalize_rel_path(rel)
        if not rel or rel in seen_files:
            continue
        if nested_prefixes and any(rel == np_ or rel.startswith(f"{np_}/") for np_ in nested_prefixes):
            continue
        seen_files.add(rel)
        cur_files.append(rel)

    _flush()
    return "ok", commits


def _build_file_ownership_lookup(
    conn: sqlite3.Connection,
) -> tuple[list[tuple[str, str, list[str]]], dict[str, str]]:
    """Return ordered ``[(entity_id, entity_type, source_paths)]`` (CMP-* ahead of CNT-*) and entity titles."""
    rows = conn.execute(
        """
        SELECT id, type, title, data_json
        FROM entities
        WHERE type IN ('tech/component', 'tech/container')
        ORDER BY CASE WHEN type = 'tech/component' THEN 0 ELSE 1 END, id;
        """
    ).fetchall()
    owners: list[tuple[str, str, list[str]]] = []
    titles: dict[str, str] = {}
    for row in rows:
        eid = str(row["id"])
        etype = str(row["type"])
        titles[eid] = str(row["title"] or eid)
        data = orjson.loads(row["data_json"])
        if str(data.get("status", "active")).lower() in ("deprecated", "retired", "archived"):
            continue
        paths = extract_entity_paths(data)
        if paths:
            owners.append((eid, etype, paths))
    return owners, titles


def _resolve_file_owners(
    rel_path: str,
    owners: list[tuple[str, str, list[str]]],
    cache: dict[str, list[str]],
) -> list[str]:
    """Resolve a governed source file to its owning CMP-* IDs (falling back to CNT-* if no CMP-* claims it)."""
    if rel_path in cache:
        return cache[rel_path]
    cmp_hits: list[tuple[int, str]] = []
    cnt_hits: list[tuple[int, str]] = []
    for eid, etype, patterns in owners:
        matched, specificity = matches_owned_paths(rel_path, patterns)
        if matched:
            if etype == "tech/component":
                cmp_hits.append((specificity, eid))
            else:
                cnt_hits.append((specificity, eid))
    if cmp_hits:
        best_spec = max(s for s, _ in cmp_hits)
        resolved = [eid for s, eid in cmp_hits if s == best_spec]
    elif cnt_hits:
        best_spec = max(s for s, _ in cnt_hits)
        resolved = [eid for s, eid in cnt_hits if s == best_spec]
    else:
        resolved = []
    cache[rel_path] = resolved
    return resolved


def _build_entity_to_components_map(conn: sqlite3.Connection) -> dict[str, list[str]]:
    """Map non-component entities (CAP-*, INV-*, CTR-*, DOM-*) to their bound CMP-*/CNT-* targets."""
    mapping: dict[str, list[str]] = defaultdict(list)
    rows = conn.execute(
        """
        SELECT ed.source_id, ed.target_id, ed.rel_type, es.type AS src_type, et.type AS tgt_type
        FROM edges ed
        JOIN entities es ON es.id = ed.source_id
        JOIN entities et ON et.id = ed.target_id
        WHERE ed.rel_type IN ('implements', 'asserts', 'provides', 'realizes')
        ORDER BY ed.source_id, ed.target_id;
        """
    ).fetchall()
    cap_to_comps: dict[str, list[str]] = defaultdict(list)
    inv_to_owners: dict[str, list[str]] = defaultdict(list)
    for row in rows:
        src, tgt, rel = str(row["source_id"]), str(row["target_id"]), str(row["rel_type"])
        src_t, tgt_t = str(row["src_type"]), str(row["tgt_type"])
        if rel == "implements" and tgt_t in ("tech/component", "tech/container"):
            if tgt not in mapping[src]:
                mapping[src].append(tgt)
            if src_t == "product/capability" and tgt not in cap_to_comps[src]:
                cap_to_comps[src].append(tgt)
        elif src_t in ("tech/component", "tech/container") and (
            (rel == "provides" and tgt_t == "tech/contract") or (rel == "realizes" and tgt_t == "product/domain")
        ):
            if src not in mapping[tgt]:
                mapping[tgt].append(src)
        elif rel == "asserts" and tgt_t == "invariant":
            if src_t in ("tech/component", "tech/container") and src not in mapping[tgt]:
                mapping[tgt].append(src)
            else:
                inv_to_owners[tgt].append(src)
    for inv_id, owner_ids in inv_to_owners.items():
        for owner_id in owner_ids:
            for comp_id in cap_to_comps.get(owner_id, ()):
                if comp_id not in mapping[inv_id]:
                    mapping[inv_id].append(comp_id)
    return mapping


def _open_readonly_connection(db_path: Path) -> sqlite3.Connection:
    """Open an isolated read-only SQLite connection via URI ``?mode=ro`` + ``PRAGMA query_only = ON``."""
    try:
        conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=10.0)
    except sqlite3.OperationalError:
        conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON;")
    return conn


def _run_eval_pass(
    ro_conn: sqlite3.Connection,
    index: Any,
    eval_commits: list[tuple[str, str, str, list[str], set[str]]],
    *,
    top_k: int,
    tier: str,
    use_semantic: bool,
    entity_to_comps: dict[str, list[str]],
    entity_titles: dict[str, str],
    owner_cache: dict[str, list[str]],
    query_embeddings: dict[str, Any] | None = None,
    freshness_cache: dict[str, tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Execute one strictly read-only evaluation pass (lexical or hybrid_rrf)."""
    total_search_recall = 0.0
    total_search_rr = 0.0
    total_ctx_hit = 0.0
    total_ctx_comp_recall = 0.0
    total_ctx_file_recall = 0.0
    total_ctx_tokens = 0.0

    comp_total: dict[str, int] = defaultdict(int)
    comp_hits: dict[str, int] = defaultdict(int)
    comp_missed_subjects: dict[str, list[str]] = defaultdict(list)

    for _sha, raw_subject, query, gt_files, gt_comps in eval_commits:
        q_vec = query_embeddings.get(query) if query_embeddings is not None else None

        # 1. Search pass (excluding delta/mutation, agent/memory, product/exploration).
        #    Compute MRR directly from FTS hit rank (so high-fanout CAP-*/DOM-* hits at rank 1
        #    cannot evict direct CMP-* hits at rank 2) and Recall@K across components covered by
        #    the top-K FTS hits.
        search_hits = execute_fts_query(
            ro_conn,
            text=query,
            limit=top_k,
            exclude_types=EVAL_SEARCH_EXCLUDE_TYPES,
            use_semantic=use_semantic,
            eidos_dir=None,
            query_embedding=q_vec,
        )
        covered_search_comps: set[str] = set()
        rr = 0.0
        for rank_idx, hit in enumerate(search_hits[:top_k], start=1):
            hid = str(hit.get("id") or "")
            htype = str(hit.get("type") or "")
            hit_comps = {hid} if htype in ("tech/component", "tech/container") else set(entity_to_comps.get(hid, ()))
            covered_search_comps.update(hit_comps)
            if rr == 0.0 and (hit_comps & gt_comps):
                rr = 1.0 / rank_idx

        total_search_recall += len(covered_search_comps & gt_comps) / len(gt_comps)
        total_search_rr += rr

        # 2. Context slice pass (strictly read-only conn, zero memory cache writes, zero semantic worker spawn)
        ctx = build_tiered_context_slice(
            index,
            task=query,
            tier=tier,
            use_semantic=use_semantic,
            include_cochange=False,
            query_embedding=q_vec,
            persist_memory_freshness=False,
            conn=ro_conn,
            freshness_cache=freshness_cache,
        )
        surfaced_comps = {str(c.get("id") or "") for c in ctx.components if c.get("id")}
        hit_comps_ctx = surfaced_comps & gt_comps
        if hit_comps_ctx:
            total_ctx_hit += 1.0
        total_ctx_comp_recall += len(hit_comps_ctx) / len(gt_comps)
        total_ctx_tokens += float(ctx.token_estimate)

        # File recall scored strictly against each file's ground-truth owning entity (CMP-* preferred over CNT-*)
        matched_files = sum(1 for gf in gt_files if any(oid in surfaced_comps for oid in owner_cache.get(gf, ())))
        total_ctx_file_recall += matched_files / len(gt_files) if gt_files else 0.0

        for cid in gt_comps:
            comp_total[cid] += 1
            if cid in surfaced_comps:
                comp_hits[cid] += 1
            elif len(comp_missed_subjects[cid]) < 3:
                comp_missed_subjects[cid].append(raw_subject)

    n = len(eval_commits)
    blind_spots: list[dict[str, Any]] = []
    for cid, total_c in comp_total.items():
        if total_c < 2:
            continue
        hits_c = comp_hits.get(cid, 0)
        recall_c = hits_c / total_c
        misses_c = total_c - hits_c
        if misses_c <= 0:
            continue
        blind_spots.append(
            {
                "component_id": cid,
                "title": entity_titles.get(cid, cid),
                "commits": total_c,
                "hits": hits_c,
                "misses": misses_c,
                "context_recall": round(recall_c, 4),
                "sample_missed_subjects": comp_missed_subjects.get(cid, []),
            }
        )
    blind_spots.sort(key=lambda item: (item["context_recall"], -item["misses"], item["component_id"]))

    return {
        "search_recall_at_k": total_search_recall / n if n else 0.0,
        "search_mrr": total_search_rr / n if n else 0.0,
        "context_hit_rate": total_ctx_hit / n if n else 0.0,
        "context_component_recall": total_ctx_comp_recall / n if n else 0.0,
        "context_file_recall": total_ctx_file_recall / n if n else 0.0,
        "mean_context_tokens": total_ctx_tokens / n if n else 0.0,
        "blind_spot_components": blind_spots[:10],
    }


def evaluate_retrieval_from_git_history(
    index: Any,
    *,
    window_commits: int = DEFAULT_EVAL_WINDOW_COMMITS,
    max_files_per_commit: int = DEFAULT_EVAL_MAX_FILES,
    top_k: int = DEFAULT_EVAL_TOP_K,
    tier: str = "guardrails",
    use_semantic: bool | None = None,
    compare_semantic: bool = False,
    encode_fn: Callable[[str], Any] | None = None,
) -> RetrievalEvalReport:
    """Replay local Git commit history against the synced SQLite index in strict read-only mode."""
    t0 = time.perf_counter()
    window_commits = max(1, int(window_commits))
    max_files_per_commit = max(1, int(max_files_per_commit))
    top_k = max(1, int(top_k))
    repo_root = Path(index.root).resolve()
    eidos_dir = Path(index.eidos_dir).resolve()
    repo_cfg, _ = load_repo_config_with_errors(eidos_dir=eidos_dir, repo_root=repo_root)

    eff_use_semantic = repo_cfg.context.semantic.enabled if use_semantic is None else bool(use_semantic)
    skipped_mode = "lexical"

    git_root = find_git_root(repo_root)
    if git_root is None:
        return RetrievalEvalReport(
            status="not_git_repo",
            window_commits=window_commits,
            max_files_per_commit=max_files_per_commit,
            top_k=top_k,
            tier=tier,
            mode=skipped_mode,
            duration_ms=(time.perf_counter() - t0) * 1000,
        )

    if read_git_head_sha(repo_root) is None:
        return RetrievalEvalReport(
            status="insufficient_history",
            window_commits=window_commits,
            max_files_per_commit=max_files_per_commit,
            top_k=top_k,
            tier=tier,
            mode=skipped_mode,
            commits_scanned=0,
            duration_ms=(time.perf_counter() - t0) * 1000,
        )

    nested_roots = discover_nested_subproject_roots(repo_root, repo_config=repo_cfg)
    nested_prefixes = tuple(
        sorted(
            normalize_rel_path(nr.relative_to(repo_root).as_posix())
            for nr in nested_roots
            if nr.is_relative_to(repo_root)
        )
    )
    mine_status, raw_commits = _mine_git_eval_commits(
        repo_root,
        git_root,
        window_commits=window_commits,
        nested_prefixes=nested_prefixes,
    )
    if mine_status != "ok":
        return RetrievalEvalReport(
            status=mine_status,
            window_commits=window_commits,
            max_files_per_commit=max_files_per_commit,
            top_k=top_k,
            tier=tier,
            mode=skipped_mode,
            duration_ms=(time.perf_counter() - t0) * 1000,
        )

    if len(raw_commits) < DEFAULT_EVAL_MIN_HISTORY:
        return RetrievalEvalReport(
            status="insufficient_history",
            window_commits=window_commits,
            max_files_per_commit=max_files_per_commit,
            top_k=top_k,
            tier=tier,
            mode=skipped_mode,
            commits_scanned=len(raw_commits),
            duration_ms=(time.perf_counter() - t0) * 1000,
        )

    db_path = Path(index.db_path)
    if not db_path.is_file():
        return RetrievalEvalReport(
            status="no_index",
            window_commits=window_commits,
            max_files_per_commit=max_files_per_commit,
            top_k=top_k,
            tier=tier,
            mode=skipped_mode,
            commits_scanned=len(raw_commits),
            duration_ms=(time.perf_counter() - t0) * 1000,
        )

    eidos_rel_prefix = ""
    if eidos_dir.is_relative_to(repo_root):
        eidos_rel_prefix = normalize_rel_path(eidos_dir.relative_to(repo_root).as_posix())

    ro_conn = _open_readonly_connection(db_path)
    try:
        owners, entity_titles = _build_file_ownership_lookup(ro_conn)
        entity_to_comps = _build_entity_to_components_map(ro_conn)
        owner_cache: dict[str, list[str]] = {}
        ws_exclude = repo_cfg.workspace.exclude

        skipped: dict[str, int] = defaultdict(int)
        eval_commits: list[tuple[str, str, str, list[str], set[str]]] = []

        for sha, raw_subject, files in raw_commits:
            if len(files) > max_files_per_commit:
                skipped["bulk_commit"] += 1
                continue
            query = normalize_eval_query(raw_subject)
            if _is_trivial_subject(raw_subject, query):
                skipped["trivial_subject"] += 1
                continue

            gt_files: list[str] = []
            gt_comps: set[str] = set()
            for rel in files:
                if eidos_rel_prefix and (rel == eidos_rel_prefix or rel.startswith(f"{eidos_rel_prefix}/")):
                    continue
                if ws_exclude and is_excluded_by_config(rel, ws_exclude):
                    continue
                if is_polyglot_test_file(rel, repo_root=repo_root, eidos_dir=eidos_dir, repo_config=repo_cfg):
                    continue
                if not (repo_root / rel).is_file():
                    continue
                resolved_owners = _resolve_file_owners(rel, owners, owner_cache)
                if resolved_owners:
                    gt_files.append(rel)
                    gt_comps.update(resolved_owners)

            if not gt_comps:
                skipped["no_owned_code"] += 1
                continue
            eval_commits.append((sha, raw_subject, query, gt_files, gt_comps))

        if not eval_commits:
            return RetrievalEvalReport(
                status="no_evaluative_commits",
                window_commits=window_commits,
                max_files_per_commit=max_files_per_commit,
                top_k=top_k,
                tier=tier,
                mode=skipped_mode,
                commits_scanned=len(raw_commits),
                commits_evaluated=0,
                commits_skipped_by_reason=dict(skipped),
                duration_ms=(time.perf_counter() - t0) * 1000,
            )

        from eidos.core.index.semantic import encode_semantic_query, is_semantic_index_complete

        sem_ready = is_semantic_index_complete(ro_conn)
        encoder: Callable[[str], Any] | None = encode_fn
        if encoder is None and sem_ready and (eff_use_semantic or compare_semantic):

            def _default_encode(text: str) -> Any:
                return encode_semantic_query(text, eidos_dir)

            encoder = _default_encode

        shared_freshness_cache: dict[str, tuple[str, str]] = {}

        def _precompute_embeddings() -> dict[str, Any] | None:
            if not sem_ready or encoder is None:
                return None
            vecs: dict[str, Any] = {}
            for _sha, _raw, q, _f, _c in eval_commits:
                if q in vecs:
                    continue
                v = encoder(q)
                if v is None:
                    return None
                vecs[q] = v
            return vecs

        if compare_semantic:
            lex_metrics = _run_eval_pass(
                ro_conn,
                index,
                eval_commits,
                top_k=top_k,
                tier=tier,
                use_semantic=False,
                entity_to_comps=entity_to_comps,
                entity_titles=entity_titles,
                owner_cache=owner_cache,
                freshness_cache=shared_freshness_cache,
            )
            q_vecs = _precompute_embeddings()
            if q_vecs is not None:
                hyb_metrics = _run_eval_pass(
                    ro_conn,
                    index,
                    eval_commits,
                    top_k=top_k,
                    tier=tier,
                    use_semantic=True,
                    entity_to_comps=entity_to_comps,
                    entity_titles=entity_titles,
                    owner_cache=owner_cache,
                    query_embeddings=q_vecs,
                    freshness_cache=shared_freshness_cache,
                )
                sem_cmp: dict[str, Any] = {
                    "status": "ok",
                    "lexical": {
                        "search_recall_at_k": round(lex_metrics["search_recall_at_k"], 4),
                        "search_mrr": round(lex_metrics["search_mrr"], 4),
                        "context_hit_rate": round(lex_metrics["context_hit_rate"], 4),
                        "context_component_recall": round(lex_metrics["context_component_recall"], 4),
                    },
                    "hybrid_rrf": {
                        "search_recall_at_k": round(hyb_metrics["search_recall_at_k"], 4),
                        "search_mrr": round(hyb_metrics["search_mrr"], 4),
                        "context_hit_rate": round(hyb_metrics["context_hit_rate"], 4),
                        "context_component_recall": round(hyb_metrics["context_component_recall"], 4),
                    },
                    "delta": {
                        "search_recall_at_k": round(
                            hyb_metrics["search_recall_at_k"] - lex_metrics["search_recall_at_k"], 4
                        ),
                        "search_mrr": round(hyb_metrics["search_mrr"] - lex_metrics["search_mrr"], 4),
                        "context_hit_rate": round(hyb_metrics["context_hit_rate"] - lex_metrics["context_hit_rate"], 4),
                        "context_component_recall": round(
                            hyb_metrics["context_component_recall"] - lex_metrics["context_component_recall"], 4
                        ),
                    },
                }
                primary_metrics = hyb_metrics
                active_mode = "hybrid_rrf"
            else:
                sem_cmp = {
                    "status": "semantic_unavailable",
                    "reason": "Harrier ONNX semantic embeddings are not complete or runtime is unavailable.",
                }
                primary_metrics = lex_metrics
                active_mode = "lexical"
        else:
            q_vecs = _precompute_embeddings() if eff_use_semantic else None
            use_sem_pass = q_vecs is not None
            active_mode = "hybrid_rrf" if use_sem_pass else "lexical"
            primary_metrics = _run_eval_pass(
                ro_conn,
                index,
                eval_commits,
                top_k=top_k,
                tier=tier,
                use_semantic=use_sem_pass,
                entity_to_comps=entity_to_comps,
                entity_titles=entity_titles,
                owner_cache=owner_cache,
                query_embeddings=q_vecs,
                freshness_cache=shared_freshness_cache,
            )
            sem_cmp = None

        return RetrievalEvalReport(
            status="ok",
            window_commits=window_commits,
            max_files_per_commit=max_files_per_commit,
            top_k=top_k,
            tier=tier,
            mode=active_mode,
            commits_scanned=len(raw_commits),
            commits_evaluated=len(eval_commits),
            commits_skipped_by_reason=dict(skipped),
            search_recall_at_k=primary_metrics["search_recall_at_k"],
            search_mrr=primary_metrics["search_mrr"],
            context_hit_rate=primary_metrics["context_hit_rate"],
            context_component_recall=primary_metrics["context_component_recall"],
            context_file_recall=primary_metrics["context_file_recall"],
            mean_context_tokens=primary_metrics["mean_context_tokens"],
            blind_spot_components=primary_metrics["blind_spot_components"],
            semantic_comparison=sem_cmp,
            duration_ms=(time.perf_counter() - t0) * 1000,
        )
    finally:
        ro_conn.close()
