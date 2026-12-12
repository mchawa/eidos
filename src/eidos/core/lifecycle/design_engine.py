"""Design engine: scaffolds Multi-Design Systems, W3C DTCG tokens, UI components, screens, clients, and flows."""

from __future__ import annotations

import contextlib
import logging
import re
from pathlib import Path
from typing import Any

import orjson

from eidos.core.workspace.assets import render_spec_template
from eidos.core.workspace.project import _safe_resolve_or_none, validate_contained_path
from eidos.core.workspace.safe_fs import safe_mkdir, safe_write_bytes

_logger = logging.getLogger(__name__)

DESIGN_SPEC_KEYS = ("design-system", "ui-component", "screen", "client", "flow")


def _resolve_design_entity_ref(
    raw_val: str,
    prefix: str,
    default_filename: str,
    eidos_dir: Path,
) -> tuple[str, str]:
    """Resolve a design entity ID, slug, or .adoc path into (resolved_ref_id, clean_slug)."""
    raw_clean = raw_val.strip()
    prefix_lower = prefix.lower()
    parent_bucket = "systems" if prefix == "DS-" else ("clients" if prefix == "CLT-" else "")
    if "/" in raw_clean or "\\" in raw_clean or raw_clean.lower().endswith(".adoc"):
        rel_path = Path(raw_clean.replace("\\", "/"))
        candidate_files = [
            eidos_dir / rel_path,
            eidos_dir.parent / rel_path,
            rel_path,
        ]
        parsed_id = ""
        matched_file: Path | None = None
        eidos_resolved = _safe_resolve_or_none(eidos_dir)
        if eidos_resolved is None:
            raise ValueError(f"Specifications directory '{eidos_dir}' cannot be resolved (possible symlink loop).")
        for cf in candidate_files:
            if not cf.is_symlink() and not cf.parent.is_symlink() and cf.exists() and cf.is_file():
                try:
                    cf_resolved = _safe_resolve_or_none(cf)
                    if cf_resolved is None or not cf_resolved.is_relative_to(eidos_resolved):
                        continue
                    from eidos.core.spec.parser import parse_spec_file

                    doc = parse_spec_file(cf)
                    doc_id = str(doc.frontmatter.get("id") or "").strip()
                    if doc_id:
                        parsed_id = doc_id
                        matched_file = cf_resolved
                        break
                except (OSError, ValueError) as exc:
                    _logger.debug("Skipping unreadable design spec %s: %s", cf, exc)
        if (
            matched_file is not None
            and matched_file.parent.name
            and (
                matched_file.name.lower() == default_filename
                or (parent_bucket and matched_file.parent.parent == (eidos_resolved / "design" / parent_bucket))
            )
        ):
            clean_slug = matched_file.parent.name
        elif rel_path.name.lower() == default_filename and rel_path.parent.name:
            clean_slug = rel_path.parent.name.lower().removeprefix(prefix_lower)
        elif parsed_id:
            clean_slug = parsed_id.lower().removeprefix(prefix_lower)
        else:
            clean_slug = rel_path.stem.lower().removeprefix(prefix_lower)
        id_tail = clean_slug.lower().removeprefix(prefix_lower).upper()
        resolved_id = parsed_id or f"{prefix}{id_tail}"
        return resolved_id, clean_slug

    clean_slug = raw_clean.lower().removeprefix(prefix_lower).replace("_", "-")
    resolved_id = (
        raw_clean.upper()
        if raw_clean.upper().startswith(prefix)
        else f"{prefix}{raw_clean.lower().removeprefix(prefix_lower).upper()}"
    )
    # Prefer the existing parent spec's actual directory slug when it already exists on disk
    if parent_bucket and eidos_dir is not None:
        design_dir = eidos_dir / "design"
        search_root = design_dir / parent_bucket
        eidos_resolved = _safe_resolve_or_none(eidos_dir)
        search_root_res = (
            _safe_resolve_or_none(search_root)
            if (
                eidos_resolved is not None
                and not design_dir.is_symlink()
                and not search_root.is_symlink()
                and search_root.is_dir()
            )
            else None
        )
        if (
            eidos_resolved is not None
            and search_root_res is not None
            and search_root_res.is_relative_to(eidos_resolved)
        ):
            from eidos.core.spec.parser import parse_spec_file

            folder_fallback: tuple[str, str] | None = None
            for cand_file in sorted(search_root.glob(f"*/{default_filename}")):
                if not cand_file.is_file() or cand_file.is_symlink() or cand_file.parent.is_symlink():
                    continue
                cand_res = _safe_resolve_or_none(cand_file)
                if cand_res is None or not cand_res.is_relative_to(eidos_resolved):
                    continue
                try:
                    parsed_doc = parse_spec_file(cand_file)
                    if isinstance(parsed_doc.doc_id, str) and parsed_doc.doc_id.strip().upper() == resolved_id:
                        return parsed_doc.doc_id.strip(), cand_file.parent.name
                    if (
                        folder_fallback is None
                        and cand_file.parent.name == raw_clean
                        and isinstance(parsed_doc.doc_id, str)
                        and parsed_doc.doc_id.strip()
                    ):
                        folder_fallback = (parsed_doc.doc_id.strip(), cand_file.parent.name)
                except (OSError, ValueError) as exc:
                    _logger.debug("Skipping unreadable design spec %s: %s", cand_file, exc)
            if folder_fallback is not None:
                return folder_fallback
    return resolved_id, clean_slug


