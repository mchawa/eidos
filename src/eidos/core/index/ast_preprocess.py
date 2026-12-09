"""AST data models, source preprocessing (comment/macro/SFC normalization), and symbol visibility helpers (CMP-AST-SYMBOL-INDEXER)."""

from __future__ import annotations

import ast
import inspect
import re
from bisect import bisect_left
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ast_grep_py import SgRoot

INVARIANT_PATTERN = re.compile(r"(?<![A-Z0-9_-])(INV-[A-Z0-9]+(?:-[A-Z0-9]+)*)(?![A-Z0-9_]|-[A-Z0-9])")
POLICY_PATTERN = re.compile(r"(?<![A-Z0-9_-])(POL-[A-Z0-9]+(?:-[A-Z0-9]+)*)(?![A-Z0-9_]|-[A-Z0-9])")
INV_OR_POL_TOKEN_RE = re.compile(r"(?<![A-Z0-9_-])((?:INV|POL)-[A-Z0-9]+(?:-[A-Z0-9]+)*)(?![A-Z0-9_]|-[A-Z0-9])")
_RUST_TEST_ATTR_RE = re.compile(r"#\[\s*(?:[A-Za-z_][A-Za-z0-9_]*\s*::\s*)*(?:test|rstest|test_case)\b")
_SCRIPT_BLOCK_RE = re.compile(r"<script\b[^>]*>(.*?)</script>", re.DOTALL | re.IGNORECASE)
_RUST_LIFETIME_AT_START_RE = re.compile(r"^'[A-Za-z_][A-Za-z0-9_]*(?![A-Za-z0-9_'-])")
_CPP_EXPORT_MACRO_TOKEN_RE = re.compile(
    r"\b(?:"
    r"[A-Z_][A-Z0-9_]*_(?:API|EXPORT|EXPORTS|IMPORT|PUBLIC|LOCAL|DLL|VISIBLE|HIDDEN|CALL|CDECL|STDCALL|FASTCALL|VECTORCALL|FORCEINLINE|NOINLINE|INLINE|DEPRECATED|NODISCARD|NORETURN|ATTR)"
    r"|(?:API|EXPORT|DLL|VKAPI)_[A-Z0-9_]+"
    r"|DLL(?:EXPORT|IMPORT)|APIENTRY|WINGDIAPI|CALLBACK|WINAPI|FORCEINLINE|NOINLINE"
    r")\b(?:[ \t]*\([^()\n]*\))?(?=\s+[A-Za-z_~*:&\[])"
)
_CPP_TYPE_MACRO_HEADER_RE = re.compile(
    r"\b(?P<kw>class|struct|union|enum(?:\s+(?:class|struct))?)"
    r"(?P<mid>(?:\s+(?:[A-Z_][A-Z0-9_]*(?:[ \t]*\([^()\n]*\))?|\[\[[^\]\n]*\]\]|__declspec[ \t]*\([^()\n]*\)|alignas[ \t]*\([^()\n]*\)))+)"
    r"(?P<tail>\s+[A-Za-z_][A-Za-z0-9_]*\s*(?:final\b|<|:|\{|;))"
)
_CPP_UPPER_MACRO_IN_MID_RE = re.compile(r"\b[A-Z_][A-Z0-9_]*\b(?:[ \t]*\([^()\n]*\))?")


def _blank_span_preserving_newlines(m: re.Match[str]) -> str:
    txt = m.group(0)
    if "\n" not in txt and "\r" not in txt:
        return " " * (m.end() - m.start())
    return "".join(ch if ch in ("\n", "\r") else " " for ch in txt)


def _blank_cpp_export_macros(content: str) -> str:
    """Blank C/C++ declaration export/visibility macros with equal-length spaces to preserve AST line/column offsets."""
    res = _CPP_EXPORT_MACRO_TOKEN_RE.sub(_blank_span_preserving_newlines, content)

    def _replace_type_hdr(m: re.Match[str]) -> str:
        kw = m.group("kw")
        mid = m.group("mid")
        tail = m.group("tail")
        blanked_mid = _CPP_UPPER_MACRO_IN_MID_RE.sub(_blank_span_preserving_newlines, mid)
        return f"{kw}{blanked_mid}{tail}"

    return _CPP_TYPE_MACRO_HEADER_RE.sub(_replace_type_hdr, res)


def _extract_sfc_script_blocks(content: str) -> list[tuple[str, int]]:
    """Extract (script_body, line_offset_0based) blocks from a .vue or .svelte single-file component."""
    blocks = [(m.group(1), content[: m.start(1)].count("\n")) for m in _SCRIPT_BLOCK_RE.finditer(content)]
    return blocks if blocks else [(content, 0)]


_JS_REGEX_EXTS = frozenset({".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts", ".vue", ".svelte"})
_JS_REGEX_PREV_KEYWORDS = frozenset(
    {"return", "case", "throw", "typeof", "void", "delete", "in", "instanceof", "of", "await", "yield", "else", "do"}
)
_JS_REGEX_PREV_PUNCT = frozenset("=([,{;:!?&|+-*~^%<>")


def _looks_like_rust_lifetime_at(text: str, pos: int, *, strict_ext: bool = False) -> bool:
    """Return True when ``text[pos:]`` is a Rust lifetime (e.g. ``'a``, ``'static``) rather than a quoted string."""
    m = _RUST_LIFETIME_AT_START_RE.match(text[pos : pos + 64])
    if m is None:
        return False
    after = pos + m.end()
    if text.startswith("://", after):
        return False
    if strict_ext:
        return True
    j = pos - 1
    while j >= 0 and text[j] in (" ", "\t"):
        j -= 1
    if j >= 0:
        prev_ch = text[j]
        if prev_ch in ("&", "<", ",", "+"):
            return True
        if prev_ch.isalnum() or prev_ch == "_":
            w_end = j + 1
            while j >= 0 and (text[j].isalnum() or text[j] == "_"):
                j -= 1
            if text[j + 1 : w_end] in ("mut", "for", "where", "impl", "dyn"):
                return True
        elif prev_ch == ":":
            nl = text.find("\n", after)
            rest = text[after:] if nl == -1 else text[after:nl]
            return "'" not in rest
    nl = text.find("\n", after)
    rest = text[after:] if nl == -1 else text[after:nl]
    return "'" not in rest


def _skip_rust_raw_string(text: str, pos: int) -> int:
    """If ``text[pos:]`` starts a Rust raw string (``r"..."``, ``r#"..."#``, ``br#"..."#``, ``cr#"..."#``), return index past closing delimiter, else ``-1``."""
    n = len(text)
    if pos < 0 or pos >= n:
        return -1
    if pos > 0 and (text[pos - 1].isalnum() or text[pos - 1] == "_"):
        return -1
    ch = text[pos]
    j = pos
    if ch in ("b", "c") and pos + 1 < n and text[pos + 1] == "r":
        j = pos + 2
    elif ch == "r":
        j = pos + 1
    else:
        return -1
    hashes = 0
    while j < n and text[j] == "#":
        hashes += 1
        j += 1
    if j >= n or text[j] != '"':
        return -1
    closing = '"' + ("#" * hashes)
    end = text.find(closing, j + 1)
    return n if end == -1 else end + len(closing)


def _skip_js_regex_literal(text: str, pos: int) -> int:
    """If ``text[pos] == '/'`` starts a JS/TS regex literal (not division or comment), return index past flags, else ``-1``."""
    n = len(text)
    if pos < 0 or pos + 1 >= n or text[pos] != "/" or text[pos + 1] in ("/", "*"):
        return -1
    j = pos - 1
    while j >= 0 and text[j] in (" ", "\t", "\r", "\n"):
        j -= 1
    if j >= 0:
        prev_ch = text[j]
        # Reject JSX closing tags (`</div>`, `</>`) and postfix/prefix `++` / `--` before division.
        if prev_ch == "<" and j == pos - 1:
            return -1
        if prev_ch in ("+", "-") and j > 0 and text[j - 1] == prev_ch:
            return -1
        if prev_ch not in _JS_REGEX_PREV_PUNCT:
            if prev_ch.isalnum() or prev_ch in ("_", "$"):
                w_end = j + 1
                while j >= 0 and (text[j].isalnum() or text[j] in ("_", "$")):
                    j -= 1
                if text[j + 1 : w_end] not in _JS_REGEX_PREV_KEYWORDS:
                    return -1
            else:
                return -1
    i = pos + 1
    in_class = False
    while i < n:
        c = text[i]
        if c in ("\n", "\r"):
            return -1
        if c == "\\":
            i += 2
            continue
        if c == "[":
            in_class = True
        elif c == "]" and in_class:
            in_class = False
        elif c == "/" and not in_class:
            i += 1
            while i < n and text[i].isalpha():
                i += 1
            return i
        i += 1
    return -1


