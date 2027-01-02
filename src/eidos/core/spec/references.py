"""Cross-reference, schema-reference, contained-path, and placement-invariant validation helpers."""

from __future__ import annotations

import contextlib
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from eidos.core.spec.models import (
    ENTITY_ID_PREFIXES,
    SpecDocument,
    ValidationReport,
    infer_entity_type_from_path,
    resolve_entity_prefix_meta,
)
from eidos.core.spec.parser import resolve_local_schema_ref
from eidos.core.workspace.config import CONFIG_FILENAME, _find_nearest_git_root
from eidos.core.workspace.project import (
    _has_symlink_loop,
    _safe_resolve_or_none,
    find_symlink_ancestor,
    resolve_spec_and_repo_roots,
)

_ID_PATTERN_PREFIX_RE = re.compile(r"^\^?([A-Z][A-Z0-9]*-)")
_ENTITY_ID_TOKEN_RE = re.compile(r"^[A-Z][A-Z0-9]*-[A-Z0-9][A-Z0-9_-]*$")
_DYNAMIC_ENTITY_ID_PREFIXES: set[str] = set(ENTITY_ID_PREFIXES)

_PROSE_FM_KEYS: frozenset[str] = frozenset(
    {
        "title",
        "description",
        "summary",
        "decision",
        "rationale",
        "rule",
        "motivation",
        "details",
        "option",
        "reason",
        "notes",
        "jtbd",
        "role",
        "goal",
        "pain_point",
        "action",
        "outcome",
        "trigger",
        "condition",
        "label",
        "privilege_model",
        "subject",
        "precondition",
        "untrusted_inputs",
        "controls",
        "threat",
        "delegated_to",
    }
)


def extract_prefixes_from_schema(schema: dict[str, Any]) -> set[str]:
    """Extract entity ID prefixes from a schema's top-level id.pattern and all x-eidos-ref annotations."""
    found: set[str] = set()
    if not isinstance(schema, dict):
        return found
    props = schema.get("properties")
    if isinstance(props, dict) and isinstance(props.get("id"), dict):
        pat = props["id"].get("pattern")
        if isinstance(pat, str):
            m = _ID_PATTERN_PREFIX_RE.match(pat.strip())
            if m:
                found.add(m.group(1).upper())

    def _walk(node: Any) -> None:
        if isinstance(node, dict):
            ref_meta = node.get("x-eidos-ref")
            if isinstance(ref_meta, dict):
                for p in ref_meta.get("prefixes") or ():
                    if isinstance(p, str) and p.strip():
                        found.add(p.strip().upper())
            for v in node.values():
                _walk(v)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(schema)
    return found


def is_entity_id(val: Any) -> bool:
    """Return True if val looks like a standardized Eidos entity ID."""
    if not isinstance(val, str):
        return False
    val_clean = val.strip()
    if not _ENTITY_ID_TOKEN_RE.fullmatch(val_clean):
        return False
    return any(val_clean.startswith(prefix) for prefix in _DYNAMIC_ENTITY_ID_PREFIXES)


def schema_error_key(doc_path: Path, root_dir: Path | None = None, repo_root: Path | None = None) -> str:
    """Return a repo-relative POSIX path key for ValidationReport.schema_errors."""
    eff_repo = (
        repo_root.resolve() if repo_root is not None else resolve_spec_and_repo_roots(root_dir, doc_path)[1].resolve()
    )
    if doc_path.is_symlink():
        try:
            return (doc_path.parent.resolve() / doc_path.name).relative_to(eff_repo).as_posix()
        except (ValueError, OSError, RuntimeError):
            pass
    try:
        return doc_path.resolve().relative_to(eff_repo).as_posix()
    except (ValueError, OSError, RuntimeError):
        return str(doc_path)


def _find_enclosing_git_root(path: Path) -> Path | None:
    """Return the nearest non-symlink enclosing ``.git`` ancestor of ``path``, or ``None``."""
    return _find_nearest_git_root(path)


