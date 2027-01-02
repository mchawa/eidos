"""Lifecycle management, blueprint scaffolding, and deletion for Eidos living specifications (CMP-LIFECYCLE-SCAFFOLDER)."""

import contextlib
import os
import re
import warnings
from pathlib import Path
from typing import Any

import orjson

from eidos.core.lifecycle.blueprint_discovery import (
    _CANONICAL_SQL_SCHEMA_RE as _CANONICAL_SQL_SCHEMA_RE,
)
from eidos.core.lifecycle.blueprint_discovery import (
    _detect_contract_protocol as _detect_contract_protocol,
)
from eidos.core.lifecycle.blueprint_discovery import (
    _has_modern_http_route_hint as _has_modern_http_route_hint,
)
from eidos.core.lifecycle.blueprint_discovery import (
    _inspect_manifest_container as _inspect_manifest_container,
)
from eidos.core.lifecycle.blueprint_discovery import (
    _is_contract_target_mapped as _is_contract_target_mapped,
)
from eidos.core.lifecycle.blueprint_discovery import (
    _is_path_covered_by_contract_patterns as _is_path_covered_by_contract_patterns,
)
from eidos.core.lifecycle.blueprint_discovery import (
    _is_source_path_mapped as _is_source_path_mapped,
)
from eidos.core.lifecycle.blueprint_discovery import (
    _preferred_source_path as _preferred_source_path,
)
from eidos.core.lifecycle.blueprint_discovery import (
    _rel_dir_str as _rel_dir_str,
)
from eidos.core.lifecycle.blueprint_discovery import (
    _rest_contract_label as _rest_contract_label,
)
from eidos.core.lifecycle.blueprint_discovery import (
    _scan_live_specs_by_id as _scan_live_specs_by_id,
)
from eidos.core.lifecycle.blueprint_discovery import (
    _slugify_entity_id as _slugify_entity_id,
)
from eidos.core.lifecycle.blueprint_discovery import (
    discover_repository_blueprint as discover_repository_blueprint,
)
from eidos.core.lifecycle.catalog import (
    VALID_SPEC_TYPES,
    _render_spec,
    _single_line,
    find_spec_by_id_or_path,
    normalize_id,
    unlink_spec_with_ref_check_and_prune_parent,
)
from eidos.core.lifecycle.design_engine import (
    DESIGN_SPEC_KEYS,
    _default_tokens_payload,
    _validate_design_doc_id,
    build_design_spec,
)
from eidos.core.lifecycle.spec_schema_info import (
    _derive_short_type as _derive_short_type,
)
from eidos.core.lifecycle.spec_schema_info import (
    _describe_property_schema as _describe_property_schema,
)
from eidos.core.lifecycle.spec_schema_info import (
    _example_id_for_prefix as _example_id_for_prefix,
)
from eidos.core.lifecycle.spec_schema_info import (
    _extract_id_prefix as _extract_id_prefix,
)
from eidos.core.lifecycle.spec_schema_info import (
    _resolve_schema_node as _resolve_schema_node,
)
from eidos.core.lifecycle.spec_schema_info import (
    _synthesize_example_value as _synthesize_example_value,
)
from eidos.core.lifecycle.spec_schema_info import (
    get_spec_schema_info as get_spec_schema_info,
)
from eidos.core.spec.parser import _parse_spec_content, parse_spec_file
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.assets import render_spec_template
from eidos.core.workspace.config import _find_nearest_git_root
from eidos.core.workspace.project import (
    _safe_resolve_or_none,
)
from eidos.core.workspace.safe_fs import safe_mkdir, safe_unlink, safe_write_text
from eidos.core.workspace.workspace_context import find_symlink_ancestor, validate_contained_path


