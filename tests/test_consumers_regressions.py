"""Regression tests for untouched consumers, barrel re-exports, facade parity, and polyglot Public Surface extraction."""

from __future__ import annotations

import ast
import importlib
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from eidos.core.index.ast_diff import PublicSymbolDiff
from eidos.core.index.graph.storage import ensure_cache_schema
from eidos.core.spec.models import ValidationReport
from eidos.core.spec.parser import parse_spec_file
from eidos.core.spec.surface_ast import extract_polyglot_base_classes
from eidos.core.spec.surface_extract import _strip_leading_angle_type_params
from eidos.core.spec.surface_validator import PUBLIC_SURFACE_EXTRACTOR_VERSION, PublicSurfaceValidator
from eidos.vcs import consumers, consumers_barrels, consumers_symbols
from eidos.vcs.drift import detect_drift
from eidos.vcs.structural import _SymbolMapCache
from tests._helpers import commit_all, find_import_cycle, init_git_repo, write_minimal_eidos, write_text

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


def _collect_resolved_eidos_imports(file_path: Path, current_module: str) -> set[str]:
    """Collect absolute, relative, and importlib.import_module `eidos.*` imports from a module."""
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


def _init_consumer_repo(
    tmp_path: Path,
    name: str,
    *,
    runtime: str = "TypeScript 5",
    source_path: str = "src",
) -> tuple[Path, Path]:
    repo = init_git_repo(tmp_path / name)
    eidos_dir = write_minimal_eidos(repo, system_id="SYS-TEST", title="Test System", include_arch=False)
    write_text(
        eidos_dir / "architecture" / "containers" / "app.md",
        f"---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\n"
        f"container_type: library\nruntime: {runtime}\nsource_path: {source_path}\n---\n# App\n",
    )
    return repo, eidos_dir


def _validate_surface(repo: Path, eidos_dir: Path, spec_path: Path) -> ValidationReport:
    doc = parse_spec_file(spec_path)
    report = ValidationReport()
    PublicSurfaceValidator()._verify_entity_public_surface(doc, repo, eidos_dir, report)
    return report


# =============================================================================
# 1. Decomposition Parity, LOC Cap, Acyclic DAG & Chokepoint (eidos.vcs.consumers*)
# =============================================================================


def test_consumers_split_loc_acyclic_dag_and_sgroot_chokepoint() -> None:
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
    imports_by_mod = {m: _collect_resolved_eidos_imports(p, m) for m, p in mod_paths.items()}
    assert "eidos.vcs.consumers" not in imports_by_mod["eidos.vcs.consumers_symbols"]
    assert "eidos.vcs.consumers_barrels" not in imports_by_mod["eidos.vcs.consumers_symbols"]
    assert "eidos.vcs.consumers" not in imports_by_mod["eidos.vcs.consumers_barrels"]
    assert "eidos.vcs.consumers_symbols" in imports_by_mod["eidos.vcs.consumers_barrels"]
    assert "eidos.vcs.consumers_barrels" in imports_by_mod["eidos.vcs.consumers"]
    assert "eidos.vcs.consumers_symbols" in imports_by_mod["eidos.vcs.consumers"]

    group_set = set(mod_paths)
    adj = {m: {imp for imp in imps if imp in group_set and imp != m} for m, imps in imports_by_mod.items()}
    assert find_import_cycle(adj) is None


def test_consumers_facade_reexport_parity() -> None:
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


# =============================================================================
# 2. Submodule Edge Branches (consumers_symbols, consumers_barrels, consumers)
# =============================================================================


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
    write_text(tmp_path / "src/notes.txt", "computeTotal\n")
    write_text(tmp_path / "src/Caller.php", "<?php\nfunction run() { return computetotal(1); }\n")
    write_text(tmp_path / "src/bad.ts", 'import { a } from "./a";\n')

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

    write_text(tmp_path / "src/app.ts", "import DefaultMod from './m';\nDefaultMod.Client.fetch();\n")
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
    write_text(tmp_path / "src/pkg/__init__.py", "from .core import *\n")
    with monkeypatch.context() as mp:
        mp.setattr(Path, "read_text", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("denied")))
        assert consumers_barrels._is_wildcard_barrel(SimpleNamespace(root=tmp_path), "src/pkg/__init__.py") is False

    # 2. _expand_polyglot_wildcard_reexports: cycle guard, empty specs, Python src/<rem> fallback, Rust crate/self/super/mod.rs probes.
    write_text(
        tmp_path / "src/mypkg/core.py",
        "def public_calc():\n    return 1\n\ndef _private_helper():\n    return 2\n\nclass Box:\n    def inner(self):\n        return 3\n",
    )
    write_text(tmp_path / "crates/demo/src/lib.rs", "pub mod sub;\npub fn crate_root_fn() {}\n")
    write_text(tmp_path / "crates/demo/src/top.rs", "pub fn top_fn() {}\n")
    write_text(tmp_path / "crates/demo/src/sub/mod.rs", "pub fn sub_mod_fn() {}\npub mod leaf;\n")
    write_text(tmp_path / "crates/demo/src/sub/leaf.rs", "pub fn leaf_fn() {}\n")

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
    write_text(tmp_path / "pkg/pay/a.go", "package pay\nfunc Alpha() {}\n")
    write_text(tmp_path / "pkg/pay/b.go", "package pay\nfunc Beta() {}\n")
    write_text(tmp_path / "pkg/pay/c.go", "package pay\nfunc Gamma() {}\n")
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
    write_text(tmp_path / "src/dual_barrel.py", "from .core import compute as run_compute, compute\n")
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


# =============================================================================
# 3. Wildcard, Namespace, Two-Statement & Aliased Barrel Re-exports (TS, Py, Rust)
# =============================================================================


