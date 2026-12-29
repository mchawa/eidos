"""URL normalization, Tree-sitter AST expression evaluation, and HTTP metadata helpers (CMP-HTTP-TOPOLOGY-LINKER)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from eidos.core.index.ast.lexers import (
    _normalize_cs_empty_raw_strings as _ast_normalize_cs_empty_raw_strings,
)
from eidos.core.index.ast.preprocess import (
    CodeSymbol,
    blank_comments_outside_strings,
    is_comment_node,
    non_comment_named_children,
    parse_sg_root,
)

_HTTP_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
_NEXT_APP_ROUTE_RE = re.compile(r"(?:^|/)(?:src/)?app/(?:(.+)/)?route\.(?:ts|tsx|js|jsx|mjs)$")
_CS_HTTP_ATTR_RE = re.compile(r"^Http(Get|Post|Put|Patch|Delete|Head|Options)(?:Attribute)?$")
_TS_NON_HANDLER_LAST_ARG_KINDS = frozenset(
    {"object", "array", "true", "false", "null", "undefined", "number", "string", "template_string"}
)
_TS_KNOWN_ROUTER_NAMES = frozenset(
    {"app", "router", "routes", "server", "fastify", "hono", "koa", "express", "elysia", "api", "r"}
)
_TS_ROUTER_FACTORY_NAMES = frozenset(
    {"express", "Router", "Hono", "fastify", "Fastify", "Koa", "KoaRouter", "polka", "Elysia"}
)

_SUFFIX_TO_SG_LANG: dict[str, str] = {
    ".py": "python",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "tsx",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "tsx",
    ".vue": "typescript",
    ".svelte": "typescript",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".cs": "csharp",
    ".csx": "csharp",
}


@dataclass(frozen=True)
class HttpEndpointMeta:
    """Static HTTP endpoint metadata extracted from modern server source files."""

    method: str
    path: str
    raw_signature: str
    line_start: int
    line_end: int
    parent_symbol: str | None = None
    auth_mode: str | None = None
    auth_policies: tuple[str, ...] = ()
    auth_roles: tuple[str, ...] = ()


def _sg_lang_for_suffix(suffix: str) -> str | None:
    """Return the ast-grep-py Tree-sitter grammar name for a file suffix."""
    return _SUFFIX_TO_SG_LANG.get(suffix.lower())


def _normalize_cs_empty_raw_strings(content: str) -> str:
    """Replace empty C# 3-quote raw strings (``\"\"\"\"\"\"``) with same-length ``\"\"    `` via canonical ast/lexers.py helper."""
    return _ast_normalize_cs_empty_raw_strings(content)


_SUPPORTED_SG_LANGS: frozenset[str] = frozenset(_SUFFIX_TO_SG_LANG.values())


def _parse_sg_root(content: str, suffix_or_lang: str) -> Any | None:
    """Parse ``content`` via canonical ``parse_sg_root`` for a file suffix or grammar name, returning root ``SgNode`` or None."""
    if not content:
        return None
    lang = _SUFFIX_TO_SG_LANG.get(suffix_or_lang.lower(), suffix_or_lang)
    if lang not in _SUPPORTED_SG_LANGS:
        return None
    try:
        return parse_sg_root(content, lang).root()
    except (RuntimeError, ValueError):
        return None


def _blank_comments_outside_strings(
    content: str,
    *,
    hash_comments: bool = False,
    rust_lifetimes: bool | None = None,
    ext: str = "",
) -> str:
    """Blank line/block comments outside quoted/verbatim strings while preserving exact 1-based line offsets."""
    return blank_comments_outside_strings(
        content,
        ext=ext,
        hash_comments=hash_comments,
        rust_lifetimes=rust_lifetimes,
    )


def normalize_http_route_path(raw_path: str) -> str:
    """Normalize dynamic framework/client route segments (:id, {id}, <int:id>, [id], ${expr}) to '{*}'."""
    s = (raw_path or "").strip().strip("\"'`").strip()
    if not s:
        return ""
    if s.startswith(("http://", "https://")):
        s = re.sub(r"^https?://[^/?#]+", "", s) or "/"
    # Normalize route parameters before splitting on '?'/'#' so ASP.NET `{id?}` and Express `:id?/subpath` stay intact.
    s = re.sub(r"\$\{[^}]+\}", "{*}", s)
    s = re.sub(r"<[^>/]+>", "{*}", s)
    s = re.sub(r"\[\[\.\.\.[^\]]+\]\]|\[\.\.\.[^\]]+\]|\[[^\]]+\]", "{*}", s)
    s = re.sub(r"\{+[^}/]+\}+", "{*}", s)
    s = re.sub(r"(?<=/)[:][A-Za-z_][A-Za-z0-9_]*(?:\([^/)]*\))?\?(?=/|\?|#|$)", "{*}", s)
    s = re.split(r"[?#]", s, maxsplit=1)[0].strip()
    if not s or not s.startswith("/"):
        return ""
    segs: list[str] = []
    for raw_seg in s.split("/"):
        seg = raw_seg.strip()
        if not seg:
            continue
        if seg.startswith((":", "*")) or seg == "{*}" or "{*}" in seg:
            segs.append("{*}")
        else:
            segs.append(seg)
    return "/" + "/".join(segs) if segs else "/"