_DS_ID_RE = re.compile(r"^DS-[A-Z0-9_-]+$")
_STRICT_DESIGN_ID_RE = re.compile(r"^[A-Z]+-[A-Z0-9_-]+$")


def _validate_design_doc_id(doc_id: str) -> None:
    if (
        not doc_id
        or any(sep in doc_id for sep in ("/", "\\", "\x00"))
        or ".." in doc_id
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in doc_id)
        or not _STRICT_DESIGN_ID_RE.fullmatch(doc_id)
    ):
        raise ValueError(f"Invalid design specification identifier '{doc_id}'.")
    post_prefix = doc_id.split("-", 1)[1].strip("_-")
    if not post_prefix or not re.search(r"[A-Z0-9]", post_prefix):
        raise ValueError(f"Invalid design specification identifier '{doc_id}': post-prefix slug cannot be empty.")


def _default_tokens_payload(heading: str) -> dict[str, Any]:
    return {
        "color": {
            "brand": {
                "primary": {
                    "$value": "#0052cc",
                    "$type": "color",
                    "$description": f"Primary brand color for {heading}",
                }
            }
        }
    }


def _normalize_design_parent_slug(raw_slug: str, bucket_dir: Path) -> str:
    """Preserve exact existing parent directory name under ``bucket_dir``; otherwise slugify lowercase."""
    if (
        raw_slug
        and not any(sep in raw_slug for sep in ("/", "\\", "\x00"))
        and ".." not in raw_slug
        and not any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_slug)
    ):
        existing_dir = bucket_dir / raw_slug
        if existing_dir.is_dir() and not existing_dir.is_symlink():
            with contextlib.suppress(OSError):
                for child in bucket_dir.iterdir():
                    if child.name == raw_slug and child.is_dir() and not child.is_symlink():
                        return child.name
            return raw_slug
    return re.sub(r"[^a-z0-9_-]+", "-", raw_slug.lower()).strip("-_")


