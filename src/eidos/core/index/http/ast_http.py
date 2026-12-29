"""Static polyglot HTTP server endpoint and client request Tree-sitter AST extractor (CMP-HTTP-TOPOLOGY-LINKER)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from eidos.core.index.ast.preprocess import (
    CodeSymbol,
    _extract_sfc_script_blocks,
    _ts_variable_binding_names,
    is_comment_node,
    non_comment_named_children,
)
from eidos.core.index.http.expr import (
    _CS_HTTP_ATTR_RE as _CS_HTTP_ATTR_RE,
)
from eidos.core.index.http.expr import (
    _HTTP_METHODS,
    _NEXT_APP_ROUTE_RE,
    _TS_NON_HANDLER_LAST_ARG_KINDS,
    HttpEndpointMeta,
    _collect_intra_file_url_env,
    _collect_spring_string_consts,
    _collect_ts_declared_routers,
    _compose_router_prefixes,
    _enclosing_parent_at_line,
    _eval_spring_path_node_opt,
    _eval_url_expr,
    _eval_url_node,
    _expand_template_text,
    _extract_js_object_prop_node,
    _extract_ts_http_method_from_node,
    _is_ts_router_receiver_name,
    _join_http_paths,
    _parse_sg_root,
    _unquote_str_token,
    _unwrap_ts_expr_node,
    normalize_http_route_path,
)
from eidos.core.index.http.expr import (
    _blank_comments_outside_strings as _blank_comments_outside_strings,
)
from eidos.core.index.http.expr import (
    _skip_cs_verbatim_string as _skip_cs_verbatim_string,
)
from eidos.core.index.http.frameworks import (
    _collect_cs_class_metadata as _collect_cs_class_metadata,
)
from eidos.core.index.http.frameworks import (
    _enrich_fastapi_endpoint_auth,
    _enrich_nestjs_endpoint_auth,
    _enrich_spring_endpoint_auth,
    _extract_aspnet_core_endpoints,
    _jvm_annotation_name_and_args_node,
    _jvm_direct_annotations,
    _ts_class_decorators,
    _ts_class_method_decorator_groups,
    _ts_decorator_call_info,
)
from eidos.core.index.http.frameworks import (
    _extract_cs_base_names as _extract_cs_base_names,
)
from eidos.core.index.http.frameworks import (
    _extract_fastapi_auth_deps as _extract_fastapi_auth_deps,
)
from eidos.core.index.http.frameworks import (
    _parse_cs_authorize_args as _parse_cs_authorize_args,
)
from eidos.core.index.http.frameworks import (
    _parse_nestjs_auth_decorators as _parse_nestjs_auth_decorators,
)
from eidos.core.index.http.frameworks import (
    _parse_spring_auth_annotations as _parse_spring_auth_annotations,
)
from eidos.core.index.http.frameworks import (
    _resolve_cs_inherited_class_meta as _resolve_cs_inherited_class_meta,
)
from eidos.core.index.http.frameworks import (
    collect_aspnet_core_controller_bases as collect_aspnet_core_controller_bases,
)

# Re-exported for FACADE_EXPORT_CONTRACTS parity
_eval_url_expr = _eval_url_expr
_join_http_paths = _join_http_paths

_TS_HTTP_ENDPOINT_HINT_RE = re.compile(
    r"@(?:[A-Za-z_$][\w$]*\.)*(?:Controller|Get|Post|Put|Patch|Delete|Options|Head)\b|\.(?:get|post|put|patch|delete|options|head)\s*[<(]"
)
_TS_HTTP_REQUEST_HINT_RE = re.compile(r"\b(?:fetch|EventSource|axios|ky|http|httpClient)\b")
_GO_HANDLE_VERB_RE = re.compile(r"^(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+(.+)$")
_SPRING_MAPPING_VERB_RE = re.compile(r"^(Get|Post|Put|Patch|Delete)Mapping$")
_SPRING_REQ_METHOD_RE = re.compile(r"RequestMethod\.(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)")

_TS_NON_ROUTER_RECEIVERS = frozenset(
    {
        "axios",
        "ky",
        "http",
        "httpClient",
        "apiClient",
        "client",
        "fetch",
        "Reflect",
        "Object",
        "Map",
        "Set",
        "WeakMap",
        "Headers",
        "URLSearchParams",
        "FormData",
        "formData",
        "params",
        "searchParams",
        "cookies",
        "headers",
        "cache",
        "store",
        "storage",
        "localStorage",
        "sessionStorage",
        "config",
        "env",
        "redis",
        "db",
        "knex",
        "prisma",
        "ctx",
        "req",
        "res",
        "request",
        "response",
    }
)
_GO_NON_ROUTER_RECEIVERS = frozenset(
    {
        "http",
        "Header",
        "Headers",
        "header",
        "headers",
        "Query",
        "query",
        "Values",
        "values",
        "Form",
        "form",
        "PostForm",
        "Params",
        "params",
        "Cookies",
        "cookies",
        "cache",
        "store",
        "kv",
        "db",
        "redis",
        "rdb",
        "memcache",
        "map",
        "dict",
        "registry",
        "config",
        "cfg",
        "viper",
        "env",
        "flag",
        "flags",
        "os",
        "ctx",
        "context",
        "req",
        "request",
        "resp",
        "response",
        "client",
        "httpClient",
        "resty",
    }
)
_PY_ROUTE_DECORATOR_VERBS = frozenset(
    {"get", "post", "put", "patch", "delete", "options", "head", "route", "api_route"}
)
_TS_HTTP_VERBS_LOWER = frozenset({"get", "post", "put", "patch", "delete", "options", "head"})
_GO_HTTP_VERBS = frozenset(
    {
        "GET",
        "POST",
        "PUT",
        "PATCH",
        "DELETE",
        "HEAD",
        "OPTIONS",
        "Get",
        "Post",
        "Put",
        "Patch",
        "Delete",
        "Head",
        "Options",
    }
)


def _has_closing_paren(args_node: Any | None) -> bool:
    """Return True if an AST argument-list node ends with a real closing ``)`` token."""
    return args_node is not None and args_node.text().rstrip().endswith(")")


def _resolve_ts_ast_receiver(obj_node: Any | None) -> tuple[str, str] | None:
    """Resolve ``(full_receiver, leaf_receiver)`` from a TS/JS ``member_expression`` object AST node."""
    cur = obj_node
    while cur is not None:
        k = cur.kind()
        if k in ("identifier", "this"):
            txt = cur.text().strip()
            return (txt, txt) if txt else None
        if k == "member_expression":
            segs: list[str] = []
            node = cur
            while node is not None and node.kind() == "member_expression":
                prop = node.field("property")
                if prop is None or prop.kind() not in ("property_identifier", "identifier"):
                    return None
                segs.append(prop.text().strip())
                node = node.field("object")
            if node is None:
                return None
            if node.kind() in ("identifier", "this"):
                segs.append(node.text().strip())
                segs.reverse()
                return ".".join(segs), segs[-1]
            if node.kind() == "call_expression":
                cur = node
                continue
            return None
        if k == "call_expression":
            fn = cur.field("function")
            if fn is None:
                return None
            if fn.kind() == "identifier":
                name = fn.text().strip()
                return (name, name) if name else None
            if fn.kind() == "member_expression":
                cur = fn.field("object")
                continue
            return None
        return None
    return None


def _collect_all_ts_string_consts(sg_root: Any, url_consts: dict[str, str]) -> dict[str, str]:
    """Collect all intra-file TS/JS string/template constants (expanding interpolations against URL constants)."""
    all_consts: dict[str, str] = dict(url_consts)
    for decl in sg_root.find_all(kind="variable_declarator"):
        n_node = decl.field("name")
        v_node = decl.field("value")
        if (
            n_node is not None
            and v_node is not None
            and n_node.kind() == "identifier"
            and v_node.kind() in ("string", "template_string")
        ):
            lit, is_t = _unquote_str_token(v_node.text().strip())
            if lit is not None:
                all_consts[n_node.text().strip()] = _expand_template_text(lit, url_consts) if is_t else lit
    return all_consts


def _extract_py_call_pos_and_kw(args_node: Any) -> tuple[list[Any], dict[str, Any]]:
    """Split a Python ``argument_list`` AST node into ``(positional_nodes, keyword_dict)``, excluding comment nodes."""
    pos_args: list[Any] = []
    kw_args: dict[str, Any] = {}
    for c in non_comment_named_children(args_node):
        if c.kind() == "keyword_argument":
            k_n = c.field("name")
            v_n = c.field("value")
            if k_n is not None and v_n is not None:
                kw_args[k_n.text().strip()] = v_n
        else:
            pos_args.append(c)
    return pos_args, kw_args


def _has_preceding_dot_token(node: Any) -> bool:
    """Return True if the immediately preceding non-comment AST sibling at the node's start boundary is a '.' token."""
    cur = node
    start_idx = node.range().start.index
    while cur is not None:
        sib = cur.prev()
        while sib is not None and is_comment_node(sib):
            sib = sib.prev()
        if sib is not None:
            return sib.text().strip() == "."
        parent = cur.parent()
        if parent is None or parent.range().start.index != start_idx:
            break
        cur = parent
    return False


