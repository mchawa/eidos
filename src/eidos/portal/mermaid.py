"""C4 Level 1-3 and UX Screen/Flow Mermaid diagram synthesis and directive sanitization for the Living Web Portal."""

import html
import re
from pathlib import Path
from typing import Any

from eidos.core.spec.mermaid_validator import extract_mermaid_blocks

_ACRONYM_MAP: dict[str, str] = {
    "ui": "UI",
    "ux": "UX",
    "api": "API",
    "cli": "CLI",
    "http": "HTTP",
    "https": "HTTPS",
    "json": "JSON",
    "sql": "SQL",
    "ai": "AI",
    "kpi": "KPI",
    "html": "HTML",
    "css": "CSS",
    "svg": "SVG",
    "url": "URL",
    "vcs": "VCS",
    "sdk": "SDK",
    "db": "DB",
    "id": "ID",
    "ast": "AST",
    "sse": "SSE",
    "spa": "SPA",
    "rrf": "RRF",
    "fts": "FTS",
    "c4": "C4",
    "xss": "XSS",
    "cors": "CORS",
    "wal": "WAL",
    "yaml": "YAML",
    "toc": "TOC",
    "onnx": "ONNX",
}

_ENTITY_PREFIX_RE = re.compile(
    r"^(?:SYS|ARCH|DOM|CAP|POL|PER|INV|DEC|CNT|CMP|CTR|DS|CLT|SCR|UIC|FLOW|DLT|EXP|MEM)-",
    re.IGNORECASE,
)

_RAW_INLINE_ID_RE = re.compile(
    r"\b(?:SYS|ARCH|DOM|CAP|POL|PER|INV|DEC|CNT|CMP|CTR|DS|CLT|SCR|UIC|FLOW|DLT|EXP|MEM)-[A-Z0-9_-]+\b"
)

_PAREN_CODE_RE = re.compile(r"\s*\((?:`[^`]+`|[\s,;&/:-]|and|or|plus|via|e\.g\.)+\)", re.IGNORECASE)

_CONTAINER_TYPE_LABELS: dict[str, str] = {
    "web_app": "Web App",
    "cli_app": "CLI App",
    "frontend_spa": "Web App",
    "mobile_app": "Mobile App",
    "desktop_app": "Desktop App",
    "library": "Library",
    "service": "Service",
    "microservice": "Microservice",
    "database": "Database",
    "storage": "Storage",
    "plugin": "Plugin",
    "extension": "Extension",
    "worker": "Background Worker",
    "background_worker": "Background Worker",
    "gateway": "API Gateway",
    "api_gateway": "API Gateway",
    "engine": "Engine",
    "package": "Package",
}

_PROTOCOL_LABELS: dict[str, str] = {
    "rest_http": "REST HTTP",
    "cli_args": "CLI",
    "python_protocol": "Python API",
    "openapi": "OpenAPI",
    "graphql": "GraphQL",
    "protobuf": "Protobuf",
    "asyncapi": "AsyncAPI",
    "json_schema": "JSON Schema",
    "json_rpc_stdio": "JSON-RPC Stdio",
    "code_interface": "Code Interface",
    "wsdl": "WSDL",
    "avro": "Avro",
    "sql_ddl": "SQL DDL",
    "trpc": "tRPC",
    "websocket": "WebSocket",
    "mcp": "MCP",
}


def _humanize_token(raw: str) -> str:
    """Convert raw Eidos slugs, snake_case, kebab-case, or CamelCase into clean Title Case."""
    text = str(raw or "").strip()
    if not text:
        return ""
    text = _ENTITY_PREFIX_RE.sub("", text)
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    text = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", text)
    text = re.sub(r"[_./-]+", " ", text)
    words: list[str] = []
    for part in text.split():
        low = part.lower()
        if low in _ACRONYM_MAP:
            words.append(_ACRONYM_MAP[low])
        elif part.isupper() and len(part) <= 3:
            words.append(part)
        else:
            words.append(part[0].upper() + part[1:].lower())
    return " ".join(words)


def _humanize_container_type(raw: str) -> str:
    """Return a clean human label for a container_type enum value."""
    key = str(raw or "").strip().lower()
    if key in _CONTAINER_TYPE_LABELS:
        return _CONTAINER_TYPE_LABELS[key]
    return _humanize_token(raw) or "Container"


def _humanize_protocol(raw: str, custom_protocol: str | None = None) -> str:
    """Return a clean human label for a contract protocol enum value (or custom_protocol when protocol == 'other')."""
    key = str(raw or "").strip().lower()
    if key == "other":
        custom = str(custom_protocol or "").strip()
        if custom:
            return custom
    if key in _PROTOCOL_LABELS:
        return _PROTOCOL_LABELS[key]
    return _humanize_token(raw) or "API"


def _clean_mermaid_summary(text: str, max_len: int = 140) -> str:
    """Summarize component prose for Mermaid cards without backticks, file refs, or raw entity IDs."""
    cleaned = str(text or "").strip()
    if not cleaned:
        return ""
    cleaned = _PAREN_CODE_RE.sub("", cleaned)
    cleaned = cleaned.replace("`", "")
    cleaned = _RAW_INLINE_ID_RE.sub(lambda m: _humanize_token(m.group(0)), cleaned)
    cleaned = re.sub(r"\s+([,.;:])", r"\1", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) > max_len:
        cut = cleaned[: max_len - 3].rsplit(" ", 1)[0].rstrip(" ,;:-")
        cleaned = f"{cut}..." if cut else cleaned[: max_len - 3] + "..."
    return cleaned


def _neutralize_mermaid_directives(text: str) -> str:
    """Iteratively collapse `%%` sequences so titles/labels can never inject Mermaid `%%{...}%%` directives."""
    out = str(text or "")
    while "%%" in out:
        out = out.replace("%%", "%")
    return out


def _escape_mermaid_html_text(text: str) -> str:
    """HTML-escape text for Mermaid v12 htmlLabels without emitting `&#x27;` (which Mermaid mangles)."""
    return html.escape(_neutralize_mermaid_directives(text), quote=True).replace("&#x27;", "'")


def _escape_mermaid_edge_label(text: str) -> str:
    """Escape dynamic text for a Mermaid v12 quoted flowchart edge label (`-->|\"...\"|`)."""
    cleaned = re.sub(r"[\r\n]+", " ", str(text or "")).replace("|", "/").replace('"', "'")
    return _escape_mermaid_html_text(cleaned).strip()


