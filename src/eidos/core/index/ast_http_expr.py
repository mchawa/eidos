"""URL normalization, expression evaluation, and balanced call-argument splitting for static HTTP linking (CMP-HTTP-TOPOLOGY-LINKER)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from eidos.core.index.ast_preprocess import (
    CodeSymbol,
    _extract_ts_assignment_lhs,
    _looks_like_rust_lifetime_at,
    _scan_single_quoted_end,
    _scan_triple_quoted_end,
    _skip_cs_special_string,
    _skip_js_regex_literal,
    blank_comments_outside_strings,
)

_HTTP_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
_NEXT_APP_ROUTE_RE = re.compile(r"(?:^|/)(?:src/)?app/(.+)/route\.(?:ts|tsx|js|jsx|mjs)$")
_CS_HTTP_ATTR_RE = re.compile(r"^Http(Get|Post|Put|Patch|Delete|Head|Options)(?:Attribute)?$")
_CS_METHOD_NAME_RE = re.compile(
    r"^(?:(?:public|private|protected|internal|static|virtual|override|async|sealed|new|partial)\s+)*"
    r"[A-Za-z_][A-Za-z0-9_<>,.\[\]?\s]*?\s+([A-Za-z_][A-Za-z0-9_]*)\s*(?:<[^>{};]+>)?\s*\("
)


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


def _skip_cs_verbatim_string(text: str, pos: int) -> int:
    """If ``text[pos:]`` starts a C# verbatim or raw string literal, return index past closing delimiter, else ``-1``."""
    return _skip_cs_special_string(text, pos)


def _unquote_str_token(tok: str) -> tuple[str | None, bool]:
    """Return (inner_text, is_template_or_fstring) if tok is a single complete string literal, else (None, False)."""
    t = tok.strip()
    if not t:
        return None, False
    if t.startswith(('$@"', '@$"', '@"')) and t.endswith('"') and _skip_cs_verbatim_string(t, 0) == len(t):
        pref_len = 3 if t.startswith(('$@"', '@$"')) else 2
        if len(t) >= pref_len + 1:
            return t[pref_len:-1].replace('""', '"'), (pref_len == 3)
    nt = len(t)
    if t[:4] in ('f"""', 'F"""', "f'''", "F'''"):
        q3 = t[1:4]
        if _scan_triple_quoted_end(t, 1, q3) == nt:
            inner = t[4:-3]
            if "\n" in inner or "\r" in inner:
                inner = inner.strip("\r\n").strip()
            return inner, True
        return None, False
    if t.startswith("'''"):
        if _scan_triple_quoted_end(t, 0, "'''") == nt:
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
                and (_scan_triple_quoted_end(t, 0, '"""') == nt or _skip_cs_verbatim_string(t, 0) == nt)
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
    elif t.startswith("`") and len(t) >= 2:
        if _scan_single_quoted_end(t, 0, "`") == len(t):
            return t[1:-1], True
        return None, False
    if len(t) >= 2 and t[0] in ("'", '"') and _scan_single_quoted_end(t, 0, t[0]) == len(t):
        return t[1:-1], is_tmpl
    return None, False


_TS_TYPE_ASSERTION_START_RE = re.compile(r"^(?:as|satisfies)\b")


def _is_ts_type_assertion_tail(tail: str) -> bool:
    """Return True if ``tail`` is empty or a standalone TS ``as <Type>`` / ``satisfies <Type>`` suffix."""
    t = tail.strip()
    if not t:
        return True
    if not _TS_TYPE_ASSERTION_START_RE.match(t):
        return False
    depth = 0
    angle_depth = 0
    i = 0
    n = len(t)
    while i < n:
        ch = t[i]
        if ch in ("'", '"', "`"):
            q_end = _scan_single_quoted_end(t, i, ch)
            i = q_end if q_end != -1 else n
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif ch == "<":
            angle_depth += 1
        elif ch == ">" and angle_depth > 0 and (i == 0 or t[i - 1] != "="):
            angle_depth -= 1
        elif depth == 0 and angle_depth == 0 and (ch in ("+", "?") or t.startswith(("||", "&&", "??", "==", "!="), i)):
            return False
        i += 1
    return True