def _find_body_brace_outside_parens(text: str, *, allow_rust_lifetimes: bool = False) -> int:
    """Return index of first '{' at paren_depth == 0 (outside parentheses, angle brackets, and quotes), or -1."""
    if "{" not in text:
        return -1
    paren_depth = 0
    angle_depth = 0
    in_quote: str | None = None
    escaped = False
    for idx, ch in enumerate(text):
        if escaped:
            escaped = False
            continue
        if ch == "\\":
            escaped = True
            continue
        if in_quote is not None:
            if ch == in_quote:
                in_quote = None
            continue
        if ch in ("'", '"', "`"):
            # Do not treat Rust lifetime annotations (e.g. <'a>, &'a str) as opening a single-quoted string
            if ch == "'" and _looks_like_rust_lifetime_at(text, idx, strict_ext=allow_rust_lifetimes):
                continue
            in_quote = ch
            continue
        if ch == "(":
            paren_depth += 1
        elif ch == ")" and paren_depth > 0:
            paren_depth -= 1
        elif ch == "<":
            angle_depth += 1
        elif ch == ">" and angle_depth > 0:
            if idx == 0 or text[idx - 1] != "=":
                angle_depth -= 1
        elif ch == "{" and paren_depth == 0 and angle_depth == 0:
            return idx
    return -1


_DECL_KEYWORD_RE = re.compile(r"\b(?:class|interface|struct|enum|trait|type|function|func|fn|fun|def)\b")
_TS_TYPE_ALIAS_HEAD_RE = re.compile(r"^(?:export\s+)?(?:declare\s+)?type\s+[A-Za-z_$][\w$]*")
_PY_DEF_HEAD_RE = re.compile(r"^(?:async\s+)?def\b")
_PY_CLASS_HEAD_RE = re.compile(r"^class\b")


def _is_inline_type_brace(before_brace: str) -> bool:
    """Return True when ``before_brace`` introduces a TS inline object type rather than a function/arrow body."""
    if ")" not in before_brace:
        return False
    if before_brace.endswith((":", "|", "&")):
        return True
    if not before_brace.endswith("=>"):
        return False
    pre_arrow = before_brace[:-2].rstrip()
    if not pre_arrow.endswith(")"):
        return False
    depth = 0
    for idx in range(len(pre_arrow) - 1, -1, -1):
        ch = pre_arrow[idx]
        if ch == ")":
            depth += 1
        elif ch == "(":
            depth -= 1
            if depth == 0:
                before_params = pre_arrow[:idx].rstrip()
                if before_params.endswith(">"):
                    adepth = 0
                    for gidx in range(len(before_params) - 1, -1, -1):
                        gch = before_params[gidx]
                        if gch == ">":
                            adepth += 1
                        elif gch == "<":
                            adepth -= 1
                            if adepth == 0:
                                before_params = before_params[:gidx].rstrip()
                                break
                return before_params.endswith((":", "|", "&")) and ")" in before_params
    return False


def _find_decl_body_brace(header: str) -> tuple[int, bool]:
    """Locate the actual declaration body ``{`` in ``header``, skipping TS inline object return types ``): { ... }``.

    Returns ``(body_brace_idx, in_unclosed_type_brace)``.
    """
    brace_idx = _find_body_brace_outside_parens(header)
    while brace_idx != -1:
        before_brace = header[:brace_idx].rstrip()
        if _is_inline_type_brace(before_brace):
            depth = 0
            j = brace_idx
            in_q: str | None = None
            esc = False
            n = len(header)
            while j < n:
                ch = header[j]
                if esc:
                    esc = False
                elif in_q is not None:
                    if ch == "\\":
                        esc = True
                    elif ch == in_q:
                        in_q = None
                elif ch in ("'", '"', "`"):
                    in_q = ch
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            if depth > 0:
                return -1, True
            rel_next = _find_body_brace_outside_parens(header[j + 1 :]) if j + 1 < n else -1
            if rel_next == -1:
                return -1, False
            brace_idx = j + 1 + rel_next
            continue
        return brace_idx, False
    return -1, False


def _looks_like_python_colon_header(cur_header: str, remaining_lines: list[str], lang: str) -> bool:
    """Return True when a line-ending ``:`` starts a Python suite rather than C++/C#/Kotlin/Swift inheritance."""
    if lang:
        return lang == "python"
    decl_head = _strip_leading_decorators_from_signature(cur_header).lstrip()
    if _PY_DEF_HEAD_RE.match(decl_head):
        return True
    if not _PY_CLASS_HEAD_RE.match(decl_head):
        return False
    for raw_ln in remaining_lines:
        nxt = raw_ln.strip()
        if not nxt or nxt.startswith(("#", "//", "/*", "*", "*/")):
            continue
        if nxt.startswith(("def ", "async def ", "class ", '"""', "'''", "@", "pass", "...")):
            return True
        if "=" in nxt:
            return True
        return not (
            "{" in nxt or nxt.endswith(",") or nxt.startswith(("public ", "private ", "protected ", "virtual "))
        )
    return True


def _extract_header_signature(node_text: str, *, lang: str = "") -> str:
    """Extract normalized declaration header signature (before body block)."""
    first_lines: list[str] = []
    paren_depth = 0
    in_block_comment = False
    has_brace = False
    head_slice = node_text[:2048] if len(node_text) > 2048 else node_text
    is_ts_type_alias = bool(_TS_TYPE_ALIAS_HEAD_RE.match(head_slice.lstrip()))
    raw_lines = head_slice.splitlines()
    broke_on_python_colon = False
    is_python_lang = lang == "python"
    for line_idx, line in enumerate(raw_lines):
        stripped = line.strip()
        if not stripped:
            continue
        if in_block_comment:
            if "*/" in stripped:
                in_block_comment = False
            continue
        if stripped.startswith("/*"):
            if "*/" not in stripped[2:]:
                in_block_comment = True
            continue
        if (
            stripped.startswith(("#", "//", "*/")) or stripped == "*" or stripped.startswith("* ")
        ) and not stripped.startswith("#["):
            continue
        first_lines.append(stripped)
        if not has_brace and "{" in stripped:
            has_brace = True
        paren_depth += stripped.count("(") - stripped.count(")")
        is_pure_deco_line = (
            (stripped.startswith("@") and not stripped.startswith("@interface")) or stripped.startswith("#[")
        ) and not _DECL_KEYWORD_RE.search(stripped)
        if not is_ts_type_alias and paren_depth <= 0 and not is_pure_deco_line:
            if is_python_lang:
                if stripped.endswith(":"):
                    broke_on_python_colon = True
                    break
            else:
                in_type_brace = False
                if has_brace:
                    cur_header = " ".join(first_lines)
                    body_brace_idx, in_type_brace = _find_decl_body_brace(cur_header)
                    if body_brace_idx != -1:
                        break
                if not in_type_brace:
                    if (
                        stripped.endswith(":")
                        and not lang
                        and _looks_like_python_colon_header(" ".join(first_lines), raw_lines[line_idx + 1 :], lang)
                    ):
                        broke_on_python_colon = True
                        break
                    if stripped.endswith(";"):
                        break
        if len(first_lines) >= 60:
            break
    header = " ".join(first_lines)
    # Strip trailing body start outside parentheses (keep TS object type aliases and inline object return types intact)
    if not is_ts_type_alias:
        body_brace_idx = _find_decl_body_brace(header)[0] if has_brace else -1
        if body_brace_idx != -1:
            header = header[:body_brace_idx].rstrip()
        elif header.endswith(":") and (broke_on_python_colon or _looks_like_python_colon_header(header, [], lang)):
            header = header[:-1].strip()
    header = re.sub(r"\s+", " ", header)
    header = re.sub(r"\(\s+", "(", header)
    header = re.sub(r",\s*\)", ")", header)
    return re.sub(r"\s+\)", ")", header)


_BLOCK_COMMENT_EXTS = frozenset(
    {
        ".cs",
        ".csx",
        ".java",
        ".kt",
        ".kts",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".ts",
        ".tsx",
        ".mts",
        ".cts",
        ".go",
        ".rs",
        ".c",
        ".h",
        ".cpp",
        ".cc",
        ".cxx",
        ".hpp",
        ".hh",
        ".hxx",
        ".swift",
        ".scala",
    }
)
_PREPROC_IF_EXTS = frozenset({".cs", ".csx", ".c", ".h", ".cpp", ".cc", ".cxx", ".hpp", ".hh", ".hxx"})
_SINGLE_QUOTE_STRING_EXTS = frozenset({".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"})
_RAW_TRIPLE_QUOTE_EXTS = frozenset({".cs", ".csx", ".java", ".kt", ".kts", ".scala", ".swift"})
_NO_ESCAPE_TRIPLE_QUOTE_EXTS = frozenset({".kt", ".kts", ".scala"})
_NESTED_BLOCK_COMMENT_EXTS = frozenset({".rs", ".kt", ".kts", ".swift"})
_CPP_DIGIT_SEP_EXTS = frozenset({".c", ".cpp", ".cc", ".cxx", ".hpp", ".hh", ".hxx", ".h"})
_HEX_CHARS = frozenset("0123456789abcdefABCDEF")


