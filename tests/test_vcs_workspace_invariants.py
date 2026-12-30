"""Consolidated VCS, workspace, graph active-entity, and drift hardening invariant tests.

Covers:
- Overloaded generic symbol cleaning, barrel re-exports, design token manifests, strict mode,
  vendored/generated test classification, and pre-2.40 Git check-attr isolation
  (INV-VCS-GIT-PRE240-ATTR-ISOLATION).
- Git ref safety, commit-range snapshots, subproject blob prefixes, consumers, TS test stripping,
  and workspace glob/cache/config anchoring (INV-VCS-DRIFT-AND-WORKSPACE-HARDENING).
- Active-entity SQL view & boundary guardrails, k-hop active filtering, FTS/semantic corrupt-JSON
  resilience, Rust/ESM barrel isolation, qualified references, and context token budgets
  (INV-ACTIVE-ENTITY-SQL-VIEW-GUARDRAIL).
"""

from __future__ import annotations

import ast
import contextlib
import os
import re
import shutil
import sqlite3
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import orjson
import pytest

import eidos.core.workspace.project as project_mod
import eidos.vcs.drift as drift_mod
from eidos.core.index.context.models import TieredContextSlice
from eidos.core.index.context.render import TIER_TOKEN_BUDGETS, project_source_path
from eidos.core.index.graph.fts_query import execute_fts_query, find_references_in_db
from eidos.core.index.graph.graph_index import ArchitecturalIndex, get_architectural_index
from eidos.core.index.graph.storage import INACTIVE_ENTITY_STATUSES, ensure_cache_schema
from eidos.core.index.graph.traversal_impact import compute_delta_impact_in_db, execute_k_hop_traversal
from eidos.core.index.semantic import pack_embedding_f32, query_semantic_embeddings
from eidos.core.index.sync import sync_index
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.spec.boundary_validator import evaluate_import_boundaries, validate_import_boundary_declarations
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.assets import render_spec_template
from eidos.core.workspace.config import CONFIG_FILENAME, DriftConfig, EidosConfig, find_config_file, load_repo_config
from eidos.core.workspace.project import (
    _is_dir_excluded_by_patterns,
    clear_subproject_roots_cache,
    discover_nested_subproject_roots,
    expand_brace_globs,
    is_generated_or_vendored,
    is_safe_git_ref,
    load_project,
    match_path_pattern,
)
from eidos.vcs.consumers import _extract_file_change_summary, find_untouched_consumers
from eidos.vcs.consumers_barrels import _is_wildcard_barrel, _resolve_barrel_propagated_symbols
from eidos.vcs.consumers_symbols import _FileChangeSummary
from eidos.vcs.diff import (
    GitResolutionError,
    _get_files_versions_batch,
    _git_commit_count,
    _query_merge_base,
    _resolve_base_and_merge_base,
    _resolve_base_ref,
    _resolve_merge_base,
    _scope_git_paths_to_subproject,
    _validate_git_ref,
    batch_read_git_blobs,
    classify_changed_files,
    collect_polyglot_test_files,
    get_git_diff_files,
)
from eidos.vcs.drift import detect_drift, find_affected_memories
from eidos.vcs.invariants import (
    _load_or_update_test_binding_cache,
    _strip_ts_disabled_and_suite_calls,
    detect_orphan_invariants,
    extract_invariants_and_verify,
    get_living_specs_catalog,
    recommend_invariants_for_unbound_tests,
)
from eidos.vcs.snapshot import (
    _head_tree_has_symlink,
    _load_head_commit_config,
    _materialize_head_snapshot,
    _materialize_snapshot_symlink,
    _safe_extract_member,
)
from eidos.vcs.structural import (
    _clean_symbol_name,
    _collect_1hop_spec_targets,
    _collect_design_subgraph,
    _expand_wildcard_reexports,
    _filter_sibling_relocated_symbols,
    _has_effective_structural_diff,
    _path_in,
    _resolve_bound_design_ids,
    _SpecDiffInspector,
    _structural_addition_for,
    _SymbolMapCache,
)
from tests._helpers import commit_all as _commit_all
from tests._helpers import init_git_repo as _init_git_repo
from tests._helpers import inv_id as _inv
from tests._helpers import run_git as _git
from tests._helpers import write_minimal_eidos, write_text

REPO_ROOT = Path(__file__).resolve().parents[1]
_write = write_text


# ===========================================================================
# Section 1: VCS Drift Engine, Barrels, Design Manifests & Pre-2.40 Git Attrs
# ===========================================================================


def _write_minimal_eidos(root: Path) -> Path:
    eidos_dir = write_minimal_eidos(root)
    write_text(
        eidos_dir / "domains" / "core" / "domain.md",
        "---\n"
        "type: product/domain\n"
        "id: DOM-CORE\n"
        "title: Core Domain\n"
        "status: active\n"
        "classification: core\n"
        "---\n"
        "# Core Domain\n",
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

    def _simulate_git_239(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
        if isinstance(cmd, list) and "check-attr" in cmd and any(str(tok).startswith("--source=") for tok in cmd):
            intercepted["count"] += 1
            # Simulate localized / Debian 12 Git 2.39.5 exit 129 without relying on English stderr text
            return subprocess.CompletedProcess(cmd, 129, stdout="", stderr="fehler: unbekannte Option `source'\n")
        return real_run(cmd, *args, **kwargs)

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


# ===========================================================================
# Section 2: Git Ref Safety, Commit-Range Snapshots & Workspace Hardening
# ===========================================================================


def _write_governed_billing_repo(repo: Path) -> Path:
    """Create a minimal synthetic governed repository using generic IDs (SYS-ACME, CNT-API, CMP-BILLING)."""
    eidos_dir = repo / "eidos"
    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "domains" / "payments" / "capabilities").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "billing").mkdir(parents=True, exist_ok=True)
    (repo / "tests").mkdir(parents=True, exist_ok=True)

    (eidos_dir / "system.md").write_text(
        "---\n"
        "type: product/system\n"
        "id: SYS-ACME\n"
        "title: Acme Platform\n"
        "status: active\n"
        "archetypes:\n"
        "  - service\n"
        "---\n"
        "# System: Acme Platform\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "payments" / "domain.md").write_text(
        "---\n"
        "type: product/domain\n"
        "id: DOM-PAYMENTS\n"
        "title: Payments\n"
        "status: active\n"
        "classification: core\n"
        "---\n"
        "# Domain: Payments\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "payments" / "capabilities" / "invoicing.md").write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-PAYMENTS\n"
        "title: Payment Processing\n"
        "domain: DOM-PAYMENTS\n"
        "status: active\n"
        'version: "1.0.0"\n'
        "technical:\n"
        "  containers:\n"
        "    - CNT-API\n"
        "  components:\n"
        "    - CMP-BILLING\n"
        "  invariants:\n"
        "    - id: INV-2026-001\n"  # eidos:fixture
        "      rule: Billing charges must stay positive\n"
        "      test_binding: tests/test_billing.py::test_charge_positive\n"
        "---\n"
        "# Capability: Payment Processing\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "api.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-API\n"
        "title: Billing API\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src\n"
        "domain: DOM-PAYMENTS\n"
        "---\n"
        "# Container: Billing API\n\n"
        "## Public Surface\n"
        "* `charge`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "billing.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-BILLING\n"
        "title: BillingEngine\n"
        "container: CNT-API\n"
        "status: active\n"
        "source_path: src/billing\n"
        "domain: DOM-PAYMENTS\n"
        "---\n"
        "# Component: BillingEngine\n\n"
        "## Public Surface\n"
        "* `charge(amount: int) -> int`\n",
        encoding="utf-8",
    )
    (repo / "src" / "billing" / "service.py").write_text(
        'FMT_TAG = "$Format:%H$"\n\n\ndef charge(amount: int) -> int:\n    return amount\n',
        encoding="utf-8",
    )
    (repo / "tests" / "test_billing.py").write_text(
        "from src.billing.service import charge\n\n\n"
        "def test_charge_positive():\n"
        '    """Covers INV-2026-001."""\n'  # eidos:fixture
        "    assert charge(10) == 10\n",
        encoding="utf-8",
    )
    return eidos_dir


def test_git_ref_validation_and_ambiguous_branch_names(tmp_path: Path) -> None:
    """C2: Reject flag-like/control-char Git refs and disambiguate branch names colliding with repo directories."""
    repo = tmp_path / "ref_repo"
    eidos_dir = _write_governed_billing_repo(repo)
    (repo / "docs").mkdir(parents=True, exist_ok=True)
    (repo / "docs" / "guide.md").write_text("# Guide v1\n", encoding="utf-8")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "initial")

    pwn_file = tmp_path / "injected_output.txt"
    evil_ref = f"--output={pwn_file}"

    for bad in ("", "-n", evil_ref, "HEAD\n", "HEAD\r", "HEAD\x00", "main feat", "HEAD\x7f"):
        assert is_safe_git_ref(bad) is False
        with pytest.raises(GitResolutionError):
            _validate_git_ref(bad)

    for fn_call in (
        lambda: get_git_diff_files(repo, base_ref=evil_ref, head_ref="HEAD"),
        lambda: get_git_diff_files(repo, base_ref="main", head_ref=evil_ref),
        lambda: get_git_diff_files(repo, base_ref="main", head_ref="HEAD", merge_base=evil_ref),
        lambda: get_git_diff_files(repo, base_ref=None, head_ref="HEAD", merge_base=""),
        lambda: _resolve_base_ref(repo, evil_ref),
        lambda: _resolve_base_ref(repo, None, head_ref=evil_ref),
        lambda: _resolve_base_and_merge_base(repo, evil_ref, "HEAD"),
        lambda: _resolve_base_and_merge_base(repo, None, evil_ref),
        lambda: _resolve_merge_base(repo, evil_ref, "HEAD", fail_loudly=True),
        lambda: _resolve_merge_base(repo, "main", evil_ref, fail_loudly=True),
        lambda: _get_files_versions_batch(repo, ["src/billing/service.py"], base_ref=evil_ref, head_ref="HEAD"),
        lambda: _get_files_versions_batch(repo, ["src/billing/service.py"], base_ref="main", head_ref=evil_ref),
        lambda: _get_files_versions_batch(repo, ["src/billing/service.py"], merge_base=evil_ref, head_ref="HEAD"),
    ):
        with pytest.raises(GitResolutionError):
            fn_call()
    assert not pwn_file.exists()

    # Optional helpers return None/False/default cleanly on unsafe refs
    assert _git_commit_count(repo, evil_ref) is None
    assert _query_merge_base(repo, evil_ref, "HEAD") is None
    assert _resolve_merge_base(repo, evil_ref, "HEAD", fail_loudly=False) is None
    assert _materialize_head_snapshot(repo, repo, eidos_dir, "eidos", evil_ref) is None
    assert _head_tree_has_symlink(repo, evil_ref, "", "docs") is False
    assert _load_head_commit_config(repo, repo, "eidos", evil_ref).drift.warn_only is False

    # Branch name literally "docs" colliding with existing directory "docs/" must never fail as ambiguous
    _git(repo, "checkout", "-qb", "docs")
    (repo / "docs" / "guide.md").write_text("# Guide v2\n", encoding="utf-8")
    _git(repo, "add", "docs/guide.md")
    _git(repo, "commit", "-qm", "update docs on docs branch")

    assert _git_commit_count(repo, "docs") == 2
    diff_files = get_git_diff_files(repo, base_ref="main", head_ref="docs")
    assert diff_files == ["docs/guide.md"]
    drift_res = detect_drift(repo, base_ref="main", head_ref="docs", eidos_dir=eidos_dir, uncommitted=False)
    assert drift_res.is_clean is True
    assert drift_res.drift_detected is False