def _extract_ts_http_method(raw_meth: str) -> str:
    """Extract an HTTP verb from a JS/TS ``method`` value, stripping parens and ``as``/``satisfies`` assertions."""
    t = raw_meth.strip()
    while t.startswith("("):
        inner, close_idx = _extract_balanced_call_args(t, 0, is_js=True)
        if close_idx == -1 or not _is_ts_type_assertion_tail(t[close_idx + 1 :]):
            break
        t = inner.strip()
    if not t:
        return ""
    if t[0] in ("'", '"', "`"):
        end_q = _scan_single_quoted_end(t, 0, t[0])
        if end_q != -1 and _is_ts_type_assertion_tail(t[end_q:]):
            t = t[:end_q]
    m_lit, _ = _unquote_str_token(t)
    if m_lit:
        verb = m_lit.strip().upper()
        if verb in _HTTP_METHODS:
            return verb
    return ""


def _expand_template_text(text: str, consts: dict[str, str]) -> str:
    """Substitute known ${CONST} / {CONST} identifiers and normalize remaining interpolations to {*}."""

    def _sub_py(m: re.Match[str]) -> str:
        inner = m.group(1).strip().split("!", 1)[0].split(":", 1)[0].strip()
        if inner == "*":
            return "{*}"
        return consts.get(inner, "{*}")

    # Brace-balanced replacement for JS `${...}` so nested templates/objects inside `${...}` collapse cleanly.
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] == "$" and i + 1 < n and text[i + 1] == "{":
            j = i + 2
            depth = 1
            in_q: str | None = None
            esc = False
            while j < n and depth > 0:
                ch = text[j]
                if esc:
                    esc = False
                elif in_q is not None:
                    if ch == "\\":
                        esc = True
                    elif ch == in_q:
                        in_q = None
                elif ch in ("'", '"'):
                    in_q = ch
                elif ch == "`":
                    end_t = _scan_single_quoted_end(text, j, "`")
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


def _eval_url_expr(
    expr: str,
    consts: dict[str, str],
    helpers: dict[str, tuple[str, str]],
    base_prefix: str = "",
) -> str:
    """Deterministically evaluate a literal, template/f-string, concatenation, constant, or prefix helper call."""
    raw = (expr or "").strip()
    if not raw:
        return ""
    m_call = re.match(r"^([A-Za-z_$][A-Za-z0-9_$]*)\s*\(", raw)
    if m_call and m_call.group(1) in helpers:
        args_inner, close_idx = _extract_balanced_call_args(raw, m_call.end() - 1)
        if close_idx == len(raw) - 1:
            param_name, tmpl = helpers[m_call.group(1)]
            call_args = _split_top_level_args(args_inner)
            first_arg = call_args[0].strip() if call_args else ""
            if not first_arg:
                return ""
            arg_val = _eval_url_expr(first_arg, consts, {}, "")
            if not arg_val:
                arg_lit, arg_is_t = _unquote_str_token(first_arg)
                if arg_lit is not None:
                    arg_val = _expand_template_text(arg_lit, consts) if arg_is_t else arg_lit
                else:
                    arg_val = "{*}"
            local_consts = {**consts, param_name: arg_val}
            resolved = _expand_template_text(tmpl, local_consts)
            return _join_http_paths(base_prefix, resolved) if base_prefix else normalize_http_route_path(resolved)

    if "+" in raw:
        parts = _split_top_level_plus(raw)
        if len(parts) >= 2:
            acc: list[str] = []
            has_static = False
            for part in parts:
                lit, is_t = _unquote_str_token(part)
                if lit is not None:
                    expanded = _expand_template_text(lit, consts) if is_t else lit
                    if "/" in expanded:
                        has_static = True
                    acc.append(expanded)
                elif part in consts:
                    has_static = True
                    acc.append(consts[part])
                else:
                    acc.append("{*}")
            if has_static:
                joined = "".join(acc)
                return _join_http_paths(base_prefix, joined) if base_prefix else normalize_http_route_path(joined)

    lit, is_t = _unquote_str_token(raw)
    if lit is not None:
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

    if raw in consts:
        cval = consts[raw]
        return _join_http_paths(base_prefix, cval) if base_prefix else normalize_http_route_path(cval)
    return ""


