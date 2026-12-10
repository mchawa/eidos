"""Framework-specific HTTP endpoint and authorization extractors (ASP.NET Core, Spring, NestJS, FastAPI) (CMP-HTTP-TOPOLOGY-LINKER)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from eidos.core.index.ast_http_expr import (
    _CS_HTTP_ATTR_RE,
    _CS_METHOD_NAME_RE,
    HttpEndpointMeta,
    _blank_comments_outside_strings,
    _collect_decorator_groups,
    _collect_intra_file_url_env,
    _enclosing_parent_at_line,
    _expand_template_text,
    _extract_balanced_call_args,
    _extract_class_preamble,
    _join_http_paths,
    _skip_cs_verbatim_string,
    _split_top_level_args,
    _unquote_str_token,
    normalize_http_route_path,
)
from eidos.core.index.ast_preprocess import CodeSymbol, _mask_string_literals_preserving_offsets


def _scan_cs_attr_bracket(text: str, open_idx: int) -> int:
    """Return matching ']' index for a C# attribute list starting at '[', or -1."""
    depth = 0
    in_q: str | None = None
    esc = False
    idx = open_idx
    n = len(text)
    while idx < n:
        ch = text[idx]
        if esc:
            esc = False
            idx += 1
            continue
        if in_q is not None:
            if ch == "\\":
                esc = True
                idx += 1
                continue
            if ch == in_q:
                in_q = None
            idx += 1
            continue
        v_end = _skip_cs_verbatim_string(text, idx)
        if v_end != -1:
            idx = v_end
            continue
        if ch in ('"', "'"):
            in_q = ch
            idx += 1
            continue
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return idx
        idx += 1
    return -1


_NAMED_ARG_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=(?!=)\s*(.+)$", re.DOTALL)


def _parse_cs_authorize_args(args_str: str) -> tuple[list[str], list[str]]:
    """Extract (policies, roles) from a C# [Authorize(...)] argument list."""
    policies: list[str] = []
    roles: list[str] = []
    for arg in _split_top_level_args(args_str, is_csharp=True):
        stripped_arg = arg.strip()
        m_named = _NAMED_ARG_RE.match(stripped_arg)
        if m_named:
            k = m_named.group(1)
            lit, _ = _unquote_str_token(m_named.group(2).strip())
            if lit is None:
                continue
            if k == "Policy" and lit.strip():
                policies.append(lit.strip())
            elif k == "Roles":
                roles.extend(r.strip() for r in lit.split(",") if r.strip())
        else:
            lit, _ = _unquote_str_token(stripped_arg)
            if lit and lit.strip():
                policies.append(lit.strip())
    return policies, roles


def _parse_cs_template_arg(args_str: str) -> str:
    """Extract the route template string literal from [Route(...)] or [HttpGet(...)]."""
    for arg in _split_top_level_args(args_str, is_csharp=True):
        stripped_arg = arg.strip()
        m_named = _NAMED_ARG_RE.match(stripped_arg)
        if m_named:
            if m_named.group(1) == "Template":
                lit, _ = _unquote_str_token(m_named.group(2).strip())
                return lit or ""
        else:
            lit, _ = _unquote_str_token(stripped_arg)
            if lit is not None:
                return lit
    return ""


def _parse_cs_attr_block(
    cleaned: str,
    brackets: list[tuple[int, int]],
) -> tuple[list[tuple[str, str, int, int]], list[str], bool, bool, list[str], list[str]]:
    """Parse contiguous C# '[...]' brackets into (http_attrs, route_templates, has_anon, has_auth, policies, roles)."""
    http_attrs: list[tuple[str, str, int, int]] = []
    route_templates: list[str] = []
    has_anon = False
    has_auth = False
    policies: list[str] = []
    roles: list[str] = []
    for b_start, b_end in brackets:
        inner = cleaned[b_start + 1 : b_end]
        for raw_attr in _split_top_level_args(inner, is_csharp=True):
            item = raw_attr.strip()
            if not item:
                continue
            if ":" in item and "(" not in item.split(":", 1)[0]:
                item = item.split(":", 1)[1].strip()
            paren_idx = item.find("(")
            if paren_idx != -1:
                raw_name = item[:paren_idx].strip()
                args_str, _ = _extract_balanced_call_args(item, paren_idx, is_csharp=True)
            else:
                raw_name = item
                args_str = ""
            short_name = raw_name.rsplit(".", 1)[-1].strip()
            if short_name in ("AllowAnonymous", "AllowAnonymousAttribute"):
                has_anon = True
            elif short_name in ("Authorize", "AuthorizeAttribute"):
                has_auth = True
                p_list, r_list = _parse_cs_authorize_args(args_str)
                policies.extend(p_list)
                roles.extend(r_list)
            elif short_name in ("Route", "RouteAttribute"):
                tmpl = _parse_cs_template_arg(args_str)
                if tmpl:
                    route_templates.append(tmpl)
            else:
                m_http = _CS_HTTP_ATTR_RE.match(short_name)
                if m_http:
                    verb = m_http.group(1).upper()
                    tmpl = _parse_cs_template_arg(args_str) if args_str else ""
                    http_attrs.append((verb, tmpl, b_start, b_end + 1))
    return http_attrs, route_templates, has_anon, has_auth, list(dict.fromkeys(policies)), list(dict.fromkeys(roles))


