"""Polyglot AST test-function span, subtest, and eidos:fixture header extraction (CMP-AST-SYMBOL-INDEXER)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import orjson
from ast_grep_py import SgRoot

from eidos.core.index.ast.php import extract_php_test_spans
from eidos.core.index.ast.preprocess import (
    _RUST_LIFETIME_AT_START_RE,
    _RUST_TEST_ATTR_RE,
    AST_LANGUAGE_MAP,
    INV_OR_POL_TOKEN_RE,
    INVARIANT_PATTERN,
    _blank_cpp_export_macros,
    _extract_preceding_context,
    _extract_sfc_script_blocks,
    _extract_sg_node_name,
    _has_csharp_xunit_skip_attr,
    _strip_commented_out_code_blocks,
)


def enclosing_class_name(node: Any, lang: str = "") -> str | None:
    names: list[str] = []
    anc = node.parent()
    while anc is not None:
        if anc.kind() in (
            "class_definition",
            "class_declaration",
            "object_declaration",
            "class_specifier",
            "struct_specifier",
            "struct_declaration",
            "record_declaration",
            "class",
            "module",
        ):
            cname = _extract_sg_node_name(anc, lang)
            if cname:
                names.append(cname)
        anc = anc.parent()
    return "::".join(reversed(names)) if names else None


def extract_decorator_info(node: Any, lang: str = "") -> tuple[int, list[str]]:
    """Return (effective_1based_start_line, normalized_decorator_strings) for a class or function node."""
    rng = node.range()
    start_line = rng.start.line + 1
    decorators: list[str] = []

    # 1. Check parent wrapper node first (Python decorated_definition, TS/JS export_statement)
    parent = node.parent()
    if parent is not None:
        pkind = parent.kind()
        if pkind == "decorated_definition":
            start_line = min(start_line, parent.range().start.line + 1)
            for ch in parent.children():
                if ch.kind() == "decorator":
                    d_txt = re.sub(r"\s+", " ", ch.text().strip())
                    if d_txt not in decorators:
                        decorators.append(d_txt)
            return start_line, decorators
        if pkind == "export_statement":
            exp_prev_decos: list[str] = []
            eprev = parent.prev()
            while eprev is not None:
                ekind = eprev.kind()
                if ekind in ("decorator", "attribute_item"):
                    start_line = min(start_line, eprev.range().start.line + 1)
                    exp_prev_decos.append(re.sub(r"\s+", " ", eprev.text().strip()))
                    eprev = eprev.prev()
                elif ekind in ("comment", "line_comment", "block_comment"):
                    eprev = eprev.prev()
                else:
                    break
            if exp_prev_decos:
                exp_prev_decos.reverse()
                for d_txt in exp_prev_decos:
                    if d_txt not in decorators:
                        decorators.append(d_txt)
            for ch in parent.children():
                if ch.kind() == "decorator":
                    start_line = min(start_line, ch.range().start.line + 1)
                    d_txt = re.sub(r"\s+", " ", ch.text().strip())
                    if d_txt not in decorators:
                        decorators.append(d_txt)

    if lang == "python":
        return start_line, decorators

    if lang == "csharp":
        for ch in node.children():
            if ch.kind() == "attribute_list":
                start_line = min(start_line, ch.range().start.line + 1)
                d_txt = re.sub(r"\s+", " ", ch.text().strip())
                if d_txt and d_txt not in decorators:
                    decorators.append(d_txt)
    elif lang in ("java", "kotlin"):
        for ch in node.children():
            if ch.kind() == "modifiers":
                for mod in ch.children():
                    if mod.kind() in ("annotation", "marker_annotation"):
                        start_line = min(start_line, mod.range().start.line + 1)
                        d_txt = re.sub(r"\s+", " ", mod.text().strip())
                        if d_txt and d_txt not in decorators:
                            decorators.append(d_txt)
            elif ch.kind() in ("annotation", "marker_annotation"):
                start_line = min(start_line, ch.range().start.line + 1)
                d_txt = re.sub(r"\s+", " ", ch.text().strip())
                if d_txt and d_txt not in decorators:
                    decorators.append(d_txt)

    # 2. Check preceding sibling decorator / attribute_item nodes (e.g. Rust #[...], TS method @decorator)
    sibling_decos: list[str] = []
    prev = node.prev()
    while prev is not None:
        pkind = prev.kind()
        if pkind in ("decorator", "attribute_item"):
            start_line = min(start_line, prev.range().start.line + 1)
            sibling_decos.append(re.sub(r"\s+", " ", prev.text().strip()))
            prev = prev.prev()
        elif pkind in ("comment", "line_comment", "block_comment"):
            prev = prev.prev()
        else:
            break
    if sibling_decos:
        sibling_decos.reverse()
        decorators.extend(sibling_decos)

    return start_line, decorators


def _ts_object_pair_value(obj_node: Any, key_name: str) -> Any | None:
    """Return the value node for a direct ``pair`` property matching ``key_name`` on a JS/TS ``object`` node."""
    for prop in obj_node.children():
        if prop.kind() != "pair":
            continue
        k = prop.field("key")
        if k is None:
            continue
        if k.text().strip().strip("'\"") == key_name:
            return prop.field("value")
    return None


def extract_ts_test_call_title(c: Any) -> str | None:
    """Extract runnable test title from TS/JS it/test/fit/ftest (.each/.concurrent/.only) and Deno.test call_expression.

    Disabled test modifiers (.skip, .todo, .fixme, xit, xtest) and suite-only describe(...) wrappers are excluded.
    """
    fn_ident = c.field("function")
    if fn_ident is None:
        return None
    fn_text = re.sub(r"\s+", " ", fn_ident.text().strip())
    is_deno = bool(re.match(r"^Deno\s*\.\s*test$", fn_text))
    is_direct_or_member = (
        fn_text in ("it", "test", "fit", "ftest")
        or is_deno
        or bool(
            re.match(
                r"^(?:it|test|fit|ftest)(?:\s*\.\s*(?:only|concurrent|serial|sequential|parallel|fails))+$",
                fn_text,
            )
        )
    )
    is_parameterized_each = bool(
        re.match(
            r"^(?:it|test|fit|ftest)(?:\s*\.\s*(?:only|concurrent|serial|sequential|parallel|fails))*\s*\.\s*each\s*(?:<|\(|`|$)",
            fn_text,
        )
    )
    if not (is_direct_or_member or is_parameterized_each):
        return None

    # Skip tests nested inside a skipped suite (describe.skip / test.describe.skip / xdescribe / context.skip / suite.skip)
    anc = c.parent()
    while anc is not None:
        if anc.kind() == "call_expression":
            anc_fn = anc.field("function")
            if anc_fn is not None:
                anc_fn_txt = re.sub(r"\s+", " ", anc_fn.text().strip())
                if re.match(
                    r"^(?:"
                    r"(?:test\s*\.\s*describe|describe|context|suite|fdescribe)"
                    r"(?:\s*\.\s*(?:only|serial|parallel|concurrent|sequential|fails|shuffle))*"
                    r"\s*\.\s*(?:skip|todo|fixme)"
                    r"(?:\s*\.\s*(?:only|serial|parallel|concurrent|sequential|fails|shuffle|skip|todo|fixme))*"
                    r"|xdescribe|xcontext"
                    r")(?:\b|$)",
                    anc_fn_txt,
                ):
                    return None
        anc = anc.parent()

    args = c.field("arguments")
    if args is None:
        return None
    arg_children = [
        ch
        for ch in args.children()
        if ch.kind() not in ("comment", "line_comment", "block_comment") and ch.text() not in ("(", ")", ",")
    ]
    first_arg = arg_children[0] if arg_children else None
    if first_arg is None:
        return None
    raw_arg = first_arg.text().strip()
    if is_deno:
        for ch in arg_children:
            if ch.kind() == "object":
                ign_val = _ts_object_pair_value(ch, "ignore")
                if ign_val is not None and ign_val.text().strip() == "true":
                    return None
    if (
        first_arg.kind() in ("string", "template_string")
        and len(raw_arg) >= 2
        and raw_arg[0] in ("'", '"', "`")
        and raw_arg[-1] == raw_arg[0]
    ):
        title = raw_arg[1:-1]
        return title if title else None
    if is_deno:
        if first_arg.kind() == "object":
            name_val = _ts_object_pair_value(first_arg, "name")
            if name_val is not None and name_val.kind() in ("string", "template_string"):
                raw_name = name_val.text().strip()
                if (
                    len(raw_name) >= 2
                    and raw_name[0] in ("'", '"', "`")
                    and raw_name[-1] == raw_name[0]
                    and raw_name[1:-1]
                ):
                    return raw_name[1:-1]
            if len(arg_children) >= 2 and arg_children[1].kind() in (
                "function_expression",
                "function",
                "generator_function",
            ):
                fn_name_node = arg_children[1].field("name")
                if fn_name_node is not None and fn_name_node.text().strip():
                    return fn_name_node.text().strip()
        elif first_arg.kind() in ("function_expression", "function", "generator_function"):
            fn_name_node = first_arg.field("name")
            if fn_name_node is not None and fn_name_node.text().strip():
                return fn_name_node.text().strip()
        else:
            m_fn = re.match(r"^(?:async\s+)?function\s*\*?\s+([A-Za-z_$][A-Za-z0-9_$]*)", raw_arg)
            if m_fn and m_fn.group(1):
                return m_fn.group(1)
    return None


def extract_go_subtests(fn_node: Any, lines: list[str]) -> list[tuple[str, int, int, str]]:
    """Return (subtest_name, start_line_1based, end_line_1based, full_text) for t.Run/b.Run calls inside a Go test function."""
    subtests: list[tuple[str, int, int, str]] = []
    for sub_call in fn_node.find_all(kind="call_expression"):
        sub_fn = sub_call.field("function")
        if sub_fn is None or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*\.Run$", sub_fn.text().strip()):
            continue
        args = sub_call.field("arguments")
        if args is None:
            continue
        first_arg = next(
            (
                ch
                for ch in args.children()
                if ch.kind() not in ("comment", "line_comment", "block_comment") and ch.text() not in ("(", ")", ",")
            ),
            None,
        )
        if first_arg is None:
            continue
        raw_arg = first_arg.text().strip()
        if not (
            first_arg.kind() in ("interpreted_string_literal", "raw_string_literal")
            and len(raw_arg) >= 2
            and raw_arg[0] in ('"', "`", "'")
            and raw_arg[-1] == raw_arg[0]
        ):
            continue
        sub_name = raw_arg[1:-1]
        if not sub_name:
            continue
        srng = sub_call.range()
        s_start = srng.start.line + 1
        s_end = srng.end.line + 1
        s_prefix = _extract_preceding_context(lines, s_start)
        s_text = f"{s_prefix}\n{sub_call.text()}" if s_prefix else sub_call.text()
        subtests.append((sub_name, s_start, s_end, s_text))
    return subtests


def iter_test_function_spans(file_path: Path | str, content: str | None = None) -> list[tuple[str, int, int, str]]:
    """Yield (test_name, line_start, line_end, full_text) for every test function/subtest in file_path."""
    p = Path(file_path)
    lang = AST_LANGUAGE_MAP.get(p.suffix.lower())
    if not lang:
        return []

    if content is None:
        try:
            content = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []

    if lang == "php":
        return extract_php_test_spans(content)

    spans: list[tuple[str, int, int, str]] = []
    sg_lang = "tsx" if lang in ("vue", "svelte") else lang
    blocks = _extract_sfc_script_blocks(content) if lang in ("vue", "svelte") else [(content, 0)]

    for block_text, line_offset in blocks:
        block_path = p.with_suffix(".ts") if lang in ("vue", "svelte") else p
        work_block = _strip_commented_out_code_blocks(block_text, block_path)
        parse_block = _blank_cpp_export_macros(work_block) if sg_lang in ("c", "cpp") else work_block
        try:
            root = SgRoot(parse_block, sg_lang)
            node = root.root()
        except (RuntimeError, ValueError):
            continue

        lines = work_block.splitlines()
        fn_nodes: list[Any] = []
        if sg_lang == "python":
            fn_nodes = node.find_all(kind="function_definition")
        elif sg_lang in ("typescript", "tsx", "javascript", "jsx"):
            fn_nodes = node.find_all(kind="function_declaration")
            calls = node.find_all(kind="call_expression")
            for c in calls:
                t_title = extract_ts_test_call_title(c)
                if t_title:
                    rng = c.range()
                    start_line = rng.start.line + 1
                    prefix = _extract_preceding_context(lines, start_line)
                    c_text = f"{prefix}\n{c.text()}" if prefix else c.text()
                    spans.append((t_title, start_line + line_offset, rng.end.line + 1 + line_offset, c_text))
        elif sg_lang in ("go", "kotlin", "swift"):
            fn_nodes = node.find_all(kind="function_declaration")
        elif sg_lang == "rust":
            fn_nodes = node.find_all(kind="function_item")
        elif sg_lang in ("java", "csharp"):
            fn_nodes = node.find_all(kind="method_declaration")
        elif sg_lang in ("c", "cpp"):
            fn_nodes = node.find_all(kind="function_definition")
        elif sg_lang == "ruby":
            fn_nodes = node.find_all(kind="method") + node.find_all(kind="singleton_method")
        elif sg_lang == "php":
            fn_nodes = node.find_all(kind="function_definition") + node.find_all(kind="method_declaration")

        for fn in fn_nodes:
            fname = _extract_sg_node_name(fn, sg_lang)
            if not fname:
                continue
            rng = fn.range()
            dec_start, dec_list = extract_decorator_info(fn, sg_lang)
            if any(
                re.match(
                    r"^(?:@(?:(?:[\w.]+\.)?(?:pytest\.mark\.skip|unittest\.skip|Disabled|Ignore))(?:\s*\(|$)|#\[\s*ignore\b)",
                    d,
                )
                or (
                    sg_lang == "csharp"
                    and (
                        bool(
                            re.search(
                                r"(?:^|\[|,)\s*(?:method\s*:\s*)?(?:[\w.]+\.)?Ignore(?:Attribute)?\b",
                                d,
                                re.IGNORECASE,
                            )
                        )
                        or _has_csharp_xunit_skip_attr(d)
                    )
                )
                for d in dec_list
            ):
                continue
            start_line = dec_start
            parent = fn.parent()
            if parent and parent.kind() in ("decorated_definition",):
                base_text = parent.text()
            elif dec_list and sg_lang == "rust":
                if dec_start - 1 < rng.start.line:
                    head_lines = "\n".join(lines[max(0, dec_start - 1) : rng.start.line])
                    base_text = f"{head_lines}\n{fn.text()}"
                else:
                    base_text = f"{chr(10).join(dec_list)}\n{fn.text()}"
            else:
                base_text = fn.text()
            prefix = _extract_preceding_context(lines, start_line)
            full_text = f"{prefix}\n{base_text}" if prefix else base_text

            is_java_kt_test_anno = sg_lang in ("java", "kotlin") and any(
                re.match(
                    r"^@(?:[\w.]+\.)?(?:Test|ParameterizedTest|RepeatedTest|TestFactory|TestTemplate)\b",
                    d,
                )
                for d in dec_list
            )
            is_test = (
                fname.startswith("test_")
                or fname.endswith("_test")
                or (fname.startswith("Test") and sg_lang != "python")
                or (fname.startswith("test") and sg_lang != "python")
                or (sg_lang == "rust" and any(_RUST_TEST_ATTR_RE.search(d) for d in dec_list))
                or is_java_kt_test_anno
                or (
                    sg_lang == "csharp"
                    and any(
                        bool(
                            re.search(
                                r"(?:^|\[|,)\s*(?:method\s*:\s*)?(?:[\w.]+\.)?(?:Fact|Theory|Test|TestCase|TestCaseSource|TestMethod|DataTestMethod)(?:Attribute)?\s*(?:\(|\]|,)",
                                d,
                            )
                        )
                        for d in dec_list
                    )
                )
            )
            if not is_test:
                continue

            eff_start = start_line + line_offset
            end_line = rng.end.line + 1 + line_offset
            cls_name = enclosing_class_name(fn, sg_lang)
            if cls_name:
                spans.append((f"{cls_name}::{fname}", eff_start, end_line, full_text))
            spans.append((fname, eff_start, end_line, full_text))

            if sg_lang == "go":
                for sub_name, s_start, s_end, sub_text in extract_go_subtests(fn, lines):
                    for skey in (f"{fname}/{sub_name}", f"{fname}::{sub_name}", sub_name):
                        spans.append((skey, s_start + line_offset, s_end + line_offset, sub_text))

    return spans


_CALLBACK_HEADER_OPEN_BRACE_RE = re.compile(r"(?:=>|\bfunc(?:tion)?\b|\bfn\s*\().*\{\s*$")
_RUBY_DO_BLOCK_OPEN_RE = re.compile(r"\bdo(?:\s*\|[^|]*\|)?\s*$")


def _strip_header_line_comment(stripped: str, *, is_rust: bool = False) -> str:
    """Strip trailing `#`/`//` comments and blank string literal interiors while preserving Rust lifetimes/`#[...]`."""
    in_q: str | None = None
    out: list[str] = []
    i = 0
    n = len(stripped)
    while i < n:
        ch = stripped[i]
        if in_q is not None:
            if ch == "\\" and i + 1 < n:
                out.append("  ")
                i += 2
                continue
            if ch == in_q:
                in_q = None
                out.append(ch)
            else:
                out.append(" ")
            i += 1
            continue
        if is_rust and ch == "'" and _RUST_LIFETIME_AT_START_RE.match(stripped[i : i + 64]):
            out.append(ch)
            i += 1
            continue
        if ch in ("'", '"', "`"):
            in_q = ch
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and stripped[i + 1] == "/":
            return "".join(out).rstrip()
        if ch == "#" and not (i == 0 and stripped.startswith("#[")):
            return "".join(out).rstrip()
        out.append(ch)
        i += 1
    return "".join(out).rstrip()


def _has_function_level_fixture(
    fslice: str,
    inv_pattern: re.Pattern[str] = INVARIANT_PATTERN,
    *,
    rel_path: str = "",
) -> bool:
    """Return True if eidos:fixture appears in the function header, docstring, or leading standalone comment."""
    if "eidos:fixture" not in fslice:
        return False
    lines = fslice.splitlines()
    if not lines:
        return False

    rel_low = rel_path.lower()
    is_py_file = rel_low.endswith((".py", ".pyi"))
    is_rust = rel_low.endswith(".rs") or any(
        ln.lstrip().startswith(("#[", "fn ", "pub fn ", "async fn ", "pub async fn ")) for ln in lines[:6]
    )

    idx = 0
    seen_fn_decl = False
    is_def_decl = False
    decorator_depth = 0
    sig_paren_depth = 0
    sig_bracket_depth = 0
    while idx < len(lines):
        line = lines[idx]
        if "eidos:fixture" in line:
            return True
        idx += 1
        stripped = line.strip()
        if not stripped:
            continue
        comment_free = _strip_header_line_comment(stripped, is_rust=is_rust)
        if not comment_free:
            continue
        if not seen_fn_decl:
            if decorator_depth > 0 or stripped.startswith("@") or stripped.startswith("#["):
                decorator_depth += sum(1 for c in comment_free if c in "([{") - sum(
                    1 for c in comment_free if c in ")]}"
                )
                if decorator_depth < 0:
                    decorator_depth = 0
                continue
            seen_fn_decl = True
            is_def_decl = bool(re.match(r"^(?:async\s+)?def\b", comment_free))
        sig_paren_depth += comment_free.count("(") - comment_free.count(")")
        if sig_paren_depth < 0:
            sig_paren_depth = 0
        sig_bracket_depth += comment_free.count("[") - comment_free.count("]")
        if sig_bracket_depth < 0:
            sig_bracket_depth = 0
        if (
            sig_paren_depth == 0
            and sig_bracket_depth == 0
            and (
                comment_free.endswith(":")
                or comment_free.endswith("{")
                or (is_def_decl and not is_py_file and "->" not in comment_free and not comment_free.endswith("\\"))
                or _RUBY_DO_BLOCK_OPEN_RE.search(comment_free) is not None
            )
        ):
            break
        if (
            not is_def_decl
            and sig_paren_depth == 1
            and sig_bracket_depth == 0
            and comment_free.endswith("{")
            and not comment_free.endswith("{}")
            and _CALLBACK_HEADER_OPEN_BRACE_RE.search(comment_free) is not None
        ):
            break

    while idx < len(lines) and not lines[idx].strip():
        idx += 1

    if idx < len(lines):
        stripped = lines[idx].lstrip()
        for quote in ('"""', "'''", 'r"""', "r'''"):
            if stripped.startswith(quote):
                raw_quote = quote[-3:]
                if "eidos:fixture" in lines[idx]:
                    return True
                rest_after_open = stripped[len(quote) :]
                idx += 1
                if raw_quote not in rest_after_open:
                    while idx < len(lines):
                        if "eidos:fixture" in lines[idx]:
                            return True
                        if raw_quote in lines[idx]:
                            idx += 1
                            break
                        idx += 1
                break

    while idx < len(lines):
        stripped = lines[idx].strip()
        if not stripped:
            idx += 1
            continue
        if stripped.startswith("/*"):
            while idx < len(lines):
                cur_line = lines[idx]
                if "eidos:fixture" in cur_line and not inv_pattern.search(cur_line):
                    return True
                idx += 1
                if "*/" in cur_line:
                    break
            continue
        if stripped.startswith("#") or stripped.startswith("//"):
            if "eidos:fixture" in stripped and not inv_pattern.search(stripped):
                return True
            idx += 1
            continue
        break

    return False