def _humanize_explicit_mermaid_block(block: str, lookup: dict[str, str]) -> str:
    """Resolve raw entity IDs inside visible labels and participant aliases of authored Mermaid blocks."""
    if not block:
        return block

    first_content_line = next(
        (ln.strip() for ln in block.splitlines() if ln.strip() and not ln.strip().startswith("%%")),
        "",
    )
    is_sequence = first_content_line.lower().startswith("sequencediagram")

    def _resolve_sequence_id(match: re.Match[str]) -> str:
        eid = match.group(0)
        resolved = lookup.get(eid) or _humanize_token(eid)
        return _sanitize_sequence_text(resolved) or eid

    def _resolve_flowchart_quoted_id(match: re.Match[str]) -> str:
        eid = match.group(0)
        resolved = lookup.get(eid) or _humanize_token(eid)
        return _escape_mermaid_edge_label(resolved)

    quoted_resolver = _resolve_sequence_id if is_sequence else _resolve_flowchart_quoted_id

    out_lines: list[str] = []
    for line in block.splitlines():
        alias_match = re.match(
            r"^(\s*(?:create\s+)?(?:participant|actor)\s+\S+\s+as\s+)(.+)$",
            line,
            re.IGNORECASE,
        )
        if alias_match:
            line = alias_match.group(1) + _RAW_INLINE_ID_RE.sub(_resolve_sequence_id, alias_match.group(2))
            out_lines.append(line)
            continue
        line = re.sub(
            r'"([^"]*)"',
            lambda m: '"' + _RAW_INLINE_ID_RE.sub(quoted_resolver, m.group(1)) + '"',
            line,
        )
        out_lines.append(line)
    return "\n".join(out_lines)


def _generate_c4_context_mermaid(
    personas: list[dict[str, Any]],
    system_id: str,
    system_title: str,
    external_systems: list[Any] | None = None,
) -> str:
    """Generate Mermaid syntax for C4 Level 1 System Context with human-readable labels."""
    display_title = str(system_title or "").strip() or _humanize_token(system_id) or "Software System"
    clean_title = _escape_mermaid_html_text(display_title.replace('"', "'"))
    lines = [
        "graph TD",
        "  classDef actor fill:#0284c7,stroke:#0369a1,color:#fff,stroke-width:2px,rx:6px;",
        "  classDef system fill:#059669,stroke:#047857,color:#fff,stroke-width:3px,rx:8px;",
        "  classDef external fill:#334155,stroke:#475569,color:#fff,stroke-width:2px,rx:6px;",
        "",
        f"  SYS[\"<div style='padding:10px 14px;font-size:15px;'><b>{clean_title}</b><br/><i>Software System</i></div>\"]:::system",
    ]

    ext_edges: list[tuple[str, str]] = []
    for idx, ext in enumerate(external_systems or []):
        if not ext:
            continue
        ext_node_id = f"EXT_{idx + 1}"
        if isinstance(ext, dict):
            raw_name = str(ext.get("name") or ext.get("title") or ext.get("id") or f"External System {idx + 1}").strip()
            raw_role = str(ext.get("role") or ext.get("description") or "External Integration").strip()
            raw_proto = str(ext.get("protocol") or ext.get("type") or "External System").strip()
        else:
            raw_name = str(ext).strip()
            raw_role = "External Integration"
            raw_proto = "External System"
        if not raw_name:
            continue
        ext_name = _escape_mermaid_html_text(raw_name.replace('"', "'"))
        ext_role = _escape_mermaid_html_text(raw_role.replace('"', "'"))
        ext_proto = _escape_mermaid_html_text(raw_proto.replace('"', "'"))
        lines.append(
            f"  {ext_node_id}[\"<div style='padding:8px 12px;'><b>{ext_name}</b><br/>{ext_role}<br/><i>{ext_proto}</i></div>\"]:::external"
        )
        ext_edges.append((ext_node_id, _escape_mermaid_edge_label(raw_proto)))

    for p in personas:
        pid = str(p.get("id") or "PER")
        ptitle = _escape_mermaid_html_text(str(p.get("title") or _humanize_token(pid)).replace('"', "'"))
        prole = _escape_mermaid_html_text(
            str(p.get("role") or _humanize_token(str(p.get("archetype") or "Stakeholder"))).replace('"', "'")
        )
        node_id = pid.replace("-", "_")
        lines.append(
            f"  {node_id}[\"<div style='padding:8px 12px;'><b>{ptitle}</b><br/><i>{prole}</i></div>\"]:::actor"
        )

    lines.append("")
    for p in personas:
        pid = str(p.get("id") or "PER")
        node_id = pid.replace("-", "_")
        lines.append(f"  {node_id} ==>|Interacts With| SYS")

    for ext_node_id, ext_proto in ext_edges:
        lines.append(f'  SYS ==>|"{ext_proto}"| {ext_node_id}')

    return "\n".join(lines)


GENERIC_TIERS: dict[str, dict[str, Any]] = {
    "tier_presentation": {
        "name": "Presentation & Interface Layer",
        "icon": "🖥️",
        "style_class": "uiContainer",
        "types": {"cli_app", "web_app", "frontend_spa", "mobile_app", "desktop_app", "gateway", "api_gateway", "ui"},
        "keywords": ("CLI", "PORTAL", "DOCS", "WEB", "UI", "FRONTEND", "APP", "GATEWAY"),
        "order": 1,
    },
    "tier_service": {
        "name": "Service & Processing Layer",
        "icon": "⚡",
        "style_class": "serviceContainer",
        "types": {
            "service",
            "microservice",
            "worker",
            "background_worker",
            "agent",
            "daemon",
            "job",
            "ml_pipeline",
            "pipeline",
        },
        "keywords": ("SERVICE", "WORKER", "DAEMON", "JOB", "PIPELINE"),
        "order": 2,
    },
    "tier_extensibility": {
        "name": "Extensibility & Agent Integration Layer",
        "icon": "🔌",
        "style_class": "extContainer",
        "types": {"plugin", "extension", "integration", "adapter", "hook"},
        "keywords": ("PLUGIN", "EXTENSION", "INTEGRATION", "ADAPTER", "HOOK"),
        "order": 3,
    },
    "tier_core": {
        "name": "Core Domain & Specification Engine",
        "icon": "⚙️",
        "style_class": "coreContainer",
        "types": {"library", "engine", "package", "sdk", "driver", "core"},
        "keywords": ("CORE", "ENGINE", "DOMAIN", "SDK", "LIB"),
        "order": 4,
    },
    "tier_persistence": {
        "name": "Knowledge Graph & Persistence Layer",
        "icon": "🗄️",
        "style_class": "dataContainer",
        "types": {"database", "storage", "cache", "data_store", "search_engine", "event_store"},
        "keywords": ("INDEX", "DB", "DATABASE", "STORAGE", "CACHE", "GRAPH", "SQLITE", "POSTGRES", "REDIS"),
        "order": 5,
    },
}