def _collect_intra_file_url_env(
    cleaned: str, suffix: str
) -> tuple[dict[str, str], dict[str, tuple[str, str]], dict[str, str]]:
    """Collect intra-file string URL constants, 1-arg prefix helpers, and HTTP client instances."""
    consts: dict[str, str] = {}
    helpers: dict[str, tuple[str, str]] = {}
    clients: dict[str, str] = {}

    assign_re = (
        re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*(?::[^=\n]+)?=\s*(f?\"[^\n\"]*\"|f?'[^\n']*')", re.MULTILINE)
        if suffix == ".py"
        else re.compile(
            r"\b(?:const|let|var|val|final|static|readonly)\s+(?:[A-Za-z_][A-Za-z0-9_<>]*\s+)?([A-Za-z_$][A-Za-z0-9_$]*)\s*(?::[^=\n]+)?=\s*(`[^`]*`|\"[^\n\"]*\"|'[^\n']*')"
        )
    )
    raw_assigns = [(m.group(1), m.group(2)) for m in assign_re.finditer(cleaned)]
    for _ in range(2):
        for name, rhs in raw_assigns:
            lit, is_t = _unquote_str_token(rhs)
            if lit is not None:
                val = _expand_template_text(lit, consts) if is_t else lit
                if val.startswith(("/", "http://", "https://")):
                    consts[name] = val.rstrip("/") if len(val) > 1 else val

    if suffix == ".py":
        for m in re.finditer(
            r"def\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(\s*([A-Za-z_][A-Za-z0-9_]*)(?:\s*:[^)]*)?\)\s*(?:->[^:]+)?:\s*\n?\s*return\s+(f?\"[^\n\"]+\"|f?'[^\n']+')",
            cleaned,
        ):
            lit, _ = _unquote_str_token(m.group(3))
            if lit:
                helpers[m.group(1)] = (m.group(2), lit)
        for m in re.finditer(
            r"(?:with\s+|async\s+with\s+)?(?:httpx\.(?:Async)?Client|requests\.Session)\s*\(",
            cleaned,
        ):
            args_txt, close_p = _extract_balanced_call_args(cleaned, m.end() - 1)
            if close_p == -1:
                continue
            as_m = re.match(r"\s*as\s+([A-Za-z_][A-Za-z0-9_]*)\b", cleaned[close_p + 1 :])
            as_var = as_m.group(1) if as_m else ""
            lhs_m = re.search(r"([A-Za-z_][A-Za-z0-9_]*)(?:\s*:[^=\n]+)?\s*=\s*$", cleaned[: m.start()])
            cvar = as_var or (lhs_m.group(1) if lhs_m else "")
            if cvar:
                base_expr = ""
                for arg in _split_top_level_args(args_txt):
                    m_b = re.match(r"^base_url\s*=(?!=)\s*(.+)$", arg.strip(), re.DOTALL)
                    if m_b:
                        base_expr = m_b.group(1).strip()
                        break
                base_v = _eval_url_expr(base_expr, consts, helpers, "") if base_expr else ""
                clients[cvar] = base_v
    else:
        for m in re.finditer(
            r"(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*\(\s*([A-Za-z_$][A-Za-z0-9_$]*)(?:\s*:[^)]*)?\)\s*(?::[^=]+)?=>\s*(`[^`]+`)",
            cleaned,
        ):
            lit, _ = _unquote_str_token(m.group(3))
            if lit:
                helpers[m.group(1)] = (m.group(2), lit)
        for m in re.finditer(
            r"function\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*\(\s*([A-Za-z_$][A-Za-z0-9_$]*)(?:\s*:[^)]*)?\)\s*(?::[^{]+)?\{\s*return\s+(`[^`]+`)",
            cleaned,
        ):
            lit, _ = _unquote_str_token(m.group(3))
            if lit:
                helpers[m.group(1)] = (m.group(2), lit)
        for m in re.finditer(r"\b((?:this\s*\.\s*)?[A-Za-z_$][A-Za-z0-9_$]*)\s*\.\s*(create|extend)\s*\(", cleaned):
            rhs_obj, meth = re.sub(r"\s+", "", m.group(1)), m.group(2)
            if rhs_obj == "axios" and meth == "create":
                key, parent_base = "baseURL", ""
            elif rhs_obj == "ky" and meth in ("create", "extend"):
                key, parent_base = "prefixUrl", ""
            elif rhs_obj in clients and meth == "extend":
                key, parent_base = "prefixUrl", clients[rhs_obj]
            else:
                continue
            args_txt, close_p = _extract_balanced_call_args(cleaned, m.end() - 1, is_js=True)
            if close_p == -1:
                continue
            lhs_res = _extract_ts_assignment_lhs(cleaned, m.start())
            if lhs_res is None:
                continue
            raw_cvar, is_class_member = lhs_res
            cvar = raw_cvar[5:] if raw_cvar.startswith("this.") else raw_cvar
            base_val = parent_base
            cur_args_txt, cur_close = args_txt, close_p
            while True:
                call_args = _split_top_level_args(cur_args_txt, is_js=True)
                first_arg = call_args[0].strip() if call_args else ""
                if first_arg.startswith("{"):
                    raw_val = _extract_js_object_prop_value(first_arg, key)
                    if not raw_val:
                        alt_key = "baseURL" if key == "prefixUrl" else "prefixUrl"
                        raw_val = _extract_js_object_prop_value(first_arg, alt_key)
                    if raw_val:
                        base_val = _eval_url_expr(raw_val, consts, helpers, "")
                m_chain = re.match(r"\s*\.\s*extend\s*\(", cleaned[cur_close + 1 :])
                if not m_chain:
                    break
                next_open = cur_close + 1 + m_chain.end() - 1
                cur_args_txt, cur_close = _extract_balanced_call_args(cleaned, next_open, is_js=True)
                if cur_close == -1:
                    break
            clients[cvar] = base_val
            if is_class_member:
                clients[f"this.{cvar}"] = base_val
    return consts, helpers, clients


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


