"""Tree-sitter comment blanking, SgNode signature slicing, AST visibility, decomposition, and Hypothesis property tests for DLT-2026-214."""

from __future__ import annotations

from pathlib import Path

from ast_grep_py import SgRoot
from hypothesis import given, settings
from hypothesis import strategies as st

import eidos.core.index.ast.lexers as lexers_mod
import eidos.core.index.ast.preprocess as facade_mod
import eidos.core.index.ast.signatures as sigs_mod
import eidos.core.index.ast.visibility as vis_mod
from eidos.core.index.ast.indexer import AstGrepIndexer
from eidos.core.index.ast.lexers import (
    _blank_disabled_preproc_blocks,
    _collect_sg_comment_spans,
    _normalize_cs_empty_raw_strings,
    _sg_parse_root_safe,
    _strip_commented_out_code_blocks,
    blank_comments_outside_strings,
)
from eidos.core.index.ast.preprocess import AST_LANGUAGE_MAP, CodeSymbol
from eidos.core.index.ast.signatures import (
    _extract_header_signature,
    _extract_node_header_signature,
    _strip_leading_decorators_from_signature,
)
from eidos.core.index.ast.visibility import (
    _evaluate_symbol_visibility,
    _extract_ast_node_modifiers,
    _extract_signature_modifiers_ast,
    _has_csharp_xunit_skip_attr,
    _is_component_surface_symbol,
)

REPO_ROOT = Path(__file__).resolve().parent.parent

_ALL_17_SAMPLE_EXTS = (
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".rs",
    ".go",
    ".java",
    ".kt",
    ".c",
    ".cpp",
    ".cs",
    ".rb",
    ".php",
    ".swift",
    ".vue",
    ".svelte",
)


