"""Static polyglot HTTP server endpoint and client request AST extractor (CMP-HTTP-TOPOLOGY-LINKER)."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

from eidos.core.index.ast_http_expr import (
    _CS_HTTP_ATTR_RE as _CS_HTTP_ATTR_RE,
)
from eidos.core.index.ast_http_expr import (
    _CS_METHOD_NAME_RE as _CS_METHOD_NAME_RE,
)
from eidos.core.index.ast_http_expr import (
    _HTTP_METHODS,
    _NEXT_APP_ROUTE_RE,
    HttpEndpointMeta,
    _collect_intra_file_url_env,
    _enclosing_parent_at_line,
    _eval_url_expr,
    _extract_balanced_call_args,
    _extract_class_preamble,
    _extract_js_object_prop_value,
    _extract_ts_http_method,
    _join_http_paths,
    _split_top_level_args,
    normalize_http_route_path,
)
from eidos.core.index.ast_http_expr import (
    _blank_comments_outside_strings as _blank_comments_outside_strings,
)
from eidos.core.index.ast_http_expr import (
    _expand_template_text as _expand_template_text,
)
from eidos.core.index.ast_http_expr import (
    _scan_triple_quoted_end as _scan_triple_quoted_end,
)
from eidos.core.index.ast_http_expr import (
    _skip_cs_verbatim_string as _skip_cs_verbatim_string,
)
from eidos.core.index.ast_http_expr import (
    _unquote_str_token as _unquote_str_token,
)
from eidos.core.index.ast_http_frameworks import (
    _CS_CLASS_DECL_RE as _CS_CLASS_DECL_RE,
)
from eidos.core.index.ast_http_frameworks import (
    _FASTAPI_AUTH_DEP_HINT_RE as _FASTAPI_AUTH_DEP_HINT_RE,
)
from eidos.core.index.ast_http_frameworks import (
    _collect_cs_attr_blocks as _collect_cs_attr_blocks,
)
from eidos.core.index.ast_http_frameworks import (
    _collect_cs_class_metadata as _collect_cs_class_metadata,
)
from eidos.core.index.ast_http_frameworks import (
    _enrich_fastapi_endpoint_auth,
    _enrich_nestjs_endpoint_auth,
    _enrich_spring_endpoint_auth,
    _extract_aspnet_core_endpoints,
)
from eidos.core.index.ast_http_frameworks import (
    _extract_cs_base_names as _extract_cs_base_names,
)
from eidos.core.index.ast_http_frameworks import (
    _extract_fastapi_auth_deps as _extract_fastapi_auth_deps,
)
from eidos.core.index.ast_http_frameworks import (
    _parse_cs_attr_block as _parse_cs_attr_block,
)
from eidos.core.index.ast_http_frameworks import (
    _parse_cs_authorize_args as _parse_cs_authorize_args,
)
from eidos.core.index.ast_http_frameworks import (
    _parse_cs_fluent_chain_auth as _parse_cs_fluent_chain_auth,
)
from eidos.core.index.ast_http_frameworks import (
    _parse_cs_template_arg as _parse_cs_template_arg,
)
from eidos.core.index.ast_http_frameworks import (
    _parse_nestjs_auth_decorators as _parse_nestjs_auth_decorators,
)
from eidos.core.index.ast_http_frameworks import (
    _parse_spring_auth_annotations as _parse_spring_auth_annotations,
)
from eidos.core.index.ast_http_frameworks import (
    _resolve_cs_inherited_class_meta as _resolve_cs_inherited_class_meta,
)
from eidos.core.index.ast_http_frameworks import (
    _scan_cs_attr_bracket as _scan_cs_attr_bracket,
)
from eidos.core.index.ast_http_frameworks import (
    collect_aspnet_core_controller_bases as collect_aspnet_core_controller_bases,
)
from eidos.core.index.ast_preprocess import (
    CodeSymbol,
    _extract_sfc_script_blocks,
    _skip_js_regex_literal,
    blank_comments_outside_strings,
)

_TS_HTTP_ENDPOINT_HINT_RE = re.compile(
    r"@(?:Controller|Get|Post|Put|Patch|Delete|Options|Head)\b|\.(?:get|post|put|patch|delete|options|head)\s*[<(]"
)
_TS_HTTP_REQUEST_HINT_RE = re.compile(r"\b(?:fetch|EventSource|axios|ky|http|httpClient)\b")
_NAMED_ARG_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=(?!=)\s*(.+)$", re.DOTALL)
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


def _blank_python_docstrings(text: str) -> str:
    """Blank standalone Python docstring string-literal expressions while preserving exact line/column offsets."""
    if not text or ('"' not in text and "'" not in text):
        return text
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return text
    lines = text.splitlines(keepends=True)
    line_offsets: list[int] = [0]
    for ln in lines:
        line_offsets.append(line_offsets[-1] + len(ln))
    spans: list[tuple[int, int]] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
            and node.end_lineno is not None
            and node.end_col_offset is not None
        ):
            s_ln = node.lineno - 1
            e_ln = node.end_lineno - 1
            if 0 <= s_ln < len(lines) and 0 <= e_ln < len(lines):
                s_col = len(lines[s_ln].encode("utf-8")[: node.col_offset].decode("utf-8", errors="ignore"))
                e_col = len(lines[e_ln].encode("utf-8")[: node.end_col_offset].decode("utf-8", errors="ignore"))
                start_idx = line_offsets[s_ln] + s_col
                end_idx = line_offsets[e_ln] + e_col
                if start_idx < end_idx:
                    spans.append((start_idx, end_idx))
    if not spans:
        return text
    spans.sort()
    chunks: list[str] = []
    last = 0
    for s_idx, e_idx in spans:
        if s_idx < last:
            continue
        chunks.append(text[last:s_idx])
        raw = text[s_idx:e_idx]
        chunks.append("".join(ch if ch in ("\n", "\r") else " " for ch in raw))
        last = e_idx
    chunks.append(text[last:])
    return "".join(chunks)


def _find_js_regex_start_on_line(text: str, slash_idx: int) -> int:
    """If ``text[slash_idx] == '/'`` is the closing slash of a JS regex literal on its line, return opening ``/`` index, else ``-1``."""
    line_start = text.rfind("\n", 0, slash_idx) + 1
    i = line_start
    in_q: str | None = None
    while i < slash_idx:
        ch = text[i]
        if in_q is not None:
            if ch == "\\" and i + 1 <= slash_idx:
                i += 2
                continue
            if ch == in_q:
                in_q = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            in_q = ch
            i += 1
            continue
        if ch == "/":
            rx_end = _skip_js_regex_literal(text, i)
            if rx_end != -1:
                close_slash = rx_end - 1
                while close_slash > i and text[close_slash].isalpha():
                    close_slash -= 1
                if close_slash == slash_idx:
                    return i
                i = rx_end
                continue
        i += 1
    if in_q is not None:
        # Fallback when line starts mid-multiline-template literal (e.g. `don't ${x.replace(/"/g, "")}`):
        # probe candidate opening '/' positions backward on the line.
        for cand in range(slash_idx - 1, line_start - 1, -1):
            if text[cand] == "/":
                rx_end = _skip_js_regex_literal(text, cand)
                if rx_end != -1:
                    close_slash = rx_end - 1
                    while close_slash > cand and text[close_slash].isalpha():
                        close_slash -= 1
                    if close_slash == slash_idx:
                        return cand
    return -1


def _skip_parens_backward(text: str, close_paren_idx: int) -> int:
    """Return index of matching ``(`` scanning backward from ``text[close_paren_idx] == ')'``, or ``-1``."""
    depth = 0
    in_q: str | None = None
    i = close_paren_idx
    while i >= 0:
        ch = text[i]
        if in_q is not None:
            if ch == in_q:
                bs = 0
                k = i - 1
                while k >= 0 and text[k] == "\\":
                    bs += 1
                    k -= 1
                if bs % 2 == 0:
                    in_q = None
            i -= 1
            continue
        if ch == "/":
            rx_start = _find_js_regex_start_on_line(text, i)
            if rx_start != -1:
                i = rx_start - 1
                continue
        if ch in ("'", '"', "`"):
            in_q = ch
            i -= 1
            continue
        if ch == ")":
            depth += 1
        elif ch == "(":
            depth -= 1
            if depth == 0:
                return i
        i -= 1
    return -1


def _skip_angles_backward(text: str, close_angle_idx: int) -> int:
    """Return index of matching ``<`` scanning backward from ``text[close_angle_idx] == '>'``, or ``-1``."""
    depth = 0
    in_q: str | None = None
    i = close_angle_idx
    while i >= 0:
        ch = text[i]
        if in_q is not None:
            if ch == in_q:
                bs = 0
                k = i - 1
                while k >= 0 and text[k] == "\\":
                    bs += 1
                    k -= 1
                if bs % 2 == 0:
                    in_q = None
            i -= 1
            continue
        if ch in ("'", '"', "`"):
            in_q = ch
            i -= 1
            continue
        if ch == ">":
            if i > 0 and text[i - 1] == "=":
                i -= 2
                continue
            depth += 1
        elif ch == "<":
            depth -= 1
            if depth == 0:
                return i
        i -= 1
    return -1


def _skip_ts_generic_args(text: str, pos: int) -> int:
    """If ``text[pos] == '<'``, advance past balanced TS generic type arguments and trailing whitespace, else return ``pos`` (or ``-1`` if unclosed)."""
    n = len(text)
    if pos >= n or text[pos] != "<":
        return pos
    g_depth = 0
    in_q: str | None = None
    esc = False
    while pos < n:
        ch = text[pos]
        if esc:
            esc = False
        elif in_q is not None:
            if ch == "\\":
                esc = True
            elif ch == in_q:
                in_q = None
        elif ch in ("'", '"', "`"):
            in_q = ch
        elif ch == "<":
            g_depth += 1
        elif ch == ">" and (pos == 0 or text[pos - 1] != "="):
            g_depth -= 1
            if g_depth == 0:
                pos += 1
                while pos < n and text[pos].isspace():
                    pos += 1
                return pos
        pos += 1
    return -1


def _resolve_ts_chain_receiver(cleaned: str, dot_pos: int) -> tuple[str, str] | None:
    """Resolve ``(full_receiver, leaf_receiver)`` before ``cleaned[dot_pos] == '.'`` (supporting multiline, generics, ``this.router``, and arbitrarily long chains)."""
    j = dot_pos - 1
    while j >= 0:
        while j >= 0 and cleaned[j] in " \t\r\n":
            j -= 1
        if j < 0:
            return None
        if cleaned[j] == ")":
            open_p = _skip_parens_backward(cleaned, j)
            if open_p < 0:
                return None
            k = open_p - 1
            while k >= 0 and cleaned[k] in " \t\r\n":
                k -= 1
            if k >= 0 and cleaned[k] == ">":
                open_a = _skip_angles_backward(cleaned, k)
                if open_a < 0:
                    return None
                k = open_a - 1
                while k >= 0 and cleaned[k] in " \t\r\n":
                    k -= 1
            if k < 0 or not (cleaned[k].isalnum() or cleaned[k] in "_$"):
                return None
            ident_end = k + 1
            while k >= 0 and (cleaned[k].isalnum() or cleaned[k] in "_$"):
                k -= 1
            callee = cleaned[k + 1 : ident_end]
            p = k
            while p >= 0 and cleaned[p] in " \t\r\n":
                p -= 1
            if p >= 0 and cleaned[p] == ".":
                next_j = p - 1
                if next_j >= j:
                    return None
                j = next_j
                continue
            return callee, callee
        if cleaned[j].isalnum() or cleaned[j] in "_$":
            segs: list[str] = []
            cur = j
            while cur >= 0:
                end_i = cur + 1
                while cur >= 0 and (cleaned[cur].isalnum() or cleaned[cur] in "_$"):
                    cur -= 1
                seg = cleaned[cur + 1 : end_i]
                if not seg:
                    break
                segs.append(seg)
                p = cur
                while p >= 0 and cleaned[p] in " \t\r\n":
                    p -= 1
                if p >= 0 and cleaned[p] == ".":
                    cur = p - 1
                    while cur >= 0 and cleaned[cur] in " \t\r\n":
                        cur -= 1
                    if cur >= 0 and (cleaned[cur].isalnum() or cleaned[cur] in "_$"):
                        continue
                break
            if not segs:
                return None
            segs.reverse()
            return ".".join(segs), segs[-1]
        return None
    return None


def _extract_polyglot_http_endpoints(
    indexer: Any,
    p: Path,
    content: str,
    *,
    _symbols: list[CodeSymbol] | None = None,
) -> list[CodeSymbol]:
    suffix = p.suffix.lower()
    rel_posix = p.as_posix()
    supported = {
        ".py",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".mts",
        ".cts",
        ".go",
        ".rs",
        ".java",
        ".kt",
        ".kts",
        ".cs",
        ".csx",
    }
    if suffix not in supported or not content:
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
        if suffix in (
            ".ts",
            ".tsx",
            ".js",
            ".jsx",
            ".mjs",
            ".cjs",
            ".mts",
            ".cts",
        ) and not _TS_HTTP_ENDPOINT_HINT_RE.search(content):
            return []
        if (
            suffix == ".go"
            and "HandleFunc" not in content
            and ".GET(" not in content
            and ".POST(" not in content
            and ".PUT(" not in content
            and ".PATCH(" not in content
            and ".DELETE(" not in content
            and ".HEAD(" not in content
            and ".OPTIONS(" not in content
            and ".Get(" not in content
            and ".Post(" not in content
            and ".Put(" not in content
            and ".Patch(" not in content
            and ".Delete(" not in content
            and ".Head(" not in content
            and ".Options(" not in content
        ):
            return []
        if suffix == ".rs" and ".route(" not in content and "#[" not in content:
            return []
        if suffix in (".java", ".kt", ".kts") and "Mapping" not in content:
            return []
        if suffix in (".cs", ".csx") and "Http" not in content and ".Map" not in content:
            return []

    cleaned = blank_comments_outside_strings(content, suffix)
    if suffix == ".py":
        cleaned = _blank_python_docstrings(cleaned)
    consts, helpers, clients = _collect_intra_file_url_env(cleaned, suffix)
    struct_syms = _symbols if _symbols is not None else indexer.extract_symbols(p, content)
    results: list[CodeSymbol] = []
    seen: set[tuple[str, int]] = set()

    def _emit(method: str, norm_path: str, raw_sig: str, offset: int, end_offset: int | None = None) -> None:
        verb = method.upper().strip()
        if verb not in _HTTP_METHODS or not norm_path:
            return
        line_start = cleaned.count("\n", 0, offset) + 1
        line_end = cleaned.count("\n", 0, end_offset) + 1 if end_offset is not None else line_start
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

    # 1. Next.js App Router: app/**/route.{ts,tsx,js,jsx,mjs}
    m_next = _NEXT_APP_ROUTE_RE.search(rel_posix)
    if m_next:
        raw_segs = [
            seg
            for seg in m_next.group(1).split("/")
            if seg and not (seg.startswith("(") and seg.endswith(")")) and not seg.startswith("@")
        ]
        next_path = normalize_http_route_path("/" + "/".join(raw_segs))
        for m_exp in re.finditer(
            r"\bexport\s+(?:async\s+)?(?:function|const|let)\s+(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\b",
            cleaned,
        ):
            _emit(m_exp.group(1), next_path, f"/{'/'.join(raw_segs)}", m_exp.start(), m_exp.end())
        return results

    # 2. Python: FastAPI / APIRouter, Flask / Blueprint, Starlette Route
    if suffix == ".py":
        router_prefixes: dict[str, str] = {}
        for m_r in re.finditer(
            r"([A-Za-z_][A-Za-z0-9_.]*)(?:\s*:\s*[^=\n]+)?\s*=\s*(?:[A-Za-z_][A-Za-z0-9_.]*\.)?(?:APIRouter|Blueprint)\s*\(",
            cleaned,
        ):
            args_txt, _ = _extract_balanced_call_args(cleaned, m_r.end() - 1)
            m_pref = re.search(r"(?:url_)?prefix\s*=\s*(\"[^\"]+\"|'[^']+')", args_txt)
            r_key = m_r.group(1)
            pref_val = m_pref.group(1).strip("\"'") if m_pref else ""
            router_prefixes[r_key] = pref_val
            if "." in r_key:
                router_prefixes.setdefault(r_key.rsplit(".", 1)[-1], pref_val)
        for m_inc in re.finditer(r"\.(?:include_router|register_blueprint)\s*\(", cleaned):
            args_txt, _ = _extract_balanced_call_args(cleaned, m_inc.end() - 1)
            args = _split_top_level_args(args_txt)
            if args:
                rname = args[0].strip()
                m_pref = re.search(r"(?:url_)?prefix\s*=\s*(\"[^\"]+\"|'[^']+')", args_txt)
                if m_pref and rname in router_prefixes:
                    inc_p = m_pref.group(1).strip("\"'").rstrip("/")
                    sub_p = router_prefixes[rname].lstrip("/")
                    router_prefixes[rname] = f"{inc_p}/{sub_p}".rstrip("/") if sub_p else inc_p

        def _resolve_py_route_path(call_args: list[str], prefix: str) -> tuple[str, str]:
            path_expr = ""
            for arg in call_args:
                m_kw = re.match(r"^path\s*=\s*(.+)$", arg.strip(), re.DOTALL)
                if m_kw:
                    path_expr = m_kw.group(1).strip()
                    break
            if not path_expr and call_args and not re.match(r"^[A-Za-z_][A-Za-z0-9_]*\s*=", call_args[0].strip()):
                path_expr = call_args[0].strip()
            if not path_expr:
                return "", ""
            lit, is_t = _unquote_str_token(path_expr)
            if lit is not None and not is_t:
                return _join_http_paths(prefix, lit), lit
            resolved = _eval_url_expr(path_expr, consts, {}, base_prefix=prefix)
            return resolved, path_expr

        def _extract_py_methods(args_text: str) -> list[str]:
            m_methods = re.search(r"methods\s*=\s*[\[\(\{]([^\]\)\}]+)[\]\)\}]", args_text)
            verbs = re.findall(r"[\"']([A-Za-z]+)[\"']", m_methods.group(1)) if m_methods else []
            return verbs or ["GET"]

        for m_dec in re.finditer(
            r"@([A-Za-z_][A-Za-z0-9_.]*)\.(get|post|put|patch|delete|options|head|route|api_route)\s*\(",
            cleaned,
        ):
            obj, verb_or_route = m_dec.group(1), m_dec.group(2).lower()
            args_txt, close_idx = _extract_balanced_call_args(cleaned, m_dec.end() - 1)
            args = _split_top_level_args(args_txt)
            if not args:
                continue
            prefix = router_prefixes.get(obj) or router_prefixes.get(obj.rsplit(".", 1)[-1], "")
            full_path, raw_p = _resolve_py_route_path(args, prefix)
            if not full_path:
                continue
            if verb_or_route in ("route", "api_route"):
                for v in _extract_py_methods(args_txt):
                    _emit(v, full_path, raw_p, m_dec.start(), close_idx)
            else:
                _emit(verb_or_route, full_path, raw_p, m_dec.start(), close_idx)

        for m_add in re.finditer(
            r"(?<![.\w])([A-Za-z_][A-Za-z0-9_.]*)\.(?:add_api_route|add_route)\s*\(",
            cleaned,
        ):
            obj = m_add.group(1)
            args_txt, close_idx = _extract_balanced_call_args(cleaned, m_add.end() - 1)
            args = _split_top_level_args(args_txt)
            if not args:
                continue
            prefix = router_prefixes.get(obj) or router_prefixes.get(obj.rsplit(".", 1)[-1], "")
            full_path, raw_p = _resolve_py_route_path(args, prefix)
            if not full_path:
                continue
            for v in _extract_py_methods(args_txt):
                _emit(v, full_path, raw_p, m_add.start(), close_idx)

        for m_st in re.finditer(r"\bRoute\s*\(", cleaned):
            args_txt, close_idx = _extract_balanced_call_args(cleaned, m_st.end() - 1)
            args = _split_top_level_args(args_txt)
            if len(args) >= 2:
                norm_p, raw_p = _resolve_py_route_path(args, "")
                if norm_p:
                    for v in _extract_py_methods(args_txt):
                        _emit(v, norm_p, raw_p, m_st.start(), close_idx)
        return results

    # 3. TS/JS: NestJS Controllers + Express / Fastify / Hono / Koa
    if suffix in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts"):

        def _resolve_nest_str_expr(raw_expr: str) -> str:
            expr = raw_expr.strip()
            if not expr:
                return ""
            lit, is_t = _unquote_str_token(expr)
            if lit is not None:
                return _expand_template_text(lit, consts) if is_t else lit
            if expr in consts:
                return consts[expr]
            if re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", expr):
                m_loc = re.search(
                    rf"\b(?:const|let|var)\s+{re.escape(expr)}\s*(?::[^=\n]+)?=\s*(`[^`]*`|\"[^\n\"]*\"|'[^\n']*')",
                    cleaned,
                )
                if m_loc:
                    loc_lit, loc_is_t = _unquote_str_token(m_loc.group(1))
                    if loc_lit is not None:
                        return _expand_template_text(loc_lit, consts) if loc_is_t else loc_lit
            return _eval_url_expr(expr, consts, helpers, "")

        ts_class_syms = [s for s in struct_syms if s.kind == "class"]
        class_prefixes: dict[str, str] = {}
        for cls_sym in ts_class_syms:
            window = _extract_class_preamble(cleaned, cls_sym, ts_class_syms, is_ts=True)
            m_ctrl = re.search(r"@Controller\s*\(", window)
            if m_ctrl is not None:
                raw_arg, _ = _extract_balanced_call_args(window, m_ctrl.end() - 1, is_js=True)
                raw_arg = raw_arg.strip()
                lit: str | None = None
                if not raw_arg:
                    lit = ""
                elif raw_arg.startswith("{"):
                    path_expr = _extract_js_object_prop_value(raw_arg, "path")
                    if path_expr:
                        if path_expr.startswith("[") and path_expr.endswith("]"):
                            arr_items = _split_top_level_args(path_expr[1:-1], is_js=True)
                            path_expr = arr_items[0].strip() if arr_items else ""
                        if path_expr:
                            lit = _resolve_nest_str_expr(path_expr)
                else:
                    if raw_arg.startswith("[") and raw_arg.endswith("]"):
                        arr_items = _split_top_level_args(raw_arg[1:-1], is_js=True)
                        raw_arg = arr_items[0].strip() if arr_items else ""
                    lit = _resolve_nest_str_expr(raw_arg)
                class_prefixes[cls_sym.name] = lit or ""

        for m_nest in re.finditer(r"@(Get|Post|Put|Patch|Delete|Options|Head)\s*\(", cleaned):
            raw_sub_inner, close_idx = _extract_balanced_call_args(cleaned, m_nest.end() - 1, is_js=True)
            if close_idx == -1:
                continue
            line_no = cleaned.count("\n", 0, m_nest.start()) + 1
            parent_cls = _enclosing_parent_at_line(struct_syms, line_no)
            if parent_cls and parent_cls in class_prefixes:
                raw_sub = raw_sub_inner.strip()
                if raw_sub.startswith("[") and raw_sub.endswith("]"):
                    arr_items = _split_top_level_args(raw_sub[1:-1], is_js=True)
                    raw_sub = arr_items[0].strip() if arr_items else ""
                sub_path = _resolve_nest_str_expr(raw_sub) if raw_sub else ""
                full_p = _join_http_paths(class_prefixes[parent_cls], sub_path)
                _emit(m_nest.group(1), full_p, sub_path or "/", m_nest.start(), close_idx)

        router_mounts: dict[str, str] = {}
        for m_hono in re.finditer(
            r"(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*new\s+Hono[^\n;]*?\.basePath\s*\(\s*(\"[^\"]+\"|'[^']+')\s*\)",
            cleaned,
        ):
            router_mounts[m_hono.group(1)] = m_hono.group(2).strip("\"'")
        for m_use in re.finditer(
            r"\b[A-Za-z_$][A-Za-z0-9_$]*\.(?:use|route)\s*\(\s*(\"[^\"]+\"|'[^']+')\s*,\s*([A-Za-z_$][A-Za-z0-9_$]*)\s*\)",
            cleaned,
        ):
            router_mounts[m_use.group(2)] = m_use.group(1).strip("\"'")

        for m_ex in re.finditer(
            r"\.(get|post|put|patch|delete|options|head)\s*(?=[<(])",
            cleaned,
        ):
            verb = m_ex.group(1)
            pos = _skip_ts_generic_args(cleaned, m_ex.end())
            if pos < 0 or pos >= len(cleaned) or cleaned[pos] != "(":
                continue
            recv = _resolve_ts_chain_receiver(cleaned, m_ex.start())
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
            args_txt, close_idx = _extract_balanced_call_args(cleaned, pos, is_js=True)
            args = _split_top_level_args(args_txt, is_js=True)
            if len(args) < 2 or args[-1].lstrip().startswith("{"):
                continue
            mount_pref = router_mounts.get(full_obj) or router_mounts.get(leaf_obj, "")
            raw_p = _eval_url_expr(args[0], consts, helpers, mount_pref)
            if raw_p:
                lit, _ = _unquote_str_token(args[0])
                _emit(verb, raw_p, lit or args[0].strip(), m_ex.start(), close_idx)
        return results

    # 4. Go: net/http HandleFunc, Gin, Echo, Chi
    if suffix == ".go":
        go_groups: dict[str, str] = {}
        for m_grp in re.finditer(
            r"\b([A-Za-z_][A-Za-z0-9_]*)\s*:?=\s*([A-Za-z_][A-Za-z0-9_]*)\.Group\s*\(\s*\"([^\"]+)\"",
            cleaned,
        ):
            parent_p = go_groups.get(m_grp.group(2), "")
            go_groups[m_grp.group(1)] = _join_http_paths(parent_p, m_grp.group(3))
        for m_hf in re.finditer(r"\b(?:[A-Za-z_][A-Za-z0-9_]*\.)?HandleFunc\s*\(\s*\"([^\"]+)\"", cleaned):
            pat = m_hf.group(1).strip()
            m_verb = re.match(r"^(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+(.+)$", pat)
            verb, route_p = (m_verb.group(1), m_verb.group(2)) if m_verb else ("GET", pat)
            _emit(verb, normalize_http_route_path(route_p), pat, m_hf.start(), m_hf.end())
        for m_ge in re.finditer(
            r"\b([A-Za-z_][A-Za-z0-9_]*)\.(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS|Get|Post|Put|Patch|Delete|Head|Options)\s*\(",
            cleaned,
        ):
            obj, verb = m_ge.group(1), m_ge.group(2)
            if obj not in go_groups and obj in _GO_NON_ROUTER_RECEIVERS:
                continue
            args_txt, close_idx = _extract_balanced_call_args(cleaned, m_ge.end() - 1)
            if close_idx == -1:
                continue
            args = _split_top_level_args(args_txt)
            if len(args) < 2:
                continue
            raw_p, _ = _unquote_str_token(args[0])
            if raw_p is None:
                continue
            if raw_p.startswith(("http://", "https://")):
                continue
            if not raw_p.startswith("/") and obj not in go_groups:
                continue
            # Reject client calls whose second argument is a string literal (e.g. contentType in http.Post)
            if _unquote_str_token(args[1])[0] is not None:
                continue
            _emit(verb, _join_http_paths(go_groups.get(obj, ""), raw_p), raw_p, m_ge.start(), close_idx)
        return results

    # 5. Rust: axum Router::route & actix-web attributes
    if suffix == ".rs":
        for m_act in re.finditer(
            r"#\[\s*(?:actix_web\s*::\s*)?(get|post|put|patch|delete|head|options)\s*\(\s*\"([^\"]+)\"",
            cleaned,
        ):
            _emit(m_act.group(1), normalize_http_route_path(m_act.group(2)), m_act.group(2), m_act.start(), m_act.end())
        for m_rt in re.finditer(r"\.route\s*\(", cleaned):
            args_txt, close_idx = _extract_balanced_call_args(cleaned, m_rt.end() - 1)
            args = _split_top_level_args(args_txt)
            if len(args) >= 2:
                raw_p, _ = _unquote_str_token(args[0])
                if raw_p:
                    verbs = re.findall(
                        r"\b(?:axum::routing::|routing::)?(get|post|put|patch|delete|head|options)\s*\(",
                        args[1],
                    )
                    for v in verbs or ["GET"]:
                        _emit(v, normalize_http_route_path(raw_p), raw_p, m_rt.start(), close_idx)
        return results

    # 6. Java / Kotlin: Spring @RequestMapping + @GetMapping/@PostMapping/...
    if suffix in (".java", ".kt", ".kts"):

        def _extract_spring_mapping_path(args_s: str) -> str:
            for arg in _split_top_level_args(args_s):
                item = arg.strip()
                if not item:
                    continue
                m_named = _NAMED_ARG_RE.match(item)
                if m_named:
                    if m_named.group(1) not in ("value", "path"):
                        continue
                    item = m_named.group(2).strip()
                if len(item) >= 2 and ((item[0] == "{" and item[-1] == "}") or (item[0] == "[" and item[-1] == "]")):
                    inner_items = _split_top_level_args(item[1:-1])
                    item = inner_items[0].strip() if inner_items else ""
                lit, is_t = _unquote_str_token(item)
                if lit is not None:
                    return _expand_template_text(lit, consts) if is_t else lit
            return ""

        java_class_syms = [s for s in struct_syms if s.kind == "class"]
        cls_prefixes: dict[str, str] = {}
        for cls_sym in java_class_syms:
            win = _extract_class_preamble(cleaned, cls_sym, java_class_syms, is_ts=False)
            m_rm = re.search(r"@RequestMapping\s*\(", win)
            if m_rm:
                rm_args, _ = _extract_balanced_call_args(win, m_rm.end() - 1)
                cls_prefixes[cls_sym.name] = _extract_spring_mapping_path(rm_args)

        for m_sp in re.finditer(r"@(Get|Post|Put|Patch|Delete)Mapping\b", cleaned):
            line_no = cleaned.count("\n", 0, m_sp.start()) + 1
            parent_cls = _enclosing_parent_at_line(struct_syms, line_no)
            m_open = re.match(r"\s*\(", cleaned[m_sp.end() :])
            if m_open:
                args_s, end_idx = _extract_balanced_call_args(cleaned, m_sp.end() + m_open.end() - 1)
                if end_idx == -1:
                    end_idx = m_sp.end()
            else:
                args_s, end_idx = "", m_sp.end()
            sub_p = _extract_spring_mapping_path(args_s)
            full_p = _join_http_paths(cls_prefixes.get(parent_cls or "", ""), sub_p)
            _emit(m_sp.group(1), full_p, sub_p or "/", m_sp.start(), end_idx)

        for m_rm in re.finditer(r"@RequestMapping\s*\(", cleaned):
            args_s, end_idx = _extract_balanced_call_args(cleaned, m_rm.end() - 1)
            if end_idx == -1:
                continue
            methods = list(
                dict.fromkeys(re.findall(r"RequestMethod\.(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)", args_s))
            )
            if not methods:
                continue
            line_no = cleaned.count("\n", 0, m_rm.start()) + 1
            parent_cls = _enclosing_parent_at_line(struct_syms, line_no)
            sub_p = _extract_spring_mapping_path(args_s)
            full_p = _join_http_paths(cls_prefixes.get(parent_cls or "", ""), sub_p)
            for meth in methods:
                _emit(meth, full_p, sub_p or "/", m_rm.start(), end_idx)
        return results

    # 7. C# ASP.NET Core: [Route] + [HttpGet]/[HttpPost] + Minimal APIs MapGet/MapPost
    for ep in _extract_aspnet_core_endpoints(cleaned, struct_syms):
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
        cleaned = blank_comments_outside_strings(content, suffix)
        struct_syms = _symbols if _symbols is not None else indexer.extract_symbols(p, content)
        return _extract_aspnet_core_endpoints(cleaned, struct_syms, base_controllers=base_controllers)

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
    cleaned = blank_comments_outside_strings(content, suffix)
    if suffix == ".py":
        cleaned = _blank_python_docstrings(cleaned)
    if suffix in (".java", ".kt", ".kts"):
        return _enrich_spring_endpoint_auth(cleaned, struct_syms, out)
    if suffix in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts"):
        return _enrich_nestjs_endpoint_auth(cleaned, struct_syms, out)
    if suffix == ".py":
        return _enrich_fastapi_endpoint_auth(cleaned, out)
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
        cleaned = blank_comments_outside_strings(
            block_text,
            suffix,
            rust_lifetimes=False,
        )
        if suffix == ".py":
            cleaned = _blank_python_docstrings(cleaned)
        consts, helpers, clients = _collect_intra_file_url_env(cleaned, suffix)

        def _emit_req(
            method: str,
            norm_path: str,
            raw_sig: str,
            offset: int,
            end_offset: int | None = None,
            _line_offset: int = line_offset,
            _cleaned: str = cleaned,
        ) -> None:
            verb = method.upper().strip()
            if verb not in _HTTP_METHODS or not norm_path:
                return
            line_start = _line_offset + _cleaned.count("\n", 0, offset) + 1
            line_end = _line_offset + _cleaned.count("\n", 0, end_offset) + 1 if end_offset is not None else line_start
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
            if not re.search(r"\b(?:requests|httpx)\b", cleaned):
                continue
            client_names = {"requests": "", "httpx": "", **clients}
            for m_py in re.finditer(
                r"\b([A-Za-z_][A-Za-z0-9_]*)\.(get|post|put|patch|delete|head|options|request)\s*\(",
                cleaned,
            ):
                obj, verb_or_req = m_py.group(1), m_py.group(2).lower()
                if obj not in client_names:
                    continue
                args_txt, close_idx = _extract_balanced_call_args(cleaned, m_py.end() - 1)
                args = _split_top_level_args(args_txt)
                if not args:
                    continue
                pos_args: list[str] = []
                kw_args: dict[str, str] = {}
                for arg in args:
                    m_kw = _NAMED_ARG_RE.match(arg.strip())
                    if m_kw:
                        kw_args[m_kw.group(1)] = m_kw.group(2).strip()
                    else:
                        pos_args.append(arg.strip())
                if verb_or_req == "request":
                    meth_arg = kw_args.get("method") or (pos_args[0] if pos_args else "")
                    if "url" in kw_args:
                        url_arg = kw_args["url"]
                    elif "method" in kw_args:
                        url_arg = pos_args[0] if pos_args else ""
                    else:
                        url_arg = pos_args[1] if len(pos_args) >= 2 else ""
                    if not meth_arg or not url_arg:
                        continue
                    v_lit, _ = _unquote_str_token(meth_arg)
                    if not v_lit:
                        continue
                    verb = v_lit
                else:
                    verb = verb_or_req
                    url_arg = kw_args.get("url") or (pos_args[0] if pos_args else "")
                    if not url_arg:
                        continue
                norm_p = _eval_url_expr(url_arg, consts, helpers, client_names[obj])
                if norm_p:
                    _emit_req(verb, norm_p, url_arg, m_py.start(), close_idx)
            continue

        # TS / JS / Vue / Svelte
        for m_f in re.finditer(r"(?<![.\w$])(?:(?:window|globalThis)\.)?fetch\s*\(", cleaned):
            args_txt, close_idx = _extract_balanced_call_args(cleaned, m_f.end() - 1, is_js=True)
            args = _split_top_level_args(args_txt, is_js=True)
            if not args:
                continue
            verb = "GET"
            if len(args) >= 2:
                raw_meth = _extract_js_object_prop_value(args[1], "method")
                if raw_meth:
                    verb = _extract_ts_http_method(raw_meth) or verb
            norm_p = _eval_url_expr(args[0], consts, helpers, "")
            if norm_p:
                _emit_req(verb, norm_p, args[0], m_f.start(), close_idx)

        for m_es in re.finditer(r"\bnew\s+(?:(?:window|globalThis)\.)?EventSource\s*\(", cleaned):
            args_txt, close_idx = _extract_balanced_call_args(cleaned, m_es.end() - 1, is_js=True)
            args = _split_top_level_args(args_txt, is_js=True)
            if args:
                norm_p = _eval_url_expr(args[0], consts, helpers, "")
                if norm_p:
                    _emit_req("GET", norm_p, args[0], m_es.start(), close_idx)

        for m_ax_cfg in re.finditer(r"(?<![.\w$])axios\s*\(\s*\{", cleaned):
            open_paren = cleaned.find("(", m_ax_cfg.start())
            args_txt, close_idx = _extract_balanced_call_args(cleaned, open_paren, is_js=True)
            raw_url = _extract_js_object_prop_value(args_txt, "url")
            if raw_url:
                raw_meth = _extract_js_object_prop_value(args_txt, "method")
                verb = "GET"
                if raw_meth:
                    verb = _extract_ts_http_method(raw_meth) or verb
                raw_base = _extract_js_object_prop_value(args_txt, "baseURL")
                base_pref = _eval_url_expr(raw_base, consts, helpers, "") if raw_base else ""
                norm_p = _eval_url_expr(raw_url, consts, helpers, base_pref)
                if norm_p:
                    _emit_req(verb, norm_p, raw_url, m_ax_cfg.start(), close_idx)

        ts_clients = {
            "axios": "",
            "ky": "",
            "this.http": "",
            "this.httpClient": "",
            "http": "",
            "httpClient": "",
            **clients,
        }
        for m_cl in re.finditer(
            r"((?:this\.)?[A-Za-z_$][A-Za-z0-9_$]*)\.(get|post|put|patch|delete|head|options)\s*(?=[<(])",
            cleaned,
        ):
            obj, verb = m_cl.group(1), m_cl.group(2)
            if obj not in ts_clients:
                continue
            pos = _skip_ts_generic_args(cleaned, m_cl.end())
            if pos < 0 or pos >= len(cleaned) or cleaned[pos] != "(":
                continue
            args_txt, close_idx = _extract_balanced_call_args(cleaned, pos, is_js=True)
            args = _split_top_level_args(args_txt, is_js=True)
            if not args:
                continue
            norm_p = _eval_url_expr(args[0], consts, helpers, ts_clients[obj])
            if norm_p:
                _emit_req(verb, norm_p, args[0], m_cl.start(), close_idx)

    return results