_TS_JS_TEST_EXTS = frozenset({".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts"})
_TS_SCAN_HINT_RE = re.compile(r"\b(?:describe|xdescribe|fdescribe|xcontext|xit|xtest)\b|\.\s*(?:skip|todo|fixme)\b")
_TS_CALL_HEAD_NAMES = frozenset(
    {
        "test",
        "it",
        "fit",
        "ftest",
        "describe",
        "xit",
        "xtest",
        "xdescribe",
        "xcontext",
        "fdescribe",
        "context",
        "suite",
        "Deno",
    }
)
_TS_SKIP_MODS = frozenset({"skip", "todo", "fixme"})
_TS_ACTIVE_MODS = frozenset({"only", "concurrent", "serial", "sequential", "parallel", "fails"})
_TS_SUITE_MODS = _TS_ACTIVE_MODS | frozenset({"shuffle"})
_TS_ALL_MODS = _TS_SUITE_MODS | _TS_SKIP_MODS


def _build_js_regex_end_map(text: str) -> dict[int, int]:
    """Map JS/TS regex literal start offsets to exclusive end offsets via ``SgRoot``."""
    if "/" not in text:
        return {}
    try:
        root = SgRoot(text, "tsx").root()
    except (RuntimeError, ValueError):
        return {}
    return {rx.range().start.index: rx.range().end.index for rx in root.find_all(kind="regex")}