def _collect_cs_attr_blocks(cleaned: str) -> list[list[tuple[int, int]]]:
    """Collect contiguous top-level C# '[...]' attribute blocks (excluding array indexers)."""
    blocks: list[list[tuple[int, int]]] = []
    n = len(cleaned)
    i = 0
    in_q: str | None = None
    esc = False
    while i < n:
        ch = cleaned[i]
        if esc:
            esc = False
            i += 1
            continue
        if ch == "\\" and in_q is not None:
            esc = True
            i += 1
            continue
        if in_q is not None:
            if ch == in_q:
                in_q = None
            i += 1
            continue
        v_end = _skip_cs_verbatim_string(cleaned, i)
        if v_end != -1:
            i = v_end
            continue
        if ch in ('"', "'"):
            in_q = ch
            i += 1
            continue
        if ch == "[":
            # Verify '[' is at attribute-preamble position (not an array indexer like arr[0]).
            j = i - 1
            while j >= 0 and cleaned[j] in " \t\r\n":
                j -= 1
            is_after_preproc = False
            if j >= 0 and cleaned[j] not in "{};" and "\n" in cleaned[j:i]:
                prev_line_start = cleaned.rfind("\n", 0, j) + 1
                if cleaned[prev_line_start : j + 1].lstrip().startswith("#"):
                    is_after_preproc = True
            if j < 0 or cleaned[j] in "{};" or is_after_preproc:
                group: list[tuple[int, int]] = []
                cur = i
                while cur < n and cleaned[cur] == "[":
                    end = _scan_cs_attr_bracket(cleaned, cur)
                    if end == -1:
                        break
                    group.append((cur, end))
                    nxt = end + 1
                    while nxt < n:
                        while nxt < n and cleaned[nxt] in " \t\r\n":
                            nxt += 1
                        if nxt < n and cleaned[nxt] == "#":
                            nl = cleaned.find("\n", nxt)
                            nxt = n if nl == -1 else nl + 1
                            continue
                        break
                    if nxt < n and cleaned[nxt] == "[":
                        cur = nxt
                    else:
                        cur = end + 1
                        break
                if group:
                    blocks.append(group)
                    i = group[-1][1] + 1
                    continue
        i += 1
    return blocks


def _parse_cs_fluent_chain_auth(cleaned: str, start_idx: int) -> tuple[str | None, list[str]]:
    """Inspect a Minimal API fluent call chain after MapGroup/Map* up to ';' for RequireAuthorization / AllowAnonymous."""
    n = len(cleaned)
    i = start_idx
    has_anon = False
    has_auth = False
    policies: list[str] = []
    while i < n:
        while i < n and cleaned[i] in " \t\r\n":
            i += 1
        if i >= n or cleaned[i] != ".":
            break
        m_name = re.match(r"\.([A-Za-z_][A-Za-z0-9_]*)\s*", cleaned[i:])
        if not m_name:
            break
        method_name = m_name.group(1)
        pos = i + m_name.end()
        if pos < n and cleaned[pos] == "<":
            g_depth = 0
            while pos < n:
                ch = cleaned[pos]
                if ch == "<":
                    g_depth += 1
                elif ch == ">":
                    g_depth -= 1
                    if g_depth == 0:
                        pos += 1
                        break
                elif ch in (";", "{", "}"):
                    break
                pos += 1
            if g_depth != 0:
                break
            while pos < n and cleaned[pos] in " \t\r\n":
                pos += 1
        if pos >= n or cleaned[pos] != "(":
            break
        args_txt, close_p = _extract_balanced_call_args(cleaned, pos, is_csharp=True)
        if close_p == -1:
            break
        if method_name == "AllowAnonymous":
            has_anon = True
        elif method_name == "RequireAuthorization":
            has_auth = True
            for arg in _split_top_level_args(args_txt, is_csharp=True):
                lit, _ = _unquote_str_token(arg.strip())
                if lit and lit.strip():
                    policies.append(lit.strip())
        i = close_p + 1
    if has_anon:
        return "allow_anonymous", []
    if has_auth:
        return "authorize", list(dict.fromkeys(policies))
    return None, []


_CS_CLASS_DECL_RE = re.compile(
    r"\b(?:(?:public|internal|private|protected|sealed|abstract|partial|static|new|file)\s+)*"
    r"(?:record(?:\s+class)?(?!\s+struct\b)|class)\s+([A-Za-z_][A-Za-z0-9_]*)"
)
_CS_NON_CLASS_NAMES = frozenset({"where", "new", "struct", "notnull", "unmanaged"})


def _extract_cs_base_names(base_clause: str) -> tuple[str, ...]:
    """Extract normalized immediate base class/interface names from a C# ': Base(...), IFoo<T>' clause."""
    if not base_clause:
        return ()
    # Strip balanced generic arguments <...> and primary-constructor base call arguments (...)
    cleaned_chars: list[str] = []
    angle_depth = 0
    paren_depth = 0
    in_q: str | None = None
    esc = False
    i = 0
    n = len(base_clause)
    while i < n:
        ch = base_clause[i]
        if esc:
            esc = False
            i += 1
            continue
        if in_q is not None:
            if ch == "\\":
                esc = True
            elif ch == in_q:
                in_q = None
            i += 1
            continue
        v_end = _skip_cs_verbatim_string(base_clause, i)
        if v_end != -1:
            i = v_end
            continue
        if ch in ('"', "'"):
            in_q = ch
            i += 1
            continue
        if ch == "(" and angle_depth == 0:
            paren_depth += 1
        elif ch == ")" and paren_depth > 0:
            paren_depth -= 1
        elif ch == "<" and paren_depth == 0:
            angle_depth += 1
        elif ch == ">" and paren_depth == 0 and angle_depth > 0 and (i == 0 or base_clause[i - 1] != "="):
            angle_depth -= 1
        elif angle_depth == 0 and paren_depth == 0:
            cleaned_chars.append(ch)
        i += 1
    cleaned_clause = re.split(r"\bwhere\b", "".join(cleaned_chars), maxsplit=1)[0]
    bases: list[str] = []
    for raw_part in cleaned_clause.split(","):
        part = raw_part.strip()
        if not part:
            continue
        short = part.rsplit(".", 1)[-1].rsplit("::", 1)[-1].strip()
        m_id = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)", short)
        if m_id:
            bases.append(m_id.group(1))
    return tuple(dict.fromkeys(bases))


