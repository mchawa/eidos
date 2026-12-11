"""Tree-sitter AST framework HTTP endpoint and authorization extractors (ASP.NET Core, Spring, NestJS, FastAPI) (CMP-HTTP-TOPOLOGY-LINKER)."""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path
from typing import Any

from eidos.core.index.ast.preprocess import CodeSymbol
from eidos.core.index.http.expr import (
    _CS_HTTP_ATTR_RE,
    HttpEndpointMeta,
    _collect_intra_file_url_env,
    _enclosing_parent_at_line,
    _expand_template_text,
    _extract_balanced_token_snippets,
    _join_http_paths,
    _parse_sg_root,
    _unquote_str_token,
    normalize_http_route_path,
)

_FASTAPI_AUTH_DEP_HINT_RE = re.compile(
    r"(?:auth|user|token|jwt|guard|role|perm|scope|admin|session|api_?key|oauth|bearer|verify|require|current)",
    re.IGNORECASE,
)
_CS_MAP_VERB_RE = re.compile(r"^Map(Get|Post|Put|Patch|Delete|Head|Options)$")
_CS_DECL_KINDS = frozenset({"class_declaration", "record_declaration"})
_CS_PREPROC_ATTR_KINDS = frozenset(
    {"preproc_if_in_attribute_list", "preproc_elif_in_attribute_list", "preproc_else_in_attribute_list"}
)
_SPRING_ROLE_CALL_RE = re.compile(r"has(?:Any)?Role\s*\(([^)]+)\)")
_SPRING_AUTH_CALL_RE = re.compile(r"has(?:Any)?Authority\s*\(([^)]+)\)")
_QUOTED_TOKEN_RE = re.compile(r"['\"]([^'\"]+)['\"]")


def _merge_effective_auth(
    parent_auth: tuple[str, tuple[str, ...], tuple[str, ...]],
    has_anon: bool,
    has_auth: bool,
    act_pols: list[str] | tuple[str, ...],
    act_roles: list[str] | tuple[str, ...],
) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    """Combine enclosing controller/group auth with action-level override/additive auth."""
    c_mode, c_pols, c_roles = parent_auth
    if has_anon:
        return "allow_anonymous", (), ()
    if has_auth:
        eff_pols = tuple(dict.fromkeys([*c_pols, *act_pols])) if c_mode == "authorize" else tuple(act_pols)
        eff_roles = tuple(dict.fromkeys([*c_roles, *act_roles])) if c_mode == "authorize" else tuple(act_roles)
        return "authorize", eff_pols, eff_roles
    return c_mode, c_pols, c_roles


# ---------------------------------------------------------------------------
# C# ASP.NET Core (Tree-sitter SgRoot)
# ---------------------------------------------------------------------------


def _cs_is_record_struct(decl_node: Any) -> bool:
    """Return True if a C# ``record_declaration`` is a value-type ``record struct``."""
    return decl_node.kind() == "record_declaration" and any(
        not c.is_named() and c.text() == "struct" for c in decl_node.children()
    )


def _cs_decl_name(decl_node: Any) -> str:
    """Return the identifier name of a C# class/record/method declaration node."""
    name_node = decl_node.field("name")
    if name_node is not None:
        return name_node.text().strip()
    for child in decl_node.children():
        if child.kind() == "identifier":
            return child.text().strip()
    return ""


def _iter_cs_direct_attributes(decl_node: Any) -> list[Any]:
    """Return all ``attribute`` AST nodes attached directly to ``decl_node`` (including ``#if``-wrapped attribute lists)."""
    attrs: list[Any] = []

    def _collect_from_list(attr_list: Any) -> None:
        for ch in attr_list.children():
            if ch.kind() == "attribute":
                attrs.append(ch)

    def _walk_preproc(pnode: Any) -> None:
        for ch in pnode.children():
            k = ch.kind()
            if k == "attribute_list":
                _collect_from_list(ch)
            elif k in _CS_PREPROC_ATTR_KINDS:
                _walk_preproc(ch)

    for child in decl_node.children():
        k = child.kind()
        if k == "attribute_list":
            _collect_from_list(child)
        elif k in _CS_PREPROC_ATTR_KINDS:
            _walk_preproc(child)
    return attrs


def _cs_attr_name_and_args(attr_node: Any) -> tuple[str, list[tuple[str | None, Any]]]:
    """Return ``(short_name, [(arg_name_or_None, value_node), ...])`` for a C# ``attribute`` AST node."""
    name_node = attr_node.field("name")
    if name_node is None:
        name_node = next(
            (c for c in attr_node.children() if c.kind() in ("identifier", "qualified_name", "alias_qualified_name")),
            None,
        )
    raw_name = name_node.text().strip() if name_node is not None else ""
    short_name = raw_name.rsplit(".", 1)[-1].rsplit("::", 1)[-1].strip()
    args_out: list[tuple[str | None, Any]] = []
    arg_list = next((c for c in attr_node.children() if c.kind() == "attribute_argument_list"), None)
    if arg_list is None:
        return short_name, args_out
    for arg in arg_list.children():
        if arg.kind() != "attribute_argument":
            continue
        named_children = [c for c in arg.children() if c.is_named()]
        has_eq_or_colon = any(not c.is_named() and c.text() in ("=", ":") for c in arg.children())
        if has_eq_or_colon and len(named_children) >= 2:
            args_out.append((named_children[0].text().strip(), named_children[-1]))
        elif named_children:
            args_out.append((None, named_children[-1]))
    return short_name, args_out


def _cs_authorize_args_from_pairs(pairs: list[tuple[str | None, Any]]) -> tuple[list[str], list[str]]:
    """Extract ``(policies, roles)`` from parsed C# ``[Authorize(...)]`` AST argument pairs."""
    policies: list[str] = []
    roles: list[str] = []
    for k, val_node in pairs:
        lit, _ = _unquote_str_token(val_node.text())
        if lit is None:
            continue
        if k is None:
            if lit.strip():
                policies.append(lit.strip())
        elif k.lower() == "policy" and lit.strip():
            policies.append(lit.strip())
        elif k.lower() == "roles":
            roles.extend(r.strip() for r in lit.split(",") if r.strip())
    return policies, roles


