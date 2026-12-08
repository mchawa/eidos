"""Polyglot AST test-function span, subtest, and eidos:fixture header extraction (CMP-AST-SYMBOL-INDEXER)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import orjson
from ast_grep_py import SgRoot

from eidos.core.index.ast_php import extract_php_test_spans
from eidos.core.index.ast_preprocess import (
    _RUST_LIFETIME_AT_START_RE,
    _RUST_TEST_ATTR_RE,
    AST_LANGUAGE_MAP,
    INV_OR_POL_TOKEN_RE,
    INVARIANT_PATTERN,
    _blank_cpp_export_macros,
    _extract_preceding_context,
    _extract_sfc_script_blocks,
    _extract_sg_node_name,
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


def extract_ts_test_call_title(c: Any) -> str | None:
    """Extract runnable test title from TS/JS it/test (.each/.concurrent/.only) and Deno.test call_expression.

    Disabled test modifiers (.skip, .todo, .fixme, xit, xtest) and suite-only describe(...) wrappers are excluded.
    """
    fn_ident = c.field("function")
    if fn_ident is None:
        return None
    fn_text = re.sub(r"\s+", " ", fn_ident.text().strip())
    is_deno = fn_text == "Deno.test"
    is_direct_or_member = (
        fn_text in ("it", "test")
        or is_deno
        or bool(
            re.match(
                r"^(?:it|test)(?:\.(?:only|concurrent|serial|fails))+$",
                fn_text,
            )
        )
    )
    is_parameterized_each = bool(
        re.match(
            r"^(?:it|test)(?:\.(?:only|concurrent|serial|fails))*\.each\s*(?:\(|`|$)",
            fn_text,
        )
    )
    if not (is_direct_or_member or is_parameterized_each):
        return None

    # Skip tests nested inside a skipped suite (describe.skip / xdescribe / context.skip / suite.skip)
    anc = c.parent()
    while anc is not None:
        if anc.kind() == "call_expression":
            anc_fn = anc.field("function")
            if anc_fn is not None:
                anc_fn_txt = re.sub(r"\s+", " ", anc_fn.text().strip())
                if re.match(
                    r"^(?:(?:describe|context|suite)\.(?:skip|todo|fixme)|xdescribe|xcontext|fdescribe\.skip)(?:\b|$)",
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
    if is_deno and any(re.search(r"\bignore\s*:\s*true\b", ch.text()) for ch in arg_children):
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
        m_obj = re.search(r"""\bname\s*:\s*(['"`])(.*?)\1""", raw_arg)
        if m_obj and m_obj.group(2):
            return m_obj.group(2)
        m_fn = re.search(r"\bfunction\s+([A-Za-z_$][A-Za-z0-9_$]*)", raw_arg)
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
                        bool(re.search(r"(?:^|\[|,)\s*(?:[\w.]+\.)?Ignore(?:Attribute)?\b", d, re.IGNORECASE))
                        or bool(
                            re.search(
                                r"(?:^|\[|,)\s*(?:[\w.]+\.)?(?:Fact|Theory)(?:Attribute)?\s*\([^)]*\bSkip\s*=",
                                d,
                                re.IGNORECASE,
                            )
                        )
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
                or (sg_lang == "rust" and bool(_RUST_TEST_ATTR_RE.search(full_text)))
                or is_java_kt_test_anno
                or (
                    sg_lang == "csharp"
                    and bool(
                        re.search(
                            r"\[\s*(?:[\w.]+\.)?(?:Fact|Theory|Test|TestCase|TestCaseSource|TestMethod|DataTestMethod)(?:Attribute)?\s*(?:\(|\]|,)",
                            base_text,
                        )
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
    has_fixture = "eidos:fixture" in content
    cleaned_content = _strip_commented_out_code_blocks(content, rel_path)
    raw_funcs = ast_idx.list_test_functions(rel_path, cleaned_content)
    functions: dict[str, list[str]] = {}
    for fname, fslice in raw_funcs.items():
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

    if Path(rel_path).suffix.lower() == ".php":
        file_tokens_list = list(dict.fromkeys(tok for tokens in functions.values() for tok in tokens))
    elif not has_fixture:
        file_tokens_list = list(dict.fromkeys(INV_OR_POL_TOKEN_RE.findall(cleaned_content)))
    else:
        file_tokens_list = list(
            dict.fromkeys(
                tok
                for line in cleaned_content.splitlines()
                if "eidos:fixture" not in line
                for tok in INV_OR_POL_TOKEN_RE.findall(line)
            )
        )
    return (
        functions,
        file_tokens_list,
        orjson.dumps(functions, option=orjson.OPT_SORT_KEYS).decode("utf-8"),
        orjson.dumps(file_tokens_list).decode("utf-8"),
    )