def resolve_raw_config_roots(
    root_dir: Path,
    spec_root: Path,
    resolved_repo_root: Path,
) -> tuple[Path, Path]:
    """Map resolved ``(spec_root, resolved_repo_root)`` back to non-dereferenced paths for config symlink checks."""
    raw_root = root_dir if root_dir.is_absolute() else (Path.cwd() / root_dir)
    raw_spec_root = spec_root
    if _has_symlink_loop(raw_root):
        raw_spec_root = raw_root
    elif _safe_resolve_or_none(raw_root) == spec_root:
        if spec_root == resolved_repo_root:
            eidos_child = raw_root / "eidos"
            is_bad_eidos = False
            with contextlib.suppress(OSError):
                is_bad_eidos = eidos_child.is_symlink() and (_has_symlink_loop(eidos_child) or not eidos_child.exists())
            raw_spec_root = eidos_child if is_bad_eidos else raw_root
        else:
            raw_spec_root = raw_root
    else:
        matched_child = False
        for child_name in ("eidos", ".spec", "specs"):
            child_cand = raw_root / child_name
            if _safe_resolve_or_none(child_cand) == spec_root:
                raw_spec_root = child_cand
                matched_child = True
                break
        if not matched_child:
            for depth, anc in enumerate(raw_root.parents):
                if depth >= 8:
                    break
                if _safe_resolve_or_none(anc) == spec_root:
                    raw_spec_root = anc
                    break

    # Derive cand_repo from raw_spec_root first so valid symlinked mount parents above non-git repos
    # and valid symlinked git repo roots keep their repo_root boundary instead of walking above it.
    cand_repo: Path | None = None
    fallback_cand_repo: Path | None = None
    if _has_symlink_loop(raw_spec_root):
        is_direct_sym = False
        with contextlib.suppress(OSError):
            is_direct_sym = raw_spec_root.is_symlink()
        if is_direct_sym:
            cand_repo = raw_spec_root.parent
    elif spec_root == resolved_repo_root:
        if raw_spec_root != raw_root and _safe_resolve_or_none(raw_root) == resolved_repo_root:
            cand_repo = raw_root
        else:
            raw_is_sym = False
            raw_exists = False
            raw_has_git = False
            with contextlib.suppress(OSError):
                raw_is_sym = raw_spec_root.is_symlink()
                raw_exists = raw_spec_root.exists()
                raw_has_git = (raw_spec_root / ".git").exists()
            if (
                raw_is_sym
                and not raw_has_git
                and (not raw_exists or raw_spec_root.name in ("eidos", ".spec", "specs", "spec"))
            ):
                cand_repo = raw_spec_root.parent
            else:
                cand_repo = raw_spec_root
    elif spec_root.is_relative_to(resolved_repo_root):
        rel_depth = len(spec_root.relative_to(resolved_repo_root).parts)
        cand = raw_spec_root
        for _ in range(rel_depth):
            cand = cand.parent
        fallback_cand_repo = cand
        if _safe_resolve_or_none(cand) == resolved_repo_root:
            cand_repo = cand
    elif _safe_resolve_or_none(raw_root) == resolved_repo_root:
        cand_repo = raw_root

    if cand_repo is not None:
        # If cand_repo is not itself a .git root but sits inside an enclosing .git repo via an in-repo
        # symlinked ancestor (e.g. repo_anc/link_sub/eidos -> repo_anc/real_sub/eidos), anchor at enclosing .git.
        has_own_git = False
        with contextlib.suppress(OSError):
            has_own_git = (cand_repo / ".git").exists()
        if not has_own_git:
            enclosing_git = _find_enclosing_git_root(cand_repo)
            if (
                enclosing_git is not None
                and find_symlink_ancestor(raw_spec_root / CONFIG_FILENAME, repo_root=enclosing_git) is not None
            ):
                return raw_spec_root, enclosing_git
        return raw_spec_root, cand_repo

    # cand_repo did not resolve to resolved_repo_root (e.g. external symlink repo/eidos -> outside/eidos).
    # Check enclosing git root or derived candidate parent first before falling back to repo_root=None.
    enclosing_git = _find_enclosing_git_root(raw_spec_root)
    if (
        enclosing_git is not None
        and find_symlink_ancestor(raw_spec_root / CONFIG_FILENAME, repo_root=enclosing_git) is not None
    ):
        return raw_spec_root, enclosing_git
    if (
        fallback_cand_repo is not None
        and find_symlink_ancestor(raw_spec_root / CONFIG_FILENAME, repo_root=fallback_cand_repo) is not None
    ):
        return raw_spec_root, fallback_cand_repo

    sym_parent = find_symlink_ancestor(raw_spec_root / CONFIG_FILENAME, repo_root=None)
    if sym_parent is not None:
        return raw_spec_root, sym_parent.parent

    return raw_spec_root, resolved_repo_root


def resolve_contained_spec_ref(
    val: str,
    source_file: Path,
    root_dir: Path,
) -> tuple[Path | None, bool]:
    """Resolve a ``.md`` specification reference strictly inside ``repo_root`` without reading file contents.

    Returns ``(resolved_file, escaped_repo)``.
    """
    if "\x00" in val:
        return None, True

    spec_root, repo_root = resolve_spec_and_repo_roots(root_dir, source_file)
    resolved_repo = _safe_resolve_or_none(repo_root)
    if resolved_repo is None:
        return None, True

    raw_norm = val.replace("\\", "/")
    is_abs_or_anchored = (
        raw_norm.startswith("/")
        or val.startswith(("/", "\\"))
        or Path(val).is_absolute()
        or Path(raw_norm).is_absolute()
        or bool(Path(val).anchor)
        or bool(Path(raw_norm).anchor)
        or (len(raw_norm) >= 2 and raw_norm[0].isalpha() and raw_norm[1] == ":")
    )
    if is_abs_or_anchored:
        cand = Path(raw_norm)
        if not cand.is_absolute():
            return None, True
        resolved_cand = _safe_resolve_or_none(cand)
        if resolved_cand is None or not resolved_cand.is_relative_to(resolved_repo):
            return None, True
        return (resolved_cand if resolved_cand.is_file() else None), False

    bases = (source_file.parent, spec_root, root_dir, repo_root)
    has_parent_traversal = ".." in Path(raw_norm).parts
    escaped_existing = False
    all_escaped = True
    for base in bases:
        cand = base / raw_norm
        is_link = False
        with contextlib.suppress(OSError):
            is_link = cand.is_symlink()
        is_loop = _has_symlink_loop(cand)
        resolved_cand = None if is_loop else _safe_resolve_or_none(cand)
        is_inside = resolved_cand is not None and resolved_cand.is_relative_to(resolved_repo)
        if is_inside:
            all_escaped = False
            if resolved_cand.is_file():
                return resolved_cand, False
        else:
            cand_exists = False
            with contextlib.suppress(OSError):
                cand_exists = cand.exists()
            if is_link or is_loop or cand_exists:
                escaped_existing = True
                if not has_parent_traversal:
                    return None, True

    if escaped_existing or all_escaped:
        return None, True
    return None, False


