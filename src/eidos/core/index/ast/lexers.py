"""Tree-sitter comment blanking, pre-parse macro/preprocessor fixups, and SFC script extraction (CMP-AST-SYMBOL-INDEXER)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ast_grep_py import SgRoot

_RUST_TEST_ATTR_RE = re.compile(r"#\[\s*(?:[A-Za-z_][A-Za-z0-9_]*\s*::\s*)*(?:test|rstest|test_case)\b")
_SCRIPT_BLOCK_RE = re.compile(
    r"""<script\b(?:[^>"']|"[^"]*"|'[^']*')*>(.*?)</script>""",
    re.DOTALL | re.IGNORECASE,
)
_RUST_LIFETIME_AT_START_RE = re.compile(r"^'[A-Za-z_][A-Za-z0-9_]*(?![A-Za-z0-9_'-])")

_CPP_EXPORT_MACRO_TOKEN_RE = re.compile(
    r"\b(?:"
    r"[A-Z_][A-Z0-9_]*_(?:API|EXPORT|EXPORTS|IMPORT|PUBLIC|LOCAL|DLL|VISIBLE|HIDDEN|CALL|CDECL|STDCALL|FASTCALL|VECTORCALL|FORCEINLINE|NOINLINE|INLINE|DEPRECATED|NODISCARD|NORETURN|ATTR)"
    r"|(?:API|EXPORT|DLL|VKAPI)_(?:EXPORT|EXPORTS|IMPORT|PUBLIC|LOCAL|DLL|VISIBLE|HIDDEN|CALL|CDECL|STDCALL|FASTCALL|VECTORCALL|FORCEINLINE|NOINLINE|INLINE|DEPRECATED|NODISCARD|NORETURN|ATTR|DECL|DECLSPEC|ENTRY|EXTERN|SYMBOL|SPEC|PTR|C)"
    r"|DLL(?:EXPORT|IMPORT)|APIENTRY|WINGDIAPI|CALLBACK|WINAPI|FORCEINLINE|NOINLINE"
    r")\b(?:[ \t]*\([^()\n]*\))?(?=\s+(?!final\b)(?:[A-Za-z_~*&\[]|::))"
)
_CPP_TYPEDEF_PREFIX_RE = re.compile(r"\btypedef\s+(?:(?:const|volatile)\s+)*$")
_CPP_TYPEDEF_TAG_PREFIX_RE = re.compile(
    r"\btypedef\s+(?:(?:const|volatile)\s+)*(?:class|struct|union|enum(?:\s+(?:class|struct))?)\s+$"
)
_CPP_TYPEDEF_ALIAS_TAIL_RE = re.compile(
    r"^(?:\s+(?:const|volatile|restrict)\b)*"
    r"(?:(?:\s*[*&](?:\s*(?:const|volatile|restrict)\b)*)+\s*|\s+)"
    r"[A-Za-z_][A-Za-z0-9_]*"
    r"(?:\s*,\s*(?:[*&]\s*(?:(?:const|volatile|restrict)\b\s*)*)*[A-Za-z_][A-Za-z0-9_]*)*"
    r"\s*;"
)
_CPP_PARAM_PREFIX_RE = re.compile(r"[(,]\s*(?:(?:const|volatile|restrict|struct|enum|union|class)\s+)*$")
_CPP_PARAM_SOLE_TAIL_RE = re.compile(r"^\s+(?:(?:const|volatile|restrict)\s+)*[A-Za-z_][A-Za-z0-9_]*\s*[,\)=\[]")
_CPP_PLAIN_TAG_MID_RE = re.compile(r"^\s+[A-Z_][A-Z0-9_]*$")
_CPP_TYPE_MACRO_HEADER_RE = re.compile(
    r"\b(?P<kw>class|struct|union|enum(?:\s+(?:class|struct))?)"
    r"(?P<mid>(?:\s+(?:[A-Z_][A-Z0-9_]*(?:[ \t]*\([^()\n]*\))?|\[\[[^\]\n]*\]\]|__declspec[ \t]*\([^()\n]*\)|alignas[ \t]*\([^()\n]*\)))+)"
    r"(?P<tail>\s+(?!final\b)[A-Za-z_][A-Za-z0-9_]*\s*(?:final\b|<|:|\{|;))"
)
_CPP_UPPER_MACRO_IN_MID_RE = re.compile(r"\b[A-Z_][A-Z0-9_]*\b(?:[ \t]*\([^()\n]*\))?")

_BLOCK_COMMENT_CODE_RE = re.compile(
    r'(?m)(?:"[^"\n]*"|(?<![A-Za-z])\'[^\'\n]*\'|^\s*(?:\[(?:Fact|Theory|Test\w*|DataTestMethod|Ignore|Skip)\b|\b(?:public|private|protected|internal|static|async)\s+(?:async\s+)?[\w<>\[\]]+\s+\w+\s*\(|\b(?:var|const|let|val)\s+\w+\s*=)|;\s*$)'
)
_LINE_COMMENT_CODE_RE = re.compile(
    r'(?:^\s*(?:\{|\[(?:Fact|Theory|Test\w*|DataTestMethod|Ignore|Skip)\b|\);|\],|"(?:[^"\\]|\\.)*"\s*,?\s*$|\b(?:var|const|let|val)\s+\w+\s*=|\b(?:if|for|foreach|while|switch|catch)\s*\(|\b(?:public|private|protected|internal|static|async)\s+[\w<>\[\]]+\s+\w+\s*\(|\b(?:return|throw|await)\b.+;|(?:Assert|assert)\s*[.(])|[)"\'\}\]\w]\s*;\s*$|(?:=|\b(?:var|const|let|val)\b|[({\[]|,)\s*(?:"[^"\n]*"|\'[^\'\n]*\')|(?:"[^"\n]*"|\'[^\'\n]*\')\s*(?:[,;)\]}]|:(?!\s*$|[^"]*$)))'
)

_SG_COMMENT_LANG_MAP: dict[str, str] = {
    ".py": "python",
    ".pyi": "python",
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
    ".cc": "cpp",
    ".cxx": "cpp",
    ".h": "cpp",
    ".hpp": "cpp",
    ".hh": "cpp",
    ".hxx": "cpp",
    ".cs": "csharp",
    ".csx": "csharp",
    ".rb": "ruby",
    ".php": "php",
    ".swift": "swift",
    ".vue": "vue",
    ".svelte": "svelte",
    ".hcl": "hcl",
    ".tf": "hcl",
    ".tofu": "hcl",
}
_SUPPORTED_SG_LANGS = frozenset(
    {
        "python",
        "typescript",
        "tsx",
        "javascript",
        "jsx",
        "rust",
        "go",
        "java",
        "kotlin",
        "c",
        "cpp",
        "csharp",
        "ruby",
        "php",
        "swift",
        "hcl",
        "yaml",
    }
)
_HASH_COMMENT_EXTS = frozenset({".py", ".pyi", ".rb", ".sh", ".yaml", ".yml", ".toml"})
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


def _normalize_ext(ext: str) -> str:
    clean = (ext or "").strip().lower()
    if not clean:
        return ""
    if clean.startswith(".") and "/" not in clean and "\\" not in clean and "." not in clean[1:]:
        return clean
    suffix = Path(clean).suffix.lower()
    return suffix if suffix else f".{clean.lstrip('.')}"


def _blank_span_preserving_newlines(m: re.Match[str]) -> str:
    txt = m.group(0)
    if "\n" not in txt and "\r" not in txt:
        return " " * (m.end() - m.start())
    return "".join(ch if ch in ("\n", "\r") else " " for ch in txt)


def _blank_preserving_newlines(text: str) -> str:
    """Replace non-newline characters with spaces so 1-based line numbers stay identical."""
    return re.sub(r"[^\r\n]", " ", text)


def _blank_cpp_export_macros(content: str) -> str:
    """Blank C/C++ declaration export/visibility macros with equal-length spaces to preserve AST line/column offsets."""

    def _replace_export_tok(m: re.Match[str]) -> str:
        tok = m.group(0)
        if "(" not in tok:
            before = content[: m.start()]
            after = content[m.end() :]
            if (
                _CPP_TYPEDEF_TAG_PREFIX_RE.search(before) or _CPP_TYPEDEF_PREFIX_RE.search(before)
            ) and _CPP_TYPEDEF_ALIAS_TAIL_RE.match(after):
                return tok
            if after.lstrip().startswith(("*", "&")) and not before.rstrip().endswith("("):
                return tok
            if _CPP_PARAM_PREFIX_RE.search(before) and _CPP_PARAM_SOLE_TAIL_RE.match(after):
                return tok
        return _blank_span_preserving_newlines(m)

    res = _CPP_EXPORT_MACRO_TOKEN_RE.sub(_replace_export_tok, content)

    def _replace_type_hdr(m: re.Match[str]) -> str:
        kw = m.group("kw")
        mid = m.group("mid")
        tail = m.group("tail")
        if _CPP_TYPEDEF_PREFIX_RE.search(res[: m.start()]) and tail.rstrip().endswith(";"):
            return m.group(0)
        if tail.rstrip().endswith(";") and _CPP_PLAIN_TAG_MID_RE.match(mid):
            return m.group(0)
        blanked_mid = _CPP_UPPER_MACRO_IN_MID_RE.sub(_blank_span_preserving_newlines, mid)
        return f"{kw}{blanked_mid}{tail}"

    return _CPP_TYPE_MACRO_HEADER_RE.sub(_replace_type_hdr, res)


_SFC_OPEN_OR_COMMENT_RE = re.compile(
    r"""<!--.*?-->|<script\b(?:[^>"']|"[^"]*"|'[^']*')*>""",
    re.DOTALL | re.IGNORECASE,
)
_JS_REGEX_PREFIX_KEYWORDS = frozenset(
    {
        "return",
        "throw",
        "case",
        "in",
        "of",
        "typeof",
        "void",
        "delete",
        "new",
        "await",
        "yield",
        "else",
        "do",
        "instanceof",
    }
)


def _find_sfc_script_close(content: str, start: int) -> tuple[int, int] | None:
    """Scan a Vue/Svelte ``<script>`` body from ``start`` and return ``(close_start, close_end)`` of the matching ``</script>``.

    Respects JS/TS single/double strings, nested template literals (`` `...${...}...` ``),
    regex literals (with ``[...]`` char classes and newline fail-safe rewind), and ``//`` / ``/* */`` comments.
    """
    n = len(content)
    i = start
    in_tmpl = False
    tmpl_brace_depths: list[int] = []
    can_start_regex = True

    while i < n:
        ch = content[i]
        if in_tmpl:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == "`":
                in_tmpl = False
                can_start_regex = False
                i += 1
                continue
            if ch == "$" and i + 1 < n and content[i + 1] == "{":
                tmpl_brace_depths.append(0)
                in_tmpl = False
                can_start_regex = True
                i += 2
                continue
            i += 1
            continue

        if ch == "<" and not tmpl_brace_depths and content[i : i + 8].lower() == "</script":
            j = i + 8
            while j < n and content[j] in " \t\r\n":
                j += 1
            if j < n and content[j] == ">":
                return i, j + 1

        if ch in " \t\r\n":
            i += 1
            continue

        if ch == "/" and i + 1 < n:
            nxt = content[i + 1]
            if nxt == "/":
                nl = content.find("\n", i + 2)
                i = n if nl == -1 else nl + 1
                continue
            if nxt == "*":
                end_blk = content.find("*/", i + 2)
                i = n if end_blk == -1 else end_blk + 2
                continue
            if can_start_regex:
                j = i + 1
                in_class = False
                closed = False
                while j < n:
                    rc = content[j]
                    if rc == "\\" and j + 1 < n:
                        j += 2
                        continue
                    if rc in ("\n", "\r"):
                        break
                    if rc == "[":
                        in_class = True
                    elif rc == "]" and in_class:
                        in_class = False
                    elif rc == "/" and not in_class:
                        closed = True
                        j += 1
                        while j < n and content[j].isalpha():
                            j += 1
                        break
                    j += 1
                if closed:
                    i = j
                    can_start_regex = False
                    continue

        if ch in ('"', "'"):
            q = ch
            i += 1
            while i < n:
                sc = content[i]
                if sc == "\\" and i + 1 < n:
                    i += 3 if content[i + 1 : i + 3] == "\r\n" else 2
                    continue
                if sc == q:
                    i += 1
                    break
                if sc in ("\n", "\r"):
                    break
                i += 1
            can_start_regex = False
            continue

        if ch == "`":
            in_tmpl = True
            i += 1
            continue

        if ch == "{":
            if tmpl_brace_depths:
                tmpl_brace_depths[-1] += 1
            can_start_regex = True
            i += 1
            continue

        if ch == "}":
            if tmpl_brace_depths:
                if tmpl_brace_depths[-1] == 0:
                    tmpl_brace_depths.pop()
                    in_tmpl = True
                    i += 1
                    continue
                tmpl_brace_depths[-1] -= 1
            can_start_regex = True
            i += 1
            continue

        if ch.isalpha() or ch in ("_", "$"):
            j = i + 1
            while j < n and (content[j].isalnum() or content[j] in ("_", "$")):
                j += 1
            can_start_regex = content[i:j] in _JS_REGEX_PREFIX_KEYWORDS
            i = j
            continue

        if ch.isdigit():
            j = i + 1
            while j < n and (content[j].isalnum() or content[j] in ("_", ".")):
                j += 1
            can_start_regex = False
            i = j
            continue

        if ch in (")", "]"):
            can_start_regex = False
        elif ch in ("+", "-") and i + 1 < n and content[i + 1] == ch:
            can_start_regex = False
            i += 2
            continue
        else:
            can_start_regex = True
        i += 1
    return None


def _extract_sfc_script_blocks_with_offsets(content: str) -> list[tuple[str, int, int]]:
    """Extract ``(script_body, line_offset_0based, char_offset_0based)`` blocks from ``.vue`` / ``.svelte`` SFCs, skipping HTML-commented ``<!-- <script>...</script> -->`` blocks."""
    blocks: list[tuple[str, int, int]] = []
    saw_commented_script = False
    pos = 0
    n = len(content)
    while pos < n:
        m = _SFC_OPEN_OR_COMMENT_RE.search(content, pos)
        if m is None:
            break
        raw = m.group(0)
        if raw.startswith("<!--"):
            if "<script" in raw.lower():
                saw_commented_script = True
            pos = m.end()
            continue
        if raw[:-1].rstrip().endswith("/"):
            pos = m.end()
            continue
        body_start = m.end()
        close_span = _find_sfc_script_close(content, body_start)
        if close_span is None:
            pos = body_start
            continue
        close_start, close_end = close_span
        blocks.append((content[body_start:close_start], content[:body_start].count("\n"), body_start))
        pos = close_end
    if blocks:
        return blocks
    if saw_commented_script:
        return []
    return [(content, 0, 0)]


def _extract_sfc_script_blocks(content: str) -> list[tuple[str, int]]:
    """Extract ``(script_body, line_offset_0based)`` blocks from a ``.vue`` or ``.svelte`` single-file component."""
    return [(body, ln_off) for body, ln_off, _ in _extract_sfc_script_blocks_with_offsets(content)]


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


def _normalize_cs_empty_raw_strings(raw_text: str) -> str:
    """Replace empty C# 3-quote raw strings (``\"\"\"\"\"\"``) with same-length ``\"\"    `` without touching real 6-quote raw literals."""
    if '""""""' not in raw_text:
        return raw_text
    out: list[str] = []
    i = 0
    n = len(raw_text)
    while i < n:
        if raw_text[i] == '"' and raw_text.startswith('""""""', i) and (i == 0 or raw_text[i - 1] != '"'):
            run_end = i + 6
            while run_end < n and raw_text[run_end] == '"':
                run_end += 1
            if run_end - i == 6:
                search = run_end
                matched_cand = -1
                matched_close = -1
                while search < n:
                    cand = raw_text.find('""""""', search)
                    if cand == -1:
                        break
                    c_end = cand + 6
                    while c_end < n and raw_text[c_end] == '"':
                        c_end += 1
                    if c_end - cand == 6:
                        matched_cand = cand
                        matched_close = c_end
                        break
                    search = c_end
                if matched_close != -1:
                    between = raw_text[run_end:matched_cand]
                    between_stripped = between.lstrip()
                    is_expr_continuation = between_stripped.startswith(
                        (";", ",", ")", "]", "}", "+", "?", "=", "!", ".", ":", "&", "|")
                    )
                    is_valid_multiline = ("\n" not in between) or (
                        between.split("\n", 1)[0].strip() == "" and between.rsplit("\n", 1)[-1].strip() == ""
                    )
                    if not is_expr_continuation and is_valid_multiline:
                        out.append(raw_text[i:matched_close])
                        i = matched_close
                        continue
                out.append('""    ')
                i = run_end
                continue
        out.append(raw_text[i])
        i += 1
    return "".join(out)


def parse_sg_root(source: str, lang: str) -> SgRoot:
    """Canonical ``SgRoot`` construction chokepoint normalizing C# 11 empty raw strings (``\"\"\"\"\"\"``)."""
    parse_source = _normalize_cs_empty_raw_strings(source) if lang == "csharp" else source
    return SgRoot(parse_source, lang)


def is_comment_node(node: Any) -> bool:
    """Return True for any Tree-sitter comment node kind (``comment``, ``line_comment``, ``block_comment``, ``multiline_comment``)."""
    kind = node.kind()
    return kind == "comment" or kind.endswith("_comment")


def non_comment_named_children(node: Any) -> list[Any]:
    """Return named children of ``node`` excluding Tree-sitter comment nodes."""
    return [c for c in node.children() if c.is_named() and not is_comment_node(c)]


def _split_cfg_top_level_args(expr: str) -> list[str]:
    """Split top-level comma-separated Rust ``cfg(...)`` arguments respecting nested parentheses."""
    parts: list[str] = []
    depth = 0
    start = 0
    for idx, ch in enumerate(expr):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            part = expr[start:idx].strip()
            if part:
                parts.append(part)
            start = idx + 1
    tail = expr[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def _rust_cfg_expr_requires_test(expr: str) -> bool:
    """Return True iff a Rust ``cfg(...)`` predicate can only hold when ``test`` is enabled."""
    s = expr.strip()
    if not s:
        return False
    if s == "test":
        return True
    m_op = re.match(r"^(all|any|not)\s*\(([\s\S]*)\)$", s)
    if m_op is None:
        return False
    op_name, inner = m_op.group(1), m_op.group(2)
    if op_name == "not":
        return False
    args = _split_cfg_top_level_args(inner)
    if not args:
        return False
    if op_name == "all":
        return any(_rust_cfg_expr_requires_test(arg) for arg in args)
    return all(_rust_cfg_expr_requires_test(arg) for arg in args)


def is_rust_cfg_test_attr(attr_text: str) -> bool:
    """Return True if a Rust attribute requires ``cfg(test)`` (handling nested ``all``/``any``/``not`` boolean predicates)."""
    if "cfg" not in attr_text or "test" not in attr_text:
        return False
    scrubbed = re.sub(
        r'r(#*)".*?"\1|"(?:[^"\\]|\\.)*"|/\*.*?\*/|//[^\r\n]*',
        lambda m: '""' if m.group(0).startswith(('"', "r")) else " ",
        attr_text,
        flags=re.DOTALL,
    )
    for m_cfg in re.finditer(r"\bcfg\s*\(", scrubbed):
        cfg_depth = 1
        end_cfg = m_cfg.end()
        while end_cfg < len(scrubbed) and cfg_depth > 0:
            if scrubbed[end_cfg] == "(":
                cfg_depth += 1
            elif scrubbed[end_cfg] == ")":
                cfg_depth -= 1
            end_cfg += 1
        if cfg_depth != 0:
            continue
        inner = scrubbed[m_cfg.end() : max(m_cfg.end(), end_cfg - 1)]
        if _rust_cfg_expr_requires_test(inner):
            return True
    return False


def _sg_parse_root_safe(text: str, sg_lang: str) -> Any | None:
    """Safely parse ``text`` via ``parse_sg_root`` after checking the allowlist."""
    if not text or sg_lang not in _SUPPORTED_SG_LANGS:
        return None
    try:
        return parse_sg_root(text, sg_lang).root()
    except (RuntimeError, ValueError):
        return None


_MAX_SG_COMMENT_WALK_NODES = 500_000


def _collect_sg_comment_spans(text: str, sg_lang: str) -> list[tuple[int, int]]:
    """Collect sorted non-overlapping ``(start, end)`` char spans of all comment AST nodes across 17 languages via ``SgRoot``."""
    if not text:
        return []
    if sg_lang in ("vue", "svelte"):
        spans: list[tuple[int, int]] = []
        for blk, _, char_off in _extract_sfc_script_blocks_with_offsets(text):
            for s, e in _collect_sg_comment_spans(blk, "tsx"):
                spans.append((s + char_off, e + char_off))
        return spans

    root = _sg_parse_root_safe(text, sg_lang)
    if root is None:
        return []

    spans = []
    allow_c_block = sg_lang not in ("python", "ruby")
    n = len(text)

    stack: list[Any] = [root]
    visited = 0
    while stack:
        visited += 1
        if visited > _MAX_SG_COMMENT_WALK_NODES:
            break
        node = stack.pop()
        kind = node.kind()
        if "comment" in kind:
            rng = node.range()
            s, e = rng.start.index, rng.end.index
            if 0 <= s < e <= n:
                spans.append((s, e))
            continue
        if allow_c_block and kind == "ERROR":
            rng = node.range()
            s = rng.start.index
            if 0 <= s < n and text.startswith("/*", s) and text.find("*/", s + 2) == -1:
                spans.append((s, n))
                continue
        children = node.children()
        if children:
            stack.extend(reversed(children))

    if len(spans) <= 1:
        return spans
    spans.sort()
    merged: list[tuple[int, int]] = [spans[0]]
    for s, e in spans[1:]:
        prev_s, prev_e = merged[-1]
        if s <= prev_e:
            if e > prev_e:
                merged[-1] = (prev_s, e)
        else:
            merged.append((s, e))
    return merged


def _apply_blank_spans(text: str, spans: list[tuple[int, int]]) -> str:
    if not spans:
        return text
    chunks: list[str] = []
    last = 0
    for s, e in spans:
        chunks.append(text[last:s])
        chunks.append(_blank_preserving_newlines(text[s:e]))
        last = e
    chunks.append(text[last:])
    return "".join(chunks)


def _blank_comments_generic_fallback(text: str, *, use_hash: bool) -> str:
    """Compact generic comment blanker strictly for non-Tree-sitter extensions and explicit ``hash_comments`` overrides."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in ('"', "'") and text.startswith(ch * 3, i):
            q3 = ch * 3
            if ch == '"' and text.startswith('""""""', i):
                nl = text.find("\n", i + 6)
                line_end = n if nl == -1 else nl
                if '""""""' not in text[i + 6 : line_end]:
                    out.append('""""""')
                    i += 6
                    continue
            out.append(q3)
            i += 3
            while i < n:
                if text[i] == "\\" and i + 1 < n:
                    out.append(text[i : i + 2])
                    i += 2
                elif text.startswith(q3, i):
                    out.append(q3)
                    i += 3
                    break
                else:
                    out.append(text[i])
                    i += 1
            continue
        if not use_hash and text.startswith(('$@"', '@$"', '@"'), i):
            q_start = i + (3 if text.startswith(('$@"', '@$"'), i) else 2)
            out.append(text[i:q_start])
            i = q_start
            while i < n:
                if text[i] == '"':
                    if i + 1 < n and text[i + 1] == '"':
                        out.append('""')
                        i += 2
                        continue
                    out.append('"')
                    i += 1
                    break
                out.append(text[i])
                i += 1
            continue
        if ch in ('"', "'", "`"):
            if not use_hash and ch == "'" and _RUST_LIFETIME_AT_START_RE.match(text[i : i + 64]):
                nl = text.find("\n", i + 1)
                tail = text[i + 1 :] if nl == -1 else text[i + 1 : nl]
                if "'" not in tail or "'" not in re.sub(r"'[A-Za-z_][A-Za-z0-9_]*", "", tail):
                    out.append(ch)
                    i += 1
                    continue
            q = ch
            out.append(q)
            i += 1
            while i < n:
                if text[i] == "\\" and i + 1 < n:
                    out.append(text[i : i + 2])
                    i += 2
                elif text[i] == q:
                    out.append(q)
                    i += 1
                    break
                else:
                    out.append(text[i])
                    i += 1
            continue
        if use_hash and ch == "#":
            start = i
            while i < n and text[i] not in ("\n", "\r"):
                i += 1
            out.append(" " * (i - start))
            continue
        if not use_hash and ch == "/" and i + 1 < n:
            if text[i + 1] == "/":
                start = i
                while i < n and text[i] not in ("\n", "\r"):
                    i += 1
                out.append(" " * (i - start))
                continue
            if text[i + 1] == "*":
                end = text.find("*/", i + 2)
                end_idx = n if end == -1 else end + 2
                out.append(_blank_preserving_newlines(text[i:end_idx]))
                i = end_idx
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def blank_comments_outside_strings(
    text: str,
    ext: str = "",
    *,
    hash_comments: bool | None = None,
    rust_lifetimes: bool | None = None,
) -> str:
    """Blank line/block comments outside quoted/verbatim/raw strings while preserving exact 1-based line offsets.

    Uses ``ast-grep-py`` (``SgRoot``) comment AST nodes across all 17 supported languages, falling back to a compact
    generic scanner only for non-Tree-sitter extensions or explicit ``hash_comments`` overrides.
    """
    if not text:
        return text
    norm_ext = _normalize_ext(ext)
    sg_lang = _SG_COMMENT_LANG_MAP.get(norm_ext)
    if sg_lang is not None:
        is_hash_lang = sg_lang in ("python", "ruby")
        hash_ok = (
            hash_comments is None
            or (hash_comments is True and sg_lang in ("python", "ruby", "php", "hcl"))
            or (hash_comments is False and not is_hash_lang)
        )
        rust_ok = rust_lifetimes is None or sg_lang == "rust" or rust_lifetimes is False
        if hash_ok and rust_ok:
            return _apply_blank_spans(text, _collect_sg_comment_spans(text, sg_lang))

    use_hash = (norm_ext in _HASH_COMMENT_EXTS) if hash_comments is None else hash_comments
    return _blank_comments_generic_fallback(text, use_hash=use_hash)


def _looks_like_commented_out_code_block(body: str) -> bool:
    """Return True when a ``/* ... */`` body contains code syntax rather than pure prose."""
    return "{" in body or "}" in body or bool(_BLOCK_COMMENT_CODE_RE.search(body))


def _looks_like_commented_out_code_line(body: str) -> bool:
    """Return True when a single-line ``// ...`` body contains commented-out code."""
    stripped = body.strip()
    return bool(stripped) and (stripped in ("{", "}", "};", ");") or bool(_LINE_COMMENT_CODE_RE.search(stripped)))


def _strip_commented_out_code_blocks(content: str, file_path: Path | str) -> str:
    """Blank commented-out code blocks and ``#if false`` regions in C-family test files via ``SgRoot`` comment spans.

    Preserves line numbers, string literals, Rust lifetimes, doc comments (``/**``, ``/*!``, ``///``),
    prose comments (e.g. ``/* INV-C-ARENA-001 */``), and ``eidos:fixture`` lines.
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

    sg_lang = _SG_COMMENT_LANG_MAP.get(ext)
    if sg_lang is None:
        # Non-Tree-sitter C-family fallback (e.g., .scala)
        sg_lang = "java"

    spans_to_blank: list[tuple[int, int]] = []
    for s, e in _collect_sg_comment_spans(content, sg_lang):
        raw = content[s:e]
        if "eidos:fixture" in raw:
            continue
        if raw.startswith("/*"):
            is_doc = raw.startswith("/*!") or (raw.startswith("/**") and len(raw) > 3 and raw[3] not in "*/")
            body = raw[2:-2] if raw.endswith("*/") and len(raw) >= 4 else raw[2:]
            if not is_doc and _looks_like_commented_out_code_block(body):
                spans_to_blank.append((s, e))
        elif raw.startswith("//"):
            line_raw = raw.rstrip("\r\n")
            is_doc = line_raw.startswith("///") and not line_raw.startswith("////")
            if not is_doc and _looks_like_commented_out_code_line(line_raw[2:]):
                spans_to_blank.append((s, e))
    return _apply_blank_spans(content, spans_to_blank)