def test_commit_range_snapshot_export_ignore_sqlite_backup_and_gitattributes(tmp_path: Path) -> None:
    """H1, H2, L8, M20: Preserve export-ignore/export-subst, WAL backup, check-attr --source, and exact symlink checks."""
    outside = tmp_path / "outside_secret"
    outside.mkdir(parents=True, exist_ok=True)
    (outside / "secret.txt").write_text("top-secret\n", encoding="utf-8")

    repo = tmp_path / "snap_repo"
    eidos_dir = _write_governed_billing_repo(repo)
    (repo / "docs" / "portal_out").mkdir(parents=True, exist_ok=True)
    (repo / "docs" / "portal_out" / "index.html").write_text("<html></html>\n", encoding="utf-8")
    (repo / "docs" / "sibling_sym").symlink_to("portal_out")
    (repo / "nested").mkdir(parents=True, exist_ok=True)
    (repo / "nested" / "escape_sym").symlink_to(outside / "secret.txt")
    # Multi-hop symlink chain (a_link -> d1/d2/z_link/../../secret.txt + d1/d2/z_link -> ../..) & ELOOP cycle
    (repo / "d1" / "d2").mkdir(parents=True, exist_ok=True)
    (repo / "d1" / "d2" / "keep.txt").write_text("ok\n", encoding="utf-8")
    (repo / "a_link").symlink_to("d1/d2/z_link/../../outside_secret/secret.txt")
    (repo / "d1" / "d2" / "z_link").symlink_to("../..")
    (repo / "cyc_a").symlink_to("cyc_b")
    (repo / "cyc_b").symlink_to("cyc_a")
    (repo / ".gitattributes").write_text(
        "tests/ export-ignore\n"
        "eidos/ export-ignore\n"
        "src/billing/service.py export-subst\n"
        "src/generated/** linguist-generated\n"
        "src/vendor/** linguist-vendored\n",
        encoding="utf-8",
    )
    (eidos_dir / CONFIG_FILENAME).write_text(
        "version: 1\ndrift:\n  strict: true\nportal:\n  build:\n    out_dir: docs/portal_out\n",
        encoding="utf-8",
    )

    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "baseline with export-ignore and gitattributes")

    # Add a 160000 gitlink entry in a feature branch + generated/vendored unmapped code files
    _git(repo, "checkout", "-qb", "feat")
    head_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    _git(repo, "update-index", "--add", "--cacheinfo", f"160000,{head_sha},vendor_submod")
    (repo / "src" / "generated").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "generated" / " types.pb.py").write_text("class GenMsg:\n    pass\n", encoding="utf-8")
    (repo / "src" / "vendor").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "vendor" / "sdk.py").write_text("def vendored():\n    return 1\n", encoding="utf-8")
    _git(repo, "add", "src/generated", "src/vendor")
    _git(repo, "commit", "-qm", "add generated/vendored files and submodule gitlink")

    # Populate a live WAL-mode index.db with an open writer frame before materializing snapshot
    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    try:
        sync_index(idx, force=True)
        cache_db = eidos_dir / ".cache" / "index.db"
        assert cache_db.is_file()
        wal_conn = sqlite3.connect(cache_db)
        try:
            wal_conn.execute("PRAGMA journal_mode=WAL;")
            wal_conn.execute("CREATE TABLE IF NOT EXISTS _wal_probe (v TEXT);")
            wal_conn.execute("INSERT INTO _wal_probe (v) VALUES ('committed_in_wal');")
            wal_conn.commit()

            snap_tmp = _materialize_head_snapshot(repo, repo, eidos_dir, "eidos", "feat")
            assert snap_tmp is not None
            try:
                snap_root = Path(snap_tmp.name)
                # H2: export-ignore'd tests/ and eidos/ MUST exist, and export-subst MUST NOT expand $Format:%H$!
                assert (snap_root / "tests" / "test_billing.py").is_file()
                assert (snap_root / "eidos" / "system.md").is_file()
                assert "$Format:%H$" in (snap_root / "src" / "billing" / "service.py").read_text(encoding="utf-8")
                # Safe internal symlink preserved; outside-pointing symlink neutralized; gitlink dir created
                assert (snap_root / "docs" / "sibling_sym").is_symlink()
                assert os.readlink(snap_root / "docs" / "sibling_sym") == "portal_out"
                assert (snap_root / "nested" / "escape_sym").is_symlink()
                assert os.readlink(snap_root / "nested" / "escape_sym") == "__eidos_outside_symlink__"
                # Multi-hop escape & ELOOP symlinks are neutralized as dangling symlinks inside snap_root
                # so downstream lstat / S_ISLNK containment checks still detect them and fail closed.
                assert (snap_root / "a_link").is_symlink()
                assert os.readlink(snap_root / "a_link") == "__eidos_outside_symlink__"
                assert (snap_root / "cyc_a").is_symlink()
                assert (snap_root / "cyc_b").is_symlink()
                assert os.readlink(snap_root / "cyc_a") == "__eidos_outside_symlink__"
                assert os.readlink(snap_root / "cyc_b") == "__eidos_outside_symlink__"
                assert (snap_root / "a_link").resolve().is_relative_to(snap_root.resolve())
                assert (snap_root / "cyc_a").resolve().is_relative_to(snap_root.resolve())
                assert (snap_root / "cyc_b").resolve().is_relative_to(snap_root.resolve())
                assert (snap_root / "vendor_submod").is_dir()
                # L8: WAL-backed SQLite database copied cleanly via online backup with mtime = -1.0
                snap_db = snap_root / "eidos" / ".cache" / "index.db"
                assert snap_db.is_file()
                with contextlib.closing(sqlite3.connect(snap_db)) as sconn:
                    assert sconn.execute("SELECT v FROM _wal_probe;").fetchone() == ("committed_in_wal",)
                    mtimes = {r[0] for r in sconn.execute("SELECT DISTINCT mtime FROM indexed_files;").fetchall()}
                    assert mtimes == {-1.0}
            finally:
                snap_tmp.cleanup()
        finally:
            wal_conn.close()
    finally:
        idx.close()

    # M20: Sibling symlink docs/sibling_sym does NOT poison portal.build.out_dir: docs/portal_out
    assert _head_tree_has_symlink(repo, "feat", "", "docs/portal_out") is False
    assert _head_tree_has_symlink(repo, "feat", "", "docs/sibling_sym") is True
    assert _head_tree_has_symlink(repo, "feat", "", "docs/bad\npath") is False
    loaded_head_cfg = _load_head_commit_config(repo, repo, "eidos", "feat")
    assert loaded_head_cfg.drift.strict is True
    assert loaded_head_cfg.portal.build.out_dir == "docs/portal_out"
    assert _load_head_commit_config(repo, repo, "bad\neidos", "feat").drift.strict is False

    # Subproject path pointing to a regular blob instead of a tree returns None cleanly without leaking temp dirs
    blob_sub = repo / "docs" / "portal_out" / "index.html"
    assert _materialize_head_snapshot(repo, blob_sub, blob_sub, "eidos", "feat") is None

    # Direct symlink containment helper guards (traversal, symlinked parent, existing dest, and tar outside-symlink placeholder)
    import io
    import tarfile

    sym_sandbox = (tmp_path / "sym_sandbox").resolve()
    sym_sandbox.mkdir(parents=True, exist_ok=True)
    _materialize_snapshot_symlink(repo, "deadbeef", "../escape", sym_sandbox)
    assert list(sym_sandbox.iterdir()) == []
    (sym_sandbox / "parent_sym").symlink_to(outside)
    _materialize_snapshot_symlink(repo, "deadbeef", "parent_sym/child", sym_sandbox)
    assert not (outside / "child").exists()
    (sym_sandbox / "existing.txt").write_text("keep\n", encoding="utf-8")
    _materialize_snapshot_symlink(repo, "deadbeef", "existing.txt", sym_sandbox)
    assert (sym_sandbox / "existing.txt").read_text(encoding="utf-8") == "keep\n"
    import subprocess as _sp

    bs_sha = (
        _sp.run(
            ["git", "hash-object", "-w", "--stdin"],
            cwd=repo,
            input=b"\\Users\\Public\\secret.txt",
            capture_output=True,
            check=True,
        )
        .stdout.decode("utf-8")
        .strip()
    )
    drv_sha = (
        _sp.run(
            ["git", "hash-object", "-w", "--stdin"],
            cwd=repo,
            input=b"C:secret.txt",
            capture_output=True,
            check=True,
        )
        .stdout.decode("utf-8")
        .strip()
    )
    _materialize_snapshot_symlink(repo, bs_sha, "win_root_rel", sym_sandbox)
    _materialize_snapshot_symlink(repo, drv_sha, "win_drive_rel", sym_sandbox)
    assert os.readlink(sym_sandbox / "win_root_rel") == "__eidos_outside_symlink__"
    assert os.readlink(sym_sandbox / "win_drive_rel") == "__eidos_outside_symlink__"

    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w") as tw:
        ti = tarfile.TarInfo("sub/outside_ref")
        ti.type = tarfile.SYMTYPE
        ti.linkname = "/etc/hosts"
        tw.addfile(ti)
    tar_buf.seek(0)
    with tarfile.open(fileobj=tar_buf, mode="r") as tr:
        _safe_extract_member(tr, tr.getmembers()[0], sym_sandbox, sym_sandbox)
    assert os.readlink(sym_sandbox / "sub" / "outside_ref") == "__eidos_outside_symlink__"

    # H1 + H2 end-to-end: commit-range detect_drift stays 100% clean (tests/ preserved AND generated/vendored filtered!)
    res = detect_drift(repo, base_ref="main", head_ref="feat", eidos_dir=eidos_dir, uncommitted=False)
    assert res.classification.code_files == []
    assert res.uncovered_invariants == []
    assert res.drift_detected is False
    assert res.is_clean is True


def test_subproject_blob_prefix_non_head_base_resolution_and_space_filenames(tmp_path: Path) -> None:
    """H3, H4, L7: Unconditional subproject prefix in batch_read_git_blobs, non-HEAD auto base-ref, and space paths."""
    mono = tmp_path / "mono"
    # Subproject is at <mono>/app AND has internal folder <mono>/app/app/main.py!
    sub_root = mono / "app"
    sub_eidos = _write_governed_billing_repo(sub_root)
    (sub_root / "app").mkdir(parents=True, exist_ok=True)
    (sub_root / "app" / "main.py").write_text("SUBPROJECT_INNER = True\n", encoding="utf-8")
    (sub_root / "src" / "billing" / " spaced module .py").write_text("SPACED = 1\n", encoding="utf-8")
    (mono / ".gitattributes").write_text("app/src/gen/** linguist-generated\n", encoding="utf-8")
    (sub_root / "src" / "gen").mkdir(parents=True, exist_ok=True)
    (sub_root / "src" / "gen" / "auto.py").write_text("AUTO = 1\n", encoding="utf-8")

    _git(mono, "init", "-q", "-b", "main")
    _git(mono, "add", ".")
    _git(mono, "commit", "-qm", "c1")

    # Commit c2 on main (modifying subproject app/main.py + memory file)
    (sub_root / "app" / "main.py").write_text("SUBPROJECT_INNER = 'v2'\n", encoding="utf-8")
    (sub_eidos / "memory").mkdir(parents=True, exist_ok=True)
    (sub_eidos / "memory" / "mem-billing-note-1234.md").write_text(
        "---\ntype: agent/memory\nid: MEM-BILLING-NOTE-1234\ntitle: Note\ncategory: gotcha\nstatus: active\n"
        "summary: Billing note\ntargets:\n  entities: [CMP-BILLING]\nverified_at: '2026-12-01'\n---\n# Note\n",
        encoding="utf-8",
    )
    _git(mono, "add", ".")
    _git(mono, "commit", "-qm", "c2 on main")
    main_sha = _git(mono, "rev-parse", "main").stdout.strip()
    main_parent_sha = _git(mono, "rev-parse", "main~1").stdout.strip()

    # Branch feature off c2 with c3 (touching spaced filename)
    _git(mono, "checkout", "-qb", "feature")
    (sub_root / "src" / "billing" / " spaced module .py").write_text("SPACED = 2\n", encoding="utf-8")
    _git(mono, "add", ".")
    _git(mono, "commit", "-qm", "c3 on feature")

    # H3: batch_read_git_blobs prepends rel_prefix="app" even when rel starts with "app/" -> reads app/app/main.py!
    # Also rejects embedded \n / \r / \x00 and leading '-' refs without desynchronizing valid entries.
    blobs = batch_read_git_blobs(
        sub_root,
        [
            ("HEAD", "bad\nHEAD:app/app/main.py"),
            ("-bad-ref", "app/app/main.py"),
            ("HEAD", "bad\x00path.py"),
            ("HEAD", "app/main.py"),
        ],
    )
    assert blobs[("HEAD", "bad\nHEAD:app/app/main.py")] is None
    assert blobs[("-bad-ref", "app/app/main.py")] is None
    assert blobs[("HEAD", "bad\x00path.py")] is None
    assert blobs[("HEAD", "app/main.py")] == "SUBPROJECT_INNER = 'v2'\n"

    # Subproject is_generated_or_vendored with git_repo_root + source_ref
    gen_set = is_generated_or_vendored(
        tmp_path,
        ["src/gen/auto.py", "app/main.py", "bad\x00.py"],
        git_repo_root=sub_root,
        source_ref="HEAD",
    )
    assert gen_set == {"src/gen/auto.py"}
    assert is_generated_or_vendored(tmp_path, ["src/gen/auto.py"], git_repo_root=sub_root, source_ref="-bad") == set()

    # Git < 2.40 fallback when `git check-attr --source=...` exits 129 must isolate to source_ref (ignore working tree)
    real_subproc_run = subprocess.run
    orig_gitattr_text = (mono / ".gitattributes").read_text(encoding="utf-8")

    def _git_pre_240_check_attr(cmd: list[str], *a: Any, **kw: Any) -> Any:
        if isinstance(cmd, list) and "check-attr" in cmd and any(str(x).startswith("--source=") for x in cmd):
            return subprocess.CompletedProcess(cmd, 129, stdout="", stderr="error: unknown option `source=HEAD'\n")
        return real_subproc_run(cmd, *a, **kw)

    try:
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(project_mod.subprocess, "run", _git_pre_240_check_attr)
            (mono / ".gitattributes").write_text("app/app/main.py linguist-generated\n", encoding="utf-8")
            gen_fallback = is_generated_or_vendored(
                tmp_path,
                ["src/gen/auto.py", "app/main.py"],
                git_repo_root=sub_root,
                source_ref="HEAD",
            )
            assert gen_fallback == {"src/gen/auto.py"}
    finally:
        (mono / ".gitattributes").write_text(orig_gitattr_text, encoding="utf-8")

    # H4 Scenario B: Checked out on feature, querying head_ref="main" resolves "main~1" (NOT empty main..main!)
    assert _resolve_base_ref(sub_root, None, head_ref="main") == "main~1"
    b_ref_b, mb_b, fell_b = _resolve_base_and_merge_base(sub_root, None, "main")
    assert b_ref_b == "main~1"
    assert mb_b == main_parent_sha
    assert fell_b is False

    # H4 Scenario A: Checked out on main, querying head_ref="feature" resolves "main" (c2), NOT "HEAD~1" (c1)!
    _git(mono, "checkout", "-q", "main")
    assert _resolve_base_ref(sub_root, None, head_ref="feature") == "main"
    b_ref_a, mb_a, fell_a = _resolve_base_and_merge_base(sub_root, None, "feature")
    assert b_ref_a == "main"
    assert mb_a == main_sha
    assert fell_a is False

    # L7: Spaced filename preserved in NUL-delimited diff & _scope_git_paths_to_subproject; memory_files in total_changed
    feat_diff = get_git_diff_files(sub_root, base_ref="main", head_ref="feature")
    assert feat_diff == ["src/billing/ spaced module .py"]
    assert _scope_git_paths_to_subproject(["app/ leading.py\n"], sub_root, mono, ()) == [" leading.py"]

    cls_mem = classify_changed_files(
        ["eidos/memory/mem-billing-note-1234.md", "src/billing/service.py"],
        repo_root=sub_root,
        eidos_dir=sub_eidos,
    )
    assert len(cls_mem.memory_files) == 1
    assert cls_mem.total_changed == 2


