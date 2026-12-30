"""Structural member summary dispatch and frontend design-token/UI-contract diffing (CMP-AST-DIFF-CLASSIFIER)."""

from __future__ import annotations

import re
from pathlib import Path

from eidos.core.index.ast.lexers import (
    _extract_sfc_script_blocks,
    blank_comments_outside_strings,
    parse_sg_root,
)
from eidos.core.index.ast.signatures import _extract_sg_node_name
from eidos.core.index.ast.visibility import _extract_ts_exported_names
from eidos.core.index.languages.base import clean_member_text, parse_tree_root
from eidos.core.index.languages.python import (
    PY_DATACLASS_DECO_RE,
    PY_ENUM_BASE_NAMES,
    PY_FIELD_BASE_NAMES,
)
from eidos.core.index.languages.registry import get_language_adapter

__all__ = [
    "DESIGN_EXTS",
    "STYLE_EXTS",
    "UI_COMPONENT_EXTS",
    "classify_design_changes",
]

_clean_member_text = clean_member_text
_parse_diff_root = parse_tree_root
_PY_DATACLASS_DECO_RE = PY_DATACLASS_DECO_RE
_PY_ENUM_BASE_NAMES = PY_ENUM_BASE_NAMES
_PY_FIELD_BASE_NAMES = PY_FIELD_BASE_NAMES


def _extract_structural_member_summaries(content: str, suffix: str) -> dict[tuple[str, str, str], str]:
    """Extract normalized public enum members and struct/dataclass/TypedDict/TS class fields for structural diffing (C17)."""
    adapter = get_language_adapter(suffix)
    if adapter is None:
        return {}
    return adapter.extract_structural_members(content, suffix)


# ---------------------------------------------------------------------------
# Design-structural change classification (DLT-2026-030)
# ---------------------------------------------------------------------------

STYLE_EXTS = {".css", ".scss", ".sass", ".less"}
UI_COMPONENT_EXTS = {".tsx", ".jsx", ".vue", ".svelte", ".ts", ".js", ".html"}
DESIGN_EXTS = STYLE_EXTS | UI_COMPONENT_EXTS

_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_AT_TOKEN_BLOCK_RE = re.compile(r"@(theme|keyframes|font-face)\b([^{]*)\{", re.IGNORECASE)
_ROUTE_RE = re.compile(r"""\bpath\s*[:=]\s*\{?\s*["'`]([^"'`]+)["'`]""")
_SVELTE_PROP_RE = re.compile(r"\bexport\s+let\s+([A-Za-z_$][\w$]*)")
_VUE_PROPS_START_RE = re.compile(r"\bdefineProps\b")


def _strip_css_and_preproc_comments(content: str, *, allow_line_comments: bool = True) -> str:
    """Strip /* ... */ and (in SCSS/Less/Sass) // ... comments outside quoted strings and url(...) expressions."""
    out: list[str] = []
    i = 0
    n = len(content)
    in_q: str | None = None
    while i < n:
        ch = content[i]
        if in_q is not None:
            if ch == "\\" and i + 1 < n:
                out.append(content[i : i + 2])
                i += 2
                continue
            out.append(ch)
            if ch == in_q:
                in_q = None
            i += 1
            continue
        if ch in ('"', "'"):
            in_q = ch
            out.append(ch)
            i += 1
            continue
        if (
            ch in ("u", "U")
            and content[i : i + 4].lower() == "url("
            and (i == 0 or not (content[i - 1].isalnum() or content[i - 1] in ("_", "-")))
        ):
            out.append(content[i : i + 4])
            i += 4
            url_q: str | None = None
            saw_unquoted_url = False
            while i < n:
                uch = content[i]
                if url_q is not None:
                    if uch == "\\" and i + 1 < n:
                        out.append(content[i : i + 2])
                        i += 2
                        continue
                    out.append(uch)
                    if uch == url_q:
                        url_q = None
                    i += 1
                    continue
                if uch == "\\" and i + 1 < n:
                    saw_unquoted_url = True
                    out.append(content[i : i + 2])
                    i += 2
                    continue
                if not saw_unquoted_url and uch == "/" and i + 1 < n and content[i + 1] == "*":
                    end_c = content.find("*/", i + 2)
                    i = (end_c + 2) if end_c != -1 else n
                    out.append(" ")
                    continue
                if uch in ('"', "'"):
                    url_q = uch
                    out.append(uch)
                    i += 1
                    continue
                if not uch.isspace() and uch != ")":
                    saw_unquoted_url = True
                out.append(uch)
                i += 1
                if uch == ")":
                    break
            continue
        if ch == "/" and i + 1 < n:
            if content[i + 1] == "*":
                end_c = content.find("*/", i + 2)
                i = (end_c + 2) if end_c != -1 else n
                out.append(" ")
                continue
            if allow_line_comments and content[i + 1] == "/":
                end_nl = content.find("\n", i + 2)
                if end_nl == -1:
                    break
                out.append("\n")
                i = end_nl + 1
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _strip_html_and_script_comments(content: str, suffix: str) -> str:
    """Strip HTML comments and JS/TS comments outside string literals for UI contract extraction."""
    if suffix == ".html":
        return re.sub(r"<!--.*?-->", " ", content, flags=re.DOTALL)
    if suffix in (".vue", ".svelte"):
        no_html_cmt = re.sub(r"<!--.*?-->", " ", content, flags=re.DOTALL)
        return blank_comments_outside_strings(no_html_cmt, ".tsx")
    return blank_comments_outside_strings(content, suffix)


