"""Phase 4 decomposition parity, LOC cap, acyclic DAG, chokepoint, and edge-branch tests for eidos.vcs.consumers."""

from __future__ import annotations

import ast
import importlib
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from eidos.core.index.graph.storage import ensure_cache_schema
from eidos.vcs import consumers, consumers_barrels, consumers_symbols
from eidos.vcs.structural import _SymbolMapCache

MAX_DECOMPOSED_LOC = 1200

_EXPECTED_SYMBOLS_EXPORTS: tuple[str, ...] = (
    "_MIN_SYMBOL_TOKEN_LEN",
    "_NAMESPACE_EXTS",
    "_JS_TS_EXTS",
    "_CASE_INSENSITIVE_EXTS",
    "_CHANGE_KIND_SEVERITY",
    "_TOP_LEVEL_ASSIGN_RE",
    "_TOP_LEVEL_SKIP_NAMES",
    "_TS_DECL_KINDS",
    "_FileChangeSummary",
    "_JsTsImportBinding",
    "_ts_sg_lang_for_suffix",
    "_unquote_js_string",
    "_extract_js_ts_exported_names",
    "_ts_specifier_names",
    "_inspect_js_ts_default_and_aliases",
    "_parse_js_ts_file_imports",
    "_merge_js_ts_bindings",
    "_norm_path",
    "_exact_token_for_symbol",
    "_token_for_symbol",
    "_changed_line_ranges",
    "_innermost_overlapping_symbols",
    "_is_python_dunder",
    "_is_wildcard_reexport_key",
    "_extract_python_top_level_assigns",
    "_extract_top_level_identifiers",
    "_load_file_tokens",
    "_load_symbol_references",
    "_ConsumerSymbolMatcher",
)

_EXPECTED_BARRELS_EXPORTS: tuple[str, ...] = (
    "_BARREL_FILENAMES",
    "_WILDCARD_REEXPORT_RE",
    "_barrel_reexport_tokens",
    "_is_facade_candidate",
    "_is_wildcard_barrel",
    "_expand_polyglot_wildcard_reexports",
    "_extract_py_rs_reexport_aliases",
    "_add_same_package_and_namespace_edges",
    "_has_surviving_pkg_or_namespace_sibling",
    "_collect_facade_candidates",
    "_resolve_barrel_propagated_symbols",
)


def _collect_eidos_imports(file_path: Path, current_module: str) -> set[str]:
    tree = ast.parse(file_path.read_text(encoding="utf-8"))
    pkg_parts = current_module.split(".")[:-1]
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("eidos."):
                    imported.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                base = pkg_parts[: len(pkg_parts) - (node.level - 1)]
                mod_name = ".".join([*base, node.module]) if node.module else ".".join(base)
            else:
                mod_name = node.module or ""
            if mod_name.startswith("eidos."):
                imported.add(mod_name)
                for alias in node.names:
                    if alias.name != "*":
                        imported.add(f"{mod_name}.{alias.name}")
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "import_module"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
            and node.args[0].value.startswith("eidos.")
        ):
            imported.add(node.args[0].value)
    return imported


def _collect_public_top_level_defs(file_path: Path) -> set[str]:
    tree = ast.parse(file_path.read_text(encoding="utf-8"))
    public_defs: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if not node.name.startswith("_"):
                public_defs.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and not target.id.startswith("_"):
                    public_defs.add(target.id)
        elif (
            isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and not node.target.id.startswith("_")
        ):
            public_defs.add(node.target.id)
    return public_defs


def _find_cycle(adj: dict[str, set[str]]) -> list[str] | None:
    state: dict[str, int] = {}
    stack: list[str] = []

    def _dfs(node: str) -> list[str] | None:
        state[node] = 1
        stack.append(node)
        for nxt in sorted(adj.get(node, ())):
            if nxt not in adj:
                continue
            st = state.get(nxt, 0)
            if st == 1:
                return [*stack[stack.index(nxt) :], nxt]
            if st == 0 and (cyc := _dfs(nxt)) is not None:
                return cyc
        stack.pop()
        state[node] = 2
        return None

    for node in sorted(adj):
        if state.get(node, 0) == 0 and (cyc := _dfs(node)) is not None:
            return cyc
    return None


