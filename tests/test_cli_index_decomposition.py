"""Architectural invariant and monkeypatch-parity tests for decomposed `eidos index` CLI modules."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import typer
from rich.console import Console
from typer.core import TyperGroup
from typer.testing import CliRunner

import eidos.cli.index_analytics_commands as analytics_mod
import eidos.cli.index_commands as facade_mod
import eidos.cli.index_helpers as helpers_mod
import eidos.cli.index_query_commands as query_mod
from eidos.cli.main import app
from eidos.core.spec.contracts.cli_python import _extract_python_cli_model

REPO_ROOT = Path(__file__).resolve().parent.parent
runner = CliRunner()

_INDEX_MODULE_PATHS: dict[str, Path] = {
    "eidos.cli.index_commands": REPO_ROOT / "src/eidos/cli/index_commands.py",
    "eidos.cli.index_helpers": REPO_ROOT / "src/eidos/cli/index_helpers.py",
    "eidos.cli.index_query_commands": REPO_ROOT / "src/eidos/cli/index_query_commands.py",
    "eidos.cli.index_analytics_commands": REPO_ROOT / "src/eidos/cli/index_analytics_commands.py",
}

_EXPECTED_SUBCOMMANDS: list[str] = [
    "status",
    "sync",
    "pull",
    "search",
    "blast-radius",
    "repo-map",
    "find-symbol",
    "find-references",
    "semantic",
    "health",
    "eval",
    "affected-tests",
]


def _make_minimal_workspace(tmp_path: Path) -> Path:
    repo = tmp_path / "demo_repo"
    eidos_dir = repo / "eidos"
    eidos_dir.mkdir(parents=True)
    (eidos_dir / "system.md").write_text(
        "---\ntype: tech/system\nid: SYS-DEMO\ntitle: Demo System\nstatus: active\n---\n# Demo\n",
        encoding="utf-8",
    )
    return eidos_dir


class _StubIndex:
    """Deterministic stub ArchitecturalIndex recording every CLI delegation across all 11 subcommands."""

    def __init__(self, calls: list[str]) -> None:
        self.calls = calls

    def get_index_status(self) -> dict[str, Any]:
        self.calls.append("status")
        return {
            "db_path": "/tmp/demo/eidos/.cache/index.db",
            "schema_version": "2.28.0",
            "db_size_bytes": 4096,
            "is_dirty": False,
            "dirty_check_latency_ms": 0.4,
            "total_entities": 3,
            "total_edges": 2,
            "total_indexed_files": 2,
            "total_symbols": 4,
            "ast": {
                "engine": "ast-grep",
                "classes": 1,
                "functions": 2,
                "methods": 1,
                "test_bindings": 1,
                "total_references": 3,
                "test_invariant_assertions": 2,
                "tested_invariants": 1,
                "symbols_by_kind": {"function": 2, "class": 1},
            },
            "cochange": {"status": "ok", "commits_ingested": 5, "stored_pairs": 2, "projected_edges": 1},
            "semantic": {
                "state": "ready",
                "fresh_entities": 3,
                "total_embeddable_entities": 3,
                "stale_or_missing_entities": 0,
                "max_inline_refresh": 10,
                "active_variant": "quantized",
            },
            "entity_counts_by_type": {"tech/component": 1},
            "edge_counts_by_provenance": {"declared_spec": 2},
        }

    def sync(self, force: bool = False) -> Any:
        self.calls.append(f"sync:{force}")
        return SimpleNamespace(
            was_clean=not force,
            duration_ms=1.5,
            indexed_new=0 if not force else 2,
            updated_modified=0,
            pruned_deleted=0,
            total_specs_scanned=2,
            duplicate_id_collisions=[],
        )

    def get_semantic_status(self) -> dict[str, Any]:
        self.calls.append("semantic_status")
        return {
            "model_id": "harrier-oss",
            "model_dir": "/tmp/model",
            "runtime_available": True,
            "model_ready": True,
            "active_variant": "quantized",
            "embedded_entities": 3,
            "total_sliceable_entities": 3,
            "fresh_embeddings": 3,
            "stale_or_missing_embeddings": 0,
            "max_inline_refresh": 10,
        }

    def setup_semantic(
        self, variant: str = "quantized", force: bool = False, progress_cb: Any = None
    ) -> dict[str, Any]:
        self.calls.append(f"semantic_setup:{variant}:{force}")
        return {"variant": variant, "model_dir": "/tmp/model", "downloaded": ["m.onnx"], "skipped": []}

    def sync_semantic(self, force: bool = False, progress_cb: Any = None) -> dict[str, Any]:
        self.calls.append(f"semantic_sync:{force}")
        return {"duration_ms": 2.5, "encoded_entities": 1, "reused_entities": 2, "pruned_orphans": 0}

    def query_fts(self, query: str, limit: int = 10, use_semantic: bool = True) -> list[dict[str, Any]]:
        self.calls.append(f"search:{query}:{limit}:{use_semantic}")
        return [
            {
                "id": "CMP-DEMO",
                "type": "tech/component",
                "title": "Demo Component",
                "domain": "core",
                "rank": 1.0,
                "provenance": "fts_bm25",
                "confidence": "observed",
            }
        ]

    def resolve_blast_radius_targets(self, target: str) -> list[str]:
        self.calls.append(f"blast_resolve:{target}")
        return ["CMP-DEMO"]

    def get_k_hop_neighborhood(
        self, target: str, max_depth: int = 2, min_confidence: str = "inferred"
    ) -> list[dict[str, Any]]:
        self.calls.append(f"blast_walk:{target}:{max_depth}:{min_confidence}")
        return [
            {
                "id": "CNT-DEMO",
                "type": "tech/container",
                "title": "Demo Container",
                "depth": 1,
                "provenance": "declared_spec",
                "confidence": "observed",
                "evidence": "container",
            }
        ]

    def get_repo_map(self, max_tokens: int = 1500) -> str:
        self.calls.append(f"repo_map:{max_tokens}")
        return "# Repo Map\n- CMP-DEMO\n"

    def find_symbol(self, query: str, limit: int = 20) -> list[dict[str, Any]]:
        self.calls.append(f"find_symbol:{query}:{limit}")
        return [
            {
                "symbol": "run_demo",
                "kind": "function",
                "entity_id": "CMP-DEMO",
                "location": {"file": "src/demo.py", "line_start": 10},
                "provenance": "ast_symbol",
                "confidence": "observed",
            }
        ]

    def find_references(self, symbol: str, limit: int = 50, include_tests: bool = True) -> list[dict[str, Any]]:
        self.calls.append(f"find_references:{symbol}:{limit}:{include_tests}")
        return [
            {
                "file": "src/caller.py",
                "line_num": 14,
                "caller_symbol": "main",
                "ref_kind": "call",
                "entity_id": "CMP-DEMO",
                "is_test": False,
            }
        ]

    def get_governance_health(self) -> dict[str, Any]:
        self.calls.append("health")
        return {
            "source_ownership": {
                "coverage_pct": 90.0,
                "owned_code_files": 9,
                "total_code_files": 10,
                "unowned_files": ["src/loose.py"],
            },
            "public_surface": {
                "coverage_pct": 100.0,
                "documented_entities": 2,
                "total_entities": 2,
                "total_components": 1,
                "documented_components": 1,
                "total_containers": 1,
                "documented_containers": 1,
            },
            "contracts": {"coverage_pct": 100.0, "verified_with_spec_file": 1, "total_active": 1},
            "capabilities": {
                "coverage_pct": 100.0,
                "with_bound_invariants": 1,
                "total_active": 1,
                "bound_invariants": 2,
                "total_invariants": 2,
            },
            "validation": {"is_clean": True, "error_count": 0, "warning_count": 0},
            "ratchet_debt": {"total_max_imports": 0, "entry_count": 0},
            "hotspots": [
                {
                    "entity_id": "CMP-DEMO",
                    "title": "Demo Component",
                    "risk_level": "high",
                    "risk_score": 8.5,
                    "commit_count": 12,
                    "incoming_fan_in": 4,
                    "incoming_ref_count": 9,
                    "invariant_count": 1,
                    "ratchet_debt_count": 0,
                }
            ],
            "shadow_boundary_violations": [
                {
                    "container_a": "CNT-A",
                    "container_b": "CNT-B",
                    "support": 5,
                    "confidence": 0.75,
                    "lift": 2.4,
                    "rule_a_to_b": "forbidden_a_b",
                    "rule_b_to_a": "forbidden_b_a",
                }
            ],
        }

    def evaluate_retrieval(
        self,
        window_commits: int = 100,
        max_files_per_commit: int = 15,
        top_k: int = 5,
        tier: str = "guardrails",
        use_semantic: bool = True,
        compare_semantic: bool = False,
    ) -> dict[str, Any]:
        self.calls.append(
            f"eval:{window_commits}:{max_files_per_commit}:{top_k}:{tier}:{use_semantic}:{compare_semantic}"
        )
        return {
            "status": "ok",
            "mode": "lexical",
            "tier": tier,
            "top_k": top_k,
            "commits_evaluated": 3,
            "commits_scanned": 4,
            "search_recall_at_k": 0.8,
            "search_mrr": 0.75,
            "context_hit_rate": 0.9,
            "context_component_recall": 0.85,
            "context_file_recall": 0.7,
            "mean_context_tokens": 220.0,
            "duration_ms": 12.3,
            "semantic_comparison": {
                "status": "ok",
                "lexical": {
                    "search_recall_at_k": 0.8,
                    "search_mrr": 0.75,
                    "context_hit_rate": 0.9,
                    "context_component_recall": 0.85,
                },
                "hybrid_rrf": {
                    "search_recall_at_k": 0.9,
                    "search_mrr": 0.8,
                    "context_hit_rate": 0.9,
                    "context_component_recall": 0.8,
                },
                "delta": {
                    "search_recall_at_k": 0.1,
                    "search_mrr": 0.05,
                    "context_hit_rate": 0.0,
                    "context_component_recall": -0.05,
                },
            }
            if compare_semantic
            else None,
            "blind_spot_components": [
                {
                    "component_id": "CMP-DEMO",
                    "title": "Demo Component",
                    "commits": 2,
                    "context_recall": 0.5,
                    "sample_missed_subjects": ["fix demo edge case"],
                }
            ],
            "note": "deterministic offline replay",
        }

    def get_affected_tests(self, changed_files: list[str], include_cochange: bool = True) -> list[dict[str, Any]]:
        self.calls.append(f"affected_tests:{','.join(changed_files)}:{include_cochange}")
        return [
            {
                "tier": "direct_invariant",
                "target": "tests/test_demo.py::test_inv_demo",
                "file": "tests/test_demo.py",
                "reasons": ["INV-DEMO", "extra reason"],
            }
        ]


def test_inv_cli_index_command_decomposition(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify INV-CLI-INDEX-COMMAND-DECOMPOSITION: 4 modules strictly < 650 LOC, acyclic top-level import DAG,
    all 12 subcommands registered on index_app with exact facade re-export identity, and monkeypatch propagation
    through eidos.cli.index_commands.get_architectural_index."""
    # 1. All 4 modules exist and are strictly < 650 LOC.
    for dotted, path in _INDEX_MODULE_PATHS.items():
        assert path.is_file(), f"Missing decomposed module: {dotted} ({path})"
        loc = len(path.read_text(encoding="utf-8").splitlines())
        assert loc < 650, f"{dotted} has {loc} LOC (must be strictly < 650)"

    # 2. Strict acyclic module-level import DAG across the 4 index_* modules.
    graph: dict[str, set[str]] = {}
    for dotted, path in _INDEX_MODULE_PATHS.items():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        deps: set[str] = set()
        for node in tree.body:
            if isinstance(node, ast.ImportFrom) and node.module:
                if node.module in _INDEX_MODULE_PATHS:
                    deps.add(node.module)
                deps.update(
                    f"{node.module}.{alias.name}"
                    for alias in node.names
                    if f"{node.module}.{alias.name}" in _INDEX_MODULE_PATHS
                )
            elif isinstance(node, ast.Import):
                deps.update(alias.name for alias in node.names if alias.name in _INDEX_MODULE_PATHS)
        graph[dotted] = deps - {dotted}

    assert graph["eidos.cli.index_helpers"] == set(), (
        f"Leaf helper has sibling deps: {graph['eidos.cli.index_helpers']}"
    )
    assert graph["eidos.cli.index_query_commands"] == {"eidos.cli.index_helpers"}
    assert graph["eidos.cli.index_analytics_commands"] == {"eidos.cli.index_helpers"}
    assert graph["eidos.cli.index_commands"] == {
        "eidos.cli.index_helpers",
        "eidos.cli.index_query_commands",
        "eidos.cli.index_analytics_commands",
    }

    # Verify topological acyclicity via Kahn's algorithm.
    indegree = {m: len(deps) for m, deps in graph.items()}
    ready = [m for m, deg in indegree.items() if deg == 0]
    visited: list[str] = []
    while ready:
        cur = ready.pop()
        visited.append(cur)
        for mod, deps in graph.items():
            if cur in deps:
                indegree[mod] -= 1
                if indegree[mod] == 0:
                    ready.append(mod)
    assert len(visited) == len(_INDEX_MODULE_PATHS), f"Cycle detected in index_* modules: {graph}"

    # Verify fresh-interpreter standalone and reverse-order imports succeed cleanly.
    src_root = str(REPO_ROOT / "src")
    mod_names = sorted(_INDEX_MODULE_PATHS)
    import_snippet = "import importlib, sys\nfor n in sys.argv[1:]:\n    importlib.import_module(n)\n"
    for order in [[m] for m in mod_names] + [list(reversed(mod_names))]:
        proc = subprocess.run(
            [sys.executable, "-c", import_snippet, *order],
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONPATH": src_root},
        )
        assert proc.returncode == 0, f"Fresh import failed for {order}: {proc.stderr}"

    # 3. All 12 subcommands registered on index_app in exact canonical order + AST CLI contract parity.
    click_index_group = typer.main.get_command(facade_mod.index_app)
    assert isinstance(click_index_group, TyperGroup)
    assert list(click_index_group.commands.keys()) == _EXPECTED_SUBCOMMANDS

    _, subs_by_group, _, _, sub_pos_args, _, _ = _extract_python_cli_model(REPO_ROOT / "src/eidos/cli/main.py", "")
    assert sorted(subs_by_group["index"]) == sorted(_EXPECTED_SUBCOMMANDS)
    assert sub_pos_args[("index", "search")] == [("query", None, True)]
    assert sub_pos_args[("index", "blast-radius")] == [("symbol_or_path", "SYMBOL_OR_PATH", True)]
    assert sub_pos_args[("index", "find-symbol")] == [("query", None, True)]
    assert sub_pos_args[("index", "find-references")] == [("symbol", "SYMBOL", True)]
    assert sub_pos_args[("index", "semantic")] == [("action", "ACTION", False)]

    # 4. Exact facade re-export object identity for all commands, helpers, and constants.
    assert facade_mod.index_search_cmd is query_mod.index_search_cmd
    assert facade_mod.index_blast_radius_cmd is query_mod.index_blast_radius_cmd
    assert facade_mod.index_repo_map_cmd is query_mod.index_repo_map_cmd
    assert facade_mod.index_find_symbol_cmd is query_mod.index_find_symbol_cmd
    assert facade_mod.index_find_references_cmd is query_mod.index_find_references_cmd

    assert facade_mod.index_semantic_cmd is analytics_mod.index_semantic_cmd
    assert facade_mod.index_health_cmd is analytics_mod.index_health_cmd
    assert facade_mod.index_eval_cmd is analytics_mod.index_eval_cmd
    assert facade_mod.index_affected_tests_cmd is analytics_mod.index_affected_tests_cmd

    for helper_name in (
        "_DEFAULT_GET_ARCHITECTURAL_INDEX",
        "_PHP_FQCN_QUERY_RE",
        "_VALID_SEMANTIC_MODELS",
        "_is_php_fqcn_query",
        "_nested_subproject_hints",
        "_print_nested_subproject_tip",
        "_resolve_index_workspace",
        "_open_cli_index",
        "_run_with_semantic_progress",
        "_print_semantic_sync_summary",
        "_expand_affected_test_file_targets",
    ):
        assert getattr(facade_mod, helper_name) is getattr(helpers_mod, helper_name), (
            f"Facade re-export identity mismatch for {helper_name}"
        )

    # 5. Monkeypatch propagation through eidos.cli.index_commands.get_architectural_index across ALL 11 subcommands
    #    (using legacy single-arg `eidos_dir=None` lambda to also exercise _open_cli_index TypeError fallback).
    eidos_dir = _make_minimal_workspace(tmp_path)
    calls: list[str] = []
    stub_idx = _StubIndex(calls)
    monkeypatch.setattr("eidos.cli.index_commands.get_architectural_index", lambda eidos_dir=None: stub_idx)

    command_matrix: list[tuple[list[str], str]] = [
        (["index", "status", "-p", str(eidos_dir), "--json"], "status"),
        (["index", "sync", "--no-semantic", "-p", str(eidos_dir), "--json"], "sync:False"),
        (["index", "search", "demo", "-p", str(eidos_dir), "--json"], "search:demo:10:True"),
        (["index", "blast-radius", "CMP-DEMO", "-p", str(eidos_dir), "--json"], "blast_walk:CMP-DEMO:2:inferred"),
        (["index", "repo-map", "-p", str(eidos_dir), "--json"], "repo_map:1500"),
        (["index", "find-symbol", "run_demo", "-p", str(eidos_dir), "--json"], "find_symbol:run_demo:20"),
        (["index", "find-references", "run_demo", "-p", str(eidos_dir), "--json"], "find_references:run_demo:50:True"),
        (["index", "semantic", "status", "-p", str(eidos_dir), "--json"], "semantic_status"),
        (["index", "health", "-p", str(eidos_dir), "--json"], "health"),
        (["index", "eval", "-p", str(eidos_dir), "--json"], "eval:100:15:5:guardrails:True:False"),
        (
            ["index", "affected-tests", "-f", "src/demo.py", "-p", str(eidos_dir), "--json"],
            "affected_tests:src/demo.py:True",
        ),
    ]
    for cli_args, expected_call in command_matrix:
        res = runner.invoke(app, cli_args)
        assert res.exit_code == 0, f"Command {cli_args} failed: {res.output}"
        assert expected_call in calls, f"Expected stub call {expected_call!r} missing for {cli_args}; saw {calls}"
        json.loads(res.stdout)