def _split_top_level_args(arg_str: str, *, is_csharp: bool = False, is_js: bool = False) -> list[str]:
    parts: list[str] = []
    cur: list[str] = []
    depth = 0
    in_q: str | None = None
    triple_q: str | None = None
    esc = False
    i = 0
    n = len(arg_str)
    while i < n:
        ch = arg_str[i]
        if esc:
            cur.append(ch)
            esc = False
            i += 1
            continue
        if triple_q is not None:
            if ch == "\\" and i + 1 < n:
                cur.append(arg_str[i : i + 2])
                i += 2
                continue
            if arg_str.startswith(triple_q, i):
                cur.append(triple_q)
                triple_q = None
                i += 3
                continue
            cur.append(ch)
            i += 1
            continue
        if in_q is not None:
            if ch == "\\":
                cur.append(ch)
                esc = True
                i += 1
                continue
            cur.append(ch)
            if ch == in_q:
                in_q = None
            i += 1
            continue
        if is_csharp:
            v_end = _skip_cs_verbatim_string(arg_str, i)
            if v_end != -1:
                cur.append(arg_str[i:v_end])
                i = v_end
                continue
        elif not is_js and arg_str.startswith(('"""', "'''"), i):
            triple_q = arg_str[i : i + 3]
            cur.append(triple_q)
            i += 3
            continue
        if is_js and ch == "/":
            rx_end = _skip_js_regex_literal(arg_str, i)
            if rx_end != -1:
                cur.append(arg_str[i:rx_end])
                i = rx_end
                continue
        if ch == "`" and not is_csharp:
            t_end = _scan_single_quoted_end(arg_str, i, "`")
            if t_end != -1:
                cur.append(arg_str[i:t_end])
                i = t_end
                continue
        if ch in ("'", '"', "`"):
            in_q = ch
            cur.append(ch)
            i += 1
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}" and depth > 0:
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
            i += 1
            continue
        cur.append(ch)
        i += 1
    tail = "".join(cur).strip()
    if tail:
        parts.append(tail)
    return parts


