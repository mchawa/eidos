"""Static polyglot HTTP server endpoint and client request AST extractor (CMP-HTTP-TOPOLOGY-LINKER)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eidos.core.index.ast_preprocess import (
    CodeSymbol,
    _extract_sfc_script_blocks,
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
        pref_len = 3 if t[0] != "@" else 2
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
        parts = [p.strip() for p in re.split(r"\+", raw) if p.strip()]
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
            r"(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(axios|ky)\.create\s*\(\s*\{([^}]*)\}",
            cleaned,
        ):
            cvar, lib, body_txt = m.group(1), m.group(2), m.group(3)
            key = "baseURL" if lib == "axios" else "prefixUrl"
            b_m = re.search(rf"{key}\s*:\s*([^,\n}}]+)", body_txt)
            clients[cvar] = _eval_url_expr(b_m.group(1), consts, helpers, "") if b_m else ""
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


_TS_HTTP_ENDPOINT_HINT_RE = re.compile(
    r"@(?:Controller|Get|Post|Put|Patch|Delete|Options|Head)\b|\.(?:get|post|put|patch|delete|options|head)\s*\("
)
_TS_HTTP_REQUEST_HINT_RE = re.compile(r"\b(?:fetch|EventSource|axios|ky|http|httpClient)\b")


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
        if suffix == ".py" and "@" not in content and "Route(" not in content:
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
            and ".Get(" not in content
            and ".Post(" not in content
            and ".Put(" not in content
            and ".Patch(" not in content
            and ".Delete(" not in content
        ):
            return []
        if suffix == ".rs" and ".route(" not in content and "#[" not in content:
            return []
        if suffix in (".java", ".kt", ".kts") and "Mapping" not in content:
            return []
        if suffix in (".cs", ".csx") and "Http" not in content and ".Map" not in content:
            return []

    cleaned = blank_comments_outside_strings(content, suffix)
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
        class_prefixes: dict[str, str] = {}
        for cls_sym in [s for s in struct_syms if s.kind == "class"]:
            cls_start_idx = sum(len(ln) for ln in cleaned.splitlines(keepends=True)[: max(0, cls_sym.line_start - 1)])
            window = cleaned[max(0, cls_start_idx - 240) : cls_start_idx + 180]
            m_ctrl = re.search(r"@Controller\s*\(\s*([^)]*)\)", window)
            if m_ctrl is not None:
                raw_arg = m_ctrl.group(1).strip()
                lit, _ = _unquote_str_token(raw_arg) if raw_arg else ("", False)
                class_prefixes[cls_sym.name] = lit or ""

        for m_nest in re.finditer(r"@(Get|Post|Put|Patch|Delete|Options|Head)\s*\(\s*([^)]*)\)", cleaned):
            line_no = cleaned.count("\n", 0, m_nest.start()) + 1
            parent_cls = _enclosing_parent_at_line(struct_syms, line_no)
            if parent_cls and parent_cls in class_prefixes:
                raw_sub = m_nest.group(2).strip()
                sub_lit, _ = _unquote_str_token(raw_sub) if raw_sub else ("", False)
                sub_path = sub_lit or ""
                full_p = _join_http_paths(class_prefixes[parent_cls], sub_path)
                _emit(m_nest.group(1), full_p, sub_path or "/", m_nest.start(), m_nest.end())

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
            r"(?<![.\w$])([A-Za-z_$][A-Za-z0-9_$]*)\.(get|post|put|patch|delete|options|head)\s*\(",
            cleaned,
        ):
            obj, verb = m_ex.group(1), m_ex.group(2)
            if obj in clients or obj in (
                "axios",
                "ky",
                "http",
                "httpClient",
                "Reflect",
                "Object",
                "Map",
                "Set",
                "Headers",
                "URLSearchParams",
                "formData",
                "params",
                "searchParams",
                "cookies",
                "headers",
            ):
                continue
            args_txt, close_idx = _extract_balanced_call_args(cleaned, m_ex.end() - 1)
            args = _split_top_level_args(args_txt)
            if len(args) < 2 or args[-1].lstrip().startswith("{"):
                continue
            raw_p = _eval_url_expr(args[0], consts, helpers, router_mounts.get(obj, ""))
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
            r"\b([A-Za-z_][A-Za-z0-9_]*)\.(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS|Get|Post|Put|Patch|Delete|Head|Options)\s*\(\s*\"([^\"]+)\"",
            cleaned,
        ):
            obj, verb, raw_p = m_ge.group(1), m_ge.group(2), m_ge.group(3)
            _emit(verb, _join_http_paths(go_groups.get(obj, ""), raw_p), raw_p, m_ge.start(), m_ge.end())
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
                if "=" in item:
                    k, v = item.split("=", 1)
                    if k.strip() not in ("value", "path"):
                        continue
                    item = v.strip()
                if len(item) >= 2 and ((item[0] == "{" and item[-1] == "}") or (item[0] == "[" and item[-1] == "]")):
                    inner_items = _split_top_level_args(item[1:-1])
                    item = inner_items[0].strip() if inner_items else ""
                lit, is_t = _unquote_str_token(item)
                if lit is not None:
                    return _expand_template_text(lit, consts) if is_t else lit
            return ""

        cls_prefixes: dict[str, str] = {}
        for cls_sym in [s for s in struct_syms if s.kind == "class"]:
            cls_idx = sum(len(ln) for ln in cleaned.splitlines(keepends=True)[: max(0, cls_sym.line_start - 1)])
            win = cleaned[max(0, cls_idx - 260) : cls_idx + 200]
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
            m_meth = re.search(r"RequestMethod\.(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)", args_s)
            if not m_meth:
                continue
            line_no = cleaned.count("\n", 0, m_rm.start()) + 1
            parent_cls = _enclosing_parent_at_line(struct_syms, line_no)
            sub_p = _extract_spring_mapping_path(args_s)
            full_p = _join_http_paths(cls_prefixes.get(parent_cls or "", ""), sub_p)
            _emit(m_meth.group(1), full_p, sub_p or "/", m_rm.start(), end_idx)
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


def _parse_cs_authorize_args(args_str: str) -> tuple[list[str], list[str]]:
    """Extract (policies, roles) from a C# [Authorize(...)] argument list."""
    policies: list[str] = []
    roles: list[str] = []
    for arg in _split_top_level_args(args_str, is_csharp=True):
        if "=" in arg:
            key, val = arg.split("=", 1)
            k = key.strip()
            lit, _ = _unquote_str_token(val.strip())
            if lit is None:
                continue
            if k == "Policy" and lit.strip():
                policies.append(lit.strip())
            elif k == "Roles":
                roles.extend(r.strip() for r in lit.split(",") if r.strip())
        else:
            lit, _ = _unquote_str_token(arg.strip())
            if lit and lit.strip():
                policies.append(lit.strip())
    return policies, roles


