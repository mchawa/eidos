"""Shared cycle-safe local JSON Pointer ``$ref`` and schema composition resolver for contract parity validators."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import unquote, urlparse


def extract_openapi_base_prefixes(data: dict[str, Any]) -> list[str]:
    """Return deduplicated non-root URL base path prefixes from Swagger 2.0 ``basePath`` or OpenAPI 3.x ``servers``."""
    prefixes: list[str] = []
    raw_bp = data.get("basePath")
    if isinstance(raw_bp, str):
        bp = raw_bp.strip().rstrip("/")
        if bp.startswith("/") and bp != "/":
            prefixes.append(bp)
    servers = data.get("servers")
    if isinstance(servers, list):
        for srv in servers:
            if not isinstance(srv, dict) or not isinstance(srv.get("url"), str):
                continue
            raw_url = srv["url"].strip()
            if not raw_url:
                continue
            try:
                parsed_path = urlparse(raw_url).path.rstrip("/")
            except ValueError:
                continue
            if parsed_path.startswith("/") and parsed_path != "/" and "{" not in parsed_path:
                prefixes.append(parsed_path)
    return list(dict.fromkeys(prefixes))


def resolve_local_json_pointer(root_doc: dict[str, Any], ref: str) -> Any | None:
    """Resolve an RFC 6901 local JSON Pointer (``#/...``) within ``root_doc``, returning ``None`` if non-local or missing."""
    if not isinstance(ref, str):
        return None
    s = ref.strip()
    if s == "#":
        return root_doc
    if not s.startswith("#/"):
        return None
    cur: Any = root_doc
    for raw_part in s[2:].split("/"):
        token = unquote(raw_part).replace("~1", "/").replace("~0", "~")
        if isinstance(cur, dict):
            if token not in cur:
                return None
            cur = cur[token]
        elif isinstance(cur, list):
            if not (token.isascii() and token.isdigit()) or (len(token) > 1 and token[0] == "0"):
                return None
            idx = int(token)
            if idx < 0 or idx >= len(cur):
                return None
            cur = cur[idx]
        else:
            return None
    return cur


def resolve_schema_node(
    root_doc: dict[str, Any],
    node: Any,
    *,
    _seen: frozenset[str] = frozenset(),
    max_depth: int = 32,
) -> Any:
    """Resolve local ``$ref`` chains on ``node`` with cycle and depth guards, merging sibling keywords over the target."""
    if max_depth <= 0 or not isinstance(node, dict):
        return node
    raw_ref = node.get("$ref")
    if not isinstance(raw_ref, str) or not raw_ref.strip().startswith("#"):
        return node
    ref = raw_ref.strip()
    if ref in _seen:
        return node
    target = resolve_local_json_pointer(root_doc, ref)
    if target is None:
        return node
    resolved_target = resolve_schema_node(root_doc, target, _seen=_seen | {ref}, max_depth=max_depth - 1)
    if not isinstance(resolved_target, dict):
        return resolved_target
    if len(node) == 1:
        return resolved_target
    merged = dict(resolved_target)
    for k, v in node.items():
        if k == "$ref":
            continue
        if k == "properties" and isinstance(v, dict) and isinstance(merged.get("properties"), dict):
            merged["properties"] = {**merged["properties"], **v}
        elif k == "required" and isinstance(v, list) and isinstance(merged.get("required"), list):
            merged["required"] = list(dict.fromkeys([*merged["required"], *v]))
        else:
            merged[k] = v
    return merged


def collect_composed_object_properties(
    root_doc: dict[str, Any],
    schema: Any,
    *,
    _seen_ids: frozenset[int] = frozenset(),
    _seen_refs: frozenset[str] = frozenset(),
    max_depth: int = 32,
) -> tuple[dict[str, Any], list[str]]:
    """Collect effective object ``properties`` and ``required`` names across local ``$ref``, ``allOf``, ``oneOf``, and ``anyOf``."""
    if max_depth <= 0 or not isinstance(schema, dict):
        return {}, []
    node_id = id(schema)
    if node_id in _seen_ids:
        return {}, []
    next_ids = _seen_ids | {node_id}

    merged_props: dict[str, Any] = {}
    merged_req: list[str] = []

    raw_ref = schema.get("$ref")
    if isinstance(raw_ref, str) and raw_ref.strip().startswith("#"):
        ref = raw_ref.strip()
        if ref not in _seen_refs:
            target = resolve_local_json_pointer(root_doc, ref)
            if isinstance(target, dict):
                ref_props, ref_req = collect_composed_object_properties(
                    root_doc,
                    target,
                    _seen_ids=next_ids,
                    _seen_refs=_seen_refs | {ref},
                    max_depth=max_depth - 1,
                )
                merged_props.update(ref_props)
                merged_req.extend(ref_req)

    props = schema.get("properties")
    if isinstance(props, dict):
        for k, v in props.items():
            merged_props[str(k)] = v

    raw_req = schema.get("required")
    if isinstance(raw_req, list):
        for r in raw_req:
            if isinstance(r, str) and r:
                merged_req.append(r)

    all_of = schema.get("allOf")
    if isinstance(all_of, list):
        for branch in all_of:
            b_props, b_req = collect_composed_object_properties(
                root_doc,
                branch,
                _seen_ids=next_ids,
                _seen_refs=_seen_refs,
                max_depth=max_depth - 1,
            )
            merged_props.update(b_props)
            merged_req.extend(b_req)

    for union_key in ("oneOf", "anyOf"):
        branches = schema.get(union_key)
        if isinstance(branches, list):
            for branch in branches:
                b_props, _ = collect_composed_object_properties(
                    root_doc,
                    branch,
                    _seen_ids=next_ids,
                    _seen_refs=_seen_refs,
                    max_depth=max_depth - 1,
                )
                merged_props.update(b_props)

    return merged_props, list(dict.fromkeys(merged_req))


_HTTP_VERBS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE"})
_EXPRESS_OPT_PARAM_RE = re.compile(r"/[:][A-Za-z_][A-Za-z0-9_]*(?:\([^/)]*\))?$")
_REST_ROUTE_PATH_RE = re.compile(r"/[A-Za-z0-9._~/{}:,<>\[\]()\\+*?-]*")
_OPENAPI_ROUTE_PATH_RE = re.compile(r"/[A-Za-z0-9._~/{}:?-]*")


def has_bare_route_wildcard(raw_path: str) -> bool:
    """Return True when ``raw_path`` contains ``*`` or ``...`` outside parameter delimiters ``{}``, ``[]``, ``()``."""
    brace_d = bracket_d = paren_d = 0
    n = len(raw_path)
    i = 0
    while i < n:
        ch = raw_path[i]
        if ch == "{":
            brace_d += 1
        elif ch == "}" and brace_d > 0:
            brace_d -= 1
        elif ch == "[":
            bracket_d += 1
        elif ch == "]" and bracket_d > 0:
            bracket_d -= 1
        elif ch == "(":
            paren_d += 1
        elif ch == ")" and paren_d > 0:
            paren_d -= 1
        elif brace_d == 0 and bracket_d == 0 and paren_d == 0 and (ch == "*" or raw_path[i : i + 3] == "..."):
            return True
        i += 1
    return False


def strip_route_query_string(raw_path: str) -> str:
    """Strip trailing ``?query`` / ``#fragment`` while preserving ASP.NET ``{id?}`` and Express ``:id?/subpath``."""
    brace_depth = angle_depth = bracket_depth = paren_depth = 0
    n = len(raw_path)
    for i, ch in enumerate(raw_path):
        if ch == "{":
            brace_depth += 1
        elif ch == "}" and brace_depth > 0:
            brace_depth -= 1
        elif ch == "<":
            angle_depth += 1
        elif ch == ">" and angle_depth > 0:
            angle_depth -= 1
        elif ch == "[":
            bracket_depth += 1
        elif ch == "]" and bracket_depth > 0:
            bracket_depth -= 1
        elif ch == "(":
            paren_depth += 1
        elif ch == ")" and paren_depth > 0:
            paren_depth -= 1
        elif brace_depth == 0 and angle_depth == 0 and bracket_depth == 0 and paren_depth == 0:
            if ch == "#":
                return raw_path[:i]
            if ch == "?":
                is_express_opt = bool(
                    _EXPRESS_OPT_PARAM_RE.search(raw_path[:i]) and (i + 1 == n or raw_path[i + 1] in "/?#")
                )
                if not is_express_opt:
                    return raw_path[:i]
    return raw_path


def is_multi_verb_backtick_match(raw_backtick: str, path_group: str) -> bool:
    """Return True if a backtick match like `` `GET / POST` `` is a multi-verb separator rather than a ``GET /`` route."""
    if path_group != "/":
        return False
    inner = raw_backtick[1:-1].strip()
    if not re.fullmatch(r"[A-Za-z,\s/]+", inner):
        return False
    verbs = re.findall(r"[A-Za-z]+", inner)
    return len(verbs) >= 2 and all(w.upper() in _HTTP_VERBS for w in verbs)


def _has_comma_outside_delimiters(path: str) -> bool:
    brace_d = paren_d = 0
    for ch in path:
        if ch == "{":
            brace_d += 1
        elif ch == "}" and brace_d > 0:
            brace_d -= 1
        elif ch == "(":
            paren_d += 1
        elif ch == ")" and paren_d > 0:
            paren_d -= 1
        elif ch == "," and brace_d == 0 and paren_d == 0:
            return True
    return False


def extract_route_path_from_token(raw_token: str, *, allow_brackets: bool = True) -> str | None:
    """Validate a single non-whitespace route token and return its query-stripped path, or None."""
    if not raw_token or not raw_token.startswith("/") or any(c.isspace() for c in raw_token):
        return None
    stripped = strip_route_query_string(raw_token)
    pat = _REST_ROUTE_PATH_RE if allow_brackets else _OPENAPI_ROUTE_PATH_RE
    if not pat.fullmatch(stripped):
        return None
    if "," in stripped and _has_comma_outside_delimiters(stripped):
        return None
    return stripped


_XML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_JS_REGEX_PREFIX_KEYWORDS = frozenset(
    {"return", "typeof", "void", "delete", "throw", "in", "of", "case", "yield", "await", "new", "else", "do"}
)


def decode_xml_probe_without_comments(raw_bytes: bytes) -> str:
    """Decode XML bytes (supporting BOM and BOM-less UTF-16LE/BE plus UTF-8) and strip ``<!-- ... -->`` comments."""
    if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw_bytes.decode("utf-16", errors="replace")
    elif raw_bytes.startswith(b"<\x00") or (
        len(raw_bytes) >= 4 and raw_bytes[0] != 0 and raw_bytes[1] == 0 and raw_bytes[3] == 0
    ):
        text = raw_bytes.decode("utf-16-le", errors="replace")
    elif raw_bytes.startswith(b"\x00<") or (
        len(raw_bytes) >= 4 and raw_bytes[0] == 0 and raw_bytes[1] != 0 and raw_bytes[2] == 0
    ):
        text = raw_bytes.decode("utf-16-be", errors="replace")
    else:
        text = raw_bytes.decode("utf-8", errors="replace")
    return _XML_COMMENT_RE.sub("", text)


def try_scan_js_regex_literal(text: str, i: int, out: list[str]) -> int:
    """If ``text[i] == '/'`` starts a JS/TS regex literal (e.g. ``/[//]/g``), return its end index, else ``-1``."""
    n = len(text)
    if i + 1 >= n or text[i] != "/" or text[i + 1] in ("/", "*"):
        return -1
    # Inspect the last non-whitespace char/token emitted into `out`
    prev_ch = ""
    tail_chars: list[str] = []
    done = False
    for chunk in reversed(out):
        for ch in reversed(chunk):
            if not prev_ch:
                if ch in " \t\r\n":
                    continue
                prev_ch = ch
                if not (ch.isalnum() or ch in ("_", "$")):
                    done = True
                    break
                tail_chars.append(ch)
            elif ch.isalnum() or ch in ("_", "$"):
                tail_chars.append(ch)
            else:
                done = True
                break
        if done or (tail_chars and len(tail_chars) > 12):
            break
    if prev_ch:
        if prev_ch.isalnum() or prev_ch in ("_", "$"):
            word = "".join(reversed(tail_chars))
            if word not in _JS_REGEX_PREFIX_KEYWORDS:
                return -1
        elif prev_ch in (")", "]", '"', "'", "`"):
            return -1
    j = i + 1
    in_class = False
    while j < n:
        c = text[j]
        if c in ("\r", "\n"):
            return -1
        if c == "\\" and j + 1 < n:
            if text[j + 1] in ("\r", "\n"):
                return -1
            j += 2
            continue
        if c == "[" and not in_class:
            in_class = True
        elif c == "]" and in_class:
            in_class = False
        elif c == "/" and not in_class:
            j += 1
            while j < n and text[j].isalpha():
                j += 1
            return j
        j += 1
    return -1