def _parse_cs_class_header_tail(cleaned: str, start_idx: int) -> tuple[str, tuple[str, ...]] | None:
    """Parse optional generic params, C# 12 primary constructor `(...)`, and `: Base(...)` after `class Name`."""
    n = len(cleaned)
    pos = start_idx
    while pos < n and cleaned[pos] in " \t\r\n":
        pos += 1
    if pos < n and cleaned[pos] == "<":
        g_depth = 0
        while pos < n:
            ch = cleaned[pos]
            if ch == "<":
                g_depth += 1
            elif ch == ">" and (pos == 0 or cleaned[pos - 1] != "="):
                g_depth -= 1
                if g_depth == 0:
                    pos += 1
                    break
            elif ch in ("{", "}", ";"):
                return None
            pos += 1
        if g_depth != 0:
            return None
        while pos < n and cleaned[pos] in " \t\r\n":
            pos += 1
    if pos < n and cleaned[pos] == "(":
        _, close_p = _extract_balanced_call_args(cleaned, pos, is_csharp=True)
        if close_p == -1:
            return None
        pos = close_p + 1
        while pos < n and cleaned[pos] in " \t\r\n":
            pos += 1
    if pos < n and cleaned[pos] == ":":
        pos += 1
        base_start = pos
        p_depth = 0
        a_depth = 0
        b_depth = 0
        in_q: str | None = None
        esc = False
        while pos < n:
            ch = cleaned[pos]
            if esc:
                esc = False
                pos += 1
                continue
            if in_q is not None:
                if ch == "\\":
                    esc = True
                elif ch == in_q:
                    in_q = None
                pos += 1
                continue
            v_end = _skip_cs_verbatim_string(cleaned, pos)
            if v_end != -1:
                pos = v_end
                continue
            if ch in ('"', "'"):
                in_q = ch
                pos += 1
                continue
            if ch == "(":
                p_depth += 1
            elif ch == ")" and p_depth > 0:
                p_depth -= 1
            elif ch == "[":
                b_depth += 1
            elif ch == "]" and b_depth > 0:
                b_depth -= 1
            elif ch == "<" and p_depth == 0 and b_depth == 0:
                a_depth += 1
            elif ch == ">" and p_depth == 0 and b_depth == 0 and a_depth > 0 and (pos == 0 or cleaned[pos - 1] != "="):
                a_depth -= 1
            elif p_depth == 0 and a_depth == 0 and b_depth == 0 and ch in ("{", ";"):
                break
            pos += 1
        raw_base = cleaned[base_start:pos]
        return raw_base, _extract_cs_base_names(raw_base)
    if pos < n and (cleaned[pos] in ("{", ";") or re.match(r"where\b", cleaned[pos:])):
        return "", ()
    return None


def _collect_cs_class_metadata(cleaned: str) -> dict[str, dict[str, Any]]:
    """Collect C# controller class base-type chains and class-level [Route]/[Authorize]/[AllowAnonymous] metadata."""
    meta_by_cls: dict[str, dict[str, Any]] = {}

    def _ensure_entry(cname: str, bases: tuple[str, ...]) -> dict[str, Any]:
        entry = meta_by_cls.setdefault(
            cname,
            {"bases": (), "route_template": "", "auth_mode": None, "auth_policies": (), "auth_roles": ()},
        )
        if bases:
            entry["bases"] = tuple(dict.fromkeys([*entry["bases"], *bases]))
        return entry

    for m_cls in _CS_CLASS_DECL_RE.finditer(cleaned):
        cname = m_cls.group(1)
        if cname in _CS_NON_CLASS_NAMES:
            continue
        parsed = _parse_cs_class_header_tail(cleaned, m_cls.end())
        if parsed is not None:
            _ensure_entry(cname, parsed[1])

    n = len(cleaned)
    for group in _collect_cs_attr_blocks(cleaned):
        pos = group[-1][1] + 1
        while pos < n:
            while pos < n and cleaned[pos] in " \t\r\n":
                pos += 1
            if pos < n and cleaned[pos] == "#":
                nl = cleaned.find("\n", pos)
                pos = n if nl == -1 else nl + 1
                continue
            break
        m_cls = _CS_CLASS_DECL_RE.match(cleaned, pos)
        if not m_cls or m_cls.group(1) in _CS_NON_CLASS_NAMES:
            continue
        parsed = _parse_cs_class_header_tail(cleaned, m_cls.end())
        if parsed is None:
            continue
        _http_a, routes, has_anon, has_auth, pols, roles = _parse_cs_attr_block(cleaned, group)
        entry = _ensure_entry(m_cls.group(1), parsed[1])
        if routes and not entry["route_template"]:
            entry["route_template"] = routes[0]
        if has_anon:
            entry["auth_mode"] = "allow_anonymous"
            entry["auth_policies"] = ()
            entry["auth_roles"] = ()
        elif has_auth and entry["auth_mode"] != "allow_anonymous":
            entry["auth_mode"] = "authorize"
            entry["auth_policies"] = tuple(dict.fromkeys([*entry["auth_policies"], *pols]))
            entry["auth_roles"] = tuple(dict.fromkeys([*entry["auth_roles"], *roles]))
    return meta_by_cls


def collect_aspnet_core_controller_bases(
    cs_files_content: list[tuple[Path, str]],
) -> dict[str, dict[str, Any]]:
    """Build a cross-file ASP.NET Core controller class metadata table for base-controller inheritance (DLT-2026-146)."""
    merged: dict[str, dict[str, Any]] = {}
    for _fp, content in cs_files_content:
        if not content or ("class" not in content and "record" not in content):
            continue
        cleaned = _blank_comments_outside_strings(content, hash_comments=False, rust_lifetimes=False, ext=".cs")
        for cname, info in _collect_cs_class_metadata(cleaned).items():
            existing = merged.get(cname)
            if existing is None:
                merged[cname] = dict(info)
            else:
                existing["bases"] = tuple(dict.fromkeys([*existing["bases"], *info["bases"]]))
                if info["route_template"] and not existing["route_template"]:
                    existing["route_template"] = info["route_template"]
                if info["auth_mode"] == "allow_anonymous":
                    existing["auth_mode"] = "allow_anonymous"
                    existing["auth_policies"] = ()
                    existing["auth_roles"] = ()
                elif info["auth_mode"] == "authorize" and existing["auth_mode"] != "allow_anonymous":
                    existing["auth_mode"] = "authorize"
                    existing["auth_policies"] = tuple(
                        dict.fromkeys([*existing["auth_policies"], *info["auth_policies"]])
                    )
                    existing["auth_roles"] = tuple(dict.fromkeys([*existing["auth_roles"], *info["auth_roles"]]))
    return merged