def _extract_vue_define_props(content: str) -> list[tuple[str, str]]:
    """Extract (type_arg, runtime_arg) pairs from Vue 3 defineProps<...>(...) calls with balanced delimiters."""
    results: list[tuple[str, str]] = []
    n = len(content)
    for m in _VUE_PROPS_START_RE.finditer(content):
        i = m.end()
        while i < n and content[i].isspace():
            i += 1
        type_arg = ""
        if i < n and content[i] == "<":
            depth = 0
            start = i + 1
            in_q: str | None = None
            esc = False
            while i < n:
                ch = content[i]
                if esc:
                    esc = False
                elif in_q is not None:
                    if ch == "\\":
                        esc = True
                    elif ch == in_q:
                        in_q = None
                elif ch == "/" and i + 1 < n and content[i + 1] == "*":
                    end_c = content.find("*/", i + 2)
                    i = (end_c + 2) if end_c != -1 else n
                    continue
                elif ch == "/" and i + 1 < n and content[i + 1] == "/":
                    end_nl = content.find("\n", i + 2)
                    i = (end_nl + 1) if end_nl != -1 else n
                    continue
                elif ch in ("'", '"', "`"):
                    in_q = ch
                elif ch == "<":
                    depth += 1
                elif ch == ">" and (i == 0 or content[i - 1] != "="):
                    depth -= 1
                    if depth == 0:
                        type_arg = content[start:i]
                        i += 1
                        break
                i += 1
            while i < n and content[i].isspace():
                i += 1
        if i < n and content[i] == "(":
            depth = 0
            start = i + 1
            in_q = None
            esc = False
            while i < n:
                ch = content[i]
                if esc:
                    esc = False
                elif in_q is not None:
                    if ch == "\\":
                        esc = True
                    elif ch == in_q:
                        in_q = None
                elif ch == "/" and i + 1 < n and content[i + 1] == "*":
                    end_c = content.find("*/", i + 2)
                    i = (end_c + 2) if end_c != -1 else n
                    continue
                elif ch == "/" and i + 1 < n and content[i + 1] == "/":
                    end_nl = content.find("\n", i + 2)
                    i = (end_nl + 1) if end_nl != -1 else n
                    continue
                elif ch in ("'", '"', "`"):
                    in_q = ch
                elif ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        results.append((type_arg, content[start:i]))
                        break
                i += 1
    return results


def _balanced_block(content: str, open_idx: int) -> str:
    """Return the text of a brace-balanced block starting at content[open_idx] == '{', ignoring quoted braces."""
    depth = 0
    in_q: str | None = None
    i = open_idx
    n = len(content)
    while i < n:
        ch = content[i]
        if in_q is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == in_q:
                in_q = None
        elif ch in ('"', "'"):
            in_q = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return content[open_idx : i + 1]
        i += 1
    return content[open_idx:]


def _normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


_CSS_CUSTOM_PROP_DECL_RE = re.compile(r"(--[A-Za-z0-9_-]+)\s*:")
_PREPROC_VAR_DECL_RE = re.compile(r"^[ \t]*([$@][A-Za-z0-9_-]+)\s*:", re.MULTILINE)