def _validate_scaffold_entity_id(raw_id: str, doc_id: str) -> None:
    """Reject path traversal, control chars, malformed IDs, and empty post-prefix slugs before computing paths."""
    raw_str = str(raw_id or "")
    if (
        not raw_str.strip()
        or any(sep in raw_str for sep in ("/", "\\", "\x00"))
        or ".." in raw_str
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_str)
    ):
        raise ValueError(
            f"Invalid specification identifier '{raw_id}': must not contain path separators, '..', or control characters."
        )
    _validate_design_doc_id(doc_id)


def _strip_type_prefix(slug: str, prefix: str) -> str:
    """Strip a redundant entity-type prefix from a filename slug unless the remaining stem is empty or purely numeric."""
    stripped = slug.removeprefix(prefix)
    return stripped if (stripped and not stripped.isdigit()) else slug


def create_spec(
    eidos_dir: Path,
    doc_type_key: str,
    raw_id: str,
    title: str,
    *,
    client: str | None = None,
    design_system: str | None = None,
    require_existing_parent: bool = False,
) -> Path:
    """Scaffold a minimal, schema-valid living specification blueprint across the 16 living specification types.

    SpecDeltas (DLT-*) are rejected here and must be created via ``create_delta`` / ``eidos delta create``.
    """
    type_key = doc_type_key.strip().lower().replace("_", "/")
    if type_key in ("delta", "mutation", "delta/mutation"):
        raise ValueError(
            "SpecDeltas (DLT-*) cannot be created via 'eidos spec create'. Use 'eidos delta create' instead."
        )
    if type_key in ("memory", "agent/memory", "agent-memory", "agent\\memory"):
        raise ValueError(
            "Team memories (MEM-*) cannot be created via 'eidos spec create'. Use 'eidos memory add' instead."
        )

    key_aliases = {
        "system": "system",
        "product/system": "system",
        "architecture": "architecture",
        "tech/architecture": "architecture",
        "security": "security",
        "tech/security": "security",
        "capability": "capability",
        "product/capability": "capability",
        "domain": "domain",
        "product/domain": "domain",
        "policy": "policy",
        "product/policy": "policy",
        "contract": "contract",
        "tech/contract": "contract",
        "container": "container",
        "tech/container": "container",
        "component": "component",
        "tech/component": "component",
        "persona": "persona",
        "product/persona": "persona",
        "exploration": "exploration",
        "product/exploration": "exploration",
        "design-system": "design-system",
        "design/system": "design-system",
        "ui-component": "ui-component",
        "ui/component": "ui-component",
        "design/ui-component": "ui-component",
        "screen": "screen",
        "design/screen": "screen",
        "client": "client",
        "design/client": "client",
        "flow": "flow",
        "design/flow": "flow",
    }
    canonical_key = key_aliases.get(type_key)
    if not canonical_key:
        supported = ", ".join(sorted(set(key_aliases.values())))
        raise ValueError(f"Unknown specification type '{doc_type_key}'. Supported types: {supported}")

    doc_id = normalize_id(canonical_key, raw_id)
    _validate_scaffold_entity_id(raw_id, doc_id)
    slug = doc_id.lower().replace("_", "-")
    heading = _single_line(title)
    fm: dict[str, Any]
    body: str

    eidos_abs = Path(os.path.normpath(str(eidos_dir if eidos_dir.is_absolute() else (Path.cwd() / eidos_dir))))
    git_stop = _find_nearest_git_root(eidos_abs)
    if (sym_anc := find_symlink_ancestor(eidos_dir / "system.md", repo_root=git_stop)) is not None:
        raise ValueError(
            f"Parent directory '{sym_anc}' of '{eidos_dir}' is a symlink; refusing to write through symlink."
        )
    eidos_resolved = validate_contained_path(eidos_dir, root=None, stop_at=git_stop, error_cls=ValueError)

    specs_by_id = _scan_live_specs_by_id(eidos_dir)
    active_specs_by_id = {
        sid: info
        for sid, info in specs_by_id.items()
        if str(info[2].get("status", "active")).strip().lower() not in ("deprecated", "retired")
    }
    required_parent: tuple[str, str, str] | None = None

    def _first_of_type(dtype: str, fallback: str) -> str:
        ids = sorted(i for i, (_, dt, _) in active_specs_by_id.items() if dt == dtype)
        return ids[0] if ids else fallback

    def _derive_project_stem() -> str:
        for dtype, pfx in (
            ("product/system", "SYS-"),
            ("product/domain", "DOM-"),
            ("tech/container", "CNT-"),
            ("design/system", "DS-"),
        ):
            ids = sorted(i for i, (_, dt, _) in active_specs_by_id.items() if dt == dtype)
            if ids:
                raw_stem = ids[0].upper().removeprefix(pfx)
                trimmed = re.sub(r"-\d+$", "", raw_stem) if dtype == "product/system" else raw_stem
                cleaned = re.sub(r"[^A-Z0-9_-]+", "-", (trimmed or raw_stem)).strip("-_")
                if cleaned:
                    return cleaned
        resolved_dir = eidos_dir.resolve()
        raw_name = resolved_dir.parent.name if resolved_dir.name == "eidos" else resolved_dir.name
        return re.sub(r"[^A-Z0-9]+", "-", raw_name.upper()).strip("-") or "APP"

    project_stem = _derive_project_stem()

    if canonical_key == "system":
        dest_dir = eidos_dir
        dest_file = dest_dir / "system.md"
        fm = {
            "type": "product/system",
            "id": doc_id,
            "title": title,
            "status": "draft",
            "archetypes": ["service"],
        }
        body = render_spec_template("product/system", heading=heading)

    elif canonical_key == "security":
        dest_dir = eidos_dir
        dest_file = dest_dir / "security.md"
        fm = {
            "type": "tech/security",
            "id": doc_id,
            "title": title,
            "status": "draft",
            "operating_envelope": {
                "deployment_model": ["service"],
                "privilege_model": (
                    "TBD — define execution user, IAM/OS privilege model, "
                    "and privilege equivalence before marking active."
                ),
            },
            "trusted": [],
            "trust_boundaries": [],
            "out_of_scope": [],
        }
        body = render_spec_template("tech/security", heading=heading)

    elif canonical_key == "architecture":
        dest_dir = eidos_dir / "architecture"
        dest_file = dest_dir / "system-architecture.md"
        existing_personas = sorted(pid for pid, (_, dt, _) in active_specs_by_id.items() if dt == "product/persona")
        fm = {
            "type": "tech/architecture",
            "id": doc_id,
            "title": title,
            "status": "draft",
            "c4_context": {
                "actors": [existing_personas[0]] if existing_personas else [],
            },
        }
        body = render_spec_template("tech/architecture", heading=heading)

    elif canonical_key == "capability":
        existing_domains = sorted(did for did, (_, dt, _) in active_specs_by_id.items() if dt == "product/domain")
        resolved_domain = existing_domains[0] if existing_domains else f"DOM-{project_stem}"
        required_parent = (resolved_domain, "product/domain", "domain")
        domain_slug = resolved_domain.lower().removeprefix("dom-").replace("_", "-")

        existing_cnts = sorted(cid for cid, (_, dt, _) in active_specs_by_id.items() if dt == "tech/container")
        existing_personas = sorted(pid for pid, (_, dt, _) in active_specs_by_id.items() if dt == "product/persona")

        if resolved_domain in active_specs_by_id:
            dest_dir = active_specs_by_id[resolved_domain][0].parent / "capabilities"
        else:
            exact_dom_dir = eidos_dir / "domains" / domain_slug
            if exact_dom_dir.is_dir():
                dest_dir = exact_dom_dir / "capabilities"
            else:
                domain_dirs = [d for d in sorted(eidos_dir.glob(f"domains/*{domain_slug}*")) if d.is_dir()]
                dest_dir = domain_dirs[0] / "capabilities" if domain_dirs else exact_dom_dir / "capabilities"
        dest_file = dest_dir / f"{_strip_type_prefix(slug, 'cap-')}.md"
        fm = {
            "type": "product/capability",
            "id": doc_id,
            "title": title,
            "domain": resolved_domain,
            "status": "draft",
        }
        if existing_personas:
            fm["business"] = {"personas": [existing_personas[0]]}
        fm["technical"] = {
            "containers": [existing_cnts[0]] if existing_cnts else [],
        }
        body = render_spec_template("product/capability", heading=heading)

    elif canonical_key == "domain":
        dom_slug = slug.removeprefix("dom-")
        dest_dir = eidos_dir / "domains" / dom_slug
        dest_file = dest_dir / "domain.md"
        fm = {
            "type": "product/domain",
            "id": doc_id,
            "title": title,
            "status": "draft",
            "classification": "core",
        }
        body = render_spec_template("product/domain", heading=heading)

    elif canonical_key == "policy":
        dest_dir = eidos_dir / "policies"
        dest_file = dest_dir / f"{_strip_type_prefix(slug, 'pol-')}.md"
        inv_id = f"INV-{doc_id}"
        fm = {
            "type": "product/policy",
            "id": doc_id,
            "title": title,
            "status": "draft",
            "category": "governance",
            "invariants": [
                {
                    "id": inv_id,
                    "rule": f"Normative rule for {heading}.",
                }
            ],
        }
        body = render_spec_template("product/policy", heading=heading)

    elif canonical_key == "contract":
        dest_dir = eidos_dir / "architecture" / "contracts"
        dest_file = dest_dir / f"{_strip_type_prefix(slug, 'ctr-')}.md"
        cnt_owner = _first_of_type("tech/container", f"CNT-{project_stem}")
        required_parent = (cnt_owner, "tech/container", "container")
        fm = {
            "type": "tech/contract",
            "id": doc_id,
            "title": title,
            "status": "draft",
            "protocol": "cli_args",
            "container": cnt_owner,
        }
        body = render_spec_template("tech/contract", heading=heading)

    elif canonical_key == "container":
        dest_dir = eidos_dir / "architecture" / "containers"
        dest_file = dest_dir / f"{_strip_type_prefix(slug, 'cnt-')}.md"
        fm = {
            "type": "tech/container",
            "id": doc_id,
            "title": title,
            "status": "draft",
            "container_type": "service",
            "runtime": "Application Runtime",
            "source_path": "src",
        }
        body = render_spec_template("tech/container", heading=heading)

    elif canonical_key == "component":
        # INV-COMPONENT-CENTRALIZATION-MANDATE: dedicated components live in eidos/architecture/components/
        dest_dir = eidos_dir / "architecture" / "components"
        dest_file = dest_dir / f"{_strip_type_prefix(slug, 'cmp-')}.md"
        parent_cnt = _first_of_type("tech/container", f"CNT-{project_stem}")
        required_parent = (parent_cnt, "tech/container", "container")
        fm = {
            "type": "tech/component",
            "id": doc_id,
            "title": title,
            "container": parent_cnt,
            "status": "draft",
            "source_path": "src",
        }
        body = render_spec_template("tech/component", heading=heading)

    elif canonical_key == "persona":
        dest_dir = eidos_dir / "personas"
        dest_file = dest_dir / f"{_strip_type_prefix(slug, 'per-')}.md"
        fm = {
            "type": "product/persona",
            "id": doc_id,
            "title": title,
            "status": "draft",
            "role_type": "end_user",
        }
        body = render_spec_template("product/persona", heading=heading)

    elif canonical_key == "exploration":
        dest_dir = eidos_dir / "explorations"
        dest_file = dest_dir / f"{slug}.md"
        try:
            validate_contained_path(dest_dir, root=eidos_dir, error_cls=ValueError)
        except ValueError as exc:
            raise ValueError(f"Destination path '{dest_file}' cannot traverse a symbolic link: {exc}") from exc
        archive_dir = dest_dir / "archive"
        if archive_dir.is_dir() and not archive_dir.is_symlink():
            for arch_p in sorted(archive_dir.glob("*.md")):
                if arch_p.is_symlink() or not arch_p.is_file():
                    continue
                if arch_p.stem.lower().replace("_", "-") == slug:
                    raise FileExistsError(f"Specification document already exists in archive at: {arch_p}")
                arch_doc = parse_spec_file(arch_p)
                if arch_doc.doc_id and arch_doc.doc_id.upper() == doc_id.upper():
                    raise FileExistsError(f"Specification document '{doc_id}' already exists in archive at: {arch_p}")
        fm = {
            "type": "product/exploration",
            "id": doc_id,
            "title": title,
            "status": "proposed",
        }
        body = render_spec_template("product/exploration", heading=heading)

    elif canonical_key in DESIGN_SPEC_KEYS:
        if canonical_key in ("ui-component", "client") and design_system is not None:
            resolved_design_system = design_system.strip()
            if not resolved_design_system:
                raise ValueError("Invalid --design-system value: must be a non-empty DS-* ID, path, or slug.")
        else:
            resolved_design_system = _first_of_type("design/system", f"DS-{project_stem}")
        dest_dir, dest_file, fm, body = build_design_spec(
            canonical_key,
            eidos_dir=eidos_dir,
            doc_id=doc_id,
            slug=slug,
            title=title,
            heading=heading,
            design_system=resolved_design_system,
            client=client,
            write_tokens=False,
        )
        if canonical_key in ("ui-component", "client"):
            required_parent = (str(fm["design_system"]), "design/system", "design-system")

    else:
        raise ValueError(f"Unsupported canonical key '{canonical_key}'")

    dest_dir_resolved = _safe_resolve_or_none(dest_dir)
    dest_file_resolved = _safe_resolve_or_none(dest_file)
    if dest_dir_resolved is None or dest_file_resolved is None:
        raise ValueError(f"Destination path '{dest_file}' cannot traverse a symbolic link or symlink loop.")
    if not dest_file_resolved.is_relative_to(eidos_resolved) or dest_file_resolved == eidos_resolved:
        raise ValueError(f"Destination file '{dest_file}' escapes '{eidos_dir}'.")
    if canonical_key in ("system", "security"):
        if dest_dir_resolved != eidos_resolved:
            label = "System" if canonical_key == "system" else "Security"
            raise ValueError(f"{label} specification directory '{dest_dir}' must match '{eidos_dir}'.")
    else:
        if not dest_dir_resolved.is_relative_to(eidos_resolved) or dest_dir_resolved == eidos_resolved:
            raise ValueError(f"Destination directory '{dest_dir}' must be a subdirectory inside '{eidos_dir}'.")
    try:
        validate_contained_path(dest_dir, root=eidos_dir, error_cls=ValueError)
        validate_contained_path(dest_file, root=eidos_dir, error_cls=ValueError)
    except ValueError as exc:
        raise ValueError(f"Destination path '{dest_file}' cannot traverse a symbolic link: {exc}") from exc

    existing_by_id = {k.upper(): v for k, v in specs_by_id.items()}
    if doc_id.upper() in existing_by_id:
        existing_p = existing_by_id[doc_id.upper()][0]
        raise FileExistsError(f"Specification document '{doc_id}' already exists at: {existing_p}")

    if canonical_key == "security":
        existing_security = [(sid, spath) for sid, (spath, dtype, _) in specs_by_id.items() if dtype == "tech/security"]
        if existing_security:
            ex_id, ex_path = existing_security[0]
            raise FileExistsError(f"Singleton tech/security specification '{ex_id}' already exists at: {ex_path}")

    if dest_file.exists():
        allow_empty_system_placeholder = False
        if canonical_key == "system" and dest_file.is_file() and not dest_file.is_symlink():
            try:
                allow_empty_system_placeholder = not dest_file.read_text(encoding="utf-8").strip()
            except (OSError, UnicodeDecodeError):
                allow_empty_system_placeholder = False
        if not allow_empty_system_placeholder:
            raise FileExistsError(f"Specification document already exists at: {dest_file}")

    content = _render_spec(fm, body)

    # Validate rendered specification in-memory BEFORE creating any directories or files on disk
    in_mem_doc = _parse_spec_content(dest_file, content)
    validator = SpecValidator()
    errors = validator.validate_document(in_mem_doc, root_dir=eidos_dir)
    if errors:
        err_msg = "; ".join(errors)
        raise ValueError(f"Generated specification failed validation: {err_msg}")

    if required_parent is not None:
        parent_id, expected_parent_type, parent_type_key = required_parent
        parent_entry = existing_by_id.get(parent_id.upper())
        parent_status = str(parent_entry[2].get("status", "active")).strip().lower() if parent_entry is not None else ""
        parent_msg: str | None = None
        if parent_entry is None or parent_entry[1] != expected_parent_type:
            parent_msg = (
                f"Parent {parent_type_key} '{parent_id}' referenced by '{doc_id}' does not exist under '{eidos_dir}'. "
                f"Create it first via 'eidos spec create {parent_type_key} {parent_id} --title \"...\"' so 'eidos validate' passes."
            )
        elif parent_status in ("deprecated", "retired"):
            parent_msg = (
                f"Parent {parent_type_key} '{parent_id}' referenced by '{doc_id}' is {parent_status} under '{eidos_dir}'. "
                f"Create or reference an active {parent_type_key} instead."
            )
        if parent_msg is not None:
            if require_existing_parent:
                raise ValueError(parent_msg)
            warnings.warn(parent_msg, UserWarning, stacklevel=2)

    created_dirs: list[Path] = []
    cur_d = dest_dir
    while True:
        cur_res = _safe_resolve_or_none(cur_d)
        if cur_res is None or cur_res == eidos_resolved or not cur_res.is_relative_to(eidos_resolved):
            break
        if not cur_d.exists():
            created_dirs.append(cur_d)
        if cur_d.parent == cur_d:
            break
        cur_d = cur_d.parent

    safe_mkdir(dest_dir, root=eidos_resolved, error_cls=ValueError)
    wrote_tokens = False
    if canonical_key == "design-system":
        tokens_file = dest_dir / "tokens.json"
        if tokens_file.is_symlink():
            for d_rm in created_dirs:
                if d_rm.exists() and not any(d_rm.iterdir()):
                    with contextlib.suppress(OSError):
                        d_rm.rmdir()
            raise ValueError(f"Design tokens file '{tokens_file}' cannot be a symbolic link.")
        if not tokens_file.exists():
            safe_write_text(
                tokens_file,
                orjson.dumps(_default_tokens_payload(heading), option=orjson.OPT_INDENT_2).decode("utf-8"),
                root=eidos_resolved,
                error_cls=ValueError,
            )
            wrote_tokens = True

    try:
        safe_write_text(dest_file, content, root=eidos_resolved, error_cls=ValueError)
    except Exception:
        if wrote_tokens:
            with contextlib.suppress(OSError, ValueError):
                safe_unlink(dest_dir / "tokens.json", root=eidos_resolved, error_cls=ValueError)
        for d_rm in created_dirs:
            if d_rm.exists() and not any(d_rm.iterdir()):
                with contextlib.suppress(OSError):
                    d_rm.rmdir()
        raise

    return dest_file