def _is_cpp_digit_separator(text: str, pos: int) -> bool:
    """Return True if ``text[pos] == "'"`` is a C++14/C23 digit separator (not a char literal like ``u8'a'``)."""
    if pos <= 0 or pos + 1 >= len(text) or text[pos] != "'":
        return False
    if text[pos - 1] not in _HEX_CHARS or text[pos + 1] not in _HEX_CHARS:
        return False
    j = pos - 1
    while j >= 0 and (text[j] in _HEX_CHARS or text[j] in ("'", ".", "x", "X", "p", "P")):
        j -= 1
    tok_start = j + 1
    if tok_start > 0 and (text[tok_start - 1].isalnum() or text[tok_start - 1] == "_"):
        return False
    first = text[tok_start]
    return first.isdigit() or (first == "." and tok_start + 1 < pos and text[tok_start + 1].isdigit())


def _find_block_comment_end(text: str, start: int, *, nested: bool) -> tuple[int, bool]:
    """Return ``(end_idx_exclusive, closed)`` for a ``/* ... */`` block comment starting at ``start``."""
    n = len(text)
    if not nested:
        end = text.find("*/", start + 2)
        return (n, False) if end == -1 else (end + 2, True)
    depth = 1
    j = start + 2
    while j < n and depth > 0:
        if text[j] == "/" and j + 1 < n and text[j + 1] == "*":
            depth += 1
            j += 2
        elif text[j] == "*" and j + 1 < n and text[j + 1] == "/":
            depth -= 1
            j += 2
        else:
            j += 1
    return j, depth == 0


_BLOCK_COMMENT_CODE_RE = re.compile(
    r'(?m)(?:"[^"\n]*"|(?<![A-Za-z])\'[^\'\n]*\'|^\s*(?:\[(?:Fact|Theory|Test\w*|DataTestMethod|Ignore|Skip)\b|\b(?:public|private|protected|internal|static|async)\s+(?:async\s+)?[\w<>\[\]]+\s+\w+\s*\(|\b(?:var|const|let|val)\s+\w+\s*=)|;\s*$)'
)
_LINE_COMMENT_CODE_RE = re.compile(
    r'(?:^\s*(?:\{|\[(?:Fact|Theory|Test\w*|DataTestMethod|Ignore|Skip)\b|\);|\],|"(?:[^"\\]|\\.)*"\s*,?\s*$|\b(?:var|const|let|val)\s+\w+\s*=|\b(?:if|for|foreach|while|switch|catch)\s*\(|\b(?:public|private|protected|internal|static|async)\s+[\w<>\[\]]+\s+\w+\s*\(|\b(?:return|throw|await)\b.+;|(?:Assert|assert)\s*[.(])|[)"\'\}\]\w]\s*;\s*$|(?:=|\b(?:var|const|let|val)\b|[({\[]|,)\s*(?:"[^"\n]*"|\'[^\'\n]*\')|(?:"[^"\n]*"|\'[^\'\n]*\')\s*(?:[,;)\]}]|:(?!\s*$|[^"]*$)))'
)


def _blank_preserving_newlines(text: str) -> str:
    """Replace non-newline characters with spaces so 1-based line numbers stay identical."""
    return re.sub(r"[^\r\n]", " ", text)


def _blank_disabled_preproc_blocks(content: str) -> str:
    """Blank ``#if false`` / ``#if 0`` preprocessor regions while preserving line endings."""
    stack: list[tuple[bool, bool, bool]] = []
    out: list[str] = []
    for line in content.splitlines(keepends=True):
        stripped = line.strip()
        if stripped.startswith("#"):
            if m := re.match(r"^#\s*if(n?def)?\b(.*)$", stripped):
                is_ifdef = bool(m.group(1))
                cond = re.split(r"//|/\*", m.group(2), maxsplit=1)[0].strip()
                parent_dis = stack[-1][0] if stack else False
                explicit_false = (not is_ifdef) and cond in ("false", "0", "(false)", "(0)", "!true", "!1")
                stack.append((parent_dis or explicit_false, explicit_false, parent_dis))
                out.append(line)
                continue
            if m := re.match(r"^#\s*elif\b(.*)$", stripped):
                if stack:
                    _, _, parent_dis = stack.pop()
                    cond = re.split(r"//|/\*", m.group(1), maxsplit=1)[0].strip()
                    explicit_false = cond in ("false", "0", "(false)", "(0)", "!true", "!1")
                    stack.append((parent_dis or explicit_false, explicit_false, parent_dis))
                out.append(line)
                continue
            if re.match(r"^#\s*else\b", stripped):
                if stack:
                    cur_dis, explicit_false, parent_dis = stack.pop()
                    stack.append((parent_dis or (not explicit_false and cur_dis), False, parent_dis))
                out.append(line)
                continue
            if re.match(r"^#\s*endif\b", stripped):
                if stack:
                    stack.pop()
                out.append(line)
                continue
        if stack and stack[-1][0] and "eidos:fixture" not in line:
            out.append(_blank_preserving_newlines(line))
        else:
            out.append(line)
    return "".join(out)


def _looks_like_commented_out_code_block(body: str) -> bool:
    """Return True when a ``/* ... */`` body contains code syntax rather than pure prose."""
    return "{" in body or "}" in body or bool(_BLOCK_COMMENT_CODE_RE.search(body))


def _looks_like_commented_out_code_line(body: str) -> bool:
    """Return True when a single-line ``// ...`` body contains commented-out code."""
    stripped = body.strip()
    return bool(stripped) and (stripped in ("{", "}", "};", ");") or bool(_LINE_COMMENT_CODE_RE.search(stripped)))


def _skip_cs_special_string(text: str, pos: int, *, allow_raw: bool = True) -> int:
    """If ``text[pos:]`` starts a C# verbatim (``@"..."``, ``$@"..."``, ``@$"..."``) or C# 11 raw string (``$*"{3,}``), return index past closing delimiter (or ``len(text)`` if unclosed), else ``-1``."""
    n = len(text)
    if pos < 0 or pos >= n:
        return -1
    ch = text[pos]
    if ch not in ('"', "@", "$"):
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
        return n
    if not allow_raw:
        return -1
    j = pos
    while j < n and text[j] == "$":
        j += 1
    q_start = j
    while j < n and text[j] == '"':
        j += 1
    q_len = j - q_start
    if q_len < 3:
        return -1
    if q_start == pos and q_len == 6:
        nl = text.find("\n", j)
        line_end = n if nl == -1 else nl
        if '""""""' not in text[j:line_end]:
            return pos + 6
    i = j
    while i < n:
        if text[i] == '"':
            run_start = i
            while i < n and text[i] == '"':
                i += 1
            if i - run_start >= q_len:
                return i
            continue
        i += 1
    return n