def _parse_cs_authorize_args(args_str: str) -> tuple[list[str], list[str]]:
    """Extract ``(policies, roles)`` from a C# ``[Authorize(...)]`` argument list string via ``SgRoot``."""
    stripped = (args_str or "").strip()
    if not stripped:
        return [], []
    root = _parse_sg_root(f"[Authorize({stripped})]\nclass _C {{}}", "csharp")
    if root is None:
        return [], []
    attr = root.find(kind="attribute")
    if attr is None:
        return [], []
    _, pairs = _cs_attr_name_and_args(attr)
    return _cs_authorize_args_from_pairs(pairs)


def _cs_template_arg_from_pairs(pairs: list[tuple[str | None, Any]]) -> str:
    """Extract the route template string literal from parsed ``[Route(...)]`` / ``[Http*(...)]`` AST argument pairs."""
    for k, val_node in pairs:
        if k is None or k.lower() == "template":
            lit, _ = _unquote_str_token(val_node.text())
            if lit is not None:
                return lit
    return ""


def _parse_cs_attributes(
    attr_nodes: list[Any],
) -> tuple[list[tuple[str, str, int, int]], list[str], bool, bool, list[str], list[str]]:
    """Classify C# ``attribute`` AST nodes into ``(http_attrs, route_templates, has_anon, has_auth, policies, roles)``."""
    http_attrs: list[tuple[str, str, int, int]] = []
    route_templates: list[str] = []
    has_anon = False
    has_auth = False
    policies: list[str] = []
    roles: list[str] = []
    for attr in attr_nodes:
        short_name, pairs = _cs_attr_name_and_args(attr)
        if not short_name:
            continue
        if short_name in ("AllowAnonymous", "AllowAnonymousAttribute"):
            has_anon = True
        elif short_name in ("Authorize", "AuthorizeAttribute"):
            has_auth = True
            p_list, r_list = _cs_authorize_args_from_pairs(pairs)
            policies.extend(p_list)
            roles.extend(r_list)
        elif short_name in ("Route", "RouteAttribute"):
            tmpl = _cs_template_arg_from_pairs(pairs)
            if tmpl:
                route_templates.append(tmpl)
        else:
            m_http = _CS_HTTP_ATTR_RE.match(short_name)
            if m_http:
                verb = m_http.group(1).upper()
                tmpl = _cs_template_arg_from_pairs(pairs)
                rng = attr.range()
                http_attrs.append((verb, tmpl, rng.start.line + 1, rng.end.line + 1))
    return http_attrs, route_templates, has_anon, has_auth, list(dict.fromkeys(policies)), list(dict.fromkeys(roles))


def _cs_type_simple_name(type_node: Any) -> str:
    """Extract the trailing simple identifier from a C# type AST node (unwrapping generics and namespace qualifiers)."""
    cur = type_node
    while cur is not None:
        k = cur.kind()
        if k == "identifier":
            return cur.text().strip()
        if k == "generic_name":
            ident = next((c for c in cur.children() if c.kind() == "identifier"), None)
            return ident.text().strip() if ident is not None else ""
        if k in ("qualified_name", "alias_qualified_name"):
            name_n = cur.field("name")
            if name_n is not None:
                cur = name_n
                continue
            named = [c for c in cur.children() if c.is_named()]
            if named:
                cur = named[-1]
                continue
        if k == "primary_constructor_base_type":
            t_n = cur.field("type")
            if t_n is not None:
                cur = t_n
                continue
            named = [c for c in cur.children() if c.is_named()]
            if named:
                cur = named[0]
                continue
        break
    return ""


def _extract_cs_base_names_from_decl(decl_node: Any) -> tuple[str, ...]:
    """Extract normalized immediate base class/interface names from a C# class/record ``base_list`` child."""
    base_list = next((c for c in decl_node.children() if c.kind() == "base_list"), None)
    if base_list is None:
        return ()
    bases: list[str] = []
    for child in base_list.children():
        if not child.is_named() or child.kind() == "argument_list":
            continue
        bname = _cs_type_simple_name(child)
        if bname:
            bases.append(bname)
    return tuple(dict.fromkeys(bases))


def _extract_cs_base_names(base_clause: str) -> tuple[str, ...]:
    """Extract normalized immediate base class/interface names from a C# ``: Base(...), IFoo<T>`` clause via ``SgRoot``."""
    stripped = (base_clause or "").strip()
    if not stripped or re.match(r"^where\b", stripped):
        return ()
    root = _parse_sg_root(f"class _C : {stripped} {{}}", "csharp")
    if root is None:
        return ()
    cls = root.find(kind="class_declaration")
    if cls is None:
        return ()
    return _extract_cs_base_names_from_decl(cls)


def _merge_cs_class_entry(target: dict[str, Any], info: dict[str, Any]) -> None:
    """Merge partial/multi-file C# controller metadata into ``target`` in place."""
    target["bases"] = tuple(dict.fromkeys([*target["bases"], *info["bases"]]))
    if info["route_template"] and not target["route_template"]:
        target["route_template"] = info["route_template"]
    if info["auth_mode"] == "allow_anonymous":
        target["auth_mode"] = "allow_anonymous"
        target["auth_policies"] = ()
        target["auth_roles"] = ()
    elif info["auth_mode"] == "authorize" and target["auth_mode"] != "allow_anonymous":
        target["auth_mode"] = "authorize"
        target["auth_policies"] = tuple(dict.fromkeys([*target["auth_policies"], *info["auth_policies"]]))
        target["auth_roles"] = tuple(dict.fromkeys([*target["auth_roles"], *info["auth_roles"]]))