def _classify_container_tier(comp: dict[str, Any]) -> tuple[str, str]:
    """Classify a container into an architectural tier (tier_id, tier_name) generically."""
    raw_tier = comp.get("tier")
    if raw_tier:
        raw_slug = str(raw_tier).strip().lower()
        tier_key = f"tier_{raw_slug}" if not raw_slug.startswith("tier_") else raw_slug
        if tier_key in GENERIC_TIERS:
            return (tier_key, GENERIC_TIERS[tier_key]["name"])
        clean_slug = tier_key.replace("tier_", "")
        custom_name = clean_slug.replace("_", " ").replace("-", " ").title() + " Layer"
        return (tier_key, custom_name)

    ctype = str(comp.get("container_type", "")).strip().lower()
    for t_id, meta in sorted(GENERIC_TIERS.items(), key=lambda x: x[1]["order"]):
        if ctype in meta["types"]:
            return (t_id, meta["name"])

    cid = str(comp.get("id", "")).upper()
    ctitle = str(comp.get("title", "")).upper()
    for t_id, meta in sorted(GENERIC_TIERS.items(), key=lambda x: x[1]["order"]):
        if any(k in cid or k in ctitle for k in meta["keywords"]):
            return (t_id, meta["name"])

    return ("tier_core", GENERIC_TIERS["tier_core"]["name"])


def _append_actor_edge(
    actor_edge_lines: list[str],
    actor_node: str,
    ep: dict[str, Any],
    label: str,
) -> str:
    """Append a sanitized actor-to-entrypoint Mermaid edge and return the target node ID."""
    ep_node = str(ep["id"]).replace("-", "_")
    clean_l = _escape_mermaid_edge_label(label)
    actor_edge_lines.append(f'  {actor_node} ==>|"{clean_l}"| {ep_node}')
    return ep_node