def _strip_commented_out_code_blocks(content: str, file_path: Path | str) -> str:
    """Blank commented-out code blocks and ``#if false`` regions in C-family test files.

    Preserves line numbers, string literals (including glob patterns like ``"apps/*/Dockerfile"``
    and C# ``@"..."`` / ``$@"..."`` strings), Rust lifetimes, doc comments (``/**``, ``/*!``,
    ``///``), prose comments (e.g. ``/* INV-C-ARENA-001 */``), and ``eidos:fixture`` lines.
    """
    ext = Path(file_path).suffix.lower()
    if ext not in _BLOCK_COMMENT_EXTS:
        return content
    if "/*" not in content and "//" not in content and ("#if" not in content or ext not in _PREPROC_IF_EXTS):
        return content

    if ext in _PREPROC_IF_EXTS and "#if" in content:
        content = _blank_disabled_preproc_blocks(content)
    if "/*" not in content and "//" not in content:
        return content

    n = len(content)
    chunks: list[str] = []
    last = 0
    i = 0
    in_tmpl = False
    tmpl_brace_stack: list[int] = []
    allow_js_tmpl = ext in _JS_REGEX_EXTS
    nested_blk = ext in _NESTED_BLOCK_COMMENT_EXTS
    check_cpp_sep = ext in _CPP_DIGIT_SEP_EXTS
    while i < n:
        ch = content[i]
        if in_tmpl:
            if ch == "\\" and ext != ".go" and i + 1 < n:
                i += 2
                continue
            if allow_js_tmpl and ch == "$" and i + 1 < n and content[i + 1] == "{":
                tmpl_brace_stack.append(0)
                in_tmpl = False
                i += 2
                continue
            if ch == "`":
                in_tmpl = False
            i += 1
            continue
        if tmpl_brace_stack:
            if ch == "{":
                tmpl_brace_stack[-1] += 1
                i += 1
                continue
            if ch == "}":
                if tmpl_brace_stack[-1] > 0:
                    tmpl_brace_stack[-1] -= 1
                else:
                    tmpl_brace_stack.pop()
                    in_tmpl = True
                i += 1
                continue
        if ext in (".cs", ".csx"):
            cs_end = _skip_cs_special_string(content, i)
            if cs_end != -1:
                i = cs_end
                continue
        if ext == ".rs" and ch in ("r", "b", "c"):
            rs_end = _skip_rust_raw_string(content, i)
            if rs_end != -1:
                i = rs_end
                continue
        if ext in _JS_REGEX_EXTS and ch == "/":
            rx_end = _skip_js_regex_literal(content, i)
            if rx_end != -1:
                i = rx_end
                continue
        if ext in _RAW_TRIPLE_QUOTE_EXTS and content.startswith('"""', i):
            close = content.find('"""', i + 3)
            i = n if close == -1 else close + 3
            continue
        if ch == '"':
            i += 1
            while i < n:
                c = content[i]
                if c == "\\":
                    i += 2
                    continue
                if c == '"':
                    i += 1
                    break
                i += 1
            continue
        if ch == "`":
            in_tmpl = True
            i += 1
            continue
        if ch == "'":
            if ext == ".rs" and _RUST_LIFETIME_AT_START_RE.match(content[i : i + 64]):
                i += 1
                continue
            if check_cpp_sep and _is_cpp_digit_separator(content, i):
                i += 1
                continue
            i += 1
            while i < n:
                c = content[i]
                if c == "\\":
                    i += 2
                    continue
                if c == "'":
                    i += 1
                    break
                if c in ("\n", "\r") and ext not in _SINGLE_QUOTE_STRING_EXTS:
                    break
                i += 1
            continue
        if ch == "/" and i + 1 < n:
            nxt = content[i + 1]
            if nxt == "*":
                end_idx, closed = _find_block_comment_end(content, i, nested=nested_blk)
                raw = content[i:end_idx]
                is_doc = raw.startswith("/*!") or (raw.startswith("/**") and len(raw) > 3 and raw[3] not in "*/")
                body = raw[2:-2] if closed else raw[2:]
                if "eidos:fixture" not in raw and not is_doc and _looks_like_commented_out_code_block(body):
                    chunks.append(content[last:i])
                    chunks.append(_blank_preserving_newlines(raw))
                    last = end_idx
                i = end_idx
                continue
            if nxt == "/":
                nl = content.find("\n", i + 2)
                end_idx = n if nl == -1 else nl
                raw = content[i:end_idx]
                is_doc = raw.startswith("///") and not raw.startswith("////")
                if "eidos:fixture" not in raw and not is_doc and _looks_like_commented_out_code_line(raw[2:]):
                    chunks.append(content[last:i])
                    chunks.append(_blank_preserving_newlines(raw))
                    last = end_idx
                i = end_idx
                continue
        i += 1

    if last == 0:
        return content
    chunks.append(content[last:])
    return "".join(chunks)


AST_LANGUAGE_MAP: dict[str, str] = {
    ".py": "python",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".mts": "typescript",
    ".cts": "typescript",
    ".js": "javascript",
    ".jsx": "jsx",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".rs": "rust",
    ".go": "go",
    ".java": "java",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".c": "c",
    ".cpp": "cpp",
    ".h": "cpp",
    ".hpp": "cpp",
    ".cs": "csharp",
    ".rb": "ruby",
    ".php": "php",
    ".swift": "swift",
    ".vue": "vue",
    ".svelte": "svelte",
}

_HASH_COMMENT_EXTS = frozenset({".py", ".pyi", ".rb", ".sh", ".yaml", ".yml", ".toml"})
_IDENT_NODE_KINDS = (
    "identifier",
    "simple_identifier",
    "property_identifier",
    "field_identifier",
    "type_identifier",
    "shorthand_property_identifier",
    "constant",
    "name",
)
_SKIP_SUBTREE_KINDS = frozenset(
    {
        "comment",
        "line_comment",
        "block_comment",
        "string",
        "string_literal",
        "line_string_literal",
        "multi_line_string_literal",
        "template_string",
        "interpreted_string_literal",
        "raw_string_literal",
        "verbatim_string_literal",
        "concatenated_string",
    }
)


def _normalize_ext(ext: str) -> str:
    clean = (ext or "").strip().lower()
    if not clean:
        return ""
    if clean.startswith(".") and "/" not in clean and "\\" not in clean and "." not in clean[1:]:
        return clean
    suffix = Path(clean).suffix.lower()
    return suffix if suffix else f".{clean.lstrip('.')}"


def blank_comments_outside_strings(
    text: str,
    ext: str = "",
    *,
    hash_comments: bool | None = None,
    rust_lifetimes: bool | None = None,
) -> str:
    """Blank line/block comments outside quoted/verbatim strings while preserving exact 1-based line offsets."""
    if not text:
        return text
    norm_ext = _normalize_ext(ext)
    use_hash = (norm_ext in _HASH_COMMENT_EXTS) if hash_comments is None else hash_comments
    check_rust_lt = (norm_ext == ".rs" if norm_ext else (not use_hash)) if rust_lifetimes is None else rust_lifetimes
    allow_cs_verbatim = (not use_hash) and (not norm_ext or norm_ext in (".cs", ".csx"))
    allow_cs_raw = (not use_hash) and norm_ext in (".cs", ".csx")
    allow_raw_triple = norm_ext in _RAW_TRIPLE_QUOTE_EXTS and norm_ext not in (".cs", ".csx")
    no_escape_triple = norm_ext in _NO_ESCAPE_TRIPLE_QUOTE_EXTS
    allow_js_tmpl = norm_ext in _JS_REGEX_EXTS or (not norm_ext and not use_hash)
    nested_blk = norm_ext in _NESTED_BLOCK_COMMENT_EXTS
    check_cpp_sep = norm_ext in _CPP_DIGIT_SEP_EXTS

    out: list[str] = []
    n = len(text)
    i = 0
    in_q: str | None = None
    triple_q: str | None = None
    tq_starts_cache: dict[str, list[int]] = {}
    tmpl_brace_stack: list[int] = []
    while i < n:
        ch = text[i]
        if triple_q is not None:
            if ch == "\\" and i + 1 < n:
                if not no_escape_triple:
                    out.append(text[i : i + 2])
                    i += 2
                    continue
                if text.startswith(triple_q, i + 1):
                    nl_pos = text.find("\n", i + 4)
                    rest_line = text[i + 4 :] if nl_pos == -1 else text[i + 4 : nl_pos]
                    if rest_line.count(triple_q) % 2 == 1:
                        next_tq = rest_line.find(triple_q)
                        if not any(sep in rest_line[:next_tq] for sep in (";", "=")):
                            tq_starts = tq_starts_cache.get(triple_q)
                            if tq_starts is None:
                                tq_starts = []
                                p = text.find(triple_q, 0)
                                while p != -1:
                                    tq_starts.append(p)
                                    p = text.find(triple_q, p + 3)
                                tq_starts_cache[triple_q] = tq_starts
                            rem_tq = len(tq_starts) - bisect_left(tq_starts, i + 4)
                            if rem_tq % 2 == 1:
                                out.append(text[i : i + 2])
                                i += 2
                                continue
            if text.startswith(triple_q, i):
                out.append(triple_q)
                i += 3
                triple_q = None
            else:
                out.append(ch)
                i += 1
            continue
        if in_q is not None:
            if ch == "\\" and i + 1 < n and not (in_q == "`" and norm_ext == ".go"):
                out.append(text[i : i + 2])
                i += 2
                continue
            if in_q == "`" and allow_js_tmpl and ch == "$" and i + 1 < n and text[i + 1] == "{":
                tmpl_brace_stack.append(0)
                in_q = None
                out.append("${")
                i += 2
                continue
            if ch == in_q:
                in_q = None
            out.append(ch)
            i += 1
            continue
        if tmpl_brace_stack:
            if ch == "{":
                tmpl_brace_stack[-1] += 1
                out.append(ch)
                i += 1
                continue
            if ch == "}":
                if tmpl_brace_stack[-1] > 0:
                    tmpl_brace_stack[-1] -= 1
                else:
                    tmpl_brace_stack.pop()
                    in_q = "`"
                out.append(ch)
                i += 1
                continue
        if allow_cs_verbatim:
            cs_end = _skip_cs_special_string(text, i, allow_raw=allow_cs_raw)
            if cs_end != -1:
                out.append(text[i:cs_end])
                i = cs_end
                continue
        if (norm_ext == ".rs" or (not norm_ext and not use_hash)) and ch in ("r", "b", "c"):
            rs_end = _skip_rust_raw_string(text, i)
            if rs_end != -1:
                out.append(text[i:rs_end])
                i = rs_end
                continue
        if norm_ext in _JS_REGEX_EXTS and ch == "/":
            rx_end = _skip_js_regex_literal(text, i)
            if rx_end != -1:
                out.append(text[i:rx_end])
                i = rx_end
                continue
        if (use_hash and (text.startswith('"""', i) or text.startswith("'''", i))) or (
            allow_raw_triple and text.startswith('"""', i)
        ):
            triple_q = text[i : i + 3]
            out.append(triple_q)
            i += 3
            continue
        if ch in ("'", '"', "`"):
            if check_rust_lt and ch == "'" and _looks_like_rust_lifetime_at(text, i, strict_ext=(norm_ext == ".rs")):
                out.append(ch)
                i += 1
                continue
            if check_cpp_sep and ch == "'" and _is_cpp_digit_separator(text, i):
                out.append(ch)
                i += 1
                continue
            in_q = ch
            out.append(ch)
            i += 1
            continue
        if use_hash and ch == "#":
            while i < n and text[i] not in ("\n", "\r"):
                out.append(" ")
                i += 1
            continue
        if not use_hash and ch == "/" and i + 1 < n:
            nxt = text[i + 1]
            if nxt == "/":
                while i < n and text[i] not in ("\n", "\r"):
                    out.append(" ")
                    i += 1
                continue
            if nxt == "*":
                end_idx, _ = _find_block_comment_end(text, i, nested=nested_blk)
                out.append(_blank_preserving_newlines(text[i:end_idx]))
                i = end_idx
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def matches_bound_test_symbol(candidate_name: str, bound_func_part: str, rel_file: str) -> bool:
    """Return True when ``candidate_name`` matches ``bound_func_part`` (exact or non-PHP ``::``/``.`` suffix)."""
    cand = (candidate_name or "").strip()
    bound = (bound_func_part or "").strip()
    if not cand or not bound:
        return False
    if cand == bound:
        return True
    if _normalize_ext(rel_file) == ".php":
        return False
    if "::" not in bound and ("." not in bound or " " in bound):
        return cand.endswith((f"::{bound}", f".{bound}"))
    norm_cand = cand.replace(".", "::")
    norm_bound = bound.replace(".", "::")
    return norm_cand == norm_bound or norm_cand.endswith(f"::{norm_bound}")


