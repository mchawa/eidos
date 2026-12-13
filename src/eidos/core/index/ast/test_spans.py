"""Polyglot AST test-function span, subtest, and eidos:fixture header extraction (CMP-AST-SYMBOL-INDEXER)."""

from __future__ import annotations

import contextlib
import re
from pathlib import Path
from typing import Any

import orjson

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
    parse_sg_root,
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
            "mod_item",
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


_TS_DESCRIBE_FN_RE = re.compile(
    r"^(?:test\s*\.\s*describe|describe|context|suite|fdescribe)"
    r"(?:\s*\.\s*(?:only|serial|parallel|concurrent|sequential|fails|shuffle))*"
    r"(?:$|\s*\.\s*each\s*(?:<|\(|`|$))"
)


def _enclosing_ts_describe_names(call_node: Any) -> list[str]:
    """Return enclosing ``describe`` / ``test.describe`` / ``context`` / ``suite`` titles from outermost to innermost."""
    suites: list[str] = []
    anc = call_node.parent()
    while anc is not None:
        if anc.kind() == "call_expression":
            anc_fn = anc.field("function")
            if anc_fn is not None:
                anc_fn_txt = re.sub(r"\s+", " ", anc_fn.text().strip())
                if _TS_DESCRIBE_FN_RE.match(anc_fn_txt):
                    args = anc.field("arguments")
                    if args is not None:
                        first_arg = next(
                            (
                                ch
                                for ch in args.children()
                                if ch.kind() not in ("comment", "line_comment", "block_comment")
                                and ch.text() not in ("(", ")", ",")
                            ),
                            None,
                        )
                        if first_arg is not None and first_arg.kind() in ("string", "template_string"):
                            raw_arg = first_arg.text().strip()
                            if (
                                len(raw_arg) >= 2
                                and raw_arg[0] in ("'", '"', "`")
                                and raw_arg[-1] == raw_arg[0]
                                and raw_arg[1:-1]
                            ):
                                suites.append(raw_arg[1:-1])
        anc = anc.parent()
    suites.reverse()
    return suites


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


def iter_test_function_spans(
    file_path: Path | str,
    content: str | None = None,
    *,
    include_ts_suite_prefix: bool = False,
) -> list[tuple[str, int, int, str]]:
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
            root = parse_sg_root(parse_block, sg_lang)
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
                    if include_ts_suite_prefix:
                        suites = _enclosing_ts_describe_names(c)
                        if suites:
                            spans.append(
                                (
                                    f"{'::'.join(suites)}::{t_title}",
                                    start_line + line_offset,
                                    rng.end.line + 1 + line_offset,
                                    c_text,
                                )
                            )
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

        def _is_skipped_dec_list(decs: list[str]) -> bool:
            return any(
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
                for d in decs
            )

        def _has_skipped_enclosing_class(fn_node: Any) -> bool:
            anc = fn_node.parent()
            while anc is not None:
                if anc.kind() in (
                    "class_definition",
                    "class_declaration",
                    "struct_declaration",
                    "record_declaration",
                    "class",
                ):
                    _, cls_decs = extract_decorator_info(anc, sg_lang)
                    if _is_skipped_dec_list(cls_decs):
                        return True
                anc = anc.parent()
            return False

        for fn in fn_nodes:
            fname = _extract_sg_node_name(fn, sg_lang)
            if not fname:
                continue
            rng = fn.range()
            dec_start, dec_list = extract_decorator_info(fn, sg_lang)
            if _is_skipped_dec_list(dec_list) or _has_skipped_enclosing_class(fn):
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
                or comment_free.endswith("=>")
                or (comment_free.endswith("=") and not comment_free.endswith(("==", "!=", "<=", ">=")))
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
_TS_SCAN_HINT_RE = re.compile(
    r"\b(?:describe|xdescribe|fdescribe|context|xcontext|suite|xit|xtest)\b|\.\s*(?:skip|todo|fixme)\b"
)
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


def _parse_ts_sg_root(content: str) -> Any | None:
    """Parse JS/TS/TSX text via ``SgRoot``, preferring ``tsx`` and falling back to ``typescript`` on fewer errors."""
    if not content:
        return None
    try:
        tsx_root = parse_sg_root(content, "tsx").root()
    except (RuntimeError, ValueError):
        return None
    tsx_errs = tsx_root.find_all(kind="ERROR")
    if not tsx_errs:
        return tsx_root
    try:
        ts_root = parse_sg_root(content, "typescript").root()
    except (RuntimeError, ValueError):
        return tsx_root
    return ts_root if len(ts_root.find_all(kind="ERROR")) < len(tsx_errs) else tsx_root