def _collect_cs_class_metadata(content: str, *, root: Any | None = None) -> dict[str, dict[str, Any]]:
    """Collect C# controller class base-type chains and class-level ``[Route]``/``[Authorize]``/``[AllowAnonymous]`` metadata via ``SgRoot``."""
    sg_root = root if root is not None else _parse_sg_root(content, "csharp")
    if sg_root is None:
        return {}
    meta_by_cls: dict[str, dict[str, Any]] = {}
    for kind in ("class_declaration", "record_declaration"):
        for decl in sg_root.find_all(kind=kind):
            if _cs_is_record_struct(decl):
                continue
            cname = _cs_decl_name(decl)
            if not cname:
                continue
            # Reject malformed incomplete headers lacking a body or semicolon terminator
            has_body = any(c.kind() == "declaration_list" for c in decl.children()) or any(
                not c.is_named() and c.text() == ";" for c in decl.children()
            )
            if not has_body:
                continue
            bases = _extract_cs_base_names_from_decl(decl)
            _http_a, routes, has_anon, has_auth, pols, roles = _parse_cs_attributes(_iter_cs_direct_attributes(decl))
            info: dict[str, Any] = {
                "bases": bases,
                "route_template": routes[0] if routes else "",
                "auth_mode": "allow_anonymous" if has_anon else ("authorize" if has_auth else None),
                "auth_policies": () if has_anon else tuple(pols),
                "auth_roles": () if has_anon else tuple(roles),
            }
            if cname not in meta_by_cls:
                meta_by_cls[cname] = info
            else:
                _merge_cs_class_entry(meta_by_cls[cname], info)
    return meta_by_cls


def collect_aspnet_core_controller_bases(
    cs_files_content: list[tuple[Path, str]],
) -> dict[str, dict[str, Any]]:
    """Build a cross-file ASP.NET Core controller class metadata table for base-controller inheritance (DLT-2026-146)."""
    merged: dict[str, dict[str, Any]] = {}
    for _fp, content in cs_files_content:
        if not content or ("class" not in content and "record" not in content):
            continue
        for cname, info in _collect_cs_class_metadata(content).items():
            if cname not in merged:
                merged[cname] = dict(info)
            else:
                _merge_cs_class_entry(merged[cname], info)
    return merged


def _resolve_cs_inherited_class_meta(
    cname: str,
    class_table: dict[str, dict[str, Any]],
) -> tuple[str, tuple[str, tuple[str, ...], tuple[str, ...]]]:
    """Resolve effective ``(raw_route_template, (auth_mode, policies, roles))`` walking derived -> base controller chain."""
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


def _cs_invocation_member_and_args(inv_node: Any) -> tuple[Any | None, str, list[Any]]:
    """For a C# ``invocation_expression`` ``obj.Method(args)``, return ``(obj_node, method_name, arg_value_nodes)``."""
    fn = inv_node.field("function")
    args_list = inv_node.field("arguments")
    if fn is None or fn.kind() != "member_access_expression" or args_list is None:
        return None, "", []
    # Reject unclosed argument lists (missing closing ')')
    if not args_list.text().rstrip().endswith(")"):
        return None, "", []
    obj_node = fn.field("expression")
    name_node = fn.field("name")
    if obj_node is None or name_node is None:
        return None, "", []
    mname = _cs_type_simple_name(name_node)
    arg_vals: list[Any] = []
    for arg in args_list.children():
        if arg.kind() == "argument":
            named = [c for c in arg.children() if c.is_named()]
            if named:
                arg_vals.append(named[-1])
    return obj_node, mname, arg_vals


def _extract_cs_fluent_chain_auth_from_node(inv_node: Any) -> tuple[str | None, list[str]]:
    """Walk enclosing C# Minimal API fluent call wrappers after ``inv_node`` for ``RequireAuthorization`` / ``AllowAnonymous``."""
    has_anon = False
    has_auth = False
    policies: list[str] = []
    cur = inv_node
    while cur is not None:
        parent = cur.parent()
        if parent is None or parent.kind() != "member_access_expression":
            break
        if parent.field("expression") is None or parent.field("expression").range() != cur.range():
            break
        outer_inv = parent.parent()
        if outer_inv is None or outer_inv.kind() != "invocation_expression":
            break
        _, mname, arg_vals = _cs_invocation_member_and_args(outer_inv)
        if not mname:
            break
        if mname == "AllowAnonymous":
            has_anon = True
        elif mname == "RequireAuthorization":
            has_auth = True
            for v_node in arg_vals:
                lit, _ = _unquote_str_token(v_node.text())
                if lit and lit.strip():
                    policies.append(lit.strip())
        cur = outer_inv
    if has_anon:
        return "allow_anonymous", []
    if has_auth:
        return "authorize", list(dict.fromkeys(policies))
    return None, []


def _cs_enclosing_class_name(node: Any) -> str | None:
    """Return the innermost enclosing C# class/record name for ``node``."""
    anc = node.parent()
    while anc is not None:
        if anc.kind() in _CS_DECL_KINDS and not _cs_is_record_struct(anc):
            cname = _cs_decl_name(anc)
            if cname:
                return cname
        anc = anc.parent()
    return None


def _cs_assigned_var_for_fluent_root(inv_node: Any) -> str | None:
    """Walk out of fluent method calls around ``inv_node`` to find an enclosing ``var x = ...`` or ``x = ...`` LHS name."""
    cur = inv_node
    while cur is not None:
        parent = cur.parent()
        if parent is None:
            return None
        if parent.kind() == "member_access_expression":
            outer = parent.parent()
            if outer is not None and outer.kind() == "invocation_expression":
                cur = outer
                continue
            return None
        if parent.kind() == "variable_declarator":
            ident = next((c for c in parent.children() if c.kind() == "identifier"), None)
            return ident.text().strip() if ident is not None else None
        if parent.kind() == "assignment_expression":
            left = parent.field("left")
            if left is not None and left.kind() == "identifier":
                return left.text().strip()
        return None
    return None