def _collect_ast_non_comment_idents_optional(content: str, ext: str) -> set[str] | None:
    """Return AST identifier tokens outside comments/strings, or ``None`` if unsupported or every block failed ``SgRoot``."""
    lang = AST_LANGUAGE_MAP.get(_normalize_ext(ext))
    if not lang:
        return None
    if not content:
        return set()
    sg_lang = "tsx" if lang in ("vue", "svelte") else lang
    blocks = [b for b, _ in _extract_sfc_script_blocks(content)] if lang in ("vue", "svelte") else [content]
    idents: set[str] = set()
    parsed_any = False
    for blk in blocks:
        try:
            root_node = SgRoot(blk, sg_lang).root()
        except (RuntimeError, ValueError):
            continue
        parsed_any = True
        for ik in _IDENT_NODE_KINDS:
            try:
                found = root_node.find_all(kind=ik)
            except RuntimeError:
                continue
            for nd in found:
                in_skipped = False
                anc = nd.parent()
                while anc is not None:
                    ak = anc.kind()
                    if ak in _SKIP_SUBTREE_KINDS or (ak == "import_statement" and sg_lang == "python"):
                        in_skipped = True
                        break
                    anc = anc.parent()
                if not in_skipped:
                    txt = nd.text().strip()
                    if txt:
                        idents.add(txt)
    if blocks and not parsed_any:
        return None
    return idents


def collect_ast_non_comment_idents(content: str, ext: str) -> set[str]:
    """Collect AST identifier tokens outside comments, string literals, and Python module-only ``import`` paths."""
    res = _collect_ast_non_comment_idents_optional(content, ext)
    return res if res is not None else set()


def _extract_preceding_context(lines: list[str], start_line_1based: int) -> str:
    """Collect decorators, attributes, and comments immediately preceding a function definition."""
    collected: list[str] = []
    idx = start_line_1based - 2  # line before start_line_1based (0-indexed)
    while idx >= 0:
        stripped = lines[idx].strip()
        if stripped.startswith(("#", "//", "/*", "*", "*/", "@", "#[")) or (
            stripped == "" and collected and collected[-1].startswith(("@", "#["))
        ):
            collected.append(stripped)
            idx -= 1
        else:
            break
    collected.reverse()
    return "\n".join(collected)


@dataclass
class CodeSymbol:
    """A granular syntax-level code symbol (class, function, method, interface, variable, constant, type)."""

    name: str
    kind: str  # "class", "function", "method", "interface", "struct", "enum", "variable", "constant", "type"
    file_path: str
    line_start: int
    line_end: int
    docstring: str | None = None
    parent_symbol: str | None = None
    signature: str | None = None
    is_public: bool | None = None
    is_boundary_export: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "file_path": self.file_path,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "docstring": self.docstring,
            "parent_symbol": self.parent_symbol,
            "signature": self.signature,
            "is_boundary_export": self.is_boundary_export,
        }


@dataclass
class TestFunctionBinding:
    """An automated test function and its bound living specification invariants and policies."""

    test_file: str
    test_name: str
    line_start: int
    line_end: int
    invariants: list[str] = field(default_factory=list)
    policies: list[str] = field(default_factory=list)

    @property
    def identifier(self) -> str:
        return f"{self.test_file}::{self.test_name}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "identifier": self.identifier,
            "test_file": self.test_file,
            "test_name": self.test_name,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "invariants": self.invariants,
            "policies": self.policies,
        }


_RUST_PUB_RE = re.compile(
    r"(?:^|\s)pub(?:\s*\([^)]*\))?\s+(?:(?:async|unsafe|const|default)\s+|extern\s+(?:\"[^\"]*\"\s+)?)*(?:fn|struct|enum|trait|type|const|static)\b"
)
_JAVA_KT_PRIVATE_RE = re.compile(r"(?:^|\s)(?:private|internal)\s+")
_TS_PRIVATE_METHOD_RE = re.compile(r"^(?:private\s+|protected\s+|#)")


def _find_matching_delimiter(text: str, open_ch: str, close_ch: str, *, allow_rust_raw: bool = False) -> int:
    """Return index of matching ``close_ch`` balancing ``open_ch`` outside quotes/escapes, or -1."""
    depth = 0
    in_q: str | None = None
    triple_q: str | None = None
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if triple_q is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if text.startswith(triple_q, i):
                triple_q = None
                i += 3
                continue
            i += 1
            continue
        if in_q is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == in_q:
                in_q = None
            i += 1
            continue
        if allow_rust_raw and ch in ("r", "b", "c"):
            rs_end = _skip_rust_raw_string(text, i)
            if rs_end != -1:
                i = rs_end
                continue
        cs_end = _skip_cs_special_string(text, i, allow_raw=(open_ch == "["))
        if cs_end != -1:
            i = cs_end
            continue
        if text.startswith(('"""', "'''"), i):
            triple_q = text[i : i + 3]
            i += 3
            continue
        if ch in ("'", '"', "`"):
            if allow_rust_raw and ch == "'" and _looks_like_rust_lifetime_at(text, i, strict_ext=True):
                i += 1
                continue
            in_q = ch
            i += 1
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _strip_leading_decorators_from_signature(sig: str) -> str:
    """Strip leading @decorator(...) / #[attribute] / C# [Attribute] prefixes from a signature string before visibility analysis."""
    if not sig or not sig.startswith(("@", "#[", "#![", "[")):
        return sig
    s = sig
    while s:
        if s.startswith(("#[", "#![", "[")):
            end_idx = _find_matching_delimiter(s, "[", "]", allow_rust_raw=s.startswith(("#[", "#![")))
            if end_idx == -1:
                break
            s = s[end_idx + 1 :].lstrip()
            continue
        if s.startswith("@"):
            m = re.match(r"^@[A-Za-z_$][A-Za-z0-9_$.:]*", s)
            if not m:
                break
            rest = s[m.end() :].lstrip()
            if rest.startswith("("):
                end_idx = _find_matching_delimiter(rest, "(", ")")
                if end_idx == -1:
                    break
                s = rest[end_idx + 1 :].lstrip()
            elif m.group(0).endswith(":") and rest.startswith("["):
                end_idx = _find_matching_delimiter(rest, "[", "]")
                if end_idx == -1:
                    break
                s = rest[end_idx + 1 :].lstrip()
            else:
                s = rest
            continue
        break
    return s