def _generate_c4_containers_mermaid(
    components: list[dict[str, Any]],
    system_id: str = "SYS-001",
    system_title: str = "System Architecture",
    contracts: list[dict[str, Any]] | None = None,
    personas: list[dict[str, Any]] | None = None,
) -> str:
    """Generate Mermaid syntax for C4 Level 2 Containers with human-readable labels and tiered hierarchy."""
    display_sys = str(system_title or "").strip() or _humanize_token(system_id) or "System Architecture"
    clean_sys_title = _escape_mermaid_html_text(display_sys.replace('"', "'"))
    lines = [
        "graph TD",
        "  classDef uiContainer fill:#0284c7,stroke:#0369a1,color:#fff,stroke-width:2px,rx:8px;",
        "  classDef serviceContainer fill:#d97706,stroke:#b45309,color:#fff,stroke-width:2px,rx:8px;",
        "  classDef extContainer fill:#7c3aed,stroke:#6d28d9,color:#fff,stroke-width:2px,rx:8px;",
        "  classDef coreContainer fill:#4338ca,stroke:#3730a3,color:#fff,stroke-width:3px,rx:8px;",
        "  classDef dataContainer fill:#0f766e,stroke:#115e59,color:#fff,stroke-width:2px,rx:6px;",
        "  classDef customContainer fill:#475569,stroke:#334155,color:#fff,stroke-width:2px,rx:6px;",
        "  classDef actor fill:#0d9488,stroke:#0f766e,color:#fff,stroke-width:2px,rx:6px;",
        "  classDef external fill:#334155,stroke:#475569,color:#cbd5e1,stroke-width:1.5px,rx:6px,stroke-dasharray: 4 4;",
        "",
    ]

    # 1. Identify Entrypoint / Presentation Containers
    entrypoints = [
        c
        for c in components
        if c.get("tier") == "tier_presentation"
        or c.get("container_type")
        in (
            "cli_app",
            "web_app",
            "frontend_spa",
            "mobile_app",
            "desktop_app",
            "gateway",
            "api_gateway",
        )
    ]
    if not entrypoints and components:
        entrypoints = [components[0]]

    # 2. Upstream Personas & Actor Nodes (Generically harvested)
    actor_lines: list[str] = []
    actor_edge_lines: list[str] = []
    actor_nodes_rendered: list[str] = []

    personas_list = personas or []
    if personas_list:
        for p in personas_list:
            pid = str(p.get("id") or "PER")
            node_id = pid.replace("-", "_")
            ptitle = _escape_mermaid_html_text(str(p.get("title") or _humanize_token(pid)).replace('"', "'"))
            prole = _escape_mermaid_html_text(
                str(p.get("role") or _humanize_token(str(p.get("archetype") or "Stakeholder"))).replace('"', "'")
            )

            actor_lines.append(
                f"  {node_id}[\"<div style='padding:6px 10px;'><b>{ptitle}</b><br/><i>{prole}</i></div>\"]:::actor"
            )
            actor_nodes_rendered.append(node_id)

            p_text = f"{pid} {ptitle} {prole} {p.get('role_type', '')}".lower()
            connected = False

            for ep in entrypoints:
                ep_type = ep.get("container_type", "")
                if ep_type == "cli_app" and any(k in p_text for k in ("developer", "engineer", "agent", "dev", "tech")):
                    _append_actor_edge(actor_edge_lines, node_id, ep, "Runs CLI Commands")
                    connected = True
                elif ep_type in ("web_app", "frontend_spa") and any(
                    k in p_text for k in ("product", "design", "architect", "lead", "user", "manager")
                ):
                    _append_actor_edge(actor_edge_lines, node_id, ep, "Browses Web Application")
                    connected = True

            if not connected and entrypoints:
                first_ep = entrypoints[0]
                label = "Runs Commands" if first_ep.get("container_type") == "cli_app" else "Interacts With"
                _append_actor_edge(actor_edge_lines, node_id, first_ep, label)
    else:
        actor_lines.append(
            "  ACTOR_USERS[\"<div style='padding:6px 10px;'><b>System Users &amp; Clients</b><br/><i>Primary Users</i></div>\"]:::actor"
        )
        actor_nodes_rendered.append("ACTOR_USERS")
        for ep in entrypoints:
            label = "Runs Commands" if ep.get("container_type") == "cli_app" else "Accesses Interface"
            _append_actor_edge(actor_edge_lines, "ACTOR_USERS", ep, label)

    # Ensure every entrypoint has at least one incoming actor connection
    connected_ep_nodes = {line.split()[-1] for line in actor_edge_lines}
    for ep in entrypoints:
        ep_node = str(ep["id"]).replace("-", "_")
        if ep_node not in connected_ep_nodes and actor_nodes_rendered:
            label = (
                "Browses Application" if ep.get("container_type") in ("web_app", "frontend_spa") else "Interacts With"
            )
            _append_actor_edge(actor_edge_lines, actor_nodes_rendered[0], ep, label)

    if actor_lines:
        lines.extend(actor_lines)
        lines.append("")

    # 3. System Boundary & Tiered Subgraphs (Generically grouped and ordered)
    lines.append(f'  subgraph SYS_BOUNDARY ["📦 System Boundary: {clean_sys_title}"]')

    containers_by_tier: dict[str, list[dict[str, Any]]] = {}
    for c in components:
        t_id = str(c.get("tier") or _classify_container_tier(c)[0])
        containers_by_tier.setdefault(t_id, []).append(c)

    active_tier_ids = sorted(
        [t for t in containers_by_tier if containers_by_tier[t]],
        key=lambda t: GENERIC_TIERS.get(t, {}).get("order", 99),
    )

    used_subgraph_keys: set[str] = set()
    for idx, t_id in enumerate(active_tier_ids, start=1):
        tier_containers = containers_by_tier[t_id]
        if t_id in GENERIC_TIERS:
            meta = GENERIC_TIERS[t_id]
            tier_title = f"{meta['icon']} Tier {idx}: {_escape_mermaid_html_text(meta['name'])}"
            style_class = meta["style_class"]
        else:
            raw_slug = str(t_id).replace("tier_", "").replace("_", " ").replace("-", " ").title()
            clean_slug = _escape_mermaid_html_text(raw_slug.replace('"', "'")).replace("[", "(").replace("]", ")")
            tier_title = f"📦 Tier {idx}: {clean_slug} Layer"
            style_class = "customContainer"

        safe_tier_key = re.sub(r"[^A-Za-z0-9_]", "_", str(t_id).upper()).strip("_") or "CUSTOM"
        subgraph_key = f"SUB_{safe_tier_key}"
        if subgraph_key in used_subgraph_keys:
            subgraph_key = f"{subgraph_key}_{idx}"
        used_subgraph_keys.add(subgraph_key)
        lines.append(f'    subgraph {subgraph_key} ["{tier_title}"]')
        for c in tier_containers:
            cid = c["id"]
            node_id = cid.replace("-", "_")
            ctitle = _escape_mermaid_html_text(str(c.get("title") or _humanize_token(cid)).replace('"', "'"))
            ctype = _escape_mermaid_html_text(
                _humanize_container_type(str(c.get("container_type") or "container")).replace('"', "'")
            )
            lines.append(
                f"      {node_id}[\"<div style='padding:8px 12px;'><b>{ctitle}</b><br/><i>{ctype}</i></div>\"]:::{style_class}"
            )
        lines.append("    end")

    lines.append("  end")
    lines.append("")

    # 4. Harvest External Backing Services Dynamically
    ext_service_nodes: dict[str, dict[str, Any]] = {}
    ext_edge_lines: list[str] = []

    for c in components:
        c_node = c["id"].replace("-", "_")
        deps = c.get("dependencies", {})
        ext_list = deps.get("external_services", []) if isinstance(deps, dict) else []

        for ext in ext_list:
            raw_name = str(ext).strip()
            if not raw_name:
                continue

            m = re.match(r"^([^(]+)(?:\(([^)]+)\))?", raw_name)
            if m:
                main_title = m.group(1).strip()
                sub_title = (m.group(2) or "External System").strip()
            else:
                main_title = raw_name
                sub_title = "External System"

            slug = re.sub(r"[^A-Za-z0-9]+", "_", main_title).strip("_").upper()
            if not slug:
                slug = "EXTERNAL"
            ext_node_id = f"EXT_{slug}"

            if ext_node_id not in ext_service_nodes:
                ext_service_nodes[ext_node_id] = {
                    "id": ext_node_id,
                    "title": _escape_mermaid_html_text(main_title.replace('"', "'")),
                    "sub": _escape_mermaid_html_text(
                        (sub_title[:80] + ("..." if len(sub_title) > 80 else "")).replace('"', "'")
                    ),
                }

            name_lower = raw_name.lower()
            if any(k in name_lower for k in ("git", "vcs", "repo", "filesystem")):
                edge_label = "Tracks & Syncs Files"
            elif any(k in name_lower for k in ("sqlite", "postgres", "mysql", "redis", "database", "db")):
                edge_label = "Persists Relational Data"
            elif any(k in name_lower for k in ("browser", "chrome", "firefox", "safari")):
                edge_label = "Serves Web Application"
            elif any(k in name_lower for k in ("ide", "cursor", "claude", "agent", "editor", "vscode")):
                edge_label = "Syncs Tooling & Rules"
            elif any(k in name_lower for k in ("pages", "host", "s3", "cloud", "deploy")):
                edge_label = "Deploys Static Site"
            elif any(k in name_lower for k in ("terminal", "shell", "stdout")):
                edge_label = "Streams Command Output"
            else:
                edge_label = "Integrates With"

            clean_edge_l = _escape_mermaid_edge_label(edge_label)
            ext_edge_lines.append(f'  {c_node} -.->|"{clean_edge_l}"| {ext_node_id}')

    if ext_service_nodes:
        for ext in ext_service_nodes.values():
            lines.append(
                f"  {ext['id']}[\"<div style='padding:6px 10px;'><b>{ext['title']}</b><br/><i>{ext['sub']}</i></div>\"]:::external"
            )
        lines.append("")

    # 5. Upstream Actor -> Entrypoint Connections
    if actor_edge_lines:
        lines.extend(actor_edge_lines)
        lines.append("")

    # 6. Inter-Container Dependency Connections (Dynamically resolved)
    comps_by_id = {c["id"]: c for c in components}
    contracts_by_id = {ct["id"]: ct for ct in (contracts or [])}
    drawn_connections: set[tuple[str, str]] = set()
    container_edge_lines: list[str] = []

    def _contract_titles(ids: list[str]) -> str:
        resolved = [str((contracts_by_id.get(cid) or {}).get("title") or _humanize_token(cid)) for cid in ids]
        return ", ".join(resolved)

    for c in components:
        src_id = c["id"]
        src_node = src_id.replace("-", "_")
        deps = c.get("dependencies", {})
        int_deps = deps.get("internal_containers", []) if isinstance(deps, dict) else []
        src_contracts = c.get("contracts", {})
        consumes = src_contracts.get("consumes", []) if isinstance(src_contracts, dict) else []

        for dep_item in int_deps:
            tgt_id = str(dep_item).strip()
            if not tgt_id or tgt_id not in comps_by_id or tgt_id == src_id:
                continue

            edge_key = (src_id, tgt_id)
            if edge_key in drawn_connections:
                continue
            drawn_connections.add(edge_key)

            tgt_c = comps_by_id[tgt_id]
            tgt_node = tgt_id.replace("-", "_")
            tgt_contracts = tgt_c.get("contracts", {})
            tgt_provides = tgt_contracts.get("provides", []) if isinstance(tgt_contracts, dict) else []

            # 1. Matching consumed contract or target-provided contract
            matching_contracts = [ctr for ctr in consumes if ctr in tgt_provides]
            chosen_ctrs = matching_contracts or tgt_provides
            if chosen_ctrs:
                ctr_id = chosen_ctrs[0]
                ctr_meta = contracts_by_id.get(ctr_id, {})
                proto = ctr_meta.get("protocol")
                custom_proto = ctr_meta.get("custom_protocol")
                titles_str = _contract_titles(chosen_ctrs)
                label = f"{_humanize_protocol(proto, custom_proto)} • {titles_str}" if proto else f"Uses {titles_str}"
            # 3. Database / Storage target
            elif tgt_c.get("container_type") in ("database", "storage") or any(
                k in tgt_id for k in ("INDEX", "DB", "STORAGE", "SQLITE", "SQL")
            ):
                label = "Queries & Stores Data"
            # 4. Service / Worker target
            elif tgt_c.get("container_type") in ("worker", "background_worker", "agent", "job", "ml_pipeline"):
                label = "Dispatches Tasks & Events"
            elif tgt_c.get("container_type") in ("service", "microservice", "daemon"):
                label = "Service API Calls"
            # 5. Library / Engine target
            elif tgt_c.get("container_type") in ("library", "engine", "package", "sdk", "driver", "core"):
                runtime_lower = str(tgt_c.get("runtime", "")).lower()
                if "python" in runtime_lower or "py" in runtime_lower:
                    label = "In-Process Python API"
                elif "rust" in runtime_lower:
                    label = "In-Process Rust API"
                elif "go" in runtime_lower:
                    label = "In-Process Go API"
                elif any(k in runtime_lower for k in ("typescript", "ts", "node", "javascript")):
                    label = "In-Process TypeScript API"
                else:
                    label = "In-Process Library API"
            else:
                label = "Depends On"

            clean_l = _escape_mermaid_edge_label(label)
            container_edge_lines.append(f'  {src_node} -->|"{clean_l}"| {tgt_node}')

    # Fallback if no container dependencies were declared in frontmatter
    if not drawn_connections:
        core_c = next((c for c in components if c.get("tier") == "tier_core" or "CORE" in c["id"]), None)
        if core_c:
            core_node = core_c["id"].replace("-", "_")
            for c in components:
                if c["id"] != core_c["id"]:
                    node_id = c["id"].replace("-", "_")
                    container_edge_lines.append(f'  {node_id} -->|"Depends On"| {core_node}')

    if container_edge_lines:
        lines.extend(container_edge_lines)

    # 7. Downstream Container -> External Service Integrations
    if ext_edge_lines:
        lines.append("")
        lines.extend(ext_edge_lines)

    return "\n".join(lines)