def _extract_aspnet_core_endpoints(
    content: str,
    struct_syms: list[CodeSymbol],
    *,
    base_controllers: dict[str, dict[str, Any]] | None = None,
    root: Any | None = None,
) -> list[HttpEndpointMeta]:
    """Deterministically extract modern ASP.NET Core controller and Minimal API routes plus effective auth metadata via ``SgRoot``."""
    sg_root = root if root is not None else _parse_sg_root(content, "csharp")
    if sg_root is None:
        return []

    local_meta = _collect_cs_class_metadata(content, root=sg_root)
    class_table: dict[str, dict[str, Any]] = {k: dict(v) for k, v in (base_controllers or {}).items()}
    for cname, info in local_meta.items():
        if cname not in class_table:
            class_table[cname] = dict(info)
        else:
            _merge_cs_class_entry(class_table[cname], info)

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

    # 2. Extract controller action endpoints directly from AST method_declaration nodes.
    for meth_node in sg_root.find_all(kind="method_declaration"):
        http_attrs, route_templates, has_anon, has_auth, act_pols, act_roles = _parse_cs_attributes(
            _iter_cs_direct_attributes(meth_node)
        )
        if not http_attrs:
            continue
        parent_cls = _cs_enclosing_class_name(meth_node) or _enclosing_parent_at_line(
            struct_syms, meth_node.range().start.line + 1
        )
        action_slug = _cs_decl_name(meth_node).lower()
        ctrl_slug = re.sub(r"Controller$", "", parent_cls or "", flags=re.IGNORECASE).lower()

        eff_mode, eff_pols, eff_roles = _merge_effective_auth(
            cls_auth.get(parent_cls or "", ("unannotated", (), ())), has_anon, has_auth, act_pols, act_roles
        )

        base_prefix = cls_prefixes.get(parent_cls or "", "")
        for verb, http_tmpl, ep_line_start, ep_line_end in http_attrs:
            cand_tmpls = [http_tmpl] if http_tmpl else (route_templates or [""])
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
    cs_consts, _, _ = _collect_intra_file_url_env(content, ".cs", root=sg_root)
    map_groups: dict[str, tuple[str, str, tuple[str, ...]]] = {}
    invocations = sorted(sg_root.find_all(kind="invocation_expression"), key=lambda n: n.range().start.index)

    def _cs_route_arg(node: Any) -> str | None:
        raw_p, is_t = _unquote_str_token(node.text())
        if raw_p is not None:
            return _expand_template_text(raw_p, cs_consts) if is_t else raw_p
        return cs_consts.get(node.text().strip())

    def _cs_resolve_group_state(recv: Any) -> tuple[str, str, tuple[str, ...]]:
        if recv.kind() == "invocation_expression":
            inner_obj, inner_m, inner_args = _cs_invocation_member_and_args(recv)
            if inner_obj is not None:
                base_pref, base_mode, base_pols = _cs_resolve_group_state(inner_obj)
                if inner_m == "MapGroup" and inner_args:
                    seg = _cs_route_arg(inner_args[0])
                    if seg is not None:
                        base_pref = _join_http_paths(base_pref, seg)
                elif inner_m == "RequireAuthorization":
                    pols = [lit.strip() for a in inner_args if (lit := _unquote_str_token(a.text())[0]) and lit.strip()]
                    base_mode, base_pols, _ = _merge_effective_auth((base_mode, base_pols, ()), False, True, pols, ())
                elif inner_m == "AllowAnonymous":
                    base_mode, base_pols, _ = _merge_effective_auth((base_mode, base_pols, ()), True, False, [], ())
                return base_pref, base_mode, base_pols
        return map_groups.get(recv.text().strip(), ("", "unannotated", ()))

    def _cs_has_outer_map_group(node: Any) -> bool:
        anc = node.parent()
        while anc is not None and anc.kind() in ("member_access_expression", "invocation_expression"):
            if anc.kind() == "invocation_expression" and _cs_invocation_member_and_args(anc)[1] == "MapGroup":
                return True
            anc = anc.parent()
        return False

    for inv in invocations:
        obj_node, mname, arg_vals = _cs_invocation_member_and_args(inv)
        if obj_node is None or mname != "MapGroup" or not arg_vals or _cs_has_outer_map_group(inv):
            continue
        var_name = _cs_assigned_var_for_fluent_root(inv)
        raw_pref = _cs_route_arg(arg_vals[0]) if var_name else None
        if not var_name or raw_pref is None:
            continue
        p_pref, p_mode, p_pols = _cs_resolve_group_state(obj_node)
        chain_mode, chain_pols = _extract_cs_fluent_chain_auth_from_node(inv)
        g_mode, g_pols, _ = _merge_effective_auth(
            (p_mode, p_pols, ()), chain_mode == "allow_anonymous", chain_mode == "authorize", chain_pols, ()
        )
        map_groups[var_name] = (_join_http_paths(p_pref, raw_pref), g_mode, g_pols)

    for inv in invocations:
        obj_node, mname, arg_vals = _cs_invocation_member_and_args(inv)
        m_verb = _CS_MAP_VERB_RE.match(mname) if (obj_node is not None and arg_vals) else None
        expanded_p = _cs_route_arg(arg_vals[0]) if m_verb is not None else None
        if m_verb is None or expanded_p is None or obj_node is None:
            continue
        g_pref, g_mode, g_pols = _cs_resolve_group_state(obj_node)
        norm_p = _join_http_paths(g_pref, expanded_p)
        if not norm_p:
            continue
        chain_mode, chain_pols = _extract_cs_fluent_chain_auth_from_node(inv)
        eff_mode, eff_pols, _ = _merge_effective_auth(
            (g_mode, g_pols, ()), chain_mode == "allow_anonymous", chain_mode == "authorize", chain_pols, ()
        )
        rng = inv.range()
        ep_line_start = rng.start.line + 1
        _add_ep(
            HttpEndpointMeta(
                method=m_verb.group(1).upper(),
                path=norm_p,
                raw_signature=expanded_p,
                line_start=ep_line_start,
                line_end=max(ep_line_start, rng.end.line + 1),
                parent_symbol=_cs_enclosing_class_name(inv) or _enclosing_parent_at_line(struct_syms, ep_line_start),
                auth_mode=eff_mode,
                auth_policies=eff_pols,
                auth_roles=(),
            )
        )
    return endpoints


# ---------------------------------------------------------------------------
# Java / Kotlin Spring Auth Enrichment (Tree-sitter SgRoot)
# ---------------------------------------------------------------------------


