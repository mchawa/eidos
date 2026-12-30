"""Decomposition, acyclic import DAG, LOC ceiling, and unit tests for eidos.vcs.drift_deltas."""

from __future__ import annotations

import ast
import importlib
from pathlib import Path
from typing import Any

import pytest

from eidos.core.spec.models import ValidationReport
from eidos.core.workspace.config import EidosConfig
from eidos.vcs import drift, drift_deltas
from eidos.vcs.diff import ChangedFilesClassification
from eidos.vcs.snapshot import DriftEvalContext

REPO_ROOT = Path(__file__).resolve().parent.parent
MAX_DRIFT_DECOMPOSED_LOC = 800

MOVED_DELTA_STAGE_SYMBOLS: tuple[str, ...] = (
    "_ActiveDeltaTargetsStageResult",
    "_SEMVER_RE",
    "_VER_FAIL_RE",
    "_semver_key",
    "_collect_active_delta_targets",
    "_verify_newly_applied_deltas",
    "_find_ready_to_apply_deltas",
)


def _collect_imported_modules(file_path: Path, package: str) -> set[str]:
    """Collect every imported module name (top-level and local, absolute and relative, plus import_module)."""
    tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
    pkg_parts = package.split(".")
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                base = pkg_parts[: len(pkg_parts) - (node.level - 1)]
                mod = ".".join([*base, node.module]) if node.module else ".".join(base)
            else:
                mod = node.module or ""
            if mod:
                imported.add(mod)
                for alias in node.names:
                    if alias.name != "*":
                        imported.add(f"{mod}.{alias.name}")
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "import_module"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            imported.add(node.args[0].value)
    return imported


def _make_ctx(
    repo: Path,
    *,
    snap: Path | None = None,
    effective_uncommitted: bool = True,
    eidos_symlink_or_escape: bool = False,
    idx: Any = None,
    fetch_fn: Any = None,
) -> DriftEvalContext:
    eval_root = snap if snap is not None else repo
    return DriftEvalContext(
        repo_root=repo,
        raw_repo_root=repo,
        eidos_dir=repo / "eidos",
        raw_eidos_dir=repo / "eidos",
        eval_root=eval_root,
        eval_eidos=eval_root / "eidos",
        eval_config_root=eval_root,
        eval_config_eidos=eval_root / "eidos",
        snap_root=snap,
        git_root=repo,
        git_sub_prefix="",
        eidos_rel_prefix="eidos",
        system_spec_paths=("eidos/system.md", "eidos/architecture/system-architecture.md"),
        base_ref="main",
        resolved_base_ref="main",
        resolved_merge_base=None,
        head_ref="HEAD",
        effective_uncommitted=effective_uncommitted,
        effective_strict=False,
        eval_config=EidosConfig(),
        eval_config_errors=(),
        repo_config_override=None,
        workspace=None,
        eidos_symlink_or_escape=eidos_symlink_or_escape,
        eidos_dir_error="",
        idx=idx,
        _fetch_versions_fn=fetch_fn,
    )