def _join_http_paths(prefix: str, subpath: str) -> str:
    p_clean = (prefix or "").strip().strip("\"'`").strip()
    s_clean = (subpath or "").strip().strip("\"'`").strip()
    if s_clean.startswith(("http://", "https://")):
        return normalize_http_route_path(s_clean)
    if p_clean.startswith(("http://", "https://")):
        p_clean = re.sub(r"^https?://[^/?#]+", "", p_clean) or "/"
    if p_clean and not p_clean.startswith("/"):
        p_clean = "/" + p_clean
    p_clean = p_clean.rstrip("/")
    if not s_clean or s_clean == "/":
        combined = p_clean if p_clean else "/"
        return normalize_http_route_path(combined)
    if not s_clean.startswith("/"):
        s_clean = "/" + s_clean
    return normalize_http_route_path(f"{p_clean}{s_clean}")


def _scan_quoted_token_end(t: str, start: int, quote: str) -> int:
    """Return index immediately past a single complete quoted token starting at ``start``, or ``-1``."""
    n = len(t)
    if quote == "`":
        i = start + 1
        while i < n:
            ch = t[i]
            if ch == "\\":
                i += 2
                continue
            if ch == "$" and i + 1 < n and t[i + 1] == "{":
                depth = 1
                j = i + 2
                in_q: str | None = None
                while j < n and depth > 0:
                    c = t[j]
                    if in_q is not None:
                        if c == "\\":
                            j += 2
                            continue
                        if c == in_q:
                            in_q = None
                    elif c in ("'", '"'):
                        in_q = c
                    elif c == "`":
                        sub_end = _scan_quoted_token_end(t, j, "`")
                        if sub_end == -1:
                            return -1
                        j = sub_end
                        continue
                    elif c == "{":
                        depth += 1
                    elif c == "}":
                        depth -= 1
                    j += 1
                if depth != 0:
                    return -1
                i = j
                continue
            if ch == "`":
                return i + 1
            i += 1
        return -1
    i = start + 1
    while i < n:
        ch = t[i]
        if ch == "\\":
            i += 2
            continue
        if ch == quote:
            return i + 1
        i += 1
    return -1


def _scan_triple_token_end(t: str, start: int, q3: str) -> int:
    """Return index past a Python/Java triple-quoted string token starting at ``start``, or ``-1``."""
    n = len(t)
    i = start + 3
    while i < n:
        if t[i] == "\\":
            i += 2
            continue
        if t.startswith(q3, i):
            return i + 3
        i += 1
    return -1


def _skip_cs_verbatim_string(text: str, pos: int) -> int:
    """If ``text[pos:]`` starts a C# verbatim (`@"..."`) or raw (`\"\"\"...\"\"\"`) string literal, return index past end, else ``-1``."""
    n = len(text)
    if pos < 0 or pos >= n:
        return -1
    if text.startswith(('$@"', '@$"', '@"'), pos):
        i = pos + (3 if text.startswith(('$@"', '@$"'), pos) else 2)
        while i < n:
            if text[i] == '"':
                if i + 1 < n and text[i + 1] == '"':
                    i += 2
                    continue
                return i + 1
            i += 1
        return -1
    j = pos
    while j < n and text[j] == "$":
        j += 1
    q_start = j
    while j < n and text[j] == '"':
        j += 1
    q_len = j - q_start
    if q_len >= 3:
        delim = '"' * q_len
        end = text.find(delim, j)
        while end != -1:
            run_end = end + q_len
            while run_end < n and text[run_end] == '"':
                run_end += 1
            if run_end - end == q_len:
                return run_end
            end = text.find(delim, run_end)
        if q_start == 0 and q_len == 6:
            return j
        return -1
    return -1


def _unquote_str_token(tok: str) -> tuple[str | None, bool]:
    """Return ``(inner_text, is_template_or_fstring)`` if ``tok`` is a single complete string literal, else ``(None, False)``."""
    t = tok.strip()
    if not t:
        return None, False
    if t.startswith(('$@"', '@$"', '@"')) and t.endswith('"') and _skip_cs_verbatim_string(t, 0) == len(t):
        pref_len = 3 if t.startswith(('$@"', '@$"')) else 2
        if len(t) >= pref_len + 1:
            return t[pref_len:-1].replace('""', '"'), (pref_len == 3)
    nt = len(t)
    # Python raw/f-string prefix combinations (r"...", rf"...", fr"...", f"...", F"...")
    if nt >= 2 and t[0] in ("r", "R") and t[1] in ("'", '"'):
        if t[1:4] in ('"""', "'''"):
            if _scan_triple_token_end(t, 1, t[1:4]) == nt:
                inner = t[4:-3]
                return (inner.strip("\r\n").strip() if ("\n" in inner or "\r" in inner) else inner), False
            return None, False
        if _scan_quoted_token_end(t, 1, t[1]) == nt:
            return t[2:-1], False
    if nt >= 8 and t[:2].lower() in ("rf", "fr") and t[2:5] in ('"""', "'''"):
        q3 = t[2:5]
        if _scan_triple_token_end(t, 2, q3) == nt:
            inner = t[5:-3]
            if "\n" in inner or "\r" in inner:
                inner = inner.strip("\r\n").strip()
            return inner, True
        return None, False
    if t[:4] in ('f"""', 'F"""', "f'''", "F'''"):
        q3 = t[1:4]
        if _scan_triple_token_end(t, 1, q3) == nt:
            inner = t[4:-3]
            if "\n" in inner or "\r" in inner:
                inner = inner.strip("\r\n").strip()
            return inner, True
        return None, False
    if t.startswith("'''"):
        if _scan_triple_token_end(t, 0, "'''") == nt:
            inner = t[3:-3]
            if "\n" in inner or "\r" in inner:
                inner = inner.strip("\r\n").strip()
            return inner, False
        return None, False
    j = 0
    while j < nt and t[j] == "$":
        j += 1
    q_start = j
    while j < nt and t[j] == '"':
        j += 1
    q_len = j - q_start
    if q_len >= 3:
        if q_start == 0 and q_len == 6 and nt == 6:
            return "", False
        if q_start == 0 and q_len == 3:
            if (
                nt >= 6
                and t.endswith('"""')
                and (_scan_triple_token_end(t, 0, '"""') == nt or _skip_cs_verbatim_string(t, 0) == nt)
            ):
                inner = t[3:-3]
                if "\n" in inner or "\r" in inner:
                    inner = inner.strip("\r\n").strip()
                return inner, False
            return None, False
        if nt >= j + q_len and t.endswith('"' * q_len) and _skip_cs_verbatim_string(t, 0) == nt:
            inner = t[j : nt - q_len]
            if "\n" in inner or "\r" in inner:
                inner = inner.strip("\r\n").strip()
            return inner, (q_start > 0)
        return None, False
    is_tmpl = False
    if t.startswith(("f'", 'f"', "F'", 'F"', "$'", '$"')):
        is_tmpl = True
        t = t[1:]
    elif t.startswith(("rf'", 'rf"', "fr'", 'fr"', "RF'", 'RF"', "FR'", 'FR"')):
        is_tmpl = True
        t = t[2:]
    elif t.startswith("`") and len(t) >= 2:
        if _scan_quoted_token_end(t, 0, "`") == len(t):
            return t[1:-1], True
        return None, False
    if len(t) >= 2 and t[0] in ("'", '"') and _scan_quoted_token_end(t, 0, t[0]) == len(t):
        return t[1:-1], is_tmpl
    return None, False


