"""Regression and decomposition parity tests for index context models, traversal, and spec-edge sync."""

from __future__ import annotations

import ast
import importlib
import json
import os
import sqlite3
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

import orjson
import pytest

from eidos.core.index import context as ctx_pkg
from eidos.core.index.ast.indexer import AstGrepIndexer
from eidos.core.index.context import models as ctx_models
from eidos.core.index.context import render as ctx_render
from eidos.core.index.context.models import (
    COCHANGE_TIER_CAPS,
    TIER_TOKEN_BUDGETS,
    ArchitecturalContextSlice,
    TieredContextSlice,
    collect_component_decisions,
    enforce_token_budget,
    estimate_text_tokens,
    format_decisions_markdown,
    project_query,
    project_tiered_slice_dict,
    prune_matched_reasons,
    render_slice_markdown,
)
from eidos.core.index.graph import traversal, traversal_impact, traversal_resolve
from eidos.core.index.graph.storage import ensure_cache_schema
from eidos.core.index.sync import code_graph, spec_edges, test_bindings_index
from tests._helpers import collect_eidos_imports, find_import_cycle, write_text

REPO_ROOT = Path(__file__).resolve().parents[1]
MAX_DECOMPOSED_LOC = 1200

TRAVERSAL_AND_SYNC_MODULES: tuple[str, ...] = (
    "eidos.core.index.graph.traversal",
    "eidos.core.index.graph.traversal_resolve",
    "eidos.core.index.graph.traversal_impact",
    "eidos.core.index.sync.spec_edges",
    "eidos.core.index.sync.test_bindings_index",
)


def _mod_path(mod_name: str) -> Path:
    return REPO_ROOT / "src" / f"{mod_name.replace('.', '/')}.py"


def _collect_public_top_level_defs(file_path: Path) -> set[str]:
    """Return every non-``_`` top-level function, class, or constant defined in ``file_path``."""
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


def _collect_resolved_eidos_imports(
    file_path: Path,
    current_module: str,
    *,
    include_local: bool = True,
) -> set[str]:
    """Collect ``eidos.*`` imports, expanding relative imports, submodule aliases, and ``import_module`` calls."""
    imported = set(collect_eidos_imports(file_path)) if include_local else set()
    tree = ast.parse(file_path.read_text(encoding="utf-8"))
    pkg_parts = current_module.split(".") if file_path.name == "__init__.py" else current_module.split(".")[:-1]
    nodes = ast.walk(tree) if include_local else tree.body
    for node in nodes:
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


def _make_memory_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure_cache_schema(conn)
    return conn


# ---------------------------------------------------------------------------
# Context Models & Render Decomposition Parity & Edge Branches
# ---------------------------------------------------------------------------


def test_context_models_split_loc_acyclic_dag_and_facade_parity() -> None:
    """Verify models.py and render.py stay strictly <1,200 LOC, form an acyclic DAG, and maintain 100% facade parity."""
    models_py = REPO_ROOT / "src" / "eidos" / "core" / "index" / "context" / "models.py"
    render_py = REPO_ROOT / "src" / "eidos" / "core" / "index" / "context" / "render.py"

    assert models_py.is_file()
    assert render_py.is_file()

    models_loc = len(models_py.read_text(encoding="utf-8").splitlines())
    render_loc = len(render_py.read_text(encoding="utf-8").splitlines())
    assert models_loc < MAX_DECOMPOSED_LOC, f"models.py has {models_loc} LOC (must be < {MAX_DECOMPOSED_LOC})"
    assert render_loc < MAX_DECOMPOSED_LOC, f"render.py has {render_loc} LOC (must be < {MAX_DECOMPOSED_LOC})"

    # render.py must be a pure acyclic leaf with zero runtime or static imports back to models.py or eidos.*
    render_imports = _collect_resolved_eidos_imports(render_py, "eidos.core.index.context.render", include_local=True)
    assert "eidos.core.index.context.models" not in render_imports
    assert not render_imports, f"render.py should remain a pure leaf module, found eidos imports: {render_imports}"

    models_imports = _collect_resolved_eidos_imports(models_py, "eidos.core.index.context.models", include_local=False)
    assert "eidos.core.index.context.render" in models_imports

    # Full context package AST import DAG (including local/TYPE_CHECKING imports) must be strictly acyclic
    context_mods = {
        "eidos.core.index.context": REPO_ROOT / "src" / "eidos" / "core" / "index" / "context" / "__init__.py",
        "eidos.core.index.context.models": models_py,
        "eidos.core.index.context.render": render_py,
        "eidos.core.index.context.resolve": REPO_ROOT / "src" / "eidos" / "core" / "index" / "context" / "resolve.py",
        "eidos.core.index.context.expand": REPO_ROOT / "src" / "eidos" / "core" / "index" / "context" / "expand.py",
        "eidos.core.index.context.rank": REPO_ROOT / "src" / "eidos" / "core" / "index" / "context" / "rank.py",
        "eidos.core.index.context.globs": REPO_ROOT / "src" / "eidos" / "core" / "index" / "context" / "globs.py",
        "eidos.core.index.context.memories": REPO_ROOT / "src" / "eidos" / "core" / "index" / "context" / "memories.py",
    }
    adj: dict[str, set[str]] = {m: set() for m in context_mods}
    for mod_name, py_path in context_mods.items():
        for imp in _collect_resolved_eidos_imports(py_path, mod_name, include_local=True):
            if imp in adj and imp != mod_name:
                adj[mod_name].add(imp)
    cycle = find_import_cycle(adj)
    assert cycle is None, f"Circular import in context package: {' -> '.join(cycle)}"

    # Dynamic facade parity: EVERY public top-level symbol in render.py must be re-exported on models.py with identical object identity
    public_render_syms = _collect_public_top_level_defs(render_py)
    assert public_render_syms >= {
        "TIER_TOKEN_BUDGETS",
        "COCHANGE_TIER_CAPS",
        "collect_component_decisions",
        "format_decisions_markdown",
        "estimate_text_tokens",
        "project_query",
        "prune_matched_reasons",
        "render_slice_markdown",
        "project_tiered_slice_dict",
        "enforce_token_budget",
    }
    for sym in sorted(public_render_syms):
        assert hasattr(ctx_models, sym), f"models.py missing public re-export {sym}"
        assert getattr(ctx_models, sym) is getattr(ctx_render, sym), f"models.{sym} identity drift vs render.{sym}"

    # Tested private helpers/constants moved to render.py must also preserve exact object identity on models.py
    private_render_syms = (
        "_QUERY_ECHO_LIMITS",
        "_QUERY_ECHO_COMPACT_LIMITS",
        "_STRUCTURAL_STRIP_TABLE",
        "_EXPANDED_REASON_PREFIXES",
        "_clip_text",
        "_resolve_decision_render_policy",
    )
    for sym in private_render_syms:
        assert hasattr(ctx_models, sym), f"models.py missing private re-export {sym}"
        assert getattr(ctx_models, sym) is getattr(ctx_render, sym), f"models.{sym} identity drift vs render.{sym}"

    # Class attributes and context/__init__.py facade preserve exact identity
    assert TieredContextSlice._STRUCTURAL_STRIP_TABLE is ctx_render._STRUCTURAL_STRIP_TABLE
    assert TieredContextSlice._EXPANDED_REASON_PREFIXES is ctx_render._EXPANDED_REASON_PREFIXES
    for sym in (
        "TIER_TOKEN_BUDGETS",
        "COCHANGE_TIER_CAPS",
        "STOP_WORDS",
        "ArchitecturalContextSlice",
        "TieredContextSlice",
        "collect_component_decisions",
        "format_decisions_markdown",
    ):
        assert getattr(ctx_pkg, sym) is getattr(ctx_models, sym)

    # Confirm __all__ does not leak private names if ever added
    facade_all = getattr(ctx_models, "__all__", None)
    if facade_all is not None:
        assert not [s for s in facade_all if str(s).startswith("_")]

    # Direct imports match module exports
    assert importlib.import_module("eidos.core.index.context.models").render_slice_markdown is render_slice_markdown
    assert project_tiered_slice_dict is ctx_render.project_tiered_slice_dict
    assert enforce_token_budget is ctx_render.enforce_token_budget
    assert prune_matched_reasons is ctx_render.prune_matched_reasons
    assert project_query is ctx_render.project_query
    assert estimate_text_tokens is ctx_render.estimate_text_tokens
    assert collect_component_decisions is ctx_render.collect_component_decisions
    assert format_decisions_markdown is ctx_render.format_decisions_markdown
    assert TIER_TOKEN_BUDGETS is ctx_render.TIER_TOKEN_BUDGETS
    assert COCHANGE_TIER_CAPS is ctx_render.COCHANGE_TIER_CAPS