def test_consumers_constructors_kotlin_swift_and_wildcard_barrels(tmp_path: Path) -> None:
    """H5 + M27b: Detect untouched constructor/dunder, Kotlin/Swift simple_identifier, and wildcard barrel consumers."""
    repo = tmp_path / "consumers_repo"
    eidos_dir = _write_governed_billing_repo(repo)
    (repo / "src" / "api").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "kt").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "swift").mkdir(parents=True, exist_ok=True)

    # Python target module with PaymentClient.__init__ + AlphaService + BetaService
    old_client_py = (
        "class PaymentClient:\n"
        "    def __init__(self, key: str) -> None:\n"
        "        self.key = key\n\n\n"
        "def alpha_helper(x: int) -> int:\n"
        "    return x\n\n\n"
        "def beta_helper(y: int) -> int:\n"
        "    return y\n"
    )
    new_client_py = (
        "class PaymentClient:\n"
        "    def __init__(self, key: str, timeout: int) -> None:\n"
        "        self.key = key\n"
        "        self.timeout = timeout\n\n\n"
        "def alpha_helper(x: int, extra: int = 0) -> int:\n"
        "    return x + extra\n\n\n"
        "def beta_helper(y: int, scale: int = 1) -> int:\n"
        "    return y * scale\n"
    )
    (repo / "src" / "billing" / "client.py").write_text(new_client_py, encoding="utf-8")
    # Wildcard barrel that ALSO mentions alpha_helper explicitly (M27b)
    (repo / "src" / "billing" / "__init__.py").write_text(
        "from .client import *\n\n__all__ = ['alpha_helper', 'beta_helper', 'PaymentClient']\n",
        encoding="utf-8",
    )
    # Direct constructor caller + comment-only non-caller + 2-hop wildcard barrel caller of beta_helper
    (repo / "src" / "api" / "checkout.py").write_text(
        "from src.billing.client import PaymentClient\n\n\n"
        "def run_checkout() -> PaymentClient:\n"
        "    return PaymentClient('live_key')\n",
        encoding="utf-8",
    )
    (repo / "src" / "api" / "comment_only.py").write_text(
        "import src.billing.client\n\n# Only mentions PaymentClient in comment\nDOC = 'PaymentClient'\n",
        encoding="utf-8",
    )
    (repo / "src" / "api" / "barrel_consumer.py").write_text(
        "from src.billing import beta_helper\n\n\ndef compute() -> int:\n    return beta_helper(5)\n",
        encoding="utf-8",
    )

    # Kotlin namespace consumer using simple_identifier (H5b) + Kotlin comment-only non-consumer
    old_tax_kt = "package acme.tax\n\nfun calculateTax(cents: Int): Int {\n    return cents / 10\n}\n"
    new_tax_kt = "package acme.tax\n\nfun calculateTax(cents: Int, rate: Int): Int {\n    return cents * rate\n}\n"
    (repo / "src" / "kt" / "Tax.kt").write_text(new_tax_kt, encoding="utf-8")
    (repo / "src" / "kt" / "Order.kt").write_text(
        "package acme.order\n\nimport acme.tax.*\n\nfun total(): Int {\n    return calculateTax(100)\n}\n",
        encoding="utf-8",
    )
    (repo / "src" / "kt" / "Note.kt").write_text(
        'package acme.order\n\nimport acme.tax.*\n\nfun note(): Int {\n    // calculateTax only in comment\n    val s = "calculateTax"\n    return 0\n}\n',
        encoding="utf-8",
    )

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    try:
        sync_index(idx, force=True)
        versions: dict[str, tuple[str | None, str | None]] = {
            "src/billing/client.py": (old_client_py, new_client_py),
            "src/kt/Tax.kt": (old_tax_kt, new_tax_kt),
        }
        smap = _SymbolMapCache(versions)
        symbol_diffs = {cf: smap.diff(cf) for cf in versions}
        consumers = find_untouched_consumers(
            idx=idx,
            code_files=list(versions.keys()),
            versions=versions,
            smap=smap,
            symbol_diffs=symbol_diffs,
            all_changed_files=list(versions.keys()),
        )
        # Also verify safe fallback when idx.root is None on a minimal index stub
        from types import SimpleNamespace

        idx_stub = SimpleNamespace(
            root=None,
            _ensure_synced=lambda: None,
            _get_connection=idx._get_connection,
        )
        fallback_consumers = find_untouched_consumers(
            idx=idx_stub,
            code_files=["src/billing/client.py"],
            versions={"src/billing/client.py": (old_client_py, new_client_py)},
            smap=smap,
            symbol_diffs={"src/billing/client.py": symbol_diffs["src/billing/client.py"]},
            all_changed_files=["src/billing/client.py"],
        )
        assert any(c["file"] == "src/api/checkout.py" for c in fallback_consumers)
    finally:
        idx.close()

    by_file = {c["file"]: c for c in consumers}
    assert "src/api/checkout.py" in by_file
    assert "PaymentClient.__init__" in by_file["src/api/checkout.py"]["symbols"]
    assert "src/api/comment_only.py" not in by_file

    # M27b: beta_helper consumer through wildcard barrel MUST be detected even though barrel also named alpha_helper
    assert "src/api/barrel_consumer.py" in by_file
    assert "beta_helper" in by_file["src/api/barrel_consumer.py"]["symbols"]
    assert by_file["src/api/barrel_consumer.py"]["via"] == "src/billing/__init__.py"

    # H5b: Kotlin simple_identifier caller detected, comment/string-only Kotlin file suppressed
    assert "src/kt/Order.kt" in by_file
    assert "calculateTax" in by_file["src/kt/Order.kt"]["symbols"]
    assert "src/kt/Note.kt" not in by_file


def test_invariants_package_paths_and_ts_comment_describe_stripping(tmp_path: Path) -> None:
    """M25 + M26: Pass package_paths in test cache discovery and strip TS skipped/describe blocks comment-safely."""
    repo = tmp_path / "inv_repo"
    eidos_dir = _write_governed_billing_repo(repo)
    # Declare custom container source_path 'packages/pay' outside 'src/'
    (eidos_dir / "architecture" / "containers" / "pay.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-PAY\n"
        "title: Pay Package\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: TypeScript\n"
        "source_path: packages/pay\n"
        "domain: DOM-PAYMENTS\n"
        "invariants:\n"
        "  - id: INV-2026-010\n"  # eidos:fixture
        "    rule: Active test after apostrophe comment in test.skip must be preserved\n"
        "    test_binding: tests/apostrophe.test.ts\n"
        "  - id: INV-2026-011\n"  # eidos:fixture
        "    rule: Bare describe suite title without active test reference must not satisfy coverage\n"
        "    test_binding: tests/apostrophe.test.ts\n"
        "---\n"
        "# Container: Pay Package\n",
        encoding="utf-8",
    )
    # Non-test source file named test_helper.py directly under packages/pay (not inside tests/)
    # When package_paths=['packages/pay', 'src'] is honored, is_under_src=True so packages/pay/test_helper.py is NOT a test!
    (repo / "packages" / "pay").mkdir(parents=True, exist_ok=True)
    (repo / "packages" / "pay" / "test_helper.py").write_text("def helper() -> int:\n    return 1\n", encoding="utf-8")

    ts_test_content = (
        '// Reminder: never commit test.skip("foo in PRs!\n'
        "const note = 'avoid test.skip(\"bar';\n"
        "/* Suite header comment */\n"
        'describe("INV-2026-011", () => {\n'  # eidos:fixture
        '  test.skip("skipped case", () => {\n'
        "    // don't run until v2\n"
        "    /* it's still disabled */\n"
        "    expect(false).toBe(true);\n"
        "  });\n"
        '  describe.skip("INV-2026-011 skipped suite", () => {\n'  # eidos:fixture
        '    test("nested inside skipped suite", () => {\n'
        "      // INV-2026-011\n"  # eidos:fixture
        "    });\n"
        "  });\n"
        "  test(`active\npayment check`, () => {\n"
        "    // INV-2026-010\n"  # eidos:fixture
        "    expect(note).toBeTruthy();\n"
        "  });\n"
        "});\n"
    )
    (repo / "tests" / "apostrophe.test.ts").write_text(ts_test_content, encoding="utf-8")

    # Unclosed string with many backslash escapes must scan in O(n) linear time without backtracking
    redos_ts = "test('unclosed" + ("\\x" * 45) + '\ntest("real", () => { /* INV-2026-010 */ });\n'  # eidos:fixture
    t_ts = time.perf_counter()
    assert "INV-2026-010" in _strip_ts_disabled_and_suite_calls(redos_ts)  # eidos:fixture
    assert (time.perf_counter() - t_ts) < 2.0

    stripped = _strip_ts_disabled_and_suite_calls(ts_test_content)
    assert "INV-2026-010" in stripped  # eidos:fixture
    assert "INV-2026-011" not in stripped  # eidos:fixture

    # Check non-Git test cache discovery first, then Git-tracked discovery (M25)
    non_git_cache = _load_or_update_test_binding_cache(repo, eidos_dir=eidos_dir)
    assert "packages/pay/test_helper.py" not in non_git_cache
    assert set(non_git_cache.keys()) == set(collect_polyglot_test_files(repo, eidos_dir=eidos_dir).keys())

    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "init inv repo")
    git_cache = _load_or_update_test_binding_cache(repo, eidos_dir=eidos_dir)
    assert "packages/pay/test_helper.py" not in git_cache
    assert set(git_cache.keys()) == set(collect_polyglot_test_files(repo, eidos_dir=eidos_dir).keys())

    traces = {t.invariant_id: t for t in extract_invariants_and_verify(eidos_dir, repo, cached_tests=git_cache)}
    assert traces["INV-2026-010"].has_test_coverage is True  # eidos:fixture
    assert traces["INV-2026-011"].has_test_coverage is False  # eidos:fixture