def warn_if_deprecated_dependency(
    doc: SpecDocument,
    target_doc: SpecDocument,
    ref_val: str,
    field_path: str,
    report: ValidationReport,
    *,
    severity: str = "warn",
) -> None:
    """Report when an active living spec references a deprecated or retired entity according to severity."""
    if severity == "off":
        return
    if doc.doc_type in ("delta/mutation", "product/exploration", "agent/memory"):
        return
    if str(doc.model.status or "").strip().lower() != "active":
        return
    target_status = str(target_doc.model.status or "").strip().lower()
    if target_status not in ("deprecated", "retired"):
        return
    target_label = target_doc.doc_id or ref_val
    if severity == "error":
        err = (
            f"Deprecated dependency violation in {doc.file_path.name}: "
            f"active {doc.doc_type} '{doc.doc_id}' references {target_status} entity '{target_label}' in '{field_path}'"
        )
        if err not in report.broken_references:
            report.broken_references.append(err)
        return
    warn = (
        f"Deprecated dependency warning in {doc.file_path.name}: "
        f"active {doc.doc_type} '{doc.doc_id}' references {target_status} entity '{target_label}' in '{field_path}'"
    )
    if warn not in report.warnings:
        report.warnings.append(warn)


def index_catalog_and_sibling_entities(
    report: ValidationReport,
    root_dir: Path,
) -> tuple[set[str], dict[str, str], dict[str, SpecDocument]]:
    """Populate ``report.entity_index``, enforce global ID uniqueness, and seed sibling subdirectory IDs."""
    report.entity_index = {}
    for doc in report.documents:
        if isinstance(doc.doc_id, str) and doc.doc_id:
            if doc.doc_id in report.entity_index:
                prev_doc = report.entity_index[doc.doc_id]
                report.broken_references.append(
                    f"Duplicate entity ID '{doc.doc_id}' found in {doc.file_path.name} (already defined in {prev_doc.file_path.name})"
                )
            else:
                report.entity_index[doc.doc_id] = doc

    catalog_ids = set(report.entity_index.keys())
    entity_types: dict[str, str] = {
        doc_id: doc.doc_type
        for doc_id, doc in report.entity_index.items()
        if isinstance(doc.doc_type, str) and doc.doc_type
    }

    # Register embedded invariant IDs declared within documents in catalog_ids
    # and enforce global uniqueness across the catalog.
    inv_owners: dict[str, SpecDocument] = {}
    for doc in report.documents:
        if doc.frontmatter:
            for inv in doc.model.all_invariants():
                if not inv.id:
                    continue
                if inv.id in inv_owners or inv.id in catalog_ids:
                    prev_doc = inv_owners.get(inv.id) or report.entity_index.get(inv.id)
                    prev_name = prev_doc.file_path.name if prev_doc else doc.file_path.name
                    report.broken_references.append(
                        f"Duplicate entity ID '{inv.id}' found in {doc.file_path.name} (already defined in {prev_name})"
                    )
                else:
                    inv_owners[inv.id] = doc
                    catalog_ids.add(inv.id)
                    entity_types.setdefault(inv.id, "invariant")

    # Register embedded architectural decision IDs (DEC-*) and enforce global uniqueness across the catalog
    decision_owners: dict[str, SpecDocument] = {}
    for doc in report.documents:
        if not doc.frontmatter:
            continue
        for dec in doc.model.all_decisions():
            dec_id = dec.id
            if not dec_id:
                continue
            if dec_id in decision_owners or dec_id in catalog_ids:
                prev_doc = decision_owners.get(dec_id) or report.entity_index.get(dec_id)
                prev_name = prev_doc.file_path.name if prev_doc else doc.file_path.name
                msg = f"Duplicate entity ID '{dec_id}' found in {doc.file_path.name} (already defined in {prev_name})"
                if doc.doc_type == "delta/mutation" or (prev_doc is not None and prev_doc.doc_type == "delta/mutation"):
                    msg += (
                        " — Hint: record planned DEC-* decisions solely on the owning CNT-*/CMP-* specification "
                        "(not duplicated in the SpecDelta's decisions frontmatter)."
                    )
                report.broken_references.append(msg)
            else:
                decision_owners[dec_id] = doc
                catalog_ids.add(dec_id)
                entity_types[dec_id] = "tech/decision"

    # Enforce at most one tech/security singleton document per spec root and register
    # embedded TRUST-*/TB-*/OOS-* IDs in catalog_ids without altering report.entity_index.
    security_docs = [doc for doc in report.documents if doc.doc_type == "tech/security"]
    if len(security_docs) > 1:
        first_sec = security_docs[0]
        for extra_sec in security_docs[1:]:
            report.broken_references.append(
                f"INV-SECURITY-SPEC-SCHEMA-AND-SINGLETON violation: Multiple tech/security specifications found "
                f"({extra_sec.file_path.name} duplicates singleton {first_sec.file_path.name}); "
                f"at most one 'eidos/security.md' is permitted per spec root."
            )

    sec_sub_owners: dict[str, SpecDocument] = {}
    for doc in security_docs:
        sec_model = doc.model
        sub_entries: list[tuple[str, str]] = [
            *((t.id, "security_assumption") for t in sec_model.trusted if t.id),
            *((tb.id, "trust_boundary") for tb in sec_model.trust_boundaries if tb.id),
            *((oos.id, "out_of_scope_threat") for oos in sec_model.out_of_scope if oos.id),
        ]
        for sub_id, sub_kind in sub_entries:
            if sub_id in sec_sub_owners or sub_id in catalog_ids:
                prev_doc = sec_sub_owners.get(sub_id) or report.entity_index.get(sub_id)
                prev_name = prev_doc.file_path.name if prev_doc else doc.file_path.name
                msg = f"Duplicate entity ID '{sub_id}' found in {doc.file_path.name} (already defined in {prev_name})"
                if msg not in report.broken_references:
                    report.broken_references.append(msg)
            else:
                sec_sub_owners[sub_id] = doc
                catalog_ids.add(sub_id)
                entity_types.setdefault(sub_id, sub_kind)

    # When validating a subdirectory of an existing spec_root (eidos/domains), seed
    # catalog_ids and entity_types from sibling specs in spec_root so cross-directory
    # references do not falsely fail.
    spec_root, _ = resolve_spec_and_repo_roots(root_dir)
    resolved_root = _safe_resolve_or_none(root_dir)
    sibling_docs: dict[str, SpecDocument] = {}
    if (
        resolved_root is not None
        and spec_root != resolved_root
        and resolved_root.is_relative_to(spec_root)
        and ((spec_root / "system.md").is_file() or (spec_root / "architecture").is_dir())
    ):
        from eidos.core.index.graph.storage import get_cached_spec_document

        scanned_paths = {d.file_path.resolve() for d in report.documents}
        for ext_fp in sorted(spec_root.rglob("*.md")):
            if (
                ext_fp.name.lower() == "readme.md"
                or ext_fp.name.startswith("_")
                or ext_fp.is_symlink()
                or ext_fp.resolve() in scanned_paths
            ):
                continue
            with contextlib.suppress(OSError):
                ext_doc, _, _ = get_cached_spec_document(ext_fp)
                if ext_doc is None:
                    continue
                if isinstance(ext_doc.doc_id, str) and ext_doc.doc_id:
                    catalog_ids.add(ext_doc.doc_id)
                    sibling_docs.setdefault(ext_doc.doc_id, ext_doc)
                    if isinstance(ext_doc.doc_type, str) and ext_doc.doc_type:
                        entity_types.setdefault(ext_doc.doc_id, ext_doc.doc_type)
                for inv in ext_doc.model.all_invariants():
                    if inv.id:
                        catalog_ids.add(inv.id)
                        entity_types.setdefault(inv.id, "invariant")
                if ext_doc.doc_type == "tech/security":
                    if security_docs:
                        for extra_sec in security_docs:
                            msg = (
                                f"INV-SECURITY-SPEC-SCHEMA-AND-SINGLETON violation: Multiple tech/security "
                                f"specifications found ({extra_sec.file_path.name} duplicates singleton "
                                f"{ext_doc.file_path.name}); at most one 'eidos/security.md' is permitted per spec root."
                            )
                            if msg not in report.broken_references:
                                report.broken_references.append(msg)
                    ext_model = ext_doc.model
                    for sub_id, sub_kind in (
                        *((t.id, "security_assumption") for t in ext_model.trusted if t.id),
                        *((tb.id, "trust_boundary") for tb in ext_model.trust_boundaries if tb.id),
                        *((oos.id, "out_of_scope_threat") for oos in ext_model.out_of_scope if oos.id),
                    ):
                        catalog_ids.add(sub_id)
                        entity_types.setdefault(sub_id, sub_kind)

    return catalog_ids, entity_types, sibling_docs