def test_wildcard_reexport_removal_ts_kept_deleted_migrated_and_tsconfig(tmp_path: Path) -> None:
    """Removing TS `export * from` (kept, deleted, transitive, or tsconfig alias) emits symbol_removed for downstream consumers."""
    repo, eidos_dir = _init_consumer_repo(tmp_path, "wc_ts_wildcard")
    write_text(repo / "tsconfig.json", '{"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]}}}\n')
    write_text(repo / "src/helpers.ts", "export function secretHelper(x: number): number { return x * 2; }\n")
    write_text(repo / "src/deleted_helpers.ts", "export function goneHelper(): number { return 7; }\n")
    write_text(
        repo / "src/migrated.ts",
        "export function keptSym(): number { return 1; }\nexport function droppedSym(): number { return 2; }\n",
    )
    write_text(repo / "src/leaf.ts", "export function deepWildFn(): number { return 9; }\n")
    write_text(repo / "src/mid.ts", 'export * from "./leaf";\n')
    write_text(repo / "src/aliased.ts", "export function aliasedWildFn(): number { return 11; }\n")
    write_text(
        repo / "src/index.ts",
        'export * from "./helpers";\n'
        'export * from "./deleted_helpers";\n'
        'export * from "./migrated";\n'
        'export * from "./mid";\n'
        'export * from "@/aliased";\n'
        "export function stayExported(): number { return 0; }\n",
    )
    write_text(
        repo / "src/app.ts",
        'import { secretHelper } from "./index";\nexport function runApp() { return secretHelper(3); }\n',
    )
    write_text(
        repo / "src/app_del.ts",
        'import { goneHelper } from "./index";\nexport function runDel() { return goneHelper(); }\n',
    )
    write_text(
        repo / "src/app_kept.ts",
        'import { keptSym } from "./index";\nexport function runKept() { return keptSym(); }\n',
    )
    write_text(
        repo / "src/app_dropped.ts",
        'import { droppedSym } from "./index";\nexport function runDrop() { return droppedSym(); }\n',
    )
    write_text(
        repo / "src/app_deep.ts",
        'import { deepWildFn, aliasedWildFn } from "./index";\n'
        "export function runDeep() { return deepWildFn() + aliasedWildFn(); }\n",
    )
    write_text(
        repo / "src/unrelated.ts",
        'import { stayExported } from "./index";\n'
        "function secretHelper() { return 0; }\n"
        "export function runOther() { return stayExported() + secretHelper(); }\n",
    )
    commit_all(repo, "baseline")

    # Remove all wildcards, delete deleted_helpers.ts, keep explicit re-export of keptSym only
    (repo / "src/deleted_helpers.ts").unlink()
    write_text(
        repo / "src/index.ts",
        'export { keptSym } from "./migrated";\nexport function stayExported(): number { return 0; }\n',
    )

    dr = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    by_file = {c["file"]: c for c in dr.untouched_consumers}

    assert "src/app.ts" in by_file
    assert by_file["src/app.ts"]["symbols"] == ["secretHelper"]
    assert "symbol_removed" in by_file["src/app.ts"]["change_kinds"]

    assert "src/app_del.ts" in by_file
    assert by_file["src/app_del.ts"]["symbols"] == ["goneHelper"]
    assert "symbol_removed" in by_file["src/app_del.ts"]["change_kinds"]

    assert "src/app_dropped.ts" in by_file
    assert by_file["src/app_dropped.ts"]["symbols"] == ["droppedSym"]
    assert "symbol_removed" in by_file["src/app_dropped.ts"]["change_kinds"]

    assert "src/app_deep.ts" in by_file
    assert set(by_file["src/app_deep.ts"]["symbols"]) == {"deepWildFn", "aliasedWildFn"}
    assert "symbol_removed" in by_file["src/app_deep.ts"]["change_kinds"]

    assert "src/app_kept.ts" not in by_file
    assert "src/unrelated.ts" not in by_file


def test_wildcard_reexport_removal_python(tmp_path: Path) -> None:
    """Removing Python `from .core import *` (and __all__-filtered wildcard) flags downstream importers."""
    repo, eidos_dir = _init_consumer_repo(tmp_path, "wc_py_wildcard", runtime="Python 3.12", source_path="pkg")
    write_text(
        eidos_dir / "architecture/containers/app.md",
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\nsource_path:\n  - pkg\n  - app.py\n  - app_all.py\n  - other.py\n---\n# App\n",
    )
    write_text(
        repo / "pkg/core.py",
        "TAX_RATE = 0.2\ndef compute_total(x: int) -> int:\n    return x * 2\n",
    )
    write_text(
        repo / "pkg/explicit_all.py",
        '__all__ = ["exported_api"]\ndef exported_api() -> int:\n    return 1\ndef unlisted_api() -> int:\n    return 2\n',
    )
    write_text(
        repo / "pkg/__init__.py",
        "from .core import *\nfrom .explicit_all import *\n\ndef stay_fn() -> int:\n    return 0\n",
    )
    write_text(repo / "app.py", "from pkg import compute_total\n\ndef main() -> int:\n    return compute_total(5)\n")
    write_text(
        repo / "app_all.py", "from pkg import exported_api\n\ndef run_all() -> int:\n    return exported_api()\n"
    )
    write_text(repo / "other.py", "from pkg import stay_fn\n\ndef run_other() -> int:\n    return stay_fn()\n")
    commit_all(repo, "baseline")

    write_text(repo / "pkg/__init__.py", "def stay_fn() -> int:\n    return 0\n")

    dr = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    by_file = {c["file"]: c for c in dr.untouched_consumers}

    assert "app.py" in by_file
    assert "compute_total" in by_file["app.py"]["symbols"]
    assert "symbol_removed" in by_file["app.py"]["change_kinds"]

    assert "app_all.py" in by_file
    assert by_file["app_all.py"]["symbols"] == ["exported_api"]
    assert "symbol_removed" in by_file["app_all.py"]["change_kinds"]

    assert "other.py" not in by_file


def test_wildcard_reexport_removal_rust(tmp_path: Path) -> None:
    """Removing Rust `pub use sub::*;` from `lib.rs` flags downstream Rust consumers."""
    repo, eidos_dir = _init_consumer_repo(tmp_path, "wc_rs_wildcard", runtime="Rust 1.80", source_path="src")
    write_text(repo / "Cargo.toml", '[package]\nname = "demo"\nversion = "0.1.0"\nedition = "2021"\n')
    write_text(repo / "src/sub.rs", "pub fn compute_total(x: i32) -> i32 { x * 2 }\n")
    write_text(
        repo / "src/lib.rs",
        "mod sub;\npub mod consumer;\npub mod other;\npub use sub::*;\npub fn stay_fn() -> i32 { 0 }\n",
    )
    write_text(repo / "src/consumer.rs", "use crate::compute_total;\npub fn run() -> i32 { compute_total(3) }\n")
    write_text(repo / "src/other.rs", "use crate::stay_fn;\npub fn run_other() -> i32 { stay_fn() }\n")
    commit_all(repo, "baseline")

    write_text(repo / "src/lib.rs", "mod sub;\npub mod consumer;\npub mod other;\npub fn stay_fn() -> i32 { 0 }\n")

    dr = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    by_file = {c["file"]: c for c in dr.untouched_consumers}

    assert "src/consumer.rs" in by_file
    assert by_file["src/consumer.rs"]["symbols"] == ["compute_total"]
    assert "symbol_removed" in by_file["src/consumer.rs"]["change_kinds"]
    assert "src/other.rs" not in by_file


def test_namespace_export_propagates_to_barrel_and_downstream(tmp_path: Path) -> None:
    """`export * as utils from './a'` flags both `index.ts` and 2-hop `app.ts` calling `utils.calc(...)`."""
    repo, eidos_dir = _init_consumer_repo(tmp_path, "wc_ns_export")
    write_text(
        repo / "src/a.ts",
        "export function calc(x: number): number { return x * 2; }\n"
        "export function keep(x: number): number { return x; }\n",
    )
    write_text(repo / "src/index.ts", 'export * as utils from "./a";\nexport function other(): number { return 1; }\n')
    write_text(repo / "src/two_stmt_ns.ts", 'import * as ns from "./a";\nexport { ns as helpers };\n')
    write_text(
        repo / "src/app.ts",
        'import { utils } from "./index";\nexport function run() {\n  return utils.calc(3);\n}\n',
    )
    write_text(
        repo / "src/app_alias.ts",
        'import { utils as u } from "./index";\nexport function runAlias() {\n  return u.calc(4);\n}\n',
    )
    write_text(
        repo / "src/app_two_stmt.ts",
        'import { helpers } from "./two_stmt_ns";\nexport function runTwoStmt() {\n  return helpers.calc(5);\n}\n',
    )
    write_text(
        repo / "src/app_keep.ts",
        'import { utils } from "./index";\nexport function runKeep() { return utils.keep(3); }\n',
    )
    write_text(
        repo / "src/app_unrelated.ts",
        'import { other } from "./index";\n'
        "function calc(x: number) { return x; }\n"
        "export function runUnrel() { return other() + calc(3); }\n",
    )
    commit_all(repo, "baseline")

    write_text(repo / "src/a.ts", "export function keep(x: number): number { return x; }\n")

    dr = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    by_file = {c["file"]: c for c in dr.untouched_consumers}

    assert "src/index.ts" in by_file
    assert by_file["src/index.ts"]["symbols"] == ["calc"]
    assert "symbol_removed" in by_file["src/index.ts"]["change_kinds"]

    assert "src/app.ts" in by_file
    assert by_file["src/app.ts"]["symbols"] == ["calc"]
    assert by_file["src/app.ts"]["via"] == "src/index.ts"
    assert by_file["src/app.ts"]["line"] == 3

    assert "src/app_alias.ts" in by_file
    assert by_file["src/app_alias.ts"]["symbols"] == ["calc"]
    assert by_file["src/app_alias.ts"]["via"] == "src/index.ts"
    assert by_file["src/app_alias.ts"]["line"] == 3

    assert "src/app_two_stmt.ts" in by_file
    assert by_file["src/app_two_stmt.ts"]["symbols"] == ["calc"]
    assert by_file["src/app_two_stmt.ts"]["via"] == "src/two_stmt_ns.ts"

    assert "src/app_keep.ts" not in by_file
    assert "src/app_unrelated.ts" not in by_file