def _extract_balanced_call_args(
    text: str,
    open_paren_idx: int,
    *,
    is_csharp: bool = False,
    is_js: bool = False,
    is_rust: bool = False,
) -> tuple[str, int]:
    """Return (inside_parens_text, close_paren_idx) starting at '(' index, or ('', -1)."""
    if open_paren_idx < 0 or open_paren_idx >= len(text) or text[open_paren_idx] != "(":
        return "", -1
    depth = 0
    in_q: str | None = None
    triple_q: str | None = None
    esc = False
    idx = open_paren_idx
    n = len(text)
    while idx < n:
        ch = text[idx]
        if esc:
            esc = False
            idx += 1
            continue
        if triple_q is not None:
            if ch == "\\" and idx + 1 < n:
                idx += 2
                continue
            if text.startswith(triple_q, idx):
                triple_q = None
                idx += 3
                continue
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
        if is_csharp:
            v_end = _skip_cs_verbatim_string(text, idx)
            if v_end != -1:
                idx = v_end
                continue
        elif not is_js and text.startswith(('"""', "'''"), idx):
            triple_q = text[idx : idx + 3]
            idx += 3
            continue
        if is_js and ch == "/":
            rx_end = _skip_js_regex_literal(text, idx)
            if rx_end != -1:
                idx = rx_end
                continue
        if ch == "`" and not is_csharp:
            t_end = _scan_single_quoted_end(text, idx, "`")
            if t_end != -1:
                idx = t_end
                continue
        if ch in ("'", '"', "`"):
            # Do not treat Rust lifetime annotations (e.g. `'static`, `'a`) as opening a single-quoted string
            if ch == "'" and is_rust and _looks_like_rust_lifetime_at(text, idx, strict_ext=True):
                idx += 1
                continue
            in_q = ch
            idx += 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return text[open_paren_idx + 1 : idx], idx
        idx += 1
    return "", -1


def _split_top_level_plus(expr: str) -> list[str]:
    """Split an expression on ``+`` operators outside string literals (including nested templates) and balanced delimiters."""
    parts: list[str] = []
    cur: list[str] = []
    depth = 0
    in_q: str | None = None
    esc = False
    i = 0
    n = len(expr)
    while i < n:
        ch = expr[i]
        if esc:
            cur.append(ch)
            esc = False
            i += 1
            continue
        if in_q is not None:
            cur.append(ch)
            if ch == "\\":
                esc = True
            elif ch == in_q:
                in_q = None
            i += 1
            continue
        if ch == "`":
            t_end = _scan_single_quoted_end(expr, i, "`")
            if t_end != -1:
                cur.append(expr[i:t_end])
                i = t_end
                continue
        if ch in ("'", '"', "`"):
            in_q = ch
            cur.append(ch)
            i += 1
            continue
        if ch in "([{":
            depth += 1
            cur.append(ch)
            i += 1
            continue
        if ch in ")]}" and depth > 0:
            depth -= 1
            cur.append(ch)
            i += 1
            continue
        if ch == "+" and depth == 0:
            part = "".join(cur).strip()
            if part:
                parts.append(part)
            cur = []
            i += 1
            continue
        cur.append(ch)
        i += 1
    tail = "".join(cur).strip()
    if tail:
        parts.append(tail)
    return parts


def _extract_balanced_brace_body(text: str, open_brace_idx: int) -> tuple[str, int]:
    """Extract the inner text of a balanced ``{...}`` block starting at ``open_brace_idx``."""
    n = len(text)
    if open_brace_idx < 0 or open_brace_idx >= n or text[open_brace_idx] != "{":
        return "", -1
    depth = 0
    in_q: str | None = None
    esc = False
    idx = open_brace_idx
    while idx < n:
        ch = text[idx]
        if esc:
            esc = False
            idx += 1
            continue
        if in_q is not None:
            if ch == "\\":
                esc = True
            elif ch == in_q:
                in_q = None
            idx += 1
            continue
        if ch == "/":
            rx_end = _skip_js_regex_literal(text, idx)
            if rx_end != -1:
                idx = rx_end
                continue
        if ch == "`":
            t_end = _scan_single_quoted_end(text, idx, "`")
            if t_end != -1:
                idx = t_end
                continue
        if ch in ("'", '"', "`"):
            in_q = ch
            idx += 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[open_brace_idx + 1 : idx], idx
        idx += 1
    return text[open_brace_idx + 1 :], n