def _skip_js_template_literal(text: str, pos: int, regex_ends: dict[int, int] | None = None) -> int:
    """Given ``text[pos] == '`'``, return index past matching closing backtick honoring nested ``${...}``."""
    n = len(text)
    if pos < 0 or pos >= n or text[pos] != "`":
        return pos
    i = pos + 1
    in_tmpl = True
    brace_stack: list[int] = []
    while i < n:
        ch = text[i]
        if in_tmpl:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == "$" and i + 1 < n and text[i + 1] == "{":
                brace_stack.append(0)
                in_tmpl = False
                i += 2
                continue
            if ch == "`":
                i += 1
                if not brace_stack:
                    return i
                in_tmpl = False
                continue
            i += 1
            continue
        if ch == "/" and i + 1 < n:
            nxt = text[i + 1]
            if nxt == "/":
                nl = text.find("\n", i + 2)
                i = n if nl == -1 else nl + 1
                continue
            if nxt == "*":
                end_blk = text.find("*/", i + 2)
                i = n if end_blk == -1 else end_blk + 2
                continue
            rx_end = regex_ends.get(i, -1) if regex_ends is not None else -1
            if rx_end != -1:
                i = rx_end
                continue
        if ch in ("'", '"'):
            q = ch
            i += 1
            while i < n and text[i] not in ("\r", "\n"):
                if text[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if text[i] == q:
                    i += 1
                    break
                i += 1
            continue
        if ch == "`":
            in_tmpl = True
            i += 1
            continue
        if ch == "{":
            brace_stack[-1] += 1
        elif ch == "}":
            if brace_stack[-1] > 0:
                brace_stack[-1] -= 1
            else:
                brace_stack.pop()
                in_tmpl = True
        i += 1
    return n


def _skip_js_balanced_parens(text: str, open_paren: int, regex_ends: dict[int, int] | None = None) -> int:
    """Given ``text[open_paren] == '('``, return index past matching ``)`` honoring comments, strings, templates, and regexes."""
    n = len(text)
    if open_paren < 0 or open_paren >= n or text[open_paren] != "(":
        return open_paren
    depth = 0
    i = open_paren
    while i < n:
        ch = text[i]
        if ch == "/" and i + 1 < n:
            nxt = text[i + 1]
            if nxt == "/":
                nl = text.find("\n", i + 2)
                i = n if nl == -1 else nl + 1
                continue
            if nxt == "*":
                end_blk = text.find("*/", i + 2)
                i = n if end_blk == -1 else end_blk + 2
                continue
            rx_end = regex_ends.get(i, -1) if regex_ends is not None else -1
            if rx_end != -1:
                i = rx_end
                continue
        if ch in ("'", '"'):
            q = ch
            i += 1
            while i < n and text[i] not in ("\r", "\n"):
                if text[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if text[i] == q:
                    i += 1
                    break
                i += 1
            continue
        if ch == "`":
            i = _skip_js_template_literal(text, i, regex_ends)
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return n


def _parse_js_str_lit(text: str, pos: int) -> tuple[str, int] | None:
    """If ``text[pos]`` opens a JS string or template literal, return ``(inner_text, end_idx)``."""
    n = len(text)
    if pos < 0 or pos >= n:
        return None
    ch = text[pos]
    if ch in ("'", '"'):
        i = pos + 1
        while i < n and text[i] not in ("\r", "\n"):
            if text[i] == "\\" and i + 1 < n:
                i += 2
                continue
            if text[i] == ch:
                return text[pos + 1 : i], i + 1
            i += 1
        return None
    if ch == "`":
        end_idx = _skip_js_template_literal(text, pos)
        if end_idx > pos + 1 and text[end_idx - 1] == "`":
            return text[pos + 1 : end_idx - 1], end_idx
    return None


def _parse_ts_test_call_head(text: str, pos: int) -> tuple[str, int] | None:
    """Parse a JS/TS test or suite call head at ``pos`` up to its opening ``(``.

    Returns ``(kind, open_paren_idx)`` with ``kind`` in ``('disabled', 'suite', 'active')``, or ``None``.
    Handles Playwright ``test.describe(.skip/.todo/.fixme)``, chained modifiers, and nested-paren ``.each(...)``.
    """
    n = len(text)
    if pos < 0 or pos >= n:
        return None
    if pos > 0 and (text[pos - 1].isalnum() or text[pos - 1] in "_$."):
        return None
    i = pos
    while i < n and (text[i].isalnum() or text[i] in "_$"):
        i += 1
    head = text[pos:i]
    if head not in _TS_CALL_HEAD_NAMES:
        return None

    segs = [head]
    while i < n:
        j = i
        while j < n and text[j] in " \t\r\n":
            j += 1
        if j >= n or text[j] != ".":
            i = j
            break
        j += 1
        while j < n and text[j] in " \t\r\n":
            j += 1
        seg_start = j
        while j < n and (text[j].isalnum() or text[j] in "_$"):
            j += 1
        seg = text[seg_start:j]
        if not seg:
            return None
        if seg == "each":
            while j < n and text[j] in " \t\r\n":
                j += 1
            if j < n and text[j] == "<":
                # Skip optional TypeScript generic type arguments on .each<Case>([...])(...)
                ang_d = 0
                k = j
                while k < n:
                    ck = text[k]
                    if ck in ("'", '"'):
                        parsed_s = _parse_js_str_lit(text, k)
                        if parsed_s is not None:
                            k = parsed_s[1]
                            continue
                    elif ck == "`":
                        k = _skip_js_template_literal(text, k)
                        continue
                    elif ck == "<":
                        ang_d += 1
                    elif ck == ">" and (k == j or text[k - 1] != "="):
                        ang_d -= 1
                        if ang_d == 0:
                            j = k + 1
                            break
                    k += 1
                else:
                    return None
                while j < n and text[j] in " \t\r\n":
                    j += 1
            if j >= n:
                return None
            if text[j] == "(":
                each_end = _skip_js_balanced_parens(text, j)
                if each_end <= j or text[each_end - 1] != ")":
                    return None
                i = each_end
            elif text[j] == "`":
                each_end = _skip_js_template_literal(text, j)
                if each_end <= j + 1 or text[each_end - 1] != "`":
                    return None
                i = each_end
            else:
                return None
            while i < n and text[i] in " \t\r\n":
                i += 1
            break
        segs.append(seg)
        i = j

    if i >= n or text[i] != "(":
        return None

    rem = segs[1:]
    if head == "Deno":
        return ("active", i) if segs == ["Deno", "test"] else None
    if head in ("xit", "xtest", "xdescribe", "xcontext"):
        return ("disabled", i) if all(s in _TS_ALL_MODS for s in rem) else None
    if head == "fdescribe":
        if any(s in _TS_SKIP_MODS for s in rem) and all(s in _TS_ALL_MODS for s in rem):
            return ("disabled", i)
        return ("suite", i) if all(s in _TS_SUITE_MODS for s in rem) else None
    if head == "test" and rem and rem[0] == "describe":
        drem = rem[1:]
        if any(s in _TS_SKIP_MODS for s in drem) and all(s in _TS_ALL_MODS for s in drem):
            return ("disabled", i)
        return ("suite", i) if all(s in _TS_SUITE_MODS for s in drem) else None
    if head == "describe":
        if any(s in _TS_SKIP_MODS for s in rem) and all(s in _TS_ALL_MODS for s in rem):
            return ("disabled", i)
        return ("suite", i) if all(s in _TS_SUITE_MODS for s in rem) else None
    if head in ("context", "suite"):
        if any(s in _TS_SKIP_MODS for s in rem) and all(s in _TS_ALL_MODS for s in rem):
            return ("disabled", i)
        return None
    if head in ("test", "it", "fit", "ftest"):
        if any(s in _TS_SKIP_MODS for s in rem) and all(s in _TS_ALL_MODS for s in rem):
            return ("disabled", i)
        return ("active", i) if all(s in _TS_ACTIVE_MODS for s in rem) else None
    return None


def _rewind_ts_attached_comment_lines(text: str, line_start: int, min_pos: int) -> int:
    """Walk backward across immediately preceding comment-only lines attached to a disabled or suite call."""
    cur = line_start
    while cur > min_pos:
        prev_nl = text.rfind("\n", min_pos, cur - 1)
        cand_start = min_pos if prev_nl == -1 else prev_nl + 1
        prev_line = text[cand_start : cur - 1].strip()
        if prev_line.startswith("//"):
            cur = cand_start
            continue
        if prev_line.endswith("*/"):
            open_blk = text.rfind("/*", min_pos, cur - 1)
            if open_blk != -1:
                close_blk = text.find("*/", open_blk + 2, cur)
                if close_blk != -1 and not text[close_blk + 2 : cur].strip():
                    blk_line_nl = text.rfind("\n", min_pos, open_blk)
                    blk_line_start = min_pos if blk_line_nl == -1 else blk_line_nl + 1
                    if not text[blk_line_start:open_blk].strip():
                        cur = blk_line_start
                        continue
        break
    return cur


def _collect_ts_span_titles(span: str) -> set[str]:
    """Collect string-literal test/suite titles inside a disabled JS/TS call span (comment/string/regex-aware)."""
    titles: set[str] = set()
    regex_ends = _build_js_regex_end_map(span)
    n = len(span)
    pos = 0
    while pos < n:
        ch = span[pos]
        if ch == "/" and pos + 1 < n:
            nxt = span[pos + 1]
            if nxt == "/":
                nl = span.find("\n", pos + 2)
                pos = n if nl == -1 else nl + 1
                continue
            if nxt == "*":
                end_blk = span.find("*/", pos + 2)
                pos = n if end_blk == -1 else end_blk + 2
                continue
            rx_end = regex_ends.get(pos, -1)
            if rx_end != -1:
                pos = rx_end
                continue
        if ch in ("'", '"'):
            parsed = _parse_js_str_lit(span, pos)
            if parsed is not None:
                pos = parsed[1]
                continue
        if ch == "`":
            pos = _skip_js_template_literal(span, pos, regex_ends)
            continue
        if ch in ("t", "i", "d", "x", "f", "c", "s", "D"):
            head = _parse_ts_test_call_head(span, pos)
            if head is not None:
                _, open_paren = head
                arg_pos = open_paren + 1
                while arg_pos < n and span[arg_pos] in " \t\r\n":
                    arg_pos += 1
                parsed = _parse_js_str_lit(span, arg_pos)
                if parsed is not None:
                    titles.add(parsed[0])
                    pos = parsed[1]
                    continue
                pos = open_paren + 1
                continue
        pos += 1
    return titles


def scan_and_strip_ts_calls(content: str) -> tuple[str, set[str], set[str]]:
    """Comment/string/regex-aware single-pass TS/JS test scanner returning ``(stripped_code, active_titles, all_titles)``."""
    if not _TS_SCAN_HINT_RE.search(content):
        return content, set(), set()

    n = len(content)
    regex_ends = _build_js_regex_end_map(content)
    pos = 0
    last_emit = 0
    chunks: list[str] = []
    saw_disabled_or_suite = False
    has_active_call = False
    active_titles: set[str] = set()
    all_titles: set[str] = set()

    while pos < n:
        ch = content[pos]
        if ch == "/" and pos + 1 < n:
            nxt = content[pos + 1]
            if nxt == "/":
                nl = content.find("\n", pos + 2)
                pos = n if nl == -1 else nl + 1
                continue
            if nxt == "*":
                end_blk = content.find("*/", pos + 2)
                pos = n if end_blk == -1 else end_blk + 2
                continue
            rx_end = regex_ends.get(pos, -1)
            if rx_end != -1:
                pos = rx_end
                continue
        if ch in ("'", '"'):
            q = ch
            pos += 1
            while pos < n and content[pos] not in ("\r", "\n"):
                if content[pos] == "\\" and pos + 1 < n:
                    pos += 2
                    continue
                if content[pos] == q:
                    pos += 1
                    break
                pos += 1
            continue
        if ch == "`":
            pos = _skip_js_template_literal(content, pos, regex_ends)
            continue

        if ch in ("t", "i", "d", "x", "f", "c", "s", "D"):
            head = _parse_ts_test_call_head(content, pos)
            if head is not None:
                kind, open_paren = head
                if kind == "disabled":
                    saw_disabled_or_suite = True
                    line_start = max(last_emit, content.rfind("\n", 0, pos) + 1)
                    if not content[line_start:pos].strip():
                        drop_start = _rewind_ts_attached_comment_lines(content, line_start, last_emit)
                    else:
                        drop_start = pos
                    end_idx = _skip_js_balanced_parens(content, open_paren, regex_ends)
                    all_titles.update(_collect_ts_span_titles(content[pos:end_idx]))
                    chunks.append(content[last_emit:drop_start])
                    last_emit = end_idx
                    pos = end_idx
                    continue

                if kind == "suite":
                    saw_disabled_or_suite = True
                    arg_pos = open_paren + 1
                    while arg_pos < n and content[arg_pos] in " \t\r\n":
                        arg_pos += 1
                    parsed = _parse_js_str_lit(content, arg_pos)
                    line_start = max(last_emit, content.rfind("\n", 0, pos) + 1)
                    if not content[line_start:pos].strip():
                        drop_start = _rewind_ts_attached_comment_lines(content, line_start, last_emit)
                        indent_ws = content[line_start:pos]
                    else:
                        drop_start = pos
                        indent_ws = ""
                    if parsed is not None:
                        title, str_end = parsed
                        all_titles.add(title)
                        chunks.append(content[last_emit:drop_start])
                        chunks.append(f'{indent_ws}{content[pos:arg_pos]}""')
                        last_emit = str_end
                        pos = str_end
                    else:
                        chunks.append(content[last_emit:drop_start])
                        chunks.append(f"{indent_ws}{content[pos : open_paren + 1]}")
                        last_emit = open_paren + 1
                        pos = open_paren + 1
                    continue

                if kind == "active":
                    arg_pos = open_paren + 1
                    while arg_pos < n and content[arg_pos] in " \t\r\n":
                        arg_pos += 1
                    if arg_pos < n and content[arg_pos] != ")":
                        has_active_call = True
                        parsed = _parse_js_str_lit(content, arg_pos)
                        if parsed is not None:
                            title, str_end = parsed
                            active_titles.add(title)
                            all_titles.add(title)
                            pos = str_end
                            continue
                    pos = open_paren + 1
                    continue

        pos += 1

    if not saw_disabled_or_suite:
        return content, active_titles, set()
    if not has_active_call:
        return "", set(), all_titles
    chunks.append(content[last_emit:])
    return "".join(chunks), active_titles, all_titles


def extract_test_file_cache_payload(
    rel_path: str,
    content: str,
    ast_idx: Any = None,
    *,
    default_indexer_factory: Any = None,
) -> tuple[dict[str, list[str]], list[str], str, str]:
    """Extract fixture-filtered test function tokens and file-level tokens in a single AST pass."""
    if ast_idx is None:
        if default_indexer_factory is None:
            raise ValueError("ast_idx or default_indexer_factory is required")
        ast_idx = default_indexer_factory()
    ext = Path(rel_path).suffix.lower()
    is_ts_js = ext in _TS_JS_TEST_EXTS
    has_fixture = "eidos:fixture" in content
    cleaned_content = _strip_commented_out_code_blocks(content, rel_path)
    raw_funcs = ast_idx.list_test_functions(rel_path, cleaned_content)
    if is_ts_js:
        stripped_ts, active_titles, all_titles = scan_and_strip_ts_calls(cleaned_content)
        rejected_titles = (all_titles - active_titles) if stripped_ts != cleaned_content else set()
    else:
        stripped_ts = cleaned_content
        rejected_titles = set()
    functions: dict[str, list[str]] = {}
    for fname, fslice in raw_funcs.items():
        if fname in rejected_titles:
            continue
        if not has_fixture:
            fn_tokens = list(dict.fromkeys(INV_OR_POL_TOKEN_RE.findall(fslice)))
        elif _has_function_level_fixture(fslice, INVARIANT_PATTERN, rel_path=rel_path):
            fn_tokens = list(
                dict.fromkeys(
                    tok
                    for line in fslice.splitlines()
                    if "eidos:fixture" not in line
                    for tok in INV_OR_POL_TOKEN_RE.findall(line)
                    if tok.startswith("POL-")
                )
            )
        else:
            fn_tokens = list(
                dict.fromkeys(
                    tok
                    for line in fslice.splitlines()
                    if "eidos:fixture" not in line
                    for tok in INV_OR_POL_TOKEN_RE.findall(line)
                )
            )
        if fn_tokens:
            functions[fname] = fn_tokens

    if ext == ".php":
        file_tokens_list = list(dict.fromkeys(tok for tokens in functions.values() for tok in tokens))
    else:
        token_source = stripped_ts if is_ts_js else cleaned_content
        if not has_fixture:
            file_tokens_list = list(dict.fromkeys(INV_OR_POL_TOKEN_RE.findall(token_source)))
        else:
            file_tokens_list = list(
                dict.fromkeys(
                    tok
                    for line in token_source.splitlines()
                    if "eidos:fixture" not in line
                    for tok in INV_OR_POL_TOKEN_RE.findall(line)
                )
            )
        if is_ts_js and functions:
            for fn_toks in functions.values():
                for tok in fn_toks:
                    if tok not in file_tokens_list:
                        file_tokens_list.append(tok)
    return (
        functions,
        file_tokens_list,
        orjson.dumps(functions, option=orjson.OPT_SORT_KEYS).decode("utf-8"),
        orjson.dumps(file_tokens_list).decode("utf-8"),
    )
