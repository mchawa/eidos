"""SpecDelta Deletion and Deprecation Blast-Radius Audit Engine.

Implements INV-DELTA-DELETION-AUDIT:
- Graph-level invariant verification via embedded SQLite ArchitecturalIndex (index.db).
- Context-aware semantic reference discovery across the codebase.
- Semantic classification distinguishing legitimate records (historical ledgers, negative
  regression tests, cleanup routines, tombstone exemptions) from active leaks.
- Structured Rich table reporting and machine-readable JSON payloads for AI self-healing.
"""

from __future__ import annotations

import logging
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, ClassVar

import orjson

from eidos.core.index.graph.graph_index import get_architectural_index
from eidos.core.index.sync import _FILE_TOKEN_RE
from eidos.core.lifecycle.delta_verifier import _resolve_delta_lookup
from eidos.core.spec.models import infer_entity_type_from_path
from eidos.core.spec.parser import parse_spec_file
from eidos.core.workspace.project import (
    _safe_is_file,
    _safe_resolve_or_none,
    is_polyglot_test_file,
    normalize_rel_path,
    normalize_repo_rel_path,
)

_logger = logging.getLogger(__name__)
_REGEX_META_CHARS: frozenset[str] = frozenset(r".*+?()[]{}|^$\\")
_ENTITY_PREFIX_ALT = r"SYS|ARCH|DOM|CAP|POL|PER|INV|DEC|CNT|CMP|CTR|DS|CLT|SCR|UIC|FLOW|DLT|EXP|MEM"
_ENTITY_ID_RE = re.compile(
    rf"(?<![A-Za-z0-9_-])(?:{_ENTITY_PREFIX_ALT})-[A-Z0-9_-]+(?![A-Za-z0-9_-])",
    re.IGNORECASE,
)
_EXACT_ENTITY_ID_RE = re.compile(
    rf"^(?:{_ENTITY_PREFIX_ALT})-[A-Z0-9_-]+$",
    re.IGNORECASE,
)
_INLINE_TOMBSTONE_EXEMPTION_RE = re.compile(
    r"(?:#|//|/\*|--|<!--)\s*eidos:(?:allow-retired|tombstone)\b",
    re.IGNORECASE,
)
_ID_TARGETING_REGEX_RE = re.compile(
    rf"(?:(?<![A-Za-z0-9_])|(?<=\\[bBsSwWdDAZz]))(?:{_ENTITY_PREFIX_ALT})(?:\)|\(\?:|\(){{0,4}}\\?-",
    re.IGNORECASE,
)
_NON_ID_SENTINEL = "EIDOSNONIDTOKEN"


def _tombstone_pattern_matches(pat_str: str, matched_term: str, line_text: str) -> bool:
    """Evaluate a tombstone allowed_reasons[].pattern against matched_term and line_text with strict ID isolation."""
    if not pat_str:
        return True
    ids_in_pat = {m.upper() for m in _ENTITY_ID_RE.findall(pat_str)}
    term_is_id = bool(_EXACT_ENTITY_ID_RE.match(matched_term))
    has_regex_meta = any(ch in _REGEX_META_CHARS for ch in pat_str)
    if not has_regex_meta and ids_in_pat and term_is_id and matched_term.upper() not in ids_in_pat:
        return False
    is_id_targeting = bool(ids_in_pat or _ID_TARGETING_REGEX_RE.search(pat_str))
    try:
        pat_re = re.compile(pat_str, re.IGNORECASE)
        if has_regex_meta and term_is_id and is_id_targeting:
            if pat_re.fullmatch(matched_term):
                return True
            term_bound_re = re.compile(
                rf"(?<![A-Za-z0-9_-]){re.escape(matched_term)}(?![A-Za-z0-9_-])",
                re.IGNORECASE,
            )
            term_upper = matched_term.upper()
            for m in pat_re.finditer(line_text):
                span_text = m.group(0)
                if not term_bound_re.search(span_text):
                    continue
                prefix = line_text[: m.start()]
                suffix = line_text[m.end() :]
                masked_term_span = term_bound_re.sub(_NON_ID_SENTINEL, span_text)
                if pat_re.match(prefix + masked_term_span + suffix, m.start()) is None:
                    return True
                only_term_span = _ENTITY_ID_RE.sub(
                    lambda em: em.group(0) if em.group(0).upper() == term_upper else _NON_ID_SENTINEL,
                    span_text,
                )
                all_masked_span = _ENTITY_ID_RE.sub(_NON_ID_SENTINEL, span_text)
                if (
                    only_term_span != span_text
                    and pat_re.match(prefix + only_term_span + suffix, m.start()) is not None
                    and pat_re.match(prefix + all_masked_span + suffix, m.start()) is None
                ):
                    return True
            return False
        return bool(pat_re.search(matched_term) or pat_re.search(line_text))
    except re.error:
        if ids_in_pat and term_is_id and matched_term.upper() not in ids_in_pat:
            return False
        return pat_str.lower() in matched_term.lower() or pat_str.lower() in line_text.lower()