_DUNDER_ALL_ASSIGN_RE = re.compile(r"^[ \t]*__all__\s*(?:(?::[^=\n]+)?\+?=\s*|\.(?:extend|append)\s*\()", re.MULTILINE)


def _extract_static_str_collection(node: Any) -> set[str] | None:
    """Extract string literals from a static list/tuple/set AST node, returning None if any element is dynamic."""
    if node is None or node.kind() not in ("list", "tuple", "set"):
        return None
    items: set[str] = set()
    for elt in node.children():
        ek = elt.kind()
        if ek in ("[", "]", "(", ")", "{", "}", ",", "comment"):
            continue
        if ek != "string" or any(c.kind() == "interpolation" for c in elt.children()):
            return None
        sc = "".join(c.text() for c in elt.children() if c.kind() == "string_content")
        items.add(sc)
    return items


def _extract_python_docstring(node: Any) -> str | None:
    """Extract and cleandoc the Python docstring from a class_definition or function_definition SgNode."""
    body = node.field("body")
    if body is None:
        return None
    first_stmt = next((ch for ch in body.children() if ch.kind() not in ("comment", ":", "newline")), None)
    if first_stmt is None:
        return None
    str_node = (
        first_stmt
        if first_stmt.kind() == "string"
        else (
            next((ch for ch in first_stmt.children() if ch.kind() == "string"), None)
            if first_stmt.kind() == "expression_statement"
            else None
        )
    )
    if str_node is None:
        return None
    raw = "".join(c.text() for c in str_node.children() if c.kind() in ("string_content", "escape_sequence"))
    return inspect.cleandoc(raw)


def _extract_python_dunder_all_from_source(content: str, py_root: Any = None) -> set[str] | None:
    """Return explicitly declared __all__ symbol names if defined statically at module top level, else None."""
    if "__all__" not in content or not _DUNDER_ALL_ASSIGN_RE.search(content):
        return None
    if py_root is None:
        try:
            py_root = SgRoot(content, "python").root()
        except (RuntimeError, ValueError):
            return None
    names: set[str] = set()
    found = False
    assign_kinds = ("assignment", "augmented_assignment")
    for stmt in py_root.children():
        assigns = [stmt] if stmt.kind() in assign_kinds else [c for c in stmt.children() if c.kind() in assign_kinds]
        for assign in assigns:
            left = assign.field("left")
            if left is not None and left.text().strip() == "__all__":
                static_items = _extract_static_str_collection(assign.field("right"))
                if static_items is None:
                    return None
                found = True
                if assign.kind() == "assignment":
                    names = set(static_items)
                else:
                    names.update(static_items)
        calls = [stmt] if stmt.kind() == "call" else [c for c in stmt.children() if c.kind() == "call"]
        for call in calls:
            fn = call.field("function")
            fn_txt = fn.text().strip() if fn is not None else ""
            if fn_txt in ("__all__.extend", "__all__.append"):
                args_node = call.field("arguments")
                arg_items = [
                    c
                    for c in (args_node.children() if args_node is not None else ())
                    if c.kind() not in ("(", ")", ",", "comment")
                ]
                if len(arg_items) != 1:
                    return None
                if fn_txt == "__all__.extend":
                    ext_items = _extract_static_str_collection(arg_items[0])
                    if ext_items is None:
                        return None
                    found = True
                    names.update(ext_items)
                else:
                    arg0 = arg_items[0]
                    if arg0.kind() != "string" or any(c.kind() == "interpolation" for c in arg0.children()):
                        return None
                    found = True
                    names.add("".join(c.text() for c in arg0.children() if c.kind() == "string_content"))
    return names if found else None


_C_CONTROL_KEYWORDS: frozenset[str] = frozenset(
    {"if", "for", "while", "switch", "return", "sizeof", "catch", "else", "do"}
)


def _extract_c_declarator_name(node: Any) -> str | None:
    """Unwrap a C/C++ ``function_declarator`` and return its (optionally ``::``-qualified) declarator name."""
    fdecl = node.field("declarator")
    while fdecl is not None and fdecl.kind() != "function_declarator":
        fdecl = fdecl.field("declarator") or next(
            (c for c in fdecl.children() if c.kind() == "function_declarator" or c.kind().endswith("_declarator")),
            None,
        )
    if fdecl is None:
        return None
    inner = fdecl.field("declarator")
    while inner is not None and inner.kind() not in (
        "identifier",
        "field_identifier",
        "qualified_identifier",
        "destructor_name",
    ):
        inner = inner.field("declarator") or next(
            (
                c
                for c in inner.children()
                if c.kind() in ("identifier", "field_identifier", "qualified_identifier", "destructor_name")
                or c.kind().endswith("_declarator")
            ),
            None,
        )
    if inner is None:
        return None
    full_txt = inner.text().strip()
    leaf = full_txt.split("::")[-1].strip()
    return full_txt if leaf and leaf not in _C_CONTROL_KEYWORDS else None


def _extract_sg_node_name(node: Any, lang: str = "") -> str | None:
    if lang in ("c", "cpp") and node.kind() in ("function_definition", "declaration", "field_declaration"):
        decl_name = _extract_c_declarator_name(node)
        return decl_name.split("::")[-1].strip() if decl_name else None
    if lang == "csharp" and node.kind() == "indexer_declaration":
        return "this"
    if lang == "csharp" and node.kind() in ("event_field_declaration", "field_declaration"):
        for vdecl in node.find_all(kind="variable_declarator"):
            nf = vdecl.field("name")
            if nf is not None and nf.text().strip():
                return nf.text().strip()
            for ch in vdecl.children():
                if ch.kind() == "identifier" and ch.text().strip():
                    return ch.text().strip()
        return None
    name_field = node.field("name")
    if name_field is not None:
        return name_field.text()
    for child in node.children():
        if child.kind() in ("type_identifier", "simple_identifier", "identifier", "constant", "name"):
            return child.text()
    return None


def _unwrap_js_parens(val_node: Any) -> Any:
    """Unwrap nested Tree-sitter parenthesized_expression wrappers around a JS/TS expression."""
    while val_node is not None and val_node.kind() == "parenthesized_expression":
        val_node = next(
            (child for child in val_node.children() if child.kind() not in ("(", ")", "comment")),
            None,
        )
    return val_node


def _ts_variable_binding_names(declarator: Any) -> list[str]:
    """Extract bound local identifier names from a JS/TS variable_declarator (including shallow destructuring)."""
    name = declarator.field("name")
    if name is None:
        return []
    if name.kind() == "identifier":
        return [name.text()]
    if name.kind() not in ("object_pattern", "array_pattern"):
        return []
    names: list[str] = []
    for child in name.children():
        if child.kind() in ("identifier", "shorthand_property_identifier_pattern"):
            names.append(child.text())
        elif child.kind() == "pair_pattern":
            value = child.field("value")
            if value is not None and value.kind() == "identifier":
                names.append(value.text())
    return names


def _extract_ts_exported_names(content: str, ts_root: Any = None, lang: str = "tsx") -> set[str]:
    """Return all identifier names exported via ESM export declarations/lists or CommonJS exports via SgRoot."""
    if ts_root is None:
        if "export" not in content:
            return set()
        try:
            ts_root = SgRoot(content, lang).root()
        except (RuntimeError, ValueError):
            return set()
    exports: set[str] = set()
    decl_kinds = (
        "function_declaration",
        "function_signature",
        "generator_function_declaration",
        "class_declaration",
        "abstract_class_declaration",
        "interface_declaration",
        "type_alias_declaration",
        "enum_declaration",
    )
    for exp in ts_root.find_all(kind="export_statement"):
        for ch in exp.children():
            ck = ch.kind()
            if ck in decl_kinds:
                n = _extract_sg_node_name(ch, lang)
                if n:
                    exports.add(n)
            elif ck == "ambient_declaration":
                for amb_ch in ch.children():
                    ack = amb_ch.kind()
                    if ack in decl_kinds:
                        n = _extract_sg_node_name(amb_ch, lang)
                        if n:
                            exports.add(n)
                    elif ack in ("lexical_declaration", "variable_declaration"):
                        for vd in amb_ch.children():
                            if vd.kind() == "variable_declarator":
                                exports.update(_ts_variable_binding_names(vd))
            elif ck in ("lexical_declaration", "variable_declaration"):
                for vd in ch.children():
                    if vd.kind() == "variable_declarator":
                        exports.update(_ts_variable_binding_names(vd))
            elif ck == "export_clause":
                for spec in ch.find_all(kind="export_specifier"):
                    for id_node in spec.children():
                        if id_node.kind() in ("identifier", "type_identifier", "property_identifier"):
                            exports.add(id_node.text().strip())
            elif ck == "namespace_export":
                for id_node in ch.children():
                    if id_node.kind() in ("identifier", "type_identifier"):
                        exports.add(id_node.text().strip())
            elif ck in ("identifier", "type_identifier"):
                exports.add(ch.text().strip())

    # CommonJS module-level exports: module.exports = Ident / { ... }, exports.NAME = ..., module.exports.NAME = ...
    for stmt in ts_root.children():
        if stmt.kind() != "expression_statement":
            continue
        assign = next((c for c in stmt.children() if c.kind() == "assignment_expression"), None)
        if assign is None:
            continue
        left = assign.field("left")
        right = assign.field("right")
        if left is None or right is None or left.kind() != "member_expression":
            continue
        left_text = left.text().strip()
        if left_text == "module.exports":
            rhs = _unwrap_js_parens(right)
            if rhs is None:
                continue
            if rhs.kind() == "identifier":
                exports.add(rhs.text().strip())
            elif rhs.kind() == "object":
                for prop in rhs.children():
                    pk = prop.kind()
                    if pk == "shorthand_property_identifier":
                        exports.add(prop.text().strip())
                    elif pk == "pair":
                        key = prop.field("key")
                        if key is not None and key.kind() in ("property_identifier", "identifier"):
                            exports.add(key.text().strip())
                    elif pk == "method_definition":
                        mname = _extract_sg_node_name(prop, lang)
                        if mname:
                            exports.add(mname)
        else:
            obj = left.field("object")
            prop = left.field("property")
            if (
                obj is not None
                and prop is not None
                and obj.text().strip() in ("exports", "module.exports")
                and prop.kind() == "property_identifier"
            ):
                exports.add(prop.text().strip())
    return exports