def _parse_cs_template_arg(args_str: str) -> str:
    """Extract the route template string literal from [Route(...)] or [HttpGet(...)]."""
    for arg in _split_top_level_args(args_str, is_csharp=True):
        if "=" in arg:
            key, val = arg.split("=", 1)
            if key.strip() == "Template":
                lit, _ = _unquote_str_token(val.strip())
                return lit or ""
        else:
            lit, _ = _unquote_str_token(arg.strip())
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
            if j < 0 or cleaned[j] in "{};":
                group: list[tuple[int, int]] = []
                cur = i
                while cur < n and cleaned[cur] == "[":
                    end = _scan_cs_attr_bracket(cleaned, cur)
                    if end == -1:
                        break
                    group.append((cur, end))
                    nxt = end + 1
                    while nxt < n and cleaned[nxt] in " \t\r\n":
                        nxt += 1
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
        m_call = re.match(r"\.([A-Za-z_][A-Za-z0-9_]*)\s*\(", cleaned[i:])
        if not m_call:
            break
        method_name = m_call.group(1)
        args_txt, close_p = _extract_balanced_call_args(cleaned, i + m_call.end() - 1, is_csharp=True)
        if method_name == "AllowAnonymous":
            has_anon = True
        elif method_name == "RequireAuthorization":
            has_auth = True
            for arg in _split_top_level_args(args_txt, is_csharp=True):
                lit, _ = _unquote_str_token(arg.strip())
                if lit and lit.strip():
                    policies.append(lit.strip())
        i = close_p + 1 if close_p != -1 else i + m_call.end()
    if has_anon:
        return "allow_anonymous", []
    if has_auth:
        return "authorize", list(dict.fromkeys(policies))
    return None, []


_CS_CLASS_DECL_RE = re.compile(
    r"\b(?:(?:public|internal|private|protected|sealed|abstract|partial|static)\s+)*"
    r"class\s+([A-Za-z_][A-Za-z0-9_]*)(?:\s*<[^>]+>)?(?:\s*:\s*([^{;]+))?"
)