def _jvm_annotation_name_and_args_node(ann_node: Any, *, is_kotlin: bool) -> tuple[str, Any | None]:
    """Return ``(short_name, args_node_or_None)`` for a Java or Kotlin annotation AST node."""
    if is_kotlin:
        ci = next((c for c in ann_node.children() if c.kind() == "constructor_invocation"), None)
        if ci is not None:
            ut = next((c for c in ci.children() if c.kind() == "user_type"), None)
            va = next((c for c in ci.children() if c.kind() == "value_arguments"), None)
            raw = ut.text().strip() if ut is not None else ""
            return raw.rsplit(".", 1)[-1].strip(), va
        ut = next((c for c in ann_node.children() if c.kind() == "user_type"), None)
        raw = ut.text().strip() if ut is not None else ""
        return raw.rsplit(".", 1)[-1].strip(), None
    name_n = ann_node.field("name")
    raw = name_n.text().strip() if name_n is not None else ""
    args_n = ann_node.field("arguments") if ann_node.kind() == "annotation" else None
    return raw.rsplit(".", 1)[-1].strip(), args_n


def _jvm_collect_string_literals(node: Any) -> list[str]:
    """Collect unquoted string literal values from a Java/Kotlin AST subtree."""
    out: list[str] = []
    if node is None:
        return out
    for str_n in node.find_all(kind="string_literal"):
        lit, _ = _unquote_str_token(str_n.text())
        if lit is not None:
            out.append(lit.replace('\\"', '"').replace("\\'", "'"))
    return out


def _jvm_direct_annotations(decl_node: Any) -> list[Any]:
    """Return direct annotation AST nodes attached to a Java/Kotlin class or method declaration."""
    mods = next((c for c in decl_node.children() if c.kind() == "modifiers"), None)
    if mods is None:
        return []
    return [c for c in mods.children() if c.kind() in ("annotation", "marker_annotation")]


def _parse_spring_annotations_from_nodes(
    ann_nodes: list[Any], *, is_kotlin: bool
) -> tuple[bool, bool, list[str], list[str]]:
    """Parse Spring ``@PermitAll``, ``@PreAuthorize``, ``@Secured``, ``@RolesAllowed`` from AST annotation nodes."""
    has_permit_all = False
    has_auth = False
    policies: list[str] = []
    roles: list[str] = []
    for ann in ann_nodes:
        short, args_node = _jvm_annotation_name_and_args_node(ann, is_kotlin=is_kotlin)
        args_closed = (
            args_node is not None and args_node.find(kind="ERROR") is None and args_node.text().rstrip().endswith(")")
        )
        if short == "PermitAll":
            has_permit_all = True
        elif short == "PreAuthorize" and args_closed:
            has_auth = True
            expr = "".join(_jvm_collect_string_literals(args_node))
            for m_r in _SPRING_ROLE_CALL_RE.finditer(expr):
                for tok in _QUOTED_TOKEN_RE.findall(m_r.group(1)):
                    roles.append(tok)
                    if tok.startswith("ROLE_"):
                        roles.append(tok[5:])
            for m_a in _SPRING_AUTH_CALL_RE.finditer(expr):
                for tok in _QUOTED_TOKEN_RE.findall(m_a.group(1)):
                    policies.append(tok)
        elif short in ("Secured", "RolesAllowed") and args_closed:
            has_auth = True
            for tok in _jvm_collect_string_literals(args_node):
                roles.append(tok)
                if tok.startswith("ROLE_"):
                    roles.append(tok[5:])
    return has_permit_all, has_auth, list(dict.fromkeys(policies)), list(dict.fromkeys(roles))


_SPRING_SNIPPET_HEAD_RE = re.compile(r"@(?:[A-Za-z0-9_]+\.)*(?:PermitAll|PreAuthorize|Secured|RolesAllowed)\b")
_NEST_SNIPPET_HEAD_RE = re.compile(r"@(?:Public|UseGuards|Roles)\b")
_FASTAPI_SNIPPET_HEAD_RE = re.compile(r"\b(?:Security|Depends)\b(?=\s*\()")


def _parse_spring_auth_annotations(text: str) -> tuple[bool, bool, list[str], list[str]]:
    """Parse Spring ``@PermitAll``, ``@PreAuthorize``, ``@Secured``, ``@RolesAllowed`` from a snippet via ``SgRoot``."""
    stripped = (text or "").strip()
    if not stripped or "@" not in stripped:
        return False, False, [], []
    target = (
        "\n".join(_extract_balanced_token_snippets(stripped, _SPRING_SNIPPET_HEAD_RE))
        if ("|" in stripped or "`" in stripped)
        else stripped
    )
    if not target:
        return False, False, [], []
    root = _parse_sg_root(f"{target}\nclass _C {{}}", "java")
    if root is None:
        return False, False, [], []
    anns = [*root.find_all(kind="annotation"), *root.find_all(kind="marker_annotation")]
    return _parse_spring_annotations_from_nodes(anns, is_kotlin=False)