def _extract_js_object_prop_value(body_txt: str, prop_name: str) -> str:
    """Extract a top-level JS/TS object property expression at depth 0, ignoring nested objects and string/regex contents."""
    stripped = body_txt.strip()
    if not stripped:
        return ""
    if stripped.startswith("{"):
        inner, _ = _extract_balanced_brace_body(stripped, 0)
    else:
        inner = body_txt

    n = len(inner)
    i = 0
    depth = 0
    expect_key = True
    while i < n:
        ch = inner[i]
        if ch in " \t\r\n":
            i += 1
            continue
        if ch == "/" and i + 1 < n:
            nxt = inner[i + 1]
            if nxt == "/":
                nl = inner.find("\n", i + 2)
                i = n if nl == -1 else nl + 1
                continue
            if nxt == "*":
                end_blk = inner.find("*/", i + 2)
                i = n if end_blk == -1 else end_blk + 2
                continue
            rx_end = _skip_js_regex_literal(inner, i)
            if rx_end != -1:
                i = rx_end
                continue
        if depth == 0 and expect_key:
            key_text: str | None = None
            after_key = i
            if ch in ("'", '"'):
                q_end = _scan_single_quoted_end(inner, i, ch)
                if q_end != -1:
                    key_text = inner[i + 1 : q_end - 1]
                    after_key = q_end
            elif ch.isalpha() or ch in ("_", "$"):
                j = i + 1
                while j < n and (inner[j].isalnum() or inner[j] in ("_", "$")):
                    j += 1
                key_text = inner[i:j]
                after_key = j
            if key_text is not None:
                k = after_key
                while k < n and inner[k] in " \t\r\n":
                    k += 1
                if k < n and inner[k] == ":":
                    val_start = k + 1
                    while val_start < n and inner[val_start] in " \t\r\n":
                        val_start += 1
                    if key_text == prop_name:
                        # Extract top-level value expression up to next top-level ',' or unbalanced closing delimiter
                        v_idx = val_start
                        v_depth = 0
                        while v_idx < n:
                            vc = inner[v_idx]
                            if vc == "/" and v_idx + 1 < n:
                                if inner[v_idx + 1] == "/":
                                    nl = inner.find("\n", v_idx + 2)
                                    v_idx = n if nl == -1 else nl + 1
                                    continue
                                if inner[v_idx + 1] == "*":
                                    end_blk = inner.find("*/", v_idx + 2)
                                    v_idx = n if end_blk == -1 else end_blk + 2
                                    continue
                                rx_end = _skip_js_regex_literal(inner, v_idx)
                                if rx_end != -1:
                                    v_idx = rx_end
                                    continue
                            if vc in ("'", '"', "`"):
                                s_end = _scan_single_quoted_end(inner, v_idx, vc)
                                v_idx = s_end if s_end != -1 else n
                                continue
                            if vc in "([{":
                                v_depth += 1
                            elif vc in ")]}":
                                if v_depth == 0:
                                    break
                                v_depth -= 1
                            elif vc == "," and v_depth == 0:
                                break
                            v_idx += 1
                        return inner[val_start:v_idx].strip()
                    expect_key = False
                    i = k + 1
                    continue
                i = after_key
                expect_key = False
                continue
        if ch in ("'", '"', "`"):
            s_end = _scan_single_quoted_end(inner, i, ch)
            i = s_end if s_end != -1 else n
            continue
        if ch in "([{":
            depth += 1
            if depth == 1:
                expect_key = False
        elif ch in ")]}":
            if depth > 0:
                depth -= 1
        elif ch == "," and depth == 0:
            expect_key = True
        i += 1
    return ""


_CLASS_MODIFIER_LINE_RE = re.compile(
    r"^(?:(?:export|default|declare|abstract|public|private|protected|internal|static|final|sealed|non-sealed|strictfp|open|data|inner|value|annotation|enum|record)\b[ \t]*)+(?=$|@)"
)