def _unwrap_ts_expr_node(node: Any) -> Any:
    """Unwrap JS/TS parentheses, ``as``, ``satisfies``, type assertions, and non-null assertions."""
    cur = node
    while cur is not None:
        k = cur.kind()
        if k == "parenthesized_expression":
            named = non_comment_named_children(cur)
            if len(named) == 1:
                cur = named[0]
                continue
        elif k in ("as_expression", "satisfies_expression", "non_null_expression"):
            named = non_comment_named_children(cur)
            if named:
                cur = named[0]
                continue
        elif k == "type_assertion":
            named = non_comment_named_children(cur)
            if len(named) >= 2:
                cur = named[-1]
                continue
        break
    return cur


def _extract_ts_http_method_from_node(expr_node: Any) -> str:
    """Extract an HTTP verb from a JS/TS AST expression node (unwrapping parens, ``as``, and ``satisfies``)."""
    node = _unwrap_ts_expr_node(expr_node)
    if node is None:
        return ""
    k = node.kind()
    if k == "template_string":
        if any(c.kind() == "template_substitution" for c in node.children()):
            return ""
        lit, _ = _unquote_str_token(node.text())
    elif k == "string":
        lit, _ = _unquote_str_token(node.text())
    else:
        return ""
    if lit:
        verb = lit.strip().upper()
        if verb in _HTTP_METHODS:
            return verb
    return ""


def _extract_ts_http_method(raw_meth: str) -> str:
    """Extract an HTTP verb from a JS/TS ``method`` value string via ``SgRoot``."""
    t = (raw_meth or "").strip()
    if not t:
        return ""
    root = _parse_sg_root(f"({t});", "typescript")
    if root is None or root.find(kind="ERROR") is not None:
        return ""
    stmts = non_comment_named_children(root)
    if len(stmts) != 1 or stmts[0].kind() != "expression_statement":
        return ""
    exprs = non_comment_named_children(stmts[0])
    if len(exprs) != 1:
        return ""
    return _extract_ts_http_method_from_node(exprs[0])


def _expand_template_text(text: str, consts: dict[str, str]) -> str:
    """Substitute known ``${CONST}`` / ``{CONST}`` identifiers and normalize remaining interpolations to ``{*}``."""

    def _sub_py(m: re.Match[str]) -> str:
        inner = m.group(1).strip().split("!", 1)[0].split(":", 1)[0].strip()
        if inner == "*":
            return "{*}"
        return consts.get(inner, "{*}")

    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] == "$" and i + 1 < n and text[i + 1] == "{":
            j = i + 2
            depth = 1
            in_q: str | None = None
            while j < n and depth > 0:
                ch = text[j]
                if in_q is not None:
                    if ch == "\\":
                        j += 2
                        continue
                    if ch == in_q:
                        in_q = None
                elif ch in ("'", '"'):
                    in_q = ch
                elif ch == "`":
                    end_t = _scan_quoted_token_end(text, j, "`")
                    if end_t != -1:
                        j = end_t
                        continue
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            if depth == 0:
                inner = text[i + 2 : j].strip()
                out.append(consts.get(inner, "{*}"))
                i = j + 1
                continue
        out.append(text[i])
        i += 1
    res = "".join(out)
    return re.sub(r"\{+([^{}/]+)\}+", _sub_py, res)


_MAX_PLUS_OPERAND_NODES = 16_384


def _split_ast_plus_pair(node: Any) -> tuple[Any, Any] | None:
    """If ``node`` is a binary ``+`` expression, return its ``(left, right)`` operand AST nodes, else ``None``."""
    cur = _unwrap_ts_expr_node(node)
    if cur is None or cur.kind() not in ("binary_expression", "binary_operator", "additive_expression"):
        return None
    op = cur.field("operator")
    left = cur.field("left")
    right = cur.field("right")
    if op is None or left is None or right is None:
        kids = [c for c in cur.children() if not is_comment_node(c)]
        if len(kids) == 3 and kids[1].text().strip() == "+" and kids[0].is_named() and kids[2].is_named():
            left, op, right = kids[0], kids[1], kids[2]
    if op is None or op.text().strip() != "+" or left is None or right is None:
        return None
    return left, right