def _is_delta_spec_ref_exempt(doc_type: str | None, fm: dict[str, Any] | None, ref_val: str) -> bool:
    """Return True when a missing ``.md`` reference inside a SpecDelta is exempt from broken-reference checks."""
    if doc_type != "delta/mutation":
        return False
    fm_dict = fm if isinstance(fm, dict) else {}
    delta_status = str(fm_dict.get("status") or "").strip().lower()
    if delta_status in ("applied", "rejected"):
        return True
    for mut in fm_dict.get("mutations") or []:
        if not isinstance(mut, dict):
            continue
        op = str(mut.get("operation") or "").strip().lower()
        if op in ("add", "remove") and str(mut.get("target") or "").strip() == ref_val:
            return True
    return False


def check_eidos_ref(
    ref_meta: dict[str, Any],
    raw_val: str,
    field_path: str,
    doc: SpecDocument,
    catalog_ids: set[str],
    report: ValidationReport,
    entity_types: dict[str, str] | None = None,
    root_dir: Path | None = None,
    *,
    entity_id_prefixes: tuple[str, ...] = ENTITY_ID_PREFIXES,
    sibling_entity_docs: dict[str, SpecDocument] | None = None,
    deprecated_severity: str = "warn",
) -> None:
    """Check a single string reference against x-eidos-ref metadata."""
    val = raw_val.strip()
    if not val:
        return
    if val.lower().endswith(".md"):
        if root_dir is not None:
            resolved_cand, escaped_repo = resolve_contained_spec_ref(val, doc.file_path, root_dir)
            if escaped_repo:
                msg = f"Broken reference in {doc.file_path.name}: '{val}' resolves outside repository root"
                if msg not in report.broken_references:
                    report.broken_references.append(msg)
                return
            if resolved_cand is None:
                if not _is_delta_spec_ref_exempt(doc.doc_type, doc.frontmatter, val):
                    msg = f"Broken reference in {doc.file_path.name}: cannot locate '{val}'"
                    if msg not in report.broken_references:
                        report.broken_references.append(msg)
                return
            target_types = tuple(str(t) for t in (ref_meta.get("target_types") or ()))
            if target_types and resolved_cand is not None:
                from eidos.core.index.graph.storage import get_cached_spec_document

                ref_doc, _, _ = get_cached_spec_document(resolved_cand)
                actual_type = ref_doc.doc_type if ref_doc is not None else None
                if actual_type and actual_type not in target_types:
                    label = ref_meta.get("entity_label") or "entity"
                    expected_types = ", ".join(target_types)
                    report.broken_references.append(
                        f"Invalid entity reference type in {doc.file_path.name}: "
                        f"{label} '{val}' in {field_path} has type '{actual_type}', expected {expected_types}"
                    )
                elif ref_doc is not None:
                    warn_if_deprecated_dependency(
                        doc,
                        ref_doc,
                        val,
                        field_path,
                        report,
                        severity=deprecated_severity,
                    )
        return

    prefixes = tuple(str(p).upper() for p in (ref_meta.get("prefixes") or ()))
    target_types = tuple(str(t) for t in (ref_meta.get("target_types") or ()))
    allow_non_id = bool(ref_meta.get("allow_non_id_string", False))
    is_id_token = bool(_ENTITY_ID_TOKEN_RE.fullmatch(val))
    matches_id = is_id_token and (
        is_entity_id(val) or val.startswith(entity_id_prefixes) or (bool(prefixes) and val.startswith(prefixes))
    )

    if allow_non_id and not matches_id:
        return
    if not allow_non_id and not matches_id and ("/" in val or " " in val):
        return

    if matches_id and prefixes and not val.startswith(prefixes):
        label = ref_meta.get("entity_label") or "entity"
        expected_prefixes = ", ".join(prefixes)
        actual_type = (entity_types or {}).get(val)
        type_detail = f" (type '{actual_type}')" if actual_type else ""
        report.broken_references.append(
            f"Invalid entity reference type in {doc.file_path.name}: "
            f"{label} '{val}'{type_detail} in {field_path} must start with {expected_prefixes}"
        )
        return

    if val not in catalog_ids:
        if doc.doc_type == "delta/mutation":
            fm = doc.frontmatter or {}
            delta_status = str(fm.get("status") or "").strip().lower()
            if delta_status in ("applied", "rejected"):
                return
            exempt_targets: set[str] = set()
            for mut in fm.get("mutations") or []:
                if not isinstance(mut, dict):
                    continue
                op = str(mut.get("operation") or "").strip().lower()
                if op in ("add", "remove") and mut.get("target"):
                    exempt_targets.add(str(mut["target"]).strip())
            if val in exempt_targets:
                return

        rule_id = ref_meta.get("rule_id") or (
            "INV-COMPONENT-CONTAINER-AFFINITY"
            if doc.doc_type == "tech/component" and field_path == "container"
            else None
        )
        label = ref_meta.get("entity_label")
        if rule_id:
            report.broken_references.append(
                f"{rule_id} violation in {doc.file_path.name}: "
                f"Component '{doc.doc_id}' references {label or 'entity'} '{val}' which does not exist in catalog"
            )
        elif label:
            report.broken_references.append(
                f"Broken entity reference in {doc.file_path.name}: "
                f"{label} '{val}' in {field_path} does not exist in catalog"
            )
        else:
            report.broken_references.append(
                f"Broken entity reference in {doc.file_path.name}: "
                f"'{val}' referenced in {field_path} does not exist in catalog"
            )
        return

    actual_type = (entity_types or {}).get(val)
    if target_types and actual_type and actual_type not in target_types:
        label = ref_meta.get("entity_label") or "entity"
        expected_types = ", ".join(target_types)
        report.broken_references.append(
            f"Invalid entity reference type in {doc.file_path.name}: "
            f"{label} '{val}' in {field_path} has type '{actual_type}', expected {expected_types}"
        )
        return

    if actual_type and field_path == "mutations.target":
        p_meta = resolve_entity_prefix_meta(val)
        if p_meta is not None and actual_type != p_meta[2]:
            label = ref_meta.get("entity_label") or "entity"
            report.broken_references.append(
                f"Invalid entity reference type in {doc.file_path.name}: "
                f"{label} '{val}' in {field_path} has type '{actual_type}', expected {p_meta[2]}"
            )
            return

    target_doc = report.entity_index.get(val) or (sibling_entity_docs or {}).get(val)
    if target_doc is not None:
        warn_if_deprecated_dependency(
            doc,
            target_doc,
            val,
            field_path,
            report,
            severity=deprecated_severity,
        )


