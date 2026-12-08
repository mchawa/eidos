"""URL normalization, expression evaluation, and balanced call-argument splitting for static HTTP linking (CMP-HTTP-TOPOLOGY-LINKER)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from eidos.core.index.ast_preprocess import (
    CodeSymbol,
    _looks_like_rust_lifetime_at,
    _skip_cs_special_string,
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
    s = re.split(r"[?#]", s, maxsplit=1)[0].strip()
    if not s:
        return ""
    s = re.sub(r"\$\{[^}]+\}", "{*}", s)
    s = re.sub(r"<[^>/]+>", "{*}", s)
    s = re.sub(r"\[\[\.\.\.[^\]]+\]\]|\[\.\.\.[^\]]+\]|\[[^\]]+\]", "{*}", s)
    s = re.sub(r"\{+[^}/]+\}+", "{*}", s)
    if not s.startswith("/"):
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


def _scan_triple_quoted_end(text: str, pos: int, quote3: str) -> int:
    """Return index past closing ``quote3`` starting at ``pos`` honoring ``\\`` escapes, or ``-1``."""
    i = pos + 3
    n = len(text)
    while i < n:
        if text[i] == "\\" and i + 1 < n:
            i += 2
            continue
        if text.startswith(quote3, i):
            return i + 3
        i += 1
    return -1


def _unquote_str_token(tok: str) -> tuple[str | None, bool]:
    """Return (inner_text, is_template_or_fstring) if tok is a string literal, else (None, False)."""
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
    elif t.startswith("`") and t.endswith("`") and len(t) >= 2:
        return t[1:-1], True
    if len(t) >= 2 and t[0] in ("'", '"') and t[-1] == t[0]:
        return t[1:-1], is_tmpl
    return None, False


def _expand_template_text(text: str, consts: dict[str, str]) -> str:
    """Substitute known ${CONST} / {CONST} identifiers and normalize remaining interpolations to {*}."""

    def _sub_js(m: re.Match[str]) -> str:
        inner = m.group(1).strip()
        return consts.get(inner, "{*}")

    def _sub_py(m: re.Match[str]) -> str:
        inner = m.group(1).strip().split("!", 1)[0].split(":", 1)[0].strip()
        if inner == "*":
            return "{*}"
        return consts.get(inner, "{*}")

    res = re.sub(r"\$\{([^}]+)\}", _sub_js, text)
    return re.sub(r"\{+([^{}/]+)\}+", _sub_py, res)


def _eval_url_expr(
    expr: str,
    consts: dict[str, str],
    helpers: dict[str, tuple[str, str]],
    base_prefix: str = "",
) -> str:
    """deterministically evaluate a literal, template/f-string, concatenation, constant, or prefix helper call."""
    raw = (expr or "").strip()
    if not raw:
        return ""
    m_call = re.match(r"^([A-Za-z_$][A-Za-z0-9_$]*)\s*\((.+)\)$", raw, re.DOTALL)
    if m_call and m_call.group(1) in helpers:
        param_name, tmpl = helpers[m_call.group(1)]
        arg_val = _eval_url_expr(m_call.group(2).split(",", 1)[0], consts, {}, "")
        if not arg_val:
            return ""
        local_consts = {**consts, param_name: arg_val}
        resolved = _expand_template_text(tmpl, local_consts)
        return _join_http_paths(base_prefix, resolved) if base_prefix else normalize_http_route_path(resolved)

    if "+" in raw and not (raw.startswith(("`", "f'", 'f"', "F'", 'F"', '$"', "$'")) and raw.endswith(("`", "'", '"'))):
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
            r"(?:with\s+|async\s+with\s+)?(?:httpx\.(?:Async)?Client|requests\.Session)\s*\(([^)]*)\)\s*(?:as\s+([A-Za-z_][A-Za-z0-9_]*))?",
            cleaned,
        ):
            args_txt, as_var = m.group(1), m.group(2)
            lhs_m = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*$", cleaned[: m.start()])
            cvar = as_var or (lhs_m.group(1) if lhs_m else "")
            if cvar:
                b_m = re.search(r"base_url\s*=\s*([^,\s)]+)", args_txt)
                base_v = _eval_url_expr(b_m.group(1), consts, {}, "") if b_m else ""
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
        for m in re.finditer(
            r"(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(axios|ky)\.create\s*\(\s*\{",
            cleaned,
        ):
            cvar, lib = m.group(1), m.group(2)
            body_txt, _ = _extract_balanced_brace_body(cleaned, m.end() - 1)
            key = "baseURL" if lib == "axios" else "prefixUrl"
            raw_val = _extract_js_object_prop_value(body_txt, key)
            clients[cvar] = _eval_url_expr(raw_val, consts, helpers, "") if raw_val else ""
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


def _split_top_level_args(arg_str: str, *, is_csharp: bool = False) -> list[str]:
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
        elif arg_str.startswith(('"""', "'''"), i):
            triple_q = arg_str[i : i + 3]
            cur.append(triple_q)
            i += 3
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


def _extract_balanced_call_args(text: str, open_paren_idx: int, *, is_csharp: bool = False) -> tuple[str, int]:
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
        elif text.startswith(('"""', "'''"), idx):
            triple_q = text[idx : idx + 3]
            idx += 3
            continue
        if ch in ("'", '"', "`"):
            # Do not treat Rust lifetime annotations (e.g. `'static`, `'a`) as opening a single-quoted string
            if ch == "'" and _looks_like_rust_lifetime_at(text, idx):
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
    """Split an expression on ``+`` operators outside string literals and balanced delimiters."""
    parts: list[str] = []
    cur: list[str] = []
    depth = 0
    in_q: str | None = None
    esc = False
    for ch in expr:
        if esc:
            cur.append(ch)
            esc = False
            continue
        if in_q is not None:
            cur.append(ch)
            if ch == "\\":
                esc = True
            elif ch == in_q:
                in_q = None
            continue
        if ch in ("'", '"', "`"):
            in_q = ch
            cur.append(ch)
            continue
        if ch in "([{":
            depth += 1
            cur.append(ch)
            continue
        if ch in ")]}" and depth > 0:
            depth -= 1
            cur.append(ch)
            continue
        if ch == "+" and depth == 0:
            part = "".join(cur).strip()
            if part:
                parts.append(part)
            cur = []
            continue
        cur.append(ch)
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
    """Extract a top-level JS/TS object property expression without splitting on ``}`` inside template literals."""
    m = re.search(rf"(?<![.\w$]){re.escape(prop_name)}\s*:\s*", body_txt)
    if not m:
        return ""
    idx = m.end()
    n = len(body_txt)
    depth = 0
    in_q: str | None = None
    esc = False
    start = idx
    while idx < n:
        ch = body_txt[idx]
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
        if ch in ("'", '"', "`"):
            in_q = ch
            idx += 1
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            if depth == 0:
                break
            depth -= 1
        elif ch in (",", "\n") and depth == 0:
            break
        idx += 1
    return body_txt[start:idx].strip()
