"""Regression tests for v0.42 functional bug hunt Track E: VCS & Drift Engine."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.vcs.consumers import _extract_file_change_summary
from eidos.vcs.diff import classify_changed_files, collect_polyglot_test_files
from eidos.vcs.drift import detect_drift
from eidos.vcs.invariants import (
    _load_or_update_test_binding_cache,
    detect_orphan_invariants,
    extract_invariants_and_verify,
)
from eidos.vcs.structural import (
    _clean_symbol_name,
    _collect_design_subgraph,
    _filter_sibling_relocated_symbols,
    _path_in,
    _SpecDiffInspector,
    _structural_addition_for,
    _SymbolMapCache,
)


def _inv(suffix: str) -> str:
    """Build synthetic invariant IDs without triggering orphan invariant scans."""
    return f"{'INV'}-{suffix}"


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return res.stdout.strip()


def _init_git_repo(root: Path) -> None:
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test User")


def _write_minimal_eidos(root: Path) -> Path:
    eidos_dir = root / "eidos"
    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "domains" / "core" / "capabilities").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "system.md").write_text(
        "---\n"
        "type: product/system\n"
        "id: SYS-APP\n"
        "title: Sample App\n"
        "status: active\n"
        "version: 1.0.0\n"
        "archetypes: [service]\n"
        "---\n"
        "# Sample App\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "system-architecture.md").write_text(
        "---\n"
        "type: tech/architecture\n"
        "id: ARCH-APP\n"
        "title: Sample Architecture\n"
        "status: active\n"
        "c4_context:\n"
        "  actors: []\n"
        "  external_systems: []\n"
        "---\n"
        "# Architecture\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "core" / "domain.md").write_text(
        "---\n"
        "type: product/domain\n"
        "id: DOM-CORE\n"
        "title: Core Domain\n"
        "status: active\n"
        "classification: core\n"
        "---\n"
        "# Core Domain\n",
        encoding="utf-8",
    )
    return eidos_dir


# ---------------------------------------------------------------------------
# Bug 1: Overloaded generic symbol names in TypeScript, C#, and Swift
# ---------------------------------------------------------------------------


def test_bug_1_overloaded_generic_symbol_names_ts_cs_swift(tmp_path: Path) -> None:
    """Bug 1: _clean_symbol_name, _filter_sibling_relocated_symbols, and consumers clean generic overload suffixes."""
    # 1. Direct _clean_symbol_name checks across TS, C#, Swift, and C++/Rust qualified names
    assert _clean_symbol_name(None, ("function", "", "decode<T>(raw: Uint8Array)")) == "decode"
    assert _clean_symbol_name(None, ("method", "Codec", "Decode<T>(byte[] raw)")) == "Codec.Decode"
    assert _clean_symbol_name(None, ("method", "Codec", "Decode<T>(string raw)")) == "Codec.Decode"
    assert _clean_symbol_name(None, ("method", "Codec", "parse<T>(_ d: Data)")) == "Codec.parse"
    assert _clean_symbol_name(None, ("method", "Codec", "parse<T: Decodable>(_ d: Data)")) == "Codec.parse"
    assert _clean_symbol_name(None, ("method", "Codec", "Decode<T, U>(T a, U b)#2")) == "Codec.Decode"
    assert _clean_symbol_name(None, ("method", "Codec", "Decode")) == "Codec.Decode"
    assert _clean_symbol_name(None, ("class", "", "std::vector<int>")) == "std::vector"
    assert _clean_symbol_name(None, ("method", "ns::Codec", "decode<T>(int x)")) == "ns::Codec.decode"
    assert _clean_symbol_name(None, ("function", "", "foo[int]")) == "foo"
    assert _clean_symbol_name(None, ("function", "", "foo:bar")) == "foo"
    assert _clean_symbol_name(None, ("function", "", "`default`<T>(x: T)")) == "`default`"
    assert _clean_symbol_name(None, ("method", "Codec", "`default`(x: Int)")) == "Codec.`default`"
    assert _clean_symbol_name(None, ("function", "", "`in`#2")) == "`in`"

    # 2. Removing ONE generic overload while another overload stays must NOT trigger false removal
    ts_old = (
        "export function decode<T>(raw: Uint8Array): T;\n"
        "export function decode<T>(raw: string): T;\n"
        "export function decode<T>(raw: any): T { return raw; }\n"
    )
    ts_new = "export function decode<T>(raw: string): T { return raw as any; }\n"
    ts_smap = _SymbolMapCache({"src/codec.ts": (ts_old, ts_new)})
    ts_diff = ts_smap.diff("src/codec.ts")
    assert _structural_addition_for("src/codec.ts", ts_smap, symbol_diff=ts_diff) is None

    cs_old = (
        "public class Codec {\n"
        "    public T Decode<T>(byte[] raw) => default;\n"
        "    public T Decode<T>(string raw) => default;\n"
        "}\n"
    )
    cs_new = "public class Codec {\n    public T Decode<T>(string raw) => default;\n}\n"
    cs_smap = _SymbolMapCache({"src/Codec.cs": (cs_old, cs_new)})
    cs_diff = cs_smap.diff("src/Codec.cs")
    assert _structural_addition_for("src/Codec.cs", cs_smap, symbol_diff=cs_diff) is None

    # 3. Removing ALL generic overloads in Swift must surface clean 'Codec.parse' (not mangled '<T>(_ d')
    sw_old = (
        "public struct Codec {\n"
        "    public func parse<T>(_ d: Data) -> T { fatalError() }\n"
        "    public func parse<T>(_ s: String) -> T { fatalError() }\n"
        "}\n"
    )
    sw_new = "public struct Codec {}\n"
    sw_smap = _SymbolMapCache({"src/Codec.swift": (sw_old, sw_new)})
    sw_diff = sw_smap.diff("src/Codec.swift")
    sw_add = _structural_addition_for("src/Codec.swift", sw_smap, symbol_diff=sw_diff)
    assert sw_add is not None
    assert sw_add.removed_symbol_names == ["Codec.parse"]

    spec_text = (
        "---\ntype: tech/component\nid: CMP-CODEC\ntitle: Codec\nstatus: active\n---\n# Codec\nUses `Codec.parse`.\n"
    )
    inspector = _SpecDiffInspector(
        tmp_path,
        None,
        "HEAD",
        True,
        versions_fn=lambda _s: (spec_text, spec_text),
    )
    assert inspector.has_stale_removed_symbols("eidos/architecture/components/cmp-codec.md", ["Codec.parse"]) is True

    # 4. _filter_sibling_relocated_symbols strips generic '<...>' suffixes on sibling overloaded symbols
    reloc_smap = _SymbolMapCache(
        {
            "src/OldCodec.cs": (cs_old, "public class Codec {}\n"),
            "src/NewCodec.cs": (None, cs_old),
        }
    )
    remaining = _filter_sibling_relocated_symbols(
        ["Codec.Decode"],
        cf="src/OldCodec.cs",
        cid="CMP-CODEC",
        all_comp_mappings=[
            ("src/OldCodec.cs", "CMP-CODEC", "eidos/architecture/components/cmp-codec.md"),
            ("src/NewCodec.cs", "CMP-CODEC", "eidos/architecture/components/cmp-codec.md"),
        ],
        smap=reloc_smap,
    )
    assert remaining == []

    # 5. _extract_file_change_summary cleans generic overload names for both modified and new files
    ts_sum = _extract_file_change_summary("src/codec.ts", ts_old, ts_new, smap=ts_smap, symbol_diff=ts_diff)
    assert "decode" in ts_sum.symbol_kinds
    assert ts_sum.symbol_tokens["decode"] == "decode"
    assert not any("<" in name for name in ts_sum.symbol_kinds)

    cs_new_smap = _SymbolMapCache({"src/Codec.cs": (None, cs_old)})
    cs_new_sum = _extract_file_change_summary("src/Codec.cs", None, cs_old, smap=cs_new_smap, symbol_diff=None)
    assert "Codec.Decode" in cs_new_sum.symbol_kinds
    assert cs_new_sum.symbol_tokens["Codec.Decode"] == "decode"
    assert not any("<" in name for name in cs_new_sum.symbol_kinds)

    # 6. End-to-end untouched consumer matching in TS and C# when a generic overload is removed
    repo = tmp_path / "generic_consumers_repo"
    repo.mkdir()
    _init_git_repo(repo)
    eidos_dir = _write_minimal_eidos(repo)

    (repo / "src" / "ts").mkdir(parents=True)
    (repo / "src" / "cs").mkdir(parents=True)
    (repo / "src" / "ts" / "codec.ts").write_text(ts_old, encoding="utf-8")
    (repo / "src" / "ts" / "consumer.ts").write_text(
        'import { decode } from "./codec";\n'
        "export function run(raw: Uint8Array): string { return decode<string>(raw); }\n",
        encoding="utf-8",
    )
    (repo / "src" / "cs" / "Codec.cs").write_text(f"namespace Demo.Net {{\n{cs_old}}}\n", encoding="utf-8")
    (repo / "src" / "cs" / "App.cs").write_text(
        "using Demo.Net;\n"
        "namespace Demo.App {\n"
        "    public class Runner {\n"
        "        public int Go(Codec c, byte[] data) => c.Decode<int>(data);\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "cnt-codec.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CODEC\n"
        "title: Codec Container\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: Polyglot\n"
        "domain: DOM-CORE\n"
        "source_path: src\n"
        "---\n"
        "# Codec Container\n",
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "baseline")

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
    finally:
        idx.close()

    (repo / "src" / "ts" / "codec.ts").write_text(ts_new, encoding="utf-8")
    (repo / "src" / "cs" / "Codec.cs").write_text(f"namespace Demo.Net {{\n{cs_new}}}\n", encoding="utf-8")

    dr = detect_drift(repo, uncommitted=True, eidos_dir=eidos_dir)
    by_consumer = {c["file"]: c for c in dr.untouched_consumers}
    assert "src/ts/consumer.ts" in by_consumer
    assert "decode" in by_consumer["src/ts/consumer.ts"]["symbols"]
    assert "symbol_removed" in by_consumer["src/ts/consumer.ts"]["change_kinds"]
    assert "src/cs/App.cs" in by_consumer
    assert "Codec.Decode" in by_consumer["src/cs/App.cs"]["symbols"]
    assert "symbol_removed" in by_consumer["src/cs/App.cs"]["change_kinds"]


# ---------------------------------------------------------------------------
# Bug 2: Barrel re-export additions & removals in __init__.py, index.ts/js,
# and lib.rs/mod.rs
# ---------------------------------------------------------------------------


def test_bug_2_barrel_reexport_additions_and_removals_structural_and_consumers(tmp_path: Path) -> None:
    """Bug 2: Pure barrel re-export additions/removals are structural, checked for stale refs, and surface consumers."""
    # 1. Direct _structural_addition_for & _extract_file_change_summary compatibility with explicit boundary_removed
    mock_diff = SimpleNamespace(
        added=[],
        removed=[],
        changed=[],
        boundary_added=[],
        boundary_removed=[("export", "", "LegacyExport")],
        qualified_name=lambda k: f"{k[1]}.{k[2]}" if k[1] else k[2],
    )
    ts_barrel_old = 'export { ActiveExport } from "./a";\nexport { LegacyExport } from "./b";\n'
    ts_barrel_new = 'export { ActiveExport } from "./a";\n'
    smap_mock = _SymbolMapCache({"src/index.ts": (ts_barrel_old, ts_barrel_new)})
    add_mock = _structural_addition_for("src/index.ts", smap_mock, symbol_diff=mock_diff)
    assert add_mock is not None
    assert add_mock.removed_symbol_names == ["LegacyExport"]
    assert any("LegacyExport" in r for r in add_mock.reasons)

    sum_mock = _extract_file_change_summary(
        "src/index.ts", ts_barrel_old, ts_barrel_new, smap=smap_mock, symbol_diff=mock_diff
    )
    assert sum_mock.symbol_kinds == {"LegacyExport": {"symbol_removed"}}

    # 1b. Direct index.js barrel addition & removal via _SymbolMapCache, _structural_addition_for, _extract_file_change_summary
    js_old = 'export { alpha } from "./impl.js";\nexport { beta } from "./impl.js";\n'
    js_added = 'export { alpha, beta, gamma } from "./impl.js";\n'
    js_removed = 'export { alpha } from "./impl.js";\n'
    js_add_smap = _SymbolMapCache({"src/js/index.js": (js_old, js_added)})
    js_add_diff = js_add_smap.diff("src/js/index.js")
    assert bool(js_add_diff) is True
    js_add_rec = _structural_addition_for("src/js/index.js", js_add_smap, symbol_diff=js_add_diff)
    assert js_add_rec is not None
    assert js_add_rec.boundary_symbol_names == ["gamma"]
    js_rem_smap = _SymbolMapCache({"src/js/index.js": (js_old, js_removed)})
    js_rem_diff = js_rem_smap.diff("src/js/index.js")
    assert bool(js_rem_diff) is True
    js_rem_rec = _structural_addition_for("src/js/index.js", js_rem_smap, symbol_diff=js_rem_diff)
    assert js_rem_rec is not None
    assert js_rem_rec.removed_symbol_names == ["beta"]
    js_rem_sum = _extract_file_change_summary(
        "src/js/index.js", js_old, js_removed, smap=js_rem_smap, symbol_diff=js_rem_diff
    )
    assert js_rem_sum.symbol_kinds == {"beta": {"symbol_removed"}}

    # 1c. Deleted pure barrel file surfaces removed exports in _structural_addition_for
    py_del_smap = _SymbolMapCache({"src/pkg/__init__.py": ("from ._impl import alpha\n", None)})
    py_del_add = _structural_addition_for("src/pkg/__init__.py", py_del_smap)
    assert py_del_add is not None
    assert py_del_add.removed_symbol_names == ["alpha"]

    # 2. Refactoring def helper() -> from ._impl import helper in __init__.py must NOT false-remove or false-add 'helper'
    py_ref_old = "def helper(x: int) -> int:\n    return x\n"
    py_ref_new = "from ._impl import helper\n"
    py_ref_smap = _SymbolMapCache({"src/pkg/__init__.py": (py_ref_old, py_ref_new)})
    py_ref_add = _structural_addition_for("src/pkg/__init__.py", py_ref_smap)
    assert py_ref_add is None

    # 3. End-to-end real git repo across Python, TS, JS, and Rust barrels
    repo = tmp_path / "barrel_repo"
    repo.mkdir()
    _init_git_repo(repo)
    eidos_dir = _write_minimal_eidos(repo)

    for rel_dir in ("src/pkg", "src/app", "src/ts", "src/js", "src/rs"):
        (repo / rel_dir).mkdir(parents=True)

    # Python package + separate consumer
    (repo / "src" / "pkg" / "_impl.py").write_text(
        "def _alpha() -> int:\n    return 1\ndef _beta() -> int:\n    return 2\ndef _gamma() -> int:\n    return 3\n",
        encoding="utf-8",
    )
    (repo / "src" / "pkg" / "__init__.py").write_text(
        "from ._impl import _alpha as alpha\nfrom ._impl import _beta as beta\n",
        encoding="utf-8",
    )
    (repo / "src" / "app" / "caller.py").write_text(
        "from pkg import beta\n\ndef invoke() -> int:\n    return beta()\n",
        encoding="utf-8",
    )

    # TS & JS barrels + TS consumer
    (repo / "src" / "ts" / "impl.ts").write_text(
        "export function alpha(): number { return 1; }\n"
        "export function beta(): number { return 2; }\n"
        "export function gamma(): number { return 3; }\n",
        encoding="utf-8",
    )
    (repo / "src" / "ts" / "index.ts").write_text(
        'export { alpha } from "./impl";\nexport { beta } from "./impl";\n',
        encoding="utf-8",
    )
    (repo / "src" / "ts" / "consumer.ts").write_text(
        'import { beta } from "./index";\nexport function run(): number { return beta(); }\n',
        encoding="utf-8",
    )
    (repo / "src" / "js" / "impl.mjs").write_text(
        "export function alpha() { return 1; }\nexport function gamma() { return 3; }\n",
        encoding="utf-8",
    )
    (repo / "src" / "js" / "index.mjs").write_text(
        'export { alpha } from "./impl.mjs";\n',
        encoding="utf-8",
    )

    # Rust lib.rs and mod.rs barrels
    (repo / "src" / "rs" / "lib.rs").write_text(
        "mod inner;\npub use crate::inner::Alpha;\npub use crate::inner::Beta;\n",
        encoding="utf-8",
    )
    (repo / "src" / "rs" / "mod.rs").write_text(
        "pub use self::inner::Alpha;\n",
        encoding="utf-8",
    )
    (repo / "src" / "rs" / "inner.rs").write_text(
        "pub struct Alpha;\npub struct Beta;\npub struct Gamma;\n",
        encoding="utf-8",
    )

    cmp_spec = eidos_dir / "architecture" / "components" / "cmp-barrels.md"
    (eidos_dir / "architecture" / "containers" / "cnt-barrels.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-BARRELS\n"
        "title: Barrels Container\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: Polyglot\n"
        "domain: DOM-CORE\n"
        "source_path: src\n"
        "---\n"
        "# Barrels Container\n",
        encoding="utf-8",
    )
    cmp_spec.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-BARRELS\n"
        "title: Barrels Component\n"
        "container: CNT-BARRELS\n"
        "status: active\n"
        "source_path:\n"
        "  - src/pkg/__init__.py\n"
        "  - src/ts/index.ts\n"
        "  - src/js/index.mjs\n"
        "  - src/rs/lib.rs\n"
        "  - src/rs/mod.rs\n"
        "---\n"
        "# Barrels Component\n\n"
        "Exports `alpha` and `beta`.\n",
        encoding="utf-8",
    )

    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "baseline")

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
    finally:
        idx.close()

    # 3a. Pure barrel additions across __init__.py, index.mjs, lib.rs, mod.rs -> ALL structural + drift
    (repo / "src" / "pkg" / "__init__.py").write_text(
        "from ._impl import _alpha as alpha\nfrom ._impl import _beta as beta\nfrom ._impl import _gamma as gamma\n",
        encoding="utf-8",
    )
    (repo / "src" / "js" / "index.mjs").write_text(
        'export { alpha, gamma } from "./impl.mjs";\n',
        encoding="utf-8",
    )
    (repo / "src" / "rs" / "lib.rs").write_text(
        "mod inner;\npub use crate::inner::Alpha;\npub use crate::inner::Beta;\npub use crate::inner::Gamma;\n",
        encoding="utf-8",
    )
    (repo / "src" / "rs" / "mod.rs").write_text(
        "pub use self::inner::Alpha;\npub use self::inner::Gamma;\n",
        encoding="utf-8",
    )
    dr_add = detect_drift(repo, uncommitted=True, eidos_dir=eidos_dir)
    assert dr_add.drift_detected is True
    for barrel in ("src/pkg/__init__.py", "src/js/index.mjs", "src/rs/lib.rs", "src/rs/mod.rs"):
        assert barrel in dr_add.structural_code_files, f"{barrel} must be classified as structural"
        assert barrel not in dr_add.body_only_code_files

    # Reset working tree for removal test
    _git(repo, "checkout", "--", ".")

    # 3b. Pure barrel removals across __init__.py, index.ts, lib.rs, mod.rs -> structural + drift + untouched consumers
    (repo / "src" / "pkg" / "__init__.py").write_text(
        "from ._impl import _alpha as alpha\n",
        encoding="utf-8",
    )
    (repo / "src" / "ts" / "index.ts").write_text(
        'export { alpha } from "./impl";\n',
        encoding="utf-8",
    )
    (repo / "src" / "rs" / "lib.rs").write_text(
        "mod inner;\npub use crate::inner::Alpha;\n",
        encoding="utf-8",
    )
    (repo / "src" / "rs" / "mod.rs").write_text("", encoding="utf-8")

    dr_rem = detect_drift(repo, uncommitted=True, eidos_dir=eidos_dir)
    assert dr_rem.drift_detected is True
    for barrel in ("src/pkg/__init__.py", "src/ts/index.ts", "src/rs/lib.rs", "src/rs/mod.rs"):
        assert barrel in dr_rem.structural_code_files, f"{barrel} removal must be classified as structural"
        assert barrel not in dr_rem.body_only_code_files

    consumers_by_file = {c["file"]: c for c in dr_rem.untouched_consumers}
    assert "src/app/caller.py" in consumers_by_file
    assert "beta" in consumers_by_file["src/app/caller.py"]["symbols"]
    assert "symbol_removed" in consumers_by_file["src/app/caller.py"]["change_kinds"]
    assert "src/ts/consumer.ts" in consumers_by_file
    assert "beta" in consumers_by_file["src/ts/consumer.ts"]["symbols"]
    assert "symbol_removed" in consumers_by_file["src/ts/consumer.ts"]["change_kinds"]

    # 3c. Updating owner spec WITHOUT removing stale `beta` reference triggers stale_removed_symbol
    cmp_spec.write_text(
        cmp_spec.read_text(encoding="utf-8") + "\nUpdated barrel notes while forgetting stale reference.\n",
        encoding="utf-8",
    )
    dr_stale = detect_drift(repo, uncommitted=True, eidos_dir=eidos_dir)
    assert dr_stale.drift_detected is True
    assert any(
        r["file"] == "src/pkg/__init__.py" and r["rule"] == "stale_removed_symbol"
        for r in dr_stale.trivially_covered_files
    )

    # 3d. Renaming an internal source symbol behind an unchanged alias stays body-only (no false drift)
    _git(repo, "checkout", "--", ".")
    (repo / "src" / "pkg" / "__init__.py").write_text(
        "from ._impl import _gamma as alpha\nfrom ._impl import _beta as beta\n",
        encoding="utf-8",
    )
    dr_alias = detect_drift(repo, uncommitted=True, eidos_dir=eidos_dir)
    assert dr_alias.drift_detected is False
    assert "src/pkg/__init__.py" in dr_alias.body_only_code_files
    assert "src/pkg/__init__.py" not in dr_alias.structural_code_files


# ---------------------------------------------------------------------------
# Bug 3: _collect_design_subgraph relative tokens.manifest paths containing '/'
# ---------------------------------------------------------------------------


def test_bug_3_collect_design_subgraph_relative_token_manifest_paths(tmp_path: Path) -> None:
    """Bug 3: Relative tokens.manifest paths with '/' resolve against system.md parent without cross-system leaks."""
    entities = [
        {
            "id": "DS-CORE",
            "type": "design/system",
            "file_path": "eidos/design/systems/core/system.md",
            "tokens": {"manifest": "./tokens.json"},
        },
        {
            "id": "DS-WEB",
            "type": "design/system",
            "file_path": "eidos/design/systems/web/system.md",
            "tokens": {"manifest": "tokens/palette.json"},
        },
        {
            "id": "DS-MOBILE",
            "type": "design/system",
            "file_path": "eidos/design/systems/mobile/system.md",
            "tokens": {"manifest": "tokens/palette.json"},
        },
        {
            "id": "DS-ROOTED",
            "type": "design/system",
            "file_path": "eidos/design/systems/rooted/system.md",
            "tokens": {"manifest": "eidos/design/systems/rooted/tokens.json"},
        },
        {
            "id": "DS-PARENT-REL",
            "type": "design/system",
            "file_path": "eidos/design/systems/sub/system.md",
            "tokens": {"manifest": "../shared/tokens.json"},
        },
    ]

    core_paths, _ = _collect_design_subgraph(entities, {"DS-CORE"})
    assert "eidos/design/systems/core/tokens.json" in core_paths
    assert "./tokens.json" not in core_paths

    web_paths, _ = _collect_design_subgraph(entities, {"DS-WEB"})
    assert "eidos/design/systems/web/tokens/palette.json" in web_paths
    assert "tokens/palette.json" not in web_paths
    assert _path_in("eidos/design/systems/web/tokens/palette.json", web_paths) is True
    assert _path_in("eidos/design/systems/mobile/tokens/palette.json", web_paths) is False

    rooted_paths, _ = _collect_design_subgraph(entities, {"DS-ROOTED"})
    assert "eidos/design/systems/rooted/tokens.json" in rooted_paths

    parent_paths, _ = _collect_design_subgraph(entities, {"DS-PARENT-REL"})
    assert "eidos/design/systems/shared/tokens.json" in parent_paths

    # Existing repo-relative manifest outside eidos/ resolves cleanly when repo_root is provided
    ext_root = tmp_path / "ext_manifest_root"
    (ext_root / "shared" / "tokens").mkdir(parents=True)
    (ext_root / "shared" / "tokens" / "palette.json").write_text("{}\n", encoding="utf-8")
    ext_entities = [
        {
            "id": "DS-EXT",
            "type": "design/system",
            "file_path": "eidos/design/systems/ext/system.md",
            "tokens": {"manifest": "shared/tokens/palette.json"},
        }
    ]
    ext_paths, _ = _collect_design_subgraph(ext_entities, {"DS-EXT"}, repo_root=ext_root)
    assert "shared/tokens/palette.json" in ext_paths

    # End-to-end detect_drift: ./tokens.json eliminates false drift, tokens/palette.json enforces isolation
    repo = tmp_path / "design_manifest_repo"
    repo.mkdir()
    _init_git_repo(repo)
    eidos_dir = _write_minimal_eidos(repo)

    for rel_dir in (
        "eidos/design/systems/core",
        "eidos/design/systems/web/tokens",
        "eidos/design/systems/mobile/tokens",
        "eidos/design/clients/web",
        "eidos/design/clients/mobile",
        "src/core_ui",
        "src/web_ui",
    ):
        (repo / rel_dir).mkdir(parents=True, exist_ok=True)

    (eidos_dir / "design" / "systems" / "core" / "system.md").write_text(
        "---\n"
        "type: design/system\n"
        "id: DS-CORE\n"
        "title: Core DS\n"
        "status: active\n"
        "version: 1.0.0\n"
        "tokens:\n"
        "  manifest: ./tokens.json\n"
        "---\n"
        "# Core DS\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "systems" / "core" / "tokens.json").write_text(
        '{"brand": {"primary": {"$value": "#111111", "$type": "color"}}}\n',
        encoding="utf-8",
    )
    (eidos_dir / "design" / "systems" / "web" / "system.md").write_text(
        "---\n"
        "type: design/system\n"
        "id: DS-WEB\n"
        "title: Web DS\n"
        "status: active\n"
        "version: 1.0.0\n"
        "tokens:\n"
        "  manifest: tokens/palette.json\n"
        "---\n"
        "# Web DS\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "systems" / "web" / "tokens" / "palette.json").write_text(
        '{"surface": {"bg": {"$value": "#ffffff", "$type": "color"}}}\n',
        encoding="utf-8",
    )
    (eidos_dir / "design" / "systems" / "mobile" / "system.md").write_text(
        "---\n"
        "type: design/system\n"
        "id: DS-MOBILE\n"
        "title: Mobile DS\n"
        "status: active\n"
        "version: 1.0.0\n"
        "tokens:\n"
        "  manifest: tokens/palette.json\n"
        "---\n"
        "# Mobile DS\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "systems" / "mobile" / "tokens" / "palette.json").write_text(
        '{"surface": {"bg": {"$value": "#eeeeee", "$type": "color"}}}\n',
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "cnt-core-ui.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CORE-UI\n"
        "title: Core UI\n"
        "status: active\n"
        "container_type: web_app\n"
        "runtime: CSS\n"
        "domain: DOM-CORE\n"
        "source_path: src/core_ui\n"
        "---\n"
        "# Core UI\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "cnt-web-ui.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-WEB-UI\n"
        "title: Web UI\n"
        "status: active\n"
        "container_type: web_app\n"
        "runtime: CSS\n"
        "domain: DOM-CORE\n"
        "source_path: src/web_ui\n"
        "---\n"
        "# Web UI\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "clients" / "web" / "client.md").write_text(
        "---\n"
        "type: design/client\n"
        "id: CLT-WEB\n"
        "title: Web Client\n"
        "status: active\n"
        "platform: web\n"
        "container: CNT-WEB-UI\n"
        "design_system: DS-WEB\n"
        "---\n"
        "# Web Client\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "clients" / "mobile" / "client.md").write_text(
        "---\n"
        "type: design/client\n"
        "id: CLT-CORE\n"
        "title: Core Client\n"
        "status: active\n"
        "platform: web\n"
        "container: CNT-CORE-UI\n"
        "design_system: DS-CORE\n"
        "---\n"
        "# Core Client\n",
        encoding="utf-8",
    )
    (repo / "src" / "core_ui" / "theme.css").write_text(":root { --brand-primary: #111111; }\n", encoding="utf-8")
    (repo / "src" / "web_ui" / "palette.css").write_text(":root { --surface-bg: #ffffff; }\n", encoding="utf-8")

    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "baseline")

    # 1) ./tokens.json covers DS-CORE token change without false drift
    (repo / "src" / "core_ui" / "theme.css").write_text(":root { --brand-primary: #222222; }\n", encoding="utf-8")
    (eidos_dir / "design" / "systems" / "core" / "tokens.json").write_text(
        '{"brand": {"primary": {"$value": "#222222", "$type": "color"}}}\n',
        encoding="utf-8",
    )
    dr_core = detect_drift(repo, uncommitted=True, eidos_dir=eidos_dir)
    assert dr_core.drift_detected is False
    assert dr_core.uncovered_design_files == []

    # 2) Updating DS-MOBILE's tokens/palette.json must NOT cover DS-WEB's palette.css token drift
    _git(repo, "checkout", "--", ".")
    (repo / "src" / "web_ui" / "palette.css").write_text(":root { --surface-bg: #123456; }\n", encoding="utf-8")
    (eidos_dir / "design" / "systems" / "mobile" / "tokens" / "palette.json").write_text(
        '{"surface": {"bg": {"$value": "#999999", "$type": "color"}}}\n',
        encoding="utf-8",
    )
    dr_leak = detect_drift(repo, uncommitted=True, eidos_dir=eidos_dir)
    assert dr_leak.drift_detected is True
    assert "src/web_ui/palette.css" in dr_leak.uncovered_design_files

    # 3) Updating DS-WEB's own tokens/palette.json covers DS-WEB cleanly
    _git(repo, "checkout", "--", "eidos/design/systems/mobile/tokens/palette.json")
    (eidos_dir / "design" / "systems" / "web" / "tokens" / "palette.json").write_text(
        '{"surface": {"bg": {"$value": "#123456", "$type": "color"}}}\n',
        encoding="utf-8",
    )
    dr_web_ok = detect_drift(repo, uncommitted=True, eidos_dir=eidos_dir)
    assert dr_web_ok.drift_detected is False
    assert dr_web_ok.uncovered_design_files == []


# ---------------------------------------------------------------------------
# Bug 4: --strict mode includes bound design subgraph for body_comp_mappings
# ---------------------------------------------------------------------------


def test_bug_4_strict_mode_design_subgraph_for_body_comp_mappings(tmp_path: Path) -> None:
    """Bug 4: --strict mode merges the bound design subgraph for body-only STYLE_EXTS and design_changes files."""
    repo = tmp_path / "strict_design_repo"
    repo.mkdir()
    _init_git_repo(repo)
    eidos_dir = _write_minimal_eidos(repo)

    for rel_dir in (
        "eidos/design/systems/core/components",
        "eidos/design/systems/other",
        "eidos/design/clients/web/screens",
        "src/ui",
    ):
        (repo / rel_dir).mkdir(parents=True, exist_ok=True)

    (eidos_dir / "design" / "systems" / "core" / "system.md").write_text(
        "---\n"
        "type: design/system\n"
        "id: DS-CORE\n"
        "title: Core DS\n"
        "status: active\n"
        "version: 1.0.0\n"
        "tokens:\n"
        "  spec_format: w3c_design_tokens\n"
        "  manifest: tokens.json\n"
        "---\n"
        "# Core DS\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "systems" / "core" / "tokens.json").write_text(
        '{"space": {"sm": {"$value": "4px", "$type": "dimension"}}}\n',
        encoding="utf-8",
    )
    (eidos_dir / "design" / "systems" / "core" / "components" / "button.md").write_text(
        "---\n"
        "type: design/ui-component\n"
        "id: UIC-BUTTON\n"
        "title: Button Component\n"
        "status: active\n"
        "design_system: DS-CORE\n"
        "---\n"
        "# Button\n"
        "Default padding is 4px.\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "systems" / "other" / "system.md").write_text(
        "---\n"
        "type: design/system\n"
        "id: DS-OTHER\n"
        "title: Unrelated DS\n"
        "status: active\n"
        "version: 1.0.0\n"
        "tokens:\n"
        "  spec_format: w3c_design_tokens\n"
        "  manifest: tokens.json\n"
        "---\n"
        "# Unrelated DS\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "systems" / "other" / "tokens.json").write_text(
        '{"space": {"sm": {"$value": "4px", "$type": "dimension"}}}\n',
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "cnt-web.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-WEB\n"
        "title: Web App\n"
        "status: active\n"
        "container_type: web_app\n"
        "runtime: TypeScript\n"
        "domain: DOM-CORE\n"
        "source_path: src/ui\n"
        "---\n"
        "# Web App\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "cmp-ui.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-UI\n"
        "title: UI Styles & Routes\n"
        "container: CNT-WEB\n"
        "status: active\n"
        "source_path:\n"
        "  - src/ui/button.css\n"
        "  - src/ui/Routes.tsx\n"
        "---\n"
        "# UI Component\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "clients" / "web" / "screens" / "home.md").write_text(
        "---\n"
        "type: design/screen\n"
        "id: SCR-HOME\n"
        "title: Home Screen\n"
        "status: active\n"
        "route: /home\n"
        "---\n"
        "# Home Screen\n"
        "Route: /home\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "clients" / "web" / "client.md").write_text(
        "---\n"
        "type: design/client\n"
        "id: CLT-WEB\n"
        "title: Web Client\n"
        "status: active\n"
        "platform: web\n"
        "container: CNT-WEB\n"
        "design_system: DS-CORE\n"
        "screens:\n"
        "  - SCR-HOME\n"
        "---\n"
        "# Web Client\n",
        encoding="utf-8",
    )
    (repo / "src" / "ui" / "button.css").write_text(".btn { padding: 4px; }\n", encoding="utf-8")
    (repo / "src" / "ui" / "Routes.tsx").write_text(
        'export function AppRoutes() {\n  return <Route path="/home" />;\n}\n',
        encoding="utf-8",
    )

    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "baseline")

    # 1. Body-only CSS edit in --strict mode without spec update triggers drift
    (repo / "src" / "ui" / "button.css").write_text(".btn { padding: 8px; }\n", encoding="utf-8")
    dr_strict_fail = detect_drift(repo, uncommitted=True, strict=True, eidos_dir=eidos_dir)
    assert "src/ui/button.css" in dr_strict_fail.body_only_code_files
    assert dr_strict_fail.drift_detected is True

    # 2. Updating an UNBOUND design system must NOT satisfy --strict drift
    (eidos_dir / "design" / "systems" / "other" / "system.md").write_text(
        (eidos_dir / "design" / "systems" / "other" / "system.md").read_text(encoding="utf-8") + "Unrelated note.\n",
        encoding="utf-8",
    )
    dr_strict_unbound = detect_drift(repo, uncommitted=True, strict=True, eidos_dir=eidos_dir)
    assert dr_strict_unbound.drift_detected is True

    # 3. Updating a bound design spec (UIC-BUTTON via CMP-UI -> CNT-WEB -> CLT-WEB -> DS-CORE -> UIC-BUTTON) covers it!
    _git(repo, "checkout", "--", "eidos/design/systems/other/system.md")
    (eidos_dir / "design" / "systems" / "core" / "components" / "button.md").write_text(
        (eidos_dir / "design" / "systems" / "core" / "components" / "button.md").read_text(encoding="utf-8")
        + "Updated padding to 8px.\n",
        encoding="utf-8",
    )
    dr_strict_ok = detect_drift(repo, uncommitted=True, strict=True, eidos_dir=eidos_dir)
    assert dr_strict_ok.drift_detected is False
    assert dr_strict_ok.is_clean is True

    # 4. Body-only TSX route change (in body_only_code_files + design_changes) covered by bound SCR-HOME in --strict mode
    _git(repo, "checkout", "--", ".")
    (repo / "src" / "ui" / "Routes.tsx").write_text(
        'export function AppRoutes() {\n  return <Route path="/dashboard" />;\n}\n',
        encoding="utf-8",
    )
    (eidos_dir / "design" / "clients" / "web" / "screens" / "home.md").write_text(
        (eidos_dir / "design" / "clients" / "web" / "screens" / "home.md").read_text(encoding="utf-8")
        + "Route updated to /dashboard.\n",
        encoding="utf-8",
    )
    dr_tsx_strict = detect_drift(repo, uncommitted=True, strict=True, eidos_dir=eidos_dir)
    assert "src/ui/Routes.tsx" in dr_tsx_strict.body_only_code_files
    assert dr_tsx_strict.drift_detected is False
    assert dr_tsx_strict.is_clean is True

    # 5. Pre-apply SpecDelta targeting bound DS-CORE satisfies --strict body-only CSS edit via allowed_ids
    _git(repo, "checkout", "--", ".")
    (repo / "src" / "ui" / "button.css").write_text(".btn { padding: 12px; }\n", encoding="utf-8")
    deltas_dir = eidos_dir / "deltas"
    deltas_dir.mkdir(parents=True, exist_ok=True)
    (deltas_dir / "dlt-2026-901-button-padding.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-901\n"
        "title: Update button spacing\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: enabler\n"
        "  motivation: Adjust button padding.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: DS-CORE\n"
        "    details: Update button padding guidelines.\n"
        "---\n"
        "# Update button spacing\n",
        encoding="utf-8",
    )
    dr_delta_strict = detect_drift(repo, uncommitted=True, strict=True, eidos_dir=eidos_dir)
    assert dr_delta_strict.workflow_mode == "planned"
    assert dr_delta_strict.drift_detected is False


# ---------------------------------------------------------------------------
# Bug 5: classify_changed_files excludes STANDARD_EXCLUDED_DIRS and
# linguist-vendored/linguist-generated from test_files (while keeping
# drift.ignore_paths strictly code-only per INV-DRIFT-CONFIG-ENFORCEMENT-AND-SNAPSHOT-ISOLATION)
# ---------------------------------------------------------------------------


def test_bug_5_classify_changed_files_excludes_vendored_ignored_tests(tmp_path: Path) -> None:
    """Bug 5: Excluded and linguist-generated/vendored test files land in other_files and cannot bypass --strict."""
    repo = tmp_path / "strict_test_exclude_repo"
    repo.mkdir()
    _init_git_repo(repo)
    eidos_dir = _write_minimal_eidos(repo)

    (eidos_dir / "eidos.yaml").write_text(
        "version: 1\nworkspace:\n  exclude:\n    - generated/**\ndrift:\n  ignore_paths:\n    - scripts/dev/**\n",
        encoding="utf-8",
    )
    (repo / ".gitattributes").write_text(
        "tests/gen_* linguist-generated=true\ntests/vendored/* linguist-vendored=true\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "cnt-app.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-APP\n"
        "title: App Container\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python\n"
        "domain: DOM-CORE\n"
        "source_path: src\n"
        "---\n"
        "# App Container\n",
        encoding="utf-8",
    )

    for rel_path, content in [
        ("src/app.py", "def run() -> int:\n    return 1\n"),
        ("tests/test_real.py", "def test_real():\n    assert True\n"),
        ("tests/gen_api_test.py", "def test_gen():\n    assert True\n"),
        ("tests/vendored/lib_test.py", "def test_vend():\n    assert True\n"),
        ("vendor/github.com/acme/pkg_test.go", "package acme\nfunc TestPkg() {}\n"),
        ("node_modules/pkg/index.test.js", "test('x', () => {});\n"),
        ("third_party/lib/test_helper.py", "def test_tp():\n    assert True\n"),
        ("generated/api_test.py", "def test_ignored():\n    assert True\n"),
    ]:
        p = repo / rel_path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")

    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "baseline")

    # 1. Direct classify_changed_files checks
    cls = classify_changed_files(
        [
            "tests/test_real.py",
            "tests/gen_api_test.py",
            "tests/vendored/lib_test.py",
            "vendor/github.com/acme/pkg_test.go",
            "node_modules/pkg/index.test.js",
            "third_party/lib/test_helper.py",
            "generated/api_test.py",
        ],
        repo_root=repo,
        eidos_dir=eidos_dir,
    )
    assert cls.test_files == ["tests/test_real.py"]
    assert set(cls.other_files) == {
        "tests/gen_api_test.py",
        "tests/vendored/lib_test.py",
        "vendor/github.com/acme/pkg_test.go",
        "node_modules/pkg/index.test.js",
        "third_party/lib/test_helper.py",
        "generated/api_test.py",
    }
    assert cls.code_files == []

    # 2. End-to-end --strict drift check: touching excluded/ignored/vendored test files cannot bypass --strict
    (repo / "src" / "app.py").write_text("def run() -> int:\n    return 2\n", encoding="utf-8")
    (repo / "vendor" / "github.com" / "acme" / "pkg_test.go").write_text(
        "package acme\nfunc TestPkg() { _ = 1 }\n", encoding="utf-8"
    )
    (repo / "node_modules" / "pkg" / "index.test.js").write_text("test('y', () => {});\n", encoding="utf-8")
    (repo / "third_party" / "lib" / "test_helper.py").write_text(
        "def test_tp():\n    assert 1 == 1\n", encoding="utf-8"
    )
    (repo / "generated" / "api_test.py").write_text("def test_ignored():\n    assert 1 == 1\n", encoding="utf-8")
    (repo / "tests" / "gen_api_test.py").write_text("def test_gen():\n    assert 1 == 1\n", encoding="utf-8")
    (repo / "tests" / "vendored" / "lib_test.py").write_text("def test_vend():\n    assert 1 == 1\n", encoding="utf-8")

    dr_uncommitted = detect_drift(repo, uncommitted=True, strict=True, eidos_dir=eidos_dir)
    assert dr_uncommitted.classification.test_files == []
    assert "src/app.py" in dr_uncommitted.body_only_code_files
    assert dr_uncommitted.drift_detected is True

    # 3. Same check in commit-range mode (HEAD~1..HEAD)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "body edit with only excluded tests")
    dr_range = detect_drift(repo, base_ref="HEAD~1", head_ref="HEAD", strict=True, eidos_dir=eidos_dir)
    assert dr_range.classification.test_files == []
    assert "src/app.py" in dr_range.body_only_code_files
    assert dr_range.drift_detected is True


# ---------------------------------------------------------------------------
# Bug 6: Commit-range eidos drift preserves .gitattributes filtering inside
# materialized snapshots
# ---------------------------------------------------------------------------


def test_bug_6_commit_range_snapshot_preserves_gitattributes_test_filtering(tmp_path: Path) -> None:
    """Bug 6: Commit-range snapshots filter linguist-generated/vendored test files identically to --uncommitted."""
    repo = tmp_path / "snapshot_gitattr_repo"
    repo.mkdir()
    _init_git_repo(repo)
    eidos_dir = _write_minimal_eidos(repo)

    inv_real = _inv("SNAP-REAL-001")
    inv_unbound = _inv("SNAP-UNBOUND-001")
    inv_gen_orphan = _inv("SNAP-GEN-ORPHAN-001")
    inv_vend_orphan = _inv("SNAP-VEND-ORPHAN-001")

    (repo / ".gitattributes").write_text(
        "tests/gen_* linguist-generated=true\ntests/vendored/* linguist-vendored=true\n",
        encoding="utf-8",
    )
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("def calc(x: int) -> int:\n    return x + 1\n", encoding="utf-8")
    (eidos_dir / "architecture" / "containers" / "cnt-app.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-APP\n"
        "title: App Container\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python\n"
        "domain: DOM-CORE\n"
        "source_path: src\n"
        "---\n"
        "# App Container\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "core" / "capabilities" / "cap-app.md").write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-APP\n"
        "title: App Capability\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "version: 1.0.0\n"
        "business:\n"
        "  jtbd: Verify snapshot gitattributes filtering.\n"
        "technical:\n"
        "  invariants:\n"
        f"    - id: {inv_real}\n"
        "      rule: Covered by real test.\n"
        "      test_binding: tests/test_real.py::test_real_invariant\n"
        f"    - id: {inv_unbound}\n"
        "      rule: Must not be falsely covered by generated tests.\n"
        "---\n"
        "# App Capability\n",
        encoding="utf-8",
    )

    (repo / "tests" / "vendored").mkdir(parents=True)
    (repo / "tests" / "test_real.py").write_text(
        f'def test_real_invariant():\n    """{inv_real}"""\n    assert True\n',
        encoding="utf-8",
    )
    (repo / "tests" / "gen_proto_test.py").write_text(
        f'def test_gen_case():\n    """{inv_gen_orphan} and {inv_unbound}"""\n    assert True\n',
        encoding="utf-8",
    )
    (repo / "tests" / "vendored" / "lib_test.py").write_text(
        f'def test_vend_case():\n    """{inv_vend_orphan}"""\n    assert True\n',
        encoding="utf-8",
    )

    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "c1 baseline")

    # Commit c2: body-only edit to src/app.py so commit-range drift runs inside a materialized snapshot
    (repo / "src" / "app.py").write_text("def calc(x: int) -> int:\n    return x + 2\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "c2 body edit")

    # 1. Parity between --uncommitted and commit-range (HEAD~1..HEAD)
    dr_uncommitted = detect_drift(repo, uncommitted=True, eidos_dir=eidos_dir)
    dr_range = detect_drift(repo, base_ref="HEAD~1", head_ref="HEAD", uncommitted=False, eidos_dir=eidos_dir)

    assert dr_uncommitted.orphan_invariants == []
    assert dr_range.orphan_invariants == []
    assert {inv.invariant_id for inv in dr_uncommitted.uncovered_invariants} == {inv_unbound}
    assert {inv.invariant_id for inv in dr_range.uncovered_invariants} == {inv_unbound}
    assert {inv.invariant_id for inv in dr_range.invariants if inv.has_test_coverage} == {inv_real}

    # 2. Direct snapshot-directory calls (no .git) to invariants.py & diff.py helpers with git_repo_root + source_ref
    snap_copy = tmp_path / "manual_snapshot"
    shutil.copytree(repo, snap_copy, ignore=shutil.ignore_patterns(".git", ".cache"))
    assert not (snap_copy / ".git").exists()

    cached = _load_or_update_test_binding_cache(
        snap_copy,
        eidos_dir=snap_copy / "eidos",
        git_repo_root=repo,
        source_ref="HEAD",
    )
    assert list(cached.keys()) == ["tests/test_real.py"]

    collected = collect_polyglot_test_files(
        snap_copy,
        eidos_dir=snap_copy / "eidos",
        git_repo_root=repo,
        source_ref="HEAD",
    )
    assert list(collected.keys()) == ["tests/test_real.py"]

    direct_invs = extract_invariants_and_verify(
        snap_copy / "eidos",
        snap_copy,
        git_repo_root=repo,
        source_ref="HEAD",
    )
    assert {i.invariant_id for i in direct_invs if not i.has_test_coverage} == {inv_unbound}

    direct_orphans = detect_orphan_invariants(
        snap_copy,
        {inv_real, inv_unbound},
        eidos_dir=snap_copy / "eidos",
        git_repo_root=repo,
        source_ref="HEAD",
    )
    assert direct_orphans == []

    # 3. Working-tree .gitattributes edits must NOT leak into historical commit-range evaluation (source_ref=HEAD)
    (repo / ".gitattributes").write_text("", encoding="utf-8")
    dr_head_isolated = detect_drift(repo, base_ref="HEAD~1", head_ref="HEAD", uncommitted=False, eidos_dir=eidos_dir)
    assert dr_head_isolated.orphan_invariants == []
    assert {inv.invariant_id for inv in dr_head_isolated.uncovered_invariants} == {inv_unbound}

    # 4. Monorepo subproject commit-range snapshot preserves .gitattributes filtering with subproject prefix
    mono = tmp_path / "monorepo"
    mono.mkdir()
    _init_git_repo(mono)
    sub = mono / "services" / "billing"
    sub.mkdir(parents=True)
    sub_eidos = _write_minimal_eidos(sub)
    (mono / ".gitattributes").write_text(
        "services/billing/tests/gen_* linguist-generated=true\n",
        encoding="utf-8",
    )
    (sub / "src").mkdir()
    (sub / "src" / "bill.py").write_text("def total(x: int) -> int:\n    return x\n", encoding="utf-8")
    (sub_eidos / "architecture" / "containers" / "cnt-bill.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-BILL\n"
        "title: Billing\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python\n"
        "domain: DOM-CORE\n"
        "source_path: src\n"
        "---\n"
        "# Billing\n",
        encoding="utf-8",
    )
    (sub / "tests").mkdir()
    (sub / "tests" / "gen_billing_test.py").write_text(
        f'def test_gen_bill():\n    """{inv_gen_orphan}"""\n    assert True\n',
        encoding="utf-8",
    )
    _git(mono, "add", "-A")
    _git(mono, "commit", "-qm", "mono c1")
    (sub / "src" / "bill.py").write_text("def total(x: int) -> int:\n    return x + 1\n", encoding="utf-8")
    _git(mono, "add", "-A")
    _git(mono, "commit", "-qm", "mono c2")

    dr_mono = detect_drift(sub, base_ref="HEAD~1", head_ref="HEAD", uncommitted=False, eidos_dir=sub_eidos)
    assert dr_mono.orphan_invariants == []
    assert dr_mono.is_clean is True


# ---------------------------------------------------------------------------
# Adversarial review regressions: barrel def<->re-export refactors, sibling
# barrel relocation, UI component --strict design subgraph, Swift backticks
# ---------------------------------------------------------------------------


def test_barrel_def_reexport_bidirectional_refactor_and_sibling_relocation(tmp_path: Path) -> None:
    """Barrel def<->re-export refactors emit no false add/remove/drift, and sibling barrel moves avoid stale_removed_symbol."""
    # 1. Unit checks across Python, TypeScript, and Rust barrels in BOTH directions (def -> re-export & re-export -> def)
    refactor_cases = [
        (
            "src/pkg/__init__.py",
            "def helper(x: int) -> int:\n    return x\n",
            "from ._impl import helper\n",
        ),
        (
            "src/pkg/__init__.py",
            "from ._impl import helper\n",
            "def helper(x: int) -> int:\n    return x\n",
        ),
        (
            "src/pkg/__init__.py",
            "ANSWER = 42\n",
            "from ._impl import ANSWER\n",
        ),
        (
            "src/ts/index.ts",
            "export function helper(x: number): number { return x; }\n",
            'export { helper } from "./impl";\n',
        ),
        (
            "src/ts/index.ts",
            'export { helper } from "./impl";\n',
            "export function helper(x: number): number { return x; }\n",
        ),
        (
            "src/rs/lib.rs",
            "pub fn helper(x: i32) -> i32 { x }\n",
            "pub use crate::inner::helper;\n",
        ),
        (
            "src/rs/lib.rs",
            "pub use crate::inner::helper;\n",
            "pub fn helper(x: i32) -> i32 { x }\n",
        ),
    ]
    for fp, old_c, new_c in refactor_cases:
        smap = _SymbolMapCache({fp: (old_c, new_c)})
        sdiff = smap.diff(fp)
        assert _structural_addition_for(fp, smap, symbol_diff=sdiff) is None, f"false addition for {fp}"
        summary = _extract_file_change_summary(fp, old_c, new_c, smap=smap, symbol_diff=sdiff)
        for sym, kinds in summary.symbol_kinds.items():
            assert "symbol_removed" not in kinds, f"false symbol_removed for {sym} in {fp}: {kinds}"
            assert "symbol_added" not in kinds, f"false symbol_added for {sym} in {fp}: {kinds}"

    # 2. Mixed barrel refactor + genuinely new re-export surfaces ONLY the genuinely new symbol
    mix_old = "def helper(x: int) -> int:\n    return x\n"
    mix_new = "from ._impl import helper\nfrom ._impl import brand_new\n"
    mix_smap = _SymbolMapCache({"src/pkg/__init__.py": (mix_old, mix_new)})
    mix_add = _structural_addition_for("src/pkg/__init__.py", mix_smap)
    assert mix_add is not None
    assert mix_add.symbol_names == ["brand_new"]
    assert mix_add.boundary_symbol_names == ["brand_new"]
    assert mix_add.removed_symbol_names == []

    # 3. Sibling barrel relocation checks get_boundary(other_cf, 1) so moving re-exports avoids stale_removed_symbol
    sib_smap = _SymbolMapCache(
        {
            "src/pkg_a/__init__.py": ("from ._impl import alpha\n", ""),
            "src/pkg_b/__init__.py": ("", "from ._impl import alpha\n"),
        }
    )
    remaining = _filter_sibling_relocated_symbols(
        ["alpha"],
        cf="src/pkg_a/__init__.py",
        cid="CMP-BARREL",
        all_comp_mappings=[
            ("src/pkg_a/__init__.py", "CMP-BARREL", "eidos/architecture/components/cmp-barrel.md"),
            ("src/pkg_b/__init__.py", "CMP-BARREL", "eidos/architecture/components/cmp-barrel.md"),
        ],
        smap=sib_smap,
    )
    assert remaining == []

    # 4. End-to-end detect_drift: pure def<->re-export refactor produces no false drift or false symbol_removed consumer,
    #    and sibling barrel relocation under the same CMP-* does not falsely trigger stale_removed_symbol
    repo = tmp_path / "barrel_refactor_e2e"
    repo.mkdir()
    _init_git_repo(repo)
    eidos_dir = _write_minimal_eidos(repo)

    for rel_dir in ("src/pkg", "src/pkg_b", "src/app"):
        (repo / rel_dir).mkdir(parents=True)
    (repo / "src" / "pkg" / "_impl.py").write_text(
        "def _helper(x: int) -> int:\n    return x\n\ndef _alpha() -> int:\n    return 1\n",
        encoding="utf-8",
    )
    (repo / "src" / "pkg" / "__init__.py").write_text(
        "from ._impl import _alpha as alpha\n\ndef helper(x: int) -> int:\n    return x\n",
        encoding="utf-8",
    )
    (repo / "src" / "pkg_b" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "src" / "app" / "caller.py").write_text(
        "from pkg import helper\n\ndef run() -> int:\n    return helper(1)\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "cnt-pkg.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-PKG\n"
        "title: Pkg Container\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: Python\n"
        "domain: DOM-CORE\n"
        "source_path: src\n"
        "---\n"
        "# Pkg Container\n",
        encoding="utf-8",
    )
    cmp_spec = eidos_dir / "architecture" / "components" / "cmp-pkg.md"
    cmp_spec.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-PKG\n"
        "title: Pkg Component\n"
        "container: CNT-PKG\n"
        "status: active\n"
        "source_path:\n"
        "  - src/pkg/__init__.py\n"
        "  - src/pkg_b/__init__.py\n"
        "---\n"
        "# Pkg Component\n\n"
        "Exports `alpha` and `helper`.\n",
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "baseline")

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
    finally:
        idx.close()

    # 4a. Refactor inline def helper -> from ._impl import _helper as helper: no drift, no false symbol_removed consumer
    (repo / "src" / "pkg" / "__init__.py").write_text(
        "from ._impl import _alpha as alpha\nfrom ._impl import _helper as helper\n",
        encoding="utf-8",
    )
    dr_ref = detect_drift(repo, uncommitted=True, eidos_dir=eidos_dir)
    assert dr_ref.drift_detected is False
    assert "src/pkg/__init__.py" in dr_ref.body_only_code_files
    assert "src/pkg/__init__.py" not in dr_ref.structural_code_files
    for c in dr_ref.untouched_consumers:
        assert "symbol_removed" not in c["change_kinds"]
        assert "symbol_added" not in c["change_kinds"]

    # 4b. Relocate `alpha` re-export to sibling barrel src/pkg_b/__init__.py under the same CMP-PKG with spec note update
    (repo / "src" / "pkg" / "__init__.py").write_text(
        "from ._impl import _helper as helper\n",
        encoding="utf-8",
    )
    (repo / "src" / "pkg_b" / "__init__.py").write_text(
        "from ..pkg._impl import _alpha as alpha\n",
        encoding="utf-8",
    )
    cmp_spec.write_text(
        cmp_spec.read_text(encoding="utf-8") + "\nMoved `alpha` export into `src/pkg_b/__init__.py`.\n",
        encoding="utf-8",
    )
    dr_reloc = detect_drift(repo, uncommitted=True, eidos_dir=eidos_dir)
    assert dr_reloc.drift_detected is False
    assert dr_reloc.trivially_covered_files == []


def test_strict_mode_ui_component_body_edits_covered_by_bound_design_spec(tmp_path: Path) -> None:
    """--strict body-only edits to .tsx/.jsx/.vue/.svelte/.html UI files are covered by bound design/ specs."""
    repo = tmp_path / "strict_ui_exts_repo"
    repo.mkdir()
    _init_git_repo(repo)
    eidos_dir = _write_minimal_eidos(repo)

    for rel_dir in (
        "eidos/design/systems/core/components",
        "eidos/design/systems/other",
        "eidos/design/clients/web",
        "src/ui",
    ):
        (repo / rel_dir).mkdir(parents=True, exist_ok=True)

    (eidos_dir / "design" / "systems" / "core" / "system.md").write_text(
        "---\n"
        "type: design/system\n"
        "id: DS-CORE\n"
        "title: Core DS\n"
        "status: active\n"
        "version: 1.0.0\n"
        "tokens:\n"
        "  spec_format: w3c_design_tokens\n"
        "  manifest: tokens.json\n"
        "---\n"
        "# Core DS\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "systems" / "core" / "tokens.json").write_text(
        '{"space": {"sm": {"$value": "4px", "$type": "dimension"}}}\n',
        encoding="utf-8",
    )
    uic_spec = eidos_dir / "design" / "systems" / "core" / "components" / "card.md"
    uic_spec.write_text(
        "---\n"
        "type: design/ui-component\n"
        "id: UIC-CARD\n"
        "title: Card Component\n"
        "status: active\n"
        "design_system: DS-CORE\n"
        "---\n"
        "# Card\n"
        "Renders card copy.\n",
        encoding="utf-8",
    )
    other_spec = eidos_dir / "design" / "systems" / "other" / "system.md"
    other_spec.write_text(
        "---\n"
        "type: design/system\n"
        "id: DS-OTHER\n"
        "title: Other DS\n"
        "status: active\n"
        "version: 1.0.0\n"
        "tokens:\n"
        "  spec_format: w3c_design_tokens\n"
        "  manifest: tokens.json\n"
        "---\n"
        "# Other DS\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "systems" / "other" / "tokens.json").write_text(
        '{"space": {"sm": {"$value": "4px", "$type": "dimension"}}}\n',
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "cnt-web.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-WEB\n"
        "title: Web App\n"
        "status: active\n"
        "container_type: web_app\n"
        "runtime: TypeScript\n"
        "domain: DOM-CORE\n"
        "source_path: src/ui\n"
        "---\n"
        "# Web App\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "cmp-ui.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-UI\n"
        "title: UI Components\n"
        "container: CNT-WEB\n"
        "status: active\n"
        "source_path: src/ui\n"
        "---\n"
        "# UI Components\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "clients" / "web" / "client.md").write_text(
        "---\n"
        "type: design/client\n"
        "id: CLT-WEB\n"
        "title: Web Client\n"
        "status: active\n"
        "platform: web\n"
        "container: CNT-WEB\n"
        "design_system: DS-CORE\n"
        "---\n"
        "# Web Client\n",
        encoding="utf-8",
    )

    ui_files = {
        "src/ui/Card.tsx": (
            "export function Card() {\n  return <div>Before</div>;\n}\n",
            "export function Card() {\n  return <div>After</div>;\n}\n",
        ),
        "src/ui/Badge.jsx": (
            "export function Badge() {\n  return <span>Old</span>;\n}\n",
            "export function Badge() {\n  return <span>New</span>;\n}\n",
        ),
        "src/ui/Panel.vue": (
            "<script setup lang=\"ts\">\nconst label = 'old';\n</script>\n<template><p>{{ label }}</p></template>\n",
            "<script setup lang=\"ts\">\nconst label = 'new';\n</script>\n<template><p>{{ label }}</p></template>\n",
        ),
        "src/ui/Tag.svelte": (
            "<script>\nlet label = 'old';\n</script>\n<span>{label}</span>\n",
            "<script>\nlet label = 'new';\n</script>\n<span>{label}</span>\n",
        ),
        "src/ui/index.html": (
            "<!doctype html><html><body><h1>Old</h1></body></html>\n",
            "<!doctype html><html><body><h1>New</h1></body></html>\n",
        ),
    }
    for rel, (old_body, _new_body) in ui_files.items():
        (repo / rel).write_text(old_body, encoding="utf-8")

    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "baseline")

    for rel, (_old_body, new_body) in ui_files.items():
        _git(repo, "checkout", "--", ".")
        (repo / rel).write_text(new_body, encoding="utf-8")

        # Without spec update -> drift detected in --strict
        dr_miss = detect_drift(repo, uncommitted=True, strict=True, eidos_dir=eidos_dir)
        assert dr_miss.drift_detected is True, f"expected strict drift for {rel}"

        # Unbound design spec must NOT cover it
        other_spec.write_text(other_spec.read_text(encoding="utf-8") + f"Unrelated note for {rel}.\n", encoding="utf-8")
        dr_unbound = detect_drift(repo, uncommitted=True, strict=True, eidos_dir=eidos_dir)
        assert dr_unbound.drift_detected is True, f"unbound design spec must not cover {rel}"

        # Bound design spec (UIC-CARD via CMP-UI -> CNT-WEB -> CLT-WEB -> DS-CORE -> UIC-CARD) covers it cleanly!
        _git(repo, "checkout", "--", "eidos/design/systems/other/system.md")
        uic_spec.write_text(
            uic_spec.read_text(encoding="utf-8") + f"Updated UI copy for {rel}.\n",
            encoding="utf-8",
        )
        dr_ok = detect_drift(repo, uncommitted=True, strict=True, eidos_dir=eidos_dir)
        if not rel.endswith(".html"):
            assert rel in dr_ok.body_only_code_files, f"expected {rel} to be body-only"
        assert dr_ok.drift_detected is False, f"bound design spec failed to cover {rel}: {dr_ok}"
        assert dr_ok.is_clean is True


def test_swift_backtick_escaped_overload_removal() -> None:
    """Swift backtick-escaped overloaded identifiers (e.g. `default`<T>(x: T)) strip overload suffixes cleanly."""
    sw_old = (
        "public struct Factory {\n"
        "    public func `default`<T>(x: T) -> T { x }\n"
        "    public func `default`<T>(raw: Data) -> T { fatalError() }\n"
        "}\n"
    )
    sw_one = "public struct Factory {\n    public func `default`<T>(x: T) -> T { x }\n}\n"
    sw_none = "public struct Factory {}\n"

    # Removing one overload leaves `default` present -> no stale removal
    smap_one = _SymbolMapCache({"src/Factory.swift": (sw_old, sw_one)})
    assert _structural_addition_for("src/Factory.swift", smap_one) is None

    # Removing all overloads reports clean Factory.`default` (never mangled with <T> or (x)
    smap_none = _SymbolMapCache({"src/Factory.swift": (sw_old, sw_none)})
    add_none = _structural_addition_for("src/Factory.swift", smap_none)
    assert add_none is not None
    assert add_none.removed_symbol_names == ["Factory.`default`"]


def test_git_pre_240_check_attr_source_fallback_isolates_working_tree_gitattributes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify INV-VCS-GIT-PRE240-ATTR-ISOLATION: Git < 2.40 (check-attr --source exit 129) must evaluate .gitattributes strictly from source_ref, never working tree."""
    import eidos.core.workspace.project_git as project_git_mod
    from eidos.core.workspace.project_git import is_generated_or_vendored

    repo = tmp_path / "pre240_repo"
    repo.mkdir()
    _init_git_repo(repo)
    eidos_dir = _write_minimal_eidos(repo)

    (repo / ".gitattributes").write_text("tests/gen_* linguist-generated=true\n", encoding="utf-8")
    (repo / "sub").mkdir()
    (repo / "sub" / ".gitattributes").write_text("*.pb.py linguist-vendored\n", encoding="utf-8")
    (repo / "sub" / "schema.pb.py").write_text("X = 1\n", encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
    (eidos_dir / "architecture" / "containers" / "cnt-app.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-APP\n"
        "title: App\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python\n"
        "domain: DOM-CORE\n"
        "source_path: src\n"
        "---\n"
        "# App\n",
        encoding="utf-8",
    )
    inv_pre240_orphan = "INV-" + "PRE240-ORPHAN"
    (repo / "tests").mkdir()
    (repo / "tests" / "gen_orphan_test.py").write_text(
        f'def test_gen():\n    """{inv_pre240_orphan}"""\n    assert True\n',
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "c1")

    (repo / "src" / "app.py").write_text("def run() -> int:\n    return 2\n", encoding="utf-8")
    _git(repo, "add", "src/app.py")
    _git(repo, "commit", "-qm", "c2")

    # Poison working tree: wipe committed root rule, mark src/app.py generated, and delete sub/.gitattributes
    (repo / ".gitattributes").write_text("src/app.py linguist-generated=true\n", encoding="utf-8")
    (repo / "sub" / ".gitattributes").unlink()

    real_run = subprocess.run
    intercepted = {"count": 0}

    def _simulate_git_239(cmd: list[str], *args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        if isinstance(cmd, list) and "check-attr" in cmd and any(str(tok).startswith("--source=") for tok in cmd):
            intercepted["count"] += 1
            # Simulate localized / Debian 12 Git 2.39.5 exit 129 without relying on English stderr text
            return subprocess.CompletedProcess(cmd, 129, stdout="", stderr="fehler: unbekannte Option `source'\n")
        return real_run(cmd, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(project_git_mod.subprocess, "run", _simulate_git_239)

    # 1. Direct is_generated_or_vendored honors committed root + nested .gitattributes and ignores poisoned working tree
    gen = is_generated_or_vendored(
        repo,
        ["tests/gen_orphan_test.py", "sub/schema.pb.py", "src/app.py"],
        source_ref="HEAD",
    )
    assert intercepted["count"] >= 1
    assert gen == {"tests/gen_orphan_test.py", "sub/schema.pb.py"}

    # 2. Invalid source_ref fails closed (empty set), never falling back to poisoned working-tree .gitattributes
    assert is_generated_or_vendored(repo, ["src/app.py"], source_ref="nonexistent-ref-xyz") == set()

    # 3. End-to-end commit-range detect_drift ignores working-tree .gitattributes poison and preserves committed filtering
    dr = detect_drift(repo, base_ref="HEAD~1", head_ref="HEAD", uncommitted=False, eidos_dir=eidos_dir)
    assert "src/app.py" in dr.classification.code_files
    assert dr.orphan_invariants == []