def _extract_class_preamble(
    cleaned: str,
    cls_sym: CodeSymbol,
    class_syms: list[CodeSymbol],
    *,
    is_ts: bool,
) -> str:
    """Return the contiguous decorator/annotation preamble strictly belonging to ``cls_sym`` without crossing class boundaries."""
    lines_keep = cleaned.splitlines(keepends=True)
    n_lines = len(lines_keep)
    if n_lines == 0:
        return ""
    line_offsets: list[int] = [0]
    for ln in lines_keep:
        line_offsets.append(line_offsets[-1] + len(ln))
    total_len = line_offsets[-1]

    start_ln_idx = max(0, min(n_lines - 1, cls_sym.line_start - 1))
    end_ln_idx = max(start_ln_idx + 1, min(n_lines, cls_sym.line_end))
    cls_start_idx = line_offsets[start_ln_idx]
    cls_end_idx = line_offsets[end_ln_idx]

    floor_ln = 0
    for other in class_syms:
        if other is cls_sym:
            continue
        if other.line_end < cls_sym.line_start and other.line_end > floor_ln:
            floor_ln = other.line_end
    floor_idx = line_offsets[min(floor_ln, start_ln_idx)]

    decl_kw = r"class" if is_ts else r"(?:class|record|interface)"
    decl_re = re.compile(rf"{decl_kw}\s+{re.escape(cls_sym.name)}\b")
    cls_decl_pos = -1
    p_depth = 0
    a_depth = 0
    i = cls_start_idx
    while i < cls_end_idx:
        ch = cleaned[i]
        if not is_ts and cleaned.startswith('"""', i):
            tq_end = _scan_triple_quoted_end(cleaned, i, '"""')
            i = tq_end if tq_end != -1 else cls_end_idx
            continue
        if ch in ("'", '"', "`"):
            q_end = _scan_single_quoted_end(cleaned, i, ch)
            i = q_end if q_end != -1 else cls_end_idx
            continue
        if is_ts and ch == "/":
            rx_end = _skip_js_regex_literal(cleaned, i)
            if rx_end != -1:
                i = rx_end
                continue
        if ch in "([":
            p_depth += 1
            i += 1
            continue
        if ch in ")]":
            p_depth = max(0, p_depth - 1)
            i += 1
            continue
        if p_depth == 0:
            if ch == "<":
                a_depth += 1
                i += 1
                continue
            if ch == ">" and a_depth > 0 and (i == 0 or cleaned[i - 1] != "="):
                a_depth -= 1
                i += 1
                continue
        if p_depth == 0 and a_depth == 0:
            if ch == "{":
                break
            if ch in ("c", "r", "i") and (i == 0 or not (cleaned[i - 1].isalnum() or cleaned[i - 1] in "_$")):
                m_decl = decl_re.match(cleaned, i, cls_end_idx)
                if m_decl is not None:
                    cls_decl_pos = m_decl.start()
                    break
        i += 1
    if cls_decl_pos == -1:
        brace_pos = cleaned.find("{", cls_start_idx, cls_end_idx)
        cls_decl_pos = brace_pos if brace_pos != -1 else cls_end_idx
    cls_decl_pos = min(cls_decl_pos, total_len)

    preamble_start = floor_idx
    p_depth = 0
    a_depth = 0
    at_line_start = True
    in_non_preamble_stmt = False
    i = floor_idx
    while i < cls_decl_pos:
        ch = cleaned[i]
        if ch in ("\n", "\r"):
            at_line_start = True
            if in_non_preamble_stmt and p_depth == 0 and a_depth == 0:
                preamble_start = i + 1
                in_non_preamble_stmt = False
            i += 1
            continue
        if ch in (" ", "\t"):
            i += 1
            continue
        if at_line_start:
            at_line_start = False
            if p_depth == 0 and a_depth == 0 and ch != "@":
                nl_pos = cleaned.find("\n", i, cls_decl_pos)
                line_slice = cleaned[i : (cls_decl_pos if nl_pos == -1 else nl_pos)].rstrip("\r")
                if _CLASS_MODIFIER_LINE_RE.match(line_slice) is None:
                    in_non_preamble_stmt = True
        if not is_ts and cleaned.startswith('"""', i):
            tq_end = _scan_triple_quoted_end(cleaned, i, '"""')
            i = tq_end if tq_end != -1 else cls_decl_pos
            continue
        if ch in ("'", '"', "`"):
            q_end = _scan_single_quoted_end(cleaned, i, ch)
            i = q_end if q_end != -1 else cls_decl_pos
            continue
        if is_ts and ch == "/":
            rx_end = _skip_js_regex_literal(cleaned, i)
            if rx_end != -1:
                i = rx_end
                continue
        if ch in "([":
            p_depth += 1
        elif ch in ")]":
            p_depth = max(0, p_depth - 1)
        elif p_depth == 0 and not in_non_preamble_stmt and ch == "<":
            a_depth += 1
        elif p_depth == 0 and a_depth > 0 and ch == ">" and (i == 0 or cleaned[i - 1] != "="):
            a_depth -= 1
        elif p_depth == 0 and a_depth == 0 and ch in (";", "{", "}"):
            preamble_start = i + 1
            in_non_preamble_stmt = False
            at_line_start = True
        i += 1
    return cleaned[preamble_start:cls_decl_pos]