def _enrich_spring_endpoint_auth(
    content: str,
    struct_syms: list[CodeSymbol],
    metas: list[HttpEndpointMeta],
    *,
    suffix: str | None = None,
    root: Any | None = None,
) -> list[HttpEndpointMeta]:
    """Populate Spring ``@PreAuthorize``/``@Secured``/``@RolesAllowed``/``@PermitAll`` auth metadata via ``SgRoot``."""
    is_kotlin = (suffix or "").lower() in (".kt", ".kts") or (
        suffix is None and bool(re.search(r"\bfun\s+[A-Za-z_]", content))
    )
    sg_root = root if root is not None else _parse_sg_root(content, "kotlin" if is_kotlin else "java")
    if sg_root is None:
        return metas

    cls_kinds = (
        ("class_declaration",) if is_kotlin else ("class_declaration", "record_declaration", "interface_declaration")
    )
    meth_kind = "function_declaration" if is_kotlin else "method_declaration"

    cls_auth: dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]] = {}
    for ck in cls_kinds:
        for cls_node in sg_root.find_all(kind=ck):
            name_n = cls_node.field("name") or next(
                (c for c in cls_node.children() if c.kind() in ("type_identifier", "identifier", "simple_identifier")),
                None,
            )
            if name_n is None:
                continue
            cname = name_n.text().strip()
            has_anon, has_auth, pols, roles = _parse_spring_annotations_from_nodes(
                _jvm_direct_annotations(cls_node), is_kotlin=is_kotlin
            )
            if has_anon:
                cls_auth[cname] = ("allow_anonymous", (), ())
            elif has_auth:
                cls_auth[cname] = ("authorize", tuple(pols), tuple(roles))

    method_spans: list[tuple[int, int, list[Any]]] = []
    for mnode in sg_root.find_all(kind=meth_kind):
        anns = _jvm_direct_annotations(mnode)
        if anns:
            rng = mnode.range()
            method_spans.append((rng.start.line + 1, rng.end.line + 1, anns))

    out: list[HttpEndpointMeta] = []
    for ep in metas:
        matched_anns: list[Any] = []
        for s_ln, e_ln, anns in method_spans:
            if s_ln <= ep.line_start <= e_ln:
                matched_anns = anns
                break
        has_anon, has_auth, act_pols, act_roles = _parse_spring_annotations_from_nodes(
            matched_anns, is_kotlin=is_kotlin
        )
        eff_mode, eff_pols, eff_roles = _merge_effective_auth(
            cls_auth.get(ep.parent_symbol or "", ("unannotated", (), ())), has_anon, has_auth, act_pols, act_roles
        )
        out.append(replace(ep, auth_mode=eff_mode, auth_policies=eff_pols, auth_roles=eff_roles))
    return out


# ---------------------------------------------------------------------------
# TypeScript / NestJS Auth Enrichment (Tree-sitter SgRoot)
# ---------------------------------------------------------------------------


def _ts_class_decorators(cls_node: Any) -> list[Any]:
    """Return all ``decorator`` AST nodes belonging directly to a TS/JS class (including on enclosing ``export_statement``)."""
    decs: list[Any] = []
    parent = cls_node.parent()
    if parent is not None and parent.kind() == "export_statement":
        decs.extend(c for c in parent.children() if c.kind() == "decorator")
    decs.extend(c for c in cls_node.children() if c.kind() == "decorator")
    return decs


def _ts_decorator_call_info(dec_node: Any) -> tuple[str, list[Any] | None]:
    """Return ``(decorator_name, arg_nodes_or_None)`` for a TS/JS ``decorator`` AST node."""
    named = [c for c in dec_node.children() if c.is_named()]
    if not named:
        return "", None
    expr = named[0]
    if expr.kind() == "call_expression":
        if expr.find(kind="ERROR") is not None:
            return "", None
        fn = expr.field("function")
        args_n = expr.field("arguments")
        if fn is None or args_n is None:
            return "", None
        if not any(not c.is_named() and c.text() == ")" for c in args_n.children()):
            return "", None
        name = fn.text().rsplit(".", 1)[-1].strip()
        return name, [c for c in args_n.children() if c.is_named()]
    if expr.kind() in ("identifier", "member_expression"):
        return expr.text().rsplit(".", 1)[-1].strip(), None
    return "", None


def _ts_class_method_decorator_groups(cls_node: Any) -> list[tuple[Any, list[Any]]]:
    """Return ``[(method_node, [decorator_nodes...])]`` for methods inside a TS/JS ``class_body``."""
    body = cls_node.field("body")
    if body is None:
        return []
    groups: list[tuple[Any, list[Any]]] = []
    pending: list[Any] = []
    for child in body.children():
        if not child.is_named():
            continue
        k = child.kind()
        if k == "comment":
            continue
        if k == "decorator":
            pending.append(child)
        elif k in ("method_definition", "abstract_method_signature"):
            # Include any decorators attached inside method_definition too
            own = [c for c in child.children() if c.kind() == "decorator"]
            groups.append((child, [*pending, *own]))
            pending = []
        else:
            pending = []
    return groups


def _parse_nestjs_decorators_from_nodes(dec_nodes: list[Any]) -> tuple[bool, bool, list[str], list[str]]:
    """Parse NestJS ``@Public()``, ``@UseGuards(...)``, and ``@Roles(...)`` from AST ``decorator`` nodes."""
    has_public = False
    has_auth = False
    guards: list[str] = []
    roles: list[str] = []
    for dec in dec_nodes:
        name, arg_nodes = _ts_decorator_call_info(dec)
        if name == "Public" and arg_nodes is not None and len(arg_nodes) == 0:
            has_public = True
        elif name == "UseGuards" and arg_nodes is not None:
            has_auth = True
            for arg in arg_nodes:
                if arg.kind() == "new_expression":
                    ctor = arg.field("constructor")
                    g_name = ctor.text().strip() if ctor is not None else ""
                elif arg.kind() == "call_expression":
                    fn = arg.field("function")
                    g_name = fn.text().strip() if fn is not None else ""
                else:
                    g_name = arg.text().strip()
                if g_name:
                    guards.append(g_name)
        elif name == "Roles" and arg_nodes:
            has_auth = True
            for arg in arg_nodes:
                lit, _ = _unquote_str_token(arg.text())
                if lit is not None:
                    roles.append(lit)
    return has_public, has_auth, list(dict.fromkeys(guards)), list(dict.fromkeys(roles))


def _parse_nestjs_auth_decorators(text: str) -> tuple[bool, bool, list[str], list[str]]:
    """Parse NestJS ``@Public()``, ``@UseGuards(...)``, and ``@Roles(...)`` from a snippet via ``SgRoot``."""
    stripped = (text or "").strip()
    if not stripped or "@" not in stripped:
        return False, False, [], []
    target = (
        "\n".join(_extract_balanced_token_snippets(stripped, _NEST_SNIPPET_HEAD_RE))
        if ("|" in stripped or "`" in stripped)
        else stripped
    )
    if not target:
        return False, False, [], []
    root = _parse_sg_root(f"{target}\nclass _C {{}}", "typescript")
    if root is None:
        return False, False, [], []
    return _parse_nestjs_decorators_from_nodes(list(root.find_all(kind="decorator")))


