"""Phase 4 decomposition tests for context/models.py -> context/render.py (LOC cap, acyclic DAG, facade parity, edge coverage)."""

from __future__ import annotations

import ast
import importlib
from pathlib import Path
from typing import Any

import orjson

from eidos.core.index import context as ctx_pkg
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

MAX_DECOMPOSED_LOC = 1200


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


def _collect_eidos_imports(file_path: Path, current_module: str, *, include_local: bool = True) -> set[str]:
    """Collect all ``eidos.*`` imports (including function-local and TYPE_CHECKING blocks when ``include_local=True``)."""
    tree = ast.parse(file_path.read_text(encoding="utf-8"))
    pkg_parts = current_module.split(".") if file_path.name == "__init__.py" else current_module.split(".")[:-1]
    nodes = ast.walk(tree) if include_local else tree.body
    imported: set[str] = set()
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
    return imported


def _find_cycle(adj: dict[str, set[str]]) -> list[str] | None:
    """Return a directed cycle path if ``adj`` contains a cycle, else ``None``."""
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
            if st == 0:
                cyc = _dfs(nxt)
                if cyc is not None:
                    return cyc
        stack.pop()
        state[node] = 2
        return None

    for n in sorted(adj):
        if state.get(n, 0) == 0:
            cyc = _dfs(n)
            if cyc is not None:
                return cyc
    return None


def test_context_models_split_loc_acyclic_dag_and_facade_parity() -> None:
    """Verify models.py and render.py stay strictly <1,200 LOC, form an acyclic DAG, and maintain 100% facade parity."""
    repo_root = Path(__file__).resolve().parent.parent
    models_py = repo_root / "src" / "eidos" / "core" / "index" / "context" / "models.py"
    render_py = repo_root / "src" / "eidos" / "core" / "index" / "context" / "render.py"

    assert models_py.is_file()
    assert render_py.is_file()

    models_loc = len(models_py.read_text(encoding="utf-8").splitlines())
    render_loc = len(render_py.read_text(encoding="utf-8").splitlines())
    assert models_loc < MAX_DECOMPOSED_LOC, f"models.py has {models_loc} LOC (must be < {MAX_DECOMPOSED_LOC})"
    assert render_loc < MAX_DECOMPOSED_LOC, f"render.py has {render_loc} LOC (must be < {MAX_DECOMPOSED_LOC})"

    # render.py must be a pure acyclic leaf with zero runtime or static imports back to models.py or eidos.*
    render_imports = _collect_eidos_imports(render_py, "eidos.core.index.context.render", include_local=True)
    assert "eidos.core.index.context.models" not in render_imports
    assert not render_imports, f"render.py should remain a pure leaf module, found eidos imports: {render_imports}"

    models_imports = _collect_eidos_imports(models_py, "eidos.core.index.context.models", include_local=False)
    assert "eidos.core.index.context.render" in models_imports

    # Full context package AST import DAG (including local/TYPE_CHECKING imports) must be strictly acyclic
    context_mods = {
        "eidos.core.index.context": repo_root / "src" / "eidos" / "core" / "index" / "context" / "__init__.py",
        "eidos.core.index.context.models": models_py,
        "eidos.core.index.context.render": render_py,
        "eidos.core.index.context.resolve": repo_root / "src" / "eidos" / "core" / "index" / "context" / "resolve.py",
        "eidos.core.index.context.expand": repo_root / "src" / "eidos" / "core" / "index" / "context" / "expand.py",
        "eidos.core.index.context.rank": repo_root / "src" / "eidos" / "core" / "index" / "context" / "rank.py",
        "eidos.core.index.context.globs": repo_root / "src" / "eidos" / "core" / "index" / "context" / "globs.py",
        "eidos.core.index.context.memories": repo_root / "src" / "eidos" / "core" / "index" / "context" / "memories.py",
    }
    adj: dict[str, set[str]] = {m: set() for m in context_mods}
    for mod_name, py_path in context_mods.items():
        for imp in _collect_eidos_imports(py_path, mod_name, include_local=True):
            if imp in adj and imp != mod_name:
                adj[mod_name].add(imp)
    cycle = _find_cycle(adj)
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
        ["skip-me", {"id": "DEC-EDGE-1", "title": "Edge Decision", "decision": "Keep leaf pure."}],  # type: ignore[list-item]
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
    non_dict_slice = TieredContextSlice(query="not-a-dict", tier="guardrails")  # type: ignore[arg-type]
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
        ["ignored-non-dict", {"id": "DEC-EDGE-2", "title": "Valid", "decision": "Retain valid entry."}]  # type: ignore[list-item]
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