def _extract_spring_mapping_path_from_node(
    args_node: Any | None,
    consts: dict[str, str],
    *,
    is_kotlin: bool,
) -> str | None:
    """Extract the first route path string from a Java/Kotlin ``@*Mapping`` annotation argument AST node."""
    if args_node is None:
        return ""

    saw_path_expr = False
    if is_kotlin:
        for arg in args_node.children():
            if arg.kind() != "value_argument":
                continue
            named = non_comment_named_children(arg)
            has_eq = any(not c.is_named() and c.text() == "=" for c in arg.children())
            if has_eq and len(named) >= 2:
                kname = named[0].text().strip()
                if kname not in ("value", "path"):
                    continue
                saw_path_expr = True
                val = _eval_spring_path_node_opt(named[-1], consts)
                if val is not None:
                    return val
            elif named:
                saw_path_expr = True
                val = _eval_spring_path_node_opt(named[-1], consts)
                if val is not None:
                    return val
        return None if saw_path_expr else ""

    for child in non_comment_named_children(args_node):
        if child.kind() == "element_value_pair":
            k_n = child.field("key")
            v_n = child.field("value")
            if k_n is not None and v_n is not None and k_n.text().strip() in ("value", "path"):
                saw_path_expr = True
                val = _eval_spring_path_node_opt(v_n, consts)
                if val is not None:
                    return val
        else:
            saw_path_expr = True
            val = _eval_spring_path_node_opt(child, consts)
            if val is not None:
                return val
    return None if saw_path_expr else ""