def test_phase4_consumers_split_loc_acyclic_dag_and_sgroot_chokepoint() -> None:
    """Verify <1,200 LOC cap, strictly acyclic DAG (consumers -> consumers_barrels -> consumers_symbols), and zero direct SgRoot calls."""
    repo_root = Path(__file__).resolve().parent.parent
    mod_paths = {
        "eidos.vcs.consumers": repo_root / "src/eidos/vcs/consumers.py",
        "eidos.vcs.consumers_barrels": repo_root / "src/eidos/vcs/consumers_barrels.py",
        "eidos.vcs.consumers_symbols": repo_root / "src/eidos/vcs/consumers_symbols.py",
    }

    for mod_name, py_path in mod_paths.items():
        assert py_path.is_file(), f"Missing decomposed module: {py_path}"
        lines = py_path.read_text(encoding="utf-8").splitlines()
        assert len(lines) < MAX_DECOMPOSED_LOC, f"{mod_name} has {len(lines)} LOC (must be < {MAX_DECOMPOSED_LOC})"
        tree = ast.parse("\n".join(lines))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fn_loc = (node.end_lineno or node.lineno) - node.lineno + 1
                assert fn_loc < 500, f"{mod_name}::{node.name} exceeded 500 LOC ({fn_loc})"
            if isinstance(node, ast.Call):
                fn = node.func
                is_direct_sg = (isinstance(fn, ast.Name) and fn.id == "SgRoot") or (
                    isinstance(fn, ast.Attribute) and fn.attr == "SgRoot"
                )
                assert not is_direct_sg, f"Direct SgRoot() call forbidden in {mod_name}:{node.lineno}"

    # Strict acyclic DAG: consumers -> consumers_barrels -> consumers_symbols
    imports_by_mod = {m: _collect_eidos_imports(p, m) for m, p in mod_paths.items()}
    assert "eidos.vcs.consumers" not in imports_by_mod["eidos.vcs.consumers_symbols"]
    assert "eidos.vcs.consumers_barrels" not in imports_by_mod["eidos.vcs.consumers_symbols"]
    assert "eidos.vcs.consumers" not in imports_by_mod["eidos.vcs.consumers_barrels"]
    assert "eidos.vcs.consumers_symbols" in imports_by_mod["eidos.vcs.consumers_barrels"]
    assert "eidos.vcs.consumers_barrels" in imports_by_mod["eidos.vcs.consumers"]
    assert "eidos.vcs.consumers_symbols" in imports_by_mod["eidos.vcs.consumers"]

    group_set = set(mod_paths)
    adj = {m: {imp for imp in imps if imp in group_set and imp != m} for m, imps in imports_by_mod.items()}
    assert _find_cycle(adj) is None


def test_phase4_consumers_facade_reexport_parity() -> None:
    """Verify exact facade re-export identity for all public and private symbols across consumers submodules."""
    repo_root = Path(__file__).resolve().parent.parent
    facade_mod = importlib.import_module("eidos.vcs.consumers")
    facade_all = getattr(facade_mod, "__all__", None)
    if facade_all is not None:
        assert not [s for s in facade_all if str(s).startswith("_")]

    assert callable(facade_mod.find_untouched_consumers)
    assert callable(facade_mod._extract_file_change_summary)

    for submod_name, rel_path, expected_syms in (
        ("eidos.vcs.consumers_symbols", "src/eidos/vcs/consumers_symbols.py", _EXPECTED_SYMBOLS_EXPORTS),
        ("eidos.vcs.consumers_barrels", "src/eidos/vcs/consumers_barrels.py", _EXPECTED_BARRELS_EXPORTS),
    ):
        submod = importlib.import_module(submod_name)
        public_defs = _collect_public_top_level_defs(repo_root / rel_path)
        for sym in sorted(public_defs | set(expected_syms)):
            assert hasattr(submod, sym), f"{submod_name} missing {sym}"
            assert hasattr(facade_mod, sym), f"eidos.vcs.consumers missing re-export {sym}"
            assert getattr(facade_mod, sym) is getattr(submod, sym), (
                f"eidos.vcs.consumers.{sym} must reference exact object from {submod_name}.{sym}"
            )