def _extract_ts_member_chain(node: Any) -> list[str] | None:
    """Extract dotted identifier segments from an AST ``identifier`` / ``member_expression`` node."""
    parts: list[str] = []
    cur = node
    while cur is not None:
        k = cur.kind()
        if k == "identifier":
            parts.append(cur.text())
            parts.reverse()
            return parts
        if k == "member_expression":
            prop = cur.field("property")
            if prop is None or prop.kind() != "property_identifier":
                return None
            parts.append(prop.text())
            cur = cur.field("object")
            continue
        return None
    return None


def _unquote_ts_literal_node(node: Any | None) -> str | None:
    """Return unquoted text if ``node`` is a JS/TS ``string`` or ``template_string`` literal."""
    if node is None or node.kind() not in ("string", "template_string"):
        return None
    raw = node.text()
    if len(raw) >= 2 and raw[0] in ("'", '"', "`") and raw[-1] == raw[0]:
        return raw[1:-1]
    return None


def _classify_ts_call_node(call_node: Any) -> tuple[str, Any, Any | None, str | None, bool] | None:
    """Classify a JS/TS ``call_expression`` AST node as ``disabled``, ``suite``, or ``active``.

    Returns ``(kind, args_node, first_arg_node, title, has_args)`` or ``None`` for non-test calls.
    Handles Playwright ``test.describe(.skip/.todo/.fixme)``, chained modifiers, ``Deno.test``
    (including ``{ ignore: true }``), and parameterized ``.each(...)`` / ``.each<...>(...)`` / tagged ``.each`` calls.
    """
    fn_node = call_node.field("function")
    args_node = call_node.field("arguments")
    if fn_node is None or args_node is None or args_node.kind() != "arguments":
        return None

    if fn_node.kind() == "call_expression":
        inner_fn = fn_node.field("function")
        chain = _extract_ts_member_chain(inner_fn)
        if not chain or len(chain) < 2 or chain[-1] != "each":
            return None
        segs = chain[:-1]
    else:
        chain = _extract_ts_member_chain(fn_node)
        if not chain:
            return None
        segs = chain

    head = segs[0]
    if head not in _TS_CALL_HEAD_NAMES:
        return None
    rem = segs[1:]

    arg_children = [
        ch
        for ch in args_node.children()
        if ch.kind() not in ("comment", "line_comment", "block_comment") and ch.text() not in ("(", ")", ",")
    ]
    has_args = bool(arg_children)
    first_arg = arg_children[0] if has_args else None

    kind: str | None = None
    if head == "Deno":
        if segs != ["Deno", "test"]:
            return None
        is_ignored = False
        for ch in arg_children:
            if ch.kind() == "object":
                ign_val = _ts_object_pair_value(ch, "ignore")
                if ign_val is not None and ign_val.text().strip() == "true":
                    is_ignored = True
                    break
        kind = "disabled" if is_ignored else "active"
    elif head in ("xit", "xtest", "xdescribe", "xcontext"):
        kind = "disabled" if all(s in _TS_ALL_MODS for s in rem) else None
    elif head == "fdescribe":
        if any(s in _TS_SKIP_MODS for s in rem) and all(s in _TS_ALL_MODS for s in rem):
            kind = "disabled"
        elif all(s in _TS_SUITE_MODS for s in rem):
            kind = "suite"
    elif head == "test" and rem and rem[0] == "describe":
        drem = rem[1:]
        if any(s in _TS_SKIP_MODS for s in drem) and all(s in _TS_ALL_MODS for s in drem):
            kind = "disabled"
        elif all(s in _TS_SUITE_MODS for s in drem):
            kind = "suite"
    elif head in ("describe", "context", "suite"):
        if any(s in _TS_SKIP_MODS for s in rem) and all(s in _TS_ALL_MODS for s in rem):
            kind = "disabled"
        elif all(s in _TS_SUITE_MODS for s in rem):
            kind = "suite"
    elif head in ("test", "it", "fit", "ftest"):
        if any(s in _TS_SKIP_MODS for s in rem) and all(s in _TS_ALL_MODS for s in rem):
            kind = "disabled"
        elif all(s in _TS_ACTIVE_MODS for s in rem):
            kind = "active"

    if kind is None:
        return None

    title = _unquote_ts_literal_node(first_arg)
    if title is None and head == "Deno" and first_arg is not None:
        if first_arg.kind() == "object":
            title = _unquote_ts_literal_node(_ts_object_pair_value(first_arg, "name"))
            if (
                title is None
                and len(arg_children) >= 2
                and arg_children[1].kind()
                in (
                    "function_expression",
                    "function",
                    "generator_function",
                )
            ):
                fn_name_node = arg_children[1].field("name")
                if fn_name_node is not None and fn_name_node.text().strip():
                    title = fn_name_node.text().strip()
        elif first_arg.kind() in ("function_expression", "function", "generator_function"):
            fn_name_node = first_arg.field("name")
            if fn_name_node is not None and fn_name_node.text().strip():
                title = fn_name_node.text().strip()

    return kind, args_node, first_arg, title, has_args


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