def _emit_python_http_endpoints(sg_root: Any, consts: dict[str, str], emit_node: Any) -> None:
    """Extract FastAPI/APIRouter, Flask/Blueprint, and Starlette HTTP endpoints from a Python ``SgRoot``."""
    base_prefixes: dict[str, str] = {}
    for assign in sg_root.find_all(kind="assignment"):
        left = assign.field("left")
        right = assign.field("right")
        if left is None or right is None or right.kind() != "call":
            continue
        fn = right.field("function")
        args_n = right.field("arguments")
        if fn is None or args_n is None or fn.text().rsplit(".", 1)[-1].strip() not in ("APIRouter", "Blueprint"):
            continue
        _, kw_args = _extract_py_call_pos_and_kw(args_n)
        pref_n = kw_args.get("prefix") or kw_args.get("url_prefix")
        pref_lit = _eval_url_node(pref_n, consts, {}) if pref_n is not None else ""
        r_key = re.sub(r"\s+", "", left.text())
        base_prefixes[r_key] = pref_lit or ""
        if "." in r_key:
            base_prefixes.setdefault(r_key.rsplit(".", 1)[-1], pref_lit or "")

    include_edges: list[tuple[str, str, str]] = []
    for call in sg_root.find_all(kind="call"):
        fn = call.field("function")
        args_n = call.field("arguments")
        if fn is None or fn.kind() != "attribute" or args_n is None:
            continue
        attr_n = fn.field("attribute")
        obj_n = fn.field("object")
        if attr_n is None or obj_n is None or attr_n.text().strip() not in ("include_router", "register_blueprint"):
            continue
        pos_args, kw_args = _extract_py_call_pos_and_kw(args_n)
        r_node = kw_args.get("router") or (pos_args[0] if pos_args else None)
        pref_n = kw_args.get("prefix") or kw_args.get("url_prefix")
        if r_node is not None:
            parent_name = re.sub(r"\s+", "", obj_n.text())
            child_name = re.sub(r"\s+", "", r_node.text())
            inc_lit = _eval_url_node(pref_n, consts, {}) if pref_n is not None else ""
            if parent_name and child_name:
                include_edges.append((parent_name, child_name, inc_lit or ""))
    router_prefixes = _compose_router_prefixes(base_prefixes, include_edges)

    def _resolve_py_route_path(pos_args: list[Any], kw_args: dict[str, Any], prefix: str) -> tuple[str, str]:
        path_node = kw_args.get("path") or (pos_args[0] if pos_args else None)
        if path_node is None:
            return "", ""
        raw_txt = path_node.text().strip()
        lit, is_t = _unquote_str_token(raw_txt)
        if lit is not None and not is_t:
            return _join_http_paths(prefix, lit), lit
        return _eval_url_node(path_node, consts, {}, base_prefix=prefix), raw_txt

    def _extract_py_methods(kw_args: dict[str, Any]) -> list[str]:
        meth_node = kw_args.get("methods")
        if meth_node is None:
            return ["GET"]
        verbs = [
            lit.strip()
            for str_n in meth_node.find_all(kind="string")
            if (lit := _unquote_str_token(str_n.text())[0]) and lit.strip().isalpha()
        ]
        return verbs or ["GET"]

    seen_dec_calls: set[tuple[int, int]] = set()
    for dec in sg_root.find_all(kind="decorator"):
        call_n = next((c for c in dec.children() if c.kind() == "call"), None)
        if call_n is None:
            continue
        fn = call_n.field("function")
        args_n = call_n.field("arguments")
        if fn is None or fn.kind() != "attribute" or args_n is None or not _has_closing_paren(args_n):
            continue
        obj_n, attr_n = fn.field("object"), fn.field("attribute")
        if obj_n is None or attr_n is None:
            continue
        verb_or_route = attr_n.text().strip().lower()
        if verb_or_route not in _PY_ROUTE_DECORATOR_VERBS:
            continue
        seen_dec_calls.add((call_n.range().start.index, call_n.range().end.index))
        obj = re.sub(r"\s+", "", obj_n.text())
        pos_args, kw_args = _extract_py_call_pos_and_kw(args_n)
        prefix = router_prefixes.get(obj) or router_prefixes.get(obj.rsplit(".", 1)[-1], "")
        full_path, raw_p = _resolve_py_route_path(pos_args, kw_args, prefix)
        if not full_path:
            continue
        if verb_or_route in ("route", "api_route"):
            for v in _extract_py_methods(kw_args):
                emit_node(v, full_path, raw_p, dec)
        else:
            emit_node(verb_or_route, full_path, raw_p, dec)

    for call in sg_root.find_all(kind="call"):
        if (call.range().start.index, call.range().end.index) in seen_dec_calls:
            continue
        fn = call.field("function")
        args_n = call.field("arguments")
        if fn is None or args_n is None or not _has_closing_paren(args_n):
            continue
        if fn.kind() == "attribute":
            obj_n, attr_n = fn.field("object"), fn.field("attribute")
            if obj_n is not None and attr_n is not None and attr_n.text().strip() in ("add_api_route", "add_route"):
                obj = re.sub(r"\s+", "", obj_n.text())
                pos_args, kw_args = _extract_py_call_pos_and_kw(args_n)
                prefix = router_prefixes.get(obj) or router_prefixes.get(obj.rsplit(".", 1)[-1], "")
                full_path, raw_p = _resolve_py_route_path(pos_args, kw_args, prefix)
                if full_path:
                    for v in _extract_py_methods(kw_args):
                        emit_node(v, full_path, raw_p, call)
                continue
        if fn.text().rsplit(".", 1)[-1].strip() == "Route":
            pos_args, kw_args = _extract_py_call_pos_and_kw(args_n)
            if len(pos_args) + len(kw_args) >= 2:
                norm_p, raw_p = _resolve_py_route_path(pos_args, kw_args, "")
                if norm_p:
                    for v in _extract_py_methods(kw_args):
                        emit_node(v, norm_p, raw_p, call)