def _flatten_ast_plus_operands(node: Any) -> list[Any] | None:
    """If ``node`` is a binary ``+`` expression, return its left-to-right operand AST nodes, else ``None``."""
    root_pair = _split_ast_plus_pair(node)
    if root_pair is None:
        return None
    left, right = root_pair
    operands: list[Any] = []
    stack: list[Any] = [right, left]
    visited = 1
    while stack:
        visited += 1
        if visited > _MAX_PLUS_OPERAND_NODES:
            return None
        item = stack.pop()
        pair = _split_ast_plus_pair(item)
        if pair is None:
            operands.append(item)
        else:
            stack.append(pair[1])
            stack.append(pair[0])
    return operands


def _eval_unquoted_url_literal(lit: str, is_t: bool, consts: dict[str, str], base_prefix: str) -> str:
    """Expand and normalize a single unquoted URL string/template literal against ``consts`` and ``base_prefix``."""
    expanded = _expand_template_text(lit, consts) if is_t else lit
    if not expanded:
        return normalize_http_route_path(base_prefix) if base_prefix else ""
    if base_prefix and not expanded.startswith(("http://", "https://")):
        return _join_http_paths(base_prefix, expanded)
    if is_t and expanded.startswith("{*}/"):
        tail = expanded[3:]
        tail_no_q = re.split(r"[?#]", tail, maxsplit=1)[0]
        if any(seg and seg != "{*}" for seg in tail_no_q.split("/")):
            return normalize_http_route_path(tail)
        return ""
    if not expanded.startswith(("/", "http://", "https://")):
        return ""
    if expanded.strip("/") == "{*}" and "/" not in lit.replace("${", "").replace("{", ""):
        return ""
    return normalize_http_route_path(expanded)


def _finalize_evaluated_url(resolved: str, base_prefix: str) -> str:
    """Normalize an evaluated URL string, stripping an unresolved leading ``{*}/`` origin when static path segments follow."""
    if base_prefix:
        return _join_http_paths(base_prefix, resolved)
    if resolved.startswith("{*}/"):
        tail = resolved[3:]
        tail_no_q = re.split(r"[?#]", tail, maxsplit=1)[0]
        if any(seg and seg != "{*}" for seg in tail_no_q.split("/")):
            return normalize_http_route_path(tail)
        return ""
    return normalize_http_route_path(resolved)


def _eval_url_node(
    node: Any,
    consts: dict[str, str],
    helpers: dict[str, tuple[str, str]],
    base_prefix: str = "",
) -> str:
    """Evaluate a Tree-sitter expression AST node representing a URL/route into a normalized path."""
    cur = _unwrap_ts_expr_node(node)
    if cur is None:
        return ""
    k = cur.kind()
    raw = cur.text().strip()

    # 1. Helper call: helperName(arg0, ...)
    if k in ("call_expression", "call"):
        fn_node = cur.field("function")
        args_node = cur.field("arguments")
        if (
            fn_node is not None
            and fn_node.kind() == "identifier"
            and fn_node.text() in helpers
            and args_node is not None
        ):
            param_name, tmpl = helpers[fn_node.text()]
            arg_nodes = non_comment_named_children(args_node)
            if not arg_nodes:
                return ""
            first_node = arg_nodes[0]
            arg_val = _eval_url_node(first_node, consts, {}, "")
            if not arg_val:
                arg_lit, arg_is_t = _unquote_str_token(first_node.text())
                if arg_lit is not None:
                    arg_val = _expand_template_text(arg_lit, consts) if arg_is_t else arg_lit
                else:
                    arg_val = "{*}"
            local_consts = {**consts, param_name: arg_val}
            resolved = _expand_template_text(tmpl, local_consts)
            return _finalize_evaluated_url(resolved, base_prefix)

    # 2. Binary '+' concatenation
    plus_parts = _flatten_ast_plus_operands(cur)
    if plus_parts is not None and len(plus_parts) >= 2:
        acc: list[str] = []
        has_static = False
        for raw_part_node in plus_parts:
            part_node = _unwrap_ts_expr_node(raw_part_node) or raw_part_node
            p_raw = part_node.text().strip()
            lit, is_t = _unquote_str_token(p_raw)
            if lit is not None:
                expanded = _expand_template_text(lit, consts) if is_t else lit
                if "/" in expanded:
                    has_static = True
                acc.append(expanded)
            elif p_raw in consts:
                has_static = True
                acc.append(consts[p_raw])
            else:
                acc.append("{*}")
        if has_static:
            joined = "".join(acc)
            return _finalize_evaluated_url(joined, base_prefix)
        return ""

    # 3. Single literal or template/f-string
    lit, is_t = _unquote_str_token(raw)
    if lit is not None:
        return _eval_unquoted_url_literal(lit, is_t, consts, base_prefix)

    # 4. Constant identifier lookup
    if raw in consts:
        cval = consts[raw]
        return _join_http_paths(base_prefix, cval) if base_prefix else normalize_http_route_path(cval)
    return ""


def _eval_url_expr(
    expr: str,
    consts: dict[str, str],
    helpers: dict[str, tuple[str, str]],
    base_prefix: str = "",
) -> str:
    """Deterministically evaluate a URL expression string using ``SgRoot`` AST parsing."""
    raw = (expr or "").strip()
    if not raw:
        return ""
    lit, is_t = _unquote_str_token(raw)
    if lit is not None:
        return _eval_unquoted_url_literal(lit, is_t, consts, base_prefix)
    if raw in consts:
        cval = consts[raw]
        return _join_http_paths(base_prefix, cval) if base_prefix else normalize_http_route_path(cval)

    for lang, wrapped in (("typescript", f"({raw});"), ("python", f"({raw})\n")):
        root = _parse_sg_root(wrapped, lang)
        if root is None or root.find(kind="ERROR") is not None:
            continue
        stmts = non_comment_named_children(root)
        if len(stmts) != 1 or stmts[0].kind() != "expression_statement":
            continue
        exprs = non_comment_named_children(stmts[0])
        if len(exprs) == 1:
            return _eval_url_node(exprs[0], consts, helpers, base_prefix)
    return ""