def _is_ts_enclosing_object_exported(m_node: Any, ts_exports: set[str] | None) -> bool:
    """Return True if a top-level JS/TS object-literal or anonymous-class method belongs to an exported binding."""
    anc = m_node.parent()
    while anc is not None:
        ak = anc.kind()
        if ak == "export_statement":
            return True
        if ak == "variable_declarator":
            bnames = _ts_variable_binding_names(anc)
            if ts_exports and any(bn in ts_exports for bn in bnames):
                return True
            decl = anc.parent()
            return bool(decl is not None and decl.parent() is not None and decl.parent().kind() == "export_statement")
        if ak == "assignment_expression":
            left = anc.field("left")
            if left is not None and left.kind() == "member_expression":
                if left.text().strip() == "module.exports":
                    return True
                obj = left.field("object")
                if obj is not None and obj.text().strip() in ("exports", "module.exports"):
                    return True
            return False
        if ak in ("program", "statement_block", "arrow_function", "function_expression", "function_declaration"):
            return False
        anc = anc.parent()
    return False


_PY_UPPER_CONST_RE = re.compile(r"^[A-Z][A-Z0-9_]+$")
_PY_FINAL_ANN_RE = re.compile(r"^(?:typing\.|typing_extensions\.)?Final(?:\[|$)")
_PY_TYPE_ALIAS_ANN_RE = re.compile(r"^(?:typing\.|typing_extensions\.)?TypeAlias$")


def classify_python_module_constant_or_type(
    name: str,
    type_annotation: str = "",
    *,
    py_dunder_all: set[str] | None = None,
) -> str | None:
    """Classify a Python module-scope assignment name/annotation as ``'constant'``, ``'type'``, or ``None``."""
    clean = (name or "").strip()
    if not clean or len(clean) < 2:
        return None
    if clean.startswith("__") and clean.endswith("__"):
        return None
    explicit_export = py_dunder_all is not None and clean in py_dunder_all
    if clean.startswith("_") and not explicit_export:
        return None
    ann = (type_annotation or "").strip()
    if len(ann) >= 2 and ann[0] in ("'", '"') and ann[-1] == ann[0]:
        ann = ann[1:-1].strip()
    if ann and _PY_TYPE_ALIAS_ANN_RE.match(ann):
        return "type"
    if ann and _PY_FINAL_ANN_RE.match(ann):
        return "constant"
    if _PY_UPPER_CONST_RE.fullmatch(clean) and any(ch.isalpha() for ch in clean):
        return "constant"
    if explicit_export:
        return "constant"
    return None