def _emit_ts_js_http_endpoints(
    sg_root: Any,
    suffix: str,
    content: str,
    consts: dict[str, str],
    helpers: dict[str, tuple[str, str]],
    clients: dict[str, str],
    emit_node: Any,
) -> None:
    """Extract NestJS controller and Express/Fastify/Hono/Koa HTTP endpoints from a TS/JS ``SgRoot``."""
    all_ts_consts = _collect_all_ts_string_consts(sg_root, consts)

    def _resolve_nest_node(expr_node: Any) -> str:
        cur = _unwrap_ts_expr_node(expr_node)
        if cur is None:
            return ""
        if cur.kind() == "array":
            items = non_comment_named_children(cur)
            cur = _unwrap_ts_expr_node(items[0]) if items else None
            if cur is None:
                return ""
        raw_t = cur.text().strip()
        lit, is_t = _unquote_str_token(raw_t)
        if lit is not None:
            return _expand_template_text(lit, all_ts_consts) if is_t else lit
        if raw_t in all_ts_consts:
            return all_ts_consts[raw_t]
        return _eval_url_node(cur, all_ts_consts, helpers, "")

    ts_cls_kinds = (
        ("class_declaration",)
        if suffix in (".js", ".mjs", ".cjs")
        else ("class_declaration", "abstract_class_declaration")
    )
    for ck in ts_cls_kinds:
        for cls_node in sg_root.find_all(kind=ck):
            ctrl_prefix: str | None = None
            for dec in _ts_class_decorators(cls_node):
                dname, dargs = _ts_decorator_call_info(dec)
                if dname != "Controller" or dargs is None:
                    continue
                if not dargs:
                    ctrl_prefix = ""
                else:
                    first_a = _unwrap_ts_expr_node(dargs[0])
                    if first_a is not None and first_a.kind() == "object":
                        p_val = _extract_js_object_prop_node(first_a, "path")
                        ctrl_prefix = _resolve_nest_node(p_val) if p_val is not None else ""
                    else:
                        ctrl_prefix = _resolve_nest_node(dargs[0])
                break
            if ctrl_prefix is None:
                continue
            for _mnode, mdecs in _ts_class_method_decorator_groups(cls_node):
                for dec in mdecs:
                    dname, dargs = _ts_decorator_call_info(dec)
                    if dargs is None or dname.upper() not in _HTTP_METHODS:
                        continue
                    sub_path = _resolve_nest_node(dargs[0]) if dargs else ""
                    emit_node(dname, _join_http_paths(ctrl_prefix, sub_path), sub_path or "/", dec)

    def _extract_hono_base_chain(expr_node: Any) -> tuple[str | None, str]:
        cur = _unwrap_ts_expr_node(expr_node)
        prefixes: list[str] = []
        while cur is not None and cur.kind() == "call_expression":
            c_fn, c_args = cur.field("function"), cur.field("arguments")
            if c_fn is None or c_fn.kind() != "member_expression" or c_args is None:
                break
            c_prop = c_fn.field("property")
            c_pname = c_prop.text().strip() if c_prop is not None else ""
            if c_pname == "basePath":
                c_arg_nodes = non_comment_named_children(c_args)
                if c_arg_nodes and (c_lit := _unquote_str_token(c_arg_nodes[0].text())[0]):
                    prefixes.append(c_lit)
                cur = _unwrap_ts_expr_node(c_fn.field("object"))
                continue
            if c_pname in ("route", "use"):
                cur = _unwrap_ts_expr_node(c_fn.field("object"))
                continue
            break
        accum = ""
        for pref_seg in reversed(prefixes):
            accum = _join_http_paths(accum, pref_seg) if accum else pref_seg
        if cur is not None and cur.kind() == "identifier":
            return cur.text().strip(), accum
        if cur is not None and "Hono" in cur.text():
            return "__new_hono__", accum
        return None, accum

    base_mounts: dict[str, str] = {}
    mount_edges: list[tuple[str, str, str]] = []
    for decl in sg_root.find_all(kind="variable_declarator"):
        n_node, v_node = decl.field("name"), decl.field("value")
        if n_node is None or v_node is None or n_node.kind() != "identifier" or v_node.kind() != "call_expression":
            continue
        root_var, accum_pref = _extract_hono_base_chain(v_node)
        if not accum_pref:
            continue
        var_name = n_node.text().strip()
        if root_var == "__new_hono__":
            base_mounts[var_name] = accum_pref
        elif root_var:
            mount_edges.append((root_var, var_name, accum_pref))

    all_calls = sg_root.find_all(kind="call_expression")
    # Pass 1: collect all app.use("/prefix", router) / app.route("/prefix", router) mounts before emitting routes.
    for call in all_calls:
        fn, args_n = call.field("function"), call.field("arguments")
        if fn is None or fn.kind() != "member_expression" or args_n is None or not _has_closing_paren(args_n):
            continue
        prop = fn.field("property")
        if prop is None or prop.text().strip() not in ("use", "route"):
            continue
        arg_nodes = non_comment_named_children(args_n)
        if len(arg_nodes) == 2 and arg_nodes[1].kind() == "identifier":
            lit, _ = _unquote_str_token(arg_nodes[0].text())
            if lit:
                obj_node = fn.field("object")
                root_var, accum_pref = _extract_hono_base_chain(obj_node)
                edge_lit = _join_http_paths(accum_pref, lit) if accum_pref else lit
                if root_var == "__new_hono__":
                    mount_edges.append(("", arg_nodes[1].text().strip(), edge_lit))
                elif root_var:
                    mount_edges.append((root_var, arg_nodes[1].text().strip(), edge_lit))
                else:
                    parent_obj = re.sub(r"\s+", "", obj_node.text()) if obj_node is not None else ""
                    mount_edges.append((parent_obj, arg_nodes[1].text().strip(), edge_lit))
    router_mounts = _compose_router_prefixes(base_mounts, mount_edges)
    known_routers = _collect_ts_declared_routers(sg_root) | set(router_mounts.keys())
    for parent_r, child_r, _ in mount_edges:
        if parent_r:
            known_routers.add(parent_r)
        if child_r:
            known_routers.add(child_r)
    inline_handler_kinds = ("arrow_function", "function_expression", "function", "generator_function")

    # Pass 2: emit HTTP route handler endpoints using the complete mount map.
    for call in all_calls:
        fn, args_n = call.field("function"), call.field("arguments")
        if fn is None or fn.kind() != "member_expression" or args_n is None or not _has_closing_paren(args_n):
            continue
        prop = fn.field("property")
        if prop is None:
            continue
        pname = prop.text().strip()
        if pname not in _TS_HTTP_VERBS_LOWER:
            continue
        if fn.find(kind="ERROR") is not None or args_n.find(kind="ERROR") is not None:
            continue
        if _has_preceding_dot_token(call):
            continue
        type_args = call.field("type_arguments")
        if type_args is not None and type_args.find(kind="ERROR") is not None:
            continue
        recv = _resolve_ts_ast_receiver(fn.field("object"))
        if recv is None:
            continue
        full_obj, leaf_obj = recv
        if (
            full_obj in clients
            or leaf_obj in clients
            or full_obj in _TS_NON_ROUTER_RECEIVERS
            or leaf_obj in _TS_NON_ROUTER_RECEIVERS
        ):
            continue
        arg_nodes = non_comment_named_children(args_n)
        if len(arg_nodes) < 2:
            continue
        last_arg = _unwrap_ts_expr_node(arg_nodes[-1])
        if last_arg is not None and last_arg.kind() in _TS_NON_HANDLER_LAST_ARG_KINDS:
            continue
        is_known_router = (
            full_obj in known_routers or leaf_obj in known_routers or _is_ts_router_receiver_name(leaf_obj)
        )
        is_inline_handler = last_arg is not None and last_arg.kind() in inline_handler_kinds
        if not is_known_router and not is_inline_handler:
            continue
        mount_pref = router_mounts.get(full_obj) or router_mounts.get(leaf_obj, "")
        raw_p = _eval_url_node(arg_nodes[0], consts, helpers, mount_pref)
        if raw_p:
            lit, _ = _unquote_str_token(arg_nodes[0].text())
            emit_node(pname, raw_p, lit or arg_nodes[0].text().strip(), call)