def _enrich_nestjs_endpoint_auth(
    content: str,
    struct_syms: list[CodeSymbol],
    metas: list[HttpEndpointMeta],
    *,
    suffix: str = ".ts",
    root: Any | None = None,
) -> list[HttpEndpointMeta]:
    """Populate NestJS ``@UseGuards``/``@Roles``/``@Public`` auth metadata on TS/JS controller endpoints via ``SgRoot``."""
    if "Controller" not in content or "@" not in content:
        return metas
    sg_root = root if root is not None else _parse_sg_root(content, suffix)
    if sg_root is None:
        return metas

    cls_auth: dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]] = {}
    ctrl_classes: set[str] = set()
    method_dec_spans: list[tuple[str, int, int, list[Any]]] = []

    ts_cls_kinds = (
        ("class_declaration",)
        if suffix.lower() in (".js", ".mjs", ".cjs")
        else ("class_declaration", "abstract_class_declaration")
    )
    for ck in ts_cls_kinds:
        for cls_node in sg_root.find_all(kind=ck):
            name_n = cls_node.field("name")
            if name_n is None:
                continue
            cname = name_n.text().strip()
            cdecs = _ts_class_decorators(cls_node)
            if not any(_ts_decorator_call_info(d)[0] == "Controller" for d in cdecs):
                continue
            ctrl_classes.add(cname)
            has_pub, has_auth, guards, roles = _parse_nestjs_decorators_from_nodes(cdecs)
            if has_pub:
                cls_auth[cname] = ("allow_anonymous", (), ())
            elif has_auth:
                cls_auth[cname] = ("authorize", tuple(guards), tuple(roles))
            for _mnode, mdecs in _ts_class_method_decorator_groups(cls_node):
                if mdecs:
                    s_ln = min(d.range().start.line + 1 for d in mdecs)
                    e_ln = max(d.range().end.line + 1 for d in mdecs)
                    method_dec_spans.append((cname, s_ln, e_ln, mdecs))

    out: list[HttpEndpointMeta] = []
    for ep in metas:
        if ep.parent_symbol not in ctrl_classes:
            out.append(ep)
            continue
        matched_decs: list[Any] = []
        for cname, s_ln, e_ln, mdecs in method_dec_spans:
            if cname == ep.parent_symbol and s_ln <= ep.line_start <= e_ln:
                matched_decs = mdecs
                break
        has_pub, has_auth, act_guards, act_roles = _parse_nestjs_decorators_from_nodes(matched_decs)
        eff_mode, eff_guards, eff_roles = _merge_effective_auth(
            cls_auth.get(ep.parent_symbol or "", ("unannotated", (), ())), has_pub, has_auth, act_guards, act_roles
        )
        out.append(replace(ep, auth_mode=eff_mode, auth_policies=eff_guards, auth_roles=eff_roles))
    return out


# ---------------------------------------------------------------------------
# Python FastAPI Auth Enrichment (Tree-sitter SgRoot)
# ---------------------------------------------------------------------------


def _py_call_first_callable_name(arg_node: Any) -> str:
    """Return the callable identifier/attribute name from the first arg of ``Security(fn)`` / ``Depends(fn)``."""
    cur = arg_node
    if cur.kind() == "call":
        fn = cur.field("function")
        return fn.text().strip() if fn is not None else ""
    return cur.text().strip()


def _extract_fastapi_auth_deps_from_node(node: Any | None, *, require_auth_name: bool) -> list[str]:
    """Extract FastAPI ``Security(...)`` and ``Depends(...)`` auth dependency names and scopes from a Python AST node."""
    if node is None:
        return []
    found: list[str] = []
    for call in node.find_all(kind="call"):
        fn = call.field("function")
        args_n = call.field("arguments")
        if fn is None or args_n is None:
            continue
        short = fn.text().rsplit(".", 1)[-1].strip()
        if short not in ("Security", "Depends"):
            continue
        pos_args: list[Any] = []
        kw_args: dict[str, Any] = {}
        for c in args_n.children():
            if not c.is_named():
                continue
            if c.kind() == "keyword_argument":
                k_n = c.field("name")
                v_n = c.field("value")
                if k_n is not None and v_n is not None:
                    kw_args[k_n.text().strip()] = v_n
            else:
                pos_args.append(c)
        dep_node = kw_args.get("dependency") or (pos_args[0] if pos_args else None)
        if short == "Security":
            if dep_node is not None:
                dep_name = _py_call_first_callable_name(dep_node)
                if dep_name:
                    found.append(dep_name)
            scopes_node = kw_args.get("scopes")
            if scopes_node is not None:
                for str_n in scopes_node.find_all(kind="string"):
                    lit, _ = _unquote_str_token(str_n.text())
                    if lit:
                        found.append(lit)
        elif dep_node is not None:
            dep_name = _py_call_first_callable_name(dep_node)
            if dep_name and (not require_auth_name or _FASTAPI_AUTH_DEP_HINT_RE.search(dep_name)):
                found.append(dep_name)
    return list(dict.fromkeys(found))


def _py_route_decorator_receiver(dec_or_call: Any) -> str:
    """Return dotted router receiver name (e.g. ``self.router``) from a FastAPI decorator or ``add_api_route`` call."""
    call_n = (
        dec_or_call
        if dec_or_call.kind() == "call"
        else next((c for c in dec_or_call.children() if c.kind() == "call"), None)
    )
    if call_n is None:
        return ""
    fn = call_n.field("function")
    if fn is None or fn.kind() != "attribute":
        return ""
    obj = fn.field("object")
    return re.sub(r"\s+", "", obj.text()) if obj is not None else ""