def test_index_facade_monkeypatch_and_rich_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise facade monkeypatch hooks (console, _open_cli_index, route_git_diff_workspaces) and Rich rendering paths across all 4 modules."""
    eidos_dir = _make_minimal_workspace(tmp_path)
    calls: list[str] = []
    stub_idx = _StubIndex(calls)

    # Capture Rich output through a monkeypatched facade console to prove console hook propagation.
    captured_console = Console(record=True, width=120, force_terminal=False)
    monkeypatch.setattr(facade_mod, "console", captured_console)
    monkeypatch.setattr(facade_mod, "get_architectural_index", lambda **kw: stub_idx)

    # Rich rendering across status, sync, query commands, semantic, health, eval, and affected-tests.
    for cli_args in (
        ["index", "status", "-p", str(eidos_dir)],
        ["index", "sync", "--force", "--no-semantic", "-p", str(eidos_dir)],
        ["index", "sync", "--no-semantic", "-p", str(eidos_dir)],
        ["index", "search", "demo", "-p", str(eidos_dir)],
        ["index", "blast-radius", "CMP-DEMO", "-p", str(eidos_dir)],
        ["index", "repo-map", "-p", str(eidos_dir)],
        ["index", "find-symbol", "run_demo", "-p", str(eidos_dir)],
        ["index", "find-references", "run_demo", "-p", str(eidos_dir)],
        ["index", "semantic", "status", "-p", str(eidos_dir)],
        ["index", "semantic", "setup", "-p", str(eidos_dir)],
        ["index", "semantic", "sync", "-p", str(eidos_dir)],
        ["index", "health", "-p", str(eidos_dir)],
        ["index", "eval", "--compare-semantic", "-p", str(eidos_dir)],
        ["index", "affected-tests", "-f", "src/demo.py", "-p", str(eidos_dir)],
    ):
        res = runner.invoke(app, cli_args)
        assert res.exit_code == 0, f"Rich command {cli_args} failed: {res.output}"

    exported = captured_console.export_text()
    assert "Eidos Architectural Knowledge Graph Index" in exported
    assert "Architectural Search Results" in exported
    assert "Blast Radius for" in exported
    assert "Code Symbols matching" in exported
    assert "AST References to" in exported
    assert "Eidos Semantic Embedding Index" in exported
    assert "Eidos Architecture Governance Health Scorecard" in exported
    assert "Top Architectural Hotspots" in exported
    assert "Shadow Boundary Violations" in exported
    assert "Lexical BM25 vs. Hybrid RRF Comparison" in exported
    assert "Blind-Spot Components" in exported
    assert "Diff-Scoped Affected Tests" in exported

    # Direct facade _open_cli_index monkeypatch propagates into query and analytics modules.
    open_calls: list[Path] = []

    def _custom_open(ws: Any) -> Any:
        open_calls.append(ws.eidos_dir)
        return stub_idx

    monkeypatch.setattr(facade_mod, "_open_cli_index", _custom_open)
    assert runner.invoke(app, ["index", "search", "hook", "-p", str(eidos_dir), "--json"]).exit_code == 0
    assert runner.invoke(app, ["index", "health", "-p", str(eidos_dir), "--json"]).exit_code == 0
    assert len(open_calls) == 2

    # Direct facade resolve_cli_workspace monkeypatch propagates through _resolve_index_workspace.
    ws_sentinel = object()
    monkeypatch.setattr(facade_mod, "resolve_cli_workspace", lambda *a, **kw: ws_sentinel)
    assert helpers_mod._resolve_index_workspace(eidos_dir) is ws_sentinel

    # _resolve_facade falls back cleanly to local_val when index_commands is absent from sys.modules.
    sentinel = object()
    saved_mod = sys.modules.pop("eidos.cli.index_commands", None)
    try:
        assert helpers_mod._resolve_facade("get_architectural_index", sentinel) is sentinel
    finally:
        if saved_mod is not None:
            sys.modules["eidos.cli.index_commands"] = saved_mod


def test_index_status_sync_and_query_edge_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Rich status badges, foreground semantic sync success/error paths, empty query tips, and nested hints."""
    eidos_dir = _make_minimal_workspace(tmp_path)
    captured = Console(record=True, width=140, force_terminal=False)
    monkeypatch.setattr(facade_mod, "console", captured)

    # 1. Status telemetry badges across all cochange and semantic states + minimal AST payload (no 'classes' key).
    base_status = _StubIndex([]).get_index_status()
    status_variants: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = [
        (
            {"engine": "python-ast"},
            {"status": "disabled"},
            {"state": "syncing", "fresh_entities": 1, "total_embeddable_entities": 3, "stale_or_missing_entities": 2},
        ),
        (
            {"engine": "ast-grep"},
            {"status": "shallow_or_young", "commits_ingested": 1},
            {
                "state": "stale",
                "fresh_entities": 2,
                "total_embeddable_entities": 3,
                "stale_or_missing_entities": 1,
                "max_inline_refresh": 5,
            },
        ),
        (
            {"engine": "ast-grep"},
            {"status": "non_git"},
            {
                "state": "stale",
                "fresh_entities": 0,
                "total_embeddable_entities": 12,
                "stale_or_missing_entities": 12,
                "max_inline_refresh": 5,
            },
        ),
        (
            {"engine": "ast-grep"},
            {"status": "custom_cc"},
            {
                "state": "incomplete",
                "fresh_entities": 1,
                "total_embeddable_entities": 3,
                "stale_or_missing_entities": 2,
            },
        ),
        (
            {"engine": "ast-grep"},
            {"status": "ok"},
            {
                "state": "not_synced",
                "fresh_entities": 0,
                "total_embeddable_entities": 3,
                "stale_or_missing_entities": 3,
            },
        ),
        ({"engine": "ast-grep"}, {"status": "ok"}, {"state": "not_provisioned"}),
        ({"engine": "ast-grep"}, {"status": "ok"}, {"state": "not_installed"}),
        ({"engine": "ast-grep"}, {"status": "ok"}, {"state": "disabled"}),
        ({"engine": "ast-grep"}, {"status": "ok"}, {"state": "custom_sem"}),
    ]

    class _VarStatusIdx(_StubIndex):
        def __init__(self, status_payload: dict[str, Any]) -> None:
            super().__init__([])
            self._status_payload = status_payload

        def get_index_status(self) -> dict[str, Any]:
            return self._status_payload

    for ast_info, cochange_info, sem_info in status_variants:
        payload = {**base_status, "ast": ast_info, "cochange": cochange_info, "semantic": sem_info}
        var_idx = _VarStatusIdx(payload)
        monkeypatch.setattr(facade_mod, "get_architectural_index", lambda _idx=var_idx, **kw: _idx)
        res = runner.invoke(app, ["index", "status", "-p", str(eidos_dir)])
        assert res.exit_code == 0, res.output

    # 2. Foreground semantic sync inside `eidos index sync`: success path (Rich + JSON) and exception path (Rich + JSON).
    class _SemPendingIdx(_StubIndex):
        def get_semantic_status(self) -> dict[str, Any]:
            return {
                "runtime_available": True,
                "model_ready": True,
                "stale_or_missing_embeddings": 2,
            }

    monkeypatch.setattr(facade_mod, "get_architectural_index", lambda **kw: _SemPendingIdx([]))
    res_sync_rich = runner.invoke(app, ["index", "sync", "--semantic", "-p", str(eidos_dir)])
    assert res_sync_rich.exit_code == 0, res_sync_rich.output
    res_sync_json = runner.invoke(app, ["index", "sync", "--semantic", "-p", str(eidos_dir), "--json"])
    assert res_sync_json.exit_code == 0, res_sync_json.output
    assert json.loads(res_sync_json.stdout)["semantic"]["status"] == "synchronized"

    class _SemErrorIdx(_SemPendingIdx):
        def sync_semantic(self, force: bool = False, progress_cb: Any = None) -> dict[str, Any]:
            raise RuntimeError("onnx runtime boom")

    monkeypatch.setattr(facade_mod, "get_architectural_index", lambda **kw: _SemErrorIdx([]))
    res_err_rich = runner.invoke(app, ["index", "sync", "--semantic", "-p", str(eidos_dir)])
    assert res_err_rich.exit_code == 0, res_err_rich.output
    res_err_json = runner.invoke(app, ["index", "sync", "--semantic", "-p", str(eidos_dir), "--json"])
    assert res_err_json.exit_code == 0, res_err_json.output
    assert json.loads(res_err_json.stdout)["semantic"]["status"] == "error"

    # 3. Empty query results + nested subproject hints across search, blast-radius, repo-map, find-symbol, find-references.
    class _EmptyQueryIdx(_StubIndex):
        def query_fts(self, query: str, limit: int = 10, use_semantic: bool = True) -> list[dict[str, Any]]:
            return []

        def resolve_blast_radius_targets(self, target: str) -> list[str]:
            return []

        def find_symbol(self, query: str, limit: int = 20) -> list[dict[str, Any]]:
            return []

        def find_references(self, symbol: str, limit: int = 50, include_tests: bool = True) -> list[dict[str, Any]]:
            return []

    monkeypatch.setattr(facade_mod, "get_architectural_index", lambda **kw: _EmptyQueryIdx([]))
    monkeypatch.setattr(facade_mod, "_nested_subproject_hints", lambda _p: ["services/api/eidos"])

    for cli_args in (
        ["index", "search", "missing", "-p", str(eidos_dir)],
        ["index", "search", "missing", "-p", str(eidos_dir), "--json"],
        ["index", "blast-radius", "CMP-MISSING", "-p", str(eidos_dir)],
        ["index", "repo-map", "-p", str(eidos_dir)],
        ["index", "repo-map", "-p", str(eidos_dir), "--json"],
        ["index", "find-symbol", "missing", "-p", str(eidos_dir)],
        ["index", "find-symbol", "missing", "-p", str(eidos_dir), "--json"],
        ["index", "find-references", "missing", "-p", str(eidos_dir)],
        ["index", "find-references", "missing", "-p", str(eidos_dir), "--json"],
    ):
        res = runner.invoke(app, cli_args)
        assert res.exit_code == 0, f"Empty/nested command {cli_args} failed: {res.output}"
        if "--json" in cli_args:
            assert json.loads(res.stdout)["nested_subprojects"] == ["services/api/eidos"]

    text = captured.export_text()
    assert "AST Symbol Mappings:" in text
    assert "SYNCING (Semantic sync active)" in text
    assert "INCOMPLETE (BM25 fallback)" in text
    assert "NOT PROVISIONED" in text
    assert "NOT INSTALLED" in text
    assert "Semantic sync failed:" in text
    assert "Tip: Nested monorepo sub-projects also exist" in text