_JAVA_KT_MEMBER_MODIFIERS = frozenset(
    {
        "public",
        "private",
        "protected",
        "static",
        "final",
        "abstract",
        "synchronized",
        "native",
        "strictfp",
        "default",
        "override",
        "open",
        "suspend",
        "inline",
        "internal",
        "external",
        "tailrec",
        "operator",
        "infix",
        "actual",
        "expect",
    }
)
_DECORATOR_HEAD_RE = re.compile(r"@(?:[A-Za-z_][A-Za-z0-9_]*:)?[A-Za-z_$][A-Za-z0-9_$.]*")


def _collect_decorator_groups(cleaned: str, *, is_ts: bool) -> list[tuple[int, int]]:
    """Collect contiguous top-of-member decorator/annotation spans `(start, end)` in chronological order."""
    groups: list[tuple[int, int]] = []
    scope_stack: list[list[int | None]] = [[None, None]]
    paren_depth = 0
    bracket_depth = 0
    i = 0
    n = len(cleaned)

    def _flush() -> None:
        cur = scope_stack[-1]
        if cur[0] is not None and cur[1] is not None:
            groups.append((cur[0], cur[1]))
        cur[0] = cur[1] = None

    while i < n:
        ch = cleaned[i]
        if ch in " \t\r\n":
            i += 1
            continue
        at_top = paren_depth == 0 and bracket_depth == 0
        if not is_ts and cleaned.startswith('"""', i):
            if at_top:
                _flush()
            tq_end = _scan_triple_quoted_end(cleaned, i, '"""')
            i = tq_end if tq_end != -1 else n
            continue
        if ch in ("'", '"', "`"):
            if at_top:
                _flush()
            q_end = _scan_single_quoted_end(cleaned, i, ch)
            i = q_end if q_end != -1 else n
            continue
        if is_ts and ch == "/":
            rx_end = _skip_js_regex_literal(cleaned, i)
            if rx_end != -1:
                if at_top:
                    _flush()
                i = rx_end
                continue
        if ch in "([":
            if at_top:
                _flush()
            if ch == "(":
                paren_depth += 1
            else:
                bracket_depth += 1
            i += 1
            continue
        if ch in ")]":
            if ch == ")":
                paren_depth = max(0, paren_depth - 1)
            else:
                bracket_depth = max(0, bracket_depth - 1)
            i += 1
            continue
        if at_top:
            if ch == "{":
                _flush()
                scope_stack.append([None, None])
                i += 1
                continue
            if ch == "}":
                _flush()
                if len(scope_stack) > 1:
                    scope_stack.pop()
                scope_stack[-1][0] = scope_stack[-1][1] = None
                i += 1
                continue
            if ch == "@" and (i == 0 or not (cleaned[i - 1].isalnum() or cleaned[i - 1] in "_$")):
                m_dec = _DECORATOR_HEAD_RE.match(cleaned, i)
                if m_dec is not None:
                    dec_start, pos = i, m_dec.end()
                    g_pos = pos
                    while g_pos < n and cleaned[g_pos] in " \t":
                        g_pos += 1
                    if g_pos < n and cleaned[g_pos] == "<":
                        g_depth, scan = 0, g_pos
                        while scan < n:
                            gc = cleaned[scan]
                            if gc in ("'", '"', "`"):
                                q_e = _scan_single_quoted_end(cleaned, scan, gc)
                                scan = q_e if q_e != -1 else n
                                continue
                            if gc == "<":
                                g_depth += 1
                            elif gc == ">" and (scan == 0 or cleaned[scan - 1] != "="):
                                g_depth -= 1
                                if g_depth == 0:
                                    pos = scan + 1
                                    break
                            scan += 1
                    p_pos = pos
                    while p_pos < n and cleaned[p_pos] in " \t\r\n":
                        p_pos += 1
                    if p_pos < n and cleaned[p_pos] == "(":
                        _, close_p = _extract_balanced_call_args(cleaned, p_pos, is_js=is_ts)
                        if close_p != -1:
                            pos = close_p + 1
                    cur = scope_stack[-1]
                    if cur[0] is None:
                        cur[0] = dec_start
                    cur[1] = pos
                    i = pos
                    continue
            if ch.isalpha() or ch in ("_", "$"):
                j = i + 1
                while j < n and (cleaned[j].isalnum() or cleaned[j] in ("_", "$")):
                    j += 1
                if is_ts or cleaned[i:j] not in _JAVA_KT_MEMBER_MODIFIERS:
                    _flush()
                i = j
                continue
            _flush()
        i += 1
    while scope_stack:
        _flush()
        scope_stack.pop()
    return groups