@dataclass
class AuditFinding:
    """A textual reference match found in the codebase and its classification."""

    file_path: str
    line_number: int
    matched_term: str
    line_snippet: str
    classification: str
    is_approved: bool
    reason: str
    risk_level: str  # "low", "medium", "high", "critical"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class GraphViolation:
    """A dangling incoming edge in the architectural knowledge graph."""

    source_id: str
    target_id: str
    rel_type: str
    source_file: str
    source_type: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class DeltaAuditResult:
    """Result of an automated reverse-dependency blast-radius audit."""

    delta_id: str
    status: str  # "PASSED", "LEAKS_DETECTED", "NO_DELETIONS", "ERROR"
    is_clean: bool
    targets_audited: list[str] = field(default_factory=list)
    search_tokens: list[str] = field(default_factory=list)
    graph_violations: list[GraphViolation] = field(default_factory=list)
    approved_findings: list[AuditFinding] = field(default_factory=list)
    unacknowledged_findings: list[AuditFinding] = field(default_factory=list)
    summary: dict[str, int] = field(default_factory=dict)
    error_message: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "delta_id": self.delta_id,
            "status": self.status,
            "is_clean": self.is_clean,
            "targets_audited": self.targets_audited,
            "search_tokens": self.search_tokens,
            "graph_violations": [v.to_dict() for v in self.graph_violations],
            "approved_findings": [f.to_dict() for f in self.approved_findings],
            "unacknowledged_findings": [f.to_dict() for f in self.unacknowledged_findings],
            "summary": self.summary,
            "error_message": self.error_message,
        }

    def to_json(self, indent: int = 2) -> str:
        option = orjson.OPT_INDENT_2 if indent else 0
        return orjson.dumps(self.to_dict(), option=option).decode("utf-8")