def test_two_statement_and_aliased_ts_barrels(tmp_path: Path) -> None:
    """2-statement aliased, default, mixed, and const-alias TS barrels propagate 2-hop accurately."""
    repo, eidos_dir = _init_consumer_repo(tmp_path, "wc_ts_2stmt")
    write_text(
        repo / "src/a.ts",
        "export function calc(x: number): number { return x * 2; }\n"
        "export function other(x: number): number { return x + 1; }\n",
    )
    write_text(repo / "src/barrel_alias.ts", 'import { calc as c } from "./a";\nexport { c as compute };\n')
    write_text(repo / "src/barrel_def.ts", 'import { calc } from "./a";\nexport default calc;\n')
    write_text(
        repo / "src/barrel_mixed.ts",
        'import { calc } from "./a";\nexport { calc };\nexport { other } from "./a";\n',
    )
    write_text(repo / "src/barrel_const.ts", 'import { calc } from "./a";\nexport const runCalc = calc;\n')

    write_text(
        repo / "src/app_alias.ts",
        'import { compute } from "./barrel_alias";\nexport function f1() {\n  return compute(2);\n}\n',
    )
    write_text(
        repo / "src/app_def.ts",
        'import myCalc from "./barrel_def";\nexport function f2() {\n  return myCalc(2);\n}\n',
    )
    write_text(
        repo / "src/app_mixed.ts",
        'import { calc } from "./barrel_mixed";\nexport function f3() {\n  return calc(2);\n}\n',
    )
    write_text(
        repo / "src/app_const.ts",
        'import { runCalc } from "./barrel_const";\nexport function f4() {\n  return runCalc(2);\n}\n',
    )
    write_text(
        repo / "src/app_unrelated.ts",
        'import { other } from "./barrel_mixed";\n'
        "function calc(x: number) { return x; }\n"
        "export function f5() { return other(1) + calc(2); }\n",
    )
    commit_all(repo, "baseline")

    write_text(repo / "src/a.ts", "export function other(x: number): number { return x + 1; }\n")

    dr = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    by_file = {c["file"]: c for c in dr.untouched_consumers}

    for fname, via in (
        ("src/app_alias.ts", "src/barrel_alias.ts"),
        ("src/app_def.ts", "src/barrel_def.ts"),
        ("src/app_mixed.ts", "src/barrel_mixed.ts"),
        ("src/app_const.ts", "src/barrel_const.ts"),
    ):
        assert fname in by_file, f"Expected {fname} in untouched_consumers: {by_file}"
        assert by_file[fname]["symbols"] == ["calc"]
        assert by_file[fname]["via"] == via
        assert "symbol_removed" in by_file[fname]["change_kinds"]
        assert by_file[fname]["line"] == 3

    assert "src/app_unrelated.ts" not in by_file


def test_aliased_barrels_python_and_rust(tmp_path: Path) -> None:
    """Python `from .core import compute as run_calc` and Rust `pub use sub::compute_total as calc_total;` catch 2-hop consumers."""
    # 1. Python aliased barrel
    py_repo, py_eidos = _init_consumer_repo(tmp_path, "wc_py_alias", runtime="Python 3.12", source_path="pkg")
    write_text(
        py_eidos / "architecture/containers/app.md",
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\nsource_path:\n  - pkg\n  - app.py\n  - unrelated.py\n---\n# App\n",
    )
    write_text(
        py_repo / "pkg/core.py",
        "def compute(x: int) -> int:\n    return x * 2\n\ndef stay_fn() -> int:\n    return 1\n",
    )
    write_text(
        py_repo / "pkg/__init__.py",
        "from .core import compute as run_calc\nfrom .core import stay_fn\n",
    )
    write_text(py_repo / "app.py", "from pkg import run_calc\n\ndef main() -> int:\n    return run_calc(3)\n")
    write_text(
        py_repo / "unrelated.py",
        "from pkg import stay_fn\n\ndef compute(x: int) -> int:\n    return x\n\ndef main() -> int:\n    return stay_fn() + compute(1)\n",
    )
    commit_all(py_repo, "baseline")

    write_text(py_repo / "pkg/core.py", "def stay_fn() -> int:\n    return 1\n")
    py_dr = detect_drift(repo_root=py_repo, eidos_dir=py_eidos, uncommitted=True)
    py_by_file = {c["file"]: c for c in py_dr.untouched_consumers}
    assert "app.py" in py_by_file
    assert py_by_file["app.py"]["symbols"] == ["compute"]
    assert py_by_file["app.py"]["via"] == "pkg/__init__.py"
    assert "symbol_removed" in py_by_file["app.py"]["change_kinds"]
    assert "unrelated.py" not in py_by_file

    # 2. Rust aliased barrel (direct & scoped use list)
    rs_repo, rs_eidos = _init_consumer_repo(tmp_path, "wc_rs_alias", runtime="Rust 1.80", source_path="src")
    write_text(rs_repo / "Cargo.toml", '[package]\nname = "calc"\nversion = "0.1.0"\nedition = "2021"\n')
    write_text(
        rs_repo / "src/sub.rs",
        "pub fn compute_total(x: i32) -> i32 { x * 2 }\n"
        "pub fn alpha(x: i32) -> i32 { x + 1 }\n"
        "pub fn stay() -> i32 { 0 }\n",
    )
    write_text(
        rs_repo / "src/lib.rs",
        "mod sub;\n"
        "pub mod consumer;\n"
        "pub mod beta_consumer;\n"
        "pub mod unrelated;\n"
        "pub use sub::compute_total as calc_total;\n"
        "pub use sub::{alpha as beta, stay};\n",
    )
    write_text(rs_repo / "src/consumer.rs", "use crate::calc_total;\npub fn go() -> i32 { calc_total(3) }\n")
    write_text(rs_repo / "src/beta_consumer.rs", "use crate::beta;\npub fn go_beta() -> i32 { beta(4) }\n")
    write_text(
        rs_repo / "src/unrelated.rs",
        "use crate::stay;\nfn compute_total(x: i32) -> i32 { x }\npub fn go_u() -> i32 { stay() + compute_total(1) }\n",
    )
    commit_all(rs_repo, "baseline")

    write_text(rs_repo / "src/sub.rs", "pub fn stay() -> i32 { 0 }\n")
    rs_dr = detect_drift(repo_root=rs_repo, eidos_dir=rs_eidos, uncommitted=True)
    rs_by_file = {c["file"]: c for c in rs_dr.untouched_consumers}
    assert "src/consumer.rs" in rs_by_file
    assert rs_by_file["src/consumer.rs"]["symbols"] == ["compute_total"]
    assert rs_by_file["src/consumer.rs"]["via"] == "src/lib.rs"
    assert "src/beta_consumer.rs" in rs_by_file
    assert rs_by_file["src/beta_consumer.rs"]["symbols"] == ["alpha"]
    assert rs_by_file["src/beta_consumer.rs"]["via"] == "src/lib.rs"
    assert "src/unrelated.rs" not in rs_by_file

    # Unit checks for _extract_py_rs_reexport_aliases edge cases
    py_aliases, py_unaliased = consumers._extract_py_rs_reexport_aliases(
        "import pkg.mod as mod_alias\nfrom .a import foo as f, bar\nalias_bar = bar\n",
        ".py",
    )
    assert py_aliases == {"mod": {"mod_alias"}, "foo": {"f"}, "bar": {"alias_bar"}}
    assert "bar" in py_unaliased
    rs_aliases, rs_unaliased = consumers._extract_py_rs_reexport_aliases(
        "pub use crate::sub::{self as sub_mod, item as item_alias, plain};\npub(self) use crate::priv::hidden as h;\n",
        ".rs",
    )
    assert rs_aliases == {"sub": {"sub_mod"}, "item": {"item_alias"}}
    assert "plain" in rs_unaliased