def test_workspace_globs_brackets_probes_subproject_cache_and_config_anchoring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """H19b, M21, M22, M23, M24, M27a, M28a, L6, L9a: Workspace globbing, subproject cache, config anchoring, and drift helpers."""
    # H19b: Literal [id] dynamic route paths and trailing-slash directory prefixes match before globbing
    assert match_path_pattern("app/users/[id]/page.tsx", "app/users/[id]/page.tsx") > 2000
    assert match_path_pattern("app/users/[id]/page.tsx", "app/users/[id]") > 500
    assert match_path_pattern("app/users/[id]", "app/users/[id]/") > 500
    assert match_path_pattern("app/users/[id]/page.tsx", "app/users/[id]/**") > 500
    assert match_path_pattern("src/app/users/[id]/page.tsx", "src/app/users/[id]/*.tsx") > 500
    assert match_path_pattern("src/app/[[...slug]]/page.tsx", "src/app/[[...slug]]/*.tsx") > 500
    assert match_path_pattern("src/app/[id]/route.ts", "src/app/[id]/{page,route}.{ts,tsx}") > 500
    assert match_path_pattern("src/a&b.ts", "src/[a&&b]?.ts") == 0
    assert match_path_pattern("src/&x.ts", "src/[a&&b]?.ts") > 0
    # Real character classes still match when path is not literal [12]
    assert match_path_pattern("src/v1/api.ts", "src/v[12]/api.ts") > 500
    assert match_path_pattern("src/v2/sub/api.ts", "src/v[12]/**") > 500

    # M21: Segment-bounded ** and slash-safe negated [!...] character classes
    assert match_path_pattern("src/index.ts", "src/**.ts") > 0
    assert match_path_pattern("src/nested/index.ts", "src/**.ts") > 0
    assert match_path_pattern("src.ts", "src/**.ts") == 0

    assert match_path_pattern("src/foo/bar.py", "src/foo**/bar.py") > 0
    assert match_path_pattern("src/foobar/bar.py", "src/foo**/bar.py") > 0
    assert match_path_pattern("src/foo/deep/bar.py", "src/foo**/bar.py") > 0
    assert match_path_pattern("src/foobar.py", "src/foo**/bar.py") == 0

    assert match_path_pattern("src/ab.py", "src/[!x]b.py") > 0
    assert match_path_pattern("src/xb.py", "src/[!x]b.py") == 0
    assert match_path_pattern("src/a/b.py", "src/a[!x]b.py") == 0
    assert match_path_pattern("src/ab.py", "src/[!a-z]b.py") == 0
    assert match_path_pattern("src/1b.py", "src/[!a-z]b.py") > 0
    assert match_path_pattern("src/-b.py", "src/[!-]b.py") == 0
    assert match_path_pattern("src/ab.py", "src/[!-]b.py") > 0
    assert match_path_pattern("src/-b.py", "src/[!-z]b.py") == 0
    assert match_path_pattern("src/zb.py", "src/[!-z]b.py") == 0
    assert match_path_pattern("src/ab.py", "src/[!-z]b.py") > 0
    assert match_path_pattern("src/ab.py", "src/[!]]b.py") > 0
    assert match_path_pattern("src/]b.py", "src/[!]]b.py") == 0

    # M23: Clean disjoint probes never falsely prune __internal__ or *eidos* directories
    assert _is_dir_excluded_by_patterns("__internal__", ["**/__*", "**/*_*", "**/*eidos*"]) is False
    assert _is_dir_excluded_by_patterns("__internal__", ["__internal__/**"]) is True
    assert _is_dir_excluded_by_patterns("build", ["build/**"]) is True

    # M22: Depth >= 2 subproject creation, marker removal leaving empty eidos/, .gitignore edits, and thread safety
    clear_subproject_roots_cache()
    mono = tmp_path / "mono_cache"
    (mono / "services" / "billing").mkdir(parents=True)
    _git(mono, "init", "-q", "-b", "main")
    assert discover_nested_subproject_roots(mono) == []

    # Create depth-2 subproject inside pre-existing services/billing/ without clearing cache manually
    sub_eidos = mono / "services" / "billing" / "eidos"
    sub_eidos.mkdir()
    (sub_eidos / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-BILL\ntitle: Bill\nstatus: active\n---\n# Bill\n",
        encoding="utf-8",
    )
    assert discover_nested_subproject_roots(mono) == [(mono / "services" / "billing").resolve()]

    # Remove marker leaving empty services/billing/eidos/ -> immediately invalidated
    (sub_eidos / "system.md").unlink()
    assert discover_nested_subproject_roots(mono) == []

    # Restore marker, then ignore via .gitignore -> immediately pruned, then unignore -> rediscovered
    (sub_eidos / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-BILL\ntitle: Bill\nstatus: active\n---\n# Bill\n",
        encoding="utf-8",
    )
    assert discover_nested_subproject_roots(mono) == [(mono / "services" / "billing").resolve()]
    (mono / ".gitignore").write_text("services/billing/\n", encoding="utf-8")
    assert discover_nested_subproject_roots(mono) == []
    gi_mtime_ns = (mono / ".gitignore").stat().st_mtime_ns
    (mono / ".gitignore").write_text("", encoding="utf-8")
    # Pin mtime_ns to simulate coarse filesystem clock granularity (Linux < 6.13 / Docker / Windows NTFS)
    os.utime(mono / ".gitignore", ns=(gi_mtime_ns, gi_mtime_ns))
    assert discover_nested_subproject_roots(mono) == [(mono / "services" / "billing").resolve()]

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: discover_nested_subproject_roots(mono), range(16)))
    assert all(r == [(mono / "services" / "billing").resolve()] for r in results)

    # M24: Relative eidos_dir anchored to repo_root (not Path.cwd()) in load_project and config loader
    other_cwd = tmp_path / "unrelated_cwd"
    other_cwd.mkdir()
    target_repo = tmp_path / "anchored_repo"
    init_repository(target_repo, title="Anchored")
    (target_repo / "eidos" / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  strict: true\n", encoding="utf-8")
    monkeypatch.chdir(other_cwd)
    proj = load_project(repo_root=target_repo, eidos_dir=Path("eidos"))
    assert proj.eidos_dir == (target_repo / "eidos").resolve()
    assert proj.repo_config.drift.strict is True
    assert (
        find_config_file(eidos_dir=Path("eidos"), repo_root=target_repo)
        == (target_repo / "eidos" / CONFIG_FILENAME).resolve()
    )
    assert load_repo_config(eidos_dir=Path("eidos"), repo_root=target_repo, env={}).drift.strict is True

    # M27a: declares_at_base honors brace-glob source_path patterns
    base_spec = (
        "---\ntype: tech/component\nid: CMP-BILLING\ntitle: Billing\ncontainer: CNT-API\n"
        "status: active\nsource_path: src/{billing,invoicing}/*.py\n---\n# Billing\n"
    )
    insp = _SpecDiffInspector(
        target_repo,
        None,
        "HEAD",
        True,
        versions_fn=lambda _s: (base_spec, base_spec + "\nUpdated.\n"),
    )
    assert insp.declares_at_base("eidos/architecture/components/billing.md", "src/billing/ledger.py") is True

    # M28a + L6: drift uses capped expand_brace_globs, single-backslash SQLite replace, and relative archive check
    assert drift_mod.expand_brace_globs is project_mod.expand_brace_globs
    assert len(expand_brace_globs("{a,b}{c,d}{e,f}{g,h}{i,j}{k,l}{m,n}{o,p}{q,r}")) == 256

    # Repo cloned inside an ancestor folder named 'archive' still surfaces ready_to_apply_deltas
    archive_parent_repo = tmp_path / "archive" / "service_checkout"
    arch_eidos = _write_governed_billing_repo(archive_parent_repo)
    (arch_eidos / "deltas").mkdir(parents=True, exist_ok=True)
    _git(archive_parent_repo, "init", "-q", "-b", "main")
    _git(archive_parent_repo, "add", ".")
    _git(archive_parent_repo, "commit", "-qm", "base")
    base_sha = _git(archive_parent_repo, "rev-parse", "HEAD").stdout.strip()

    # Fulfill a spec edit on CMP-BILLING and declare an approved SpecDelta for it
    (arch_eidos / "architecture" / "components" / "billing.md").write_text(
        (arch_eidos / "architecture" / "components" / "billing.md").read_text(encoding="utf-8")
        + "\nSupports instant settlement.\n",
        encoding="utf-8",
    )
    (arch_eidos / "deltas" / "dlt-2026-010-settlement.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-010-SETTLEMENT\n"
        "title: Instant Settlement\n"
        "status: approved\n"
        f"vcs:\n  branch: main\n  base_commit: {base_sha}\n"
        "intent:\n"
        "  kind: feature\n"
        "  motivation: Add instant settlement\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CMP-BILLING\n"
        "    details: Document settlement\n"
        "    expect:\n"
        "      body:\n"
        "        contains:\n"
        "          - instant settlement\n"
        "---\n"
        "# SpecDelta: Instant Settlement\n",
        encoding="utf-8",
    )
    # Also verify find_affected_memories matches Windows backslash file_path rows in SQLite
    # while skipping readme.md and archived memory entries
    (arch_eidos / "memory").mkdir(parents=True, exist_ok=True)
    (arch_eidos / "memory" / "readme.md").write_text("# Memory Index\n", encoding="utf-8")
    (arch_eidos / "memory" / "mem-archived-0002.md").write_text(
        "---\ntype: agent/memory\nid: MEM-ARCHIVED-0002\ntitle: Old\ncategory: gotcha\nstatus: archived\n"
        "summary: Old\ntargets:\n  entities: [CMP-BILLING]\nverified_at: '2026-12-01'\n---\n# Old\n",
        encoding="utf-8",
    )
    (arch_eidos / "memory" / "mem-win-path-0001.md").write_text(
        "---\ntype: agent/memory\nid: MEM-WIN-PATH-0001\ntitle: Win Path\ncategory: gotcha\nstatus: active\n"
        "summary: Backslash check\ntargets:\n  entities: [CMP-BILLING]\n  paths: ['src/{billing,invoicing}/*.py']\n"
        "verified_at: '2026-12-01'\n---\n# Win\n",
        encoding="utf-8",
    )
    arch_idx = ArchitecturalIndex(repo_root=archive_parent_repo, eidos_dir=arch_eidos)
    try:
        sync_index(arch_idx, force=True)
        conn = arch_idx._get_connection()
        conn.execute(
            "UPDATE entities SET file_path = 'eidos\\architecture\\components\\billing.md' WHERE id = 'CMP-BILLING';"
        )
        conn.commit()
        aff_mems = find_affected_memories(
            eval_root=archive_parent_repo,
            eval_eidos=arch_eidos,
            changed_non_memory_paths=["eidos/architecture/components/billing.md", "src/billing/service.py"],
            touched_components=[],
            idx=arch_idx,
        )
        assert [m["id"] for m in aff_mems] == ["MEM-WIN-PATH-0001"]
        assert "src/billing/service.py" in aff_mems[0]["matched_paths"]
    finally:
        arch_idx.close()

    # Also place an archived delta under eidos/deltas/archive/ to verify relative 'archive' filtering still skips it
    (arch_eidos / "deltas" / "archive").mkdir(parents=True, exist_ok=True)
    (arch_eidos / "deltas" / "archive" / "dlt-2026-009-old.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-009-OLD\n"
        "title: Old Archived\n"
        "status: approved\n"
        f"vcs:\n  branch: main\n  base_commit: {base_sha}\n"
        "intent:\n"
        "  kind: feature\n"
        "  motivation: Archived check\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CMP-BILLING\n"
        "    details: Old\n"
        "---\n"
        "# SpecDelta: Old Archived\n",
        encoding="utf-8",
    )
    arch_drift = detect_drift(archive_parent_repo, eidos_dir=arch_eidos, uncommitted=True)
    assert [d["id"] for d in arch_drift.ready_to_apply_deltas] == ["DLT-2026-010-SETTLEMENT"]

    # Commit the path-targeted open SpecDelta in archive_parent_repo and verify commit-range ready_to_apply_deltas too
    (arch_eidos / "deltas" / "dlt-2026-010-settlement.md").write_text(
        (arch_eidos / "deltas" / "dlt-2026-010-settlement.md")
        .read_text(encoding="utf-8")
        .replace("target: CMP-BILLING", "target: eidos/architecture/components/billing.md"),
        encoding="utf-8",
    )
    _git(archive_parent_repo, "add", ".")
    _git(archive_parent_repo, "commit", "-qm", "commit delta in archive parent repo")
    arch_cr_drift = detect_drift(
        archive_parent_repo,
        base_ref="HEAD~1",
        head_ref="HEAD",
        eidos_dir=arch_eidos,
        uncommitted=False,
    )
    assert [d["id"] for d in arch_cr_drift.ready_to_apply_deltas] == ["DLT-2026-010-SETTLEMENT"]

    # L9a: Single-pass template substitution never mutates placeholder tokens inside earlier context values
    raw_unrendered = render_spec_template("delta")
    assert "{heading}" in raw_unrendered
    rendered = render_spec_template(
        "delta",
        heading="Preserve {motivation} token",
        motivation="Actual motivation text",
    )
    assert "# SpecDelta: Preserve {motivation} token" in rendered
    assert "Actual motivation text" in rendered


def test_inv_vcs_drift_and_workspace_hardening(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify INV-VCS-DRIFT-AND-WORKSPACE-HARDENING across Git ref safety, snapshots, consumers, invariants, and globs."""
    test_git_ref_validation_and_ambiguous_branch_names(tmp_path / "p1")
    test_commit_range_snapshot_export_ignore_sqlite_backup_and_gitattributes(tmp_path / "p2")
    test_subproject_blob_prefix_non_head_base_resolution_and_space_filenames(tmp_path / "p3")
    test_consumers_constructors_kotlin_swift_and_wildcard_barrels(tmp_path / "p4")
    test_invariants_package_paths_and_ts_comment_describe_stripping(tmp_path / "p5")
    test_workspace_globs_brackets_probes_subproject_cache_and_config_anchoring(tmp_path / "p6", monkeypatch)


# ===========================================================================
# Section 3: Active-Entity SQL Views, Boundary Enforcement & Graph Guardrails
# ===========================================================================

# ---------------------------------------------------------------------------
# VCS-1: Active-entity contract/consumer/provider enforcement in boundary_validator.py
# ---------------------------------------------------------------------------


def test_vcs1_retired_and_inactive_entities_never_authorize_boundaries(tmp_path: Path) -> None:
    """VCS-1: retired/deprecated/archived/superseded/rejected CTR-* or CMP-* must never bypass enforce_declared_containers."""
    repo = tmp_path / "vcs1_repo"
    _init_git_repo(repo)
    eidos = repo / "eidos"

    _write(
        eidos / "system.md",
        "---\ntype: product/system\nid: SYS-VCS1\ntitle: VCS1 System\nstatus: active\n---\n# Sys\n",
    )
    _write(
        eidos / "personas" / "dev.md",
        "---\ntype: product/persona\nid: PER-DEV\ntitle: Dev\nstatus: active\nrole_type: human_engineer\n---\n# Dev\n",
    )
    _write(
        eidos / "architecture" / "system-architecture.md",
        "---\ntype: tech/architecture\nid: ARCH-SYS\ntitle: Arch\nstatus: active\n"
        "c4_context:\n  actors: [PER-DEV]\n  external_systems: []\n"
        "import_boundaries:\n  enforce_declared_containers: true\n---\n# Arch\n",
    )
    ctr_path = _write(
        eidos / "architecture" / "contracts" / "legacy.md",
        "---\ntype: tech/contract\nid: CTR-LEGACY\ntitle: Legacy Contract\nstatus: retired\n"
        "protocol: internal_api\ncontainer: CNT-B\n---\n# Legacy\n",
    )
    _write(
        eidos / "architecture" / "containers" / "a.md",
        "---\ntype: tech/container\nid: CNT-A\ntitle: Container A\nstatus: active\ncontainer_type: library\n"
        "runtime: Python 3.12\nsource_path: src/a\ncontracts:\n  provides: []\n  consumes: [CTR-LEGACY]\n---\n"
        "# Container A\n\n## Public Surface\n* `call_secret`\n",
    )
    _write(
        eidos / "architecture" / "containers" / "b.md",
        "---\ntype: tech/container\nid: CNT-B\ntitle: Container B\nstatus: active\ncontainer_type: library\n"
        "runtime: Python 3.12\nsource_path: src/b\ncontracts:\n  provides: [CTR-LEGACY]\n  consumes: []\n---\n"
        "# Container B\n\n## Public Surface\n* `secret_fn`\n",
    )
    _write(repo / "src" / "b" / "secret.py", "def secret_fn() -> int:\n    return 42\n")
    _write(
        repo / "src" / "a" / "caller.py",
        "from src.b.secret import secret_fn\n\ndef call_secret() -> int:\n    return secret_fn()\n",
    )

    for inactive_status in ("retired", "deprecated", "archived", "superseded", "rejected"):
        ctr_path.write_text(
            f"---\ntype: tech/contract\nid: CTR-LEGACY\ntitle: Legacy Contract\nstatus: {inactive_status}\n"
            "protocol: internal_api\ncontainer: CNT-B\n---\n# Legacy\n",
            encoding="utf-8",
        )
        val_rep = SpecValidator().validate_directory(eidos)
        violations, _ = evaluate_import_boundaries(eidos, repo_root=repo, documents=val_rep.documents)
        assert any(
            v["source"] == "CNT-A" and v["target"] == "CNT-B" and v["rule"] == "ARCH-SYS.enforce_declared_containers"
            for v in violations
        ), f"Expected boundary violation for status={inactive_status!r}, got {violations}"

    # Retired/archived consumer CMP-* pointing to an ACTIVE contract must also fail to authorize CNT-A -> CNT-B
    ctr_path.write_text(
        "---\ntype: tech/contract\nid: CTR-LEGACY\ntitle: Active Contract\nstatus: active\n"
        "protocol: internal_api\ncontainer: CNT-B\n---\n# Active\n",
        encoding="utf-8",
    )
    _write(
        eidos / "architecture" / "containers" / "a.md",
        "---\ntype: tech/container\nid: CNT-A\ntitle: Container A\nstatus: active\ncontainer_type: library\n"
        "runtime: Python 3.12\nsource_path: src/a\n---\n# Container A\n\n## Public Surface\n* `call_secret`\n",
    )
    _write(
        eidos / "architecture" / "components" / "a-retired.md",
        "---\ntype: tech/component\nid: CMP-A-OLD\ntitle: Retired A Consumer\ncontainer: CNT-A\n"
        "status: archived\nsource_path: src/a/caller.py\ncontracts:\n  provides: []\n  consumes: [CTR-LEGACY]\n---\n"
        "# Retired\n",
    )
    val_rep_cmp = SpecValidator().validate_directory(eidos)
    violations_cmp, _ = evaluate_import_boundaries(eidos, repo_root=repo, documents=val_rep_cmp.documents)
    assert any(v["source"] == "CNT-A" and v["target"] == "CNT-B" for v in violations_cmp)

    # Control: active contract + active container consumer authorizes the cross-container import
    (eidos / "architecture" / "components" / "a-retired.md").unlink()
    _write(
        eidos / "architecture" / "containers" / "a.md",
        "---\ntype: tech/container\nid: CNT-A\ntitle: Container A\nstatus: active\ncontainer_type: library\n"
        "runtime: Python 3.12\nsource_path: src/a\ncontracts:\n  provides: []\n  consumes: [CTR-LEGACY]\n---\n"
        "# Container A\n\n## Public Surface\n* `call_secret`\n",
    )
    val_rep_ok = SpecValidator().validate_directory(eidos)
    violations_ok, _ = evaluate_import_boundaries(eidos, repo_root=repo, documents=val_rep_ok.documents)
    assert violations_ok == []

    # validate_import_boundary_declarations ignores archived/superseded/rejected container tiers
    _write(
        eidos / "architecture" / "containers" / "arch-tier.md",
        "---\ntype: tech/container\nid: CNT-ARCHIVED\ntitle: Archived\nstatus: archived\ncontainer_type: library\n"
        "runtime: Python 3.12\nsource_path: src/b\ntier: phantom_tier\n---\n# Archived\n",
    )
    _write(
        eidos / "architecture" / "system-architecture.md",
        "---\ntype: tech/architecture\nid: ARCH-SYS\ntitle: Arch\nstatus: active\n"
        "c4_context:\n  actors: [PER-DEV]\n  external_systems: []\n"
        "import_boundaries:\n  tier_rules:\n    phantom_tier:\n      deny: [core]\n---\n# Arch\n",
    )
    rep_decl = SpecValidator().validate_directory(eidos)
    validate_import_boundary_declarations(rep_decl, eidos, lambda p, **_: str(p))
    assert any("unresolved tier 'phantom_tier'" in err for errs in rep_decl.schema_errors.values() for err in errs)


# ---------------------------------------------------------------------------
# VCS-2: Active-only k-hop traversal & drift in both directions
# ---------------------------------------------------------------------------


def test_vcs2_active_k_hop_and_drift_both_directions(tmp_path: Path) -> None:
    """VCS-2: retired CTR-* cannot suppress drift, and retired CLT-*/DS-* cannot trigger false design drift."""
    repo = tmp_path / "vcs2_repo"
    _init_git_repo(repo)
    eidos = repo / "eidos"

    _write(
        eidos / "system.md",
        "---\ntype: product/system\nid: SYS-UI\ntitle: UI System\nstatus: active\narchetypes: [web_app]\n---\n# UI System\n",
    )
    _write(
        eidos / "architecture" / "contracts" / "retired-ctr.md",
        "---\ntype: tech/contract\nid: CTR-RETIRED\ntitle: Retired Contract\nstatus: retired\n"
        "protocol: rest_http\ncontainer: CNT-WEB\n---\n# Retired Contract\n",
    )
    _write(
        eidos / "architecture" / "containers" / "web.md",
        "---\ntype: tech/container\nid: CNT-WEB\ntitle: Web App\nstatus: active\ncontainer_type: web_app\n"
        "runtime: React 19\nsource_path: src\n---\n# Web\n\n## Public Surface\n* `ButtonProps`, `Button`\n",
    )
    cmp_ui = _write(
        eidos / "architecture" / "components" / "ui.md",
        "---\ntype: tech/component\nid: CMP-UI\ntitle: UI Components\ncontainer: CNT-WEB\nstatus: active\n"
        "source_path: src/Button.tsx\n---\n"
        "# UI Components\n\n## Public Surface\n* `ButtonProps`, `Button`\n",
    )
    _write(eidos / "design" / "systems" / "tokens.json", '{"color": {"primary": {"$value": "#000"}}}\n')
    _write(
        eidos / "design" / "systems" / "ds-old.md",
        "---\ntype: design/system\nid: DS-OLD\ntitle: Retired Design System\nstatus: retired\n"
        "tokens:\n  spec_format: w3c_dtcg\n  manifest: tokens.json\n---\n# DS Old\n",
    )
    _write(
        eidos / "design" / "clients" / "clt-old.md",
        "---\ntype: design/client\nid: CLT-OLD\ntitle: Retired Web Client\nstatus: retired\n"
        "platform: web\ncontainer: CNT-WEB\ndesign_system: DS-OLD\n---\n# CLT Old\n",
    )
    btn_file = _write(
        repo / "src" / "Button.tsx",
        "export interface ButtonProps {\n  label: string;\n}\n\n"
        "export function Button(props: ButtonProps) {\n  return <button>{props.label}</button>;\n}\n",
    )
    _commit_all(repo, "initial ui")

    idx = get_architectural_index(repo_root=repo, eidos_dir=eidos)
    idx.sync(force=True)
    conn = idx._get_connection()

    # execute_k_hop_traversal defaults to active_only=True (excludes retired CTR-RETIRED, CLT-OLD, DS-OLD)
    active_ids = {n["id"] for n in execute_k_hop_traversal(conn, "CMP-UI", max_depth=2)}
    assert "CTR-RETIRED" not in active_ids
    assert "CLT-OLD" not in active_ids
    assert "DS-OLD" not in active_ids
    # Explicit active_only=False opt-in includes retired neighbors
    all_ids = {n["id"] for n in execute_k_hop_traversal(conn, "CMP-UI", max_depth=2, active_only=False)}
    assert {"CTR-RETIRED", "CLT-OLD"} <= all_ids

    # Direction (a): breaking src/Button.tsx + editing ONLY retired CTR-RETIRED MUST detect drift!
    btn_file.write_text(
        "export interface ButtonProps {\n  label: string;\n  disabled?: boolean;\n}\n\n"
        "export function Button(props: ButtonProps) {\n  return <button disabled={props.disabled}>{props.label}</button>;\n}\n",
        encoding="utf-8",
    )
    (eidos / "architecture" / "contracts" / "retired-ctr.md").write_text(
        "---\ntype: tech/contract\nid: CTR-RETIRED\ntitle: Retired Contract\nstatus: retired\n"
        "protocol: rest_http\ncontainer: CNT-WEB\n---\n# Retired Contract\n\nUpdated notes for ButtonProps.\n",
        encoding="utf-8",
    )
    res_a = detect_drift(repo, eidos_dir=eidos, uncommitted=True)
    assert res_a.drift_detected is True
    assert res_a.is_clean is False

    # Direction (b): updating active CMP-UI MUST pass cleanly without demanding retired CLT-OLD / DS-OLD updates!
    _git(repo, "checkout", "--", "eidos/architecture/contracts/retired-ctr.md")
    cmp_ui.write_text(
        "---\ntype: tech/component\nid: CMP-UI\ntitle: UI Components\ncontainer: CNT-WEB\nstatus: active\n"
        "source_path: src/Button.tsx\n---\n"
        "# UI Components\n\nSupports optional `disabled` flag on `ButtonProps`.\n\n"
        "## Public Surface\n* `ButtonProps`, `Button`\n",
        encoding="utf-8",
    )
    res_b = detect_drift(repo, eidos_dir=eidos, uncommitted=True)
    assert res_b.drift_detected is False, res_b.remediation_suggestions
    assert res_b.is_clean is True, res_b.validation_report
    assert res_b.remediation_suggestions == []

    # Direct unit defense-in-depth on _collect_1hop_spec_targets, _resolve_bound_design_ids, _collect_design_subgraph
    fake_idx = SimpleNamespace(
        resolve_symbol_or_path=lambda _cf: [
            {"type": "tech/component", "entity_id": "CMP-RET", "file_path": "eidos/ret.md", "status": "retired"},
            {"type": "design/client", "entity_id": "CLT-RET", "file_path": "eidos/clt.md", "status": "retired"},
        ],
        get_k_hop_neighborhood=lambda oid, **_: [
            {"id": oid, "type": "tech/component", "status": "active", "data": {"container": "CNT-OLD"}},
            {"id": "CNT-OLD", "type": "tech/container", "status": "retired", "file_path": "eidos/cnt-old.md"},
            {"id": "CTR-RET", "type": "tech/contract", "status": "retired", "file_path": "eidos/ctr-ret.md"},
            {"id": "CLT-RET", "type": "design/client", "status": "retired", "file_path": "eidos/clt-ret.md"},
        ],
    )
    a_paths, a_ids = _collect_1hop_spec_targets(fake_idx, "src/Button.tsx", "CMP-UI", "eidos/ui.md")
    assert "ctr-ret" not in a_ids and "eidos/ctr-ret.md" not in a_paths
    assert _resolve_bound_design_ids(fake_idx, "src/Button.tsx", {"CMP-UI"}) == set()
    d_paths, d_ids = _collect_design_subgraph(
        [{"id": "DS-OLD", "type": "design/system", "status": "retired", "file_path": "eidos/ds-old.md"}],
        {"DS-OLD"},
    )
    assert d_paths == set() and d_ids == set()


# ---------------------------------------------------------------------------
# VCS-3: active_entities / active_invariants view parity & corrupt JSON resilience
# ---------------------------------------------------------------------------


def test_vcs3_fts_and_semantic_active_views_and_corrupt_json_resilience() -> None:
    """VCS-3: active_only FTS & semantic queries match active_invariants view and survive broken data_json."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        ensure_cache_schema(conn)
        inv_old = "INV-OLD-001"  # eidos:fixture
        inv_live = "INV-LIVE-001"  # eidos:fixture
        entities = [
            ("CMP-LIVE", "tech/component", "Live Billing Engine", "active", "DOM-BILL", "eidos/live.md", "{}"),
            ("CMP-OLD", "tech/component", "Old Billing Engine", " retired ", "DOM-BILL", "eidos/old.md", "{}"),
            (
                inv_old,
                "invariant",
                "Billing invoice checksum rule",
                "active",
                "DOM-BILL",
                "eidos/old.md",
                "{}",  # missing $.source_id, linked only via file_path to retired CMP-OLD
            ),
            (
                inv_live,
                "invariant",
                "Live billing checksum rule",
                "active",
                "DOM-BILL",
                "eidos/live.md",
                "{broken",  # corrupt JSON on an active invariant
            ),
        ]
        conn.executemany(
            "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) VALUES (?, ?, ?, ?, ?, ?, ?);",
            entities,
        )
        for eid, _t, title, _st, _dom, _fp, _dj in entities:
            conn.execute(
                "INSERT INTO specs_fts (entity_id, title, jtbd_or_rule, body_text, keywords, symbols) VALUES (?, ?, ?, ?, ?, ?);",
                (eid, title, title, "billing invoice checksum", eid, ""),
            )
            conn.execute(
                "INSERT INTO spec_embeddings (entity_id, content_sha256, model_id, embedding) VALUES (?, ?, ?, ?);",
                (eid, f"sha-{eid}", "test-model", pack_embedding_f32([1.0, 0.0, 0.0, 0.0])),
            )
        conn.commit()

        q_vec = pack_embedding_f32([1.0, 0.0, 0.0, 0.0])

        # (a) Views present: missing source_id invariant under retired file_path is excluded; broken JSON survives!
        view_invs = {r["id"] for r in conn.execute("SELECT id FROM active_invariants;").fetchall()}
        assert view_invs == {inv_live}

        fts_ids = {r["id"] for r in execute_fts_query(conn, "Billing", use_semantic=False, active_only=True)}
        assert fts_ids == {"CMP-LIVE", inv_live}

        sem_ids = {
            r["id"]
            for r in query_semantic_embeddings(conn, q_vec, model_id="test-model", tau_min=0.1, active_only=True)
        }
        assert sem_ids == {"CMP-LIVE", inv_live}

        # (b) Corrupt inv_old.data_json too: never throws OperationalError or wipes CMP-LIVE
        conn.execute("UPDATE entities SET data_json = '{broken' WHERE id = ?;", (inv_old,))
        conn.commit()
        fts_broken = {r["id"] for r in execute_fts_query(conn, "Billing", use_semantic=False, active_only=True)}
        assert fts_broken == {"CMP-LIVE", inv_live}
        sem_broken = {
            r["id"]
            for r in query_semantic_embeddings(conn, q_vec, model_id="test-model", tau_min=0.1, active_only=True)
        }
        assert sem_broken == {"CMP-LIVE", inv_live}

        # (c) Legacy DB fallback (views dropped): exact parity without views!
        conn.execute("DROP VIEW active_entities;")
        conn.execute("DROP VIEW active_invariants;")
        conn.commit()
        fts_fallback = {r["id"] for r in execute_fts_query(conn, "Billing", use_semantic=False, active_only=True)}
        assert fts_fallback == {"CMP-LIVE", inv_live}
        sem_fallback = {
            r["id"]
            for r in query_semantic_embeddings(conn, q_vec, model_id="test-model", tau_min=0.1, active_only=True)
        }
        assert sem_fallback == {"CMP-LIVE", inv_live}
        _, br_fallback = compute_delta_impact_in_db(conn, [{"target": "CMP-LIVE", "operation": "modify"}])
        assert "CMP-OLD" not in br_fallback.get("impacted_components", [])
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# VCS-10: compute_delta_impact_in_db, get_living_specs_catalog, recommend_invariants
# ---------------------------------------------------------------------------


def test_vcs10_delta_impact_catalog_and_recommendations_exclude_inactive(tmp_path: Path) -> None:
    """VCS-10: retired entities and invariants never leak into delta blast_radius, living catalog, or recommendations."""
    repo = tmp_path / "vcs10_repo"
    _init_git_repo(repo)
    eidos = repo / "eidos"
    inv_live = "INV-LIVE-001"  # eidos:fixture
    inv_leg = "INV-LEG-001"  # eidos:fixture

    _write(eidos / "system.md", "---\ntype: product/system\nid: SYS-V10\ntitle: Sys\nstatus: active\n---\n# Sys\n")
    _write(
        eidos / "architecture" / "contracts" / "core.md",
        "---\ntype: tech/contract\nid: CTR-CORE\ntitle: Core API\nstatus: active\nprotocol: internal_api\ncontainer: CNT-CORE\n---\n# Core API\n",
    )
    _write(
        eidos / "architecture" / "containers" / "core.md",
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\ncontainer_type: library\n"
        "runtime: Python 3.12\nsource_path: src/core\ncontracts:\n  provides: [CTR-CORE]\n  consumes: []\n"
        f"invariants:\n  - id: {inv_live}\n    rule: Ledger settlement checksum must match expected hash\n"
        "    test_binding: tests/test_ledger.py::test_settlement_checksum\n---\n# Core\n",
    )
    _write(
        eidos / "architecture" / "containers" / "consumer.md",
        "---\ntype: tech/container\nid: CNT-CONSUMER\ntitle: Consumer\nstatus: active\ncontainer_type: service\n"
        "runtime: Python 3.12\nsource_path: src/consumer\ncontracts:\n  provides: []\n  consumes: [CTR-CORE]\n---\n# Consumer\n",
    )
    _write(
        eidos / "architecture" / "containers" / "legacy.md",
        "---\ntype: tech/container\nid: CNT-LEGACY\ntitle: Legacy Consumer\nstatus: retired\ncontainer_type: service\n"
        "runtime: Python 3.12\nsource_path: src/legacy\ncontracts:\n  provides: []\n  consumes: [CTR-CORE]\n"
        f"invariants:\n  - id: {inv_leg}\n    rule: Ledger settlement checksum legacy rule\n"
        "    test_binding: tests/test_legacy.py::test_legacy_checksum\n---\n# Legacy\n",
    )
    _write(
        eidos / "policies" / "old-pol.md",
        "---\ntype: product/policy\nid: POL-OLD\ntitle: Old Policy\nstatus: deprecated\ncategory: governance\nseverity: blocking\n---\n# Old\n",
    )
    _write(repo / "src" / "core" / "app.py", "def run() -> int:\n    return 1\n")

    idx = get_architectural_index(repo_root=repo, eidos_dir=eidos)
    idx.sync(force=True)
    conn = idx._get_connection()

    _, blast = compute_delta_impact_in_db(conn, [{"target": "CTR-CORE", "operation": "modify"}])
    assert "CNT-CORE" in blast.get("impacted_containers", [])
    assert "CNT-CONSUMER" in blast.get("impacted_containers", [])
    assert "CNT-LEGACY" not in blast.get("impacted_containers", [])
    assert inv_leg not in blast.get("invariants_to_enforce", [])

    catalog = get_living_specs_catalog(eidos, repo_root=repo)
    comp_ids = {c["id"] for c in catalog["components"]}
    pol_ids = {p["id"] for p in catalog["policies"]}
    assert {"CNT-CORE", "CNT-CONSUMER"} <= comp_ids
    assert "CNT-LEGACY" not in comp_ids
    assert "POL-OLD" not in pol_ids

    catalog_all = get_living_specs_catalog(eidos, repo_root=repo, include_inactive=True)
    assert "CNT-LEGACY" in {c["id"] for c in catalog_all["components"]}
    assert "POL-OLD" in {p["id"] for p in catalog_all["policies"]}

    recs = recommend_invariants_for_unbound_tests(
        idx,
        unbound_tests=["tests/test_ledger.py::test_ledger_settlement_checksum"],
        top_k=5,
        use_semantic=False,
    )
    rec_ids = [r["id"] for r in recs["tests/test_ledger.py::test_ledger_settlement_checksum"]]
    assert inv_live in rec_ids
    assert inv_leg not in rec_ids


# ---------------------------------------------------------------------------
# Mini-Refactor #3 AST / Regex Guardrail
# ---------------------------------------------------------------------------


def test_mini_refactor_3_ast_guardrail_active_entity_views_and_json_valid() -> None:
    """INV-ACTIVE-ENTITY-SQL-VIEW-GUARDRAIL: governed graph/validator modules never hardcode ('deprecated', 'retired') or unguarded json_extract."""
    targets = [
        REPO_ROOT / "src/eidos/core/spec/boundary_validator.py",
        REPO_ROOT / "src/eidos/core/index/graph/fts_query.py",
        REPO_ROOT / "src/eidos/core/index/semantic/__init__.py",
        REPO_ROOT / "src/eidos/core/index/graph/traversal_impact.py",
    ]
    partial_inactive = {"deprecated", "retired"}
    full_inactive = set(INACTIVE_ENTITY_STATUSES)

    for path in targets:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Tuple, ast.Set, ast.List)):
                str_elts = {e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)}
                assert str_elts != partial_inactive, f"{path}:{node.lineno} hardcodes ('deprecated', 'retired')"
                assert str_elts != full_inactive, f"{path}:{node.lineno} duplicates INACTIVE_ENTITY_STATUSES literal"
            if isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name):
                        assert tgt.id != "_INACTIVE_STATUS_SQL", (
                            f"{path}:{node.lineno} re-introduces hand-rolled _INACTIVE_STATUS_SQL"
                        )
        # Every json_extract(...) reference in SQL strings must be paired with json_valid(...) on the same line/expr
        for lineno, line in enumerate(source.splitlines(), start=1):
            if "json_extract(" in line:
                assert "json_valid(" in line, f"{path}:{lineno} uses raw json_extract without json_valid guard"

    # Confirm canonical SQLite views are wired into boundary_validator.py and fts_query.py
    bv_src = (REPO_ROOT / "src/eidos/core/spec/boundary_validator.py").read_text(encoding="utf-8")
    assert "active_entities" in bv_src and "is_active_entity_status" in bv_src
    fts_src = (REPO_ROOT / "src/eidos/core/index/graph/fts_query.py").read_text(encoding="utf-8")
    assert "active_entities" in fts_src and "active_invariants" in fts_src
    assert not re.search(r"""\(['"]deprecated['"],\s*['"]retired['"]\)""", bv_src)