def test_inv_ast_preprocess_decomposed_facade() -> None:
    """Verify INV-AST-PREPROCESS-DECOMPOSED-FACADE: acyclic <1,200 LOC modules, SgRoot comment blanking & SgNode signatures, AST visibility, dead scanner deletion, and exact facade parity."""
    # 1. Structural proof: <1,200 LOC, SgRoot usage, zero reverse imports, dead scanners deleted
    for rel in (
        "src/eidos/core/index/ast/preprocess.py",
        "src/eidos/core/index/ast/lexers.py",
        "src/eidos/core/index/ast/signatures.py",
        "src/eidos/core/index/ast/visibility.py",
        "src/eidos/core/index/ast/indexer.py",
    ):
        src = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert len(src.splitlines()) < 1200, f"{rel} exceeds 1,200 LOC"
        assert "SgRoot" in src or "_sg_parse_root_safe" in src or "parse_sg_root" in src

    lex_src = (REPO_ROOT / "src/eidos/core/index/ast/lexers.py").read_text(encoding="utf-8")
    sig_src = (REPO_ROOT / "src/eidos/core/index/ast/signatures.py").read_text(encoding="utf-8")
    vis_src = (REPO_ROOT / "src/eidos/core/index/ast/visibility.py").read_text(encoding="utf-8")
    assert "eidos.core.index.ast.preprocess" not in lex_src
    assert "eidos.core.index.ast.signatures" not in lex_src
    assert "eidos.core.index.ast.visibility" not in lex_src
    assert "eidos.core.index.ast.preprocess" not in sig_src
    assert "eidos.core.index.ast.visibility" not in sig_src
    assert "eidos.core.index.ast.preprocess" not in vis_src

    for retired in (
        "_is_inside_ts_class_body",
        "_is_valid_ts_type_annotation",
        "_extract_ts_assignment_lhs",
        "_find_body_brace_outside_parens",
        "_find_decl_body_brace",
        "_is_inline_type_brace",
        "_looks_like_rust_lifetime_at",
        "_skip_cs_special_string",
        "_skip_js_regex_literal",
        "_skip_rust_raw_string",
        "_skip_cpp_raw_string",
        "_is_cpp_digit_separator",
        "_scan_single_quoted_end",
        "_scan_triple_quoted_end",
        "_mask_string_literals_preserving_offsets",
    ):
        assert not hasattr(facade_mod, retired), f"Retired helper still exposed: {retired}"

    # Exact facade re-export object identity
    assert facade_mod.blank_comments_outside_strings is lexers_mod.blank_comments_outside_strings
    assert facade_mod._strip_commented_out_code_blocks is lexers_mod._strip_commented_out_code_blocks
    assert facade_mod._extract_node_header_signature is sigs_mod._extract_node_header_signature
    assert facade_mod._extract_header_signature is sigs_mod._extract_header_signature
    assert facade_mod._parse_python_ast is sigs_mod._parse_python_ast
    assert facade_mod._evaluate_symbol_visibility is vis_mod._evaluate_symbol_visibility
    assert facade_mod._has_csharp_xunit_skip_attr is vis_mod._has_csharp_xunit_skip_attr

    # Allowlist guard never panics
    assert _sg_parse_root_safe("", "python") is None
    assert _sg_parse_root_safe("x = 1", "nonexistent_grammar") is None
    assert _collect_sg_comment_spans("", "python") == []

    # 2. Tree-sitter comment blanking across all 17 AST_LANGUAGE_MAP languages + non-AST fallback
    assert "drop_vue" not in blank_comments_outside_strings(
        '<script setup lang="ts">\n// drop_vue\nconst x = 1;\n</script>\n', ".vue"
    )
    assert "const x = 1;" in blank_comments_outside_strings(
        '<script setup lang="ts">\n// drop_vue\nconst x = 1;\n</script>\n', ".vue"
    )
    assert "drop_svelte" not in blank_comments_outside_strings(
        '<script lang="ts">\n/* drop_svelte */\nexport let count = 0;\n</script>\n', ".svelte"
    )
    assert "drop_proto" not in blank_comments_outside_strings(
        'message A { string s = "// keep"; } // drop_proto\n', ".proto"
    )
    assert "// keep" in blank_comments_outside_strings('message A { string s = "// keep"; } // drop_proto\n', ".proto")
    assert "drop_sh" not in blank_comments_outside_strings('echo "# keep" # drop_sh\n', ".sh")
    assert "# keep" in blank_comments_outside_strings('echo "# keep" # drop_sh\n', ".sh")
    assert "unclosed_drop" not in blank_comments_outside_strings("const x = 1; /* unclosed_drop\nline2", ".ts")
    assert _normalize_cs_empty_raw_strings('var a = """"""; var b = """"""real6"""""";') == (
        'var a = ""    ; var b = """"""real6"""""";'
    )
    ml_six = 'var m = """"""\nline1\n""""""\n'
    assert _normalize_cs_empty_raw_strings(ml_six) == ml_six
    assert '"""a\\"b // keep"""' in blank_comments_outside_strings('x = """a\\"b // keep""" // drop\n', "")
    assert "drop" not in blank_comments_outside_strings('x = """a\\"b // keep""" // drop\n', "")
    assert "drop" not in blank_comments_outside_strings('x = "a\\"b // keep" /* multi\nline */ // drop\n', "")
    # Scala C-family fallback in _strip_commented_out_code_blocks
    scala_out = _strip_commented_out_code_blocks("object A {\n  /* def dead() { val x = 1 } */\n}\n", "A.scala")
    assert "dead" not in scala_out
    # Preprocessor #if 0 / #elif 0 / #else branch handling
    pp_out = _blank_disabled_preproc_blocks(
        "#if 0\nint dead = 1;\n#elif 0\nint dead_elif = 2;\n#else\nint live = 3;\n#endif\n"
    )
    assert "dead = 1" not in pp_out and "dead_elif = 2" not in pp_out and "live = 3" in pp_out

    # 3. SgNode-native header signature slicing (including Kotlin unnamed body children, C# properties, Go structs, Ruby methods)
    kt_root = SgRoot("enum class Mode { FAST }\nclass Box { fun run(x: Int): Int { return x } }\n", "kotlin").root()
    kt_classes = kt_root.find_all(kind="class_declaration")
    kt_sigs = [_extract_node_header_signature(n, lang="kotlin") for n in kt_classes]
    assert "enum class Mode" in kt_sigs
    assert "class Box" in kt_sigs
    kt_fn = kt_root.find(kind="function_declaration")
    assert _extract_node_header_signature(kt_fn, lang="kotlin") == "fun run(x: Int): Int"
    assert _extract_node_header_signature(None, lang="kotlin") == ""

    assert _extract_header_signature("") == ""
    assert _extract_header_signature("public int Count { get; set; }", lang="csharp") == "public int Count"
    assert _extract_header_signature("type Config struct { Port int }", lang="go") == "type Config struct"
    assert (
        _extract_header_signature("fun greet(name: String): String { return name }")
        == "fun greet(name: String): String"
    )
    assert _extract_header_signature("func serve(addr string) { println(addr) }") == "func serve(addr string)"
    assert _extract_header_signature("def ping; end", lang="ruby") == "def ping"
    assert (
        _extract_header_signature("def broken_header(a: int, b: str):\n", lang="python")
        == "def broken_header(a: int, b: str)"
    )
    assert _extract_header_signature("def partial(\n    x: int,\n):\n", lang="python") == "def partial(x: int)"
    assert (
        _extract_header_signature("export function partial(x: number", lang="typescript")
        == "export function partial(x: number"
    )
    assert _extract_header_signature("export type Pair = { a: number; b: string };", lang="typescript") == (
        "export type Pair = { a: number; b: string };"
    )
    assert _strip_leading_decorators_from_signature("#[inline]\npub fn run()") == "pub fn run()"
    assert _strip_leading_decorators_from_signature("@get:[JvmStatic] fun run()") == "fun run()"
    assert _strip_leading_decorators_from_signature('@Dec("a\\"b") public void Foo()') == "public void Foo()"
    assert _strip_leading_decorators_from_signature("@bare def x()") == "def x()"
    assert _strip_leading_decorators_from_signature("@unclosed(arg def x") == "@unclosed(arg def x"
    assert _strip_leading_decorators_from_signature("[UnclosedAttr void x") == "[UnclosedAttr void x"
    # PEP 695/696 type alias & generic parameter normalization via _parse_python_ast
    py_tree = sigs_mod._parse_python_ast(
        "type Vector[T] = list[T]\nclass Box[T]:\n    def get[U](self, x: U) -> U:\n        return x\n"
    )
    assert any(getattr(n, "name", None) == "Box" for n in py_tree.body)

    # 4. SgNode-native visibility & C# xUnit Skip AST evaluation
    assert _has_csharp_xunit_skip_attr('[Fact(Skip = "flaky")]') is True
    assert _has_csharp_xunit_skip_attr('[Xunit.TheoryAttribute(DisplayName = "Skip = not real")]') is False
    assert _has_csharp_xunit_skip_attr('[method: Fact(DisplayName = @"Skip = ""no""", Skip = "yes")]') is True
    assert _has_csharp_xunit_skip_attr('[Fact(DisplayName = """Skip = false""")]') is False
    assert _has_csharp_xunit_skip_attr("[Fact]") is False
    assert _has_csharp_xunit_skip_attr("") is False

    idx = AstGrepIndexer()
    swift_syms = {
        s.name: s
        for s in idx.extract_symbols(
            Path("Api.swift"),
            "public class Api {\n  private func hidden() {}\n  fileprivate func fileHidden() {}\n  internal func modOnly() {}\n  public func openApi() {}\n}\n",
        )
    }
    assert swift_syms["openApi"].is_public is True
    assert swift_syms["hidden"].is_public is False
    assert swift_syms["fileHidden"].is_public is False
    assert swift_syms["modOnly"].is_public is False
    assert _is_component_surface_symbol(swift_syms["modOnly"]) is True
    assert _is_component_surface_symbol(swift_syms["hidden"]) is False
    assert _is_component_surface_symbol(swift_syms["fileHidden"]) is False

    # Manual CodeSymbol fallback (ast_node=None) via SgRoot signature parsing
    cs_internal = CodeSymbol(
        "Run",
        "method",
        "Svc.cs",
        1,
        2,
        parent_symbol="Svc",
        signature='[Authorize(Roles = "private")] internal void Run()',
        is_public=False,
    )
    assert _is_component_surface_symbol(cs_internal) is True
    cs_priv = CodeSymbol(
        "Secret", "method", "Svc.cs", 1, 2, parent_symbol="Svc", signature="private void Secret()", is_public=False
    )
    assert _is_component_surface_symbol(cs_priv) is False
    cs_prot_int = CodeSymbol(
        "Shared",
        "method",
        "Svc.cs",
        1,
        2,
        parent_symbol="Svc",
        signature="protected internal void Shared()",
        is_public=False,
    )
    assert _is_component_surface_symbol(cs_prot_int) is True
    cs_prot = CodeSymbol(
        "SubOnly", "method", "Svc.cs", 1, 2, parent_symbol="Svc", signature="protected void SubOnly()", is_public=False
    )
    assert _is_component_surface_symbol(cs_prot) is False

    rs_manual = CodeSymbol("run", "function", "lib.rs", 1, 2, signature="pub(self) fn run()")
    assert _evaluate_symbol_visibility(rs_manual) is False
    rs_pub = CodeSymbol("open_fn", "function", "lib.rs", 1, 2, signature="pub fn open_fn()")
    assert _evaluate_symbol_visibility(rs_pub) is True
    php_priv = CodeSymbol(
        "secret", "method", "Svc.php", 1, 2, parent_symbol="Svc", signature="private function secret()", is_public=False
    )
    assert _is_component_surface_symbol(php_priv) is False
    ts_hash = CodeSymbol(
        "secret", "method", "svc.ts", 1, 2, parent_symbol="Svc", signature="#secret()", is_public=False
    )
    assert _is_component_surface_symbol(ts_hash) is False
    assert _extract_ast_node_modifiers(None, ".rs") == set()
    assert _extract_signature_modifiers_ast("", ".cs") == set()

    # Verify all 17 AST_LANGUAGE_MAP extensions execute comment blanking cleanly
    for ext in _ALL_17_SAMPLE_EXTS:
        assert ext in AST_LANGUAGE_MAP
        sample = "# cmt\nx = 1\n" if ext in (".py", ".rb") else "// cmt\nx = 1;\n"
        out = blank_comments_outside_strings(sample, ext)
        assert out.count("\n") == sample.count("\n")