def _resolve_cs_inherited_class_meta(
    cname: str,
    class_table: dict[str, dict[str, Any]],
) -> tuple[str, tuple[str, tuple[str, ...], tuple[str, ...]]]:
    """Resolve effective (raw_route_template, (auth_mode, policies, roles)) walking derived -> base controller chain."""
    route_tmpl = ""
    auth_mode: str | None = None
    policies: list[str] = []
    roles: list[str] = []
    visited: set[str] = set()
    queue: list[str] = [cname]
    while queue:
        cur = queue.pop(0)
        if not cur or cur in visited:
            continue
        visited.add(cur)
        info = class_table.get(cur)
        if not info:
            continue
        if not route_tmpl and info.get("route_template"):
            route_tmpl = str(info["route_template"])
        c_mode = info.get("auth_mode")
        if c_mode == "allow_anonymous":
            if auth_mode is None:
                auth_mode = "allow_anonymous"
        elif c_mode == "authorize" and auth_mode != "allow_anonymous":
            auth_mode = "authorize"
            policies.extend(info.get("auth_policies") or ())
            roles.extend(info.get("auth_roles") or ())
        for b in info.get("bases") or ():
            if b not in visited and b in class_table:
                queue.append(b)
    eff_auth = (
        auth_mode or "unannotated",
        tuple(dict.fromkeys(policies)) if auth_mode == "authorize" else (),
        tuple(dict.fromkeys(roles)) if auth_mode == "authorize" else (),
    )
    return route_tmpl, eff_auth