# ---------------------------------------------------------------------------
# VCS-5: Sibling class method must not mask removed top-level function
# ---------------------------------------------------------------------------


def test_vcs5_sibling_method_does_not_mask_removed_top_level_function(tmp_path: Path) -> None:
    """VCS-5: deleting top-level execute_order in src/a.py still flags stale_removed_symbol despite BackgroundWorker.execute_order."""
    repo = tmp_path / "vcs5_repo"
    _init_git_repo(repo)
    eidos = repo / "eidos"

    _write(eidos / "system.md", "---\ntype: product/system\nid: SYS-V5\ntitle: Sys\nstatus: active\n---\n# Sys\n")
    _write(
        eidos / "architecture" / "containers" / "app.md",
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\ncontainer_type: service\n"
        "runtime: Python 3.12\nsource_path: src\n---\n# App\n",
    )
    cmp_app = _write(
        eidos / "architecture" / "components" / "app.md",
        "---\ntype: tech/component\nid: CMP-APP\ntitle: App Core\ncontainer: CNT-APP\nstatus: active\n"
        "source_path: src/**\n---\n# App Core\n\n## Public Surface\n* `execute_order()` in `src/a.py`\n"
        "* `BackgroundWorker.execute_order()` in `src/b.py`\n",
    )
    file_a = _write(
        repo / "src" / "a.py",
        "def execute_order(order_id: int) -> int:\n    return order_id\n\ndef keep_fn() -> int:\n    return 1\n",
    )
    _write(
        repo / "src" / "b.py",
        "class BackgroundWorker:\n    def execute_order(self) -> int:\n        return 0\n",
    )
    _commit_all(repo, "initial")

    # Delete top-level execute_order from src/a.py, make unrelated prose edit to cmp-app.md keeping `execute_order()`
    file_a.write_text("def keep_fn() -> int:\n    return 1\n", encoding="utf-8")
    cmp_app.write_text(
        cmp_app.read_text(encoding="utf-8") + "\nAdditional background notes.\n",
        encoding="utf-8",
    )
    res = detect_drift(repo, eidos_dir=eidos, uncommitted=True)
    assert res.drift_detected is True
    assert any(r["rule"] == "stale_removed_symbol" and r["file"] == "src/a.py" for r in res.trivially_covered_files)

    # Direct unit test: same-class method relocation IS filtered; top-level relocation IS filtered; unrelated class method is NOT
    smap = _SymbolMapCache(
        {
            "src/a.py": (
                "def execute_order():\n    pass\nclass Worker:\n    def run(self):\n        pass\n",
                "",
            ),
            "src/b.py": (
                "",
                "class Other:\n    def execute_order(self):\n        pass\n    def run(self):\n        pass\n",
            ),
        }
    )
    rem = _filter_sibling_relocated_symbols(
        ["execute_order", "Worker.run"],
        cf="src/a.py",
        cid="CMP-APP",
        all_comp_mappings=[("src/a.py", "CMP-APP", "eidos/app.md"), ("src/b.py", "CMP-APP", "eidos/app.md")],
        smap=smap,
    )
    assert rem == ["execute_order", "Worker.run"]

    smap_reloc = _SymbolMapCache(
        {
            "src/a.py": ("def execute_order():\n    pass\nclass Worker:\n    def run(self):\n        pass\n", ""),
            "src/b.py": ("", "def execute_order():\n    pass\nclass Worker:\n    def run(self):\n        pass\n"),
        }
    )
    rem_reloc = _filter_sibling_relocated_symbols(
        ["execute_order", "Worker.run"],
        cf="src/a.py",
        cid="CMP-APP",
        all_comp_mappings=[("src/a.py", "CMP-APP", "eidos/app.md"), ("src/b.py", "CMP-APP", "eidos/app.md")],
        smap=smap_reloc,
    )
    assert rem_reloc == []