def scan_and_strip_ts_calls(content: str) -> tuple[str, set[str], set[str]]:
    """Tree-sitter ``SgRoot`` single-pass TS/JS test scanner returning ``(stripped_code, active_titles, all_titles)``."""
    if not _TS_SCAN_HINT_RE.search(content) and not ("Deno.test" in content and "ignore" in content):
        return content, set(), set()

    root = _parse_ts_sg_root(content)
    if root is None:
        return content, set(), set()

    calls = sorted(
        root.find_all(kind="call_expression"),
        key=lambda c: (c.range().start.index, -c.range().end.index),
    )

    last_emit = 0
    disabled_until = -1
    chunks: list[str] = []
    saw_disabled_or_suite = False
    has_active_call = False
    active_titles: set[str] = set()
    all_titles: set[str] = set()

    for call_node in calls:
        rng = call_node.range()
        call_start = rng.start.index
        call_end = rng.end.index
        info = _classify_ts_call_node(call_node)
        if info is None:
            continue
        kind, args_node, first_arg, title, has_args = info

        if call_start < disabled_until:
            if title is not None:
                all_titles.add(title)
            continue

        if call_start < last_emit:
            continue

        if kind == "disabled":
            saw_disabled_or_suite = True
            if title is not None:
                all_titles.add(title)
            line_start = max(last_emit, content.rfind("\n", 0, call_start) + 1)
            if not content[line_start:call_start].strip():
                drop_start = _rewind_ts_attached_comment_lines(content, line_start, last_emit)
            else:
                drop_start = call_start
            chunks.append(content[last_emit:drop_start])
            last_emit = call_end
            disabled_until = call_end
            continue

        if kind == "suite":
            saw_disabled_or_suite = True
            line_start = max(last_emit, content.rfind("\n", 0, call_start) + 1)
            if not content[line_start:call_start].strip():
                drop_start = _rewind_ts_attached_comment_lines(content, line_start, last_emit)
                indent_ws = content[line_start:call_start]
            else:
                drop_start = call_start
                indent_ws = ""
            if title is not None and first_arg is not None and first_arg.kind() in ("string", "template_string"):
                all_titles.add(title)
                arg_rng = first_arg.range()
                chunks.append(content[last_emit:drop_start])
                chunks.append(f'{indent_ws}{content[call_start : arg_rng.start.index]}""')
                last_emit = arg_rng.end.index
            else:
                open_end = args_node.range().start.index + 1
                chunks.append(content[last_emit:drop_start])
                chunks.append(f"{indent_ws}{content[call_start:open_end]}")
                last_emit = open_end
            continue

        if kind == "active" and has_args:
            has_active_call = True
            if title is not None:
                active_titles.add(title)
                all_titles.add(title)

    if not saw_disabled_or_suite:
        return content, active_titles, set()
    if not has_active_call:
        return "", set(), all_titles
    chunks.append(content[last_emit:])
    return "".join(chunks), active_titles, all_titles