def _extract_aspnet_core_endpoints(
    cleaned: str,
    struct_syms: list[CodeSymbol],
    *,
    base_controllers: dict[str, dict[str, Any]] | None = None,
) -> list[HttpEndpointMeta]:
    """Deterministically extract modern ASP.NET Core controller and Minimal API routes plus effective auth metadata."""
    blocks = _collect_cs_attr_blocks(cleaned)
    local_meta = _collect_cs_class_metadata(cleaned)
    class_table: dict[str, dict[str, Any]] = {k: dict(v) for k, v in (base_controllers or {}).items()}
    for cname, info in local_meta.items():
        if cname not in class_table:
            class_table[cname] = dict(info)
        else:
            existing = class_table[cname]
            existing["bases"] = tuple(dict.fromkeys([*existing["bases"], *info["bases"]]))
            if info["route_template"] and not existing["route_template"]:
                existing["route_template"] = info["route_template"]
            if info["auth_mode"] == "allow_anonymous":
                existing["auth_mode"] = "allow_anonymous"
                existing["auth_policies"] = ()
                existing["auth_roles"] = ()
            elif info["auth_mode"] == "authorize" and existing["auth_mode"] != "allow_anonymous":
                existing["auth_mode"] = "authorize"
                existing["auth_policies"] = tuple(dict.fromkeys([*existing["auth_policies"], *info["auth_policies"]]))
                existing["auth_roles"] = tuple(dict.fromkeys([*existing["auth_roles"], *info["auth_roles"]]))

    # 1. Resolve effective controller class attributes ([Route], [Authorize], [AllowAnonymous]) including inherited bases.
    cls_prefixes: dict[str, str] = {}
    cls_auth: dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]] = {}
    cls_names = {s.name for s in struct_syms if s.kind == "class"} | set(local_meta.keys())
    for cname in cls_names:
        raw_route, eff_auth = _resolve_cs_inherited_class_meta(cname, class_table)
        ctrl_slug = re.sub(r"Controller$", "", cname, flags=re.IGNORECASE).lower()
        if raw_route:
            cls_prefixes[cname] = re.sub(r"\[\s*controller\s*\]", ctrl_slug, raw_route, flags=re.IGNORECASE)
        if eff_auth[0] != "unannotated":
            cls_auth[cname] = eff_auth

    endpoints: list[HttpEndpointMeta] = []
    seen_ep: set[tuple[str, str, int]] = set()

    def _add_ep(ep: HttpEndpointMeta) -> None:
        key = (ep.method, ep.path, ep.line_start)
        if key not in seen_ep:
            seen_ep.add(key)
            endpoints.append(ep)

    # 2. Extract controller action endpoints from attribute blocks containing [HttpGet|Post|Put|Patch|Delete|Head|Options].
    for group in blocks:
        http_attrs, route_templates, has_anon, has_auth, act_pols, act_roles = _parse_cs_attr_block(cleaned, group)
        if not http_attrs:
            continue
        block_start = group[0][0]
        block_end = group[-1][1] + 1
        line_start = cleaned.count("\n", 0, block_start) + 1
        parent_cls = _enclosing_parent_at_line(struct_syms, line_start)
        tail = cleaned[block_end : block_end + 260].lstrip()
        m_meth = _CS_METHOD_NAME_RE.match(tail)
        action_slug = m_meth.group(1).lower() if m_meth else ""
        ctrl_slug = re.sub(r"Controller$", "", parent_cls or "", flags=re.IGNORECASE).lower()

        c_mode, c_pols, c_roles = cls_auth.get(parent_cls or "", ("unannotated", (), ()))
        if has_anon:
            eff_mode, eff_pols, eff_roles = "allow_anonymous", (), ()
        elif has_auth:
            eff_mode = "authorize"
            eff_pols = tuple(dict.fromkeys([*c_pols, *act_pols])) if c_mode == "authorize" else tuple(act_pols)
            eff_roles = tuple(dict.fromkeys([*c_roles, *act_roles])) if c_mode == "authorize" else tuple(act_roles)
        else:
            eff_mode, eff_pols, eff_roles = c_mode, c_pols, c_roles

        base_prefix = cls_prefixes.get(parent_cls or "", "")
        for verb, http_tmpl, attr_start, attr_end in http_attrs:
            cand_tmpls = [http_tmpl] if http_tmpl else (route_templates or [""])
            ep_line_start = cleaned.count("\n", 0, attr_start) + 1
            ep_line_end = cleaned.count("\n", 0, attr_end) + 1
            for sub_tmpl in cand_tmpls:
                t_clean = sub_tmpl.strip()
                if t_clean.startswith("~/"):
                    raw_combined = t_clean[1:]
                elif t_clean.startswith("/"):
                    raw_combined = t_clean
                else:
                    raw_combined = (
                        f"{base_prefix.rstrip('/')}/{t_clean.lstrip('/')}"
                        if (base_prefix and t_clean)
                        else (base_prefix or t_clean)
                    )
                if ctrl_slug:
                    raw_combined = re.sub(r"\[\s*controller\s*\]", ctrl_slug, raw_combined, flags=re.IGNORECASE)
                if action_slug:
                    raw_combined = re.sub(r"\[\s*action\s*\]", action_slug, raw_combined, flags=re.IGNORECASE)
                if raw_combined and not raw_combined.startswith("/"):
                    raw_combined = "/" + raw_combined
                norm_p = normalize_http_route_path(raw_combined)
                if norm_p:
                    _add_ep(
                        HttpEndpointMeta(
                            method=verb,
                            path=norm_p,
                            raw_signature=t_clean or "/",
                            line_start=ep_line_start,
                            line_end=max(ep_line_start, ep_line_end),
                            parent_symbol=parent_cls,
                            auth_mode=eff_mode,
                            auth_policies=eff_pols,
                            auth_roles=eff_roles,
                        )
                    )

    # 3. Extract Minimal API MapGroup + MapGet/MapPost/... + fluent .RequireAuthorization() / .AllowAnonymous().
    cs_consts, _, _ = _collect_intra_file_url_env(cleaned, ".cs")
    map_groups: dict[str, tuple[str, str, tuple[str, ...]]] = {}
    for m_mg in re.finditer(
        r"\b([A-Za-z_][A-Za-z0-9_]*)\s*=\s*([A-Za-z_][A-Za-z0-9_]*)\.MapGroup\s*\(",
        cleaned,
    ):
        var_name, parent_var = m_mg.group(1), m_mg.group(2)
        args_txt, close_p = _extract_balanced_call_args(cleaned, m_mg.end() - 1, is_csharp=True)
        args = _split_top_level_args(args_txt, is_csharp=True)
        if not args:
            continue
        raw_pref, pref_is_t = _unquote_str_token(args[0])
        if raw_pref is None:
            continue
        if pref_is_t:
            raw_pref = _expand_template_text(raw_pref, cs_consts)
        p_pref, p_mode, p_pols = map_groups.get(parent_var, ("", "unannotated", ()))
        full_pref = _join_http_paths(p_pref, raw_pref)
        chain_mode, chain_pols = _parse_cs_fluent_chain_auth(cleaned, close_p + 1) if close_p != -1 else (None, [])
        if chain_mode == "allow_anonymous":
            g_mode, g_pols = "allow_anonymous", ()
        elif chain_mode == "authorize":
            g_mode = "authorize"
            g_pols = tuple(dict.fromkeys([*p_pols, *chain_pols])) if p_mode == "authorize" else tuple(chain_pols)
        else:
            g_mode, g_pols = p_mode, p_pols
        map_groups[var_name] = (full_pref, g_mode, g_pols)

    for m_min in re.finditer(
        r"\b([A-Za-z_][A-Za-z0-9_]*)\.Map(Get|Post|Put|Patch|Delete|Head|Options)\s*\(",
        cleaned,
    ):
        obj, verb = m_min.group(1), m_min.group(2).upper()
        args_txt, close_p = _extract_balanced_call_args(cleaned, m_min.end() - 1, is_csharp=True)
        args = _split_top_level_args(args_txt, is_csharp=True)
        if not args:
            continue
        raw_p, p_is_t = _unquote_str_token(args[0])
        if raw_p is None:
            continue
        expanded_p = _expand_template_text(raw_p, cs_consts) if p_is_t else raw_p
        g_pref, g_mode, g_pols = map_groups.get(obj, ("", "unannotated", ()))
        norm_p = _join_http_paths(g_pref, expanded_p)
        if not norm_p:
            continue
        chain_mode, chain_pols = _parse_cs_fluent_chain_auth(cleaned, close_p + 1) if close_p != -1 else (None, [])
        if chain_mode == "allow_anonymous":
            eff_mode, eff_pols = "allow_anonymous", ()
        elif chain_mode == "authorize":
            eff_mode = "authorize"
            eff_pols = tuple(dict.fromkeys([*g_pols, *chain_pols])) if g_mode == "authorize" else tuple(chain_pols)
        else:
            eff_mode, eff_pols = g_mode, g_pols
        ep_line_start = cleaned.count("\n", 0, m_min.start()) + 1
        ep_line_end = cleaned.count("\n", 0, close_p if close_p != -1 else m_min.end()) + 1
        _add_ep(
            HttpEndpointMeta(
                method=verb,
                path=norm_p,
                raw_signature=raw_p,
                line_start=ep_line_start,
                line_end=max(ep_line_start, ep_line_end),
                parent_symbol=_enclosing_parent_at_line(struct_syms, ep_line_start),
                auth_mode=eff_mode,
                auth_policies=eff_pols,
                auth_roles=(),
            )
        )
    return endpoints