_SAFE_TOK_ST = st.from_regex(r"[a-z][a-z0-9_]{2,10}", fullmatch=True)
_ALL_BLANK_EXTS = (*_ALL_17_SAMPLE_EXTS, ".proto", ".sql", ".sh", "")


@st.composite
def _code_with_comments_and_strings(draw: st.DrawFn) -> tuple[str, str, str, str, bool]:
    """Generate language-appropriate code with string-literal comment decoys and real comments."""
    ext = draw(st.sampled_from(_ALL_BLANK_EXTS))
    keep_token = f"KEEP_{draw(_SAFE_TOK_ST)}"
    drop_token = f"DROP_{draw(_SAFE_TOK_ST)}"
    # Inject at least one real comment in ~90% of runs; ~10% have only string decoys to verify zero false blanking.
    has_real_comment = draw(st.integers(min_value=0, max_value=9)) != 9
    multiline_block = draw(st.booleans())
    n_stmts = draw(st.integers(min_value=1, max_value=3))

    def _c_comment(idx: int) -> str:
        style = draw(st.sampled_from(("line", "block")))
        if style == "line":
            return f"// {drop_token}_{idx}"
        if multiline_block:
            return f"/* {drop_token}_{idx}\n   {drop_token}_l2_{idx} */"
        return f"/* {drop_token}_{idx} */"

    lines: list[str] = []
    if ext in (".py", ".rb"):
        for idx in range(n_stmts):
            lines.append(f'v_{idx} = "# {keep_token} // {keep_token}"')
            if has_real_comment:
                lines.append(f"# {drop_token}_{idx}")
    elif ext == ".sh":
        for idx in range(n_stmts):
            lines.append(f'echo "# {keep_token}"')
            if has_real_comment:
                lines.append(f"# {drop_token}_{idx}")
    elif ext == ".sql":
        # blank_comments_outside_strings uses C-style generic fallback for .sql (/* ... */ and //).
        for idx in range(n_stmts):
            lines.append(f"SELECT '/* {keep_token} */ -- {keep_token}';")
            if has_real_comment:
                if multiline_block:
                    lines.append(f"/* {drop_token}_{idx}\n   {drop_token}_l2_{idx} */")
                else:
                    lines.append(f"/* {drop_token}_{idx} */")
    elif ext == ".php":
        lines.append("<?php")
        for idx in range(n_stmts):
            lines.append(f'$v_{idx} = "// {keep_token} /* {keep_token} */ # {keep_token}";')
            if has_real_comment:
                if draw(st.booleans()):
                    lines.append(f"# {drop_token}_{idx}")
                else:
                    lines.append(_c_comment(idx))
    elif ext in (".vue", ".svelte"):
        if draw(st.booleans()):
            lines.append(f"<template><!-- tpl_{keep_token} --></template>")
        lines.append('<script lang="ts">')
        for idx in range(n_stmts):
            lines.append(f'const v_{idx} = "// {keep_token} /* {keep_token} */";')
            if has_real_comment:
                lines.append(_c_comment(idx))
        lines.append("</script>")
    elif ext == ".proto":
        for idx in range(n_stmts):
            lines.append(f'message M{idx} {{ string s = "// {keep_token} /* {keep_token} */"; }}')
            if has_real_comment:
                lines.append(_c_comment(idx))
    elif ext == ".go":
        lines.append("package p")
        for idx in range(n_stmts):
            lines.append(f'func f{idx}() {{ _ = "// {keep_token} /* {keep_token} */" }}')
            if has_real_comment:
                lines.append(_c_comment(idx))
    elif ext == ".rs":
        for idx in range(n_stmts):
            lines.append(f'fn f{idx}() {{ let _s = "// {keep_token} /* {keep_token} */"; }}')
            if has_real_comment:
                lines.append(_c_comment(idx))
    elif ext == ".java":
        lines.append("class C {")
        for idx in range(n_stmts):
            lines.append(f'  void f{idx}() {{ String s = "// {keep_token} /* {keep_token} */"; }}')
            if has_real_comment:
                lines.append(f"  {_c_comment(idx)}")
        lines.append("}")
    elif ext == ".kt":
        for idx in range(n_stmts):
            lines.append(f'fun f{idx}() {{ val s = "// {keep_token} /* {keep_token} */" }}')
            if has_real_comment:
                lines.append(_c_comment(idx))
    elif ext in (".c", ".cpp"):
        for idx in range(n_stmts):
            lines.append(f'void f{idx}(void) {{ const char *s = "// {keep_token} /* {keep_token} */"; }}')
            if has_real_comment:
                lines.append(_c_comment(idx))
    elif ext == ".cs":
        lines.append("class C {")
        for idx in range(n_stmts):
            lines.append(f'  void F{idx}() {{ var s = "// {keep_token} /* {keep_token} */"; }}')
            if has_real_comment:
                lines.append(f"  {_c_comment(idx)}")
        lines.append("}")
    elif ext == ".swift":
        for idx in range(n_stmts):
            lines.append(f'func f{idx}() {{ let s = "// {keep_token} /* {keep_token} */" }}')
            if has_real_comment:
                lines.append(_c_comment(idx))
    else:
        for idx in range(n_stmts):
            lines.append(f'const v_{idx} = "// {keep_token} /* {keep_token} */";')
            if has_real_comment:
                lines.append(_c_comment(idx))

    return ext, "\n".join(lines) + "\n", keep_token, drop_token, has_real_comment