def _fixture_slice_blank_target(exc_slice: str, *, is_rust: bool) -> str:
    """Return the function-scoped portion of a fixture slice to blank from file-level tokens."""
    lines = exc_slice.splitlines()
    if not lines:
        return ""
    start_idx = 0
    in_block = False
    while start_idx < len(lines):
        s = lines[start_idx].strip()
        if in_block:
            if "*/" in s:
                in_block = False
            start_idx += 1
            continue
        if not s:
            start_idx += 1
            continue
        if s.startswith("/*"):
            if "*/" in s[2:]:
                if s.split("*/", 1)[1].strip():
                    break
            else:
                in_block = True
            start_idx += 1
            continue
        if s.startswith("//") or (s.startswith("#") and not (is_rust and s.startswith("#["))):
            start_idx += 1
            continue
        break
    for i in range(start_idx):
        if "eidos:fixture" in lines[i]:
            start_idx = i
            break
    return "\n".join(lines[start_idx:])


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
    excluded_slices: list[str] = []
    functions: dict[str, list[str]] = {}
    for fname, fslice in raw_funcs.items():
        if fname in rejected_titles:
            continue
        if not has_fixture:
            fn_tokens = list(dict.fromkeys(INV_OR_POL_TOKEN_RE.findall(fslice)))
        elif _has_function_level_fixture(fslice, INVARIANT_PATTERN, rel_path=rel_path):
            excluded_slices.append(fslice)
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
        # Exclude skipped non-TS test functions/classes and function-level fixture slices from file_tokens_list.
        if not is_ts_js:
            sg_lang = AST_LANGUAGE_MAP.get(ext)
            if sg_lang and sg_lang != "php":
                try:
                    ts_lines = token_source.splitlines()
                    ts_root = parse_sg_root(token_source, sg_lang).root()
                    skip_kinds = (
                        "function_definition",
                        "function_declaration",
                        "function_item",
                        "method_declaration",
                        "method",
                        "singleton_method",
                        "class_definition",
                        "class_declaration",
                        "struct_declaration",
                        "record_declaration",
                        "class",
                    )
                    blank_line_idxs: set[int] = set()
                    standalone_comment_by_end: dict[int, int] | None = None
                    for sk in skip_kinds:
                        try:
                            sk_nodes = ts_root.find_all(kind=sk)
                        except RuntimeError:
                            continue
                        for nd in sk_nodes:
                            dec_start, dec_list = extract_decorator_info(nd, sg_lang)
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
                                s_idx = max(0, min(dec_start - 1, nd.range().start.line))
                                if standalone_comment_by_end is None:
                                    standalone_comment_by_end = {}
                                    for c_kind in (
                                        "comment",
                                        "line_comment",
                                        "block_comment",
                                        "multiline_comment",
                                        "documentation_comment",
                                    ):
                                        with contextlib.suppress(RuntimeError, ValueError):
                                            for c_nd in ts_root.find_all(kind=c_kind):
                                                c_rng = c_nd.range()
                                                c_sl, c_el = c_rng.start.line, c_rng.end.line
                                                eff_el = c_el - 1 if (c_rng.end.column == 0 and c_el > c_sl) else c_el
                                                if (
                                                    0 <= c_sl <= eff_el < len(ts_lines)
                                                    and ts_lines[c_sl][: c_rng.start.column].strip() == ""
                                                    and (
                                                        c_rng.end.column == 0
                                                        or ts_lines[eff_el][c_rng.end.column :].strip() == ""
                                                    )
                                                ):
                                                    prev_best = standalone_comment_by_end.get(eff_el)
                                                    standalone_comment_by_end[eff_el] = (
                                                        c_sl if prev_best is None else min(prev_best, c_sl)
                                                    )
                                while s_idx > 0 and (s_idx - 1) in standalone_comment_by_end:
                                    s_idx = standalone_comment_by_end[s_idx - 1]
                                e_idx = min(len(ts_lines) - 1, nd.range().end.line)
                                blank_line_idxs.update(range(s_idx, e_idx + 1))
                    if blank_line_idxs:
                        token_source = "\n".join(
                            "" if idx_l in blank_line_idxs else ln for idx_l, ln in enumerate(ts_lines)
                        )
                except (RuntimeError, ValueError):
                    pass
        for exc_slice in excluded_slices:
            blank_target = _fixture_slice_blank_target(exc_slice, is_rust=(ext == ".rs"))
            if blank_target and blank_target in token_source:
                token_source = token_source.replace(blank_target, "\n" * blank_target.count("\n"), 1)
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
        if functions:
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
