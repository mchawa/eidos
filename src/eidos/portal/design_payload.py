"""Design system, W3C tokens, client, flow, and screen payload extraction for the Living Web Portal (CMP-PORTAL-GENERATOR)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import orjson

from eidos.core.workspace.project import _safe_is_file, _safe_resolve_or_none
from eidos.portal.explorations import _add_unique, _coerce_portal_str, _resolve_portal_roots
from eidos.portal.mermaid import (
    _extract_or_generate_flow_mermaid,
    _generate_screen_state_mermaid,
)


def _extract_design_systems(
    eidos_path: Path,
    specs_by_type: dict[str, list[dict[str, Any]]],
    resolve_ref: Any = None,
    conn: Any = None,
    repo_root: Path | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Scan and parse multi-design systems, W3C tokens.json, UI components, clients, flows, and screens."""

    def _res(val: Any, source_file_path: str | None = None) -> str:
        if resolve_ref is not None:
            try:
                return str(resolve_ref(val, source_file_path=source_file_path))
            except TypeError:
                return str(resolve_ref(val))
        return str(val or "").strip()

    # Reverse-map capabilities and clients from persisted knowledge graph edges
    clt_to_caps: dict[str, list[str]] = {}
    scr_to_caps: dict[str, list[str]] = {}
    flw_to_caps: dict[str, list[str]] = {}
    scr_to_client: dict[str, str] = {}
    flw_to_clients: dict[str, list[str]] = {}
    if conn is not None:
        for src_id, dst_id, rel_type in conn.execute(
            "SELECT source_id, target_id, rel_type FROM edges WHERE rel_type IN ('delivered_by', 'has_screen', 'has_flow');"
        ).fetchall():
            src = str(src_id or "").strip()
            target = str(dst_id or "").strip()
            if rel_type == "delivered_by":
                if target.startswith("CLT-"):
                    _add_unique(clt_to_caps.setdefault(target, []), src)
                elif target.startswith("SCR-"):
                    _add_unique(scr_to_caps.setdefault(target, []), src)
                elif target.startswith("FLOW-"):
                    _add_unique(flw_to_caps.setdefault(target, []), src)
            elif rel_type == "has_screen" and src.startswith("CLT-"):
                scr_to_client.setdefault(target, src)
            elif rel_type == "has_flow" and src.startswith("CLT-"):
                _add_unique(flw_to_clients.setdefault(target, []), src)

    systems: list[dict[str, Any]] = []
    design_specs = specs_by_type.get("design/system", [])
    repo_root_resolved = repo_root.resolve() if repo_root is not None else _resolve_portal_roots(eidos_path)[1]

    for ds in design_specs:
        fm = ds["frontmatter"]
        sys_id = ds["id"]
        ds_rel_path = ds.get("path", "")
        ds_file_path: Path | None = (repo_root_resolved / ds_rel_path) if ds_rel_path else None
        sys_dir = (
            ds_file_path.parent
            if (ds_file_path is not None and ds_file_path.exists())
            else (eidos_path / "design" / "systems" / sys_id.lower().replace("ds-", ""))
        )
        tok_cfg = fm.get("tokens") if isinstance(fm.get("tokens"), dict) else {}
        manifest_ref = tok_cfg.get("manifest")
        tokens_file: Path | None = None
        tokens_warning: str | None = None
        if isinstance(manifest_ref, str) and manifest_ref.strip():
            cand_rel = manifest_ref.strip()
            cand_path = Path(cand_rel)
            candidates = (
                (cand_path,)
                if cand_path.is_absolute()
                else (
                    sys_dir / cand_rel,
                    repo_root_resolved / cand_rel,
                    eidos_path / cand_rel,
                )
            )
            rejected_outside = False
            for candidate in candidates:
                cand_resolved = _safe_resolve_or_none(candidate)
                if cand_resolved is None:
                    continue
                if not cand_resolved.is_relative_to(repo_root_resolved):
                    rejected_outside = True
                    continue
                if _safe_is_file(cand_resolved):
                    tokens_file = cand_resolved
                    break
            if tokens_file is None and rejected_outside:
                tokens_warning = f"Blocked tokens.manifest '{cand_rel}': path resolves outside repository root."
        else:
            default_tokens = sys_dir / "tokens.json"
            default_resolved = _safe_resolve_or_none(default_tokens)
            if default_resolved is not None:
                if not default_resolved.is_relative_to(repo_root_resolved):
                    tokens_warning = "Blocked default tokens.json: path resolves outside repository root."
                elif _safe_is_file(default_resolved):
                    tokens_file = default_resolved

        tokens_data: dict[str, Any] = {}
        if tokens_file is not None and tokens_file.is_file():
            try:
                parsed_tok = orjson.loads(tokens_file.read_text(encoding="utf-8"))
                tokens_data = parsed_tok if isinstance(parsed_tok, dict) else {}
            except (orjson.JSONDecodeError, ValueError, OSError):
                tokens_data = {}

        raw_extends = fm.get("extends")
        coerced_extends = _coerce_portal_str(raw_extends).strip()
        resolved_extends = (
            _res(coerced_extends, source_file_path=ds_rel_path or None) or coerced_extends if coerced_extends else None
        )
        ds_title = _coerce_portal_str(ds.get("title"), sys_id)
        brand_name = _coerce_portal_str(fm.get("brand_name")).strip() or ds_title
        sys_entry: dict[str, Any] = {
            "id": sys_id,
            "title": ds_title,
            "client": "core",
            "brand_name": brand_name,
            "extends": resolved_extends,
            "tokens": tokens_data,
        }
        if tokens_warning:
            sys_entry["tokens_warning"] = tokens_warning
        systems.append(sys_entry)

    default_ds_id = systems[0]["id"] if systems else "DS-001"

    # Clients (and map client -> design_system)
    clt_to_ds: dict[str, str] = {}
    ds_to_client: dict[str, str] = {}

    clients: list[dict[str, Any]] = []
    for clt in specs_by_type.get("design/client", []):
        fm = clt["frontmatter"]
        clt_id = _coerce_portal_str(clt.get("id"))
        clt_path = _coerce_portal_str(clt.get("path")) or None
        ds_ref = (
            _res(_coerce_portal_str(fm.get("design_system"), default_ds_id), source_file_path=clt_path) or default_ds_id
        )
        clt_to_ds[clt_id] = ds_ref
        ds_to_client.setdefault(ds_ref, clt_id)

        raw_clt_screens = fm.get("screens", []) or []
        resolved_clt_screens = [
            _res(ref_str, source_file_path=clt_path) or ref_str
            for ref in (raw_clt_screens if isinstance(raw_clt_screens, list) else [])
            if (ref_str := _coerce_portal_str(ref).strip())
        ]
        raw_clt_flows = fm.get("flows", []) or []
        resolved_clt_flows = [
            _res(ref_str, source_file_path=clt_path) or ref_str
            for ref in (raw_clt_flows if isinstance(raw_clt_flows, list) else [])
            if (ref_str := _coerce_portal_str(ref).strip())
        ]

        clients.append(
            {
                "id": clt_id,
                "title": _coerce_portal_str(clt.get("title"), clt_id),
                "platform": _coerce_portal_str(fm.get("platform"), "web"),
                "design_system": ds_ref,
                "container": _res(_coerce_portal_str(fm.get("container"), "N/A"), source_file_path=clt_path) or "N/A",
                "capabilities": clt_to_caps.get(clt_id, []),
                "screens": resolved_clt_screens,
                "flows": resolved_clt_flows,
                "body": clt["body"],
            }
        )

    for sys_item in systems:
        if sys_item["id"] in ds_to_client:
            sys_item["client"] = ds_to_client[sys_item["id"]]

    clients_by_id: dict[str, str] = {c["id"]: str(c.get("title") or c["id"]) for c in clients if c.get("id")}
    screens_by_id: dict[str, str] = {}
    screen_stem_counts: dict[str, int] = {}
    screen_stem_titles: dict[str, str] = {}
    for scr in specs_by_type.get("design/screen", []):
        stitle = _coerce_portal_str(scr.get("title"), _coerce_portal_str(scr.get("id")))
        screens_by_id[scr["id"]] = stitle
        spath = str(scr.get("path") or "").replace("\\", "/")
        while spath.startswith("./"):
            spath = spath[2:]
        if spath:
            screens_by_id[spath] = stitle
            if spath.startswith("eidos/"):
                screens_by_id[spath[6:]] = stitle
            stem = Path(spath).stem
            if stem:
                screen_stem_counts[stem] = screen_stem_counts.get(stem, 0) + 1
                screen_stem_titles[stem] = stitle
    for stem, cnt in screen_stem_counts.items():
        if cnt == 1 and stem not in screens_by_id:
            screens_by_id[stem] = screen_stem_titles[stem]

    # Flows
    flows: list[dict[str, Any]] = []
    for fl in specs_by_type.get("design/flow", []):
        fm = fl["frontmatter"]
        fl_id = _coerce_portal_str(fl.get("id"))
        fl_path = _coerce_portal_str(fl.get("path")) or None
        flow_type = _coerce_portal_str(fm.get("flow_type"), "client_internal")
        raw_steps = fm.get("steps", [])
        steps: list[Any] = []
        for st in raw_steps if isinstance(raw_steps, list) else []:
            if isinstance(st, dict):
                st_copy = dict(st)
                if "step" in st_copy:
                    raw_step = st_copy.get("step")
                    if isinstance(raw_step, int) and not isinstance(raw_step, bool):
                        st_copy["step"] = raw_step
                    else:
                        coerced_step = _coerce_portal_str(raw_step).strip()
                        st_copy["step"] = coerced_step if coerced_step else str(len(steps) + 1)
                for text_key in ("title", "action", "outcome"):
                    if text_key in st_copy:
                        st_copy[text_key] = _coerce_portal_str(st_copy.get(text_key))
                for ref_key in ("screen", "client", "target_screen"):
                    if ref_key in st_copy:
                        raw_ref = _coerce_portal_str(st_copy.get(ref_key)).strip()
                        st_copy[ref_key] = (_res(raw_ref, source_file_path=fl_path) or raw_ref) if raw_ref else ""
                steps.append(st_copy)
        body = fl.get("body", "")
        mermaid_steps = [s for s in steps if isinstance(s, dict)]
        mermaid = _extract_or_generate_flow_mermaid(
            fl_id,
            flow_type,
            mermaid_steps,
            body,
            clients_by_id=clients_by_id,
            screens_by_id=screens_by_id,
        )
        derived_clients = list(flw_to_clients.get(fl_id, []))
        flows.append(
            {
                "id": fl_id,
                "title": _coerce_portal_str(fl.get("title"), fl_id),
                "status": _coerce_portal_str(fm.get("status"), "active"),
                "flow_type": flow_type,
                "client": derived_clients[0] if derived_clients else None,
                "clients": derived_clients,
                "capabilities": flw_to_caps.get(fl_id, []),
                "steps": steps,
                "mermaid": mermaid,
                "body": body,
            }
        )

    def _coerce_named_or_scalar_items(raw_items: Any) -> list[Any]:
        if not isinstance(raw_items, list):
            return []
        normalized_items: list[Any] = []
        for entry in raw_items:
            if isinstance(entry, dict):
                entry_copy = dict(entry)
                if "name" in entry_copy:
                    entry_copy["name"] = _coerce_portal_str(entry_copy.get("name"))
                if "description" in entry_copy:
                    entry_copy["description"] = _coerce_portal_str(entry_copy.get("description"))
                normalized_items.append(entry_copy)
            else:
                coerced_entry = _coerce_portal_str(entry).strip()
                if coerced_entry:
                    normalized_items.append(coerced_entry)
        return normalized_items

    # UI Components
    ui_components: list[dict[str, Any]] = []
    for uic in specs_by_type.get("design/ui-component", []):
        fm = uic["frontmatter"]
        uic_id = _coerce_portal_str(uic.get("id"))
        uic_path = _coerce_portal_str(uic.get("path")) or None
        raw_uic_invs = fm.get("invariants")
        norm_uic_invs: list[dict[str, Any]] = []
        if isinstance(raw_uic_invs, list):
            for x in raw_uic_invs:
                if isinstance(x, dict):
                    inv_copy = dict(x)
                    inv_copy["id"] = _coerce_portal_str(inv_copy.get("id"))
                    inv_copy["rule"] = _coerce_portal_str(inv_copy.get("rule"))
                    if "test_binding" in inv_copy:
                        inv_copy["test_binding"] = _coerce_portal_str(inv_copy.get("test_binding"))
                    norm_uic_invs.append(inv_copy)
        ui_components.append(
            {
                "id": uic_id,
                "title": _coerce_portal_str(uic.get("title"), uic_id),
                "design_system": _res(
                    _coerce_portal_str(fm.get("design_system"), default_ds_id), source_file_path=uic_path
                )
                or default_ds_id,
                "category": _coerce_portal_str(fm.get("category"), "layouts"),
                "status": _coerce_portal_str(fm.get("status"), "active"),
                "variants": _coerce_named_or_scalar_items(fm.get("variants")),
                "states": _coerce_named_or_scalar_items(fm.get("states")),
                "invariants": norm_uic_invs,
                "body": uic["body"],
            }
        )

    # Screens and state machines
    screens: list[dict[str, Any]] = []
    for scr in specs_by_type.get("design/screen", []):
        fm = scr["frontmatter"]
        scr_id = _coerce_portal_str(scr.get("id"))
        states = _coerce_named_or_scalar_items(fm.get("states", []))
        raw_slots = fm.get("slots")
        slots = raw_slots if isinstance(raw_slots, dict) else {}
        mermaid_state = _generate_screen_state_mermaid(scr_id, states, [])
        owning_client = scr_to_client.get(scr_id, "N/A")
        screens.append(
            {
                "id": scr_id,
                "title": _coerce_portal_str(scr.get("title"), scr_id),
                "route": _coerce_portal_str(fm.get("route"), "/"),
                "client": owning_client,
                "system_ref": clt_to_ds.get(owning_client, default_ds_id),
                "states": states,
                "slots": slots,
                "capabilities": scr_to_caps.get(scr_id, []),
                "mermaid": mermaid_state,
                "body": scr.get("body", ""),
                "path": scr.get("path", ""),
            }
        )

    return {
        "systems": systems,
        "ui_components": ui_components,
        "screens": screens,
        "clients": clients,
        "flows": flows,
    }