def _extract_js_object_prop_node(obj_node: Any, prop_name: str) -> Any | None:
    """Return the value ``SgNode`` of a direct top-level property ``prop_name`` on a JS/TS ``object`` node."""
    cur = _unwrap_ts_expr_node(obj_node)
    if cur is None or cur.kind() != "object":
        return None
    for child in cur.children():
        ck = child.kind()
        if ck == "shorthand_property_identifier":
            if child.text().strip() == prop_name:
                return child
            continue
        if ck != "pair":
            continue
        key_node = child.field("key")
        val_node = child.field("value")
        if key_node is None or val_node is None:
            continue
        raw_key = key_node.text().strip()
        if key_node.kind() == "string":
            unq, _ = _unquote_str_token(raw_key)
            key_text = unq if unq is not None else raw_key
        else:
            key_text = raw_key
        if key_text == prop_name:
            return val_node
    return None


def _extract_js_object_prop_value(body_txt: str, prop_name: str) -> str:
    """Extract a top-level JS/TS object property expression via ``SgRoot``."""
    stripped = (body_txt or "").strip()
    if not stripped:
        return ""
    wrapped = f"({stripped});" if stripped.startswith("{") else f"({{{stripped}}});"
    root = _parse_sg_root(wrapped, "typescript")
    if root is None:
        return ""
    obj_node = root.find(kind="object")
    if obj_node is None:
        return ""
    val_node = _extract_js_object_prop_node(obj_node, prop_name)
    return val_node.text().strip() if val_node is not None else ""


def _resolve_ts_factory_chain(
    expr_node: Any,
    clients: dict[str, str],
    consts: dict[str, str],
    helpers: dict[str, tuple[str, str]],
) -> tuple[bool, str]:
    """If ``expr_node`` is an ``axios.create`` / ``ky.create`` / ``*.extend`` chain, return ``(True, base_url)``."""
    cur = _unwrap_ts_expr_node(expr_node)
    chain: list[tuple[Any, str, Any]] = []
    while cur is not None and cur.kind() == "call_expression":
        fn = cur.field("function")
        args = cur.field("arguments")
        if fn is None or fn.kind() != "member_expression" or args is None:
            break
        prop = fn.field("property")
        obj = fn.field("object")
        if prop is None or obj is None:
            break
        meth = prop.text().strip()
        if meth not in ("create", "extend"):
            break
        chain.append((obj, meth, args))
        if obj.kind() == "call_expression":
            cur = obj
            continue
        break
    if not chain:
        return False, ""
    chain.reverse()
    root_obj_node, root_meth, _ = chain[0]
    root_obj = re.sub(r"\s+", "", root_obj_node.text())
    if root_obj == "axios" and root_meth == "create":
        key, base_val = "baseURL", ""
    elif root_obj == "ky" and root_meth in ("create", "extend"):
        key, base_val = "prefixUrl", ""
    elif root_obj in clients and root_meth == "extend":
        key, base_val = "prefixUrl", clients[root_obj]
    else:
        return False, ""

    for idx, (_, meth, args_node) in enumerate(chain):
        if idx > 0 and meth != "extend":
            return False, ""
        arg_nodes = non_comment_named_children(args_node)
        if arg_nodes:
            first_arg = _unwrap_ts_expr_node(arg_nodes[0])
            if first_arg is not None and first_arg.kind() == "object":
                val_node = _extract_js_object_prop_node(first_arg, key)
                if val_node is None:
                    alt_key = "baseURL" if key == "prefixUrl" else "prefixUrl"
                    val_node = _extract_js_object_prop_node(first_arg, alt_key)
                if val_node is not None:
                    base_val = _eval_url_node(val_node, consts, helpers, "")
    return True, base_val