# ---------------------------------------------------------------------------
# VCS-6: Private TS/JS named import must not propagate as a public barrel re-export
# ---------------------------------------------------------------------------


def test_vcs6_private_esm_named_import_not_treated_as_reexport(tmp_path: Path) -> None:
    """VCS-6: private `import { parseToken } from './helper'` in service.ts must not flag app.ts as consumer."""
    repo = tmp_path / "vcs6_repo"
    _init_git_repo(repo)
    eidos = repo / "eidos"

    _write(eidos / "system.md", "---\ntype: product/system\nid: SYS-V6\ntitle: Sys\nstatus: active\n---\n# Sys\n")
    _write(
        eidos / "architecture" / "containers" / "web.md",
        "---\ntype: tech/container\nid: CNT-WEB\ntitle: Web\nstatus: active\ncontainer_type: service\n"
        "runtime: TypeScript\nsource_path: src\n---\n# Web\n",
    )
    helper = _write(repo / "src" / "helper.ts", "export function parseToken(raw: string): string { return raw; }\n")
    _write(repo / "src" / "other.ts", "export function parseToken(raw: string): string { return raw.trim(); }\n")
    service = _write(
        repo / "src" / "service.ts",
        'import { parseToken } from "./helper";\n'
        "export function handleRequest(tok: string): string { return parseToken(tok); }\n",
    )
    _write(
        repo / "src" / "app.ts",
        'import * as svc from "./service";\n'
        'import { parseToken } from "./other";\n'
        "export function main(x: string): string { return svc.handleRequest(parseToken(x)); }\n",
    )
    _commit_all(repo, "initial ts")

    old_helper = helper.read_text(encoding="utf-8")
    new_helper = "export function parseToken(raw: string, strict: boolean): string { return strict ? raw : raw; }\n"
    helper.write_text(new_helper, encoding="utf-8")

    idx = get_architectural_index(repo_root=repo, eidos_dir=eidos)
    idx.sync(force=True)
    versions: dict[str, tuple[str | None, str | None]] = {"src/helper.ts": (old_helper, new_helper)}
    smap = _SymbolMapCache(versions, repo_root=repo)
    consumers = find_untouched_consumers(
        idx=idx,
        code_files=["src/helper.ts"],
        versions=versions,
        smap=smap,
        symbol_diffs={"src/helper.ts": smap.diff("src/helper.ts")},
        all_changed_files=["src/helper.ts"],
    )
    consumer_files = {c["file"] for c in consumers}
    assert "src/service.ts" in consumer_files
    assert "src/app.ts" not in consumer_files

    # Positive control: explicit re-export in service.ts DOES flag app.ts
    service.write_text(
        'export { parseToken } from "./helper";\nexport function handleRequest(tok: string): string { return tok; }\n',
        encoding="utf-8",
    )
    idx.sync(force=True)
    consumers_reexp = find_untouched_consumers(
        idx=idx,
        code_files=["src/helper.ts"],
        versions=versions,
        smap=smap,
        symbol_diffs={"src/helper.ts": smap.diff("src/helper.ts")},
        all_changed_files=["src/helper.ts"],
    )
    assert any(c["file"] == "src/app.ts" and c.get("via") == "src/service.ts" for c in consumers_reexp)