def _extract_fastapi_auth_deps(snippet: str, *, require_auth_name: bool) -> list[str]:
    """Extract FastAPI ``Security(...)`` and ``Depends(...)`` auth dependency names and scopes from a snippet via ``SgRoot``."""
    stripped = (snippet or "").strip()
    if not stripped or ("Security" not in stripped and "Depends" not in stripped):
        return []
    root = _parse_sg_root(stripped, "python")
    if root is not None and root.find(kind="ERROR") is None:
        return _extract_fastapi_auth_deps_from_node(root, require_auth_name=require_auth_name)
    candidates = _extract_balanced_token_snippets(stripped, _FASTAPI_SNIPPET_HEAD_RE)
    if not candidates:
        return _extract_fastapi_auth_deps_from_node(root, require_auth_name=require_auth_name)
    found: list[str] = []
    for cand in candidates:
        c_root = _parse_sg_root(cand, "python")
        found.extend(_extract_fastapi_auth_deps_from_node(c_root, require_auth_name=require_auth_name))
    return list(dict.fromkeys(found))


def _enrich_fastapi_endpoint_auth(
    content: str,
    metas: list[HttpEndpointMeta],
    *,
    root: Any | None = None,
) -> list[HttpEndpointMeta]:
    """Populate FastAPI ``Security``/``Depends`` auth metadata on Python endpoints via ``SgRoot``."""
    sg_root = root if root is not None else _parse_sg_root(content, "python")
    if sg_root is None:
        return metas

    # 1. Router/App constructor dependencies
    router_deps: dict[str, list[str]] = {}
    constructed_routers: set[str] = set()
    for assign in sg_root.find_all(kind="assignment"):
        left, right = assign.field("left"), assign.field("right")
        if left is None or right is None or right.kind() != "call":
            continue
        fn = right.field("function")
        if fn is None or fn.text().rsplit(".", 1)[-1].strip() not in ("APIRouter", "FastAPI"):
            continue
        r_key = re.sub(r"\s+", "", left.text())
        constructed_routers.add(r_key)
        deps = _extract_fastapi_auth_deps_from_node(right.field("arguments"), require_auth_name=False)
        if deps:
            router_deps[r_key] = deps

    # 2. include_router dependency propagation
    include_edges: list[tuple[str, str, list[str]]] = []
    for call in sg_root.find_all(kind="call"):
        fn = call.field("function")
        args_n = call.field("arguments")
        if fn is None or fn.kind() != "attribute" or args_n is None:
            continue
        attr_n = fn.field("attribute")
        obj_n = fn.field("object")
        if attr_n is None or obj_n is None or attr_n.text().strip() != "include_router":
            continue
        parent_obj = re.sub(r"\s+", "", obj_n.text())
        rname = ""
        pos_first: str = ""
        for c in args_n.children():
            if not c.is_named():
                continue
            if c.kind() == "keyword_argument":
                k_n = c.field("name")
                v_n = c.field("value")
                if k_n is not None and v_n is not None and k_n.text().strip() == "router":
                    rname = re.sub(r"\s+", "", v_n.text())
            elif not pos_first:
                pos_first = re.sub(r"\s+", "", c.text())
        rname = rname or pos_first
        if rname:
            include_edges.append(
                (parent_obj, rname, _extract_fastapi_auth_deps_from_node(args_n, require_auth_name=False))
            )

    for _ in range(len(include_edges) + 1):
        changed = False
        for parent_obj, rname, edge_deps in include_edges:
            deps = list(dict.fromkeys([*router_deps.get(parent_obj, []), *edge_deps]))
            if not deps:
                continue
            prev = router_deps.get(rname, [])
            merged = list(dict.fromkeys([*prev, *deps]))
            if merged != prev:
                router_deps[rname] = merged
                changed = True
        if not changed:
            break

    # 3. Map each decorated handler (and incomplete ERROR stubs) and imperative add_api_route call by line
    endpoint_ast_info: dict[int, tuple[str, list[Any], Any | None]] = {}
    for dec_def in sg_root.find_all(kind="decorated_definition"):
        decs = [c for c in dec_def.children() if c.kind() == "decorator"]
        fn_def = next((c for c in dec_def.children() if c.kind() == "function_definition"), None)
        params_n = fn_def.field("parameters") if fn_def is not None else None
        for d in decs:
            endpoint_ast_info[d.range().start.line + 1] = (_py_route_decorator_receiver(d), decs, params_n)

    # Graceful syntax-error recovery for WIP/incomplete handlers (e.g. missing trailing ':' after return annotation)
    for err in sg_root.find_all(kind="ERROR"):
        decs = [c for c in err.children() if c.kind() == "decorator"]
        if decs:
            params_n = next((c for c in err.children() if c.kind() == "parameters"), None)
            for d in decs:
                endpoint_ast_info.setdefault(
                    d.range().start.line + 1, (_py_route_decorator_receiver(d), decs, params_n)
                )

    # Standalone add_api_route / add_route calls
    for call in sg_root.find_all(kind="call"):
        fn = call.field("function")
        attr_n = fn.field("attribute") if fn is not None and fn.kind() == "attribute" else None
        if attr_n is not None and attr_n.text().strip() in ("add_api_route", "add_route"):
            endpoint_ast_info.setdefault(
                call.range().start.line + 1, (_py_route_decorator_receiver(call), [call], None)
            )

    include_targets = {r for _, r, _ in include_edges if r not in constructed_routers and not r.startswith("self.")}
    out: list[HttpEndpointMeta] = []
    for ep in metas:
        obj_name, dec_nodes, params_n = endpoint_ast_info.get(ep.line_start, ("", [], None))
        r_deps = list(router_deps.get(obj_name, [])) if obj_name else []
        if not r_deps and obj_name and "." not in obj_name:
            cands = [k for k in include_targets if k.endswith(f".{obj_name}")]
            if len(cands) == 1:
                r_deps = list(router_deps.get(cands[0], []))
        dec_deps = [d for dn in dec_nodes for d in _extract_fastapi_auth_deps_from_node(dn, require_auth_name=False)]
        sig_deps = _extract_fastapi_auth_deps_from_node(params_n, require_auth_name=True)
        all_deps = list(dict.fromkeys([*r_deps, *dec_deps, *sig_deps]))
        mode = "authorize" if all_deps else "unannotated"
        out.append(replace(ep, auth_mode=mode, auth_policies=tuple(all_deps), auth_roles=()))
    return out