def test_drift_deltas_loc_ceilings_acyclic_dag_and_exact_reexports() -> None:
    """Verify <800 LOC on drift_stages & drift_deltas, strictly acyclic imports, and exact facade identity."""
    stages_path = REPO_ROOT / "src" / "eidos" / "vcs" / "drift_stages.py"
    deltas_path = REPO_ROOT / "src" / "eidos" / "vcs" / "drift_deltas.py"

    assert stages_path.is_file()
    assert deltas_path.is_file()

    stages_loc = len(stages_path.read_text(encoding="utf-8").splitlines())
    deltas_loc = len(deltas_path.read_text(encoding="utf-8").splitlines())
    assert stages_loc < MAX_DRIFT_DECOMPOSED_LOC, (
        f"drift_stages.py has {stages_loc} LOC (must be < {MAX_DRIFT_DECOMPOSED_LOC})"
    )
    assert deltas_loc < MAX_DRIFT_DECOMPOSED_LOC, (
        f"drift_deltas.py has {deltas_loc} LOC (must be < {MAX_DRIFT_DECOMPOSED_LOC})"
    )

    # Strict acyclic import DAG: drift_deltas must never import drift_stages or drift;
    # drift_stages must never import drift.
    deltas_imports = _collect_imported_modules(deltas_path, "eidos.vcs")
    forbidden_in_deltas = {
        m
        for m in deltas_imports
        if m in ("eidos.vcs.drift_stages", "eidos.vcs.drift")
        or m.startswith(("eidos.vcs.drift_stages.", "eidos.vcs.drift."))
    }
    assert not forbidden_in_deltas, f"drift_deltas.py has cyclic imports: {sorted(forbidden_in_deltas)}"

    stages_imports = _collect_imported_modules(stages_path, "eidos.vcs")
    forbidden_in_stages = {m for m in stages_imports if m == "eidos.vcs.drift" or m.startswith("eidos.vcs.drift.")}
    assert not forbidden_in_stages, f"drift_stages.py has cyclic imports: {sorted(forbidden_in_stages)}"
    assert "eidos.vcs.drift_deltas" in stages_imports

    # Exact object identity re-exports on drift_stages (and transitive identity on drift).
    stages_mod = importlib.import_module("eidos.vcs.drift_stages")
    deltas_mod = importlib.import_module("eidos.vcs.drift_deltas")
    for sym in MOVED_DELTA_STAGE_SYMBOLS:
        assert hasattr(deltas_mod, sym), f"drift_deltas missing {sym}"
        assert hasattr(stages_mod, sym), f"drift_stages missing re-export {sym}"
        assert getattr(stages_mod, sym) is getattr(deltas_mod, sym), (
            f"drift_stages.{sym} must be exact same object as drift_deltas.{sym}"
        )

    assert drift._ActiveDeltaTargetsStageResult is drift_deltas._ActiveDeltaTargetsStageResult
    assert drift._collect_active_delta_targets is drift_deltas._collect_active_delta_targets


def test_semver_key_parsing() -> None:
    """Verify _semver_key parses canonical X.Y.Z strings and rejects non-semver values."""
    assert drift_deltas._semver_key("1.2.3") == (1, 2, 3)
    assert drift_deltas._semver_key(" 0.12.34 ") == (0, 12, 34)
    assert drift_deltas._semver_key("1.2") is None
    assert drift_deltas._semver_key("v1.2.3") is None
    assert drift_deltas._semver_key("") is None


def test_staged_snapshot_delta_ref_lifecycle(tmp_path: Path) -> None:
    """Verify _staged_snapshot_delta_ref safely materializes and cleans up snapshot blobs via safe_fs."""
    repo = tmp_path / "repo"
    snap = tmp_path / "snap"
    (repo / "eidos").mkdir(parents=True)
    (snap / "eidos").mkdir(parents=True)

    snap_ctx = _make_ctx(repo, snap=snap, effective_uncommitted=False)
    rel = "eidos/deltas/dlt-2026-999-temp.md"
    expected_path = snap / rel

    # 1. Absent on snapshot disk + non-None content -> staged then cleaned up even on exception.
    with (
        pytest.raises(RuntimeError, match="boom"),
        drift_deltas._staged_snapshot_delta_ref(snap_ctx, rel, "DLT-2026-999", "---\nid: DLT-2026-999\n---\n") as ref,
    ):
        assert ref == str(expected_path)
        assert expected_path.is_file()
        assert "DLT-2026-999" in expected_path.read_text(encoding="utf-8")
        raise RuntimeError("boom")
    assert not expected_path.exists()

    # 2. Existing file on snapshot disk -> yielded without deleting on exit.
    expected_path.parent.mkdir(parents=True, exist_ok=True)
    expected_path.write_text("---\nid: DLT-2026-999\n---\n", encoding="utf-8")
    with drift_deltas._staged_snapshot_delta_ref(snap_ctx, rel, "DLT-2026-999", "ignored") as ref:
        assert ref == str(expected_path)
    assert expected_path.is_file()

    # 3. Working-tree mode (snap_root=None) with absent file -> falls back to delta ID without writing.
    wt_ctx = _make_ctx(repo, snap=None, effective_uncommitted=True)
    missing_rel = "eidos/deltas/dlt-2026-998-missing.md"
    with drift_deltas._staged_snapshot_delta_ref(wt_ctx, missing_rel, "DLT-2026-998", "content") as ref:
        assert ref == "DLT-2026-998"
    assert not (repo / missing_rel).exists()