def _emit_go_http_endpoints(sg_root: Any, emit_node: Any) -> None:
    """Extract Go net/http HandleFunc, Gin, Echo, and Chi HTTP endpoints from a Go ``SgRoot``."""
    go_groups: dict[str, str] = {}
    for assign_kind in ("short_var_declaration", "assignment_statement", "var_spec"):
        for stmt in sg_root.find_all(kind=assign_kind):
            left = stmt.field("left") or stmt.field("name")
            right = stmt.field("right") or stmt.field("value")
            if left is None or right is None:
                continue
            lhs_ident = left.find(kind="identifier") if left.kind() != "identifier" else left
            call_n = right.find(kind="call_expression") if right.kind() != "call_expression" else right
            if lhs_ident is None or call_n is None:
                continue
            fn, args_n = call_n.field("function"), call_n.field("arguments")
            if fn is None or fn.kind() != "selector_expression" or args_n is None:
                continue
            fld, opnd = fn.field("field"), fn.field("operand")
            if fld is None or opnd is None or fld.text().strip() != "Group":
                continue
            arg_nodes = non_comment_named_children(args_n)
            if arg_nodes and (lit := _unquote_str_token(arg_nodes[0].text())[0]):
                go_groups[lhs_ident.text().strip()] = _join_http_paths(go_groups.get(opnd.text().strip(), ""), lit)

    for call in sg_root.find_all(kind="call_expression"):
        fn, args_n = call.field("function"), call.field("arguments")
        if fn is None or args_n is None or not _has_closing_paren(args_n):
            continue
        arg_nodes = non_comment_named_children(args_n)
        if not arg_nodes:
            continue
        if (fn.kind() == "identifier" and fn.text().strip() == "HandleFunc") or (
            fn.kind() == "selector_expression"
            and fn.field("field") is not None
            and fn.field("field").text().strip() == "HandleFunc"
        ):
            pat, _ = _unquote_str_token(arg_nodes[0].text())
            if pat:
                pat = pat.strip()
                m_verb = _GO_HANDLE_VERB_RE.match(pat)
                verb, route_p = (m_verb.group(1), m_verb.group(2)) if m_verb else ("GET", pat)
                emit_node(verb, normalize_http_route_path(route_p), pat, call)
            continue
        if fn.kind() != "selector_expression":
            continue
        opnd, fld = fn.field("operand"), fn.field("field")
        if opnd is None or fld is None:
            continue
        verb = fld.text().strip()
        if verb not in _GO_HTTP_VERBS:
            continue
        obj = opnd.text().strip()
        if (obj not in go_groups and obj in _GO_NON_ROUTER_RECEIVERS) or len(arg_nodes) < 2:
            continue
        raw_p, _ = _unquote_str_token(arg_nodes[0].text())
        if raw_p is None or raw_p.startswith(("http://", "https://")):
            continue
        if (not raw_p.startswith("/") and obj not in go_groups) or _unquote_str_token(arg_nodes[1].text())[
            0
        ] is not None:
            continue
        emit_node(verb, _join_http_paths(go_groups.get(obj, ""), raw_p), raw_p, call)