# =============================================================================
# 4. Same-Package / Same-Namespace Consumers (Go, Java, C#) & TS Namespace/Default
# =============================================================================


def test_same_package_same_namespace_consumers_go_java_csharp(tmp_path: Path) -> None:
    """Go same-dir package, Java same-package, and C# same-namespace siblings are flagged iff they use the changed symbol."""
    # 1. Go
    go_repo, go_eidos = _init_consumer_repo(tmp_path, "wc_go_same_pkg", runtime="Go 1.22", source_path="src")
    write_text(go_repo / "go.mod", "module example.com/demo\n\ngo 1.22\n")
    write_text(
        go_repo / "src/pkg/helper.go",
        "package pkg\n\nfunc ComputeTotal(x int) int {\n\treturn x * 2\n}\n\nfunc KeepVal() int {\n\treturn 1\n}\n",
    )
    write_text(
        go_repo / "src/pkg/caller.go",
        "package pkg\n\nfunc RunCaller() int {\n\treturn ComputeTotal(3)\n}\n",
    )
    write_text(
        go_repo / "src/pkg/unrelated.go",
        "package pkg\n\n// ComputeTotal mentioned only in comment\nfunc RunOther() int {\n\treturn KeepVal()\n}\n",
    )
    commit_all(go_repo, "baseline")

    write_text(go_repo / "src/pkg/helper.go", "package pkg\n\nfunc KeepVal() int {\n\treturn 1\n}\n")
    go_dr = detect_drift(repo_root=go_repo, eidos_dir=go_eidos, uncommitted=True)
    go_by_file = {c["file"]: c for c in go_dr.untouched_consumers}
    assert "src/pkg/caller.go" in go_by_file
    assert go_by_file["src/pkg/caller.go"]["symbols"] == ["ComputeTotal"]
    assert "symbol_removed" in go_by_file["src/pkg/caller.go"]["change_kinds"]
    assert go_by_file["src/pkg/caller.go"]["line"] == 4
    assert "src/pkg/unrelated.go" not in go_by_file

    # Go file deletion in same package
    (go_repo / "src/pkg/helper.go").unlink()
    go_del_dr = detect_drift(repo_root=go_repo, eidos_dir=go_eidos, uncommitted=True)
    go_del_by_file = {c["file"]: c for c in go_del_dr.untouched_consumers}
    assert "src/pkg/caller.go" in go_del_by_file
    assert "file_deleted" in go_del_by_file["src/pkg/caller.go"]["change_kinds"]
    assert "ComputeTotal" in go_del_by_file["src/pkg/caller.go"]["symbols"]

    # 2. Java
    java_repo, java_eidos = _init_consumer_repo(tmp_path, "wc_java_same_pkg", runtime="Java 21", source_path="src")
    write_text(
        java_repo / "src/com/app/Calc.java",
        "package com.app;\n\npublic class Calc {\n"
        "  public static int computeTotal(int x) { return x * 2; }\n"
        "  public static int keepVal() { return 1; }\n"
        "}\n",
    )
    write_text(
        java_repo / "src/com/app/Main.java",
        "package com.app;\n\npublic class Main {\n  public int run() {\n    return Calc.computeTotal(3);\n  }\n}\n",
    )
    write_text(
        java_repo / "src/com/app/Other.java",
        "package com.app;\n\npublic class Other {\n"
        "  // computeTotal in comment only\n"
        "  public int run() { return Calc.keepVal(); }\n"
        "}\n",
    )
    commit_all(java_repo, "baseline")

    write_text(
        java_repo / "src/com/app/Calc.java",
        "package com.app;\n\npublic class Calc {\n  public static int keepVal() { return 1; }\n}\n",
    )
    java_dr = detect_drift(repo_root=java_repo, eidos_dir=java_eidos, uncommitted=True)
    java_by_file = {c["file"]: c for c in java_dr.untouched_consumers}
    assert "src/com/app/Main.java" in java_by_file
    assert java_by_file["src/com/app/Main.java"]["symbols"] == ["Calc.computeTotal"]
    assert "symbol_removed" in java_by_file["src/com/app/Main.java"]["change_kinds"]
    assert "src/com/app/Other.java" not in java_by_file

    # 3. C#
    cs_repo, cs_eidos = _init_consumer_repo(tmp_path, "wc_cs_same_ns", runtime=".NET 8", source_path="src")
    write_text(
        cs_repo / "src/Core/Calc.cs",
        "namespace App.Core;\n\npublic static class Calc {\n"
        "  public static int ComputeTotal(int x) => x * 2;\n"
        "  public static int KeepVal() => 1;\n"
        "}\n",
    )
    write_text(
        cs_repo / "src/Core/Main.cs",
        "namespace App.Core;\n\npublic class Main {\n  public int Run() {\n    return Calc.ComputeTotal(3);\n  }\n}\n",
    )
    write_text(
        cs_repo / "src/Core/Other.cs",
        "namespace App.Core;\n\npublic class Other {\n"
        "  // ComputeTotal in comment only\n"
        "  public int Run() => Calc.KeepVal();\n"
        "}\n",
    )
    commit_all(cs_repo, "baseline")

    write_text(
        cs_repo / "src/Core/Calc.cs",
        "namespace App.Core;\n\npublic static class Calc {\n  public static int KeepVal() => 1;\n}\n",
    )
    cs_dr = detect_drift(repo_root=cs_repo, eidos_dir=cs_eidos, uncommitted=True)
    cs_by_file = {c["file"]: c for c in cs_dr.untouched_consumers}
    assert "src/Core/Main.cs" in cs_by_file
    assert cs_by_file["src/Core/Main.cs"]["symbols"] == ["Calc.ComputeTotal"]
    assert "symbol_removed" in cs_by_file["src/Core/Main.cs"]["change_kinds"]
    assert "src/Core/Other.cs" not in cs_by_file