def validate_schema_references(
    schema_node: dict[str, Any],
    value: Any,
    field_path: str,
    doc: SpecDocument,
    catalog_ids: set[str],
    report: ValidationReport,
    entity_types: dict[str, str] | None = None,
    root_dir: Path | None = None,
    *,
    resolve_schema_fn: Callable[[SpecDocument], dict[str, Any] | None],
    entity_id_prefixes: tuple[str, ...] = ENTITY_ID_PREFIXES,
    sibling_entity_docs: dict[str, SpecDocument] | None = None,
    deprecated_severity: str = "warn",
) -> None:
    """Recursively walk schema and frontmatter to enforce x-eidos-ref reference rules."""
    if value is None or not isinstance(schema_node, dict):
        return

    if "$ref" in schema_node:
        if str(schema_node["$ref"]).startswith("#/$defs/"):
            root_schema = resolve_schema_fn(doc) or {}
            defs = root_schema.get("$defs")
            if isinstance(defs, dict):
                merged_node = resolve_local_schema_ref(schema_node, defs)
                if "$ref" not in merged_node:
                    validate_schema_references(
                        merged_node,
                        value,
                        field_path,
                        doc,
                        catalog_ids,
                        report,
                        entity_types,
                        root_dir=root_dir,
                        resolve_schema_fn=resolve_schema_fn,
                        entity_id_prefixes=entity_id_prefixes,
                        sibling_entity_docs=sibling_entity_docs,
                        deprecated_severity=deprecated_severity,
                    )
        return

    ref_meta = schema_node.get("x-eidos-ref")
    if isinstance(ref_meta, dict):
        if isinstance(value, str):
            check_eidos_ref(
                ref_meta,
                value,
                field_path,
                doc,
                catalog_ids,
                report,
                entity_types,
                root_dir=root_dir,
                entity_id_prefixes=entity_id_prefixes,
                sibling_entity_docs=sibling_entity_docs,
                deprecated_severity=deprecated_severity,
            )
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, str):
                    check_eidos_ref(
                        ref_meta,
                        item,
                        field_path,
                        doc,
                        catalog_ids,
                        report,
                        entity_types,
                        root_dir=root_dir,
                        entity_id_prefixes=entity_id_prefixes,
                        sibling_entity_docs=sibling_entity_docs,
                        deprecated_severity=deprecated_severity,
                    )

    if isinstance(value, str):
        for combiner in ("oneOf", "anyOf", "allOf"):
            for branch in schema_node.get(combiner, []) or []:
                if isinstance(branch, dict):
                    validate_schema_references(
                        branch,
                        value,
                        field_path,
                        doc,
                        catalog_ids,
                        report,
                        entity_types,
                        root_dir=root_dir,
                        resolve_schema_fn=resolve_schema_fn,
                        entity_id_prefixes=entity_id_prefixes,
                        sibling_entity_docs=sibling_entity_docs,
                        deprecated_severity=deprecated_severity,
                    )
    elif isinstance(value, dict):
        props = schema_node.get("properties")
        if isinstance(props, dict):
            for prop_key, prop_val in value.items():
                if prop_key in props:
                    sub_path = f"{field_path}.{prop_key}" if field_path else prop_key
                    validate_schema_references(
                        props[prop_key],
                        prop_val,
                        sub_path,
                        doc,
                        catalog_ids,
                        report,
                        entity_types,
                        root_dir=root_dir,
                        resolve_schema_fn=resolve_schema_fn,
                        entity_id_prefixes=entity_id_prefixes,
                        sibling_entity_docs=sibling_entity_docs,
                        deprecated_severity=deprecated_severity,
                    )
        for combiner in ("oneOf", "anyOf", "allOf"):
            for branch in schema_node.get(combiner, []) or []:
                if isinstance(branch, dict):
                    if "$ref" in branch:
                        validate_schema_references(
                            branch,
                            value,
                            field_path,
                            doc,
                            catalog_ids,
                            report,
                            entity_types,
                            root_dir=root_dir,
                            resolve_schema_fn=resolve_schema_fn,
                            entity_id_prefixes=entity_id_prefixes,
                            sibling_entity_docs=sibling_entity_docs,
                            deprecated_severity=deprecated_severity,
                        )
                    elif isinstance(branch.get("properties"), dict):
                        for prop_key, prop_val in value.items():
                            if prop_key in branch["properties"]:
                                sub_path = f"{field_path}.{prop_key}" if field_path else prop_key
                                validate_schema_references(
                                    branch["properties"][prop_key],
                                    prop_val,
                                    sub_path,
                                    doc,
                                    catalog_ids,
                                    report,
                                    entity_types,
                                    root_dir=root_dir,
                                    resolve_schema_fn=resolve_schema_fn,
                                    entity_id_prefixes=entity_id_prefixes,
                                    sibling_entity_docs=sibling_entity_docs,
                                    deprecated_severity=deprecated_severity,
                                )
    elif isinstance(value, list):
        items_schema = schema_node.get("items")
        if isinstance(items_schema, dict):
            for item in value:
                validate_schema_references(
                    items_schema,
                    item,
                    field_path,
                    doc,
                    catalog_ids,
                    report,
                    entity_types,
                    root_dir=root_dir,
                    resolve_schema_fn=resolve_schema_fn,
                    entity_id_prefixes=entity_id_prefixes,
                    sibling_entity_docs=sibling_entity_docs,
                    deprecated_severity=deprecated_severity,
                )
        for combiner in ("oneOf", "anyOf", "allOf"):
            for branch in schema_node.get(combiner, []) or []:
                if isinstance(branch, dict) and ("$ref" in branch or "items" in branch or "x-eidos-ref" in branch):
                    validate_schema_references(
                        branch,
                        value,
                        field_path,
                        doc,
                        catalog_ids,
                        report,
                        entity_types,
                        root_dir=root_dir,
                        resolve_schema_fn=resolve_schema_fn,
                        entity_id_prefixes=entity_id_prefixes,
                        sibling_entity_docs=sibling_entity_docs,
                        deprecated_severity=deprecated_severity,
                    )