@settings(max_examples=200, deadline=None, derandomize=True)
@given(sample=_code_with_comments_and_strings())
def test_property_blank_comments_preserves_newlines_and_length_across_all_languages(
    sample: tuple[str, str, str, str, bool],
) -> None:
    """Property: blank_comments_outside_strings erases real comments, preserves string decoys, offsets, and is idempotent."""
    ext, text, keep_token, drop_token, has_real_comment = sample
    blanked = blank_comments_outside_strings(text, ext)

    # Exact byte/char length and newline positions preserved
    assert len(blanked) == len(text)
    assert [i for i, ch in enumerate(blanked) if ch == "\n"] == [i for i, ch in enumerate(text) if ch == "\n"]

    # Idempotence: blanking an already-blanked buffer is a no-op
    assert blank_comments_outside_strings(blanked, ext) == blanked

    # String literal contents containing comment-like markers always survive intact
    assert keep_token in blanked

    if has_real_comment:
        assert blanked != text
        assert drop_token not in blanked
    else:
        assert blanked == text


@settings(max_examples=100, deadline=None, derandomize=True)
@given(
    ext=st.sampled_from(_ALL_BLANK_EXTS),
    lines=st.lists(
        st.text(
            alphabet=st.characters(whitelist_categories=("L", "N", "P", "Zs"), blacklist_characters="\r\n"),
            min_size=0,
            max_size=24,
        ),
        min_size=1,
        max_size=8,
    ),
)
def test_property_blank_comments_arbitrary_text_preserves_offsets_and_determinism(
    ext: str,
    lines: list[str],
) -> None:
    """Property: arbitrary Unicode never crashes blank_comments_outside_strings and preserves length, newline positions, and determinism."""
    text = "\n".join(lines) + "\n"
    blanked = blank_comments_outside_strings(text, ext)
    assert blanked == blank_comments_outside_strings(text, ext)
    assert len(blanked) == len(text)
    assert [i for i, ch in enumerate(blanked) if ch == "\n"] == [i for i, ch in enumerate(text) if ch == "\n"]