# ---------------------------------------------------------------------------
# VCS-7: Rust barrel propagation requires pub use (both wildcard and named)
# ---------------------------------------------------------------------------


def test_vcs7_rust_private_wildcard_and_private_use_do_not_leak(tmp_path: Path) -> None:
    """VCS-7: private `use ...::*` and private `use crate::internal::secret_calc` in lib.rs never leak to main.rs."""
    repo = tmp_path / "vcs7_repo"
    _init_git_repo(repo)
    eidos = repo / "eidos"

    _write(eidos / "system.md", "---\ntype: product/system\nid: SYS-V7\ntitle: Sys\nstatus: active\n---\n# Sys\n")
    _write(
        eidos / "architecture" / "containers" / "rs.md",
        "---\ntype: tech/container\nid: CNT-RS\ntitle: Rust Crate\nstatus: active\ncontainer_type: library\n"
        "runtime: Rust\nsource_path: src\n---\n# Rust\n",
    )
    _write(repo / "Cargo.toml", '[package]\nname = "demo"\nversion = "0.1.0"\n')
    internal = _write(
        repo / "src" / "internal.rs",
        "pub fn secret_calc(x: i32) -> i32 { x + 1 }\npub fn unused_helper(x: i32) -> i32 { x + 2 }\n",
    )
    _write(repo / "src" / "public_mod.rs", "pub fn public_api() -> i32 { 10 }\n")
    lib_rs = _write(
        repo / "src" / "lib.rs",
        "mod internal;\npub mod public_mod;\n"
        "use std::io::prelude::*;\n"
        "use crate::internal::secret_calc;\n"
        "pub fn public_entry() -> i32 { secret_calc(1) }\n",
    )
    _write(
        repo / "src" / "main.rs",
        "use demo::public_entry;\n"
        "fn secret_calc() -> i32 { 0 }\n"
        "fn unused_helper() -> i32 { 0 }\n"
        "fn main() { let _ = public_entry() + secret_calc() + unused_helper(); }\n",
    )
    _commit_all(repo, "initial rs")

    idx = get_architectural_index(repo_root=repo, eidos_dir=eidos)
    idx.sync(force=True)
    assert _is_wildcard_barrel(idx, "src/lib.rs") is False

    old_int = internal.read_text(encoding="utf-8")
    new_int = (
        "pub fn secret_calc(x: i32, y: i32) -> i32 { x + y }\npub fn unused_helper(x: i32, y: i32) -> i32 { x + y }\n"
    )
    internal.write_text(new_int, encoding="utf-8")
    versions: dict[str, tuple[str | None, str | None]] = {"src/internal.rs": (old_int, new_int)}
    smap = _SymbolMapCache(versions, repo_root=repo)

    consumers = find_untouched_consumers(
        idx=idx,
        code_files=["src/internal.rs"],
        versions=versions,
        smap=smap,
        symbol_diffs={"src/internal.rs": smap.diff("src/internal.rs")},
        all_changed_files=["src/internal.rs"],
    )
    assert not any(c["file"] == "src/main.rs" for c in consumers)

    # Even with an UNRELATED real `pub use public_mod::*;` and `pub(self) use crate::internal::*;`, internal.rs still does NOT leak!
    lib_rs.write_text(
        "mod internal;\npub mod public_mod;\n"
        "pub use crate::public_mod::*;\n"
        "pub(self) use crate::internal::*;\n"
        "use crate::internal::secret_calc;\n"
        "pub fn public_entry() -> i32 { secret_calc(1) }\n",
        encoding="utf-8",
    )
    idx.sync(force=True)
    assert _is_wildcard_barrel(idx, "src/lib.rs", target_file="src/public_mod.rs") is True
    assert _is_wildcard_barrel(idx, "src/lib.rs", target_file="src/internal.rs") is False
    consumers_unrelated_wc = find_untouched_consumers(
        idx=idx,
        code_files=["src/internal.rs"],
        versions=versions,
        smap=smap,
        symbol_diffs={"src/internal.rs": smap.diff("src/internal.rs")},
        all_changed_files=["src/internal.rs"],
    )
    assert not any(c["file"] == "src/main.rs" for c in consumers_unrelated_wc)

    # Positive: explicit `pub use crate::internal::secret_calc;` propagates ONLY secret_calc (never unused_helper)
    lib_rs.write_text(
        "mod internal;\npub use crate::internal::secret_calc;\npub use crate::internal::{secret_calc as calc_pub};\n",
        encoding="utf-8",
    )
    summary = _FileChangeSummary()
    summary.add_symbol("secret_calc", "secret_calc", "signature_changed")
    summary.add_symbol("unused_helper", "unused_helper", "signature_changed")
    prop = _resolve_barrel_propagated_symbols(
        idx=idx,
        idx_root=repo,
        mid_file="src/lib.rs",
        summary=summary,
        mid_binding=None,
        tokens_by_file={"src/lib.rs": {"secret_calc", "unused_helper"}},
        excluded_diff_files=set(),
        smap=None,
        py_rs_alias_cache={},
    )
    assert {p[:2] for p in prop} == {("secret_calc", "secret_calc"), ("secret_calc", "calc_pub")}

    # Nested scoped_use_list wildcard: `pub use crate::{public_mod::*};`
    lib_rs.write_text("pub mod public_mod;\npub use crate::{public_mod::*};\n", encoding="utf-8")
    assert _is_wildcard_barrel(idx, "src/lib.rs", target_file="src/public_mod.rs") is True


# ---------------------------------------------------------------------------
# VCS-8 (Mini-Refactor #4b): structural.py delegates wildcard expansion to consumers_barrels.py
# ---------------------------------------------------------------------------


def test_vcs8_structural_wildcard_expansion_delegates_py_rs_and_ts(tmp_path: Path) -> None:
    """VCS-8: Python relative `from .sub import *`, Rust `pub use sub::*;`, and TS path aliases expand identically."""
    root = tmp_path / "vcs8_repo"
    root.mkdir()

    # 1. Python relative wildcard refactor
    _write(root / "pkg" / "sub.py", "def compute_value(x: int) -> int:\n    return x * 2\n")
    py_old = "def compute_value(x: int) -> int:\n    return x * 2\n"
    py_new = "from .sub import *\n"
    smap_py = _SymbolMapCache({"pkg/__init__.py": (py_old, py_new), "pkg/sub.py": (None, py_old)}, repo_root=root)
    assert (
        _has_effective_structural_diff("pkg/__init__.py", smap_py, smap_py.diff("pkg/__init__.py"), repo_root=root)
        is False
    )

    # 2. Rust wildcard refactor
    _write(root / "rs" / "sub.rs", "pub fn compute_value(x: i32) -> i32 { x * 2 }\n")
    rs_old = "mod sub;\npub fn compute_value(x: i32) -> i32 { x * 2 }\n"
    rs_new = "mod sub;\npub use sub::*;\n"
    smap_rs = _SymbolMapCache(
        {"rs/lib.rs": (rs_old, rs_new), "rs/sub.rs": (None, "pub fn compute_value(x: i32) -> i32 { x * 2 }\n")},
        repo_root=root,
    )
    assert _has_effective_structural_diff("rs/lib.rs", smap_rs, smap_rs.diff("rs/lib.rs"), repo_root=root) is False

    # 3. TypeScript tsconfig path alias wildcard refactor
    _write(
        root / "tsconfig.json",
        '{"compilerOptions": {"baseUrl": ".", "paths": {"@app/*": ["src/*"]}}}\n',
    )
    ts_sub = "export function computeValue(x: number): number { return x * 2; }\n"
    _write(root / "src" / "sub.ts", ts_sub)
    ts_old = ts_sub
    ts_new = 'export * from "@app/sub";\n'
    smap_ts = _SymbolMapCache({"src/index.ts": (ts_old, ts_new), "src/sub.ts": (None, ts_sub)}, repo_root=root)
    assert (
        _has_effective_structural_diff("src/index.ts", smap_ts, smap_ts.diff("src/index.ts"), repo_root=root) is False
    )

    # Direct _expand_wildcard_reexports parity with by_spec output
    by_spec: dict[str, set[str]] = {}
    expanded_rs = _expand_wildcard_reexports("rs/lib.rs", {"sub::*"}, smap_rs, 1, repo_root=root, by_spec=by_spec)
    assert "compute_value" in expanded_rs
    assert by_spec.get("sub::*") == {"compute_value"}

    # Control: genuinely removing an un-re-exported symbol STILL returns True
    py_removed_old = "def compute_value(x: int) -> int:\n    return x\ndef dropped_fn() -> int:\n    return 0\n"
    smap_drop = _SymbolMapCache(
        {"pkg/__init__.py": (py_removed_old, py_new), "pkg/sub.py": (None, py_old)}, repo_root=root
    )
    assert (
        _has_effective_structural_diff("pkg/__init__.py", smap_drop, smap_drop.diff("pkg/__init__.py"), repo_root=root)
        is True
    )


# ---------------------------------------------------------------------------
# VCS-9: Explicit governed opt-ins under docs/ classify as code_files
# ---------------------------------------------------------------------------