def _generate_c4_component_mermaid(
    component: dict[str, Any],
    all_components: list[dict[str, Any]],
    *,
    contracts: list[dict[str, Any]] | None = None,
) -> str:
    """Generate Mermaid syntax for a container's internal component breakdown with human-readable labels."""
    cid = str(component.get("id") or "CNT")
    clean_title = _escape_mermaid_html_text(str(component.get("title") or _humanize_token(cid)).replace('"', "'"))
    internals = component.get("internal_components") or []
    box_id = f"subgraph_{cid.replace('-', '_')}"
    comps_by_id = {str(c.get("id")): c for c in (all_components or []) if c.get("id")}
    contracts_by_id = {str(ct.get("id")): ct for ct in (contracts or []) if ct.get("id")}

    lines = [
        "graph TD",
        "  classDef module fill:#1e1b4b,stroke:#6366f1,color:#fff,stroke-width:2px,rx:8px;",
        "  classDef peer fill:#1e293b,stroke:#475569,color:#94a3b8,stroke-width:1.5px,rx:6px,stroke-dasharray: 4 4;",
        "  classDef contract fill:#064e3b,stroke:#10b981,color:#fff,stroke-width:2px,rx:6px;",
        "",
        f'  subgraph {box_id} ["📦 {clean_title}"]',
    ]

    mod_ids: list[str] = []
    if not internals:
        fallback_id = f"mod_{cid.replace('-', '_')}_main"
        mod_ids.append(fallback_id)
        lines.append(
            f"    {fallback_id}[\"<div style='padding:10px 14px;min-width:260px;max-width:400px;white-space:normal;word-break:break-word;'><b>{clean_title}</b><br/><i>Core Logic</i></div>\"]:::module"
        )
    else:
        mod_node_by_ref: dict[str, str] = {}
        for idx, mod in enumerate(internals):
            mid = mod.get("id")
            raw_mtitle = str(mod.get("title") or "").strip()
            if not raw_mtitle or raw_mtitle == mid:
                display_mtitle = _humanize_token(str(mid or f"Module {idx + 1}"))
            elif " " not in raw_mtitle and not raw_mtitle.isupper():
                display_mtitle = _humanize_token(raw_mtitle)
            else:
                display_mtitle = raw_mtitle
            display_mtitle = display_mtitle.replace('"', "'")
            resp = _clean_mermaid_summary(str(mod.get("responsibility") or "")).replace('"', "'")
            if isinstance(mid, str) and mid.strip():
                mod_id = f"mod_{re.sub(r'[^a-zA-Z0-9_]', '_', mid.strip())}"
            else:
                mod_id = f"mod_{cid.replace('-', '_')}_{idx}"
            mod_ids.append(mod_id)
            if isinstance(mid, str) and mid.strip():
                mod_node_by_ref[mid.strip()] = mod_id
            if raw_mtitle:
                mod_node_by_ref[raw_mtitle] = mod_id
            resp_html = (
                f"<br/><span style='font-size:11px;color:#cbd5e1;'>{_escape_mermaid_html_text(resp)}</span>"
                if resp
                else ""
            )
            lines.append(
                f"    {mod_id}[\"<div style='padding:10px 14px;text-align:left;min-width:260px;max-width:400px;white-space:normal;word-break:break-word;line-height:1.45;'>"
                f'<b>{_escape_mermaid_html_text(display_mtitle)}</b>{resp_html}</div>"]:::module'
            )

        # Render intra-container component dependencies derived via AST imports
        drawn_mod_edges: set[tuple[str, str]] = set()
        for idx, mod in enumerate(internals):
            src_mod_id = mod_ids[idx]
            dep_targets = [
                str(item) for item in (mod.get("consumes_components") or mod.get("dependencies") or []) if item
            ]
            for tgt_ref in dep_targets:
                tgt_mod_id = mod_node_by_ref.get(tgt_ref.strip())
                if tgt_mod_id and tgt_mod_id != src_mod_id and (src_mod_id, tgt_mod_id) not in drawn_mod_edges:
                    drawn_mod_edges.add((src_mod_id, tgt_mod_id))
                    lines.append(f"    {src_mod_id} -.-> {tgt_mod_id}")

    lines.append("  end")

    # Inbound / Outbound peer container dependencies
    deps = component.get("dependencies") or {}
    int_deps = (deps.get("internal_containers") or []) if isinstance(deps, dict) else []
    for raw_dep in int_deps:
        dep_id = (
            (str(raw_dep.get("id") or raw_dep.get("container") or "") if isinstance(raw_dep, dict) else str(raw_dep))
            .split("(", 1)[0]
            .strip()
        )
        if dep_id and dep_id != cid:
            peer_node = f"peer_{re.sub(r'[^a-zA-Z0-9_]', '_', dep_id)}"
            peer_title = str((comps_by_id.get(dep_id) or {}).get("title") or _humanize_token(dep_id)).replace('"', "'")
            lines.append(
                f"  {peer_node}[\"<div style='padding:8px 12px;'><b>{_escape_mermaid_html_text(peer_title)}</b><br/><i>Related Container</i></div>\"]:::peer"
            )
            lines.append(f'  {mod_ids[0]} ==>|"Depends On"| {peer_node}')

    # Provided contracts
    contracts_cfg = component.get("contracts") or {}
    provides = (contracts_cfg.get("provides") or []) if isinstance(contracts_cfg, dict) else []
    for raw_ctr in provides:
        ctr_id = (str(raw_ctr.get("id") or "") if isinstance(raw_ctr, dict) else str(raw_ctr)).split("(", 1)[0].strip()
        if not ctr_id:
            continue
        ctr_node = f"ctr_{re.sub(r'[^a-zA-Z0-9_]', '_', ctr_id)}"
        ctr_title = str((contracts_by_id.get(ctr_id) or {}).get("title") or _humanize_token(ctr_id)).replace('"', "'")
        lines.append(
            f"  {ctr_node}[\"<div style='padding:8px 12px;'><b>{_escape_mermaid_html_text(ctr_title)}</b><br/><i>Interface Contract</i></div>\"]:::contract"
        )
        lines.append(f'  {mod_ids[-1]} -->|"Provides Interface"| {ctr_node}')

    return "\n".join(lines)