def _evaluate_symbol_visibility(
    sym: CodeSymbol,
    *,
    py_dunder_all: set[str] | None = None,
    ts_exports: set[str] | None = None,
    class_is_public: dict[str, bool] | None = None,
    cpp_member_is_private: bool = False,
    parent_is_interface_or_trait: bool = False,
    rust_is_trait_impl: bool = False,
    ts_method_enclosing_exported: bool | None = None,
) -> bool:
    """Evaluate language-native public boundary visibility for a CodeSymbol (DLT-2026-055)."""
    suffix = Path(sym.file_path).suffix.lower()
    raw_sig = (sym.signature or "").strip()
    sig = _strip_leading_decorators_from_signature(raw_sig)

    if suffix == ".go":
        if sym.parent_symbol and (not sym.parent_symbol or not sym.parent_symbol[0].isupper()):
            return False
        return bool(sym.name and sym.name[0].isupper())

    if suffix == ".rs":
        if sym.parent_symbol and class_is_public is not None and not class_is_public.get(sym.parent_symbol, True):
            return False
        if parent_is_interface_or_trait or rust_is_trait_impl:
            return True
        if sig:
            sig_head = re.sub(r"^pub\s*\([^)]*\)", "pub", sig)
            sig_prefix = re.split(r"[(=]", sig_head, maxsplit=1)[0]
            return bool(_RUST_PUB_RE.search(sig_prefix))
        return not sym.name.startswith("_")

    if suffix in (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte"):
        if sym.kind == "method":
            if sym.name.startswith(("_", "#")) or _TS_PRIVATE_METHOD_RE.match(sig):
                return False
            if sym.parent_symbol:
                if class_is_public is not None and not class_is_public.get(sym.parent_symbol, False):
                    return False
                return not sym.parent_symbol.startswith(("_", "#"))
            if ts_method_enclosing_exported is not None:
                return ts_method_enclosing_exported
            if sig.startswith("export ") or re.match(r"^export\b", sig):
                return True
            return bool(ts_exports is not None and sym.name in ts_exports)
        if sig.startswith("export ") or re.match(r"^export\b", sig) or sym.name == "defineProps":
            return True
        return bool(ts_exports is not None and sym.name in ts_exports)

    if suffix in (".java", ".kt", ".kts"):
        if sym.name.startswith("_"):
            return False
        if sym.parent_symbol and class_is_public is not None and not class_is_public.get(sym.parent_symbol, True):
            return False
        sig_prefix = re.split(r"[(=]", sig, maxsplit=1)[0] if sig else ""
        return not (sig_prefix and _JAVA_KT_PRIVATE_RE.search(sig_prefix))

    if suffix in (".c", ".cpp", ".h", ".hpp"):
        if sym.name.startswith("_"):
            return False
        sig_prefix = re.split(r"[(=]", sig, maxsplit=1)[0] if sig else ""
        if sym.kind == "method" or sym.parent_symbol:
            if cpp_member_is_private:
                return False
            if sym.parent_symbol and class_is_public is not None and not class_is_public.get(sym.parent_symbol, True):
                return False
            return not bool(re.search(r"\b(?:private|protected)\b", sig_prefix))
        return not bool(re.search(r"\bstatic\b", sig_prefix))

    if suffix == ".cs":
        if sym.name.startswith("_"):
            return False
        if sym.parent_symbol and class_is_public is not None and not class_is_public.get(sym.parent_symbol, False):
            return False
        sig_prefix = re.split(r"[([={]|=>", sig, maxsplit=1)[0] if sig else ""
        if re.search(r"\b(?:private|internal|protected)\b", sig_prefix):
            return False
        if parent_is_interface_or_trait:
            return bool(
                sym.parent_symbol is None or class_is_public is None or class_is_public.get(sym.parent_symbol, False)
            )
        return bool(re.search(r"\bpublic\b", sig_prefix))

    if suffix == ".rb":
        if sym.name.startswith("_"):
            return False
        return not sig.startswith(("private ", "protected "))

    if suffix == ".php":
        if sym.name.startswith("_"):
            return False
        sig_prefix = re.split(r"[(=]", sig, maxsplit=1)[0] if sig else ""
        return not bool(re.search(r"\b(?:private|protected)\b", sig_prefix))

    if suffix == ".swift":
        if sym.name.startswith("_"):
            return False
        sig_prefix = re.split(r"[(=]", sig, maxsplit=1)[0] if sig else ""
        return not bool(re.search(r"\b(?:private|fileprivate|internal)\b", sig_prefix))

    # Python (.py) and default fallback
    if py_dunder_all is not None:
        if sym.kind == "method":
            if sym.parent_symbol not in py_dunder_all:
                return False
            return not sym.name.startswith("_") or sym.name in ("__init__", "__call__")
        return sym.name in py_dunder_all

    if sym.parent_symbol and sym.parent_symbol.startswith("_"):
        return False
    if sym.kind == "method":
        return not sym.name.startswith("_") or sym.name in ("__init__", "__call__")
    return not sym.name.startswith("_")


def _is_public_symbol(sym: CodeSymbol) -> bool:
    """Return True if a code symbol represents a public contract/surface across supported languages."""
    if sym.is_public is not None:
        return sym.is_public
    return _evaluate_symbol_visibility(sym)


def _is_component_surface_symbol(
    sym: CodeSymbol,
    *,
    interface_names: set[str] | frozenset[str] = frozenset(),
    hidden_classes: set[str] | frozenset[str] = frozenset(),
) -> bool:
    """Return True if a symbol belongs on a C4 CMP-* surface (public plus internal/package-scoped; rejects private/protected/_)."""
    if sym.parent_symbol:
        p_leaf = sym.parent_symbol.split("<", 1)[0].split("[", 1)[0].split("::")[-1].split(".")[-1].strip()
        if sym.parent_symbol in hidden_classes or (p_leaf and p_leaf in hidden_classes):
            return False
    if _is_public_symbol(sym):
        return True
    if sym.parent_symbol and sym.parent_symbol.startswith(("_", "#")):
        return False
    if sym.name.startswith(("_", "#")):
        return sym.kind == "method" and sym.name in ("__init__", "__call__")

    suffix = Path(sym.file_path).suffix.lower()
    raw_sig = (sym.signature or "").strip()
    sig = _strip_leading_decorators_from_signature(raw_sig)
    sig_prefix = re.split(r"[([={]|=>", sig, maxsplit=1)[0] if sig else ""

    if suffix == ".cs":
        if re.search(r"\bprivate\b", sig_prefix):
            return False
        if re.search(r"\bprotected\b", sig_prefix) and not re.search(
            r"\b(?:protected\s+internal|internal\s+protected)\b", sig_prefix
        ):
            return False
        if sym.parent_symbol:
            if sym.parent_symbol in interface_names:
                return True
            return bool(re.search(r"\b(?:public|internal)\b", sig_prefix))
        return True

    if suffix in (".java", ".kt", ".kts"):
        return not bool(re.search(r"\b(?:private|protected)\b", sig_prefix))

    if suffix in (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte"):
        return not bool(_TS_PRIVATE_METHOD_RE.match(sig))

    if suffix in (".c", ".cpp", ".h", ".hpp"):
        if sym.parent_symbol or sym.kind == "method":
            return _is_public_symbol(sym)
        return True

    if suffix in (".rb", ".php", ".swift"):
        return not bool(re.search(r"\b(?:private|protected|fileprivate)\b", sig_prefix))

    # Python, Go, Rust: allow non-underscore package/module-scoped symbols within a CMP-* component
    return True


_BOUNDARY_ENTRYPOINT_NAMES = frozenset(
    {
        "__init__.py",
        "main.py",
        "cli.py",
        "index.ts",
        "index.tsx",
        "index.mts",
        "index.cts",
        "index.js",
        "index.jsx",
        "index.mjs",
        "index.cjs",
        "mod.rs",
        "lib.rs",
        "main.rs",
        "main.go",
    }
)


def _evaluate_boundary_export(
    sym: CodeSymbol,
    *,
    py_dunder_all: set[str] | None = None,
) -> bool:
    """Distinguish package/contract boundary exports from module-internal helper functions (DLT-2026-081)."""
    if not _is_public_symbol(sym):
        return False
    p = Path(sym.file_path)
    suffix = p.suffix.lower()
    fname = p.name.lower()
    if fname in _BOUNDARY_ENTRYPOINT_NAMES:
        return True
    if py_dunder_all is not None:
        if sym.kind == "method":
            return bool(sym.parent_symbol and sym.parent_symbol in py_dunder_all)
        return sym.name in py_dunder_all
    if sym.kind in ("class", "interface", "struct", "enum", "type", "method"):
        return True
    return not (suffix == ".py" and sym.kind in ("function", "constant"))


def _is_boundary_export_symbol(
    sym: CodeSymbol,
    *,
    py_dunder_all: set[str] | None = None,
) -> bool:
    """Return True if a public symbol is a package/contract boundary export rather than a module-internal helper."""
    if sym.is_boundary_export is not None:
        return sym.is_boundary_export
    return _evaluate_boundary_export(sym, py_dunder_all=py_dunder_all)


def _parse_python_ast(source: str) -> ast.Module:
    """Parse Python source into an AST, normalizing PEP 695/696 type aliases and type parameters on Python >=3.11."""
    root = SgRoot(source, "python").root()
    edits: list[tuple[int, int, str]] = []
    for ta in root.find_all(kind="type_alias_statement"):
        left = ta.field("left")
        alias_ident = left.text().split("[", 1)[0].strip() if left is not None else ""
        if alias_ident.isidentifier():
            rng = ta.range()
            s_idx, e_idx = rng.start.index, rng.end.index
            nl_pad = "\n" * source[s_idx:e_idx].count("\n")
            edits.append((s_idx, e_idx, f"{alias_ident} = None{nl_pad}"))
    for tp in root.find_all(kind="type_parameter"):
        parent = tp.parent()
        if parent is not None and parent.kind() in ("class_definition", "function_definition"):
            rng = tp.range()
            edits.append((rng.start.index, rng.end.index, ""))
    if edits:
        edits.sort(key=lambda item: item[0], reverse=True)
        parts: list[str] = []
        cursor = len(source)
        for s_idx, e_idx, repl in edits:
            if e_idx <= cursor:
                parts.append(source[e_idx:cursor])
                parts.append(repl)
                cursor = s_idx
        parts.append(source[:cursor])
        source = "".join(reversed(parts))
    return ast.parse(source)


MAX_REFS_PER_FILE = 500

_NOISY_REFERENCE_BUILTINS: frozenset[str] = frozenset(
    {
        # Python / universal builtins & collection helpers
        "len",
        "str",
        "int",
        "float",
        "bool",
        "dict",
        "list",
        "set",
        "tuple",
        "bytes",
        "get",
        "items",
        "keys",
        "values",
        "append",
        "extend",
        "update",
        "pop",
        "clear",
        "copy",
        "add",
        "remove",
        "discard",
        "push",
        "shift",
        "unshift",
        "slice",
        "splice",
        "concat",
        "map",
        "filter",
        "reduce",
        "forEach",
        "find",
        "some",
        "every",
        "includes",
        "indexOf",
        "toString",
        "valueOf",
        "print",
        "printf",
        "println",
        "format",
        "join",
        "split",
        "strip",
        "lstrip",
        "rstrip",
        "trim",
        "replace",
        "lower",
        "upper",
        "startswith",
        "endswith",
        "isinstance",
        "issubclass",
        "hasattr",
        "getattr",
        "setattr",
        "delattr",
        "super",
        "type",
        "range",
        "enumerate",
        "zip",
        "sorted",
        "reversed",
        "any",
        "all",
        "min",
        "max",
        "sum",
        "abs",
        "round",
        "open",
        "close",
        "read",
        "write",
        "next",
        "iter",
        "repr",
        "hash",
        "dir",
        "vars",
        "object",
        "Exception",
        "BaseException",
        "ValueError",
        "TypeError",
        "KeyError",
        "RuntimeError",
        "OSError",
        "AttributeError",
        "NotImplementedError",
        "AssertionError",
        "Error",
        "Promise",
        "Array",
        "Object",
        "String",
        "Number",
        "Boolean",
        "Math",
        "JSON",
        "Date",
        "RegExp",
        "log",
        "warn",
        "error",
        "info",
        "debug",
        "assert",
        "expect",
        "describe",
        "test",
        "unwrap",
        "clone",
        "default",
        "from",
        "into",
        "new",
        "self",
        "this",
        "cls",
        "true",
        "false",
        "null",
        "none",
        "None",
        "True",
        "False",
        "undefined",
    }
)
_REF_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass
class SymbolReference:
    """AST-extracted symbol call, instantiation, or inheritance/type reference site."""

    caller_symbol: str
    referenced_symbol: str
    ref_kind: str  # "call" | "instantiation" | "inheritance" | "type_ref"
    line_num: int


def is_valid_reference_name(name: str) -> bool:
    """Return True if ``name`` is a non-noisy identifier eligible for ``symbol_references``."""
    if not name or len(name) < 3:
        return False
    if name in _NOISY_REFERENCE_BUILTINS:
        return False
    return bool(_REF_IDENT_RE.match(name))
