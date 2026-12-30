"""Regression & architectural invariant tests for decomposed backend orchestrators and DriftEvalContext (DLT-2026-217)."""

from __future__ import annotations

import ast
import dataclasses
import importlib
from pathlib import Path

import pytest

from eidos.core.spec.models import ValidationReport
from eidos.core.workspace.config import EidosConfig
from eidos.vcs.drift import DriftEvalContext
from eidos.vcs.snapshot import DriftEvalContext as SnapshotDriftEvalContext


def _module_loc(repo_root: Path, dotted: str) -> int:
    rel = repo_root / "src" / dotted.replace(".", "/")
    py_file = rel.with_suffix(".py")
    if not py_file.is_file():
        py_file = rel / "__init__.py"
    return len(py_file.read_text(encoding="utf-8").splitlines())


def _function_span_lines(file_path: Path, func_name: str) -> int:
    tree = ast.parse(file_path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == func_name:
            assert node.end_lineno is not None
            return node.end_lineno - node.lineno + 1
    raise AssertionError(f"Function {func_name} not found in {file_path}")


def test_inv_orchestrator_typed_pipeline_stages(tmp_path: Path) -> None:
    """Verify INV-ORCHESTRATOR-TYPED-PIPELINE-STAGES: decomposed orchestrators (<1,200 LOC, concise coordinators),
    acyclic stage modules, exact identity re-exports, and immutable DriftEvalContext snapshot/working-tree isolation."""
    repo_root = Path(__file__).resolve().parent.parent

    # 1. All 14 modules across the 4 decomposed backend orchestrators stay strictly < 1,200 LOC.
    modules = (
        "eidos.core.index.context",
        "eidos.core.index.context.resolve",
        "eidos.core.index.context.expand",
        "eidos.core.index.context.rank",
        "eidos.core.index.sync",
        "eidos.core.index.sync.write_phases",
        "eidos.vcs.drift",
        "eidos.vcs.drift_stages",
        "eidos.vcs.drift_deltas",
        "eidos.vcs.snapshot",
        "eidos.vcs.structural",
        "eidos.core.spec.contracts.cli",
        "eidos.core.spec.contracts.cli_lazy",
        "eidos.core.spec.contracts.cli_python",
    )
    for mod in modules:
        loc = _module_loc(repo_root, mod)
        assert loc < 1200, f"{mod} has {loc} LOC (must be < 1200)"

    # 2. The 4 former monolithic orchestrator coordinators are now concise stage dispatchers.
    assert (
        _function_span_lines(repo_root / "src/eidos/core/index/context/__init__.py", "build_tiered_context_slice") < 90
    )
    assert (
        _function_span_lines(repo_root / "src/eidos/core/index/sync/__init__.py", "_apply_sync_write_transaction") < 60
    )
    assert _function_span_lines(repo_root / "src/eidos/vcs/drift.py", "detect_drift") < 300
    assert (
        _function_span_lines(repo_root / "src/eidos/core/spec/contracts/cli_python.py", "_extract_python_cli_model")
        < 30
    )

    # 3. Exact facade re-export identity across all decomposed packages.
    assert DriftEvalContext is SnapshotDriftEvalContext
    drift_stages_mod = importlib.import_module("eidos.vcs.drift_stages")
    drift_deltas_mod = importlib.import_module("eidos.vcs.drift_deltas")
    for sym in (
        "_ActiveDeltaTargetsStageResult",
        "_SEMVER_RE",
        "_VER_FAIL_RE",
        "_semver_key",
        "_collect_active_delta_targets",
        "_verify_newly_applied_deltas",
        "_find_ready_to_apply_deltas",
    ):
        assert getattr(drift_stages_mod, sym) is getattr(drift_deltas_mod, sym)

    ctx_mod = importlib.import_module("eidos.core.index.context")
    ctx_resolve = importlib.import_module("eidos.core.index.context.resolve")
    ctx_expand = importlib.import_module("eidos.core.index.context.expand")
    ctx_rank = importlib.import_module("eidos.core.index.context.rank")
    assert ctx_mod._resolve_file_seeds is ctx_resolve._resolve_file_seeds
    assert ctx_mod._expand_1hop_dependencies is ctx_expand._expand_1hop_dependencies
    assert ctx_mod._assemble_and_rank_context_slice is ctx_rank._assemble_and_rank_context_slice

    sync_mod = importlib.import_module("eidos.core.index.sync")
    sync_phases = importlib.import_module("eidos.core.index.sync.write_phases")
    assert sync_mod._SyncWriteContext is sync_phases._SyncWriteContext
    assert sync_mod._finalize_sync_metadata_and_cochange is sync_phases._finalize_sync_metadata_and_cochange

    cli_mod = importlib.import_module("eidos.core.spec.contracts.cli")
    cli_lazy = importlib.import_module("eidos.core.spec.contracts.cli_lazy")
    cli_python = importlib.import_module("eidos.core.spec.contracts.cli_python")
    assert cli_mod._extract_lazy_cli_registry_entries is cli_lazy._extract_lazy_cli_registry_entries
    assert cli_mod._extract_python_cli_model is cli_python._extract_python_cli_model
    assert cli_mod._PythonCliExtractor is cli_python._PythonCliExtractor

    # 4. DriftEvalContext immutability, snapshot isolation, path/report/boundary remapping, and fetch_versions guard.
    repo = tmp_path / "repo"
    snap = tmp_path / "eidos_head_snap"
    (repo / "eidos").mkdir(parents=True)
    (snap / "eidos").mkdir(parents=True)

    captured_paths: list[str] = []

    def _fake_fetch(rel_p: str) -> tuple[str | None, str | None]:
        captured_paths.append(rel_p)
        return ("old", "new")

    snap_ctx = DriftEvalContext(
        repo_root=repo,
        raw_repo_root=repo,
        eidos_dir=repo / "eidos",
        raw_eidos_dir=repo / "eidos",
        eval_root=snap,
        eval_eidos=snap / "eidos",
        eval_config_root=snap,
        eval_config_eidos=snap / "eidos",
        snap_root=snap,
        git_root=repo,
        git_sub_prefix="",
        eidos_rel_prefix="eidos",
        system_spec_paths=("eidos/system.md", "eidos/architecture/system-architecture.md"),
        base_ref="main",
        resolved_base_ref="main",
        resolved_merge_base="deadbeef",
        head_ref="HEAD",
        effective_uncommitted=False,
        effective_strict=False,
        eval_config=EidosConfig(),
        eval_config_errors=(),
        repo_config_override=None,
        workspace=None,
        eidos_symlink_or_escape=False,
        eidos_dir_error="",
        _fetch_versions_fn=_fake_fetch,
    )

    assert dataclasses.is_dataclass(snap_ctx)
    with pytest.raises(dataclasses.FrozenInstanceError):
        snap_ctx.eval_root = repo  # type: ignore[misc]  # ty: ignore[invalid-assignment]

    assert snap_ctx.is_snapshot is True
    assert snap_ctx.snap_git_root == repo
    assert snap_ctx.snap_source_ref == "HEAD"
    assert snap_ctx.remap_path(f"{snap.resolve().as_posix()}/eidos/system.md") == "eidos/system.md"
    assert snap_ctx.fetch_versions("src/app.py") == ("old", "new")
    assert captured_paths == ["src/app.py"]

    report = ValidationReport(
        schema_errors={
            f"{snap.resolve().as_posix()}/eidos/system.md": [f"err at {snap.resolve().as_posix()}/src/a.py"]
        },
        broken_references=[f"broken {snap.resolve().as_posix()}/eidos/a.md"],
        warnings=[f"warn {snap.resolve().as_posix()}/eidos/b.md"],
    )
    snap_ctx.remap_validation_report(report)
    assert "eidos/system.md" in report.schema_errors
    assert report.schema_errors["eidos/system.md"] == ["err at src/a.py"]
    assert report.broken_references == ["broken eidos/a.md"]
    assert report.warnings == ["warn eidos/b.md"]

    remapped_b = snap_ctx.remap_boundary_records(
        [
            {
                "rule": "tier",
                "spec_path": f"{snap.resolve().as_posix()}/eidos/architecture/system-architecture.md",
                "evidence": [f"{snap.resolve().as_posix()}/src/a.py -> src/b.py"],
            }
        ]
    )
    assert remapped_b[0]["spec_path"] == "eidos/architecture/system-architecture.md"
    assert remapped_b[0]["evidence"] == ["src/a.py -> src/b.py"]

    eval_ws = snap_ctx.build_eval_workspace()
    assert eval_ws.resolved_repo_root == snap
    assert eval_ws.resolved_eidos_dir == snap / "eidos"

    wt_ctx = dataclasses.replace(
        snap_ctx,
        eval_root=repo,
        eval_eidos=repo / "eidos",
        snap_root=None,
        effective_uncommitted=True,
        _fetch_versions_fn=None,
    )
    assert wt_ctx.is_snapshot is False
    assert wt_ctx.snap_git_root is None
    assert wt_ctx.snap_source_ref is None
    with pytest.raises(RuntimeError, match="no version fetcher bound"):
        wt_ctx.fetch_versions("src/app.py")


def test_filter_sibling_relocated_barrel_imports_only_excludes_moved_imports() -> None:
    """Relocating an import-only symbol from __init__.py to a same-owner sibling must not trigger stale_removed_symbol,
    while genuinely deleted definitions or unreferenced imports remain flagged."""
    from eidos.vcs.structural import _filter_sibling_relocated_symbols, _SymbolMapCache

    init_old = (
        "from ext.mod import moved_helper, dropped_helper\n"
        "def deleted_local_api() -> int:\n"
        "    return moved_helper() + dropped_helper()\n"
    )
    init_new = "from pkg.stage import run_stage\n"
    sibling_new = "from ext.mod import moved_helper\ndef run_stage() -> int:\n    return moved_helper()\n"
    other_owner_new = "from ext.mod import dropped_helper\ndef unrelated() -> int:\n    return dropped_helper()\n"

    smap = _SymbolMapCache(
        {
            "src/pkg/__init__.py": (init_old, init_new),
            "src/pkg/stage.py": (None, sibling_new),
            "src/other/mod.py": (None, other_owner_new),
        }
    )
    mappings = [
        ("src/pkg/__init__.py", "CMP-PKG", "eidos/architecture/components/pkg.md"),
        ("src/pkg/stage.py", "CMP-PKG", "eidos/architecture/components/pkg.md"),
        ("src/other/mod.py", "CMP-OTHER", "eidos/architecture/components/other.md"),
    ]
    remaining = _filter_sibling_relocated_symbols(
        ["moved_helper", "dropped_helper", "deleted_local_api"],
        cf="src/pkg/__init__.py",
        cid="CMP-PKG",
        all_comp_mappings=mappings,
        smap=smap,
    )
    assert remaining == ["dropped_helper", "deleted_local_api"]