def _collect_intra_file_url_env(
    content: str,
    suffix: str,
    *,
    root: Any | None = None,
) -> tuple[dict[str, str], dict[str, tuple[str, str]], dict[str, str]]:
    """Collect intra-file string URL constants, 1-arg prefix helpers, and HTTP client instances via ``SgRoot``."""
    consts: dict[str, str] = {}
    helpers: dict[str, tuple[str, str]] = {}
    clients: dict[str, str] = {}

    sg_root = root if root is not None else _parse_sg_root(content, suffix)
    if sg_root is None:
        return consts, helpers, clients

    low_suffix = suffix.lower()
    raw_assigns: list[tuple[str, str]] = []

    if low_suffix == ".py":
        for assign in sg_root.find_all(kind="assignment"):
            left = assign.field("left")
            right = assign.field("right")
            if left is not None and right is not None and left.kind() == "identifier" and right.kind() == "string":
                raw_assigns.append((left.text().strip(), right.text().strip()))
    elif low_suffix in (".cs", ".csx", ".java"):
        for decl in sg_root.find_all(kind="variable_declarator"):
            named = non_comment_named_children(decl)
            name_node = decl.field("name") or (named[0] if named and named[0].kind() == "identifier" else None)
            val_node = decl.field("value") or (named[-1] if len(named) >= 2 else None)
            if name_node is not None and val_node is not None and name_node.range() != val_node.range():
                raw_assigns.append((name_node.text().strip(), val_node.text().strip()))
    elif low_suffix in (".kt", ".kts"):
        for prop in sg_root.find_all(kind="property_declaration"):
            vd = prop.find(kind="variable_declaration")
            if vd is None:
                continue
            ident = vd.find(kind="simple_identifier")
            str_lit = next((c for c in prop.children() if c.kind() == "string_literal"), None)
            if ident is not None and str_lit is not None:
                raw_assigns.append((ident.text().strip(), str_lit.text().strip()))
    elif low_suffix in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts", ".vue", ".svelte"):
        for decl in sg_root.find_all(kind="variable_declarator"):
            name_node = decl.field("name")
            val_node = decl.field("value")
            if (
                name_node is not None
                and val_node is not None
                and name_node.kind() == "identifier"
                and val_node.kind() in ("string", "template_string")
            ):
                raw_assigns.append((name_node.text().strip(), val_node.text().strip()))
        fld_kind = "field_definition" if low_suffix in (".js", ".mjs", ".cjs") else "public_field_definition"
        for fld in sg_root.find_all(kind=fld_kind):
            name_node = fld.field("name") or fld.field("property")
            val_node = fld.field("value")
            if name_node is not None and val_node is not None and val_node.kind() in ("string", "template_string"):
                raw_assigns.append((name_node.text().strip(), val_node.text().strip()))

    for _ in range(2):
        for name, rhs in raw_assigns:
            lit, is_t = _unquote_str_token(rhs)
            if lit is not None:
                val = _expand_template_text(lit, consts) if is_t else lit
                if val.startswith(("/", "http://", "https://")):
                    consts[name] = val.rstrip("/") if len(val) > 1 else val

    if low_suffix == ".py":
        for fn in sg_root.find_all(kind="function_definition"):
            fn_name = fn.field("name")
            params = fn.field("parameters")
            body = fn.field("body")
            if fn_name is None or params is None or body is None:
                continue
            param_nodes = non_comment_named_children(params)
            if len(param_nodes) != 1:
                continue
            p0 = param_nodes[0]
            if p0.kind() == "identifier":
                param_name = p0.text().strip()
            elif p0.kind() in ("typed_parameter", "default_parameter", "typed_default_parameter"):
                ident = p0.find(kind="identifier")
                param_name = ident.text().strip() if ident is not None else ""
            else:
                param_name = ""
            if not param_name:
                continue
            body_stmts = non_comment_named_children(body)
            if len(body_stmts) == 1 and body_stmts[0].kind() == "return_statement":
                ret_vals = non_comment_named_children(body_stmts[0])
                if len(ret_vals) == 1 and ret_vals[0].kind() == "string":
                    lit, _ = _unquote_str_token(ret_vals[0].text())
                    if lit:
                        helpers[fn_name.text().strip()] = (param_name, lit)

        py_client_ctors: set[str] = {"httpx.Client", "httpx.AsyncClient", "requests.Session"}
        py_mod_ctors = {"httpx": ("Client", "AsyncClient"), "requests": ("Session",)}
        for imp_from in sg_root.find_all(kind="import_from_statement"):
            mod_n = imp_from.field("module_name")
            allowed = py_mod_ctors.get(mod_n.text().strip() if mod_n is not None else "", ())
            if not allowed:
                continue
            past_imp = False
            for ch in imp_from.children():
                if ch.kind() == "import":
                    past_imp = True
                elif past_imp and ch.kind() == "dotted_name" and ch.text().strip() in allowed:
                    py_client_ctors.add(ch.text().strip())
                elif past_imp and ch.kind() == "aliased_import":
                    nm_n, al_n = ch.field("name"), ch.field("alias")
                    if nm_n is not None and nm_n.text().strip() in allowed:
                        py_client_ctors.add((al_n or nm_n).text().strip())
        for imp_stmt in sg_root.find_all(kind="import_statement"):
            for ch in imp_stmt.children():
                if ch.kind() == "aliased_import" and (nm_n := ch.field("name")) and (al_n := ch.field("alias")):
                    ctors = py_mod_ctors.get(nm_n.text().strip(), ())
                    if ctors:
                        alias_txt = al_n.text().strip()
                        clients.setdefault(alias_txt, "")
                        py_client_ctors.update(f"{alias_txt}.{c}" for c in ctors)

        def _extract_py_client_base(call_node: Any) -> str | None:
            fn = call_node.field("function")
            args = call_node.field("arguments")
            if fn is None or args is None:
                return None
            fn_txt = re.sub(r"\s+", "", fn.text())
            if fn_txt not in py_client_ctors:
                return None
            for arg in args.children():
                if arg.kind() == "keyword_argument":
                    k_n = arg.field("name")
                    v_n = arg.field("value")
                    if k_n is not None and v_n is not None and k_n.text().strip() == "base_url":
                        return _eval_url_node(v_n, consts, helpers, "")
            return ""

        for assign in sg_root.find_all(kind="assignment"):
            left = assign.field("left")
            right = assign.field("right")
            if left is not None and right is not None and left.kind() == "identifier" and right.kind() == "call":
                base_v = _extract_py_client_base(right)
                if base_v is not None:
                    clients[left.text().strip()] = base_v
        for as_pat in sg_root.find_all(kind="as_pattern"):
            named = non_comment_named_children(as_pat)
            if len(named) >= 2 and named[0].kind() == "call":
                base_v = _extract_py_client_base(named[0])
                if base_v is not None:
                    target_ident = named[1].find(kind="identifier") if named[1].kind() != "identifier" else named[1]
                    if target_ident is not None:
                        clients[target_ident.text().strip()] = base_v
    elif low_suffix in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts", ".vue", ".svelte"):

        def _single_param_name(params_node: Any) -> str:
            if params_node is None:
                return ""
            if params_node.kind() == "identifier":
                return params_node.text().strip()
            p_list = non_comment_named_children(params_node)
            if len(p_list) != 1:
                return ""
            p0 = p_list[0]
            if p0.kind() == "identifier":
                return p0.text().strip()
            pat = p0.field("pattern")
            if pat is not None and pat.kind() == "identifier":
                return pat.text().strip()
            ident = p0.find(kind="identifier")
            return ident.text().strip() if ident is not None else ""

        def _extract_tmpl_body(body_node: Any) -> str | None:
            if body_node is None:
                return None
            if body_node.kind() == "template_string":
                lit, _ = _unquote_str_token(body_node.text())
                return lit
            if body_node.kind() == "statement_block":
                stmts = non_comment_named_children(body_node)
                if len(stmts) == 1 and stmts[0].kind() == "return_statement":
                    ret_vals = non_comment_named_children(stmts[0])
                    if len(ret_vals) == 1 and ret_vals[0].kind() == "template_string":
                        lit, _ = _unquote_str_token(ret_vals[0].text())
                        return lit
            return None

        for decl in sg_root.find_all(kind="variable_declarator"):
            name_node = decl.field("name")
            val_node = decl.field("value")
            if name_node is None or val_node is None or name_node.kind() != "identifier":
                continue
            if val_node.kind() == "arrow_function":
                p_node = val_node.field("parameters") or val_node.field("parameter")
                pname = _single_param_name(p_node)
                tmpl = _extract_tmpl_body(val_node.field("body"))
                if pname and tmpl:
                    helpers[name_node.text().strip()] = (pname, tmpl)

        for fn in sg_root.find_all(kind="function_declaration"):
            name_node = fn.field("name")
            pname = _single_param_name(fn.field("parameters"))
            tmpl = _extract_tmpl_body(fn.field("body"))
            if name_node is not None and pname and tmpl:
                helpers[name_node.text().strip()] = (pname, tmpl)

        # Collect axios.create / ky.create / ky.extend / <client>.extend assignments in source order
        cand_bindings: list[tuple[int, str, bool, Any]] = []
        for decl in sg_root.find_all(kind="variable_declarator"):
            n_node = decl.field("name")
            v_node = decl.field("value")
            if n_node is not None and v_node is not None and n_node.kind() == "identifier":
                cand_bindings.append((decl.range().start.index, n_node.text().strip(), False, v_node))
        fld_kind = "field_definition" if low_suffix in (".js", ".mjs", ".cjs") else "public_field_definition"
        for fld in sg_root.find_all(kind=fld_kind):
            n_node = fld.field("name") or fld.field("property")
            v_node = fld.field("value")
            if n_node is not None and v_node is not None:
                cand_bindings.append((fld.range().start.index, n_node.text().strip(), True, v_node))
        for assign in sg_root.find_all(kind="assignment_expression"):
            l_node = assign.field("left")
            r_node = assign.field("right")
            if l_node is None or r_node is None:
                continue
            if l_node.kind() == "identifier":
                cand_bindings.append((assign.range().start.index, l_node.text().strip(), False, r_node))
            elif l_node.kind() == "member_expression":
                obj_n = l_node.field("object")
                prop_n = l_node.field("property")
                if obj_n is not None and prop_n is not None and obj_n.text().strip() == "this":
                    cand_bindings.append((assign.range().start.index, prop_n.text().strip(), True, r_node))
        cand_bindings.sort(key=lambda item: item[0])
        for _, cvar, is_class_member, v_node in cand_bindings:
            ok, base_val = _resolve_ts_factory_chain(v_node, clients, consts, helpers)
            if ok:
                clients[cvar] = base_val
                if is_class_member:
                    clients[f"this.{cvar}"] = base_val

    return consts, helpers, clients


