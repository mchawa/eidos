"""Static site documentation generator exporting the Living Web Portal to a standalone folder."""

import hashlib
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote

import orjson

from eidos.core.spec.references import _find_enclosing_git_root
from eidos.core.workspace.project import (
    _has_symlink_loop,
    _safe_resolve_or_none,
    validate_contained_path,
)
from eidos.core.workspace.safe_fs import safe_mkdir, safe_unlink, safe_write_bytes
from eidos.portal.assets import get_portal_favicon_svg, get_portal_html_template
from eidos.portal.explorations import _coerce_portal_str
from eidos.portal.generator import (
    _coerce_decision_entries,
    _coerce_invariant_entries,
    _coerce_mutation_entries,
    get_portal_data,
)


def _queue_or_write_portal_bytes(
    target: Path,
    content: bytes,
    *,
    root: Path,
    pending_writes: list[tuple[Path, bytes, Path]] | None,
) -> None:
    validate_contained_path(target, root=root, error_cls=ValueError)
    if target.exists() and target.is_dir():
        raise ValueError(f"Output file path '{target}' exists and is a directory.")
    if pending_writes is not None:
        pending_writes.append((target, content, root))
    else:
        safe_write_bytes(target, content, root=root, error_cls=ValueError)


_SLIM_FRONTMATTER_DROP_KEYS: frozenset[str] = frozenset(
    {"mutations", "decisions", "invariants", "technical", "c4_context"}
)


def _deduplicate_portal_payload(data: dict[str, Any]) -> dict[str, Any]:
    """Deduplicate multi-kilobyte Markdown bodies that are already stored in data['specs'].

    Single-source spec body hydration (DEC-PORTAL-PAYLOAD-DEDUP-AND-CLIENT-BFS,
    INV-PORTAL-STATIC-SCALABILITY): each specification's Markdown prose lives once in
    `data["specs"][]` and is hydrated by ID on the client, cutting `window.__EIDOS_DATA__`
    and `data.json` payload size by ~40-50%.
    """
    out = dict(data)
    spec_bodies: dict[str, str] = {}
    for s in data.get("specs") or []:
        if not isinstance(s, dict) or not s.get("id"):
            continue
        sid = str(s.get("id"))
        if s.get("body_chunk") and not s.get("body"):
            spec_bodies.pop(sid, None)
        else:
            spec_bodies[sid] = str(s.get("body") or "")

    def _strip_field(items: list[dict[str, Any]], field: str) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for item in items or []:
            if not isinstance(item, dict):
                result.append(item)
                continue
            item_copy = dict(item)
            iid = str(item_copy.get("id") or "")
            if iid in spec_bodies and item_copy.get(field) == spec_bodies[iid]:
                item_copy.pop(field, None)
            if field == "description" and isinstance(item_copy.get("internal_components"), list):
                new_ic: list[dict[str, Any]] = []
                for ic in item_copy["internal_components"]:
                    if isinstance(ic, dict):
                        ic_copy = dict(ic)
                        ic_id = str(ic_copy.get("id") or "")
                        if ic_id in spec_bodies and ic_copy.get("description") == spec_bodies[ic_id]:
                            ic_copy.pop("description", None)
                        new_ic.append(ic_copy)
                    else:
                        new_ic.append(ic)
                item_copy["internal_components"] = new_ic
            result.append(item_copy)
        return result

    if isinstance(out.get("system_architecture"), dict):
        sa = dict(out["system_architecture"])
        sa_id = str(sa.get("id") or "")
        if sa_id in spec_bodies and sa.get("body") == spec_bodies[sa_id]:
            sa.pop("body", None)
        out["system_architecture"] = sa

    if isinstance(out.get("components"), list):
        out["components"] = _strip_field(out["components"], "description")
    if isinstance(out.get("contracts"), list):
        out["contracts"] = _strip_field(out["contracts"], "description")
    for coll in (
        "domains",
        "capabilities",
        "personas",
        "policies",
        "explorations",
        "memories",
        "clients",
        "flows",
        "ui_components",
        "screens",
    ):
        if isinstance(out.get(coll), list):
            out[coll] = _strip_field(out[coll], "body")

    if isinstance(out.get("deltas"), dict):
        dedup_deltas: dict[str, list[dict[str, Any]]] = {}
        for status_key, d_list in out["deltas"].items():
            dedup_deltas[status_key] = _strip_field(d_list if isinstance(d_list, list) else [], "body")
        out["deltas"] = dedup_deltas

    return out