def validate_architectural_invariants(
    doc: SpecDocument,
    fm: dict[str, Any],
    report: ValidationReport | None = None,
    root_dir: Path | None = None,
    resolved_repo_root: Path | None = None,
) -> None:
    """Enforce structural boundary invariants across contracts, dedicated components, screens, memories, and SpecDeltas."""

    def _record_err(msg: str) -> None:
        if msg not in doc.errors:
            doc.errors.append(msg)
        if report is not None:
            err_key = schema_error_key(
                doc.file_path,
                root_dir=root_dir,
                repo_root=resolved_repo_root,
            )
            bucket = report.schema_errors.setdefault(err_key, [])
            if msg not in bucket:
                bucket.append(msg)

    dtype = doc.doc_type
    if dtype == "delta/mutation":
        is_md_doc = doc.file_path.suffix.lower() == ".md"
        res_spec_root: Path | None = None
        res_repo_root: Path | None = None
        res_doc_parent: Path | None = None
        res_git_root: Path | None = None
        if is_md_doc:
            spec_root, repo_root = resolve_spec_and_repo_roots(root_dir, doc.file_path)
            res_spec_root = _safe_resolve_or_none(spec_root)
            res_repo_root = _safe_resolve_or_none(repo_root)
            res_doc_parent = _safe_resolve_or_none(doc.file_path.parent)
            if res_spec_root is not None:
                git_root = _find_nearest_git_root(res_spec_root)
                res_git_root = _safe_resolve_or_none(git_root) if git_root is not None else None
        for mut in fm.get("mutations") or []:
            if not isinstance(mut, dict):
                continue
            op_val = str(mut.get("operation") or "").strip().lower()
            target_val = str(mut.get("target") or "").strip()
            if not op_val or not target_val:
                continue
            target_upper = target_val.upper()
            effective_target_upper = target_upper
            if target_upper.endswith(".MD"):
                inferred = None
                clean_tgt = target_val.replace("\\", "/")
                if is_md_doc and res_spec_root is not None:
                    base_dirs: tuple[Path | None, ...] = (
                        (res_doc_parent,)
                        if clean_tgt.startswith(("../", "./"))
                        else (res_repo_root, resolved_repo_root, res_git_root, res_spec_root)
                    )
                    for base_dir in base_dirs:
                        if base_dir is None:
                            continue
                        norm_cand = Path(os.path.normpath(str(base_dir / clean_tgt)))
                        if norm_cand.is_relative_to(res_spec_root):
                            rel_to_spec = norm_cand.relative_to(res_spec_root).as_posix()
                            if rel_to_spec:
                                inferred = infer_entity_type_from_path(rel_to_spec)
                            break
                if inferred is None and not (is_md_doc and res_spec_root is not None and clean_tgt.startswith("../")):
                    inferred = infer_entity_type_from_path(target_val)
                    if inferred is None and is_md_doc and res_spec_root is None:
                        inferred = infer_entity_type_from_path(os.path.normpath(str(doc.file_path.parent / clean_tgt)))
                if inferred is not None:
                    effective_target_upper = inferred[2]
            if op_val == "deprecate" and effective_target_upper.startswith("INV-"):
                _record_err(
                    f"Invalid composable mutation in {doc.file_path.name}: "
                    f"operation 'deprecate' is not supported for INV-* targets (got '{target_val}')."
                )
            elif op_val in ("remove", "deprecate") and effective_target_upper.startswith("SEC-"):
                _record_err(
                    f"Invalid composable mutation in {doc.file_path.name}: "
                    f"operation '{op_val}' is not supported for singleton tech/security targets (got '{target_val}')."
                )
    elif dtype == "tech/security":
        if doc.file_path.suffix.lower() == ".md" and root_dir is not None:
            spec_root, _ = resolve_spec_and_repo_roots(root_dir, doc.file_path)
            res_doc = doc.file_path.resolve()
            res_spec_root = spec_root.resolve()
            if res_doc.is_relative_to(res_spec_root):
                rel_to_spec = tuple(p.lower() for p in res_doc.relative_to(res_spec_root).parts)
                if rel_to_spec != ("security.md",):
                    _record_err(
                        f"INV-SECURITY-SPEC-SCHEMA-AND-SINGLETON violation: Security scope specification "
                        f"'{doc.doc_id}' (tech/security) must reside at singleton root 'eidos/security.md' "
                        f"(got '{'/'.join(rel_to_spec)}')."
                    )
        seen_sec_ids: set[str] = set()
        for section_key in ("trusted", "trust_boundaries", "out_of_scope"):
            items = fm.get(section_key)
            for item in items if isinstance(items, list) else ():
                sub_id = str(item.get("id") or "").strip() if isinstance(item, dict) else ""
                if not sub_id:
                    continue
                if sub_id in seen_sec_ids:
                    _record_err(
                        f"Duplicate security scope identifier '{sub_id}' in {doc.file_path.name} ({section_key})."
                    )
                else:
                    seen_sec_ids.add(sub_id)
    elif dtype == "tech/contract":
        owning_ref = str(fm.get("container") or "").strip()
        if owning_ref:
            ref_upper = owning_ref.upper()
            is_cmp_ref = ref_upper.startswith("CMP-") or (
                ref_upper.endswith(".MD")
                and (
                    Path(owning_ref).stem.upper().startswith("CMP-")
                    or "components" in [p.lower() for p in Path(owning_ref.replace("\\", "/")).parts]
                )
            )
            if is_cmp_ref:
                _record_err(
                    f"INV-INTERFACE-BOUNDARY-GOVERNANCE violation: Contract '{doc.doc_id}' specifies in-process component '{owning_ref}' as owner. "
                    f"Boundary Protocol Contracts (CTR-*) must be owned by a Container (CNT-*)."
                )
    elif dtype == "tech/component":
        if doc.file_path.suffix.lower() == ".md":
            spec_root, _repo_root = resolve_spec_and_repo_roots(root_dir, doc.file_path)
            res_doc = doc.file_path.resolve()
            try:
                rel_to_spec = tuple(p.lower() for p in res_doc.relative_to(spec_root.resolve()).parts)
            except ValueError:
                rel_to_spec = ()

            is_centralized = (
                len(rel_to_spec) >= 2 and rel_to_spec[0] == "architecture" and rel_to_spec[1] == "components"
            )
            if not is_centralized:
                _record_err(
                    f"INV-COMPONENT-CENTRALIZATION-MANDATE violation: Component manifest '{doc.doc_id}' must reside "
                    f"centrally in 'eidos/architecture/components/'. Eidos specifications must never be placed inside source code directories."
                )

        if fm.get("contracts"):
            _record_err(
                f"INV-INTERFACE-BOUNDARY-GOVERNANCE violation: Component '{doc.doc_id}' cannot declare boundary protocol contracts. "
                f"Boundary contracts (CTR-*) must be declared on a Container (CNT-*)."
            )
    elif dtype == "design/screen" and doc.file_path.suffix.lower() == ".md":
        spec_root, _ = resolve_spec_and_repo_roots(root_dir, doc.file_path)
        res_doc = doc.file_path.resolve()
        res_spec_root = spec_root.resolve()
        in_authoritative_spec_root = False
        rel_to_spec: tuple[str, ...] = ()
        if root_dir is not None or res_spec_root != res_doc.parent:
            try:
                rel_to_spec = tuple(p.lower() for p in res_doc.relative_to(res_spec_root).parts)
                in_authoritative_spec_root = True
            except ValueError:
                rel_to_spec = ()
        if not in_authoritative_spec_root:
            lower_parts = tuple(p.lower() for p in res_doc.parts)
            if "design" in lower_parts:
                design_idx = len(lower_parts) - 1 - lower_parts[::-1].index("design")
                if design_idx == 0 or lower_parts[design_idx - 1] not in ("domains", "archive", "deltas", "memory"):
                    rel_to_spec = lower_parts[design_idx:]
        is_client_scoped = (
            len(rel_to_spec) >= 5
            and rel_to_spec[0] == "design"
            and rel_to_spec[1] == "clients"
            and bool(rel_to_spec[2])
            and rel_to_spec[3] == "screens"
        )
        if not is_client_scoped:
            _record_err(
                f"INV-DESIGN-SCREEN-CLIENT-OWNERSHIP violation: Screen manifest '{doc.doc_id}' must reside "
                f"under 'eidos/design/clients/<client>/screens/<screen>.md'."
            )
    elif dtype == "agent/memory" and doc.file_path.suffix.lower() == ".md" and root_dir is not None:
        spec_root, _ = resolve_spec_and_repo_roots(root_dir, doc.file_path)
        res_doc = doc.file_path.resolve()
        res_spec_root = spec_root.resolve()
        if res_doc.is_relative_to(res_spec_root):
            rel_to_spec = tuple(p.lower() for p in res_doc.relative_to(res_spec_root).parts)
            if not rel_to_spec or rel_to_spec[0] != "memory":
                _record_err(
                    f"Team memory '{doc.doc_id}' (agent/memory) must reside under 'eidos/memory/' "
                    f"(or 'eidos/memory/archive/')."
                )