def _extract_cs_base_names(base_clause: str) -> tuple[str, ...]:
    """Extract normalized immediate base class/interface names from a C# ': Base, IFoo' clause."""
    if not base_clause:
        return ()
    # Strip balanced generic arguments <...>
    cleaned_chars: list[str] = []
    depth = 0
    for ch in base_clause:
        if ch == "<":
            depth += 1
        elif ch == ">" and depth > 0:
            depth -= 1
        elif depth == 0:
            cleaned_chars.append(ch)
    cleaned_clause = "".join(cleaned_chars)
    bases: list[str] = []
    for raw_part in cleaned_clause.split(","):
        part = raw_part.split("where", 1)[0].strip()
        if not part:
            continue
        short = part.rsplit(".", 1)[-1].strip()
        m_id = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)", short)
        if m_id:
            bases.append(m_id.group(1))
    return tuple(dict.fromkeys(bases))


def _collect_cs_class_metadata(cleaned: str) -> dict[str, dict[str, Any]]:
    """Collect C# controller class base-type chains and class-level [Route]/[Authorize]/[AllowAnonymous] metadata."""
    meta_by_cls: dict[str, dict[str, Any]] = {}
    for m_cls in _CS_CLASS_DECL_RE.finditer(cleaned):
        cname = m_cls.group(1)
        bases = _extract_cs_base_names(m_cls.group(2) or "")
        entry = meta_by_cls.setdefault(
            cname,
            {
                "bases": (),
                "route_template": "",
                "auth_mode": None,
                "auth_policies": (),
                "auth_roles": (),
            },
        )
        if bases:
            entry["bases"] = tuple(dict.fromkeys([*entry["bases"], *bases]))

    blocks = _collect_cs_attr_blocks(cleaned)
    for group in blocks:
        tail = cleaned[group[-1][1] + 1 : group[-1][1] + 320]
        m_cls = re.match(
            r"^\s*(?:(?:public|internal|private|protected|sealed|abstract|partial|static)\s+)*"
            r"class\s+([A-Za-z_][A-Za-z0-9_]*)(?:\s*<[^>]+>)?(?:\s*:\s*([^{;]+))?",
            tail,
        )
        if not m_cls:
            continue
        cname = m_cls.group(1)
        bases = _extract_cs_base_names(m_cls.group(2) or "")
        _http_a, routes, has_anon, has_auth, pols, roles = _parse_cs_attr_block(cleaned, group)
        entry = meta_by_cls.setdefault(
            cname,
            {
                "bases": (),
                "route_template": "",
                "auth_mode": None,
                "auth_policies": (),
                "auth_roles": (),
            },
        )
        if bases:
            entry["bases"] = tuple(dict.fromkeys([*entry["bases"], *bases]))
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
        if not content or "class " not in content:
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