_STATE_MERMAID_RESERVED_IDS: frozenset[str] = frozenset(
    {
        "accdescr",
        "acctitle",
        "as",
        "call",
        "class",
        "classdef",
        "click",
        "default",
        "direction",
        "end",
        "hide",
        "href",
        "left",
        "note",
        "right",
        "scale",
        "state",
        "statediagram",
        "style",
        "title",
        "width",
    }
)

_SEQUENCE_MERMAID_RESERVED_IDS: frozenset[str] = frozenset(
    {
        "accdescr",
        "acctitle",
        "activate",
        "actor",
        "alt",
        "and",
        "as",
        "autonumber",
        "box",
        "break",
        "create",
        "critical",
        "deactivate",
        "destroy",
        "details",
        "else",
        "end",
        "left",
        "link",
        "links",
        "loop",
        "note",
        "off",
        "opt",
        "option",
        "over",
        "par",
        "par_over",
        "participant",
        "properties",
        "rect",
        "right",
        "sequencediagram",
        "title",
    }
)


def _sanitize_state_transition_label(raw: Any) -> str:
    """Sanitize a Mermaid v12 `stateDiagram-v2` transition description without `;`-bearing HTML entities."""
    text = re.sub(r"[\r\n]+", " ", str(raw or ""))
    text = text.replace(";", ",").replace(":", " - ").replace('"', "'")
    text = _neutralize_mermaid_directives(text.replace("<", "\u2039").replace(">", "\u203a"))
    cleaned = " ".join(text.split()).strip()
    return cleaned or "action"


def _generate_screen_state_mermaid(screen_id: str, states: list[Any], transitions: list[dict[str, Any]]) -> str:
    """Generate Mermaid stateDiagram-v2 syntax for screen state transitions with humanized labels."""

    def _sanitize_state_id(raw_val: Any, fallback_idx: int = 0) -> str:
        raw_str = str(raw_val or "").strip()
        cleaned = re.sub(r"[^a-zA-Z0-9_]", "_", raw_str).strip("_")
        if not cleaned:
            return f"state_{fallback_idx}"
        if cleaned.lower() in _STATE_MERMAID_RESERVED_IDS or cleaned[0].isdigit():
            return f"st_{cleaned}"
        return cleaned

    clean_id = _sanitize_state_id(screen_id or "screen", 0)
    lines = ["stateDiagram-v2", "  direction LR"]
    if not states:
        display_screen = _escape_mermaid_html_text((_humanize_token(screen_id) or "Screen").replace('"', "'"))
        lines.append(f'  state "{display_screen}" as {clean_id}')
        lines.append(f"  [*] --> {clean_id}")
        return "\n".join(lines)

    state_names: list[str] = []
    raw_to_sid: dict[str, str] = {}
    used_sids: set[str] = set()
    for idx, s in enumerate(states):
        raw_name = (s.get("name") or s.get("id") or f"state_{idx}") if isinstance(s, dict) else (s or f"state_{idx}")
        raw_key = str(raw_name).strip()
        if raw_key in raw_to_sid:
            state_names.append(raw_to_sid[raw_key])
            continue
        base_sid = _sanitize_state_id(raw_name, idx)
        sid = base_sid
        suffix_n = 2
        while sid in used_sids:
            sid = f"{base_sid}_{suffix_n}"
            suffix_n += 1
        used_sids.add(sid)
        raw_to_sid[raw_key] = sid
        state_names.append(sid)
        human_label = _escape_mermaid_html_text((_humanize_token(str(raw_name)) or sid).replace('"', "'"))
        lines.append(f'  state "{human_label}" as {sid}')

    lines.append(f"  [*] --> {state_names[0]}")
    for t in transitions or []:
        if not isinstance(t, dict):
            continue
        raw_src = str(t.get("from_state") or "").strip()
        raw_dst = str(t.get("to_state") or "").strip()
        src = (raw_to_sid.get(raw_src) or _sanitize_state_id(raw_src, 0)) if raw_src else state_names[0]
        dst = (
            (raw_to_sid.get(raw_dst) or _sanitize_state_id(raw_dst, len(state_names) - 1))
            if raw_dst
            else state_names[-1]
        )
        trigger = _sanitize_state_transition_label(t.get("action") or "action")
        lines.append(f"  {src} --> {dst}: {trigger}")

    if not transitions and len(state_names) > 1:
        for i in range(len(state_names) - 1):
            lines.append(f"  {state_names[i]} --> {state_names[i + 1]}")

    return "\n".join(lines)