def test_render_formatting_query_and_projection_edge_branches() -> None:
    """Cover edge branches across format_decisions_markdown, estimate_text_tokens, project_query, render_slice_markdown, and models projections."""
    # 1. format_decisions_markdown empty list and non-dict skip
    assert format_decisions_markdown([]) == []
    rendered_decs = format_decisions_markdown(
        cast(Any, ["skip-me", {"id": "DEC-EDGE-1", "title": "Edge Decision", "decision": "Keep leaf pure."}]),
        tier="guardrails",
    )
    assert any("DEC-EDGE-1" in line for line in rendered_decs)
    assert not any("skip-me" in line for line in rendered_decs)

    # 2. estimate_text_tokens empty text and custom strip table forwarding
    assert estimate_text_tokens("") == 1
    assert TieredContextSlice._estimate_text_tokens("") == 1
    assert TieredContextSlice._estimate_text_tokens('{"key": "value"}') == estimate_text_tokens('{"key": "value"}')

    # 3. ArchitecturalContextSlice base to_json (indented & compact) and to_dict co_changed_files omission
    base_slice = ArchitecturalContextSlice(
        query={"files": ["src/app.py"]},
        tier="guardrails",
        components=[
            {
                "id": "CMP-BASE",
                "title": "Base Component",
                "type": "tech/component",
                "container": "CNT-APP",
                "source_path": "src/app.py",
                "design": ["DS-TOKEN-STRING", {"id": "CLT-WEB", "file_path": "eidos/design/web.md"}],
            }
        ],
    )
    assert "co_changed_files" not in base_slice.to_dict()
    compact_json = base_slice.to_json(indent=0)
    indented_json = base_slice.to_json(indent=2)
    assert "\n" not in compact_json
    assert "\n" in indented_json
    assert orjson.loads(compact_json)["components"][0]["id"] == "CMP-BASE"
    base_md = base_slice.to_markdown()
    assert "`DS-TOKEN-STRING`" in base_md
    assert "`CLT-WEB` (`eidos/design/web.md`)" in base_md

    # 4. project_query edge branches: non-dict query, non-list files, and multi-file character-budget cutoff
    non_dict_slice = TieredContextSlice(query=cast(Any, "not-a-dict"), tier="guardrails")
    assert non_dict_slice._project_query() == {}

    non_list_files_slice = TieredContextSlice(query={"files": "src/solo.py", "task": "Inspect"}, tier="anchor")
    assert non_list_files_slice._project_query() == {"files": "src/solo.py", "task": "Inspect"}

    # In anchor tier, max_files=3 and max_files_chars=180; 2 files of 100 chars each hit the char budget on file #2
    long_a = "src/" + ("alpha_segment/" * 6) + "a.py"  # 92 chars
    long_b = "src/" + ("bravo_segment/" * 6) + "b.py"  # 92 chars -> 92 + 92 + 2 = 186 > 180
    char_cutoff_slice = TieredContextSlice(query={"files": [long_a, long_b]}, tier="anchor")
    projected_q = char_cutoff_slice._project_query()
    assert projected_q["files"] == [long_a]
    assert projected_q["files_total"] == 2
    assert projected_q["files_truncated"] == 1

    # 5. TieredContextSlice._project_decisions non-dict skip, _project_component non-dict contracts, and _compress exhaustion
    edge_slice = TieredContextSlice(tier="guardrails")
    proj_decs = edge_slice._project_decisions(
        cast(Any, ["ignored-non-dict", {"id": "DEC-EDGE-2", "title": "Valid", "decision": "Retain valid entry."}])
    )
    assert len(proj_decs) == 1
    assert proj_decs[0]["id"] == "DEC-EDGE-2"

    proj_comp = edge_slice._project_component(
        {
            "id": "CNT-RAW",
            "title": "Raw Contracts Container",
            "contracts": ["CTR-LIST-FALLBACK"],
        }
    )
    assert proj_comp["contracts"] == ["CTR-LIST-FALLBACK"]

    assert edge_slice._compress_verbose_fields_in_place(set()) is True  # _compact_prose
    assert edge_slice._compress_verbose_fields_in_place(set()) is True  # _compact_primary_decisions
    assert edge_slice._compress_verbose_fields_in_place(set()) is True  # _compact_metadata
    assert edge_slice._compress_verbose_fields_in_place(set()) is False  # already fully compressed


def test_deep_capability_upper_bounds_with_many_personas_and_experience_items() -> None:
    """Verify _item_md_and_json_upper_bounds accounts for >10 personas and >10 experience items in deep tier."""
    big_cap = {
        "id": "CAP-HEAVY-EXP",
        "title": "Heavy Experience Capability",
        "domain": "DOM-UI",
        "status": "active",
        "file_path": "eidos/domains/ui/capabilities/heavy.md",
        "business": {"personas": [f"PER-USER-{i:02d}" for i in range(14)]},
        "experience": {
            "clients": [f"CLT-APP-{i:02d}" for i in range(13)],
            "screens": [f"SCR-VIEW-{i:02d}" for i in range(12)],
        },
    }
    keep_cap = {
        "id": "CAP-KEEP",
        "title": "Primary Capability",
        "domain": "DOM-UI",
        "status": "active",
    }
    sl = TieredContextSlice(
        tier="deep",
        query={"task": "Check deep capability md upper bound"},
        components=[{"id": "CMP-UI", "title": "UI Comp", "type": "tech/component", "container": "CNT-WEB"}],
        capabilities=[keep_cap, big_cap],
    )
    md_before = len(sl.to_markdown())
    md_ub, json_ub = sl._item_md_and_json_upper_bounds(sl.capabilities, big_cap, 1)
    sl._pop_item(sl.capabilities, 1)
    md_after = len(sl.to_markdown())
    assert md_ub >= (md_before - md_after)
    assert json_ub > 0