def _parse_spring_auth_annotations(text: str) -> tuple[bool, bool, list[str], list[str]]:
    """Parse Spring @PermitAll, @PreAuthorize, @Secured, @RolesAllowed annotations from a snippet."""
    has_permit_all = bool(re.search(r"@PermitAll\b", text))
    has_auth = False
    policies: list[str] = []
    roles: list[str] = []

    for m_pre in re.finditer(r"@PreAuthorize\s*\(\s*\"([^\"]*)\"\s*\)", text):
        has_auth = True
        expr = m_pre.group(1)
        for m_r in re.finditer(r"has(?:Any)?Role\s*\(([^)]+)\)", expr):
            for tok in re.findall(r"['\"]([^'\"]+)['\"]", m_r.group(1)):
                roles.append(tok)
                if tok.startswith("ROLE_"):
                    roles.append(tok[5:])
        for m_a in re.finditer(r"has(?:Any)?Authority\s*\(([^)]+)\)", expr):
            for tok in re.findall(r"['\"]([^'\"]+)['\"]", m_a.group(1)):
                policies.append(tok)

    for m_sec in re.finditer(r"@(?:Secured|RolesAllowed)\s*\(([^)]+)\)", text):
        has_auth = True
        for tok in re.findall(r"['\"]([^'\"]+)['\"]", m_sec.group(1)):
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
    lines = cleaned.splitlines()
    cls_auth: dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]] = {}
    for cls_sym in [s for s in struct_syms if s.kind == "class"]:
        start_ln = max(0, cls_sym.line_start - 1)
        end_ln = start_ln + 1
        while end_ln < min(len(lines), start_ln + 12) and (
            lines[end_ln - 1].lstrip().startswith("@") or "{" not in lines[end_ln - 1]
        ):
            end_ln += 1
        win = "\n".join(lines[max(0, start_ln - 8) : end_ln])
        has_anon, has_auth, pols, roles = _parse_spring_auth_annotations(win)
        if has_anon:
            cls_auth[cls_sym.name] = ("allow_anonymous", (), ())
        elif has_auth:
            cls_auth[cls_sym.name] = ("authorize", tuple(pols), tuple(roles))

    out: list[HttpEndpointMeta] = []
    for ep in metas:
        ep_idx = max(0, ep.line_start - 1)
        # Collect contiguous annotation lines above/around the endpoint line without crossing a previous method body
        win_lines: list[str] = []
        for idx in range(ep_idx, max(-1, ep_idx - 10), -1):
            ln = lines[idx] if idx < len(lines) else ""
            if idx < ep_idx and (";" in ln or (not ln.lstrip().startswith("@") and ("{" in ln or "}" in ln))):
                break
            win_lines.append(ln)
        for idx in range(ep_idx + 1, min(len(lines), ep_idx + 4)):
            ln = lines[idx]
            if "@" in ln:
                win_lines.append(ln)
            elif "{" in ln or ";" in ln:
                break
        win = "\n".join(reversed(win_lines))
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
    has_public = bool(re.search(r"@Public\s*\(\s*\)", text))
    has_auth = False
    guards: list[str] = []
    roles: list[str] = []

    for m_g in re.finditer(r"@UseGuards\s*\(([^)]*)\)", text):
        has_auth = True
        for arg in _split_top_level_args(m_g.group(1)):
            clean_g = re.sub(r"^new\s+", "", arg.strip()).split("(", 1)[0].strip()
            if clean_g:
                guards.append(clean_g)
    for m_r in re.finditer(r"@Roles\s*\(([^)]+)\)", text):
        has_auth = True
        for tok in re.findall(r"['\"]([^'\"]+)['\"]", m_r.group(1)):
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
    lines = cleaned.splitlines()
    cls_auth: dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]] = {}
    ctrl_classes: set[str] = set()
    for cls_sym in [s for s in struct_syms if s.kind == "class"]:
        start_ln = max(0, cls_sym.line_start - 1)
        end_ln = start_ln + 1
        while end_ln < min(len(lines), start_ln + 12) and (
            lines[end_ln - 1].lstrip().startswith("@") or "{" not in lines[end_ln - 1]
        ):
            end_ln += 1
        win = "\n".join(lines[max(0, start_ln - 8) : end_ln])
        if "@Controller" not in win:
            continue
        ctrl_classes.add(cls_sym.name)
        has_pub, has_auth, guards, roles = _parse_nestjs_auth_decorators(win)
        if has_pub:
            cls_auth[cls_sym.name] = ("allow_anonymous", (), ())
        elif has_auth:
            cls_auth[cls_sym.name] = ("authorize", tuple(guards), tuple(roles))

    out: list[HttpEndpointMeta] = []
    for ep in metas:
        if ep.parent_symbol not in ctrl_classes:
            out.append(ep)
            continue
        ep_idx = max(0, ep.line_start - 1)
        win_lines: list[str] = []
        for idx in range(ep_idx, max(-1, ep_idx - 10), -1):
            ln = lines[idx] if idx < len(lines) else ""
            if idx < ep_idx and (";" in ln or (not ln.lstrip().startswith("@") and ("{" in ln or "}" in ln))):
                break
            win_lines.append(ln)
        for idx in range(ep_idx + 1, min(len(lines), ep_idx + 4)):
            ln = lines[idx]
            if "@" in ln:
                win_lines.append(ln)
            elif "{" in ln or ";" in ln:
                break
        win = "\n".join(reversed(win_lines))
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