def _serialize_script_json(payload: dict[str, Any]) -> str:
    """Serialize JSON safely for embedding inside an HTML <script> element."""
    return (
        orjson.dumps(payload, default=str, option=orjson.OPT_NON_STR_KEYS)
        .decode("utf-8")
        .replace("</", "<\\/")
        .replace("<!--", "\\u003c!--")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


_MAX_SPEC_CHUNK_BASE_LEN = 120
_WINDOWS_RESERVED_STEMS = frozenset(
    {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
)


def _spec_chunk_filename(spec_id: str, used_lower: set[str]) -> str:
    """Build a deterministic, collision-free, length-bounded URL-safe JSON chunk filename for a specification ID."""
    raw_base = re.sub(r"[^A-Za-z0-9._-]+", "_", spec_id.strip()).strip("._-") or "spec"
    if raw_base.split(".", 1)[0].upper() in _WINDOWS_RESERVED_STEMS:
        raw_base = f"spec_{raw_base}"
    digest = hashlib.sha256(spec_id.encode("utf-8")).hexdigest()[:8]
    stem = raw_base[:_MAX_SPEC_CHUNK_BASE_LEN].rstrip("._-") or "spec"
    candidate = f"{stem}-{digest}.json" if len(raw_base) > _MAX_SPEC_CHUNK_BASE_LEN else f"{raw_base}.json"
    if candidate.lower() in used_lower:
        candidate = f"{stem}-{digest}.json"
        counter = 2
        while candidate.lower() in used_lower:
            candidate = f"{stem}-{digest}-{counter}.json"
            counter += 1
    used_lower.add(candidate.lower())
    return candidate


def _extract_bundle_assets_to_local_files(
    template_html: str,
    assets_dir: Path,
    *,
    pending_writes: list[tuple[Path, bytes, Path]] | None = None,
) -> str:
    """Extract inline module JS and CSS from PORTAL_HTML_TEMPLATE into local hashed ./assets/* files."""
    validate_contained_path(assets_dir, root=assets_dir.parent, error_cls=ValueError)
    if assets_dir.exists() and not assets_dir.is_dir():
        raise ValueError(f"Output directory path '{assets_dir}' exists and is not a directory.")
    if pending_writes is None:
        safe_mkdir(assets_dir, root=assets_dir.parent, error_cls=ValueError)
    shell_html = template_html

    # 1. Extract <script type="module" ...>...</script> FIRST (before <style> regex, because JS contains '<style>' strings)
    def _replace_module_script(match: re.Match[str]) -> str:
        js_body = match.group(1)
        js_bytes = js_body.encode("utf-8")
        js_hash = hashlib.sha256(js_bytes).hexdigest()[:12]
        js_name = f"portal-{js_hash}.js"
        _queue_or_write_portal_bytes(assets_dir / js_name, js_bytes, root=assets_dir, pending_writes=pending_writes)
        return f'<script type="module" src="./assets/{js_name}"></script>'

    shell_html = re.sub(
        r'<script\b[^>]*\btype=["\']module["\'][^>]*>(.*?)</script>',
        _replace_module_script,
        shell_html,
        count=1,
        flags=re.DOTALL | re.IGNORECASE,
    )

    # 2. Extract inline <style ...>...</style> blocks into hashed local CSS files
    css_chunks: list[str] = []

    def _collect_style(match: re.Match[str]) -> str:
        css_chunks.append(match.group(1))
        return "<!--__EIDOS_EXTRACTED_STYLE__-->"

    shell_html = re.sub(
        r"<style\b[^>]*>(.*?)</style>",
        _collect_style,
        shell_html,
        flags=re.DOTALL | re.IGNORECASE,
    )
    if css_chunks:
        combined_css = "\n".join(css_chunks).encode("utf-8")
        css_hash = hashlib.sha256(combined_css).hexdigest()[:12]
        css_name = f"portal-{css_hash}.css"
        _queue_or_write_portal_bytes(
            assets_dir / css_name, combined_css, root=assets_dir, pending_writes=pending_writes
        )
        link_tag = f'<link rel="stylesheet" href="./assets/{css_name}">'
        shell_html = shell_html.replace("<!--__EIDOS_EXTRACTED_STYLE__-->", link_tag, 1)
        shell_html = shell_html.replace("<!--__EIDOS_EXTRACTED_STYLE__-->", "")

    shell_html = shell_html.replace('href="/favicon.ico"', 'href="./favicon.svg"')
    return shell_html


def _normalize_chunk_frontmatter(raw_fm: dict[str, Any]) -> dict[str, Any]:
    """Coerce draft YAML scalars in chunk frontmatter before writing specs/<id>.json."""
    fm = dict(raw_fm)
    if "status" in fm:
        fm["status"] = _coerce_portal_str(fm.get("status"))
    if "mutations" in fm:
        fm["mutations"] = _coerce_mutation_entries(fm.get("mutations"))
    if "decisions" in fm:
        fm["decisions"] = _coerce_decision_entries(fm.get("decisions"))
    if "invariants" in fm:
        fm["invariants"] = _coerce_invariant_entries(fm.get("invariants"))
    if isinstance(fm.get("technical"), dict):
        tech = dict(fm["technical"])
        if "invariants" in tech:
            tech["invariants"] = _coerce_invariant_entries(tech.get("invariants"))
        fm["technical"] = tech
    if isinstance(fm.get("vcs"), dict):
        vcs = dict(fm["vcs"])
        for vcs_key in ("branch", "base_commit"):
            if vcs_key in vcs:
                vcs[vcs_key] = _coerce_portal_str(vcs.get(vcs_key))
        fm["vcs"] = vcs
    return fm


def compact_portal_payload(data: dict[str, Any]) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Split a portal payload into a compact bootstrap dict and per-spec chunk map purely in memory.

    Does not mutate ``data`` or touch disk. Returns ``(bootstrap_data, chunks_by_rel_path)`` where
    each key in ``chunks_by_rel_path`` equals the corresponding bootstrap spec's ``body_chunk``
    relative path (``"specs/<chunk_name>.json"``) and maps to a ``SpecChunk`` object
    ``{"id", "body", "frontmatter"}``.
    """
    bootstrap = _deduplicate_portal_payload(data)
    used_names: set[str] = set()
    slim_specs: list[dict[str, Any]] = []
    chunks_by_rel_path: dict[str, dict[str, Any]] = {}

    for idx, raw_spec in enumerate(bootstrap.get("specs") or []):
        if not isinstance(raw_spec, dict):
            continue
        spec_id = str(raw_spec.get("id") or f"spec-{idx + 1}")
        chunk_name = _spec_chunk_filename(spec_id, used_names)
        chunk_rel = f"specs/{chunk_name}"
        raw_fm = raw_spec.get("frontmatter") if isinstance(raw_spec.get("frontmatter"), dict) else {}
        full_fm = _normalize_chunk_frontmatter(raw_fm)
        raw_body = str(raw_spec.get("body") or "")
        slim_fm = {k: v for k, v in full_fm.items() if k not in _SLIM_FRONTMATTER_DROP_KEYS}
        if isinstance(slim_fm.get("steps"), list):
            slim_fm["steps"] = [
                {"client": st.get("client")} for st in slim_fm["steps"] if isinstance(st, dict) and st.get("client")
            ]

        spec_copy = dict(raw_spec)
        spec_copy["body"] = ""
        if raw_body:
            chunks_by_rel_path[chunk_rel] = {
                "id": spec_id,
                "body": raw_body,
                "frontmatter": full_fm,
            }
            spec_copy["body_chunk"] = chunk_rel
            spec_copy["frontmatter"] = slim_fm
        else:
            spec_copy["frontmatter"] = full_fm
        slim_specs.append(spec_copy)

    bootstrap["specs"] = slim_specs

    # Compact historical applied/rejected/archived delta mutation details in inline bootstrap
    if isinstance(bootstrap.get("deltas"), dict):
        slim_deltas: dict[str, list[dict[str, Any]]] = {}
        for status_key, d_list in bootstrap["deltas"].items():
            if not isinstance(d_list, list):
                slim_deltas[status_key] = []
                continue
            new_d_list: list[dict[str, Any]] = []
            for d_item in d_list:
                if not isinstance(d_item, dict):
                    continue
                d_copy = dict(d_item)
                is_historical = bool(d_copy.get("is_archived")) or status_key in ("applied", "rejected")
                if is_historical and isinstance(d_copy.get("mutations"), list):
                    d_copy["mutations"] = [
                        {
                            "operation": _coerce_portal_str(m.get("operation"), "modify"),
                            "target": _coerce_portal_str(m.get("target")),
                            **({"title": m_title} if (m_title := _coerce_portal_str(m.get("title"))) else {}),
                        }
                        for m in d_copy["mutations"]
                        if isinstance(m, dict)
                    ]
                new_d_list.append(d_copy)
            slim_deltas[status_key] = new_d_list
        bootstrap["deltas"] = slim_deltas

    return bootstrap, chunks_by_rel_path


def _build_chunked_bootstrap_payload(
    data: dict[str, Any],
    specs_dir: Path,
    *,
    pending_writes: list[tuple[Path, bytes, Path]] | None = None,
) -> dict[str, Any]:
    """Write per-spec JSON body chunks under specs/ and return a compact bootstrap payload for index.html."""
    validate_contained_path(specs_dir, root=specs_dir.parent, error_cls=ValueError)
    if specs_dir.exists() and not specs_dir.is_dir():
        raise ValueError(f"Output directory path '{specs_dir}' exists and is not a directory.")
    if pending_writes is None:
        safe_mkdir(specs_dir, root=specs_dir.parent, error_cls=ValueError)
    bootstrap, chunks_by_rel_path = compact_portal_payload(data)
    for chunk_rel, chunk_payload in chunks_by_rel_path.items():
        chunk_name = chunk_rel.removeprefix("specs/")
        _queue_or_write_portal_bytes(
            specs_dir / chunk_name,
            orjson.dumps(chunk_payload, default=str, option=orjson.OPT_NON_STR_KEYS),
            root=specs_dir,
            pending_writes=pending_writes,
        )
    return bootstrap


def _prune_stale_portal_files(
    out_path: Path,
    *,
    single_file: bool,
    written_specs: set[str],
    written_assets: set[str],
) -> None:
    """Prune stale specs/*.json chunks and prior hashed assets/portal-*.{js,css} files on rebuild."""
    specs_dir = out_path / "specs"
    if specs_dir.is_dir() and not specs_dir.is_symlink():
        for entry in list(specs_dir.iterdir()):
            if entry.is_symlink() or not entry.is_file():
                continue
            if entry.suffix == ".json" and (single_file or entry.name not in written_specs):
                safe_unlink(entry, root=out_path, missing_ok=True, error_cls=ValueError)
        if single_file and not any(specs_dir.iterdir()):
            specs_dir.rmdir()

    assets_dir = out_path / "assets"
    if assets_dir.is_dir() and not assets_dir.is_symlink():
        for entry in list(assets_dir.iterdir()):
            if entry.is_symlink() or not entry.is_file():
                continue
            is_portal_asset = entry.name.startswith("portal-") and entry.suffix in (".js", ".css")
            if is_portal_asset and (single_file or entry.name not in written_assets):
                safe_unlink(entry, root=out_path, missing_ok=True, error_cls=ValueError)
        if single_file and not any(assets_dir.iterdir()):
            assets_dir.rmdir()


def build_static_portal(eidos_dir: Path, output_dir: Path, *, single_file: bool = False) -> Path:
    """Export the Eidos Living Web Portal as a local static site (chunked by default, or --single-file)."""
    if eidos_dir.is_symlink() or _has_symlink_loop(eidos_dir):
        raise ValueError(
            f"Specifications directory '{eidos_dir}' is a symbolic link or symlink loop; refusing to build."
        )
    anchored_eidos = eidos_dir if eidos_dir.is_absolute() else (Path.cwd() / eidos_dir)
    enclosing_git = _find_enclosing_git_root(anchored_eidos)
    if enclosing_git is not None and enclosing_git != anchored_eidos:
        validate_contained_path(anchored_eidos, root=enclosing_git, error_cls=ValueError)
    eidos_path = _safe_resolve_or_none(anchored_eidos)
    if eidos_path is None:
        raise ValueError(f"Specifications directory '{eidos_dir}' cannot be resolved safely (possible symlink loop).")

    if output_dir.is_symlink() or _has_symlink_loop(output_dir):
        raise ValueError(f"Output directory '{output_dir}' is a symbolic link or symlink loop; refusing to build.")
    if output_dir.exists() and not output_dir.is_dir():
        raise ValueError(f"Output path '{output_dir}' exists and is not a directory.")
    anchored_out = output_dir if output_dir.is_absolute() else (Path.cwd() / output_dir)
    norm_out = Path(os.path.normpath(str(anchored_out)))
    norm_repo = Path(os.path.normpath(str(anchored_eidos.parent)))
    stop_bound = norm_repo if (norm_out != norm_repo and norm_out.is_relative_to(norm_repo)) else None
    out_path = validate_contained_path(
        anchored_out,
        root=None,
        stop_at=stop_bound,
        require_contained=False,
        error_cls=ValueError,
    )
    data_file = out_path / "data.json"
    index_file = out_path / "index.html"
    favicon_file = out_path / "favicon.svg"
    for f_path in (data_file, index_file, favicon_file):
        validate_contained_path(f_path, root=out_path, error_cls=ValueError)
        if f_path.exists() and f_path.is_dir():
            raise ValueError(f"Output file path '{f_path}' exists and is a directory.")
    if not single_file:
        for d_path in (out_path / "assets", out_path / "specs"):
            validate_contained_path(d_path, root=out_path, error_cls=ValueError)
            if d_path.exists() and not d_path.is_dir():
                raise ValueError(f"Output directory path '{d_path}' exists and is not a directory.")
    else:
        for d_path in (out_path / "assets", out_path / "specs"):
            if d_path.is_symlink():
                raise ValueError(f"Output directory path '{d_path}' is a symbolic link; refusing to modify.")

    # 1. Generate full portal data payload and deduplicate spec bodies in memory
    raw_data = get_portal_data(eidos_path)
    data = _deduplicate_portal_payload(raw_data)

    # 2. Prepare and pre-validate every target file before mutating disk so failures leave zero partial writes
    pending_writes: list[tuple[Path, bytes, Path]] = []
    _queue_or_write_portal_bytes(
        data_file,
        orjson.dumps(data, default=str, option=orjson.OPT_INDENT_2 | orjson.OPT_NON_STR_KEYS),
        root=out_path,
        pending_writes=pending_writes,
    )

    # 3. Prepare either single-file archive or chunked local static site (zero remote URLs)
    template_html = get_portal_html_template()
    favicon_svg = get_portal_favicon_svg()
    if single_file:
        safe_json = _serialize_script_json(data)
        inline_favicon_href = f"data:image/svg+xml,{quote(favicon_svg.strip(), safe='')}"
        single_file_html = template_html.replace('href="/favicon.ico"', f'href="{inline_favicon_href}"')
        injected_data_script = f"<script>window.__EIDOS_DATA__ = {safe_json};</script>\n</head>"
        static_html = single_file_html.replace("</head>", injected_data_script, 1)
    else:
        assets_dir = out_path / "assets"
        specs_dir = out_path / "specs"
        shell_html = _extract_bundle_assets_to_local_files(template_html, assets_dir, pending_writes=pending_writes)
        bootstrap_data = _build_chunked_bootstrap_payload(data, specs_dir, pending_writes=pending_writes)
        data_js = f"window.__EIDOS_DATA__ = {_serialize_script_json(bootstrap_data)};\n".encode()
        data_hash = hashlib.sha256(data_js).hexdigest()[:12]
        data_js_name = f"portal-data-{data_hash}.js"
        _queue_or_write_portal_bytes(assets_dir / data_js_name, data_js, root=assets_dir, pending_writes=pending_writes)

        inline_index: dict[str, Any] = {
            "overview": bootstrap_data.get("overview", {}),
            "validation": bootstrap_data.get("validation", {}),
            "policies": bootstrap_data.get("policies", []),
            "specs": [
                {
                    "id": s.get("id", ""),
                    "title": s.get("title", ""),
                    "type": s.get("type", ""),
                    "path": s.get("path", ""),
                    "is_valid": s.get("is_valid", True),
                    "body": "",
                    "body_chunk": s.get("body_chunk", ""),
                    **({"errors": s["errors"]} if s.get("errors") else {}),
                }
                for s in (bootstrap_data.get("specs") or [])
                if isinstance(s, dict)
            ],
        }
        inline_json = _serialize_script_json(inline_index)
        injected_data_script = (
            f'<script src="./assets/{data_js_name}"></script>\n'
            f"<script>window.__EIDOS_DATA__ = Object.assign({inline_json}, window.__EIDOS_DATA__ || {{}});</script>\n"
            f"</head>"
        )
        static_html = shell_html.replace("</head>", injected_data_script, 1)

    _queue_or_write_portal_bytes(index_file, static_html.encode("utf-8"), root=out_path, pending_writes=pending_writes)
    _queue_or_write_portal_bytes(
        favicon_file, favicon_svg.encode("utf-8"), root=out_path, pending_writes=pending_writes
    )

    # 4. Commit validated directories and files atomically via safe_fs, then prune stale build outputs
    safe_mkdir(out_path, root=out_path, error_cls=ValueError)
    if not single_file:
        safe_mkdir(out_path / "assets", root=out_path, error_cls=ValueError)
        safe_mkdir(out_path / "specs", root=out_path, error_cls=ValueError)
    for target_file, payload_bytes, target_root in pending_writes:
        safe_write_bytes(target_file, payload_bytes, root=target_root, error_cls=ValueError)

    written_specs = {target.name for target, _, _ in pending_writes if target.parent == out_path / "specs"}
    written_assets = {target.name for target, _, _ in pending_writes if target.parent == out_path / "assets"}
    _prune_stale_portal_files(
        out_path,
        single_file=single_file,
        written_specs=written_specs,
        written_assets=written_assets,
    )

    return out_path