def test_ts_namespace_and_default_consumers_helpers() -> None:
    """Verify consumers-side TS namespace alias/removal/body matching and 2-stmt default/namespace parsing."""
    parsed = consumers._parse_js_ts_file_imports(
        'import { calc as c } from "./a";\n'
        "export { c as compute };\n"
        'import * as rawNs from "./b";\n'
        "export { rawNs as utils };\n"
        'export * as directNs from "./c";\n'
        'import defFn from "./d";\n'
        "export default (defFn);\n",
        ".ts",
    )
    assert parsed is not None
    assert parsed["./a"].reexported == {"calc": {"compute"}}
    assert parsed["./b"].namespace_exports == {"utils"}
    assert parsed["./c"].namespace_exports == {"directNs"}
    assert parsed["./d"].reexported == {"default": {"default"}}

    # Aliased namespace parent member removal maps AuthKit.verifyToken -> Auth.verifyToken
    old_ns = (
        "namespace AuthKit {\n"
        "  export function verifyToken(t: string): boolean { return t.length > 0; }\n"
        "  export function keepMe(): number { return 1; }\n"
        "}\n"
        "export { AuthKit as Auth };\n"
    )
    new_ns = "namespace AuthKit {\n  export function keepMe(): number { return 1; }\n}\nexport { AuthKit as Auth };\n"
    smap = _SymbolMapCache({"src/mod.ts": (old_ns, new_ns)})
    fake_diff = PublicSymbolDiff(removed=[("function", "AuthKit", "verifyToken")])
    summary = consumers._extract_file_change_summary("src/mod.ts", old_ns, new_ns, smap=smap, symbol_diff=fake_diff)
    assert "Auth.verifyToken" in summary.symbol_kinds
    assert "symbol_removed" in summary.symbol_kinds["Auth.verifyToken"]

    # Anonymous default signature change & removal summary
    old_def = "export default function(x: number): number { return x; }\n"
    new_def = "export default function(x: number, y: string): string { return y; }\n"
    smap_def = _SymbolMapCache({"src/anon.ts": (old_def, new_def)})
    fake_def_diff = PublicSymbolDiff(changed=[("default", "", "default")])
    def_sum = consumers._extract_file_change_summary(
        "src/anon.ts", old_def, new_def, smap=smap_def, symbol_diff=fake_def_diff
    )
    assert def_sum.symbol_kinds.get("default") == {"signature_changed"}


def test_ts_export_namespace_and_anon_default_e2e(tmp_path: Path) -> None:
    """E2E: TS `export namespace AuthKit` rename/member removal and anonymous `export default` edits/removals flag consumers accurately."""
    repo, eidos_dir = _init_consumer_repo(tmp_path, "wc_ts_ns_e2e")
    write_text(
        repo / "src/mod.ts",
        "export namespace AuthKit {\n"
        "  export function verifyToken(t: string): boolean { return t.length > 0; }\n"
        "  export function keepMe(): number { return 1; }\n"
        "}\n"
        "export function otherFn(): number { return 0; }\n",
    )
    write_text(
        repo / "src/anon.ts",
        "export default function(x: number): number { return x; }\nexport function keep(): number { return 1; }\n",
    )
    write_text(
        repo / "src/app.ts",
        'import { AuthKit } from "./mod";\nexport function check(t: string) {\n  return AuthKit.verifyToken(t);\n}\n',
    )
    write_text(
        repo / "src/keep_ns.ts",
        'import { AuthKit } from "./mod";\nexport function runKeep() {\n  return AuthKit.keepMe();\n}\n',
    )
    write_text(
        repo / "src/unrelated.ts",
        'import { otherFn } from "./mod";\n'
        "function verifyToken(t: string) { return t.length > 0; }\n"
        'export function runOther() { return otherFn() + (verifyToken("x") ? 1 : 0); }\n',
    )
    write_text(
        repo / "src/anon_app.ts",
        'import myAnon from "./anon";\nexport function runAnon() {\n  return myAnon(1);\n}\n',
    )
    write_text(
        repo / "src/anon_unrel.ts",
        'import { keep } from "./anon";\nexport function runAnonKeep(x: number) {\n'
        "  switch (x) { default: return keep(); }\n}\n",
    )
    commit_all(repo, "baseline")

    # 1. Remove verifyToken member from AuthKit + change anonymous default signature
    write_text(
        repo / "src/mod.ts",
        "export namespace AuthKit {\n"
        "  export function keepMe(): number { return 1; }\n"
        "}\n"
        "export function otherFn(): number { return 0; }\n",
    )
    write_text(
        repo / "src/anon.ts",
        "export default function(x: number, y: string): string { return y; }\n"
        "export function keep(): number { return 1; }\n",
    )
    dr1 = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    by1 = {c["file"]: c for c in dr1.untouched_consumers}
    assert "src/app.ts" in by1
    assert by1["src/app.ts"]["symbols"] == ["AuthKit.verifyToken"]
    assert "symbol_removed" in by1["src/app.ts"]["change_kinds"]
    assert by1["src/app.ts"]["line"] == 3
    assert "src/keep_ns.ts" not in by1
    assert "src/unrelated.ts" not in by1
    assert "src/anon_app.ts" in by1
    assert by1["src/anon_app.ts"]["symbols"] == ["default"]
    assert "signature_changed" in by1["src/anon_app.ts"]["change_kinds"]
    assert by1["src/anon_app.ts"]["line"] == 3
    assert "src/anon_unrel.ts" not in by1

    # 2. Rename AuthKit -> AuthV2 + remove anonymous default
    write_text(
        repo / "src/mod.ts",
        "export namespace AuthV2 {\n"
        "  export function verifyToken(t: string): boolean { return t.length > 0; }\n"
        "  export function keepMe(): number { return 1; }\n"
        "}\n"
        "export function otherFn(): number { return 0; }\n",
    )
    write_text(repo / "src/anon.ts", "export function keep(): number { return 1; }\n")
    dr2 = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    by2 = {c["file"]: c for c in dr2.untouched_consumers}
    assert "src/app.ts" in by2
    assert "AuthKit" in by2["src/app.ts"]["symbols"]
    assert "symbol_removed" in by2["src/app.ts"]["change_kinds"]
    assert "src/keep_ns.ts" in by2
    assert "AuthKit" in by2["src/keep_ns.ts"]["symbols"]
    assert "src/unrelated.ts" not in by2
    assert "src/anon_app.ts" in by2
    assert by2["src/anon_app.ts"]["symbols"] == ["default"]
    assert "symbol_removed" in by2["src/anon_app.ts"]["change_kinds"]
    assert "src/anon_unrel.ts" not in by2


# =============================================================================
# 5. Polyglot ## Public Surface Extractor Parity (TS, Java, Python, Go) & Edges
# =============================================================================