def _enrich_fastapi_endpoint_auth(cleaned: str, metas: list[HttpEndpointMeta]) -> list[HttpEndpointMeta]:
    """Populate FastAPI Security/Depends auth metadata on Python endpoints."""
    router_deps: dict[str, list[str]] = {}
    for m_r in re.finditer(r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*APIRouter\s*\(", cleaned):
        args_txt, _ = _extract_balanced_call_args(cleaned, m_r.end() - 1)
        deps = _extract_fastapi_auth_deps(args_txt, require_auth_name=False)
        if deps:
            router_deps[m_r.group(1)] = deps
    for m_inc in re.finditer(r"\.include_router\s*\(", cleaned):
        args_txt, _ = _extract_balanced_call_args(cleaned, m_inc.end() - 1)
        args = _split_top_level_args(args_txt)
        if args:
            rname = args[0].strip()
            deps = _extract_fastapi_auth_deps(args_txt, require_auth_name=False)
            if deps:
                router_deps[rname] = list(dict.fromkeys([*router_deps.get(rname, []), *deps]))

    lines = cleaned.splitlines()
    out: list[HttpEndpointMeta] = []
    for ep in metas:
        start_idx = max(0, ep.line_start - 1)
        end_idx = min(len(lines), max(ep.line_end, ep.line_start) + 8)
        snippet = "\n".join(lines[start_idx:end_idx])
        # Cut snippet at the start of the next decorator/def body after the handler signature ':'
        m_sig_end = re.search(
            r"(?:async\s+)?def\s+[A-Za-z_][A-Za-z0-9_]*\s*\((?:[^()]|\([^()]*\))*\)\s*(?:->[^:]+)?:", snippet
        )
        if m_sig_end:
            snippet = snippet[: m_sig_end.end()]
        dec_line = lines[start_idx] if start_idx < len(lines) else ""
        m_obj = re.search(r"@([A-Za-z_][A-Za-z0-9_]*)\.", dec_line)
        r_deps = list(router_deps.get(m_obj.group(1), [])) if m_obj else []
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
                if verb_or_req == "request":
                    if len(args) < 2:
                        continue
                    v_lit, _ = _unquote_str_token(args[0])
                    if not v_lit:
                        continue
                    verb, url_arg = v_lit, args[1]
                else:
                    verb, url_arg = verb_or_req, args[0]
                norm_p = _eval_url_expr(url_arg, consts, helpers, client_names[obj])
                if norm_p:
                    _emit_req(verb, norm_p, url_arg, m_py.start(), close_idx)
            continue

        # TS / JS / Vue / Svelte
        for m_f in re.finditer(r"(?<![.\w$])(?:(?:window|globalThis)\.)?fetch\s*\(", cleaned):
            args_txt, close_idx = _extract_balanced_call_args(cleaned, m_f.end() - 1)
            args = _split_top_level_args(args_txt)
            if not args:
                continue
            verb = "GET"
            if len(args) >= 2:
                m_meth = re.search(r"\bmethod\s*:\s*[\"']([A-Za-z]+)[\"']", args[1])
                if m_meth:
                    verb = m_meth.group(1)
            norm_p = _eval_url_expr(args[0], consts, helpers, "")
            if norm_p:
                _emit_req(verb, norm_p, args[0], m_f.start(), close_idx)

        for m_es in re.finditer(r"\bnew\s+(?:(?:window|globalThis)\.)?EventSource\s*\(", cleaned):
            args_txt, close_idx = _extract_balanced_call_args(cleaned, m_es.end() - 1)
            args = _split_top_level_args(args_txt)
            if args:
                norm_p = _eval_url_expr(args[0], consts, helpers, "")
                if norm_p:
                    _emit_req("GET", norm_p, args[0], m_es.start(), close_idx)

        for m_ax_cfg in re.finditer(r"(?<![.\w$])axios\s*\(\s*\{", cleaned):
            open_paren = cleaned.find("(", m_ax_cfg.start())
            args_txt, close_idx = _extract_balanced_call_args(cleaned, open_paren)
            m_url = re.search(r"\burl\s*:\s*([^,\n}]+)", args_txt)
            if m_url:
                m_meth = re.search(r"\bmethod\s*:\s*[\"']([A-Za-z]+)[\"']", args_txt)
                verb = m_meth.group(1) if m_meth else "GET"
                norm_p = _eval_url_expr(m_url.group(1), consts, helpers, "")
                if norm_p:
                    _emit_req(verb, norm_p, m_url.group(1), m_ax_cfg.start(), close_idx)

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
            r"((?:this\.)?[A-Za-z_$][A-Za-z0-9_$]*)\.(get|post|put|patch|delete|head|options)\s*(?:<[^>()]+>)?\s*\(",
            cleaned,
        ):
            obj, verb = m_cl.group(1), m_cl.group(2)
            if obj not in ts_clients:
                continue
            args_txt, close_idx = _extract_balanced_call_args(cleaned, m_cl.end() - 1)
            args = _split_top_level_args(args_txt)
            if not args:
                continue
            norm_p = _eval_url_expr(args[0], consts, helpers, ts_clients[obj])
            if norm_p:
                _emit_req(verb, norm_p, args[0], m_cl.start(), close_idx)

    return results