_NON_SPEC_PATH_FM_KEYS: frozenset[str] = frozenset(
    {
        "source_path",
        "package_path",
        "specification_file",
        "test_binding",
        "manifest",
        "external_references",
    }
)


def check_dict_references(
    val: Any,
    source_file: Path,
    root_dir: Path,
    report: ValidationReport,
    doc_type: str | None = None,
    _root_fm: dict[str, Any] | None = None,
) -> None:
    """Recursively check string fields ending in .md to verify they exist inside the repository."""
    if _root_fm is None and isinstance(val, dict):
        _root_fm = val
    if doc_type is None and isinstance(val, dict):
        raw_type = str(val.get("type") or "").strip()
        if raw_type in ("delta/mutation", "agent/memory"):
            doc_type = raw_type
    eff_doc_type = doc_type if doc_type is not None else ""
    if eff_doc_type == "agent/memory":
        return
    is_delta = eff_doc_type == "delta/mutation"
    if isinstance(val, dict):
        for k, v in val.items():
            if k in _PROSE_FM_KEYS or k in _NON_SPEC_PATH_FM_KEYS:
                continue
            if is_delta:
                if k in ("tombstone", "expect"):
                    continue
                if k == "mutations":
                    if isinstance(v, list):
                        for mut in v:
                            if isinstance(mut, dict):
                                op = str(mut.get("operation") or "").strip().lower()
                                for mk, mv in mut.items():
                                    if mk in ("expect", "details"):
                                        continue
                                    if op not in ("modify", "deprecate"):
                                        continue
                                    check_dict_references(
                                        mv, source_file, root_dir, report, doc_type=eff_doc_type, _root_fm=_root_fm
                                    )
                            else:
                                check_dict_references(
                                    mut, source_file, root_dir, report, doc_type=eff_doc_type, _root_fm=_root_fm
                                )
                    continue
            check_dict_references(v, source_file, root_dir, report, doc_type=eff_doc_type, _root_fm=_root_fm)
    elif isinstance(val, list):
        for item in val:
            check_dict_references(item, source_file, root_dir, report, doc_type=eff_doc_type, _root_fm=_root_fm)
    elif isinstance(val, str) and val.lower().endswith(".md") and not any(ch.isspace() for ch in val):
        resolved_cand, escaped_repo = resolve_contained_spec_ref(val, source_file, root_dir)
        if escaped_repo:
            msg = f"Broken reference in {source_file.name}: '{val}' resolves outside repository root"
            if msg not in report.broken_references:
                report.broken_references.append(msg)
        elif resolved_cand is None and not _is_delta_spec_ref_exempt(eff_doc_type, _root_fm, val):
            msg = f"Broken reference in {source_file.name}: cannot locate '{val}'"
            if msg not in report.broken_references:
                report.broken_references.append(msg)