def _emit_rust_or_jvm_http_endpoints(
    sg_root: Any,
    suffix: str,
    consts: dict[str, str],
    struct_syms: list[CodeSymbol],
    emit_node: Any,
) -> None:
    """Extract Rust (axum/actix-web) or Java/Kotlin (Spring) HTTP endpoints from an ``SgRoot``."""
    if suffix == ".rs":
        for attr_item in sg_root.find_all(kind="attribute_item"):
            attr = next((c for c in attr_item.children() if c.kind() == "attribute"), None)
            if attr is None:
                continue
            name_node = next(
                (c for c in attr.children() if c.kind() in ("identifier", "scoped_identifier")),
                None,
            )
            tt = next((c for c in attr.children() if c.kind() == "token_tree"), None)
            if name_node is None or tt is None:
                continue
            short = name_node.text().rsplit("::", 1)[-1].strip().lower()
            if short not in _TS_HTTP_VERBS_LOWER:
                continue
            str_lit = tt.find(kind="string_literal")
            if str_lit is not None and (raw_p := _unquote_str_token(str_lit.text())[0]):
                emit_node(short, normalize_http_route_path(raw_p), raw_p, attr_item)

        for call in sg_root.find_all(kind="call_expression"):
            fn, args_n = call.field("function"), call.field("arguments")
            if fn is None or fn.kind() != "field_expression" or args_n is None or not _has_closing_paren(args_n):
                continue
            fld = fn.field("field")
            if fld is None or fld.text().strip() != "route":
                continue
            arg_nodes = non_comment_named_children(args_n)
            if len(arg_nodes) < 2 or not (raw_p := _unquote_str_token(arg_nodes[0].text())[0]):
                continue
            verbs: list[str] = []
            for sub_call in [arg_nodes[1], *arg_nodes[1].find_all(kind="call_expression")]:
                if sub_call.kind() != "call_expression" or (sfn := sub_call.field("function")) is None:
                    continue
                if sfn.kind() == "field_expression":
                    sfld = sfn.field("field")
                    v = sfld.text().strip().lower() if sfld is not None else ""
                else:
                    v = sfn.text().rsplit("::", 1)[-1].strip().lower()
                if v in _TS_HTTP_VERBS_LOWER:
                    verbs.append(v)
            for v in list(dict.fromkeys(verbs)) or ["GET"]:
                emit_node(v, normalize_http_route_path(raw_p), raw_p, call)
        return

    is_kotlin = suffix in (".kt", ".kts")
    spring_consts = _collect_spring_string_consts(sg_root, consts, is_kotlin=is_kotlin)
    cls_kinds = (
        ("class_declaration",) if is_kotlin else ("class_declaration", "record_declaration", "interface_declaration")
    )
    meth_kind = "function_declaration" if is_kotlin else "method_declaration"
    cls_prefixes: dict[str, str] = {}
    for ck in cls_kinds:
        for cls_node in sg_root.find_all(kind=ck):
            name_n = cls_node.field("name") or next(
                (c for c in cls_node.children() if c.kind() in ("type_identifier", "identifier", "simple_identifier")),
                None,
            )
            if name_n is None:
                continue
            cname = name_n.text().strip()
            for ann in _jvm_direct_annotations(cls_node):
                short, args_n = _jvm_annotation_name_and_args_node(ann, is_kotlin=is_kotlin)
                if short == "RequestMapping" and args_n is not None:
                    cls_p = _extract_spring_mapping_path_from_node(args_n, spring_consts, is_kotlin=is_kotlin)
                    if cls_p is not None:
                        cls_prefixes[cname] = cls_p

    for mnode in sg_root.find_all(kind=meth_kind):
        parent_cls = _enclosing_parent_at_line(struct_syms, mnode.range().start.line + 1)
        for ann in _jvm_direct_annotations(mnode):
            short, args_n = _jvm_annotation_name_and_args_node(ann, is_kotlin=is_kotlin)
            m_sp = _SPRING_MAPPING_VERB_RE.match(short)
            if m_sp is not None:
                sub_p = _extract_spring_mapping_path_from_node(args_n, spring_consts, is_kotlin=is_kotlin)
                if sub_p is None:
                    continue
                emit_node(
                    m_sp.group(1), _join_http_paths(cls_prefixes.get(parent_cls or "", ""), sub_p), sub_p or "/", ann
                )
            elif short == "RequestMapping" and args_n is not None:
                methods = list(dict.fromkeys(_SPRING_REQ_METHOD_RE.findall(args_n.text())))
                if not methods:
                    continue
                sub_p = _extract_spring_mapping_path_from_node(args_n, spring_consts, is_kotlin=is_kotlin)
                if sub_p is None:
                    continue
                full_p = _join_http_paths(cls_prefixes.get(parent_cls or "", ""), sub_p)
                for meth in methods:
                    emit_node(meth, full_p, sub_p or "/", ann)


def _extract_polyglot_http_endpoints(
    indexer: Any,
    p: Path,
    content: str,
    *,
    _symbols: list[CodeSymbol] | None = None,
) -> list[CodeSymbol]:
    suffix = p.suffix.lower()
    rel_posix = p.as_posix()
    ts_exts = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts")
    if suffix not in {".py", *ts_exts, ".go", ".rs", ".java", ".kt", ".kts", ".cs", ".csx"} or not content:
        return []

    is_next_route = bool(_NEXT_APP_ROUTE_RE.search(rel_posix))
    if not is_next_route:
        if (
            suffix == ".py"
            and "@" not in content
            and "Route(" not in content
            and "add_api_route" not in content
            and "add_route" not in content
        ):
            return []
        if suffix in ts_exts and not _TS_HTTP_ENDPOINT_HINT_RE.search(content):
            return []
        if suffix == ".go" and "HandleFunc" not in content and not any(f".{v}(" in content for v in _GO_HTTP_VERBS):
            return []
        if suffix == ".rs" and ".route(" not in content and "#[" not in content:
            return []
        if suffix in (".java", ".kt", ".kts") and "Mapping" not in content:
            return []
        if suffix in (".cs", ".csx") and "Http" not in content and ".Map" not in content:
            return []

    sg_root = _parse_sg_root(content, suffix)
    if sg_root is None:
        return []

    consts, helpers, clients = _collect_intra_file_url_env(content, suffix, root=sg_root)
    struct_syms = _symbols if _symbols is not None else indexer.extract_symbols(p, content)
    results: list[CodeSymbol] = []
    seen: set[tuple[str, int]] = set()

    def _emit_lines(method: str, norm_path: str, raw_sig: str, line_start: int, line_end: int) -> None:
        verb = method.upper().strip()
        if verb not in _HTTP_METHODS or not norm_path:
            return
        sym_name = f"{verb} {norm_path}"
        if (sym_name, line_start) in seen:
            return
        seen.add((sym_name, line_start))
        results.append(
            CodeSymbol(
                name=sym_name,
                kind="http_endpoint",
                file_path=str(p),
                line_start=line_start,
                line_end=max(line_start, line_end),
                signature=raw_sig.strip() or norm_path,
                parent_symbol=_enclosing_parent_at_line(struct_syms, line_start),
            )
        )

    def _emit_node(method: str, norm_path: str, raw_sig: str, ast_node: Any) -> None:
        rng = ast_node.range()
        _emit_lines(method, norm_path, raw_sig, rng.start.line + 1, rng.end.line + 1)

    m_next = _NEXT_APP_ROUTE_RE.search(rel_posix)
    if m_next:
        sub_path = m_next.group(1) or ""
        raw_segs = [
            seg
            for seg in sub_path.split("/")
            if seg and not (seg.startswith("(") and seg.endswith(")")) and not seg.startswith("@")
        ]
        next_path = normalize_http_route_path("/" + "/".join(raw_segs))
        raw_sig = f"/{'/'.join(raw_segs)}"
        for exp in sg_root.find_all(kind="export_statement"):
            for child in exp.children():
                ck = child.kind()
                if ck == "function_declaration":
                    n_node = child.field("name")
                    if n_node is not None and n_node.text().strip() in _HTTP_METHODS:
                        _emit_node(n_node.text().strip(), next_path, raw_sig, exp)
                elif ck in ("lexical_declaration", "variable_declaration"):
                    for decl in child.find_all(kind="variable_declarator"):
                        for bname in _ts_variable_binding_names(decl):
                            if bname in _HTTP_METHODS:
                                _emit_node(bname, next_path, raw_sig, exp)
                elif ck == "export_clause":
                    for spec in child.find_all(kind="export_specifier"):
                        alias_n, name_n = spec.field("alias"), spec.field("name")
                        if name_n is None and alias_n is None:
                            ids = [
                                ch
                                for ch in spec.children()
                                if ch.kind() in ("identifier", "type_identifier", "property_identifier")
                            ]
                            name_n = ids[0] if ids else None
                            alias_n = ids[-1] if len(ids) > 1 else None
                        pub_n = alias_n if alias_n is not None else name_n
                        if pub_n is not None and pub_n.text().strip() in _HTTP_METHODS:
                            _emit_node(pub_n.text().strip(), next_path, raw_sig, exp)
        return results

    if suffix == ".py":
        _emit_python_http_endpoints(sg_root, consts, _emit_node)
    elif suffix in ts_exts:
        _emit_ts_js_http_endpoints(sg_root, suffix, content, consts, helpers, clients, _emit_node)
    elif suffix == ".go":
        _emit_go_http_endpoints(sg_root, _emit_node)
    elif suffix in (".rs", ".java", ".kt", ".kts"):
        _emit_rust_or_jvm_http_endpoints(sg_root, suffix, consts, struct_syms, _emit_node)
    else:
        for ep in _extract_aspnet_core_endpoints(content, struct_syms, root=sg_root):
            if (f"{ep.method} {ep.path}", ep.line_start) in seen:
                continue
            seen.add((f"{ep.method} {ep.path}", ep.line_start))
            results.append(
                CodeSymbol(
                    name=f"{ep.method} {ep.path}",
                    kind="http_endpoint",
                    file_path=str(p),
                    line_start=ep.line_start,
                    line_end=ep.line_end,
                    signature=ep.raw_signature or ep.path,
                    parent_symbol=ep.parent_symbol,
                )
            )
    return results