def test_collect_active_delta_targets_edge_cases(tmp_path: Path) -> None:
    """Cover symlink-escape short-circuit, skipped filenames/deletions, and index fallback in Stage 2."""
    repo = tmp_path / "repo"
    (repo / "eidos" / "deltas").mkdir(parents=True)

    # 1. Symlink/escape flag fails closed with empty Stage 2 result.
    esc_ctx = _make_ctx(repo, eidos_symlink_or_escape=True)
    esc_res = drift_deltas._collect_active_delta_targets(
        esc_ctx, ChangedFilesClassification(delta_files=["eidos/deltas/dlt-1.md"])
    )
    assert esc_res == drift_deltas._ActiveDeltaTargetsStageResult(set(), set(), [], [], [], [])

    # 2. Ignored filenames, deleted deltas, non-delta docs, preexisting applied .adoc, and index target fallback.
    proposed_delta = (
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-501-IDX\n"
        "title: Modify indexed component\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: feature\n"
        "  motivation: Test index fallback\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: eidos/architecture/components/ghost.md\n"
        "    details: Update ghost\n"
        "---\n# Delta\n"
    )
    old_applied_adoc = "---\ntype: delta/mutation\nid: DLT-2026-500-OLD\nstatus: applied\n---\n"
    reapplied_md = (
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-500-OLD\n"
        "title: Already applied\n"
        "status: applied\n"
        "intent:\n"
        "  kind: feature\n"
        "  motivation: Re-encoded\n"
        "mutations: []\n"
        "---\n"
    )
    blobs: dict[str, tuple[str | None, str | None]] = {
        "eidos/deltas/old.adoc": (old_applied_adoc, None),
        "eidos/deltas/still.adoc": (old_applied_adoc, old_applied_adoc),
        "eidos/deltas/dlt-2026-500.md": (None, reapplied_md),
        "eidos/deltas/deleted.md": (proposed_delta, None),
        "eidos/deltas/not-a-delta.md": (
            "---\ntype: product/system\nid: SYS-X\ntitle: X\nstatus: active\n---\n",
            "---\ntype: product/system\nid: SYS-X\ntitle: X\nstatus: active\n---\n",
        ),
        "eidos/deltas/dlt-2026-501-idx.md": (None, proposed_delta),
    }

    class _FakeIdx:
        def get_entities(self) -> list[dict[str, str]]:
            return [{"id": "CMP-GHOST", "file_path": "eidos/architecture/components/ghost.md"}]

    ctx = _make_ctx(
        repo,
        effective_uncommitted=True,
        idx=_FakeIdx(),
        fetch_fn=lambda p: blobs.get(p, (None, None)),
    )
    cls = ChangedFilesClassification(
        delta_files=[
            "eidos/deltas/README.md",
            "eidos/deltas/_template.md",
            "eidos/deltas/notes.txt",
            "eidos/deltas/deleted.md",
            "eidos/deltas/not-a-delta.md",
            "eidos/deltas/dlt-2026-500.md",
            "eidos/deltas/dlt-2026-501-idx.md",
        ],
        other_files=["eidos/deltas/old.adoc", "eidos/deltas/still.adoc"],
    )
    res = drift_deltas._collect_active_delta_targets(ctx, cls)
    assert res.active_delta_files == ["eidos/deltas/dlt-2026-501-idx.md"]
    assert res.pre_apply_delta_files == ["eidos/deltas/dlt-2026-501-idx.md"]
    assert res.newly_applied_deltas == []
    assert "cmp-ghost" in res.declared_delta_targets
    assert "eidos/architecture/components/ghost.md" in res.declared_delta_paths


def test_find_ready_to_apply_deltas_dedup_and_empty_targets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover candidate deduplication and empty-target skipping in _find_ready_to_apply_deltas."""
    repo = tmp_path / "repo"
    (repo / "eidos").mkdir(parents=True)
    ctx = _make_ctx(repo, effective_uncommitted=True, fetch_fn=lambda _p: (None, None))

    seen_refs: list[str] = []

    def _fake_ready(_eidos_dir: Path, lookup_ref: str, *, delta_rel_path: str, **_kw: Any) -> dict[str, Any]:
        seen_refs.append(lookup_ref)
        return {"id": lookup_ref, "path": delta_rel_path}

    monkeypatch.setattr(drift_deltas, "is_delta_ready_to_apply", _fake_ready)
    ready = drift_deltas._find_ready_to_apply_deltas(
        ctx,
        ChangedFilesClassification(),
        ValidationReport(),
        open_deltas_in_diff=[
            ("eidos/deltas/dlt-1.md", "DLT-1", "proposed", None),
            ("eidos/deltas/dlt-1.md", "DLT-1", "proposed", None),
        ],
    )
    assert seen_refs == ["DLT-1"]
    assert ready == [{"id": "DLT-1", "path": "eidos/deltas/dlt-1.md"}]