def test_public_surface_typescript_declare_const_enum_and_readonly(tmp_path: Path) -> None:
    """TS: catch phantom `export declare function`, accept `export const enum` members and `readonly` class/ctor/interface fields."""
    assert int(PUBLIC_SURFACE_EXTRACTOR_VERSION) >= 13
    repo, eidos_dir = _init_consumer_repo(tmp_path, "c18_ts")
    write_text(
        repo / "src/store.ts",
        "export declare function realDeclareFn(x: number): void;\n"
        "export const enum Color { Red = 1, Blue }\n"
        "const enum InternalColor { Hidden = 1 }\n"
        "export interface StoreConfig {\n"
        "  readonly host: string;\n"
        "  port?: number;\n"
        "}\n"
        "export class Store {\n"
        "  readonly count: number = 0;\n"
        "  private secretField = 1;\n"
        "  protected protField = 2;\n"
        "  #hashField = 3;\n"
        "  constructor(public readonly id: string, private hiddenParam: number) {}\n"
        "}\n",
    )

    valid_spec = write_text(
        eidos_dir / "architecture/containers/cnt-valid.md",
        "---\ntype: tech/container\nid: CNT-TS-VALID\ntitle: TS Valid\nstatus: active\n"
        "container_type: library\nruntime: TypeScript 5\nsource_path: src/store.ts\n---\n"
        "# TS Valid\n\n## Public Surface\n\n"
        "- `export declare function realDeclareFn(x: number): void` — ambient decl\n"
        "- `Color.Red` — const enum assignment\n"
        "- `Color.Blue` — const enum member\n"
        "- `Store.count` — readonly class field\n"
        "- `Store.id` — public readonly constructor property\n"
        "- `StoreConfig.host` — readonly interface property\n",
    )
    assert _validate_surface(repo, eidos_dir, valid_spec).broken_references == []

    drift_spec = write_text(
        eidos_dir / "architecture/containers/cnt-drift.md",
        "---\ntype: tech/container\nid: CNT-TS-DRIFT\ntitle: TS Drift\nstatus: active\n"
        "container_type: library\nruntime: TypeScript 5\nsource_path: src/store.ts\n---\n"
        "# TS Drift\n\n## Public Surface\n\n"
        "- `export declare function phantomFn(x: number): void` — nonexistent ambient fn\n"
        "- `Color.Ghost` — missing enum member\n"
        "- `InternalColor.Hidden` — non-exported enum on container\n"
        "- `Store.secretField` — private field\n"
        "- `Store.protField` — protected field\n"
        "- `Store.hiddenParam` — private ctor param\n"
        "Prose calls `export declare function prosePhantom(a: string): void`.\n",
    )
    broken = "\n".join(_validate_surface(repo, eidos_dir, drift_spec).broken_references)
    for missing in (
        "phantomFn",
        "prosePhantom",
        "Color.Ghost",
        "InternalColor.Hidden",
        "Store.secretField",
        "Store.protField",
        "Store.hiddenParam",
    ):
        assert missing in broken, f"Expected '{missing}' in broken_references, got:\n{broken}"

    # Non-exported enum is allowed on CMP-* component specs
    cmp_spec = write_text(
        eidos_dir / "architecture/components/cmp-internal.md",
        "---\ntype: tech/component\nid: CMP-TS-INT\ntitle: TS Internal\nstatus: active\n"
        "container: CNT-APP\nsource_path: src/store.ts\n---\n"
        "# TS Internal\n\n## Public Surface\n\n- `InternalColor.Hidden` — internal enum\n",
    )
    assert _validate_surface(repo, eidos_dir, cmp_spec).broken_references == []


def test_public_surface_java_generics_enums_and_static_final(tmp_path: Path) -> None:
    """Java: catch phantom generic methods (`public <T> T ...` and `<T> T ...`), accept enum constants, static final fields, and records."""
    repo, eidos_dir = _init_consumer_repo(tmp_path, "c18_java", runtime="Java 21", source_path="src")
    write_text(
        repo / "src/OrderService.java",
        "public class OrderService {\n"
        "  public static final int MAX_ITEMS = 10;\n"
        "  private static final int SECRET_LIMIT = 99;\n"
        "  public <T> T parse(Object raw) { return null; }\n"
        "}\n"
        "public enum OrderStatus {\n"
        "  OPEN, CLOSED;\n"
        "  public static final int DEFAULT_CODE = 1;\n"
        "}\n"
        "public interface Limits {\n"
        "  int MAX_RETRIES = 3;\n"
        "}\n"
        "public record Money(long amount, String currency) {}\n",
    )

    valid_spec = write_text(
        eidos_dir / "architecture/containers/cnt-java-ok.md",
        "---\ntype: tech/container\nid: CNT-JAVA-OK\ntitle: Java Valid\nstatus: active\n"
        "container_type: library\nruntime: Java 21\nsource_path: src/OrderService.java\n---\n"
        "# Java Valid\n\n## Public Surface\n\n"
        "- `public <T> T parse(Object raw)` — real generic method\n"
        "- `OrderStatus.OPEN` — enum constant\n"
        "- `OrderStatus.DEFAULT_CODE` — enum static final field\n"
        "- `OrderService.MAX_ITEMS` — public static final constant\n"
        "- `Limits.MAX_RETRIES` — interface constant\n"
        "- `Money.amount` — record component\n"
        'Ignored placeholders: `<div>`, `<path>`, `<a href="x">foo()</a>`.\n',
    )
    assert _validate_surface(repo, eidos_dir, valid_spec).broken_references == []

    drift_spec = write_text(
        eidos_dir / "architecture/containers/cnt-java-drift.md",
        "---\ntype: tech/container\nid: CNT-JAVA-DRIFT\ntitle: Java Drift\nstatus: active\n"
        "container_type: library\nruntime: Java 21\nsource_path: src/OrderService.java\n---\n"
        "# Java Drift\n\n## Public Surface\n\n"
        "- `public <T> T nonexistentGeneric(Object raw)` — phantom generic\n"
        "- `<K, V extends Comparable<V>> Map<K, V> nonexistentBareGeneric(K k)` — bare phantom generic\n"
        "- `OrderStatus.GHOST` — missing enum constant\n"
        "- `OrderService.SECRET_LIMIT` — private constant\n",
    )
    broken = "\n".join(_validate_surface(repo, eidos_dir, drift_spec).broken_references)
    for missing in ("nonexistentGeneric", "nonexistentBareGeneric", "OrderStatus.GHOST", "OrderService.SECRET_LIMIT"):
        assert missing in broken, f"Expected '{missing}' in broken_references, got:\n{broken}"


def test_public_surface_python_nested_classes_and_tuple_unpacking(tmp_path: Path) -> None:
    """Python: recognize nested `Outer.Inner` classes/members and tuple/list/starred module constants."""
    repo, eidos_dir = _init_consumer_repo(tmp_path, "c18_py", runtime="Python 3.12", source_path="src")
    write_text(
        repo / "src/mod.py",
        "A, B = 1, 2\n"
        "(C, (D, E)) = (3, (4, 5))\n"
        "[F, G] = [6, 7]\n"
        "H, *REST = [8, 9, 10]\n"
        "_PRIV, PUB = 0, 1\n\n"
        "class BaseMixin:\n"
        "    def inherited_ok(self) -> bool:\n"
        "        return True\n\n"
        "class Outer:\n"
        "    X, Y = 10, 20\n"
        "    class Inner(BaseMixin):\n"
        "        VALUE = 42\n"
        "        class Deep:\n"
        "            FLAG = True\n"
        "        def __init__(self) -> None:\n"
        "            self.left, self.right = 1, 2\n"
        "        def run(self) -> int:\n"
        "            return self.VALUE\n"
        "    class _PrivateInner:\n"
        "        pass\n\n"
        "class OuterB:\n"
        "    class Inner:\n"
        "        def only_in_b(self) -> int:\n"
        "            return 9\n",
    )

    valid_spec = write_text(
        eidos_dir / "architecture/containers/cnt-py-ok.md",
        "---\ntype: tech/container\nid: CNT-PY-OK\ntitle: Py Valid\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\nsource_path: src/mod.py\n---\n"
        "# Py Valid\n\n## Public Surface\n\n"
        "- `A`, `B`, `C`, `D`, `E`, `F`, `G`, `H`, `REST`, `PUB` — unpacked constants\n"
        "- `Outer.X`, `Outer.Y` — class unpacked constants\n"
        "- `Outer.Inner` — nested class\n"
        "- `Outer.Inner.VALUE` — nested class attribute\n"
        "- `Outer.Inner.run()` — nested class method\n"
        "- `Outer.Inner.left`, `Outer.Inner.right` — unpacked self attributes\n"
        "- `Outer.Inner.inherited_ok()` — inherited method on nested class\n"
        "- `Outer.Inner.Deep` — 3-level nested class\n"
        "- `Outer.Inner.Deep.FLAG` — 3-level nested attribute\n",
    )
    assert _validate_surface(repo, eidos_dir, valid_spec).broken_references == []

    drift_spec = write_text(
        eidos_dir / "architecture/containers/cnt-py-drift.md",
        "---\ntype: tech/container\nid: CNT-PY-DRIFT\ntitle: Py Drift\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\nsource_path: src/mod.py\n---\n"
        "# Py Drift\n\n## Public Surface\n\n"
        "- `_PRIV` — private unpacked const\n"
        "- `Outer._PrivateInner` — private nested class\n"
        "- `Outer.Ghost` — missing nested class\n"
        "- `Outer.Inner.only_in_b()` — member from different OuterB.Inner\n",
    )
    broken = "\n".join(_validate_surface(repo, eidos_dir, drift_spec).broken_references)
    for missing in ("_PRIV", "Outer._PrivateInner", "Outer.Ghost", "Outer.Inner.only_in_b"):
        assert missing in broken, f"Expected '{missing}' in broken_references, got:\n{broken}"