def test_consumers_symbols_edge_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover defensive error handling, parser fallbacks, PHP case-insensitivity, and matcher edge branches in consumers_symbols.py."""
    # 1. _FileChangeSummary.add_symbol skips empty/short tokens.
    summary = consumers_symbols._FileChangeSummary()
    summary.add_symbol("", "validTok", "body_changed")
    summary.add_symbol("ab", "ab", "body_changed")
    assert summary.symbol_kinds == {}

    # 2. _inspect_js_ts_default_and_aliases: SFC with non-export block, local `as default`, and parse_sg_root error.
    vue_multi = (
        '<script lang="ts">\nconst helperVal = 1;\n</script>\n'
        '<script setup lang="ts">\nfunction localHero() { return 1; }\nexport { localHero as default };\n</script>\n'
    )
    has_def, def_name, _is_named, aliases, has_reexp = consumers_symbols._inspect_js_ts_default_and_aliases(
        vue_multi, ".vue"
    )
    assert has_def is True
    assert def_name == "localHero"
    assert aliases == {}
    assert has_reexp is False

    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("simulated parse error")

    with monkeypatch.context() as mp:
        mp.setattr(consumers_symbols, "parse_sg_root", _boom)
        assert consumers_symbols._inspect_js_ts_default_and_aliases("export const x = 1;\n", ".ts") == (
            False,
            None,
            False,
            {},
            False,
        )
        assert consumers_symbols._parse_js_ts_file_imports('import { a } from "./b";\n', ".ts") is None

    # 3. _extract_python_top_level_assigns: syntax error -> None; annotated assign extracted.
    assert consumers_symbols._extract_python_top_level_assigns("def broken(:\n") is None
    ann_assigns = consumers_symbols._extract_python_top_level_assigns("MAX_LIMIT: int = 42\n__all__ = ['MAX_LIMIT']\n")
    assert ann_assigns == [("MAX_LIMIT", 1, 1)]

    # 4. _load_file_tokens empty input & _load_symbol_references OperationalError fallback.
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure_cache_schema(conn)
    assert consumers_symbols._load_file_tokens(conn, []) == {}

    class _BrokenConn:
        def execute(self, *_args: Any, **_kwargs: Any) -> Any:
            raise sqlite3.OperationalError("no such table")

    assert consumers_symbols._load_symbol_references(_BrokenConn(), ["src/a.py"]) == ({}, {})
    conn.close()

    # 5. _ConsumerSymbolMatcher: unsupported ext, OSError, missing specs, PHP case-insensitivity, default_props member fallback, append_default_removal.
    (tmp_path / "src").mkdir()
    (tmp_path / "src/notes.txt").write_text("computeTotal\n", encoding="utf-8")
    (tmp_path / "src/Caller.php").write_text("<?php\nfunction run() { return computetotal(1); }\n", encoding="utf-8")
    (tmp_path / "src/bad.ts").write_text('import { a } from "./a";\n', encoding="utf-8")

    matcher_none = consumers_symbols._ConsumerSymbolMatcher(
        idx_root=None,
        import_specs_by_edge={},
        refs_by_file_exact={},
        refs_by_file_lower={},
    )
    assert matcher_none.collect_ast_non_comment_idents("src/a.py") is None
    assert matcher_none.get_js_ts_import_binding("src/a.ts", "src/b.ts") is None

    matcher = consumers_symbols._ConsumerSymbolMatcher(
        idx_root=tmp_path,
        import_specs_by_edge={
            ("src/missing.ts", "src/a.ts"): {"./a"},
            ("src/bad.ts", "src/a.ts"): {"./a"},
        },
        refs_by_file_exact={
            "src/app.ts": {"runCalc": [12], "DefaultMod": [7]},
        },
        refs_by_file_lower={},
    )
    # Unsupported ext and missing file fail open in has_non_comment_ident.
    assert matcher.collect_ast_non_comment_idents("src/notes.txt") is None
    assert matcher.collect_ast_non_comment_idents("src/missing.py") is None
    assert matcher.has_non_comment_ident("src/notes.txt", "", "") is False
    assert matcher.has_non_comment_ident("src/notes.txt", "computeTotal", "computetotal") is True
    # PHP case-insensitive non-comment AST identifier match.
    assert matcher.has_non_comment_ident("src/Caller.php", "ComputeTotal", "computetotal", "ComputeTotal") is True
    assert matcher.has_non_comment_ident("src/Caller.php", "MissingFn", "missingfn", "MissingFn") is False

    # Unmatched edge, missing TS file OSError, and parser failure -> None.
    assert matcher.get_js_ts_import_binding("src/app.ts", "src/other.ts") is None
    assert matcher.get_js_ts_import_binding("src/missing.ts", "src/a.ts") is None
    with monkeypatch.context() as mp:
        mp.setattr(consumers_symbols, "_parse_js_ts_file_imports", lambda *_a, **_kw: None)
        assert matcher.get_js_ts_import_binding("src/bad.ts", "src/a.ts") is None

    # Explicit ESM edge: empty sym_exact falls back to root_name; default_props member falls back to match_symbol_in_file.
    binding_esm = consumers_symbols._JsTsImportBinding(
        named={"runCalc": {"runCalc"}},
        has_default=True,
        default_locals={"DefaultMod"},
        default_props={"Client"},
        default_prop_lines={"Client": [10]},
        has_any_matched_stmt=True,
    )
    hit, lines = matcher.match_symbol_for_edge("src/app.ts", "runCalc", "runcalc", "", {"runcalc"}, binding_esm)
    assert hit is True and lines == [12]

    (tmp_path / "src/app.ts").write_text(
        "import DefaultMod from './m';\nDefaultMod.Client.fetch();\n", encoding="utf-8"
    )
    hit_mem, _lines_mem = matcher.match_symbol_for_edge(
        "src/app.ts", "Client.fetch", "fetch", "fetch", {"fetch", "client"}, binding_esm
    )
    assert hit_mem is True

    # append_default_removal: None no-op + populated default_locals refs.
    sum_def = consumers_symbols._FileChangeSummary(default_export_removed=True, default_export_symbol="DefaultHero")
    m_syms: list[str] = []
    m_kinds: set[str] = set()
    m_lines: list[int] = []
    matcher.append_default_removal("src/app.ts", sum_def, None, m_syms, m_kinds, m_lines)
    assert m_syms == []
    matcher.append_default_removal("src/app.ts", sum_def, binding_esm, m_syms, m_kinds, m_lines)
    assert m_syms == ["DefaultHero"]
    assert m_kinds == {"symbol_removed"}
    assert m_lines == [7]


def test_consumers_barrels_edge_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover wildcard expansion, Rust/Python fallback probes, same-package/namespace edges, and barrel propagation branches."""
    # 1. _is_wildcard_barrel edge guards: non-barrel, root=None, missing file, OSError.
    assert consumers_barrels._is_wildcard_barrel(SimpleNamespace(root=tmp_path), "src/helper.py") is False
    assert consumers_barrels._is_wildcard_barrel(SimpleNamespace(root=None), "src/__init__.py") is False
    assert consumers_barrels._is_wildcard_barrel(SimpleNamespace(root=tmp_path), "src/__init__.py") is False
    barrel_dir = tmp_path / "src/pkg"
    barrel_dir.mkdir(parents=True)
    barrel_file = barrel_dir / "__init__.py"
    barrel_file.write_text("from .core import *\n", encoding="utf-8")
    with monkeypatch.context() as mp:
        mp.setattr(Path, "read_text", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("denied")))
        assert consumers_barrels._is_wildcard_barrel(SimpleNamespace(root=tmp_path), "src/pkg/__init__.py") is False

    # 2. _expand_polyglot_wildcard_reexports: cycle guard, empty specs, Python src/<rem> fallback, Rust crate/self/super/mod.rs probes.
    (tmp_path / "src/mypkg").mkdir(parents=True)
    (tmp_path / "src/mypkg/core.py").write_text(
        "def public_calc():\n    return 1\n\ndef _private_helper():\n    return 2\n\nclass Box:\n    def inner(self):\n        return 3\n",
        encoding="utf-8",
    )
    (tmp_path / "crates/demo/src/sub").mkdir(parents=True)
    (tmp_path / "crates/demo/src/lib.rs").write_text("pub mod sub;\npub fn crate_root_fn() {}\n", encoding="utf-8")
    (tmp_path / "crates/demo/src/top.rs").write_text("pub fn top_fn() {}\n", encoding="utf-8")
    (tmp_path / "crates/demo/src/sub/mod.rs").write_text("pub fn sub_mod_fn() {}\npub mod leaf;\n", encoding="utf-8")
    (tmp_path / "crates/demo/src/sub/leaf.rs").write_text("pub fn leaf_fn() {}\n", encoding="utf-8")

    smap_dummy = _SymbolMapCache({})
    # Cycle / visited guard returns unexpanded set immediately.
    assert consumers_barrels._expand_polyglot_wildcard_reexports(
        "src/index.ts", {"*:./a"}, smap_dummy, 0, _visited={"src/index.ts"}
    ) == {"*:./a"}
    # Empty specs skipped cleanly.
    assert consumers_barrels._expand_polyglot_wildcard_reexports(
        "src/index.ts", {"*:   "}, smap_dummy, 0, repo_root=tmp_path
    ) == {"*:   "}
    assert consumers_barrels._expand_polyglot_wildcard_reexports(
        "src/pkg/__init__.py", {"*:   "}, smap_dummy, 0, repo_root=tmp_path
    ) == {"*:   "}
    assert consumers_barrels._expand_polyglot_wildcard_reexports(
        "crates/demo/src/lib.rs", {"::*"}, smap_dummy, 0, repo_root=tmp_path
    ) == {"::*"}
    # Unresolvable/escaping relative path skipped cleanly.
    assert consumers_barrels._expand_polyglot_wildcard_reexports(
        "src/index.ts", {"*:../../outside_escape"}, smap_dummy, 0, repo_root=tmp_path
    ) == {"*:../../outside_escape"}
    # Python absolute module probe resolves `src/mypkg/core.py` and filters private names & class methods.
    py_exp = consumers_barrels._expand_polyglot_wildcard_reexports(
        "app/entry.py", {"*:mypkg.core", "*:nonexistent.mod"}, smap_dummy, 0, repo_root=tmp_path
    )
    assert "public_calc" in py_exp and "Box" in py_exp
    assert "_private_helper" not in py_exp
    # Rust `crate::`, `self::`, `super::`, and `mod.rs`/`lib.rs` probes.
    rs_exp = consumers_barrels._expand_polyglot_wildcard_reexports(
        "crates/demo/src/sub/leaf.rs",
        {"crate::top::*", "super::*", "top::*", "missing_mod::*"},
        smap_dummy,
        0,
        repo_root=tmp_path,
    )
    assert {"top_fn", "sub_mod_fn"} <= rs_exp
    rs_self_exp = consumers_barrels._expand_polyglot_wildcard_reexports(
        "crates/demo/src/sub/mod.rs",
        {"self::leaf::*"},
        smap_dummy,
        0,
        repo_root=tmp_path,
    )
    assert "leaf_fn" in rs_self_exp

    # 3. _extract_py_rs_reexport_aliases: Python syntax error + Rust `as _` discard + _get_py_rs_reexport_aliases cache/OSError.
    assert consumers_barrels._extract_py_rs_reexport_aliases("def broken(:\n", ".py") == ({}, set())
    rs_aliases, rs_unaliased = consumers_barrels._extract_py_rs_reexport_aliases(
        "pub use crate::sub::{Item as _, Keep as Renamed, Keep};\n", ".rs"
    )
    assert rs_aliases == {"Keep": {"Renamed"}}
    assert "Keep" in rs_unaliased and "_" not in rs_unaliased

    alias_cache: dict[str, tuple[dict[str, set[str]], set[str]]] = {}
    assert consumers_barrels._get_py_rs_reexport_aliases("src/missing.py", tmp_path, alias_cache) == ({}, set())
    # Second call hits cache directly.
    assert consumers_barrels._get_py_rs_reexport_aliases("src/missing.py", tmp_path, alias_cache) == ({}, set())
    assert consumers_barrels._get_py_rs_reexport_aliases("src/other.ts", tmp_path, alias_cache) == ({}, set())

    # 4. _add_same_package_and_namespace_edges: Go pkg cache hit + C# vs Java same-namespace isolation.
    go_dir = tmp_path / "pkg/pay"
    go_dir.mkdir(parents=True)
    (go_dir / "a.go").write_text("package pay\nfunc Alpha() {}\n", encoding="utf-8")
    (go_dir / "b.go").write_text("package pay\nfunc Beta() {}\n", encoding="utf-8")
    (go_dir / "c.go").write_text("package pay\nfunc Gamma() {}\n", encoding="utf-8")
    importers: dict[str, dict[str, tuple[int, str, bool]]] = {}
    go_sum = consumers_symbols._FileChangeSummary()
    go_sum.add_symbol("Alpha", "Alpha", "body_changed")
    cs_sum = consumers_symbols._FileChangeSummary()
    cs_sum.add_symbol("Invoice", "Invoice", "body_changed")
    same_edges = consumers_barrels._add_same_package_and_namespace_edges(
        summaries={"pkg/pay/a.go": go_sum, "pkg/pay/b.go": go_sum, "src/Invoice.cs": cs_sum},
        versions={"pkg/pay/a.go": ("package pay\n", "package pay\n")},
        idx_root=tmp_path,
        go_files_by_dir={"pkg/pay": ["pkg/pay/a.go", "pkg/pay/b.go", "pkg/pay/c.go"]},
        ns_to_files={"Acme.Billing": {"src/Invoice.cs", "src/Peer.cs", "src/JavaPeer.java"}},
        file_declared_ns={"src/Invoice.cs": {"Acme.Billing"}},
        file_owner={"pkg/pay/c.go": "CMP-PAY", "src/Peer.cs": "CMP-CS"},
        importers_by_target=importers,
    )
    assert ("pkg/pay/c.go", "pkg/pay/a.go") in same_edges
    assert ("src/Peer.cs", "src/Invoice.cs") in same_edges
    assert ("src/JavaPeer.java", "src/Invoice.cs") not in same_edges

    # 5. _has_surviving_pkg_or_namespace_sibling across Go, C# namespace, and non-matching files.
    del_go = consumers_symbols._FileChangeSummary(is_deleted=True)
    assert (
        consumers_barrels._has_surviving_pkg_or_namespace_sibling(
            "pkg/pay/a.go", del_go, {"pkg/pay/a.go"}, {"pkg/pay": ["pkg/pay/a.go", "pkg/pay/b.go"]}, {}
        )
        is True
    )
    assert (
        consumers_barrels._has_surviving_pkg_or_namespace_sibling(
            "pkg/pay/a.go", del_go, {"pkg/pay/a.go"}, {"pkg/pay": ["pkg/pay/a.go"]}, {}
        )
        is False
    )
    del_cs = consumers_symbols._FileChangeSummary(is_deleted=True, deleted_namespaces=["Acme.Billing"])
    assert (
        consumers_barrels._has_surviving_pkg_or_namespace_sibling(
            "src/DocOnly.cs", del_cs, {"src/DocOnly.cs"}, {}, {"Acme.Billing": {"src/DocOnly.cs", "src/Other.cs"}}
        )
        is True
    )
    assert (
        consumers_barrels._has_surviving_pkg_or_namespace_sibling(
            "src/DocOnly.cs", del_cs, {"src/DocOnly.cs"}, {}, {"Acme.Billing": {"src/DocOnly.cs"}}
        )
        is False
    )
    assert (
        consumers_barrels._has_surviving_pkg_or_namespace_sibling(
            "src/plain.py", consumers_symbols._FileChangeSummary(is_deleted=True), {"src/plain.py"}, {}, {}
        )
        is False
    )

    # 6. _resolve_barrel_propagated_symbols: explicit named without reexported, namespace_exports/wildcard skipping default, has_namespace fallback, and Python aliased+unaliased.
    sum_mix = consumers_symbols._FileChangeSummary()
    sum_mix.add_symbol("default", "default", "body_changed")
    sum_mix.add_symbol("compute", "compute", "body_changed")

    # Explicit ESM named import without re-export MUST NOT propagate as a public barrel export (VCS-6)
    b_named_only = consumers_symbols._JsTsImportBinding(named={"compute": {"compute"}}, has_any_matched_stmt=True)
    prop_named = consumers_barrels._resolve_barrel_propagated_symbols(
        idx=SimpleNamespace(root=tmp_path),
        idx_root=tmp_path,
        mid_file="src/mid.ts",
        summary=sum_mix,
        mid_binding=b_named_only,
        tokens_by_file={},
        excluded_diff_files=set(),
        smap=None,
        py_rs_alias_cache={},
    )
    assert prop_named == []

    # namespace_exports + has_wildcard_reexport both skip `default`
    b_ns_wc = consumers_symbols._JsTsImportBinding(
        namespace_exports={"Utils"},
        has_namespace=True,
        has_wildcard_reexport=True,
        has_any_matched_stmt=True,
    )
    prop_ns_wc = consumers_barrels._resolve_barrel_propagated_symbols(
        idx=SimpleNamespace(root=tmp_path),
        idx_root=tmp_path,
        mid_file="src/mid.ts",
        summary=sum_mix,
        mid_binding=b_ns_wc,
        tokens_by_file={},
        excluded_diff_files=set(),
        smap=None,
        py_rs_alias_cache={},
    )
    assert ("compute", "Utils.compute") in [p[:2] for p in prop_ns_wc]
    assert ("compute", "compute") in [p[:2] for p in prop_ns_wc]
    assert all(p[0] != "default" for p in prop_ns_wc)

    # Pure `import * as ns from './a'` fallback via tokens_by_file
    b_ns_only = consumers_symbols._JsTsImportBinding(has_namespace=True, has_any_matched_stmt=True)
    prop_ns_only = consumers_barrels._resolve_barrel_propagated_symbols(
        idx=SimpleNamespace(root=tmp_path),
        idx_root=tmp_path,
        mid_file="src/mid.ts",
        summary=sum_mix,
        mid_binding=b_ns_only,
        tokens_by_file={"src/mid.ts": {"compute"}},
        excluded_diff_files=set(),
        smap=None,
        py_rs_alias_cache={},
    )
    assert [p[:2] for p in prop_ns_only] == [("compute", "compute")]

    # Python named barrel exporting both aliased and unaliased symbol
    py_barrel = tmp_path / "src/dual_barrel.py"
    py_barrel.write_text("from .core import compute as run_compute, compute\n", encoding="utf-8")
    prop_py = consumers_barrels._resolve_barrel_propagated_symbols(
        idx=SimpleNamespace(root=tmp_path),
        idx_root=tmp_path,
        mid_file="src/dual_barrel.py",
        summary=sum_mix,
        mid_binding=None,
        tokens_by_file={"src/dual_barrel.py": {"compute", "run_compute"}},
        excluded_diff_files=set(),
        smap=None,
        py_rs_alias_cache={},
    )
    assert {p[1] for p in prop_py} == {"run_compute", "compute"}