def _decode_mermaid_entities(text: str) -> str:
    """Iteratively decode HTML entities and Mermaid's native `#<dec>;` / `#x<hex>;` / `#<name>;` entities."""
    cur = text
    for _ in range(5):
        unescaped = html.unescape(cur)
        expanded = re.sub(
            r"(?<!&)#([0-9]+|[xX][0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]*);",
            lambda m: f"&#{m.group(1)};" if re.fullmatch(r"[0-9]+|[xX][0-9a-fA-F]+", m.group(1)) else f"&{m.group(1)};",
            unescaped,
        )
        nxt = html.unescape(expanded)
        if nxt == cur:
            break
        cur = nxt
    return cur


_MERMAID_EDGE_OP_RE = re.compile(r"^(?:--|==|-\.|\|\||\}\{|\|<|->|->>|-x|-\)|o--|\*--|:)")
_MERMAID_EDGE_TOKEN_RE = re.compile(
    r"^(?:<?(?:--+|=+|-\.+-?|~+)[>ox]?|[ox<*]--+[>ox]?|\.\.[>|]|<\|--|--\|>|->>?|-->>?|-x|-\)|[|}o][|}o]--[o{|][o{|]|<--?>?|:)$"
)


def _is_unsafe_mermaid_click_statement(stmt: str) -> bool:
    """Return True when a Mermaid statement is a `click` directive using JS callbacks or unsafe URI schemes."""
    s = stmt.strip()
    m_click = re.match(r"^click\s+(\S+)\s+([\s\S]+)$", s, flags=re.IGNORECASE)
    if not m_click:
        return False
    node_id = m_click.group(1)
    rest = m_click.group(2).strip()
    # Exclude valid diagram edges where a node/participant/entity happens to be named `click`
    if _MERMAID_EDGE_TOKEN_RE.match(node_id) or _MERMAID_EDGE_OP_RE.match(rest):
        return False
    # 1. Strip any `click ... call ...` directive (including Gantt `click id href "..." call fn()`)
    unquoted_rest = re.sub(r'"[^"]*"|\'[^\']*\'', " ", rest)
    if re.search(r"\bcall\b", unquoted_rest, flags=re.IGNORECASE):
        return True
    # 2. Strip control-char / entity-obfuscated dangerous URL schemes
    decoded = _decode_mermaid_entities(rest)
    compact = re.sub(r"[\x00-\x20\x7f\ufffd]+", "", decoded)
    if re.search(r"(?:javascript|data|vbscript)\s*:", decoded, flags=re.IGNORECASE) or re.search(
        r"(?:javascript|data|vbscript):", compact, flags=re.IGNORECASE
    ):
        return True
    # 3. Allow safe http/https/relative href directives; strip callback-without-`call` directives
    m = re.match(
        r'^(?:href\s+)?(["\'])(.*?)\1(?:\s+(["\'])(?:(?!\3).)*\3)?(?:\s+_(?:self|blank|parent|top))?\s*$',
        rest,
        flags=re.IGNORECASE,
    )
    if not m:
        return True
    raw_url = _decode_mermaid_entities(m.group(2))
    normalized_url = re.sub(r"[\x00-\x20\x7f\ufffd]+", "", raw_url)
    scheme_match = re.match(r"^([A-Za-z][A-Za-z0-9+.-]*):", normalized_url)
    return bool(scheme_match and scheme_match.group(1).lower() not in ("http", "https"))


def _split_mermaid_statements(line: str) -> list[str]:
    """Split a Mermaid line on unquoted ';' delimiters while preserving double-quoted strings and entities."""
    parts: list[str] = []
    cur: list[str] = []
    in_q = False
    bracket_depth = 0
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if in_q:
            cur.append(ch)
            if ch == '"':
                in_q = False
            i += 1
            continue
        if ch == '"':
            in_q = True
            cur.append(ch)
        elif ch in "[({":
            bracket_depth += 1
            cur.append(ch)
        elif ch in "])}":
            if bracket_depth > 0:
                bracket_depth -= 1
            cur.append(ch)
        elif ch == ";":
            cur_s = "".join(cur)
            next_is_click = bool(re.match(r"^\s*click\b", line[i + 1 :], flags=re.IGNORECASE))
            is_html_entity = bool(re.search(r"&(?:[A-Za-z][A-Za-z0-9]*|#[0-9]+|#x[0-9a-fA-F]+)$", cur_s))
            is_mermaid_num_entity = (
                bool(re.search(r"#[0-9]+$", cur_s))
                and not re.match(r"^\s*(?:style|classDef|linkStyle)\b", cur_s, flags=re.IGNORECASE)
                and not re.search(r"(?:fill|stroke|color|background)\s*:\s*#[0-9]+$", cur_s, flags=re.IGNORECASE)
            )
            if (is_html_entity or is_mermaid_num_entity) and not (bracket_depth == 0 and next_is_click):
                cur.append(ch)
            else:
                parts.append(cur_s)
                cur = []
                bracket_depth = 0
        else:
            cur.append(ch)
        i += 1
    parts.append("".join(cur))
    return parts


def _sanitize_mermaid_block(raw_code: str) -> str:
    """Strip unsafe Mermaid directives (`%%{init:...}%%`, YAML frontmatter config) and JS/URI click callbacks."""
    cleaned = re.sub(r"\r\n?", "\n", raw_code or "")
    # Iteratively strip leading whitespace/BOM, Mermaid v12 YAML frontmatter, `%%{...}%%` directives,
    # and unsafe click statements to a fixed point to defeat asymmetric indent, Unicode whitespace/BOM,
    # stacked frontmatters, and directive/click smuggling payloads.
    while True:
        next_cleaned = re.sub(r"^[\s\ufeff]+", "", cleaned)
        next_cleaned = re.sub(
            r"^---(?:[^\S\n]|\ufeff)*\n(?:[\s\S]*?\n)?(?:[^\S\n]|\ufeff)*---(?:[^\S\n]|\ufeff)*(?:\n|\Z)",
            "",
            next_cleaned,
        )
        next_cleaned = re.sub(r"%%\{[\s\S]*?(?:\}%%|\Z)", "", next_cleaned)
        safe_lines: list[str] = []
        for line in next_cleaned.split("\n"):
            stmts = _split_mermaid_statements(line)
            kept = [s for s in stmts if not _is_unsafe_mermaid_click_statement(s)]
            if len(kept) == len(stmts):
                safe_lines.append(line)
                continue
            non_empty = [s.strip() for s in kept if s.strip()]
            if non_empty:
                indent_match = re.match(r"^(\s*)", line)
                indent = indent_match.group(1) if indent_match else ""
                safe_lines.append(f"{indent}{'; '.join(non_empty)}")
        next_cleaned = "\n".join(safe_lines)
        if next_cleaned == cleaned:
            break
        cleaned = next_cleaned
    return cleaned.strip()