def test_public_surface_go_struct_fields_and_embedded_promoted_methods(tmp_path: Path) -> None:
    """Go: recognize exported struct fields and embedded promoted methods/fields without comment/string spoofing."""
    # Pure AST base extraction + spoofing check
    assert (
        extract_polyglot_base_classes('// type Fake struct { Ghost }\nconst s = "type Str struct { Base }"\n', ".go")
        == {}
    )
    go_bases = extract_polyglot_base_classes(
        "package srv\n"
        "type Reader interface { Read(p []byte) (int, error) }\n"
        "type ReadCloser interface { Reader; Close() error }\n"
        "type Gen[T any] struct { Val T }\n"
        "type Server struct { *Base; Closer; *pkg.Embedded; Gen[int]; Addr string; port int }\n",
        ".go",
    )
    assert go_bases["ReadCloser"] == {"Reader"}
    assert go_bases["Server"] == {"Base", "Closer", "Embedded", "Gen"}

    repo, eidos_dir = _init_consumer_repo(tmp_path, "c18_go", runtime="Go 1.22", source_path="src")
    write_text(
        repo / "src/server.go",
        "package srv\n\n"
        "type Reader interface {\n\tRead(p []byte) (int, error)\n}\n"
        "type ReadCloser interface {\n\tReader\n\tClose() error\n}\n"
        "type Base struct {\n\tID string\n}\n"
        "func (b *Base) Close() error { return nil }\n"
        "type Server struct {\n"
        "\t*Base\n"
        "\tAddr string\n"
        "\tHost, Path string\n"
        "\tport int\n"
        "}\n"
        "type EdgeServer struct {\n"
        "\t*Server\n"
        "}\n",
    )

    valid_spec = write_text(
        eidos_dir / "architecture/containers/cnt-go-ok.md",
        "---\ntype: tech/container\nid: CNT-GO-OK\ntitle: Go Valid\nstatus: active\n"
        "container_type: library\nruntime: Go 1.22\nsource_path: src/server.go\n---\n"
        "# Go Valid\n\n## Public Surface\n\n"
        "- `Server.Addr` — exported struct field\n"
        "- `Server.Host` — multi-name exported field\n"
        "- `Server.Path` — multi-name exported field\n"
        "- `Server.Base` — exported embedded field\n"
        "- `Server.Close()` — promoted method from embedded `*Base`\n"
        "- `Server.ID` — promoted field from embedded `*Base`\n"
        "- `EdgeServer.Close()` — 2-level promoted method\n"
        "- `ReadCloser.Read()` — embedded interface promoted method\n",
    )
    assert _validate_surface(repo, eidos_dir, valid_spec).broken_references == []

    drift_spec = write_text(
        eidos_dir / "architecture/containers/cnt-go-drift.md",
        "---\ntype: tech/container\nid: CNT-GO-DRIFT\ntitle: Go Drift\nstatus: active\n"
        "container_type: library\nruntime: Go 1.22\nsource_path: src/server.go\n---\n"
        "# Go Drift\n\n## Public Surface\n\n"
        "- `Server.port` — unexported lowercase field\n"
        "- `Server.Ghost` — nonexistent field\n",
    )
    broken = "\n".join(_validate_surface(repo, eidos_dir, drift_spec).broken_references)
    assert "Server.port" in broken
    assert "Server.Ghost" in broken