def _decorator_block_for_endpoint(
    cleaned: str,
    line_offsets: list[int],
    groups: list[tuple[int, int]],
    ep: HttpEndpointMeta,
) -> str:
    """Return the full chronological decorator/annotation block containing ``ep``."""
    n_lines = len(line_offsets) - 1
    if n_lines <= 0:
        return ""
    lo = line_offsets[max(0, min(n_lines, ep.line_start - 1))]
    hi = line_offsets[max(0, min(n_lines, max(ep.line_end, ep.line_start)))]
    for g_start, g_end in groups:
        if g_start < hi and g_end > lo:
            return cleaned[g_start:g_end]
    return cleaned[lo:hi]


def _parse_spring_auth_annotations(text: str) -> tuple[bool, bool, list[str], list[str]]:
    """Parse Spring @PermitAll, @PreAuthorize, @Secured, @RolesAllowed annotations from a snippet."""
    masked = _mask_string_literals_preserving_offsets(text, is_js=False)
    has_permit_all = bool(re.search(r"@(?:[A-Za-z0-9_]+\.)*PermitAll\b", masked))
    has_auth = False
    policies: list[str] = []
    roles: list[str] = []

    for m_pre in re.finditer(r"@(?:[A-Za-z0-9_]+\.)*PreAuthorize\s*\(", masked):
        args_txt, close_p = _extract_balanced_call_args(text, m_pre.end() - 1)
        if close_p == -1:
            continue
        has_auth = True
        expr = re.sub(r'"\s*\+\s*"', "", args_txt).replace('\\"', '"').replace("\\'", "'")
        for m_r in re.finditer(r"has(?:Any)?Role\s*\(([^)]+)\)", expr):
            for tok in re.findall(r"['\"]([^'\"]+)['\"]", m_r.group(1)):
                roles.append(tok)
                if tok.startswith("ROLE_"):
                    roles.append(tok[5:])
        for m_a in re.finditer(r"has(?:Any)?Authority\s*\(([^)]+)\)", expr):
            for tok in re.findall(r"['\"]([^'\"]+)['\"]", m_a.group(1)):
                policies.append(tok)

    for m_sec in re.finditer(r"@(?:[A-Za-z0-9_]+\.)*(?:Secured|RolesAllowed)\s*\(", masked):
        args_txt, close_p = _extract_balanced_call_args(text, m_sec.end() - 1)
        if close_p == -1:
            continue
        has_auth = True
        for tok in re.findall(r"['\"]([^'\"]+)['\"]", args_txt):
            roles.append(tok)
            if tok.startswith("ROLE_"):
                roles.append(tok[5:])

    return has_permit_all, has_auth, list(dict.fromkeys(policies)), list(dict.fromkeys(roles))


def _enrich_spring_endpoint_auth(
    cleaned: str,
    struct_syms: list[CodeSymbol],
    metas: list[HttpEndpointMeta],
) -> list[HttpEndpointMeta]:
    """Populate Spring @PreAuthorize/@Secured/@RolesAllowed/@PermitAll auth metadata on Java/Kotlin endpoints."""
    cls_syms = [s for s in struct_syms if s.kind == "class"]
    cls_auth: dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]] = {}
    for cls_sym in cls_syms:
        win = _extract_class_preamble(cleaned, cls_sym, cls_syms, is_ts=False)
        has_anon, has_auth, pols, roles = _parse_spring_auth_annotations(win)
        if has_anon:
            cls_auth[cls_sym.name] = ("allow_anonymous", (), ())
        elif has_auth:
            cls_auth[cls_sym.name] = ("authorize", tuple(pols), tuple(roles))

    line_offsets: list[int] = [0]
    for ln in cleaned.splitlines(keepends=True):
        line_offsets.append(line_offsets[-1] + len(ln))
    deco_groups = _collect_decorator_groups(cleaned, is_ts=False)

    out: list[HttpEndpointMeta] = []
    for ep in metas:
        win = _decorator_block_for_endpoint(cleaned, line_offsets, deco_groups, ep)
        has_anon, has_auth, act_pols, act_roles = _parse_spring_auth_annotations(win)
        c_mode, c_pols, c_roles = cls_auth.get(ep.parent_symbol or "", ("unannotated", (), ()))
        if has_anon:
            eff_mode, eff_pols, eff_roles = "allow_anonymous", (), ()
        elif has_auth:
            eff_mode = "authorize"
            eff_pols = tuple(dict.fromkeys([*c_pols, *act_pols])) if c_mode == "authorize" else tuple(act_pols)
            eff_roles = tuple(dict.fromkeys([*c_roles, *act_roles])) if c_mode == "authorize" else tuple(act_roles)
        else:
            eff_mode, eff_pols, eff_roles = c_mode, c_pols, c_roles
        out.append(
            HttpEndpointMeta(
                method=ep.method,
                path=ep.path,
                raw_signature=ep.raw_signature,
                line_start=ep.line_start,
                line_end=ep.line_end,
                parent_symbol=ep.parent_symbol,
                auth_mode=eff_mode,
                auth_policies=eff_pols,
                auth_roles=eff_roles,
            )
        )
    return out


def _parse_nestjs_auth_decorators(text: str) -> tuple[bool, bool, list[str], list[str]]:
    """Parse NestJS @Public(), @UseGuards(...), and @Roles(...) decorators from a snippet."""
    masked = _mask_string_literals_preserving_offsets(text, is_js=True)
    has_public = bool(re.search(r"@Public\s*\(\s*\)", masked))
    has_auth = False
    guards: list[str] = []
    roles: list[str] = []

    for m_g in re.finditer(r"@UseGuards\s*\(", masked):
        args_txt, close_p = _extract_balanced_call_args(text, m_g.end() - 1, is_js=True)
        if close_p == -1:
            continue
        has_auth = True
        for arg in _split_top_level_args(args_txt, is_js=True):
            clean_g = re.sub(r"^new\s+", "", arg.strip()).split("(", 1)[0].strip()
            if clean_g:
                guards.append(clean_g)
    for m_r in re.finditer(r"@Roles\s*\(", masked):
        args_txt, close_p = _extract_balanced_call_args(text, m_r.end() - 1, is_js=True)
        if close_p == -1 or not args_txt.strip():
            continue
        has_auth = True
        for tok in re.findall(r"['\"]([^'\"]+)['\"]", args_txt):
            roles.append(tok)
    return has_public, has_auth, list(dict.fromkeys(guards)), list(dict.fromkeys(roles))