class AuditEngine:
    """Performs context-aware reverse blast-radius audits for SpecDeltas."""

    IGNORE_EXTS: ClassVar[set[str]] = {
        ".pyc",
        ".db",
        ".sqlite",
        ".sqlite3",
        ".lock",
        ".png",
        ".jpg",
        ".jpeg",
        ".ico",
        ".wasm",
        ".gz",
        ".tar",
        ".zip",
        ".tgz",
    }
    SKIP_EXTENSIONS: ClassVar[set[str]] = IGNORE_EXTS

    def __init__(self, repo_root: Path | None = None, eidos_dir: Path | None = None):
        if repo_root is not None:
            self.repo_root = Path(repo_root).resolve()
        elif eidos_dir is not None:
            from eidos.core.workspace.project import resolve_spec_and_repo_roots

            _, resolved_repo = resolve_spec_and_repo_roots(Path(eidos_dir))
            self.repo_root = resolved_repo
        else:
            self.repo_root = Path.cwd().resolve()

        self.eidos_dir = self.repo_root / "eidos" if eidos_dir is None else Path(eidos_dir).resolve()

    def audit_delta(self, delta_id_or_path: str) -> DeltaAuditResult:
        """Run complete deletion audit on a SpecDelta."""
        delta_file, amb_err = _resolve_delta_lookup(self.eidos_dir, delta_id_or_path)
        if amb_err:
            return DeltaAuditResult(
                delta_id=delta_id_or_path,
                status="ERROR",
                is_clean=False,
                error_message=amb_err,
            )

        if not delta_file or not delta_file.exists():
            return DeltaAuditResult(
                delta_id=delta_id_or_path,
                status="ERROR",
                is_clean=False,
                error_message=f"SpecDelta '{delta_id_or_path}' not found in '{self.eidos_dir}'.",
            )

        try:
            delta_doc = parse_spec_file(delta_file)
        except Exception as e:
            return DeltaAuditResult(
                delta_id=delta_id_or_path,
                status="ERROR",
                is_clean=False,
                error_message=f"Failed to parse SpecDelta '{delta_file}': {e}",
            )

        if delta_doc.errors or not delta_doc.frontmatter:
            return DeltaAuditResult(
                delta_id=delta_id_or_path,
                status="ERROR",
                is_clean=False,
                error_message=f"Failed to parse SpecDelta '{delta_file}': {'; '.join(delta_doc.errors) or 'Missing frontmatter'}",
            )

        if delta_doc.doc_type != "delta/mutation":
            return DeltaAuditResult(
                delta_id=delta_id_or_path,
                status="ERROR",
                is_clean=False,
                error_message=f"Document at '{delta_file}' is not a SpecDelta (type: {delta_doc.doc_type}).",
            )

        delta_id = delta_doc.frontmatter.get("id") or delta_file.stem.upper()
        if "mutations" in delta_doc.frontmatter:
            raw_mutations = delta_doc.frontmatter.get("mutations")
            if not isinstance(raw_mutations, list):
                return DeltaAuditResult(
                    delta_id=delta_id,
                    status="ERROR",
                    is_clean=False,
                    error_message=(
                        f"Malformed 'mutations' field in SpecDelta '{delta_id}': "
                        f"expected a list of mutation objects, got {type(raw_mutations).__name__}."
                    ),
                )
            bad_items = [type(m).__name__ for m in raw_mutations if not isinstance(m, dict)]
            if bad_items:
                return DeltaAuditResult(
                    delta_id=delta_id,
                    status="ERROR",
                    is_clean=False,
                    error_message=(
                        f"Malformed 'mutations' entry in SpecDelta '{delta_id}': "
                        f"expected mapping objects, got {', '.join(bad_items)}."
                    ),
                )

        targets, search_tokens, tombstone = self._extract_targets_and_tokens(delta_doc, delta_file=delta_file)

        if not targets and not search_tokens:
            return DeltaAuditResult(
                delta_id=delta_id,
                status="NO_DELETIONS",
                is_clean=True,
                targets_audited=[],
                search_tokens=[],
                summary={"approved": 0, "unacknowledged": 0, "graph_violations": 0},
            )

        # Phase 1: Sync index once and verify graph-level foreign key integrity (fail loudly if index cannot be read)
        try:
            index = get_architectural_index(repo_root=self.repo_root, eidos_dir=self.eidos_dir)
            index.sync()
            graph_violations = self._check_graph_integrity(targets, delta_id, index=index)
        except Exception as exc:
            return DeltaAuditResult(
                delta_id=delta_id,
                status="ERROR",
                is_clean=False,
                targets_audited=sorted(targets),
                search_tokens=sorted(search_tokens),
                error_message=f"Graph integrity verification failed: {exc}",
            )

        # Phase 2: Index-driven semantic reference scan and classification
        approved, unacknowledged = self._scan_and_classify_references(
            targets=targets,
            search_tokens=search_tokens,
            delta_file=delta_file,
            tombstone=tombstone,
            index=index,
        )

        is_clean = len(graph_violations) == 0 and len(unacknowledged) == 0
        status = "PASSED" if is_clean else "LEAKS_DETECTED"

        summary = {
            "approved": len(approved),
            "unacknowledged": len(unacknowledged),
            "graph_violations": len(graph_violations),
            "historical_ledgers": sum(1 for f in approved if f.classification == "historical_ledger"),
            "negative_tests": sum(1 for f in approved if f.classification == "negative_test"),
            "cleanup_routines": sum(1 for f in approved if f.classification == "cleanup_routine"),
            "tombstone_exemptions": sum(1 for f in approved if f.classification == "tombstone_exempt"),
            "documentation_rationales": sum(1 for f in approved if f.classification == "documentation_rationale"),
        }

        return DeltaAuditResult(
            delta_id=delta_id,
            status=status,
            is_clean=is_clean,
            targets_audited=sorted(targets),
            search_tokens=sorted(search_tokens),
            graph_violations=graph_violations,
            approved_findings=approved,
            unacknowledged_findings=unacknowledged,
            summary=summary,
        )

    @staticmethod
    def _resolve_contained_non_symlink_file(
        base_dir: Path,
        raw_rel: str,
        walk_boundary: Path,
        *final_boundaries: Path,
    ) -> Path | None:
        """Resolve a relative file path under ``base_dir``, rejecting absolutes, symlinks, and boundary escapes."""
        cleaned = str(raw_rel or "").strip().replace("\\", "/")
        if (
            not cleaned
            or "\x00" in cleaned
            or cleaned.startswith("/")
            or Path(cleaned).is_absolute()
            or (len(cleaned) >= 2 and cleaned[1] == ":")
        ):
            return None
        base_res = _safe_resolve_or_none(base_dir)
        walk_res = _safe_resolve_or_none(walk_boundary)
        if base_res is None or walk_res is None or not base_res.is_relative_to(walk_res):
            return None
        resolved_bounds: list[Path] = []
        for bound in final_boundaries:
            b_res = _safe_resolve_or_none(bound)
            if b_res is None:
                return None
            resolved_bounds.append(b_res)

        cur = base_res
        for seg in cleaned.split("/"):
            if seg in ("", "."):
                continue
            if seg == "..":
                if cur == walk_res:
                    return None
                cur = cur.parent
                if cur != walk_res and not cur.is_relative_to(walk_res):
                    return None
                continue
            cur = cur / seg
            try:
                if cur.is_symlink():
                    return None
            except OSError:
                return None

        if not _safe_is_file(cur) or not _safe_is_file(base_res / cleaned):
            return None
        resolved_cand = _safe_resolve_or_none(cur)
        if resolved_cand is None:
            return None
        if any(not resolved_cand.is_relative_to(b_res) for b_res in resolved_bounds):
            return None
        return resolved_cand

    @staticmethod
    def _lexical_contained_rel_posix(base_dir: Path, raw_rel: str, boundary: Path) -> str | None:
        """Lexically resolve a relative path from ``base_dir`` within ``boundary`` without following symlinks."""
        cleaned = str(raw_rel or "").strip().replace("\\", "/")
        if (
            not cleaned
            or "\x00" in cleaned
            or cleaned.startswith("/")
            or Path(cleaned).is_absolute()
            or (len(cleaned) >= 2 and cleaned[1] == ":")
        ):
            return None
        base_res = _safe_resolve_or_none(base_dir)
        bound_res = _safe_resolve_or_none(boundary)
        if base_res is None or bound_res is None or not base_res.is_relative_to(bound_res):
            return None
        cur = base_res
        for seg in cleaned.split("/"):
            if seg in ("", "."):
                continue
            if seg == "..":
                if cur == bound_res:
                    return None
                cur = cur.parent
                if cur != bound_res and not cur.is_relative_to(bound_res):
                    return None
                continue
            cur = cur / seg
            try:
                if cur.is_symlink():
                    return None
            except OSError:
                return None
        if not cur.is_relative_to(bound_res) or cur == bound_res:
            return None
        return cur.relative_to(bound_res).as_posix()

    def _extract_targets_and_tokens(
        self,
        delta_doc: Any,
        delta_file: Path | None = None,
    ) -> tuple[set[str], set[str], dict[str, Any]]:
        """Extract deleted or deprecated target entity IDs and associated search tokens."""
        fm = delta_doc.frontmatter
        raw_mutations = fm.get("mutations", [])
        mutations = raw_mutations if isinstance(raw_mutations, list) else []
        targets: set[str] = set()
        search_tokens: set[str] = set()

        from eidos.core.lifecycle.delta_engine import _extract_mutation_target, normalize_delta_mutation

        _child_prefixes_by_parent: dict[str, tuple[str, ...]] = {
            "CNT-": ("CMP-", "INV-"),
            "CMP-": ("INV-",),
            "CAP-": ("INV-",),
            "POL-": ("INV-",),
            "DOM-": ("CAP-", "PER-", "INV-"),
            "DS-": ("UIC-", "SCR-", "FLOW-"),
            "CLT-": ("SCR-", "FLOW-", "UIC-"),
        }
        _replacement_clause_re = re.compile(
            r"(?:\b(?:into|by|with|to|from|in|under|via|for|favor\s+of|see|replaces?|replaced|"
            r"consolidated|merged|migrated|moved|superseded|succeeded|retained|kept|preserving)\b|->|=>)"
            r"[^.;:\n()]{0,40}$",
            re.IGNORECASE,
        )

        normalized_mutations = [normalize_delta_mutation(raw_m) for raw_m in mutations if isinstance(raw_m, dict)]
        non_removed_ids: set[str] = set()
        for m in normalized_mutations:
            op = str(m.get("operation", "")).strip().lower()
            t_id = _extract_mutation_target(m)
            if op not in ("remove", "deprecate") and t_id and t_id != "unspecified_target":
                non_removed_ids.add(t_id)

        for m in normalized_mutations:
            operation = str(m.get("operation", "")).strip().lower()
            if operation in ("remove", "deprecate"):
                primary_target = _extract_mutation_target(m)
                has_concrete_primary = bool(
                    primary_target
                    and primary_target != "unspecified_target"
                    and not primary_target.lower().endswith(".md")
                    and "/" not in primary_target
                    and "\\" not in primary_target
                )
                if has_concrete_primary:
                    targets.add(primary_target)
                elif primary_target and primary_target != "unspecified_target":
                    raw_target = primary_target.strip().replace("\\", "/")
                    is_abs_target = (
                        not raw_target
                        or "\x00" in raw_target
                        or raw_target.startswith("/")
                        or Path(raw_target).is_absolute()
                        or (len(raw_target) >= 2 and raw_target[1] == ":")
                    )
                    if ".." in raw_target.split("/"):
                        clean_p = re.sub(r"/{2,}", "/", raw_target)
                        while clean_p.startswith("./"):
                            clean_p = clean_p[2:]
                    else:
                        clean_p, _escaped = normalize_repo_rel_path(raw_target)
                    resolved_repo_root = _safe_resolve_or_none(self.repo_root)
                    resolved_eidos_dir = _safe_resolve_or_none(self.eidos_dir)
                    eidos_prefix = self._eidos_rel_prefix()
                    clean_no_prefix = clean_p.removeprefix(eidos_prefix) if eidos_prefix else clean_p
                    if clean_no_prefix == clean_p and resolved_eidos_dir is not None and resolved_eidos_dir.name:
                        clean_no_prefix = clean_p.removeprefix(f"{resolved_eidos_dir.name}/")
                    if clean_no_prefix == clean_p:
                        clean_no_prefix = clean_p.removeprefix("eidos/")

                    eff_delta_file = delta_file or getattr(delta_doc, "file_path", None)
                    delta_parent_res = (
                        _safe_resolve_or_none(Path(eff_delta_file).parent) if eff_delta_file is not None else None
                    )
                    resolved_cf: Path | None = None
                    if not is_abs_target and resolved_repo_root is not None:
                        is_spec_target = raw_target.lower().endswith(".md")
                        final_bounds: tuple[Path, ...] = (
                            (resolved_repo_root, resolved_eidos_dir)
                            if (
                                is_spec_target
                                and resolved_eidos_dir is not None
                                and resolved_eidos_dir.is_relative_to(resolved_repo_root)
                            )
                            else (resolved_repo_root,)
                        )
                        candidate_specs: list[tuple[Path, str, Path]] = []
                        if (
                            delta_parent_res is not None
                            and resolved_eidos_dir is not None
                            and delta_parent_res.is_relative_to(resolved_eidos_dir)
                        ):
                            candidate_specs.append((delta_parent_res, raw_target, resolved_eidos_dir))
                        if resolved_eidos_dir is not None:
                            if not clean_no_prefix.startswith(".."):
                                candidate_specs.append((resolved_eidos_dir, clean_no_prefix, resolved_eidos_dir))
                            candidate_specs.append((resolved_eidos_dir, raw_target, resolved_eidos_dir))
                        candidate_specs.append((resolved_repo_root, raw_target, resolved_repo_root))
                        for base_d, rel_s, walk_bound in candidate_specs:
                            cf = self._resolve_contained_non_symlink_file(base_d, rel_s, walk_bound, *final_bounds)
                            if cf is not None:
                                resolved_cf = cf
                                break

                    token_p = ""
                    if (
                        resolved_cf is not None
                        and resolved_eidos_dir is not None
                        and resolved_cf.is_relative_to(resolved_eidos_dir)
                    ):
                        token_p = resolved_cf.relative_to(resolved_eidos_dir).as_posix()
                    elif not is_abs_target and raw_target.startswith(".."):
                        if (
                            delta_parent_res is not None
                            and resolved_eidos_dir is not None
                            and delta_parent_res.is_relative_to(resolved_eidos_dir)
                        ):
                            token_p = (
                                self._lexical_contained_rel_posix(delta_parent_res, raw_target, resolved_eidos_dir)
                                or ""
                            )
                    elif not is_abs_target and clean_no_prefix and not clean_no_prefix.startswith(".."):
                        norm_tok, esc_tok = normalize_repo_rel_path(
                            clean_no_prefix,
                            repo_root=resolved_eidos_dir,
                            reject_escaping_symlinks=(resolved_eidos_dir is not None),
                        )
                        if not esc_tok and norm_tok:
                            token_p = norm_tok
                    if token_p:
                        search_tokens.add(token_p)

                    resolved_id = ""
                    if resolved_cf is not None:
                        try:
                            doc = parse_spec_file(resolved_cf)
                            doc_id = str(doc.frontmatter.get("id") or "").strip()
                            if doc_id:
                                resolved_id = doc_id
                        except (OSError, ValueError) as exc:
                            _logger.debug("Skipping unreadable candidate spec %s: %s", resolved_cf, exc)
                    if not resolved_id and token_p:
                        inferred = infer_entity_type_from_path(token_p)
                        if inferred is not None and inferred[0] != "DLT-":
                            resolved_id = inferred[2]
                    if resolved_id:
                        targets.add(resolved_id)
                        primary_target = resolved_id
                        has_concrete_primary = True

                allowed_detail_prefixes: tuple[str, ...] = (
                    "CNT-",
                    "CMP-",
                    "CTR-",
                    "CAP-",
                    "POL-",
                    "DOM-",
                    "PER-",
                    "DS-",
                    "SCR-",
                    "UIC-",
                    "CLT-",
                    "FLOW-",
                    "INV-",
                )
                if has_concrete_primary:
                    primary_prefix = primary_target.split("-", 1)[0] + "-"
                    allowed_detail_prefixes = _child_prefixes_by_parent.get(primary_prefix, ())

                details = str(m.get("details", ""))
                for m_obj in re.finditer(r"\b([A-Z]{2,4}-[A-Z0-9_-]+)\b", details):
                    match = m_obj.group(1)
                    if (
                        match == primary_target
                        or match in non_removed_ids
                        or not allowed_detail_prefixes
                        or not any(match.startswith(p) for p in allowed_detail_prefixes)
                    ):
                        continue
                    preceding = details[max(0, m_obj.start() - 60) : m_obj.start()]
                    if _replacement_clause_re.search(preceding):
                        continue
                    targets.add(match)

        tombstone = fm.get("tombstone", {})
        if isinstance(tombstone, dict):
            extra_tokens = tombstone.get("search_tokens", [])
            if isinstance(extra_tokens, list):
                for token in extra_tokens:
                    if isinstance(token, str) and token.strip():
                        search_tokens.add(token.strip())

        return targets, search_tokens, tombstone if isinstance(tombstone, dict) else {}

    def _check_graph_integrity(
        self,
        targets: set[str],
        delta_id: str,
        index: Any = None,
    ) -> list[GraphViolation]:
        """Check SQLite knowledge graph for any active incoming edges pointing to deleted targets."""
        violations: list[GraphViolation] = []
        if index is None:
            index = get_architectural_index(repo_root=self.repo_root, eidos_dir=self.eidos_dir)
            index.sync()
        for target in targets:
            refs = index.get_incoming_references(target)
            for r in refs:
                src = r.get("source_id", "")
                if (
                    src == delta_id
                    or src.startswith(("DLT-", "EXP-", "MEM-"))
                    or r.get("type") in ("product/exploration", "agent/memory")
                    or r.get("rel_type") in ("anchors_entity", "promoted_to")
                    or src in targets
                ):
                    # Deltas, explorations, and co-removed targets are not living spec violations
                    continue
                violations.append(
                    GraphViolation(
                        source_id=src,
                        target_id=target,
                        rel_type=r.get("rel_type", "references"),
                        source_file=r.get("file_path", ""),
                        source_type=r.get("type", "unknown"),
                        message=f"Living spec '{src}' ({r.get('type')}) still has active '{r.get('rel_type')}' edge to removed entity '{target}'",
                    )
                )
        return violations

    @staticmethod
    def _compile_term_pattern(term: str) -> re.Pattern[str]:
        """Compile a word-bounded regex pattern for an entity ID or search token."""
        if re.match(r"^[A-Za-z0-9_-]+$", term):
            return re.compile(rf"(?<![A-Za-z0-9_-]){re.escape(term)}(?![A-Za-z0-9_-])")
        return re.compile(rf"(?<![A-Za-z0-9_]){re.escape(term)}(?![A-Za-z0-9_])")

    @staticmethod
    def _build_file_tokens_fts_query(all_terms: list[str]) -> tuple[str, bool]:
        """Build an FTS5 MATCH expression from target IDs and search tokens.

        Returns ``(fts_query, has_unindexed_short_term)``. Pure identifier terms
        (``[A-Za-z0-9_-]+``) match FTS5 ``tokenchars '-_'`` semantics directly;
        punctuated or short terms set ``has_unindexed_short_term=True`` so callers
        fall back to a full governed-file scan without missing hyphen-adjacent leaks.
        """
        clauses: list[str] = []
        has_short_term = False
        for term in all_terms:
            if not re.match(r"^[A-Za-z0-9_-]+$", term):
                has_short_term = True
            subtokens = list(
                dict.fromkeys(m.group(0).lower().replace('"', '""') for m in _FILE_TOKEN_RE.finditer(term))
            )
            if not subtokens:
                has_short_term = True
                continue
            if len(subtokens) == 1:
                clause = f'"{subtokens[0]}"'
            else:
                clause = "(" + " AND ".join(f'"{st}"' for st in subtokens) + ")"
            if clause not in clauses:
                clauses.append(clause)
        return " OR ".join(clauses), has_short_term

    def _eidos_rel_prefix(self) -> str:
        """Return the slash-terminated repo-relative prefix for ``self.eidos_dir`` (``""`` when ``eidos_dir == repo_root``)."""
        resolved_repo = _safe_resolve_or_none(self.repo_root)
        resolved_eidos = _safe_resolve_or_none(self.eidos_dir)
        if resolved_repo is not None and resolved_eidos is not None and resolved_eidos.is_relative_to(resolved_repo):
            if resolved_eidos == resolved_repo:
                return ""
            rel = resolved_eidos.relative_to(resolved_repo).as_posix().strip("/")
            if rel and rel != ".":
                return f"{rel}/"
        return "eidos/"

    @staticmethod
    def _is_under_eidos_prefix(rel_str: str, eidos_prefix: str) -> bool:
        """Return True when ``rel_str`` belongs to the spec root (handles empty prefix when ``eidos_dir == repo_root``)."""
        if eidos_prefix:
            return rel_str.startswith(eidos_prefix)
        return rel_str.lower().endswith(".md")

    def _scan_and_classify_references(
        self,
        targets: set[str],
        search_tokens: set[str],
        delta_file: Path,
        tombstone: dict[str, Any],
        index: Any = None,
    ) -> tuple[list[AuditFinding], list[AuditFinding]]:
        """Query index.db (file_tokens_fts & indexed_files) for governed candidate files and classify matches."""
        all_terms = sorted(targets | search_tokens)
        if not all_terms:
            return [], []

        if index is None:
            index = get_architectural_index(repo_root=self.repo_root, eidos_dir=self.eidos_dir)
            index.sync()

        conn = index._get_connection()

        # Pre-load entity (type, status) by file_path in O(1) from index.db
        entity_meta_by_file: dict[str, tuple[str, str]] = {}
        for row in conn.execute("SELECT file_path, type, status FROM entities WHERE type != 'invariant';").fetchall():
            fp = str(row["file_path"] or "").replace("\\", "/")
            if fp:
                entity_meta_by_file[fp] = (str(row["type"] or ""), str(row["status"] or "").strip().lower())

        compiled_terms = [(term, self._compile_term_pattern(term)) for term in all_terms]
        resolved_repo_root = _safe_resolve_or_none(self.repo_root)
        delta_resolved = _safe_resolve_or_none(delta_file) or delta_file
        delta_rel: Path | None = (
            delta_resolved.relative_to(resolved_repo_root)
            if (resolved_repo_root is not None and delta_resolved.is_relative_to(resolved_repo_root))
            else None
        )
        delta_rel_str = str(delta_rel).replace("\\", "/") if delta_rel is not None else ""
        eidos_prefix = self._eidos_rel_prefix()

        approved: list[AuditFinding] = []
        unacknowledged: list[AuditFinding] = []

        allowed_reasons = tombstone.get("allowed_reasons", []) if isinstance(tombstone, dict) else []

        candidate_map: dict[str, str] = {}
        fts_query, has_short_term = self._build_file_tokens_fts_query(all_terms)
        if fts_query and not has_short_term:
            for row in conn.execute(
                "SELECT rel_path, doc_type FROM file_tokens_fts WHERE tokens MATCH ? ORDER BY rel_path;",
                (fts_query,),
            ).fetchall():
                rel_s = str(row["rel_path"] or "").replace("\\", "/")
                if rel_s:
                    candidate_map[rel_s] = str(row["doc_type"] or "code/source")
        else:
            for row in conn.execute("SELECT rel_path, doc_type FROM indexed_files ORDER BY rel_path;").fetchall():
                rel_s = str(row["rel_path"] or "").replace("\\", "/")
                if rel_s:
                    candidate_map[rel_s] = str(row["doc_type"] or "code/source")

        if delta_rel is not None and delta_rel_str not in candidate_map and _safe_is_file(self.repo_root / delta_rel):
            candidate_map[delta_rel_str] = "delta/mutation"

        for entry in allowed_reasons:
            if isinstance(entry, dict) and resolved_repo_root is not None:
                raw_allowed = str(entry.get("path") or "").strip().replace("\\", "/")
                allowed_res = self._resolve_contained_non_symlink_file(
                    resolved_repo_root,
                    raw_allowed,
                    resolved_repo_root,
                    resolved_repo_root,
                )
                if allowed_res is not None:
                    allowed_p = allowed_res.relative_to(resolved_repo_root).as_posix()
                    if allowed_p and allowed_p not in candidate_map:
                        candidate_map[allowed_p] = (
                            "unknown"
                            if self._is_under_eidos_prefix(allowed_p, eidos_prefix)
                            else ("code/test" if is_polyglot_test_file(allowed_p) else "code/source")
                        )

        for rel_s in sorted(candidate_map):
            doc_type = candidate_map[rel_s]
            rel_p = Path(rel_s)
            if resolved_repo_root is None:
                continue
            fpath = self._resolve_contained_non_symlink_file(
                resolved_repo_root,
                rel_s,
                resolved_repo_root,
                resolved_repo_root,
            )
            if fpath is None:
                continue
            suffixes_lower = {s.lower() for s in fpath.suffixes}
            if fpath.suffix.lower() in self.IGNORE_EXTS or (suffixes_lower & self.IGNORE_EXTS):
                continue
            try:
                with open(fpath, encoding="utf-8", errors="ignore") as f:
                    lines = f.readlines()
            except OSError:
                continue

            for idx, line in enumerate(lines, 1):
                for term, term_re in compiled_terms:
                    if term_re.search(line):
                        finding = self._classify_occurrence(
                            rel_path=rel_p,
                            line_number=idx,
                            line_text=line.strip(),
                            matched_term=term,
                            delta_rel=delta_rel,
                            allowed_reasons=allowed_reasons,
                            prev_line=lines[idx - 2].strip() if idx > 1 else "",
                            doc_type=doc_type,
                            entity_meta_by_file=entity_meta_by_file,
                        )
                        if finding.is_approved:
                            approved.append(finding)
                        else:
                            unacknowledged.append(finding)

        return approved, unacknowledged

    def _classify_occurrence(
        self,
        rel_path: Path,
        line_number: int,
        line_text: str,
        matched_term: str,
        delta_rel: Path | None,
        allowed_reasons: list[dict[str, Any]],
        prev_line: str,
        doc_type: str = "",
        entity_meta_by_file: dict[str, tuple[str, str]] | None = None,
    ) -> AuditFinding:
        """Classify a single occurrence into approved (exempt) or unacknowledged (leak)."""
        rel_str = str(rel_path).replace("\\", "/")
        eidos_prefix = self._eidos_rel_prefix()

        # 1. Current SpecDelta being audited (exact repo-relative match only; never bare filename)
        if delta_rel is not None and rel_path == delta_rel:
            return AuditFinding(
                file_path=rel_str,
                line_number=line_number,
                matched_term=matched_term,
                line_snippet=line_text[:80],
                classification="self_delta",
                is_approved=True,
                reason="Current SpecDelta audit document",
                risk_level="low",
            )

        # 2. Historical Applied/Rejected Deltas, Explorations & Release Changelogs
        ent_meta = (entity_meta_by_file or {}).get(rel_str)
        is_historical_entity = False
        if ent_meta is not None:
            ent_type, ent_status = ent_meta
            if (
                ent_type == "product/exploration"
                or (ent_type == "delta/mutation" and ent_status in ("applied", "rejected"))
                or (ent_type == "agent/memory" and ent_status in ("archived", "promoted"))
            ):
                is_historical_entity = True
        elif (
            (rel_str.startswith(f"{eidos_prefix}deltas/") and self._is_delta_applied(rel_path))
            or rel_str.startswith(f"{eidos_prefix}explorations/")
            or rel_str.startswith(f"{eidos_prefix}memory/archive/")
        ):
            is_historical_entity = True

        if is_historical_entity or rel_path.name.lower() == "changelog.md":
            return AuditFinding(
                file_path=rel_str,
                line_number=line_number,
                matched_term=matched_term,
                line_snippet=line_text[:80],
                classification="historical_ledger",
                is_approved=True,
                reason="Historical applied/rejected SpecDelta, exploration spike, or changelog release ledger (immutable record)",
                risk_level="low",
            )

        # 3. Explicit Tombstone declarations in SpecDelta
        norm_rel = normalize_rel_path(rel_str, strip_leading_slash=False, strip_trailing_slash=True)
        for entry in allowed_reasons:
            if isinstance(entry, dict):
                allowed_p = normalize_rel_path(
                    str(entry.get("path") or ""), strip_leading_slash=False, strip_trailing_slash=True
                )
                pat = entry.get("pattern")
                if allowed_p and (norm_rel == allowed_p or norm_rel.startswith(f"{allowed_p}/")):
                    pat_str = str(pat) if pat else ""
                    pat_matches = _tombstone_pattern_matches(pat_str, matched_term, line_text)
                    if pat_matches:
                        return AuditFinding(
                            file_path=rel_str,
                            line_number=line_number,
                            matched_term=matched_term,
                            line_snippet=line_text[:80],
                            classification="tombstone_exempt",
                            is_approved=True,
                            reason=entry.get("reason", "Declared tombstone policy exception"),
                            risk_level="low",
                        )

        # 4. Inline Source Code Exemption Annotations (polyglot comment prefixes)
        if _INLINE_TOMBSTONE_EXEMPTION_RE.search(line_text) or _INLINE_TOMBSTONE_EXEMPTION_RE.search(prev_line):
            return AuditFinding(
                file_path=rel_str,
                line_number=line_number,
                matched_term=matched_term,
                line_snippet=line_text[:80],
                classification="tombstone_exempt",
                is_approved=True,
                reason="Inline source code exemption annotation",
                risk_level="low",
            )

        # 5. Tests in polyglot test suites
        if doc_type == "code/test" or rel_str.startswith("tests/") or is_polyglot_test_file(rel_str):
            # Check if this is audit/test tooling or inspecting the audit results
            if any(term in line_text for term in ("targets_audited", "audit_delta", "AuditEngine", "DeltaAuditResult")):
                return AuditFinding(
                    file_path=rel_str,
                    line_number=line_number,
                    matched_term=matched_term,
                    line_snippet=line_text[:80],
                    classification="negative_test",
                    is_approved=True,
                    reason="Test verifying audit engine behavior",
                    risk_level="low",
                )

            is_negative_assertion = False
            negative_patterns = (
                r"\bassert\s+not\b",
                r"\bassert\s+.*==\s*0\b",
                r"\bassert\s+.*is\s+False\b",
                r"\bassert\s+.*not\s+in\b",
                r"\bpytest\.raises\b",
                r"\btoThrow\b",
                r"\.rejects\b",
                r"\bshould_panic\b",
                r"\bassertFalse\b",
                r"\bassertNil\b",
                r"\bassert\.False\b",
            )
            for pat in negative_patterns:
                if re.search(pat, line_text):
                    is_negative_assertion = True
                    break

            if is_negative_assertion:
                return AuditFinding(
                    file_path=rel_str,
                    line_number=line_number,
                    matched_term=matched_term,
                    line_snippet=line_text[:80],
                    classification="negative_test",
                    is_approved=True,
                    reason="Negative regression test verifying non-existence",
                    risk_level="low",
                )

            if line_text.startswith(("#", '"""', "'''", "*", "//", "/*")):
                return AuditFinding(
                    file_path=rel_str,
                    line_number=line_number,
                    matched_term=matched_term,
                    line_snippet=line_text[:80],
                    classification="documentation_rationale",
                    is_approved=True,
                    reason="Test docstring or comment mentioning retired entity",
                    risk_level="low",
                )

        # 6. Uninstaller / Cleanup Routines (code/test files only — never active living specs)
        is_living_spec_file = self._is_under_eidos_prefix(rel_str, eidos_prefix) or bool(
            doc_type and doc_type not in ("code/source", "code/test")
        )
        cleanup_indicators = (
            "def _remove_",
            "def remove_",
            "def cleanup_",
            "unlink()",
            "rmdir()",
            "removed_",
            "_remove_project_",
        )
        if not is_living_spec_file and any(ind in line_text for ind in cleanup_indicators):
            return AuditFinding(
                file_path=rel_str,
                line_number=line_number,
                matched_term=matched_term,
                line_snippet=line_text[:80],
                classification="cleanup_routine",
                is_approved=True,
                reason="Uninstallation or backward-compatible cleanup routine",
                risk_level="low",
            )

        # 7. Documentation Rationale / Educational Context in non-spec Markdown docs (never active living specs)
        if not is_living_spec_file and (rel_str.startswith("docs/") or rel_path.suffix.lower() == ".md"):
            rationale_indicators = (
                "decommissioned",
                "deprecated",
                "retired",
                "sunset",
                "historically",
                "replaced by",
                "previously",
                "removed in",
                "optional",
            )
            line_lower = line_text.lower()
            if any(ind in line_lower for ind in rationale_indicators):
                return AuditFinding(
                    file_path=rel_str,
                    line_number=line_number,
                    matched_term=matched_term,
                    line_snippet=line_text[:80],
                    classification="documentation_rationale",
                    is_approved=True,
                    reason="Documentation explaining retirement or backward compatibility rationale",
                    risk_level="low",
                )

        # --- UNACKNOWLEDGED LEAKS ---

        # 8. Active Living Specification Leak (Highest Risk)
        if is_living_spec_file:
            return AuditFinding(
                file_path=rel_str,
                line_number=line_number,
                matched_term=matched_term,
                line_snippet=line_text[:80],
                classification="active_spec_leak",
                is_approved=False,
                reason=f"Living specification '{rel_str}' still references removed entity '{matched_term}'",
                risk_level="critical",
            )

        # 9. Active Code / Governed Container Source Leak
        return AuditFinding(
            file_path=rel_str,
            line_number=line_number,
            matched_term=matched_term,
            line_snippet=line_text[:80],
            classification="active_code_leak",
            is_approved=False,
            reason=f"Governed source or test file '{rel_str}' still references removed entity '{matched_term}'",
            risk_level="high",
        )

    def _is_delta_applied(self, delta_path: Path) -> bool:
        """Check if a SpecDelta file has status: applied or rejected in frontmatter."""
        try:
            full_p = self.repo_root / delta_path
            doc = parse_spec_file(full_p)
            return str(doc.frontmatter.get("status", "")).strip().lower() in ("applied", "rejected")
        except (OSError, ValueError) as exc:
            _logger.debug("Unable to inspect delta status for %s: %s", delta_path, exc)
            return False