def test_consumers_facade_edge_branches(tmp_path: Path) -> None:
    """Cover _extract_file_change_summary and find_untouched_consumers edge branches in consumers.py."""
    # 1. Deleted Go file with top-level constant & deleted C# file with namespace.
    go_del = "package pay\nconst MAX_FEE = 100\nfunc Charge() int { return MAX_FEE }\n"
    sum_go_del = consumers._extract_file_change_summary(
        "pkg/pay/fee.go", go_del, None, smap=_SymbolMapCache({}), symbol_diff=None
    )
    assert sum_go_del.is_deleted is True
    assert {"Charge", "MAX_FEE"} <= set(sum_go_del.symbol_kinds)

    cs_del = "namespace Acme.Billing;\npublic class DocNotes {}\n"
    sum_cs_del = consumers._extract_file_change_summary(
        "src/DocNotes.cs", cs_del, None, smap=_SymbolMapCache({}), symbol_diff=None
    )
    assert sum_cs_del.is_deleted is True
    assert sum_cs_del.deleted_namespaces == ["Acme.Billing"]

    # 2. Brand-new TS barrel file with wildcard export (skipped) and named boundary export (added).
    ts_added = 'export * from "./sub";\nexport { alphaFn } from "./alpha";\nexport function betaFn() { return 1; }\n'
    smap_add = _SymbolMapCache({"src/index.ts": (None, ts_added)})
    sum_add = consumers._extract_file_change_summary("src/index.ts", None, ts_added, smap=smap_add, symbol_diff=None)
    assert "betaFn" in sum_add.symbol_kinds and "alphaFn" in sum_add.symbol_kinds
    assert all(not k.startswith("*:") for k in sum_add.symbol_kinds)

    # 3. Both old_c and new_c None -> empty summary.
    sum_empty = consumers._extract_file_change_summary(
        "src/x.py", None, None, smap=_SymbolMapCache({}), symbol_diff=None
    )
    assert not sum_empty.is_deleted and not sum_empty.symbol_kinds

    # 4. JS/TS unexported function body edit ignored; removed/edited non-Python top-level constants tracked & re-export filtered.
    ts_priv_old = "function privateHelper() { return 1; }\nexport function publicApi() { return 2; }\n"
    ts_priv_new = "function privateHelper() { return 9; }\nexport function publicApi() { return 2; }\n"
    smap_priv = _SymbolMapCache({"src/priv.ts": (ts_priv_old, ts_priv_new)})
    sum_priv = consumers._extract_file_change_summary(
        "src/priv.ts", ts_priv_old, ts_priv_new, smap=smap_priv, symbol_diff=smap_priv.diff("src/priv.ts")
    )
    assert "privateHelper" not in sum_priv.symbol_kinds

    go_const_old = "package pay\nconst OLD_RATE = 10\nconst KEPT_RATE = 20\n"
    go_const_new = "package pay\nconst KEPT_RATE = 25\n"
    smap_go_c = _SymbolMapCache({"pkg/pay/rates.go": (go_const_old, go_const_new)})
    sum_go_c = consumers._extract_file_change_summary(
        "pkg/pay/rates.go", go_const_old, go_const_new, smap=smap_go_c, symbol_diff=None
    )
    assert sum_go_c.symbol_kinds.get("OLD_RATE") == {"symbol_removed"}
    assert sum_go_c.symbol_kinds.get("KEPT_RATE") == {"body_changed"}

    # 5. find_untouched_consumers: deleted doc-only C# file (with vs without surviving sibling), deleted Python file,
    #    blank code_file skipped, and all-candidates-in-diff early exit.
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure_cache_schema(conn)

    class _MemIndex:
        def __init__(self, root: Path, db_conn: sqlite3.Connection) -> None:
            self.root = root
            self.eidos_dir = root / "eidos"
            self._conn = db_conn

        def _ensure_synced(self) -> None:
            return None

        def _get_connection(self) -> sqlite3.Connection:
            return self._conn

    (tmp_path / "eidos").mkdir(exist_ok=True)
    # Seed indexed_files & code_symbols for C# namespace consumer + Python direct importer + blank symbol row.
    with conn:
        conn.execute(
            "INSERT INTO indexed_files (rel_path, doc_type, doc_id, mtime, sha256) VALUES ('src/App.cs', 'code/source', 'CMP-APP', 1.0, 'a');"
        )
        conn.execute(
            "INSERT INTO indexed_files (rel_path, doc_type, doc_id, mtime, sha256) VALUES ('src/Caller.py', 'code/source', 'CMP-APP', 1.0, 'b');"
        )
        conn.execute(
            "INSERT INTO indexed_files (rel_path, doc_type, doc_id, mtime, sha256) VALUES ('src/Sibling.cs', 'code/source', 'CMP-APP', 1.0, 'c');"
        )
        # Empty symbol row exercises `if not src_file or not imp: continue`
        conn.execute(
            "INSERT INTO code_symbols (file_path, symbol, kind, entity_id, line_start, line_end, is_primary, is_test) VALUES ('src/App.cs', '', 'import', 'CMP-APP', 1, 1, 1, 0);"
        )
        # Single-segment unmatched namespace import exercises `if "." not in probe: break`
        conn.execute(
            "INSERT INTO code_symbols (file_path, symbol, kind, entity_id, line_start, line_end, is_primary, is_test) VALUES ('src/App.cs', 'UnknownTopNs', 'import', 'CMP-APP', 2, 2, 1, 0);"
        )
        # Matching namespace import for deleted doc-only C# file
        conn.execute(
            "INSERT INTO code_symbols (file_path, symbol, kind, entity_id, line_start, line_end, is_primary, is_test) VALUES ('src/App.cs', 'Acme.Solo.Extra', 'import', 'CMP-APP', 3, 3, 1, 0);"
        )
        # Self-import edge exercises `if not dst or dst == src_file: continue`
        conn.execute(
            "INSERT INTO code_symbols (file_path, symbol, kind, entity_id, line_start, line_end, is_primary, is_test) VALUES ('src/Caller.py', 'src.Caller', 'import', 'CMP-APP', 1, 1, 1, 0);"
        )
        # Direct Python import of deleted module
        conn.execute(
            "INSERT INTO code_symbols (file_path, symbol, kind, entity_id, line_start, line_end, is_primary, is_test) VALUES ('src/Caller.py', 'src.gone_mod', 'import', 'CMP-APP', 2, 2, 1, 0);"
        )
        conn.execute("INSERT INTO file_tokens_fts (rel_path, tokens) VALUES ('src/App.cs', 'acme solo');")
        conn.execute("INSERT INTO file_tokens_fts (rel_path, tokens) VALUES ('src/Caller.py', 'gone_mod');")

    idx = _MemIndex(tmp_path, conn)
    cs_doc_only = "namespace Acme.Solo;\n// doc-only file without symbols\n"
    py_gone = "def old_fn():\n    return 1\n"

    res = consumers.find_untouched_consumers(
        idx=idx,
        code_files=["", "src/SoloDoc.cs", "src/gone_mod.py"],
        versions={"src/SoloDoc.cs": (cs_doc_only, None), "src/gone_mod.py": (py_gone, None)},
        smap=_SymbolMapCache({}),
        symbol_diffs={},
    )
    by_pair = {(r["file"], r["target_file"]): r for r in res}
    assert ("src/App.cs", "src/SoloDoc.cs") in by_pair
    assert by_pair[("src/App.cs", "src/SoloDoc.cs")]["change_kinds"] == ["file_deleted"]
    assert ("src/Caller.py", "src/gone_mod.py") in by_pair
    assert by_pair[("src/Caller.py", "src/gone_mod.py")]["change_kinds"] == ["file_deleted"]

    # When every candidate importer is already in all_changed_files -> early empty return.
    res_all_excl = consumers.find_untouched_consumers(
        idx=idx,
        code_files=["src/SoloDoc.cs", "src/gone_mod.py"],
        versions={"src/SoloDoc.cs": (cs_doc_only, None), "src/gone_mod.py": (py_gone, None)},
        smap=_SymbolMapCache({}),
        symbol_diffs={},
        all_changed_files=["src/App.cs", "src/Caller.py"],
    )
    assert res_all_excl == []
    conn.close()