def delete_spec(eidos_dir: Path, target: str, force: bool = False) -> tuple[bool, str, list[Path]]:
    """Safely delete a living specification document with cross-reference safety checks (rejecting SpecDeltas)."""
    try:
        file_path = find_spec_by_id_or_path(eidos_dir, target)
    except ValueError as exc:
        return False, str(exc), []
    if not file_path:
        return False, f"Specification '{target}' not found under '{eidos_dir}'.", []

    doc = parse_spec_file(file_path)
    doc_id = doc.doc_id or file_path.stem
    if doc.doc_type == "delta/mutation":
        return (
            False,
            f"Document '{doc_id}' is a SpecDelta (delta/mutation). Use 'eidos delta delete {target}' instead.",
            [],
        )
    if doc.doc_type == "agent/memory":
        return (
            False,
            f"Document '{doc_id}' is a team memory (agent/memory). Use 'eidos memory archive {target}' instead.",
            [],
        )

    return unlink_spec_with_ref_check_and_prune_parent(
        eidos_dir,
        file_path,
        doc_id,
        entity_noun="specification",
        force=force,
    )


def list_specs(
    eidos_dir: Path,
    type_filter: str | None = None,
    status_filter: str | None = None,
    include_archived: bool = False,
) -> list[dict[str, Any]]:
    """List all living specifications (excluding SpecDeltas) under eidos_dir."""
    type_filter_clean = type_filter.strip().lower().replace("_", "/") if type_filter else None
    if type_filter_clean in ("delta", "mutation", "delta/mutation"):
        raise ValueError("SpecDeltas (DLT-*) are managed via 'eidos delta'. Use 'eidos delta list' instead.")
    if type_filter_clean in ("memory", "agent/memory", "agent-memory", "agent\\memory"):
        raise ValueError("Team memories (MEM-*) are managed via 'eidos memory'. Use 'eidos memory list' instead.")

    if not eidos_dir.exists():
        return []

    from eidos.core.index.graph.graph_index import get_architectural_index

    eidos_resolved = eidos_dir.resolve()
    idx = get_architectural_index(eidos_dir=eidos_dir)
    all_entities = idx.get_entities(bypass_debounce=True)
    results = []

    raw_type_clean = type_filter.strip().lower() if type_filter else None
    canonical_type = VALID_SPEC_TYPES.get(raw_type_clean) if raw_type_clean else None
    status_filter_clean = status_filter.strip().lower() if status_filter else None

    def _matches_type(doc_type: str, eid: str) -> bool:
        if not raw_type_clean:
            return True
        if canonical_type:
            return doc_type.lower() == canonical_type
        return raw_type_clean in doc_type.lower() or raw_type_clean in eid.lower()

    for ent in all_entities:
        doc_type = ent.get("type", "")
        eid = ent.get("id", "")
        if doc_type in ("invariant", "delta/mutation", "agent/memory"):
            continue

        status = ent.get("status") or "active"
        raw_fp = Path(ent.get("file_path", ""))
        if raw_fp.is_absolute():
            cand_p = raw_fp
        elif (idx.root / raw_fp).exists():
            cand_p = idx.root / raw_fp
        elif (eidos_resolved / raw_fp).exists():
            cand_p = eidos_resolved / raw_fp
        else:
            cand_p = idx.root / raw_fp
        resolved_p = cand_p.resolve() if cand_p.exists() else cand_p
        rel_p = resolved_p.relative_to(eidos_resolved) if resolved_p.is_relative_to(eidos_resolved) else raw_fp
        is_archived = "archive" in rel_p.parts
        if is_archived and not include_archived:
            continue

        if _matches_type(doc_type, eid) and (not status_filter_clean or str(status).lower() == status_filter_clean):
            results.append(
                {
                    "id": eid,
                    "type": doc_type,
                    "title": ent.get("title") or "Untitled",
                    "status": status,
                    "is_archived": is_archived,
                    "path": resolved_p,
                    "relative_path": rel_p,
                }
            )

    return sorted(results, key=lambda x: str(x.get("id", "")))