def extract_http_endpoints_with_metadata(
    indexer: Any,
    p: Path,
    content: str,
    *,
    _symbols: list[CodeSymbol] | None = None,
    base_controllers: dict[str, dict[str, Any]] | None = None,
) -> list[HttpEndpointMeta]:
    """Extract normalized modern HTTP endpoints plus polyglot authorization metadata for contract parity."""
    if not content:
        return []
    suffix = p.suffix.lower()
    if suffix in (".cs", ".csx"):
        if "Http" not in content and ".Map" not in content:
            return []
        struct_syms = _symbols if _symbols is not None else indexer.extract_symbols(p, content)
        return _extract_aspnet_core_endpoints(content, struct_syms, base_controllers=base_controllers)

    struct_syms = _symbols if _symbols is not None else indexer.extract_symbols(p, content)
    syms = _extract_polyglot_http_endpoints(indexer, p, content, _symbols=struct_syms)
    out: list[HttpEndpointMeta] = []
    for sym in syms:
        if " " not in sym.name:
            continue
        verb, norm_p = sym.name.split(" ", 1)
        out.append(
            HttpEndpointMeta(
                method=verb,
                path=norm_p,
                raw_signature=sym.signature or norm_p,
                line_start=sym.line_start,
                line_end=sym.line_end,
                parent_symbol=sym.parent_symbol,
            )
        )
    if not out:
        return out
    if suffix in (".java", ".kt", ".kts"):
        return _enrich_spring_endpoint_auth(content, struct_syms, out, suffix=suffix)
    if suffix in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts"):
        return _enrich_nestjs_endpoint_auth(content, struct_syms, out, suffix=suffix)
    if suffix == ".py":
        return _enrich_fastapi_endpoint_auth(content, out)
    return out