def _extract_balanced_token_snippets(text: str, head_re: re.Pattern[str]) -> list[str]:
    """Extract balanced ``Name(...)`` or bare ``@Name`` code spans embedded inside prose/table cells."""
    spans: list[str] = []
    n = len(text)
    for m in head_re.finditer(text):
        start, pos = m.start(), m.end()
        ws_pos = pos
        while ws_pos < n and text[ws_pos] in " \t":
            ws_pos += 1
        if ws_pos < n and text[ws_pos] == "(":
            depth = 0
            in_q: str | None = None
            i = ws_pos
            while i < n:
                ch = text[i]
                if in_q is not None:
                    if ch == "\\":
                        i += 2
                        continue
                    if ch == in_q:
                        in_q = None
                elif ch in ("'", '"'):
                    in_q = ch
                elif ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        spans.append(text[start : i + 1])
                        break
                i += 1
        else:
            spans.append(text[start:pos])
    return spans


def _enclosing_parent_at_line(symbols: list[CodeSymbol], line_no: int) -> str | None:
    best: CodeSymbol | None = None
    for s in symbols:
        if (
            s.kind in ("class", "struct")
            and s.line_start <= line_no <= s.line_end
            and (best is None or (s.line_end - s.line_start) <= (best.line_end - best.line_start))
        ):
            best = s
    return best.name if best is not None else None