def _enrich_nestjs_endpoint_auth(
    cleaned: str,
    struct_syms: list[CodeSymbol],
    metas: list[HttpEndpointMeta],
) -> list[HttpEndpointMeta]:
    """Populate NestJS @UseGuards/@Roles/@Public auth metadata on TS/JS controller endpoints."""
    if "@Controller" not in cleaned:
        return metas
    cls_syms = [s for s in struct_syms if s.kind == "class"]
    cls_auth: dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]] = {}
    ctrl_classes: set[str] = set()
    for cls_sym in cls_syms:
        win = _extract_class_preamble(cleaned, cls_sym, cls_syms, is_ts=True)
        if "@Controller" not in _mask_string_literals_preserving_offsets(win, is_js=True):
            continue
        ctrl_classes.add(cls_sym.name)
        has_pub, has_auth, guards, roles = _parse_nestjs_auth_decorators(win)
        if has_pub:
            cls_auth[cls_sym.name] = ("allow_anonymous", (), ())
        elif has_auth:
            cls_auth[cls_sym.name] = ("authorize", tuple(guards), tuple(roles))

    line_offsets: list[int] = [0]
    for ln in cleaned.splitlines(keepends=True):
        line_offsets.append(line_offsets[-1] + len(ln))
    deco_groups = _collect_decorator_groups(cleaned, is_ts=True)

    out: list[HttpEndpointMeta] = []
    for ep in metas:
        if ep.parent_symbol not in ctrl_classes:
            out.append(ep)
            continue
        win = _decorator_block_for_endpoint(cleaned, line_offsets, deco_groups, ep)
        has_pub, has_auth, act_guards, act_roles = _parse_nestjs_auth_decorators(win)
        c_mode, c_guards, c_roles = cls_auth.get(ep.parent_symbol or "", ("unannotated", (), ()))
        if has_pub:
            eff_mode, eff_guards, eff_roles = "allow_anonymous", (), ()
        elif has_auth:
            eff_mode = "authorize"
            eff_guards = tuple(dict.fromkeys([*c_guards, *act_guards])) if c_mode == "authorize" else tuple(act_guards)
            eff_roles = tuple(dict.fromkeys([*c_roles, *act_roles])) if c_mode == "authorize" else tuple(act_roles)
        else:
            eff_mode, eff_guards, eff_roles = c_mode, c_guards, c_roles
        out.append(
            HttpEndpointMeta(
                method=ep.method,
                path=ep.path,
                raw_signature=ep.raw_signature,
                line_start=ep.line_start,
                line_end=ep.line_end,
                parent_symbol=ep.parent_symbol,
                auth_mode=eff_mode,
                auth_policies=eff_guards,
                auth_roles=eff_roles,
            )
        )
    return out


_FASTAPI_AUTH_DEP_HINT_RE = re.compile(
    r"(?:auth|user|token|jwt|guard|role|perm|scope|admin|session|api_?key|oauth|bearer|verify|require|current)",
    re.IGNORECASE,
)


def _extract_fastapi_auth_deps(snippet: str, *, require_auth_name: bool) -> list[str]:
    """Extract FastAPI Security(...) and Depends(...) auth dependency names and scopes."""
    found: list[str] = []
    for m_sec in re.finditer(r"\bSecurity\s*\(", snippet):
        args_txt, _ = _extract_balanced_call_args(snippet, m_sec.end() - 1)
        args = _split_top_level_args(args_txt)
        if args:
            fn = args[0].split("(", 1)[0].strip()
            if fn:
                found.append(fn)
        m_sc = re.search(r"scopes\s*=\s*\[([^\]]*)\]", args_txt)
        if m_sc:
            found.extend(re.findall(r"['\"]([^'\"]+)['\"]", m_sc.group(1)))
    for m_dep in re.finditer(r"\bDepends\s*\(", snippet):
        args_txt, _ = _extract_balanced_call_args(snippet, m_dep.end() - 1)
        args = _split_top_level_args(args_txt)
        if args:
            fn = args[0].split("(", 1)[0].strip()
            if fn and (not require_auth_name or _FASTAPI_AUTH_DEP_HINT_RE.search(fn)):
                found.append(fn)
    return list(dict.fromkeys(found))


def _extract_fastapi_endpoint_snippet(cleaned: str, line_offsets: list[int], ep: HttpEndpointMeta) -> str:
    """Return the full decorator stack + handler ``def`` signature (up to closing ``):``) for a FastAPI endpoint."""
    n_lines = len(line_offsets) - 1
    if n_lines <= 0:
        return ""
    start_ln = max(0, min(n_lines - 1, ep.line_start - 1))
    end_ln = max(start_ln + 1, min(n_lines, max(ep.line_end, ep.line_start)))
    start_off = line_offsets[start_ln]
    ep_end_off = line_offsets[end_ln]
    first_line = cleaned[start_off : line_offsets[start_ln + 1]]
    if not first_line.lstrip().startswith("@"):
        return cleaned[start_off:ep_end_off]

    n = len(cleaned)
    pos = ep_end_off
    # Advance past any stacked decorators and blank lines immediately preceding the handler def
    while pos < n:
        while pos < n and cleaned[pos] in " \t\r\n":
            pos += 1
        if pos >= n:
            break
        if cleaned[pos] == "@":
            # Skip decorator line / balanced call arguments
            nl = cleaned.find("\n", pos)
            line_end = n if nl == -1 else nl
            open_p = cleaned.find("(", pos, line_end)
            if open_p != -1:
                _, close_p = _extract_balanced_call_args(cleaned, open_p)
                if close_p != -1:
                    nl_after = cleaned.find("\n", close_p + 1)
                    pos = n if nl_after == -1 else nl_after + 1
                    continue
            pos = n if nl == -1 else nl + 1
            continue
        m_def_head = re.match(r"(?:async\s+)?def\s+[A-Za-z_][A-Za-z0-9_]*(?:\s*\[[^\]]*\])?\s*\(", cleaned[pos:])
        if m_def_head:
            _, close_p = _extract_balanced_call_args(cleaned, pos + m_def_head.end() - 1)
            if close_p != -1:
                # Scan return annotation (if any) up to ':' at bracket/paren depth 0
                c_idx = close_p + 1
                r_depth = 0
                in_q: str | None = None
                esc = False
                while c_idx < n:
                    ch = cleaned[c_idx]
                    if esc:
                        esc = False
                    elif in_q is not None:
                        if ch == "\\":
                            esc = True
                        elif ch == in_q:
                            in_q = None
                    elif ch in ("'", '"'):
                        in_q = ch
                    elif ch in "([{":
                        r_depth += 1
                    elif ch in ")]}" and r_depth > 0:
                        r_depth -= 1
                    elif ch == ":" and r_depth == 0:
                        return cleaned[start_off : c_idx + 1]
                    c_idx += 1
                return cleaned[start_off : close_p + 1]
        break
    return cleaned[start_off:ep_end_off]