def _extract_polyglot_http_requests(
    indexer: Any,
    p: Path,
    content: str,
    *,
    _symbols: list[CodeSymbol] | None = None,
) -> list[CodeSymbol]:
    suffix = p.suffix.lower()
    ts_exts = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts", ".vue", ".svelte"}
    if suffix not in ts_exts and suffix != ".py":
        return []
    if not content:
        return []
    if suffix == ".py" and "requests" not in content and "httpx" not in content:
        return []
    if suffix in ts_exts and not _TS_HTTP_REQUEST_HINT_RE.search(content):
        return []

    blocks = _extract_sfc_script_blocks(content) if suffix in (".vue", ".svelte") else [(content, 0)]
    struct_syms = _symbols if _symbols is not None else indexer.extract_symbols(p, content)
    results: list[CodeSymbol] = []
    seen: set[tuple[str, int]] = set()

    for block_text, line_offset in blocks:
        sg_root = _parse_sg_root(block_text, suffix)
        if sg_root is None:
            continue
        consts, helpers, clients = _collect_intra_file_url_env(block_text, suffix, root=sg_root)

        def _emit_req(
            method: str,
            norm_path: str,
            raw_sig: str,
            ast_node: Any,
            _line_offset: int = line_offset,
        ) -> None:
            verb = method.upper().strip()
            if verb not in _HTTP_METHODS or not norm_path:
                return
            rng = ast_node.range()
            line_start = _line_offset + rng.start.line + 1
            line_end = _line_offset + rng.end.line + 1
            sym_name = f"{verb} {norm_path}"
            if (sym_name, line_start) in seen:
                return
            seen.add((sym_name, line_start))
            results.append(
                CodeSymbol(
                    name=sym_name,
                    kind="http_request",
                    file_path=str(p),
                    line_start=line_start,
                    line_end=max(line_start, line_end),
                    signature=raw_sig.strip() or norm_path,
                    parent_symbol=_enclosing_parent_at_line(struct_syms, line_start),
                )
            )

        if suffix == ".py":
            client_names = {"requests": "", "httpx": "", **clients}
            for call in sg_root.find_all(kind="call"):
                fn = call.field("function")
                args_n = call.field("arguments")
                if fn is None or fn.kind() != "attribute" or args_n is None or not _has_closing_paren(args_n):
                    continue
                obj_n = fn.field("object")
                attr_n = fn.field("attribute")
                if obj_n is None or attr_n is None:
                    continue
                obj = obj_n.text().strip()
                verb_or_req = attr_n.text().strip().lower()
                if obj not in client_names or verb_or_req not in (*_TS_HTTP_VERBS_LOWER, "request"):
                    continue
                pos_args, kw_args = _extract_py_call_pos_and_kw(args_n)
                if verb_or_req == "request":
                    meth_node = kw_args.get("method") or (pos_args[0] if pos_args else None)
                    if "url" in kw_args:
                        url_node = kw_args["url"]
                    elif "method" in kw_args:
                        url_node = pos_args[0] if pos_args else None
                    else:
                        url_node = pos_args[1] if len(pos_args) >= 2 else None
                    if meth_node is None or url_node is None:
                        continue
                    v_lit, _ = _unquote_str_token(meth_node.text())
                    if not v_lit:
                        continue
                    verb = v_lit
                else:
                    verb = verb_or_req
                    url_node = kw_args.get("url") or (pos_args[0] if pos_args else None)
                    if url_node is None:
                        continue
                norm_p = _eval_url_node(url_node, consts, helpers, client_names[obj])
                if norm_p:
                    _emit_req(verb, norm_p, url_node.text(), call)
            continue

        # TS / JS / Vue / Svelte
        ts_clients = {
            "axios": "",
            "ky": "",
            "this.http": "",
            "this.httpClient": "",
            "http": "",
            "httpClient": "",
            **clients,
        }

        for new_expr in sg_root.find_all(kind="new_expression"):
            ctor = new_expr.field("constructor")
            args_n = new_expr.field("arguments")
            if ctor is None or args_n is None or not _has_closing_paren(args_n):
                continue
            ctor_txt = re.sub(r"\s+", "", ctor.text())
            if ctor_txt not in ("EventSource", "window.EventSource", "globalThis.EventSource"):
                continue
            arg_nodes = non_comment_named_children(args_n)
            if arg_nodes:
                norm_p = _eval_url_node(arg_nodes[0], consts, helpers, "")
                if norm_p:
                    _emit_req("GET", norm_p, arg_nodes[0].text(), new_expr)

        def _emit_ts_cfg_req(
            cfg_node: Any,
            default_base: str,
            call_node: Any,
            _consts: dict[str, str] = consts,
            _helpers: dict[str, tuple[str, str]] = helpers,
            _emit: Any = _emit_req,
        ) -> bool:
            cfg_obj = _unwrap_ts_expr_node(cfg_node)
            if cfg_obj is None or cfg_obj.kind() != "object":
                return False
            url_val = _extract_js_object_prop_node(cfg_obj, "url")
            if url_val is None:
                return False
            meth_val = _extract_js_object_prop_node(cfg_obj, "method")
            req_verb = (_extract_ts_http_method_from_node(meth_val) if meth_val is not None else "GET") or "GET"
            base_val = _extract_js_object_prop_node(cfg_obj, "baseURL")
            base_pref = _eval_url_node(base_val, _consts, _helpers, "") if base_val is not None else default_base
            norm_p = _eval_url_node(url_val, _consts, _helpers, base_pref)
            if norm_p:
                _emit(req_verb, norm_p, url_val.text(), call_node)
            return True

        for call in sg_root.find_all(kind="call_expression"):
            fn = call.field("function")
            args_n = call.field("arguments")
            if fn is None or args_n is None or not _has_closing_paren(args_n):
                continue
            if fn.find(kind="ERROR") is not None or args_n.find(kind="ERROR") is not None:
                continue
            if _has_preceding_dot_token(call):
                continue
            type_args = call.field("type_arguments")
            if type_args is not None and type_args.find(kind="ERROR") is not None:
                continue
            arg_nodes = non_comment_named_children(args_n)
            if not arg_nodes:
                continue

            fn_compact = re.sub(r"\s+", "", fn.text())
            if fn_compact in ("fetch", "window.fetch", "globalThis.fetch"):
                verb = "GET"
                if len(arg_nodes) >= 2:
                    meth_val = _extract_js_object_prop_node(arg_nodes[1], "method")
                    if meth_val is not None:
                        verb = _extract_ts_http_method_from_node(meth_val) or verb
                norm_p = _eval_url_node(arg_nodes[0], consts, helpers, "")
                if norm_p:
                    _emit_req(verb, norm_p, arg_nodes[0].text(), call)
                continue

            if fn_compact in ts_clients:
                _emit_ts_cfg_req(arg_nodes[0], ts_clients[fn_compact], call)
                continue

            if fn.kind() == "member_expression":
                obj_n = fn.field("object")
                prop_n = fn.field("property")
                if obj_n is None or prop_n is None:
                    continue
                verb = prop_n.text().strip()
                if verb not in _TS_HTTP_VERBS_LOWER and verb != "request":
                    continue
                obj_compact = re.sub(r"\s+", "", obj_n.text())
                if obj_compact not in ts_clients:
                    continue
                if verb == "request":
                    if not _emit_ts_cfg_req(arg_nodes[0], ts_clients[obj_compact], call) and len(arg_nodes) >= 2:
                        req_verb = _extract_ts_http_method_from_node(arg_nodes[0])
                        if req_verb and (
                            norm_p := _eval_url_node(arg_nodes[1], consts, helpers, ts_clients[obj_compact])
                        ):
                            _emit_req(req_verb, norm_p, arg_nodes[1].text(), call)
                    continue
                norm_p = _eval_url_node(arg_nodes[0], consts, helpers, ts_clients[obj_compact])
                if norm_p:
                    _emit_req(verb, norm_p, arg_nodes[0].text(), call)

    return results
