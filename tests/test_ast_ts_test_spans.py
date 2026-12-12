"""Tests for SgRoot-backed TS/JS test-call stripping in ast/test_spans.py (DLT-2026-216 / INV-AST-TS-TEST-SPANS-SGROOT)."""

from __future__ import annotations

from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

from eidos.core.index.ast.indexer import AstGrepIndexer, extract_test_file_cache_payload
from eidos.core.index.ast.test_spans import (
    _classify_ts_call_node,
    _extract_ts_member_chain,
    _parse_ts_sg_root,
    _unquote_ts_literal_node,
    scan_and_strip_ts_calls,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _inv(suffix: str) -> str:
    """Build synthetic invariant IDs without triggering orphan invariant scans."""
    return "INV" + f"-TS-SPAN-{suffix}"


def test_inv_ast_ts_test_spans_sgroot() -> None:
    """Verify INV-AST-TS-TEST-SPANS-SGROOT: SgRoot-backed TS/JS test stripping, zero retired char-scanners, Deno ignore, JSX/TS casts, and spoofing immunity."""
    # 1. Structural proof: <1,200 LOC, SgRoot used in scan_and_strip_ts_calls, zero retired char-scanners
    src = (REPO_ROOT / "src/eidos/core/index/ast/test_spans.py").read_text(encoding="utf-8")
    assert len(src.splitlines()) < 1200
    assert "_parse_ts_sg_root" in src
    for retired in (
        "_build_js_regex_end_map",
        "_skip_js_template_literal",
        "_skip_js_balanced_parens",
        "_parse_js_str_lit",
        "_parse_ts_test_call_head",
        "_collect_ts_span_titles",
    ):
        assert retired not in src, f"Retired manual TS scanner {retired} must not remain in test_spans.py"

    # 2. Empty / hint-absent / malformed inputs degrade safely
    assert scan_and_strip_ts_calls("") == ("", set(), set())
    assert _parse_ts_sg_root("") is None
    assert _unquote_ts_literal_node(None) is None
    assert _extract_ts_member_chain(None) is None
    plain = 'test("only active", () => { expect(1).toBe(1); });\n'
    assert scan_and_strip_ts_calls(plain) == (plain, set(), set())

    # 3. Comment / string / template / regex spoofing immunity
    inv_active = _inv("ACTIVE-01")
    inv_fake_skip = _inv("FAKE-SKIP-01")
    spoofed = (
        f'// test.skip("{inv_fake_skip}", () => {{}})\n'
        f'/* describe.skip("{inv_fake_skip}", () => {{}}) */\n'
        f"const s = \"test.skip('{inv_fake_skip}', () => {{}})\";\n"
        f"const tpl = `it.todo('{inv_fake_skip}')`;\n"
        f"const rx = /describe\\.skip\\(/g;\n"
        f'test("real active", () => {{ /* {inv_active} */ }});\n'
    )
    stripped_spoof, active_spoof, all_spoof = scan_and_strip_ts_calls(spoofed)
    assert stripped_spoof == spoofed
    assert active_spoof == {"real active"}
    assert all_spoof == set()

    # 4. Multibyte UTF-8 offsets + legacy TS angle-bracket cast (<Foo>bar) fallback to typescript grammar
    inv_utf_skip = _inv("UTF-SKIP")
    inv_utf_ok = _inv("UTF-OK")
    ts_cast_utf8 = (
        'const banner = "héllo 🚀 日本語";\n'
        "const casted = <number>rawVal;\n"
        f"// attached comment for {inv_utf_skip}\n"
        f'test.skip("é skipped 🚀", () => {{ /* {inv_utf_skip} */ }});\n'
        f'it("active utf8 ✓", () => {{ /* {inv_utf_ok} */ }});\n'
    )
    stripped_utf, active_utf, all_utf = scan_and_strip_ts_calls(ts_cast_utf8)
    assert inv_utf_skip not in stripped_utf
    assert inv_utf_ok in stripped_utf
    assert active_utf == {"active utf8 ✓"}
    assert "é skipped 🚀" in (all_utf - active_utf)

    # 5. Deno.test({ name, ignore: true }) & Deno.test("t", { ignore: true }, fn) stripped; active Deno.test kept
    inv_deno_ign = _inv("DENO-IGN")
    inv_deno_ok = _inv("DENO-OK")
    deno_src = (
        f'Deno.test({{ name: "deno ignored", ignore: true }}, () => {{ /* {inv_deno_ign} */ }});\n'
        f'Deno.test("deno ign2", {{ ignore: true }}, () => {{ /* {inv_deno_ign} */ }});\n'
        f'Deno.test({{ name: "deno active obj" }}, () => {{ /* {inv_deno_ok} */ }});\n'
        f"Deno.test(function denoNamedFn() {{ /* {inv_deno_ok} */ }});\n"
        f'Deno.test({{ permissions: "none" }}, function denoOptsFn() {{ /* {inv_deno_ok} */ }});\n'
    )
    deno_stripped, deno_active, deno_all = scan_and_strip_ts_calls(deno_src)
    assert inv_deno_ign not in deno_stripped
    assert inv_deno_ok in deno_stripped
    assert {"deno active obj", "denoNamedFn", "denoOptsFn"} <= deno_active
    assert {"deno ignored", "deno ign2"} <= (deno_all - deno_active)

    # 6. Suite-only file (all disabled or empty suite) returns empty string cleanly
    inv_only_suite = _inv("ONLY-SUITE")
    only_suite = (
        f'describe("suite {inv_only_suite}", () => {{\n'
        f'  xit("disabled inner", () => {{ /* {inv_only_suite} */ }});\n'
        "});\n"
    )
    os_stripped, os_active, os_all = scan_and_strip_ts_calls(only_suite)
    assert os_stripped == ""
    assert os_active == set()
    assert {f"suite {inv_only_suite}", "disabled inner"} <= os_all

    # 7. Dynamic suite title (non-literal first arg), inline suite call, non-test .each, and cache payload integration
    inv_dyn = _inv("DYN-01")
    inv_skip = _inv("SKIP-INLINE")
    dyn_src = (
        "arr.each((x) => x);\n"
        "const fn1 = getRunner()();\n"
        "Deno.other('nope');\n"
        f"void describe(SUITE_CONST, () => {{\n"
        f'  void test.skip("inline skip", () => {{ /* {inv_skip} */ }});\n'
        f'  it("active dyn", () => {{ /* {inv_dyn} */ }});\n'
        "});\n"
    )
    dyn_stripped, dyn_active, dyn_all = scan_and_strip_ts_calls(dyn_src)
    assert inv_skip not in dyn_stripped
    assert inv_dyn in dyn_stripped
    assert dyn_active == {"active dyn"}
    assert "inline skip" in (dyn_all - dyn_active)

    idx = AstGrepIndexer()
    funcs, file_toks, _, _ = extract_test_file_cache_payload("tests/dyn.spec.tsx", dyn_src, idx)
    assert list(funcs.keys()) == ["active dyn"]
    assert file_toks == [inv_dyn]

    # 8. Direct helper guards for non-call / computed member expressions, block comments, nested template calls, and SgRoot errors
    computed_root = _parse_ts_sg_root('obj["skip"]("x", () => {});\n')
    assert computed_root is not None
    comp_call = computed_root.find(kind="call_expression")
    assert comp_call is not None
    assert _classify_ts_call_node(comp_call) is None

    # Block comment attached to describe.skip + nested call inside suite template title
    inv_blk = _inv("BLK-COMMENT")
    inv_keep_blk = _inv("BLK-KEEP")
    blk_src = (
        f"/* block attached to {inv_blk} */\n"
        f'describe.skip("blk skip", () => {{ it("blk inner", () => {{ /* {inv_blk} */ }}); }});\n'
        'describe(`suite ${test("hdr")}`, () => {\n'
        f'  it("blk active", () => {{ /* {inv_keep_blk} */ }});\n'
        "});\n"
    )
    blk_stripped, blk_active, blk_all = scan_and_strip_ts_calls(blk_src)
    assert inv_blk not in blk_stripped
    assert inv_keep_blk in blk_stripped
    assert "blk active" in blk_active
    assert "blk inner" in (blk_all - blk_active)


def test_ts_test_spans_sgroot_error_fallback(monkeypatch) -> None:
    """Verify _parse_ts_sg_root and scan_and_strip_ts_calls degrade safely on SgRoot errors."""
    import eidos.core.index.ast.test_spans as ts_mod

    def _boom(_src: str, _lang: str):
        raise RuntimeError("sg failure")

    monkeypatch.setattr(ts_mod, "parse_sg_root", _boom)
    assert _parse_ts_sg_root('test.skip("a", () => {})') is None
    sample = 'test.skip("a", () => {})'
    assert scan_and_strip_ts_calls(sample) == (sample, set(), set())

    # Fallback when tsx produces ERROR nodes and typescript raises RuntimeError
    real_sg = ts_mod.__dict__["parse_sg_root"]
    from ast_grep_py import SgRoot as RealSgRoot

    def _tsx_only(src: str, lang: str):
        if lang == "typescript":
            raise ValueError("ts unavailable")
        return RealSgRoot(src, lang)

    assert real_sg is _boom
    monkeypatch.setattr(ts_mod, "parse_sg_root", _tsx_only)
    assert _parse_ts_sg_root("const x = <number>y; test.skip('a', () => {});") is not None


@settings(max_examples=50, deadline=None)
@given(
    prefix=st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789 _/'\"`()[]{};:\né🚀<>", max_size=80),
    active_name=st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789 _-", min_size=1, max_size=20),
    skip_name=st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789 _-", min_size=1, max_size=20),
)
def test_property_scan_and_strip_ts_calls_never_crashes_and_isolates_disabled_spans(
    prefix: str, active_name: str, skip_name: str
) -> None:
    """Hypothesis property: arbitrary JS/TS snippets never crash scan_and_strip_ts_calls, and valid disabled blocks never leak into active_titles."""
    # Arbitrary text crash-freedom
    s_raw, a_raw, all_raw = scan_and_strip_ts_calls(prefix)
    assert isinstance(s_raw, str)
    assert a_raw <= all_raw or not all_raw

    # Structured valid TS file: active test always kept, skipped test always stripped
    if active_name == skip_name:
        skip_name = skip_name + "_skip"
    inv_keep = _inv("PROP-KEEP")
    inv_drop = _inv("PROP-DROP")
    src = (
        f'describe("suite {inv_drop}", () => {{\n'
        f'  test.skip("{skip_name}", () => {{ /* {inv_drop} */ }});\n'
        f'  test("{active_name}", () => {{ /* {inv_keep} */ }});\n'
        "});\n"
    )
    stripped, active_titles, all_titles = scan_and_strip_ts_calls(src)
    assert inv_keep in stripped
    assert inv_drop not in stripped
    assert active_name in active_titles
    assert skip_name not in active_titles
    assert skip_name in all_titles