def _enrich_fastapi_endpoint_auth(cleaned: str, metas: list[HttpEndpointMeta]) -> list[HttpEndpointMeta]:
    """Populate FastAPI Security/Depends auth metadata on Python endpoints."""
    router_deps: dict[str, list[str]] = {}
    for m_r in re.finditer(
        r"([A-Za-z_][A-Za-z0-9_.]*)(?:\s*:\s*[^=\n]+)?\s*=\s*(?:[A-Za-z_][A-Za-z0-9_.]*\.)?(?:APIRouter|FastAPI)\s*\(",
        cleaned,
    ):
        args_txt, _ = _extract_balanced_call_args(cleaned, m_r.end() - 1)
        deps = _extract_fastapi_auth_deps(args_txt, require_auth_name=False)
        if deps:
            r_key = m_r.group(1)
            router_deps[r_key] = deps
            if "." in r_key:
                router_deps.setdefault(r_key.rsplit(".", 1)[-1], deps)
    include_edges: list[tuple[str, str, list[str]]] = []
    for m_inc in re.finditer(r"([A-Za-z_][A-Za-z0-9_.]*)\.include_router\s*\(", cleaned):
        parent_obj = m_inc.group(1)
        args_txt, _ = _extract_balanced_call_args(cleaned, m_inc.end() - 1)
        args = _split_top_level_args(args_txt)
        rname = ""
        for raw_arg in args:
            m_rkw = _NAMED_ARG_RE.match(raw_arg.strip())
            if m_rkw and m_rkw.group(1) == "router":
                rname = m_rkw.group(2).strip()
                break
        if not rname and args and not _NAMED_ARG_RE.match(args[0].strip()):
            rname = args[0].strip()
        if rname:
            include_edges.append((parent_obj, rname, _extract_fastapi_auth_deps(args_txt, require_auth_name=False)))

    for _ in range(len(include_edges) + 1):
        changed = False
        for parent_obj, rname, edge_deps in include_edges:
            parent_deps = router_deps.get(parent_obj) or router_deps.get(parent_obj.rsplit(".", 1)[-1], [])
            deps = list(dict.fromkeys([*parent_deps, *edge_deps]))
            if not deps:
                continue
            prev = router_deps.get(rname, [])
            merged = list(dict.fromkeys([*prev, *deps]))
            if merged != prev:
                router_deps[rname] = merged
                changed = True
            if "." in rname:
                short_r = rname.rsplit(".", 1)[-1]
                prev_short = router_deps.get(short_r, [])
                merged_short = list(dict.fromkeys([*prev_short, *deps]))
                if merged_short != prev_short:
                    router_deps[short_r] = merged_short
                    changed = True
        if not changed:
            break

    lines_keep = cleaned.splitlines(keepends=True)
    line_offsets: list[int] = [0]
    for ln in lines_keep:
        line_offsets.append(line_offsets[-1] + len(ln))
    lines = cleaned.splitlines()
    out: list[HttpEndpointMeta] = []
    for ep in metas:
        start_idx = max(0, ep.line_start - 1)
        snippet = _extract_fastapi_endpoint_snippet(cleaned, line_offsets, ep)
        dec_line = lines[start_idx] if start_idx < len(lines) else ""
        m_obj = re.search(
            r"(?:@|\b)([A-Za-z_][A-Za-z0-9_.]*)\.(?:get|post|put|patch|delete|options|head|route|api_route|add_api_route|add_route)\b",
            dec_line,
        )
        r_deps: list[str] = []
        if m_obj:
            obj_name = m_obj.group(1)
            r_deps = list(router_deps.get(obj_name) or router_deps.get(obj_name.rsplit(".", 1)[-1], []))
        # Decorator-level dependencies=[...] (any Depends/Security counts) vs handler params (Security or auth-named Depends)
        m_def = re.search(r"\b(?:async\s+)?def\b", snippet)
        dec_part = snippet[: m_def.start()] if m_def else snippet
        sig_part = snippet[m_def.start() :] if m_def else ""
        all_deps = list(
            dict.fromkeys(
                [
                    *r_deps,
                    *_extract_fastapi_auth_deps(dec_part, require_auth_name=False),
                    *_extract_fastapi_auth_deps(sig_part, require_auth_name=True),
                ]
            )
        )
        eff_mode = "authorize" if all_deps else "unannotated"
        out.append(
            HttpEndpointMeta(
                method=ep.method,
                path=ep.path,
                raw_signature=ep.raw_signature,
                line_start=ep.line_start,
                line_end=ep.line_end,
                parent_symbol=ep.parent_symbol,
                auth_mode=eff_mode,
                auth_policies=tuple(all_deps),
                auth_roles=(),
            )
        )
    return out