def _resolve_and_validate_design_system(raw_ds: str, eidos_dir: Path) -> tuple[str, str]:
    """Resolve and validate a design system ID, slug, or .adoc path, rejecting path traversal and empty/malformed slugs."""
    cleaned = (raw_ds or "").strip()
    if not cleaned or ".." in cleaned or "\x00" in cleaned or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError("Invalid --design-system value: must be a safe non-empty DS-* ID, path, or slug.")
    resolved_ds_id, raw_sys_slug = _resolve_design_entity_ref(cleaned, "DS-", "system.adoc", eidos_dir)
    sys_slug = _normalize_design_parent_slug(raw_sys_slug, eidos_dir / "design" / "systems")
    if not sys_slug or not re.search(r"[A-Za-z0-9]", sys_slug) or not _DS_ID_RE.fullmatch(resolved_ds_id):
        raise ValueError(
            f"Invalid --design-system value '{raw_ds}': could not resolve a valid DS-* identifier and slug."
        )
    return resolved_ds_id, sys_slug


def build_design_spec(
    canonical_key: str,
    *,
    eidos_dir: Path,
    doc_id: str,
    slug: str,
    title: str,
    heading: str,
    design_system: str = "DS-CORE",
    client: str | None = None,
    write_tokens: bool = True,
) -> tuple[Path, Path, dict[str, Any], str]:
    """Build (dest_dir, dest_file, frontmatter, body) for a minimal design-layer specification blueprint."""
    _validate_design_doc_id(doc_id)
    eidos_resolved = _safe_resolve_or_none(eidos_dir)
    if eidos_resolved is None:
        raise ValueError(f"Specifications directory '{eidos_dir}' cannot be resolved (possible symlink loop).")
    dest_dir: Path
    dest_file: Path
    fm: dict[str, Any]
    body: str

    if canonical_key == "design-system":
        clean_sys = slug.removeprefix("ds-").strip("-_")
        if not clean_sys or not re.fullmatch(r"[a-z0-9_-]+", clean_sys):
            raise ValueError(f"Invalid design-system slug derived from '{doc_id}'.")
        dest_dir = eidos_dir / "design" / "systems" / clean_sys
        dest_file = dest_dir / "system.adoc"
        dest_dir_res = validate_contained_path(dest_dir, root=eidos_dir, error_cls=ValueError)
        if dest_dir_res == eidos_resolved:
            raise ValueError(f"Destination directory '{dest_dir}' escapes '{eidos_dir}'.")
        validate_contained_path(dest_file, root=dest_dir, error_cls=ValueError)

        # Ensure baseline W3C tokens.json exists in dest_dir only when write_tokens is enabled and dest_file does not exist
        if write_tokens and not dest_file.exists():
            tokens_file = dest_dir / "tokens.json"
            validate_contained_path(tokens_file, root=eidos_dir, error_cls=ValueError)
            safe_mkdir(dest_dir, root=eidos_dir, error_cls=ValueError)
            if not tokens_file.is_symlink() and not tokens_file.exists():
                base_tokens = _default_tokens_payload(heading)
                safe_write_bytes(
                    tokens_file,
                    orjson.dumps(base_tokens, option=orjson.OPT_INDENT_2),
                    root=eidos_dir,
                    error_cls=ValueError,
                )

        fm = {
            "type": "design/system",
            "id": doc_id,
            "title": title,
            "status": "draft",
            "tokens": {"spec_format": "w3c_design_tokens", "manifest": "tokens.json"},
        }
        body = render_spec_template("design/system", heading=heading)

    elif canonical_key == "ui-component":
        clean_comp = slug.strip().lower().removeprefix("uic-").strip("-_")
        if not clean_comp or not re.fullmatch(r"[a-z0-9_-]+", clean_comp) or not re.search(r"[a-z0-9]", clean_comp):
            raise ValueError(f"Invalid ui-component ID '{doc_id}': slug after 'UIC-' prefix must be non-empty.")
        resolved_ds_id, sys_slug = _resolve_and_validate_design_system(design_system, eidos_dir)
        dest_dir = eidos_dir / "design" / "systems" / sys_slug / "components"
        dest_file = dest_dir / f"{clean_comp}.adoc"
        fm = {
            "type": "design/ui-component",
            "id": doc_id,
            "title": title,
            "design_system": resolved_ds_id,
            "status": "draft",
        }
        body = render_spec_template("design/ui-component", heading=heading)

    elif canonical_key == "screen":
        raw_client = (client or "").strip()
        if not raw_client:
            raise ValueError(
                "Creating a 'design/screen' specification requires --client <CLT-ID|path|slug> "
                "so the screen is placed under eidos/design/clients/<client>/screens/<screen>.adoc."
            )
        if ".." in raw_client or "\x00" in raw_client or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_client):
            raise ValueError(
                f"Invalid --client value '{raw_client}': path traversal and control characters are forbidden."
            )
        _, raw_client_slug = _resolve_design_entity_ref(raw_client, "CLT-", "client.adoc", eidos_dir)
        client_slug = _normalize_design_parent_slug(raw_client_slug, eidos_dir / "design" / "clients")
        if not client_slug or not re.search(r"[A-Za-z0-9]", client_slug):
            raise ValueError(f"Invalid --client value '{raw_client}': could not resolve a valid client slug.")
        clean_screen = slug.strip().lower().removeprefix("scr-").strip("-_")
        if (
            not clean_screen
            or not re.fullmatch(r"[a-z0-9_-]+", clean_screen)
            or not re.search(r"[a-z0-9]", clean_screen)
        ):
            raise ValueError(f"Invalid screen ID '{doc_id}': slug after 'SCR-' prefix must be non-empty.")
        dest_dir = eidos_dir / "design" / "clients" / client_slug / "screens"
        dest_file = dest_dir / f"{clean_screen}.adoc"
        fm = {
            "type": "design/screen",
            "id": doc_id,
            "title": title,
            "route": f"/{clean_screen}",
            "status": "draft",
        }
        body = render_spec_template("design/screen", heading=heading)

    elif canonical_key == "client":
        client_slug = slug.strip().lower().removeprefix("clt-").strip("-_")
        if not client_slug or not re.fullmatch(r"[a-z0-9_-]+", client_slug) or not re.search(r"[a-z0-9]", client_slug):
            raise ValueError(f"Invalid client ID '{doc_id}': slug after 'CLT-' prefix must be non-empty.")
        resolved_ds_id, _ = _resolve_and_validate_design_system(design_system, eidos_dir)
        dest_dir = eidos_dir / "design" / "clients" / client_slug
        dest_file = dest_dir / "client.adoc"
        fm = {
            "type": "design/client",
            "id": doc_id,
            "title": title,
            "status": "draft",
            "platform": "web",
            "design_system": resolved_ds_id,
        }
        body = render_spec_template("design/client", heading=heading)

    elif canonical_key == "flow":
        flow_slug = slug.strip().lower().removeprefix("flow-").strip("-_")
        if not flow_slug or not re.fullmatch(r"[a-z0-9_-]+", flow_slug) or not re.search(r"[a-z0-9]", flow_slug):
            raise ValueError(f"Invalid flow ID '{doc_id}': slug after 'FLOW-' prefix must be non-empty.")
        dest_dir = eidos_dir / "design" / "flows"
        dest_file = dest_dir / f"{flow_slug}.adoc"
        fm = {
            "type": "design/flow",
            "id": doc_id,
            "title": title,
            "status": "draft",
            "steps": [{"step": 1, "title": "Entry point"}],
        }
        body = render_spec_template("design/flow", heading=heading)

    else:
        raise ValueError(f"Unsupported design specification key '{canonical_key}'")

    dest_dir_res = validate_contained_path(dest_dir, root=eidos_dir, error_cls=ValueError)
    if dest_dir_res == eidos_resolved:
        raise ValueError(f"Destination directory '{dest_dir}' escapes '{eidos_dir}'.")
    validate_contained_path(dest_file, root=dest_dir, error_cls=ValueError)

    return dest_dir, dest_file, fm, body