_SEQ_ESCAPE_TABLE = str.maketrans({"#": "#35;", ";": "#59;", "<": "#60;", ">": "#62;", '"': "#34;"})


def _sanitize_sequence_text(raw: str) -> str:
    """Sanitize prose for Mermaid v12 sequenceDiagram using Mermaid numeric entity codes (never HTML named entities or raw `;`)."""
    text = _neutralize_mermaid_directives(re.sub(r"[\r\n]+", " ", raw or "")).translate(_SEQ_ESCAPE_TABLE)
    return re.sub(r"\s+", " ", text).strip()


def _extract_or_generate_flow_mermaid(
    flow_id: str,
    flow_type: str,
    steps: list[dict[str, Any]],
    body: str,
    *,
    clients_by_id: dict[str, str] | None = None,
    screens_by_id: dict[str, str] | None = None,
) -> str:
    """Extract authored Mermaid block from spec body or generate human-labeled flow from steps."""
    clt_lookup = clients_by_id or {}
    scr_lookup = screens_by_id or {}

    first_block = next((b for b in extract_mermaid_blocks(body or "") if not b.unclosed and b.code.strip()), None)
    if first_block is not None:
        sanitized = _sanitize_mermaid_block(first_block.code.strip())
        if not sanitized:
            return "flowchart LR\n  Start --> End"
        combined_lookup = {**scr_lookup, **clt_lookup}
        humanized = _humanize_explicit_mermaid_block(sanitized, combined_lookup)
        resanitized = _sanitize_mermaid_block(humanized)
        return resanitized or "flowchart LR\n  Start --> End"

    if not steps:
        return "flowchart LR\n  Start --> End"

    def _resolve_client_label(raw_clt: str) -> str:
        key = raw_clt.strip()
        if key in clt_lookup:
            return clt_lookup[key]
        if _ENTITY_PREFIX_RE.match(key):
            return _humanize_token(key)
        return key

    def _resolve_screen_label(raw_scr: str) -> str:
        key = raw_scr.strip()
        if not key:
            return ""
        stem = Path(key).stem
        if key in scr_lookup:
            return scr_lookup[key]
        if stem in scr_lookup:
            return scr_lookup[stem]
        return _humanize_token(stem)

    if flow_type == "cross_client":
        lines = ["sequenceDiagram", "  autonumber"]
        participants: list[str] = []
        for s in steps:
            if not isinstance(s, dict):
                continue
            clt = str(s.get("client") or "Client")
            if clt not in participants:
                participants.append(clt)
        if not participants:
            participants.append("Client")
        participant_ids: dict[str, str] = {}
        used_pids: set[str] = set()
        for idx, p in enumerate(participants):
            base_pid = re.sub(r"[^a-zA-Z0-9_]", "_", p).strip("_") or f"Client_{idx + 1}"
            if base_pid.lower() in _SEQUENCE_MERMAID_RESERVED_IDS or base_pid[0].isdigit():
                base_pid = f"clt_{base_pid}"
            p_clean = base_pid
            suffix_n = 2
            while p_clean in used_pids:
                p_clean = f"{base_pid}_{suffix_n}"
                suffix_n += 1
            used_pids.add(p_clean)
            participant_ids[p] = p_clean
            p_label = _sanitize_sequence_text(_resolve_client_label(p)) or p_clean
            lines.append(f"  participant {p_clean} as {p_label}")
        for idx, s in enumerate(steps):
            if not isinstance(s, dict):
                continue
            raw_clt = str(s.get("client") or participants[0])
            clt = participant_ids.get(raw_clt) or participant_ids[participants[0]]
            raw_title = str(s.get("title") or f"Step {s.get('step') or (idx + 1)}")
            raw_action = str(s.get("action") or "")
            raw_outcome = str(s.get("outcome") or "")
            raw_screen = str(s.get("screen") or "")
            title = _sanitize_sequence_text(raw_title)
            action = _sanitize_sequence_text(raw_action)
            outcome = _sanitize_sequence_text(raw_outcome)
            screen_label = _sanitize_sequence_text(_resolve_screen_label(raw_screen)) if raw_screen else ""
            note_suffix = f" ({screen_label})" if screen_label else ""
            lines.append(f"  Note over {clt}: {title}{note_suffix}")
            msg = f"{action} ({outcome})" if outcome else action
            lines.append(f"  {clt}->>{clt}: {msg}")
        return "\n".join(lines)
    else:
        lines = ["flowchart LR"]
        for i, s in enumerate(steps):
            if not isinstance(s, dict):
                continue
            raw_step_num = s.get("step") if s.get("step") is not None else (i + 1)
            step_id = re.sub(r"[^a-zA-Z0-9_]", "_", str(raw_step_num)).strip("_") or str(i + 1)
            step_label_num = _escape_mermaid_html_text(str(raw_step_num))
            title = _escape_mermaid_html_text(re.sub(r"[\r\n]+", " ", str(s.get("title") or f"Step {raw_step_num}")))
            raw_screen = re.sub(r"[\r\n]+", " ", str(s.get("screen") or ""))
            scr_text = _escape_mermaid_html_text(_resolve_screen_label(raw_screen)) if raw_screen else ""
            scr_label = f"<br/><small>{scr_text}</small>" if scr_text else ""
            raw_outcome = re.sub(r"[\r\n]+", " ", str(s.get("outcome") or ""))
            outcome_label = f"<br/><i>{_escape_mermaid_html_text(raw_outcome)}</i>" if raw_outcome else ""
            lines.append(f'  step{step_id}["<b>Step {step_label_num}: {title}</b>{scr_label}{outcome_label}"]')
        for i in range(len(steps) - 1):
            s_curr = steps[i] if isinstance(steps[i], dict) else {}
            s_next = steps[i + 1] if isinstance(steps[i + 1], dict) else {}
            raw_trigger = re.sub(r"[\r\n]+", " ", str(s_curr.get("action") or "next")).replace("|", "/")
            if len(raw_trigger) > 28:
                raw_trigger = raw_trigger[:25] + "..."
            trigger = _escape_mermaid_edge_label(raw_trigger)
            curr_raw = s_curr.get("step") if s_curr.get("step") is not None else (i + 1)
            next_raw = s_next.get("step") if s_next.get("step") is not None else (i + 2)
            curr_id = re.sub(r"[^a-zA-Z0-9_]", "_", str(curr_raw)).strip("_") or str(i + 1)
            next_id = re.sub(r"[^a-zA-Z0-9_]", "_", str(next_raw)).strip("_") or str(i + 2)
            lines.append(f'  step{curr_id} -->|"{trigger}"| step{next_id}')
        return "\n".join(lines)