def test_vcs9_docs_explicit_governed_opt_in_precedes_doc_classification() -> None:
    """VCS-9: docs/openapi.yaml opted in via structural_globs or owned_yaml_patterns classifies into code_files."""
    cfg = EidosConfig(drift=DriftConfig(structural_globs=("docs/openapi.yaml", "docs/theme.css")))
    cls = classify_changed_files(
        ["docs/openapi.yaml", "docs/guide.md", "docs/plain.yaml", "docs/theme.css", "docs/static.css"],
        repo_config=cfg,
        owned_yaml_patterns=("docs/openapi.yaml",),
    )
    assert cls.code_files == ["docs/openapi.yaml", "docs/theme.css"]
    assert cls.doc_files == ["docs/guide.md", "docs/plain.yaml", "docs/static.css"]

    # owned_yaml_patterns alone (without structural_globs) also classifies docs/openapi.yaml as code_files
    cls_owned = classify_changed_files(
        ["docs/openapi.yaml", "docs/guide.md"],
        repo_config=EidosConfig(),
        owned_yaml_patterns=("docs/openapi.yaml",),
    )
    assert cls_owned.code_files == ["docs/openapi.yaml"]
    assert cls_owned.doc_files == ["docs/guide.md"]

    # Broad structural_globs=("docs/**",) explicitly targeting docs/ promotes governed YAML while keeping .md in doc_files
    cls_broad = classify_changed_files(
        ["docs/openapi.yaml", "docs/guide.md"],
        repo_config=EidosConfig(drift=DriftConfig(structural_globs=("docs/**",))),
    )
    assert cls_broad.code_files == ["docs/openapi.yaml"]
    assert cls_broad.doc_files == ["docs/guide.md"]

    # Repo-wide **/*.yaml wildcard without explicit docs/ prefix still preserves INV-DRIFT-IAC-CONFIG-STRUCTURAL docs/** exclusion
    cls_repo_wide = classify_changed_files(
        ["docs/guide.yaml", "app/config.yaml"],
        repo_config=EidosConfig(drift=DriftConfig(structural_globs=("**/*.yaml",))),
    )
    assert cls_repo_wide.code_files == ["app/config.yaml"]
    assert cls_repo_wide.doc_files == ["docs/guide.yaml"]


# ---------------------------------------------------------------------------
# VCS-11: Qualified Parent.method / Parent::method filtering in find_references_in_db
# ---------------------------------------------------------------------------


def test_vcs11_find_references_qualified_parent_filtering(tmp_path: Path) -> None:
    """VCS-11: find_references_in_db('Alpha.process') excludes Beta().process() and keeps true Alpha callers."""
    repo = tmp_path / "vcs11_repo"
    _init_git_repo(repo)
    eidos = repo / "eidos"

    _write(eidos / "system.md", "---\ntype: product/system\nid: SYS-V11\ntitle: Sys\nstatus: active\n---\n# Sys\n")
    _write(
        eidos / "architecture" / "containers" / "core.md",
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\ncontainer_type: library\n"
        "runtime: Python 3.12\nsource_path: src\n---\n# Core\n",
    )
    _write(
        repo / "src" / "core" / "mod.py",
        "class Alpha:\n"
        "    def process(self) -> int:\n"
        "        return 1\n"
        "    def run_self(self) -> int:\n"
        "        return self.process()\n\n"
        "class Beta:\n"
        "    def process(self) -> int:\n"
        "        return 2\n"
        "    def run_beta(self) -> int:\n"
        "        return self.process()\n"
        "    def delegate_alpha(self) -> int:\n"
        "        return Alpha().process()\n",
    )
    _write(
        repo / "src" / "consumer" / "use_beta.py",
        "from src.core.mod import Beta\n\ndef invoke() -> int:\n    return Beta().process()\n",
    )
    _write(
        repo / "src" / "consumer" / "use_alpha.py",
        "from src.core.mod import Alpha\n\ndef invoke() -> int:\n    return Alpha().process()\n",
    )
    _write(
        repo / "src" / "consumer" / "use_alpha_static.py",
        "from src.core.mod import Alpha\n\ndef invoke_static() -> int:\n    return Alpha.process()\n",
    )
    _write(
        repo / "src" / "consumer" / "use_alpha.ts",
        'import { Alpha } from "../core/mod";\nexport function runAlpha() { return Alpha.process(); }\n',
    )
    _write(
        repo / "src" / "consumer" / "use_beta.ts",
        'import { Beta } from "../core/mod";\nexport function runBeta() { return new Beta().process(); }\n',
    )
    _write(
        repo / "tests" / "test_alpha.py",
        "from src.core.mod import Alpha\n\ndef test_alpha_process() -> None:\n    assert Alpha().process() == 1\n",
    )
    _commit_all(repo, "initial vcs11")

    idx = get_architectural_index(repo_root=repo, eidos_dir=eidos)
    idx.sync(force=True)
    conn = idx._get_connection()

    alpha_refs = find_references_in_db(conn, "Alpha.process", include_tests=True)
    alpha_sites = {(r["file"], r["caller_symbol"]) for r in alpha_refs}
    assert ("src/consumer/use_alpha.py", "invoke") in alpha_sites
    assert ("src/consumer/use_alpha_static.py", "invoke_static") in alpha_sites
    assert ("src/consumer/use_alpha.ts", "runAlpha") in alpha_sites
    assert ("src/core/mod.py", "Alpha.run_self") in alpha_sites
    assert ("src/core/mod.py", "Beta.delegate_alpha") in alpha_sites
    assert ("tests/test_alpha.py", "test_alpha_process") in alpha_sites
    assert all(r["file"] != "src/consumer/use_beta.py" for r in alpha_refs)
    assert all(r["file"] != "src/consumer/use_beta.ts" for r in alpha_refs)
    assert ("src/core/mod.py", "Beta.run_beta") not in alpha_sites

    # include_tests=False omits test_alpha.py
    alpha_no_tests = find_references_in_db(conn, "Alpha.process", include_tests=False)
    assert all(not r["is_test"] for r in alpha_no_tests)

    # Beta.process matches Beta callers and excludes Alpha callers
    beta_refs = find_references_in_db(conn, "Beta.process", include_tests=True)
    beta_files = {r["file"] for r in beta_refs}
    assert "src/consumer/use_beta.py" in beta_files
    assert "src/consumer/use_beta.ts" in beta_files
    assert "src/consumer/use_alpha.py" not in beta_files
    assert "src/consumer/use_alpha.ts" not in beta_files

    # In-memory synthetic DB: direct qualified match, PHP namespace suffix, and post-filter limit enforcement
    mem = sqlite3.connect(":memory:")
    mem.row_factory = sqlite3.Row
    try:
        ensure_cache_schema(mem)
        mem.executemany(
            "INSERT INTO symbol_references (source_file, entity_id, caller_symbol, referenced_symbol, ref_kind, line_num, is_test) "
            "VALUES (?, ?, ?, ?, ?, ?, ?);",
            [
                ("src/a_beta1.py", "CMP-1", "f", "process", "call", 1, 0),
                ("src/a_beta2.py", "CMP-1", "f", "process", "call", 2, 0),
                ("src/z_alpha.php", "CMP-2", "run", "Svc\\Alpha::process", "call", 10, 0),
                ("src/z_same.py", "CMP-2", "top_fn", "process", "call", 5, 0),
            ],
        )
        mem.execute(
            "INSERT INTO code_symbols (file_path, entity_id, symbol, kind, parent_symbol, line_start, line_end, is_test) "
            "VALUES ('src/z_same.py', 'CMP-2', 'Alpha', 'class', '', 1, 4, 0);"
        )
        mem.commit()
        # With limit=1, z_alpha.php must NOT be truncated behind a_beta1.py / a_beta2.py!
        php_hits = find_references_in_db(mem, "App\\Svc\\Alpha::process", limit=1)
        assert len(php_hits) == 1
        assert php_hits[0]["file"] == "src/z_alpha.php"

        same_hits = find_references_in_db(mem, "Alpha.process", limit=5)
        assert any(h["file"] == "src/z_same.py" for h in same_hits)
        assert all("beta" not in h["file"] for h in same_hits)
        # Empty qualified lookup and :: caller_symbol path
        assert find_references_in_db(mem, "Alpha.no_such_method") == []
        mem.execute(
            "INSERT INTO symbol_references (source_file, entity_id, caller_symbol, referenced_symbol, ref_kind, line_num, is_test) "
            "VALUES ('src/rs_call.rs', 'CMP-2', 'Alpha::run', 'process', 'call', 7, 0);"
        )
        mem.commit()
        rs_hits = find_references_in_db(mem, "Alpha::process", limit=5)
        assert any(h["file"] == "src/rs_call.rs" for h in rs_hits)
    finally:
        mem.close()


# ---------------------------------------------------------------------------
# VCS-12: Long component source_path lists stay strictly within tier token budgets
# ---------------------------------------------------------------------------


def test_vcs12_long_source_path_stays_within_anchor_and_guardrails_budgets() -> None:
    """VCS-12: single primary component with 25 source_path entries compacts to stay <= anchor 300-token budget."""
    long_paths = [f"src/eidos/services/billing/module_{i:02d}/handler_{i:02d}.py" for i in range(25)]
    sl = TieredContextSlice(
        tier="anchor",
        query={"files": [long_paths[0]]},
        components=[
            {
                "id": "CMP-0",
                "title": "Billing Handler Suite",
                "type": "tech/component",
                "container": "CNT-BILLING",
                "domain": "DOM-BILLING",
                "source_path": long_paths,
                "decisions": [
                    {
                        "id": "DEC-BILL-001",
                        "title": "Use idempotent ledger entries",
                        "decision": "Write append-only idempotent journal records for every charge.",
                    }
                ],
            }
        ],
        matched_reasons={"CMP-0": [f"Source file match on '{long_paths[0]}'"]},
    )
    sl._enforce_token_budget({"CMP-0"})

    md = sl.to_markdown()
    md_tok = TieredContextSlice._estimate_text_tokens(md)
    js_bytes = len(orjson.dumps(sl.to_dict(), option=orjson.OPT_INDENT_2))
    js_tok = js_bytes // 4
    anchor_budget = TIER_TOKEN_BUDGETS["anchor"]
    assert md_tok <= anchor_budget, f"Markdown exceeded anchor budget: {md_tok} > {anchor_budget}"
    assert js_tok <= anchor_budget, f"JSON exceeded anchor budget: {js_tok} > {anchor_budget}"
    assert sl.token_estimate <= anchor_budget

    proj_sp = sl.to_dict()["components"][0]["source_path"]
    assert isinstance(proj_sp, list)
    assert any(entry.startswith("... (+") and entry.endswith(" more)") for entry in proj_sp)
    assert "... (+" in md

    # Extreme case: 25 ultra-long 95-char paths hit minimal compaction level 2 and stay <= 300 tokens
    ultra_long = [
        f"src/platform/enterprise/very_deep_nested_subsystem_segment/module_{i:02d}/implementation_{i:02d}.py"
        for i in range(25)
    ]
    sl_ultra = TieredContextSlice(
        tier="anchor",
        query={"files": [ultra_long[0]]},
        components=[
            {
                "id": "CMP-0",
                "title": "Ultra Long Path Component",
                "type": "tech/component",
                "container": "CNT-CORE",
                "domain": "DOM-CORE",
                "source_path": ultra_long,
            }
        ],
        matched_reasons={"CMP-0": [f"Source file match on '{ultra_long[0]}'"]},
    )
    sl_ultra._enforce_token_budget({"CMP-0"})
    assert TieredContextSlice._estimate_text_tokens(sl_ultra.to_markdown()) <= anchor_budget
    assert len(orjson.dumps(sl_ultra.to_dict(), option=orjson.OPT_INDENT_2)) // 4 <= anchor_budget

    # Guardrails tier with 50 source_path entries also compacts within 1000-token budget
    sl_guard = TieredContextSlice(
        tier="guardrails",
        query={"component": "CMP-0"},
        components=[
            {
                "id": "CMP-0",
                "title": "Large Guardrails Component",
                "type": "tech/component",
                "container": "CNT-CORE",
                "domain": "DOM-CORE",
                "source_path": [f"src/pkg/sub_{i:02d}/very_long_module_name_{i:02d}.py" for i in range(60)],
            }
        ],
        matched_reasons={"CMP-0": ["Direct component lookup"]},
    )
    sl_guard._enforce_token_budget({"CMP-0"})
    assert TieredContextSlice._estimate_text_tokens(sl_guard.to_markdown()) <= TIER_TOKEN_BUDGETS["guardrails"]
    assert len(orjson.dumps(sl_guard.to_dict(), option=orjson.OPT_INDENT_2)) // 4 <= TIER_TOKEN_BUDGETS["guardrails"]

    # Control: short source_path list within budget stays completely unmodified (level 0)
    short_paths = ["src/a.py", "src/b.py"]
    sl_short = TieredContextSlice(
        tier="anchor",
        query={"files": ["src/a.py"]},
        components=[
            {
                "id": "CMP-SHORT",
                "title": "Short",
                "type": "tech/component",
                "container": "CNT-CORE",
                "source_path": short_paths,
            }
        ],
    )
    sl_short._enforce_token_budget({"CMP-SHORT"})
    assert sl_short.to_dict()["components"][0]["source_path"] == short_paths
    assert project_source_path("x" * 200, tier="anchor", compact_level=2).endswith("...")
    assert project_source_path(["x" * 200, "src/b.py"], tier="anchor", compact_level=2) == [
        "x" * 69 + "...",
        "... (+1 more)",
    ]
    assert project_source_path(["", ""], tier="anchor", compact_level=1) == []