def _eval_spring_path_node_opt(v_node: Any, consts: dict[str, str]) -> str | None:
    """Resolve a Java/Kotlin Spring ``@*Mapping`` path AST node, returning ``None`` when any operand is unresolved."""
    cur = v_node
    while cur is not None and cur.kind() in (
        "parenthesized_expression",
        "element_value_array_initializer",
        "collection_literal",
    ):
        named = non_comment_named_children(cur)
        if not named:
            return None
        cur = named[0]
    k = cur.kind()
    if k == "string_literal":
        lit, is_t = _unquote_str_token(cur.text())
        if lit is not None:
            return _expand_template_text(lit, consts) if is_t else lit
        return None
    if k in ("binary_expression", "additive_expression"):
        plus_parts = _flatten_ast_plus_operands(cur)
        if plus_parts:
            resolved_parts = [_eval_spring_path_node_opt(p, consts) for p in plus_parts]
            if all(part is not None for part in resolved_parts):
                return "".join(part for part in resolved_parts if part is not None)
        return None
    if k in ("identifier", "simple_identifier", "field_access", "navigation_expression"):
        raw = cur.text().strip()
        if raw in consts:
            return consts[raw]
        leaf = raw.rsplit(".", 1)[-1].strip()
        if leaf in consts:
            return consts[leaf]
    return None


def _eval_spring_path_node(v_node: Any, consts: dict[str, str]) -> str:
    """Resolve a Java/Kotlin Spring ``@*Mapping`` path AST node (literals, arrays, intra-file consts, and ``+`` concat)."""
    return _eval_spring_path_node_opt(v_node, consts) or ""


def _collect_spring_string_consts(sg_root: Any, base_consts: dict[str, str], *, is_kotlin: bool) -> dict[str, str]:
    """Collect Java/Kotlin intra-file string constants (including relative segments and ``+`` concatenations) for Spring routes."""
    consts = dict(base_consts)
    decls: list[tuple[str, Any]] = []
    if is_kotlin:
        for prop in sg_root.find_all(kind="property_declaration"):
            vd = prop.find(kind="variable_declaration")
            if vd is None:
                continue
            ident = vd.find(kind="simple_identifier")
            val_node = next(
                (
                    c
                    for c in prop.children()
                    if c.kind()
                    in (
                        "string_literal",
                        "additive_expression",
                        "simple_identifier",
                        "navigation_expression",
                        "parenthesized_expression",
                    )
                ),
                None,
            )
            if ident is not None and val_node is not None:
                decls.append((ident.text().strip(), val_node))
    else:
        for decl in sg_root.find_all(kind="variable_declarator"):
            named = non_comment_named_children(decl)
            name_node = decl.field("name") or (named[0] if named and named[0].kind() == "identifier" else None)
            val_node = decl.field("value") or (named[-1] if len(named) >= 2 else None)
            if name_node is not None and val_node is not None and name_node.range() != val_node.range():
                decls.append((name_node.text().strip(), val_node))
    for _ in range(3):
        changed = False
        for name, val_node in decls:
            if name in consts:
                continue
            resolved = _eval_spring_path_node_opt(val_node, consts)
            if resolved is not None:
                consts[name] = resolved
                changed = True
        if not changed:
            break
    return consts


def _compose_router_prefixes(
    base_prefixes: dict[str, str],
    edges: list[tuple[str, str, str]],
) -> dict[str, str]:
    """Compose transitive parent -> child router prefixes (FastAPI include_router, Hono basePath + route, Express use)."""
    resolved: dict[str, str] = dict(base_prefixes)
    if not edges:
        return resolved
    incoming: dict[str, list[tuple[str, str]]] = {}
    all_nodes: set[str] = set(base_prefixes.keys())
    for parent, child, mount_pref in edges:
        incoming.setdefault(child, []).append((parent, mount_pref))
        all_nodes.add(child)
        if parent:
            all_nodes.add(parent)

    def _effective(name: str, seen: set[str]) -> str:
        own = base_prefixes.get(name, "")
        parents = incoming.get(name)
        if not parents or name in seen:
            return own
        seen.add(name)
        parent, mount_pref = parents[-1]
        p_pref = _effective(parent, seen) if parent else ""
        seen.discard(name)
        prefix = _join_http_paths(p_pref, mount_pref) if (p_pref and mount_pref) else (p_pref or mount_pref)
        if prefix and own:
            return _join_http_paths(prefix, own)
        return prefix or own

    for node_name in all_nodes:
        eff = _effective(node_name, set())
        if eff or node_name in resolved:
            resolved[node_name] = eff
    return resolved


def _is_ts_router_receiver_name(leaf_obj: str) -> bool:
    """Return True if a TS/JS receiver identifier looks like a web framework router/app instance."""
    low = (leaf_obj or "").strip().lower()
    return bool(low) and (low in _TS_KNOWN_ROUTER_NAMES or low.endswith(("router", "routes", "app", "server")))


def _collect_ts_declared_routers(sg_root: Any) -> set[str]:
    """Collect TS/JS variable names initialized from web router/app factories (Express, Hono, Fastify, Koa, etc.)."""
    routers: set[str] = set()
    for decl in sg_root.find_all(kind="variable_declarator"):
        n_node, cur = decl.field("name"), _unwrap_ts_expr_node(decl.field("value"))
        if n_node is None or cur is None or n_node.kind() != "identifier":
            continue
        for _ in range(8):
            if cur is None:
                break
            ck = cur.kind()
            if ck == "new_expression":
                ctor = cur.field("constructor")
                if ctor is not None and ctor.text().rsplit(".", 1)[-1].strip() in _TS_ROUTER_FACTORY_NAMES:
                    routers.add(n_node.text().strip())
                break
            if ck == "call_expression" and (fn := cur.field("function")) is not None:
                if fn.kind() == "identifier" and fn.text().strip() in _TS_ROUTER_FACTORY_NAMES:
                    routers.add(n_node.text().strip())
                    break
                if fn.kind() == "member_expression":
                    prop = fn.field("property")
                    if prop is not None and prop.text().strip() in (*_TS_ROUTER_FACTORY_NAMES, "basePath"):
                        routers.add(n_node.text().strip())
                        break
                    cur = _unwrap_ts_expr_node(fn.field("object"))
                    continue
            break
    return routers