def _scan_style_value(
    clean: str,
    start: int,
    *,
    stop_on_newline: bool = False,
    require_semicolon: bool = False,
) -> tuple[str, int] | None:
    """Scan a CSS/preprocessor declaration value respecting quotes, parentheses, and #{...}/@{...} interpolations."""
    n = len(clean)
    i = start
    in_q: str | None = None
    paren_depth = 0
    interp_depth = 0
    while i < n:
        ch = clean[i]
        if in_q is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == in_q:
                in_q = None
            i += 1
            continue
        if ch in ('"', "'"):
            in_q = ch
            i += 1
            continue
        if ch in ("#", "@") and i + 1 < n and clean[i + 1] == "{":
            interp_depth += 1
            i += 2
            continue
        if ch == "}" and interp_depth > 0:
            interp_depth -= 1
            i += 1
            continue
        if ch == "(":
            paren_depth += 1
            i += 1
            continue
        if ch == ")":
            if paren_depth > 0:
                paren_depth -= 1
            i += 1
            continue
        if paren_depth == 0 and interp_depth == 0:
            if ch == ";":
                return clean[start:i], i + 1
            if ch in ("{", "}"):
                return None if require_semicolon else (clean[start:i], i)
            if stop_on_newline and ch in ("\r", "\n"):
                return clean[start:i], i
        i += 1
    if require_semicolon:
        return None
    return clean[start:n], n


def _extract_css_custom_props(clean: str, *, indented_sass: bool = False) -> list[tuple[str, str]]:
    """Extract ``(--prop, value)`` declarations outside quoted strings and parentheses."""
    out: list[tuple[str, str]] = []
    n = len(clean)
    i = 0
    in_q: str | None = None
    paren_depth = 0
    while i < n:
        ch = clean[i]
        if in_q is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == in_q:
                in_q = None
            i += 1
            continue
        if ch in ('"', "'"):
            in_q = ch
            i += 1
            continue
        if ch == "(":
            paren_depth += 1
            i += 1
            continue
        if ch == ")":
            if paren_depth > 0:
                paren_depth -= 1
            i += 1
            continue
        if paren_depth == 0 and ch == "-" and i + 1 < n and clean[i + 1] == "-":
            m = _CSS_CUSTOM_PROP_DECL_RE.match(clean, i)
            if m is not None and (i == 0 or not (clean[i - 1].isalnum() or clean[i - 1] in ("_", "-"))):
                scanned = _scan_style_value(clean, m.end(), stop_on_newline=indented_sass)
                if scanned is not None:
                    val, next_i = scanned
                    norm_val = _normalize_ws(val)
                    if norm_val:
                        out.append((m.group(1), norm_val))
                    i = next_i
                    continue
        i += 1
    return out


def _extract_preproc_vars(clean: str, *, indented_sass: bool = False) -> list[tuple[str, str]]:
    """Extract ``($var/@var, value)`` declarations supporting indented ``.sass`` and data-URI semicolons."""
    out: list[tuple[str, str]] = []
    for m in _PREPROC_VAR_DECL_RE.finditer(clean):
        scanned = _scan_style_value(
            clean,
            m.end(),
            stop_on_newline=indented_sass,
            require_semicolon=not indented_sass,
        )
        if scanned is None:
            continue
        val, _ = scanned
        norm_val = _normalize_ws(val)
        if norm_val:
            out.append((m.group(1), norm_val))
    return out


def _extract_style_tokens(content: str, *, suffix: str = "") -> set[str]:
    """Extract design-token declarations from a stylesheet (custom props, preprocessor vars, @theme/@keyframes/@font-face)."""
    clean = _strip_css_and_preproc_comments(content, allow_line_comments=(suffix != ".css"))
    indented_sass = suffix == ".sass"
    tokens: set[str] = set()
    for name, value in _extract_css_custom_props(clean, indented_sass=indented_sass):
        tokens.add(f"prop:{name}={value}")
    for name, value in _extract_preproc_vars(clean, indented_sass=indented_sass):
        tokens.add(f"var:{name}={value}")
    for m in _AT_TOKEN_BLOCK_RE.finditer(clean):
        brace_idx = clean.find("{", m.end() - 1)
        block = _balanced_block(clean, brace_idx)
        tokens.add(f"at:{m.group(1).lower()}:{_normalize_ws(m.group(2))}:{_normalize_ws(block)}")
    return tokens