def test_consumers_and_public_surface_additional_edge_cases(tmp_path: Path) -> None:
    """Cover Rust crate/self/super wildcards, Python conditional/absolute/wildcard+alias barrels, Go pkg isolation, and TS/Java/Python surface edge cases."""
    # 1. _strip_leading_angle_type_params boundary cases
    assert _strip_leading_angle_type_params("plain") == ""
    assert _strip_leading_angle_type_params("<T unclosed") == ""
    assert _strip_leading_angle_type_params('<div class="x">f()</div>') == ""
    assert _strip_leading_angle_type_params("<T> T run(Object raw)") == "T run(Object raw)"

    # 2. TS/Java/Python surface edge cases (ambient const enum with string key, function-local class, Java private nested class, Python __all__ filtering)
    repo, eidos_dir = _init_consumer_repo(tmp_path, "edge_surface")
    write_text(
        repo / "src/extra.ts",
        'export declare const enum Flags { "Read" = 1, Write = 2 }\n'
        "export class Box {\n"
        "  constructor(plainParam: string, public readonly tag: string) {}\n"
        "}\n"
        "export function helper(): void {\n"
        "  enum LocalEnum { Skip = 1 }\n"
        "  class LocalCls { readonly x = 1; }\n"
        "  interface LocalIface { y: number; }\n"
        "}\n",
    )
    ts_spec = write_text(
        eidos_dir / "architecture/containers/cnt-extra-ts.md",
        "---\ntype: tech/container\nid: CNT-EXTRA-TS\ntitle: Extra TS\nstatus: active\n"
        "container_type: library\nruntime: TypeScript 5\nsource_path: src/extra.ts\n---\n"
        "# Extra TS\n\n## Public Surface\n\n"
        "- `Flags.Read` — string enum member\n"
        "- `Flags.Write` — enum member\n"
        "- `Box.tag` — public readonly ctor property\n"
        "- `Box.plainParam` — non-property ctor param (must fail)\n"
        "- `LocalCls.x` — function-local class (must fail)\n",
    )
    ts_broken = "\n".join(_validate_surface(repo, eidos_dir, ts_spec).broken_references)
    assert "Flags.Read" not in ts_broken
    assert "Box.tag" not in ts_broken
    assert "Box.plainParam" in ts_broken
    assert "LocalCls.x" in ts_broken

    write_text(
        repo / "src/Nested.java",
        "public class OuterJava {\n"
        "  private static class HiddenNested {\n"
        "    public static final int SECRET = 1;\n"
        "  }\n"
        "  public void run() {\n"
        "    class LocalJava { public int v = 1; }\n"
        "  }\n"
        "}\n",
    )
    java_spec = write_text(
        eidos_dir / "architecture/containers/cnt-extra-java.md",
        "---\ntype: tech/container\nid: CNT-EXTRA-JAVA\ntitle: Extra Java\nstatus: active\n"
        "container_type: library\nruntime: Java 21\nsource_path: src/Nested.java\n---\n"
        "# Extra Java\n\n## Public Surface\n\n"
        "- `HiddenNested.SECRET` — inside private enclosing class\n"
        "- `LocalJava.v` — method-local class\n",
    )
    j_broken = "\n".join(_validate_surface(repo, eidos_dir, java_spec).broken_references)
    assert "HiddenNested.SECRET" in j_broken
    assert "LocalJava.v" in j_broken

    write_text(
        repo / "src/all_nested.py",
        '__all__ = ["Allowed"]\n'
        "class Allowed:\n"
        "    def __init__(self) -> None:\n"
        "        self.head, *self.tail = [1, 2, 3]\n"
        "class Excluded:\n"
        "    class Inner:\n"
        "        VAL = 1\n",
    )
    py_spec = write_text(
        eidos_dir / "architecture/containers/cnt-extra-py.md",
        "---\ntype: tech/container\nid: CNT-EXTRA-PY\ntitle: Extra Py\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\nsource_path: src/all_nested.py\n---\n"
        "# Extra Py\n\n## Public Surface\n\n"
        "- `Allowed.head`, `Allowed.tail` — starred self unpack\n"
        "- `Excluded.Inner` — hidden by __all__\n",
    )
    py_broken = "\n".join(_validate_surface(repo, eidos_dir, py_spec).broken_references)
    assert "Allowed.head" not in py_broken
    assert "Allowed.tail" not in py_broken
    assert "Excluded.Inner" in py_broken

    # 3. Direct JS/TS 2-stmt namespace default & const alias parsing + Python conditional/Rust self+unaliased aliases
    parsed = consumers._parse_js_ts_file_imports(
        'import * as nsA from "./a";\nexport default nsA;\nimport * as nsB from "./b";\nexport const aliasB = nsB;\n',
        ".ts",
    )
    assert parsed is not None
    assert parsed["./a"].namespace_exports == {"default"}
    assert parsed["./b"].namespace_exports == {"aliasB"}

    py_al, py_un = consumers._extract_py_rs_reexport_aliases(
        "if True:\n    from .core import alpha as a_alias\n"
        "try:\n    from .extra import beta as b_alias, gamma\nexcept ImportError:\n    pass\n",
        ".py",
    )
    assert py_al == {"alpha": {"a_alias"}, "beta": {"b_alias"}}
    assert "gamma" in py_un

    rs_al, rs_un = consumers._extract_py_rs_reexport_aliases(
        "pub use crate::sub::{self, item as item, other as other_alias};\npub use crate::sub::direct;\n",
        ".rs",
    )
    assert rs_al == {"other": {"other_alias"}}
    assert {"sub", "item", "direct"} <= rs_un

    # 4. Python absolute wildcard + deleted target + Rust crate::/self::/super:: wildcard expansion & Go diff-pkg isolation
    wc_repo, _wc_eidos = _init_consumer_repo(tmp_path, "wc_extra_expand", runtime="Python 3.12", source_path="pkg")
    write_text(wc_repo / "pkg/abs_core.py", "def abs_fn() -> int:\n    return 1\n")
    write_text(wc_repo / "pkg/sub_mod.py", "def sub_fn() -> int:\n    return 2\n")
    write_text(wc_repo / "pkg/mid/__init__.py", "from ..sub_mod import *\n")
    old_init = "from pkg.abs_core import *\nfrom .mid import *\n"
    new_init = "def only_stay() -> int:\n    return 0\n"
    smap_py = _SymbolMapCache(
        {"pkg/__init__.py": (old_init, new_init), "pkg/abs_core.py": ("def abs_fn() -> int:\n    return 1\n", None)}
    )
    sum_py = consumers._extract_file_change_summary(
        "pkg/__init__.py",
        old_init,
        new_init,
        smap=smap_py,
        symbol_diff=smap_py.diff("pkg/__init__.py"),
        repo_root=wc_repo,
    )
    assert "abs_fn" in sum_py.symbol_kinds and "sub_fn" in sum_py.symbol_kinds

    # Rust crate::, self::, super:: wildcard removal expansion on disk
    rs_dir = tmp_path / "wc_rs_paths"
    write_text(rs_dir / "src/lib.rs", "pub mod sub;\npub mod nested;\n")
    write_text(rs_dir / "src/sub.rs", "pub fn from_crate_fn() -> i32 { 1 }\n")
    write_text(rs_dir / "src/nested/child.rs", "pub fn from_self_fn() -> i32 { 2 }\n")
    old_nested = "pub mod child;\npub use crate::sub::*;\npub use self::child::*;\npub use super::sub::*;\n"
    new_nested = "pub mod child;\n"
    smap_rs = _SymbolMapCache({"src/nested/mod.rs": (old_nested, new_nested)})
    sum_rs = consumers._extract_file_change_summary(
        "src/nested/mod.rs",
        old_nested,
        new_nested,
        smap=smap_rs,
        symbol_diff=smap_rs.diff("src/nested/mod.rs"),
        repo_root=rs_dir,
    )
    assert "from_crate_fn" in sum_rs.symbol_kinds
    assert "from_self_fn" in sum_rs.symbol_kinds

    # Python wildcard + aliased barrel combo & unaliased+aliased combo E2E
    combo_repo, combo_eidos = _init_consumer_repo(tmp_path, "wc_py_combo", runtime="Python 3.12", source_path="pkg")
    write_text(
        combo_eidos / "architecture/containers/app.md",
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\nsource_path:\n  - pkg\n  - app_combo.py\n---\n# App\n",
    )
    write_text(combo_repo / "pkg/other.py", "def other_fn() -> int:\n    return 1\n")
    write_text(combo_repo / "pkg/core.py", "def compute(x: int) -> int:\n    return x * 2\n")
    write_text(combo_repo / "pkg/__init__.py", "from .other import *\nfrom .core import compute as run_calc\n")
    write_text(combo_repo / "app_combo.py", "from pkg import run_calc\ndef go() -> int:\n    return run_calc(2)\n")
    commit_all(combo_repo, "baseline")
    write_text(combo_repo / "pkg/core.py", "def keep_only() -> int:\n    return 0\n")
    dr_combo = detect_drift(repo_root=combo_repo, eidos_dir=combo_eidos, uncommitted=True)
    assert any(c["file"] == "app_combo.py" and c["symbols"] == ["compute"] for c in dr_combo.untouched_consumers)

    # Go different package name in same dir is NOT falsely flagged
    go_repo, go_eidos = _init_consumer_repo(tmp_path, "wc_go_diff_pkg", runtime="Go 1.22", source_path="src")
    write_text(go_repo / "go.mod", "module example.com/diffpkg\n\ngo 1.22\n")
    write_text(go_repo / "src/pkg/a.go", "package pkg\n\nfunc ComputeTotal(x int) int { return x }\n")
    write_text(go_repo / "src/pkg/tool.go", "package main\n\nfunc main() { _ = ComputeTotal(1) }\n")
    commit_all(go_repo, "baseline")
    write_text(go_repo / "src/pkg/a.go", "package pkg\n\nfunc Keep() int { return 1 }\n")
    dr_go = detect_drift(repo_root=go_repo, eidos_dir=go_eidos, uncommitted=True)
    assert not any(c["file"] == "src/pkg/tool.go" for c in dr_go.untouched_consumers)