def test_enforce_token_budget_stage0_global_return_and_stage2_eviction_branches() -> None:
    """Cover Stage 0 global-memory early return, task-only empty-candidates break, Stage 2 direct eviction loops, and _pop_item hook propagation."""
    # 1. Stage 0 early return immediately after popping a global memory brings slice under budget
    base_comp = {
        "id": "CMP-CORE",
        "title": "Core Engine",
        "type": "tech/component",
        "container": "CNT-APP",
        "source_path": "src/core.py",
    }
    anchored_mem = {
        "id": "MEM-ANCHOR-1",
        "category": "feedback",
        "summary": "Keep anchored guidance intact when dropping global memory suffices.",
        "match_scope": "anchored",
    }
    global_mem = {
        "id": "MEM-GLOBAL-1",
        "category": "project",
        "summary": "Global note " + ("padding text " * 22),
        "guidance": "Extended global guidance " + ("detail " * 24),
        "match_scope": "global",
    }
    sl_without_global = TieredContextSlice(
        tier="guardrails",
        query={"files": ["src/core.py"]},
        components=[dict(base_comp)],
        memories=[dict(anchored_mem)],
    )
    target_budget = max(sl_without_global._estimate_tokens() + 10, len(sl_without_global.to_json()) // 4 + 10)

    sl_with_global = TieredContextSlice(
        tier="guardrails",
        query={"files": ["src/core.py"]},
        components=[dict(base_comp)],
        memories=[dict(anchored_mem), dict(global_mem)],
    )
    assert sl_with_global._exceeds_budget(target_budget) is True
    sl_with_global._enforce_token_budget({"CMP-CORE"}, tier_budgets={"guardrails": target_budget})
    assert [m["id"] for m in sl_with_global.memories] == ["MEM-ANCHOR-1"]
    assert sl_with_global._compact_memories is False

    # 2. Task-only guardrails Stage 2 empty-candidates break (1 invariant + 1 component still over ultra-tight budget)
    sl_task_tight = TieredContextSlice(
        tier="guardrails",
        query={"task": "Tight task budget break"},
        components=[dict(base_comp)],
        invariants=[
            {
                "id": "INV-TASK-SOLO",  # eidos:fixture
                "rule": "Must remain even when single-item budget cannot shrink further.",
                "has_test_coverage": True,
            }
        ],
    )
    sl_task_tight._enforce_token_budget(
        {"CMP-CORE"},
        direct_inv_ids={"INV-TASK-SOLO"},  # eidos:fixture
        direct_task_comp_ids={"CMP-CORE"},
        tier_budgets={"guardrails": 40},
    )
    assert len(sl_task_tight.components) == 1
    assert len(sl_task_tight.invariants) == 1

    # 3. Standard Stage 2 direct eviction loops (policies > 1, invariants > 2 -> > 1, capabilities > 2 -> > 1)
    # Also verify monkeypatching slice_obj._pop_item is respected by enforce_token_budget!
    direct_caps = {f"CAP-DIR-{i}" for i in range(4)}
    direct_invs = {f"INV-DIR-{i}" for i in range(4)}  # eidos:fixture
    direct_pols = {f"POL-DIR-{i}" for i in range(3)}
    sl_stage2 = TieredContextSlice(
        tier="guardrails",
        query={"files": ["src/core.py"]},
        components=[dict(base_comp)],
        capabilities=[
            {
                "id": f"CAP-DIR-{i}",
                "title": f"Direct Capability {i} " + ("x" * 30),
                "domain": "DOM-CORE",
                "status": "active",
                "file_path": f"eidos/domains/core/capabilities/cap_{i}.md",
            }
            for i in range(4)
        ],
        invariants=[
            {
                "id": f"INV-DIR-{i}",  # eidos:fixture
                "rule": f"Direct invariant {i} enforces strict deterministic serialization across payloads.",
                "has_test_coverage": True,
                "test_binding": f"tests/test_dir_{i}.py::test_inv_dir_{i}",
            }
            for i in range(4)
        ],
        policies=[
            {
                "id": f"POL-DIR-{i}",
                "title": f"Direct Blocking Policy {i} " + ("y" * 24),
                "category": "architecture",
                "severity": "blocking",
                "file_path": f"eidos/policies/pol_{i}.md",
            }
            for i in range(3)
        ],
    )
    popped_ids: list[str] = []
    orig_pop = sl_stage2._pop_item

    def _tracked_pop(lst: list[dict[str, Any]], idx: int = -1) -> None:
        popped_ids.append(str(lst[idx].get("id") or ""))
        orig_pop(lst, idx)

    sl_stage2._pop_item = _tracked_pop  # type: ignore[method-assign]
    sl_stage2._enforce_token_budget(
        {"CMP-CORE"},
        direct_cap_ids=direct_caps,
        direct_inv_ids=direct_invs,
        direct_pol_ids=direct_pols,
        tier_budgets={"guardrails": 160},
    )
    assert len(sl_stage2.policies) == 1
    assert len(sl_stage2.invariants) == 1
    assert len(sl_stage2.capabilities) == 1
    assert {
        "POL-DIR-2",
        "POL-DIR-1",
        "INV-DIR-3",  # eidos:fixture
        "INV-DIR-2",  # eidos:fixture
        "INV-DIR-1",  # eidos:fixture
        "CAP-DIR-3",
        "CAP-DIR-2",
        "CAP-DIR-1",
    } <= set(popped_ids)


# ---------------------------------------------------------------------------
# Traversal & Spec-Edges Sync Decomposition Parity & Edge Branches
# ---------------------------------------------------------------------------


def test_traversal_and_spec_edges_loc_caps_and_acyclic_dags() -> None:
    """All 5 traversal/spec_edges modules stay strictly < 1,200 LOC, < 500 LOC/function, and form acyclic DAGs."""
    mod_set = set(TRAVERSAL_AND_SYNC_MODULES)
    adj: dict[str, set[str]] = {m: set() for m in TRAVERSAL_AND_SYNC_MODULES}

    for mod_name in TRAVERSAL_AND_SYNC_MODULES:
        py_path = _mod_path(mod_name)
        assert py_path.is_file(), f"Missing decomposed module: {py_path}"
        source = py_path.read_text(encoding="utf-8")
        loc = len(source.splitlines())
        assert loc < MAX_DECOMPOSED_LOC, f"{mod_name} has {loc} LOC (must be < {MAX_DECOMPOSED_LOC})"
        assert "SYS-EIDOS" not in source and "src/eidos" not in source

        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fn_loc = (node.end_lineno or node.lineno) - node.lineno + 1
                assert fn_loc < 500, f"{mod_name}::{node.name} exceeded 500 LOC ({fn_loc})"

        for imp in _collect_resolved_eidos_imports(py_path, mod_name):
            if imp in mod_set and imp != mod_name:
                adj[mod_name].add(imp)

    # Strict traversal DAG: traversal -> traversal_impact -> traversal_resolve (zero reverse imports)
    assert "eidos.core.index.graph.traversal" not in adj["eidos.core.index.graph.traversal_resolve"]
    assert "eidos.core.index.graph.traversal_impact" not in adj["eidos.core.index.graph.traversal_resolve"]
    assert "eidos.core.index.graph.traversal" not in adj["eidos.core.index.graph.traversal_impact"]
    assert "eidos.core.index.graph.traversal_resolve" in adj["eidos.core.index.graph.traversal_impact"]
    assert "eidos.core.index.graph.traversal_impact" in adj["eidos.core.index.graph.traversal"]
    assert "eidos.core.index.graph.traversal_resolve" in adj["eidos.core.index.graph.traversal"]

    # Strict spec_edges DAG: spec_edges -> test_bindings_index (zero reverse imports)
    assert "eidos.core.index.sync.spec_edges" not in adj["eidos.core.index.sync.test_bindings_index"]
    assert "eidos.core.index.sync.test_bindings_index" in adj["eidos.core.index.sync.spec_edges"]

    # General cycle check across all 5 modules
    cycle = find_import_cycle(adj)
    assert cycle is None, f"Circular import across traversal/sync modules: {' -> '.join(cycle)}"


def test_traversal_and_spec_edges_facade_parity_and_shared_caches(tmp_path: Path) -> None:
    """Primary facades re-export every public and tested private symbol with exact object identity and patch parity."""
    groups = (
        (
            "eidos.core.index.graph.traversal",
            (
                (
                    "eidos.core.index.graph.traversal_resolve",
                    (
                        "_IAC_KIND_SQL",
                        "_NON_PATH_SYMBOL_KINDS",
                        "_DOUBLE_COLON_QUAL_SQL",
                        "_FILE_QUERY_EXTS",
                        "_code_symbols_has_file_path",
                        "_alternate_qualified_symbol",
                        "_php_namespace_suffixes",
                        "_is_exact_or_php_suffix_symbol_match",
                        "_resolve_php_fqcn_query",
                        "resolve_blast_radius_targets",
                        "execute_incoming_references",
                        "resolve_symbol_or_path_in_db",
                    ),
                ),
                (
                    "eidos.core.index.graph.traversal_impact",
                    (
                        "_WALK_CERTAINTY_RANK",
                        "_extract_symbol_query_targets",
                        "_project_symbol_reference_callers",
                        "execute_k_hop_traversal",
                        "query_spec_catalog_in_db",
                        "compute_delta_impact_in_db",
                    ),
                ),
            ),
        ),
        (
            "eidos.core.index.sync.spec_edges",
            (
                (
                    "eidos.core.index.sync.test_bindings_index",
                    (
                        "_is_absolute_or_drive_path",
                        "_is_under_nested_prefixes",
                        "_read_file_stat_bytes",
                        "_is_allowed_test_binding_for_repo",
                        "_declared_invariant_test_binding_files",
                        "_delete_test_binding_artifacts",
                        "_resolve_contained_code_file",
                        "_resolve_contained_prefix_steps",
                        "_collapse_clean_rel_segments",
                        "_nested_prefixes_from_dir_strs",
                        "_resolve_test_include_target",
                        "_validate_contained_spec_path",
                        "index_test_bindings",
                        "prune_stale_test_binding_edges",
                        "_reconcile_invariant_coverage",
                    ),
                ),
            ),
        ),
    )

    for facade_name, submod_entries in groups:
        facade_mod = importlib.import_module(facade_name)
        facade_all = getattr(facade_mod, "__all__", None)
        if facade_all is not None:
            assert not [s for s in facade_all if str(s).startswith("_")]
        for submod_name, explicit_syms in submod_entries:
            submod = importlib.import_module(submod_name)
            public_syms = _collect_public_top_level_defs(_mod_path(submod_name))
            for sym in sorted(public_syms | set(explicit_syms)):
                assert hasattr(submod, sym), f"{submod_name} missing {sym}"
                assert hasattr(facade_mod, sym), f"{facade_name} missing re-export {sym}"
                assert getattr(facade_mod, sym) is getattr(submod, sym), (
                    f"{facade_name}.{sym} must reference exact object from {submod_name}.{sym}"
                )

    # Shared AST/test-binding memory caches preserve exact identity across code_graph, spec_edges, and test_bindings_index
    assert spec_edges._SOURCE_AST_MEM_CACHE is code_graph._SOURCE_AST_MEM_CACHE
    assert spec_edges._TEST_BINDING_MEM_CACHE is code_graph._TEST_BINDING_MEM_CACHE
    assert test_bindings_index._SOURCE_AST_MEM_CACHE is code_graph._SOURCE_AST_MEM_CACHE
    assert test_bindings_index._TEST_BINDING_MEM_CACHE is code_graph._TEST_BINDING_MEM_CACHE

    # Windows normcase patch target on spec_edges continues to govern _spec_index_rel_path
    root = tmp_path / "MixedRoot"
    spec_file = root / "eidos" / "system.md"
    with mock.patch("eidos.core.index.sync.spec_edges.os.path.normcase", side_effect=lambda s: str(s).lower()):
        assert spec_edges._spec_index_rel_path(str(spec_file).lower(), root).lower() == "eidos/system.md"


def test_traversal_resolve_edge_cases(tmp_path: Path) -> None:
    """Exercise PHP FQCN resolution, absolute/relative path containment, .md fallback, and broken-DB guards."""
    conn = _make_memory_conn()
    try:
        repo_root = tmp_path / "repo"
        in_repo_file = write_text(repo_root / "src" / "billing.php", "<?php\n")
        outside_file = write_text(tmp_path / "outside.php", "<?php\n")

        # Seed entities, code_symbols (PHP + Python), and symbol_mappings
        conn.execute(
            "INSERT INTO entities (id, type, title, status, file_path, data_json) VALUES (?, ?, ?, ?, ?, ?);",
            ("CMP-BILLING", "tech/component", "Billing", "active", "eidos/architecture/components/billing.md", "{}"),
        )
        conn.execute(
            "INSERT INTO entities (id, type, title, status, file_path, data_json) VALUES (?, ?, ?, ?, ?, ?);",
            ("CMP-OTHER", "tech/component", "Other", "active", "eidos/architecture/components/sub/billing.md", "{}"),
        )
        conn.execute(
            """
            INSERT INTO code_symbols (file_path, entity_id, symbol, kind, parent_symbol, line_start, line_end, is_test)
            VALUES
              ('src/billing.php', 'CMP-BILLING', 'App\\Billing\\InvoiceService', 'class', '', 1, 20, 0),
              ('src/billing.php', 'CMP-BILLING', 'charge', 'method', 'App\\Billing\\InvoiceService', 5, 10, 0),
              ('src/worker.py', 'CMP-BILLING', 'Worker', 'class', '', 1, 20, 0),
              ('src/worker.py', 'CMP-BILLING', 'run', 'method', 'Worker', 5, 10, 0),
              ('src/other.py', 'CMP-OTHER', 'run', 'function', '', 1, 5, 0);
            """
        )
        conn.execute(
            "INSERT INTO symbol_mappings (symbol, entity_id, kind) VALUES ('src/billing.php', 'CMP-BILLING', 'source_path');"
        )
        conn.commit()

        # Broken connection guard on _code_symbols_has_file_path and _resolve_php_fqcn_query
        class _BrokenConn:
            def execute(self, *_args: object, **_kwargs: object) -> None:
                raise sqlite3.OperationalError("boom")

        assert traversal_resolve._code_symbols_has_file_path(cast(Any, _BrokenConn())) is False
        assert (
            traversal_resolve._resolve_php_fqcn_query(cast(Any, _BrokenConn()), "App\\Billing\\InvoiceService") is None
        )

        # Separator alternation & PHP namespace suffix helpers
        assert traversal_resolve._alternate_qualified_symbol("Foo::bar") == "Foo.bar"
        assert traversal_resolve._alternate_qualified_symbol("Foo.bar") == "Foo::bar"
        assert traversal_resolve._alternate_qualified_symbol("Foo") == "Foo"
        assert traversal_resolve._php_namespace_suffixes("App\\Billing\\InvoiceService") == (
            "App\\Billing\\InvoiceService",
            "Billing\\InvoiceService",
            "InvoiceService",
        )
        assert traversal_resolve._is_exact_or_php_suffix_symbol_match(
            "InvoiceService", "invoiceservice", "invoiceservice", is_php=True
        )

        # _resolve_php_fqcn_query rejection branches & positive class/method matches
        assert traversal_resolve._resolve_php_fqcn_query(conn, "App\\doc.md") is None
        assert traversal_resolve._resolve_php_fqcn_query(conn, "App\\billing.php") is None
        assert traversal_resolve._resolve_php_fqcn_query(conn, "App\\Billing::") is None
        assert traversal_resolve._resolve_php_fqcn_query(conn, "\\App\\Billing\\InvoiceService") == (
            "App\\Billing\\InvoiceService"
        )
        assert traversal_resolve._resolve_php_fqcn_query(conn, "App\\Billing\\InvoiceService::charge") == (
            "App\\Billing\\InvoiceService::charge"
        )

        # resolve_blast_radius_targets edge branches: empty, PHP FQCN, leading ./, .md entities fallback
        assert traversal_resolve.resolve_blast_radius_targets(conn, "   ") == []
        assert traversal_resolve.resolve_blast_radius_targets(conn, "App\\Billing\\InvoiceService") == ["CMP-BILLING"]
        assert traversal_resolve.resolve_blast_radius_targets(conn, "./src/billing.php") == ["CMP-BILLING"]
        assert traversal_resolve.resolve_blast_radius_targets(conn, "eidos/architecture/components/billing.md") == [
            "CMP-BILLING"
        ]
        assert traversal_resolve.resolve_blast_radius_targets(conn, "billing.md") == ["CMP-BILLING", "CMP-OTHER"]

        # Unmapped absolute path (no repo_root metadata yet) falls back via suffix matching
        assert traversal_resolve.resolve_blast_radius_targets(conn, str(in_repo_file)) == ["CMP-BILLING"]
        unmapped_res = traversal_resolve.resolve_symbol_or_path_in_db(conn, str(in_repo_file))
        assert [m["entity_id"] for m in unmapped_res] == ["CMP-BILLING"]

        # With repo_root metadata: inside repo resolves cleanly; outside repo rejected with []
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('repo_root', ?);", (str(repo_root),))
        conn.commit()
        assert traversal_resolve.resolve_blast_radius_targets(conn, str(in_repo_file)) == ["CMP-BILLING"]
        assert traversal_resolve.resolve_blast_radius_targets(conn, str(outside_file)) == []
        assert [m["entity_id"] for m in traversal_resolve.resolve_symbol_or_path_in_db(conn, str(in_repo_file))] == [
            "CMP-BILLING"
        ]
        assert traversal_resolve.resolve_symbol_or_path_in_db(conn, str(outside_file)) == []
        assert [m["entity_id"] for m in traversal_resolve.resolve_symbol_or_path_in_db(conn, "./src/billing.php")] == [
            "CMP-BILLING"
        ]

        # PHP FQCN query & exact qualified symbol narrowing in resolve_symbol_or_path_in_db
        php_hits = traversal_resolve.resolve_symbol_or_path_in_db(conn, "App\\Billing\\InvoiceService")
        assert [m["entity_id"] for m in php_hits] == ["CMP-BILLING"]
        qual_hits = traversal_resolve.resolve_symbol_or_path_in_db(conn, "Worker.run")
        assert [m["entity_id"] for m in qual_hits] == ["CMP-BILLING"]
    finally:
        conn.close()


def test_traversal_impact_edge_cases(tmp_path: Path) -> None:
    """Exercise PHP symbol targets, symbol-ref caller guards, catalog edge cases, and full delta impact matrix."""
    conn = _make_memory_conn()
    try:
        eidos_dir = tmp_path / "eidos"
        existing_spec = write_text(eidos_dir / "architecture" / "components" / "billing.md", "# Billing\n")

        entities = [
            ("DOM-CORE", "product/domain", "Core", "active", "eidos/domains/core/domain.md", "{}"),
            ("CNT-API", "tech/container", "API", "active", "eidos/architecture/containers/api.md", "{}"),
            ("CNT-CALLER", "tech/container", "Caller", "active", "eidos/architecture/containers/caller.md", "{}"),
            (
                "CMP-BILLING",
                "tech/component",
                "Billing",
                "active",
                "eidos/architecture/components/billing.md",
                json.dumps({"container": "CNT-API"}),
            ),
            (
                "CMP-DEP",
                "tech/component",
                "Dependent",
                "active",
                "eidos/architecture/components/dep.md",
                json.dumps({"container": "CNT-CALLER"}),
            ),
            (
                "CAP-PAY",
                "product/capability",
                "Pay",
                "active",
                "eidos/domains/core/capabilities/pay.md",
                json.dumps(
                    {
                        "id": "CAP-PAY",
                        "technical": {
                            "invariants": [
                                {"id": "INV-CAP-PAY-01", "rule": "Always charge positive amounts"}  # eidos:fixture
                            ]
                        },
                    }
                ),
            ),
            ("POL-SEC", "product/policy", "Security", "active", "eidos/policies/sec.md", "{}"),
            ("DS-MAIN", "design/system", "Main DS", "active", "eidos/design/systems/main.md", "{}"),
            ("SCR-PAY", "design/screen", "Pay Screen", "active", "eidos/design/screens/pay.md", "{}"),
            ("PER-USER", "product/persona", "End User", "active", "eidos/personas/user.md", "{}"),
            ("CLT-WEB", "design/client", "Web Client", "active", "eidos/design/clients/web.md", "{}"),
            ("EXP-SPIKE", "product/exploration", "Spike", "active", "eidos/explorations/spike.md", "{}"),
            ("CMP-BLANK-FP", "tech/component", "Blank Path", "active", "", "{}"),
            ("CMP-BAD-JSON", "tech/component", "Bad JSON", "active", "architecture/components/bad.md", "not-json"),
            ("CMP-BARE-FP", "tech/component", "Bare Path", "active", "components/bare.md", "{}"),
        ]
        conn.executemany(
            "INSERT INTO entities (id, type, title, status, file_path, data_json) VALUES (?, ?, ?, ?, ?, ?);",
            entities,
        )
        conn.execute(
            """
            INSERT INTO code_symbols (file_path, entity_id, symbol, kind, parent_symbol, line_start, line_end, is_test)
            VALUES
              ('src/billing.php', 'CMP-BILLING', 'App\\Billing\\InvoiceService', 'class', '', 1, 20, 0),
              ('src/billing.php', 'CMP-BILLING', 'charge', 'method', 'App\\Billing\\InvoiceService', 5, 10, 0),
              ('src/billing.py', 'CMP-BILLING', 'helper', 'method', 'GhostClass', 1, 5, 0);
            """
        )
        conn.execute(
            "INSERT INTO symbol_mappings (symbol, entity_id, kind) VALUES ('billing.php', 'CMP-BILLING', 'source_path');"
        )
        conn.execute(
            """
            INSERT INTO symbol_references (source_file, entity_id, caller_symbol, referenced_symbol, ref_kind, line_num, is_test)
            VALUES
              ('src/dep.php', 'CMP-DEP', 'Dep::go', 'InvoiceService', 'call', 12, 0),
              ('src/dep.php', 'CMP-DEP', 'Dep::go', 'unknownLeaf', 'call', 15, 0);
            """
        )
        edges = [
            ("", "CMP-BILLING", "part_of", "declared_spec", ""),
            ("CMP-BILLING", "CNT-API", "part_of", "declared_spec", ""),
            ("CMP-DEP", "CNT-CALLER", "part_of", "declared_spec", ""),
            ("CMP-DEP", "CMP-BILLING", "consumes_api", "ast_import", ""),
            ("CAP-PAY", "DOM-CORE", "realizes", "declared_spec", ""),
            ("CAP-PAY", "CNT-API", "implements", "declared_spec", ""),
            ("CAP-PAY", "CMP-BILLING", "implements", "declared_spec", ""),
            ("CAP-PAY", "PER-USER", "serves_persona", "declared_spec", ""),
            ("CAP-PAY", "SCR-PAY", "delivered_by", "declared_spec", ""),
            ("CAP-PAY", "INV-CAP-PAY-01", "asserts", "declared_spec", ""),  # eidos:fixture
            ("CLT-WEB", "CNT-API", "implemented_by", "declared_spec", ""),
            ("CLT-WEB", "DS-MAIN", "styled_by", "declared_spec", ""),
            ("CLT-WEB", "SCR-PAY", "has_screen", "declared_spec", ""),
        ]
        conn.executemany(
            "INSERT INTO edges (source_id, target_id, rel_type, provenance, evidence) VALUES (?, ?, ?, ?, ?);",
            edges,
        )
        conn.commit()

        # 1. _extract_symbol_query_targets: PHP class, PHP method, and exact file_path skip
        bare, qual = traversal_impact._extract_symbol_query_targets(
            conn,
            [
                "App\\Billing\\InvoiceService",
                "Billing\\InvoiceService::charge",
                "billing.php",
            ],
        )
        assert "App\\Billing\\InvoiceService" in bare and "InvoiceService" in bare
        assert any(q[1] == "App\\Billing\\InvoiceService" and q[2] == "charge" for q in qual)

        # 2. _project_symbol_reference_callers: preserve existing observed depth-1 node + SQL error guard
        best_by_node: dict[str, dict[str, object]] = {
            "CMP-DEP": {"id": "CMP-DEP", "depth": 1, "confidence": "observed"},
        }
        traversal_impact._project_symbol_reference_callers(
            conn, ["App\\Billing\\InvoiceService"], ["CMP-BILLING"], best_by_node
        )
        assert best_by_node["CMP-DEP"]["confidence"] == "observed"

        # Missing symbol_references table degrades gracefully
        conn_no_refs = _make_memory_conn()
        try:
            conn_no_refs.execute(
                "INSERT INTO code_symbols (file_path, entity_id, symbol, kind, parent_symbol, line_start, line_end, is_test) "
                "VALUES ('a.py', 'CMP-A', 'solo', 'function', '', 1, 2, 0);"
            )
            conn_no_refs.execute("DROP TABLE symbol_references;")
            best_err: dict[str, dict[str, object]] = {}
            traversal_impact._project_symbol_reference_callers(conn_no_refs, ["solo"], ["CMP-A"], best_err)
            assert best_err == {}
        finally:
            conn_no_refs.close()

        # 3. execute_k_hop_traversal returns [] when resolved seed IDs are absent from entities
        with mock.patch.object(traversal_impact, "resolve_blast_radius_targets", return_value=["CMP-MISSING"]):
            assert traversal_impact.execute_k_hop_traversal(conn, "CMP-MISSING") == []

        # 4. query_spec_catalog_in_db covers blank file_path, invalid JSON, repo_root match, eidos prefix, and bare path
        specs_by_id, inv_map = traversal_impact.query_spec_catalog_in_db(conn, eidos_dir, repo_root=tmp_path)
        assert "CMP-BILLING" in specs_by_id and specs_by_id["CMP-BILLING"][0] == existing_spec
        assert "CMP-BARE-FP" in specs_by_id and specs_by_id["CMP-BARE-FP"][0] == eidos_dir / "components" / "bare.md"
        assert "CMP-BLANK-FP" not in specs_by_id
        assert "CMP-BAD-JSON" not in specs_by_id
        assert "INV-CAP-PAY-01" in inv_map  # eidos:fixture

        # 5. compute_delta_impact_in_db covers invalid entries, invariant->capability, component->dependent, DS/SCR/PER/POL/CAP
        mutations: list[Any] = [
            "not-a-dict",
            {"operation": "modify", "target": "   "},
            {"operation": "modify", "target": "ZZZ-UNKNOWN"},
            {"operation": "modify", "target": "EXP-SPIKE"},
            {"operation": "modify", "target": "INV-CAP-PAY-01"},  # eidos:fixture
            {"operation": "modify", "target": "CAP-PAY"},
            {"operation": "modify", "target": "CAP-GHOST"},
            {"operation": "modify", "target": "CMP-BILLING"},
            {"operation": "modify", "target": "POL-SEC"},
            {"operation": "modify", "target": "DS-MAIN"},
            {"operation": "modify", "target": "SCR-PAY"},
            {"operation": "modify", "target": "PER-USER"},
        ]
        affects, blast = traversal_impact.compute_delta_impact_in_db(conn, mutations)
        assert "DOM-CORE" in affects["domains"]
        assert "CNT-API" in affects["containers"]
        assert "CMP-DEP" in blast["impacted_components"]
        assert "CNT-CALLER" in blast["impacted_containers"]
        assert "DS-MAIN" in blast["impacted_design_systems"]
        assert "SCR-PAY" in blast["impacted_screens"]
        assert "PER-USER" in blast["impacted_personas"]
        assert "POL-SEC" in blast["invariants_to_enforce"]
        assert "INV-CAP-PAY-01" in blast["invariants_to_enforce"]  # eidos:fixture
    finally:
        conn.close()


def test_traversal_governance_health_edge_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise _gitignored_paths OSError guard, inactive skip, documented container, and memory lifecycle/freshness buckets."""
    repo_root = tmp_path / "repo"
    eidos_dir = repo_root / "eidos"
    (repo_root / ".git").mkdir(parents=True)
    write_text(
        eidos_dir / "architecture" / "containers" / "api.md",
        "---\ntype: tech/container\nid: CNT-API\ntitle: API\nstatus: active\n---\n# API\n\n## Public Surface\n- `run`\n",
    )

    # _gitignored_paths catches OSError from subprocess.run cleanly
    monkeypatch.setattr(subprocess, "run", mock.Mock(side_effect=OSError("git missing")))
    assert traversal._gitignored_paths(repo_root, ["src/a.py"]) == set()
    monkeypatch.undo()

    conn = _make_memory_conn()
    try:
        rows = [
            ("CMP-OLD", "tech/component", "Old", "deprecated", "eidos/architecture/components/old.md", "{}"),
            ("CNT-API", "tech/container", "API", "active", "eidos/architecture/containers/api.md", "{}"),
            (
                "CAP-BAD",
                "product/capability",
                "Bad",
                "active",
                "eidos/domains/core/capabilities/bad.md",
                json.dumps({"technical": {"invariants": ["not-a-dict"]}}),
            ),
            ("MEM-PROMO", "agent/memory", "Promo", "promoted", "eidos/memory/mem-promo.md", "{}"),
            ("MEM-DRAFT", "agent/memory", "Draft", "draft", "eidos/memory/mem-draft.md", "{}"),
            ("MEM-ARCH", "agent/memory", "Arch", "archived", "eidos/memory/archive/mem-arch.md", "{}"),
            ("MEM-FRESH", "agent/memory", "Fresh", "active", "eidos/memory/mem-fresh.md", "{}"),
            ("MEM-STALE", "agent/memory", "Stale", "active", "eidos/memory/mem-stale.md", "{}"),
            ("MEM-EXP", "agent/memory", "Expired", "active", "eidos/memory/mem-exp.md", "{}"),
            ("MEM-UNVER", "agent/memory", "Unver", "active", "eidos/memory/mem-unver.md", "{}"),
        ]
        conn.executemany(
            "INSERT INTO entities (id, type, title, status, file_path, data_json) VALUES (?, ?, ?, ?, ?, ?);",
            rows,
        )
        conn.commit()

        fake_freshness = {
            "MEM-FRESH": ("fresh", ""),
            "MEM-STALE": ("stale", "changed"),
            "MEM-EXP": ("expired", "old"),
            "MEM-UNVER": ("unverifiable", "missing"),
        }
        report = SimpleNamespace(is_clean=True, schema_errors={}, broken_references=[], warnings=[])
        with mock.patch(
            "eidos.core.index.context.memories.resolve_memory_freshness_batch",
            return_value=fake_freshness,
        ):
            health = traversal.compute_governance_health(conn, repo_root, eidos_dir, validation_report=report)

        assert health["public_surface"]["total_containers"] == 1
        assert health["public_surface"]["documented_containers"] == 1
        assert health["public_surface"]["total_components"] == 0
        mem = health["memory_audit"]
        assert (mem["promoted"], mem["draft"], mem["archived"], mem["active"]) == (1, 1, 1, 4)
        assert (mem["fresh"], mem["stale"], mem["expired"], mem["unverifiable"]) == (1, 1, 1, 1)
    finally:
        conn.close()


def test_spec_edges_containment_rebuild_and_fts_edge_cases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise spec-file containment guards, incremental exploration/design rebuilds, and FTS edge cases in spec_edges.py."""
    repo_root = tmp_path / "repo"
    eidos_dir = repo_root / "eidos"
    valid_spec = write_text(
        eidos_dir / "architecture" / "app.md",
        "---\ntype: tech/container\nid: CNT-APP\n---\n# App\n",
    )
    outside_spec = write_text(tmp_path / "outside.md", "# Outside\n")
    root_res = repo_root.resolve()
    eidos_res = eidos_dir.resolve()

    # _resolve_contained_spec_file edge cases
    assert spec_edges._resolve_contained_spec_file(Path("../outside.md"), eidos_res, root_res) is None
    assert spec_edges._resolve_contained_spec_file(outside_spec, eidos_res, root_res, eidos_dir=None) is None
    monkeypatch.chdir(repo_root)
    assert (
        spec_edges._resolve_contained_spec_file(
            Path("eidos/architecture/app.md"), eidos_res, root_res, eidos_dir=eidos_dir
        )
        == valid_spec.resolve()
    )
    assert (
        spec_edges._resolve_contained_spec_file(
            Path("eidos/architecture/../architecture/app.md"), eidos_res, root_res, eidos_dir=eidos_dir
        )
        is None
    )

    if os.name != "nt":
        # Symlink inside eidos pointing inside vs outside + escaping intermediate dir symlink
        (eidos_dir / "ok_link.md").symlink_to(valid_spec)
        (eidos_dir / "bad_link.md").symlink_to(outside_spec)
        (eidos_dir / "esc_dir").symlink_to(tmp_path)
        assert (
            spec_edges._resolve_contained_spec_file(
                eidos_dir / "esc_dir" / "outside.md", eidos_res, root_res, eidos_dir=eidos_dir
            )
            is None
        )
        entries = spec_edges._iter_contained_eidos_spec_entries(eidos_dir, root_res)
        found_names = {Path(fp).name for fp, _ in entries}
        assert {"app.md", "ok_link.md"} <= found_names
        assert "bad_link.md" not in found_names

    # Missing dir & scandir OSError
    assert spec_edges._iter_contained_eidos_spec_entries(tmp_path / "does_not_exist", root_res) == []
    with mock.patch("eidos.core.index.sync.spec_edges.os.scandir", side_effect=OSError("denied")):
        assert spec_edges._iter_contained_eidos_spec_entries(eidos_dir, root_res) == []

    # _spec_index_rel_path relpath & ValueError fallback
    assert spec_edges._spec_index_rel_path(outside_spec, root_res) == "../outside.md"
    with mock.patch("eidos.core.index.sync.spec_edges.os.path.relpath", side_effect=ValueError("cross-drive")):
        assert spec_edges._spec_index_rel_path(outside_spec, root_res) == str(outside_spec).replace("\\", "/")

    # _load_contained_spec_updates edge cases: eidos_res=None, escaped path, parse_spec_fn -> None
    conn = _make_memory_conn()
    try:
        assert spec_edges._load_contained_spec_updates(
            conn, [valid_spec], repo_root, root_res, eidos_dir, None, lambda *_a, **_k: (None, "", None)
        ) == ({}, [])
        _, parsed_empty = spec_edges._load_contained_spec_updates(
            conn,
            [outside_spec, valid_spec],
            repo_root,
            root_res,
            eidos_dir,
            eidos_res,
            lambda *_a, **_k: (None, "", None),
        )
        assert parsed_empty == []

        # rebuild_spec_edges: incremental EXP + archived DLT + unlinked reference + design/system + design/flow + invalid JSON
        conn.executemany(
            "INSERT INTO entities (id, type, title, status, file_path, data_json) VALUES (?, ?, ?, ?, ?, ?);",
            [
                ("CNT-APP", "tech/container", "App", "active", "eidos/architecture/containers/app.md", "{}"),
                (
                    "EXP-001",
                    "product/exploration",
                    "Exp",
                    "accepted",
                    "eidos/explorations/exp-001.md",
                    json.dumps({"decision": {"resulting_deltas": ["DLT-ARCH-001"]}}),
                ),
                (
                    "DLT-ARCH-001",
                    "delta/mutation",
                    "Arch Delta",
                    "applied",
                    "eidos/deltas/archive/dlt-arch-001.md",
                    json.dumps({"mutations": ["bad-entry", {"operation": "modify", "target": "CNT-APP"}]}),
                ),
                (
                    "DS-BASE",
                    "design/system",
                    "Base DS",
                    "active",
                    "eidos/design/systems/base.md",
                    "{}",
                ),
                (
                    "DS-CHILD",
                    "design/system",
                    "Child DS",
                    "active",
                    "eidos/design/systems/child.md",
                    json.dumps({"clients": ["CLT-WEB"], "extends": "DS-BASE"}),
                ),
                ("CLT-WEB", "design/client", "Web", "active", "eidos/design/clients/web.md", "{}"),
                (
                    "FLW-CHECKOUT",
                    "design/flow",
                    "Checkout",
                    "active",
                    "eidos/design/flows/checkout.md",
                    json.dumps({"steps": ["non-dict-step", {"client": "CLT-WEB", "screen": "SCR-PAY"}]}),
                ),
                ("SCR-PAY", "design/screen", "Pay", "active", "eidos/design/screens/pay.md", "{}"),
                ("CMP-BAD-JSON", "tech/component", "Bad", "active", "eidos/architecture/components/bad.md", "{broken"),
                ("CMP-LIST-JSON", "tech/component", "List", "active", "eidos/architecture/components/list.md", "[]"),
                (
                    "CAP-REF",
                    "product/capability",
                    "Ref",
                    "active",
                    "eidos/domains/core/capabilities/ref.md",
                    json.dumps({"technical": {"containers": ["CNT-APP"]}}),
                ),
            ],
        )
        conn.execute(
            "INSERT INTO edges (source_id, target_id, rel_type, provenance, evidence) "
            "VALUES ('EXP-001', 'DLT-ARCH-001', 'graduated_to', 'declared_spec', 'seed');"
        )
        conn.commit()

        # Incremental rebuild touching EXP-001 & CNT-APP exercises archived-delta graduation and design/flow edges
        spec_edges.rebuild_spec_edges(
            conn,
            updated_doc_ids={"EXP-001", "CNT-APP", "DS-CHILD", "FLW-CHECKOUT", "CMP-BAD-JSON", "CMP-LIST-JSON"},
            derive_imports=False,
        )
        edge_set = {
            (r["source_id"], r["target_id"], r["rel_type"])
            for r in conn.execute("SELECT source_id, target_id, rel_type FROM edges;").fetchall()
        }
        assert ("EXP-001", "CNT-APP", "graduated_to") in edge_set
        assert ("CLT-WEB", "DS-CHILD", "styled_by") in edge_set
        assert ("DS-CHILD", "DS-BASE", "extends") in edge_set
        assert ("CAP-REF", "CNT-APP", "implements") in edge_set

        # FTS edge cases: blank eid row skipped and empty target set after filtering
        assert spec_edges._collect_entity_fts_tokens([("", "sym", "src/a.py")]) == {}
        spec_edges._project_ast_code_symbols_into_fts(conn, target_entity_ids={""})
    finally:
        conn.close()


def test_bindings_index_containment_and_reconcile_edge_cases(tmp_path: Path) -> None:
    """Exercise containment helpers, _validate_contained_spec_path, index_test_bindings, and _reconcile_invariant_coverage."""
    repo_root = tmp_path / "repo"
    eidos_dir = repo_root / "eidos"
    eidos_dir.mkdir(parents=True)
    write_text(repo_root / "src" / "app.py", "x = 1\n")
    write_text(repo_root / "nested" / "src" / "sub.py", "y = 2\n")
    write_text(repo_root / "excluded" / "gen.py", "z = 3\n")
    write_text(
        repo_root / "tests" / "test_demo.py",
        "def test_covers_inv():\n    # INV-TB-RECON-01\n    assert True\n",  # eidos:fixture
    )
    outside = write_text(tmp_path / "outside.py", "secret = 1\n")
    root_res = repo_root.resolve()

    # Low-level path helpers
    assert test_bindings_index._is_absolute_or_drive_path("") is True
    assert test_bindings_index._is_absolute_or_drive_path("/etc/passwd") is True
    assert test_bindings_index._is_absolute_or_drive_path("C:relative/path.py") is True
    assert test_bindings_index._is_absolute_or_drive_path("src/app.py") is False
    assert test_bindings_index._read_file_stat_bytes(repo_root / "missing.py") is None

    # _is_allowed_test_binding_for_repo: disallowed escape + nested subproject rejection
    assert test_bindings_index._is_allowed_test_binding_for_repo("../outside.py", repo_root, root_res) == (
        False,
        None,
        "",
    )
    assert test_bindings_index._is_allowed_test_binding_for_repo(
        "nested/src/sub.py", repo_root, root_res, nested_prefixes=("nested/",)
    ) == (False, None, "")

    # _resolve_contained_code_file: outside, nested, excluded, and symlinked alias under excluded/nested
    assert test_bindings_index._resolve_contained_code_file(outside, root_res) is None
    assert (
        test_bindings_index._resolve_contained_code_file(
            repo_root / "nested" / "src" / "sub.py", root_res, nested_prefixes=("nested/",)
        )
        is None
    )
    assert (
        test_bindings_index._resolve_contained_code_file(
            repo_root / "excluded" / "gen.py", root_res, ws_exclude=("excluded/**",)
        )
        is None
    )
    if os.name != "nt":
        (repo_root / "excluded" / "alias.py").symlink_to(repo_root / "src" / "app.py")
        (repo_root / "nested" / "alias.py").symlink_to(repo_root / "src" / "app.py")
        (repo_root / "src" / "ok_link.py").symlink_to(repo_root / "src" / "app.py")
        (repo_root / "esc_dir").symlink_to(tmp_path)
        assert (
            test_bindings_index._resolve_contained_code_file(
                repo_root / "excluded" / "alias.py", root_res, ws_exclude=("excluded/**",)
            )
            is None
        )
        assert (
            test_bindings_index._resolve_contained_code_file(
                repo_root / "nested" / "alias.py", root_res, nested_prefixes=("nested/",)
            )
            is None
        )
        assert test_bindings_index._resolve_contained_prefix_steps(["esc_dir", "outside.py"], root_res) is None

        # _nested_prefixes_from_dir_strs: outside skipped, symlink resolving inside repo normalized
        (tmp_path / "alias_nested").symlink_to(repo_root / "nested")
        prefixes = test_bindings_index._nested_prefixes_from_dir_strs(
            {str(tmp_path / "unrelated"), str(tmp_path / "alias_nested")}, root_res
        )
        assert prefixes == ("nested/",)

    # _resolve_test_include_target full matrix
    nested_dirs = {os.path.normpath(str(root_res / "nested"))}
    assert test_bindings_index._resolve_test_include_target("../outside.py", root_res, set(), (), ()) is None
    assert test_bindings_index._resolve_test_include_target("does_not_exist", root_res, set(), (), ()) is None
    assert (
        test_bindings_index._resolve_test_include_target("src/app.py", root_res, set(), (), (), allow_file=False)
        is None
    )
    assert test_bindings_index._resolve_test_include_target("nested", root_res, nested_dirs, ("nested/",), ()) is None
    assert test_bindings_index._resolve_test_include_target("nested/src", root_res, set(), ("nested/",), ()) is None
    assert test_bindings_index._resolve_test_include_target("excluded", root_res, set(), (), ("excluded/**",)) is None
    assert (
        test_bindings_index._resolve_test_include_target("excluded/gen.py", root_res, set(), (), ("excluded/**",))
        is None
    )
    res_dir = test_bindings_index._resolve_test_include_target("tests", root_res, set(), (), ())
    assert res_dir is not None and res_dir[1] is True
    res_file = test_bindings_index._resolve_test_include_target("tests/test_demo.py", root_res, set(), (), ())
    assert res_file is not None and res_file[1] is False

    # _validate_contained_spec_path full edge matrix
    assert test_bindings_index._validate_contained_spec_path("TBD", root_res) is None
    assert test_bindings_index._validate_contained_spec_path("./", root_res) is None
    assert test_bindings_index._validate_contained_spec_path("src/*.py", root_res, allow_glob=False) is None
    assert test_bindings_index._validate_contained_spec_path("{.,src/app.py}", root_res, allow_glob=True) is None
    assert test_bindings_index._validate_contained_spec_path("{./.,src/app.py}", root_res, allow_glob=True) is None
    assert test_bindings_index._validate_contained_spec_path("src/{a,../b}.py", root_res, allow_glob=True) is None
    assert test_bindings_index._validate_contained_spec_path("src/{.,..}", root_res, allow_glob=True) is None
    assert (
        test_bindings_index._validate_contained_spec_path(
            "nested/*.py", root_res, allow_glob=True, nested_prefixes=("nested/",)
        )
        is None
    )
    assert (
        test_bindings_index._validate_contained_spec_path(
            "excluded/*.py", root_res, allow_glob=True, ws_exclude=("excluded/**",)
        )
        is None
    )
    assert (
        test_bindings_index._validate_contained_spec_path(
            "nested/src/sub.py", root_res, allow_glob=False, nested_prefixes=("nested/",)
        )
        is None
    )
    assert (
        test_bindings_index._validate_contained_spec_path(
            "excluded/gen.py", root_res, allow_glob=False, ws_exclude=("excluded/**",)
        )
        is None
    )
    if os.name != "nt":
        assert test_bindings_index._validate_contained_spec_path("esc_dir/*.py", root_res, allow_glob=True) is None
        assert (
            test_bindings_index._validate_contained_spec_path(
                "src/ok_link.py", root_res, allow_glob=False, preserve_symlink=True
            )
            == "src/ok_link.py"
        )

    # DB-backed _declared_invariant_test_binding_files, index_test_bindings, and _reconcile_invariant_coverage
    conn = _make_memory_conn()
    try:
        conn.executemany(
            "INSERT INTO entities (id, type, title, status, file_path, data_json) VALUES (?, 'invariant', ?, 'active', 'eidos/cap.md', ?);",
            [
                (
                    "INV-TB-RECON-01",  # eidos:fixture
                    "R1",
                    json.dumps({"test_binding": "tests/test_demo.py::test_covers_inv"}),
                ),
                ("INV-TB-BARE-02", "R2", json.dumps({"test_binding": "tests/test_demo.py"})),  # eidos:fixture
                ("INV-TB-BAD-03", "R3", json.dumps({"test_binding": "::invalid"})),  # eidos:fixture
                ("INV-TB-ESC-04", "R4", json.dumps({"test_binding": "../outside.py::test_x"})),  # eidos:fixture
                ("INV-TB-EMPTY-05", "R5", ""),  # eidos:fixture
            ],
        )
        conn.execute(
            "INSERT INTO symbol_mappings VALUES ('../outside.py', 'INV-TB-ESC-04', 'test_binding');"  # eidos:fixture
        )
        conn.execute(
            "INSERT INTO edges (source_id, target_id, rel_type, provenance, evidence) "
            "VALUES ('tests/test_demo.py::test_bare', 'INV-TB-BARE-02', 'asserts', 'ast_symbol', 'seed');"  # eidos:fixture
        )
        conn.commit()

        # _declared_invariant_test_binding_files with repo_root=None and repo_root set
        no_root_files = test_bindings_index._declared_invariant_test_binding_files(conn, repo_root=None)
        assert "tests/test_demo.py" in no_root_files
        assert "../outside.py" not in no_root_files
        with_root_files = test_bindings_index._declared_invariant_test_binding_files(
            conn, repo_root=repo_root, eidos_dir=eidos_dir
        )
        assert with_root_files == {"tests/test_demo.py"}

        # index_test_bindings on missing file (mtime_ns fallback to 0) and non-code file
        ast_idx = AstGrepIndexer()
        test_bindings_index.index_test_bindings(conn, ast_idx, repo_root / "tests" / "ghost.txt", "tests/ghost.txt")
        ghost_row = conn.execute(
            "SELECT mtime_ns FROM test_binding_cache WHERE file_path = 'tests/ghost.txt';"
        ).fetchone()
        assert ghost_row is not None and ghost_row["mtime_ns"] == 0

        # _reconcile_invariant_coverage verifies cached test tokens, bare ast_matches, bad/disallowed bindings, & stale symbol cleanup
        fake_index = SimpleNamespace(root=repo_root, eidos_dir=eidos_dir)
        test_bindings_index._reconcile_invariant_coverage(fake_index, conn, ast_idx)

        stale_sym = conn.execute(
            "SELECT 1 FROM symbol_mappings WHERE symbol = '../outside.py' AND kind = 'test_binding';"
        ).fetchone()
        assert stale_sym is None

        by_id = {
            r["id"]: json.loads(r["data_json"])
            for r in conn.execute(
                "SELECT id, data_json FROM entities WHERE type = 'invariant' AND data_json != '';"
            ).fetchall()
        }
        assert by_id["INV-TB-RECON-01"]["has_test_coverage"] is True  # eidos:fixture
        assert by_id["INV-TB-BARE-02"]["has_test_coverage"] is True  # eidos:fixture
        assert by_id["INV-TB-BAD-03"]["has_test_coverage"] is False  # eidos:fixture
        assert by_id["INV-TB-ESC-04"]["has_test_coverage"] is False  # eidos:fixture
    finally:
        conn.close()