def _extract_ui_contract(content: str, suffix: str) -> dict[str, set[str]]:
    """Extract the public UI contract surface: exported names, *Props shapes, routes, and framework props."""
    exports: set[str] = set()
    props: set[str] = set()
    blocks = _extract_sfc_script_blocks(content) if suffix in (".vue", ".svelte") else [(content, 0)]
    ts_lang = (
        "tsx"
        if suffix in (".tsx", ".jsx", ".vue", ".svelte")
        else ("typescript" if suffix in (".ts", ".mts", ".cts") else "javascript")
    )
    if suffix != ".html":
        for block_text, _ in blocks:
            try:
                ts_root = parse_sg_root(block_text, ts_lang).root()
            except (RuntimeError, ValueError):
                continue
            exports.update(
                _extract_ts_exported_names(block_text, ts_root=ts_root, lang=ts_lang, include_local_names=False)
            )
            if ts_lang != "javascript":
                for k in ("interface_declaration", "type_alias_declaration"):
                    for decl in ts_root.find_all(kind=k):
                        pname = _extract_sg_node_name(decl, ts_lang)
                        if pname and pname.endswith("Props"):
                            body_node = decl.field("body") or decl.field("value")
                            if body_node is not None:
                                body_no_cmt = blank_comments_outside_strings(body_node.text(), ".ts")
                                props.add(f"{pname}:{_normalize_ws(body_no_cmt)}")

    comment_free = _strip_html_and_script_comments(content, suffix)
    routes = set(_ROUTE_RE.findall(comment_free))
    framework_props: set[str] = set()
    if suffix == ".svelte":
        for block_text, _ in blocks:
            blk_clean = blank_comments_outside_strings(block_text, ".tsx")
            framework_props.update(_SVELTE_PROP_RE.findall(blk_clean))
    if suffix == ".vue":
        for block_text, _ in blocks:
            blk_clean = blank_comments_outside_strings(block_text, ".tsx")
            for type_arg, runtime_arg in _extract_vue_define_props(blk_clean):
                framework_props.add(_normalize_ws(f"{type_arg}|{runtime_arg}"))

    return {"exports": exports, "props": props, "routes": routes, "framework_props": framework_props}


def classify_design_changes(
    old_content: str | None,
    new_content: str | None,
    file_path: Path | str,
) -> tuple[str, list[str]]:
    """Classify a frontend/styling diff into a design-drift category (DLT-2026-030).

    Returns (category, reasons) where category is one of:
    - ``"none"``: not a frontend/styling file.
    - ``"token"``: design token mutation (CSS custom properties, preprocessor variables,
      ``@theme`` / ``@keyframes`` / ``@font-face`` blocks, or token/theme module edits).
    - ``"ui_contract"``: exported UI component, ``*Props`` shape, route, or framework prop changes.
    - ``"body_only"``: internal layout tweaks or component internals with no token/contract impact.
    """
    p = Path(file_path)
    suffix = p.suffix.lower()
    if suffix not in DESIGN_EXTS:
        return "none", []

    is_style = suffix in STYLE_EXTS
    if old_content is None or new_content is None:
        verb = "added" if old_content is None else "deleted"
        return ("token" if is_style else "ui_contract"), [f"{verb} file '{p.name}'"]
    if old_content == new_content:
        return "body_only", []

    if is_style:
        old_t = _extract_style_tokens(old_content, suffix=suffix)
        new_t = _extract_style_tokens(new_content, suffix=suffix)
        if old_t != new_t:
            changed = sorted({t.split("=", 1)[0] for t in (old_t ^ new_t)})
            return "token", [f"design token declarations changed: {', '.join(changed[:5])}"]
        return "body_only", []

    # Token / theme modules in TS/JS (e.g. md3-tokens.ts, theme.ts): any substantive (non-comment) edit is a token change.
    stem = p.stem.lower()
    if suffix in (".ts", ".js") and ("token" in stem or "theme" in stem):
        old_clean = _normalize_ws(_strip_html_and_script_comments(old_content, suffix))
        new_clean = _normalize_ws(_strip_html_and_script_comments(new_content, suffix))
        if old_clean != new_clean:
            return "token", [f"token/theme module '{p.name}' modified"]
        return "body_only", []

    old_c, new_c = _extract_ui_contract(old_content, suffix), _extract_ui_contract(new_content, suffix)
    reasons: list[str] = []
    for key, label in (
        ("exports", "exported UI symbols"),
        ("props", "component Props contracts"),
        ("routes", "route definitions"),
        ("framework_props", "framework component props"),
    ):
        if old_c[key] != new_c[key]:
            diff = sorted({x.split(":", 1)[0] for x in (old_c[key] ^ new_c[key])})
            reasons.append(f"{label} changed: {', '.join(diff[:5])}")
    if reasons:
        return "ui_contract", reasons
    return "body_only", []
