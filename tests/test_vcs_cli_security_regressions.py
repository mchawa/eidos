"""Consolidated regression tests for VCS/drift, index/context/storage, CLI, workspace, and security containment."""

from __future__ import annotations

import gc
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import threading
import warnings
from pathlib import Path
from typing import Any
from unittest.mock import patch

import orjson
import pytest
import yaml

import eidos.cli.memory_commands as mem_cli
import eidos.core.index.graph.graph_index as gi
from eidos.cli._shared import (
    _resolve_hint_file_eidos_dir,
    load_cli_repo_config_with_sources,
    normalize_cli_repo_paths,
    normalize_cli_spec_target,
    resolve_cli_repo_root,
)
from eidos.cli.main import app
from eidos.core.index.ast.indexer import AstGrepIndexer
from eidos.core.index.ast_diff import diff_public_symbols
from eidos.core.index.context import build_tiered_context_slice, get_context_slice
from eidos.core.index.context.globs import _expand_single_context_file_pattern
from eidos.core.index.graph.affected_tests import compute_affected_tests
from eidos.core.index.graph.fts_query import find_symbol_in_db
from eidos.core.index.graph.graph_index import ArchitecturalIndex, get_architectural_index
from eidos.core.index.graph.storage import (
    _clear_lock_payload,
    _write_lock_payload,
    ensure_cache_schema,
    open_cache_connection,
)
from eidos.core.index.graph.traversal import (
    _extract_symbol_query_targets,
    execute_k_hop_traversal,
    resolve_blast_radius_targets,
)
from eidos.core.index.semantic import sync as semantic_sync
from eidos.core.index.sync import sync_index
from eidos.core.index.sync.code_graph import (
    _CodeOwnershipResolver,
    _find_import_line,
    _resolve_php_import_files,
    build_module_to_file_map,
    discover_php_composer_context,
    resolve_import_target_file,
)
from eidos.core.index.sync.spec_edges import _SOURCE_AST_MEM_CACHE, index_test_bindings
from eidos.core.lifecycle.catalog import _build_spec_catalog_with_invariants
from eidos.core.lifecycle.initializer import _ensure_eidos_gitignore, init_repository
from eidos.core.lifecycle.scaffolder import create_spec
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.config import EidosConfig, WorkspaceConfig, WorkspaceTestsConfig, init_config_file
from eidos.core.workspace.project_git import discover_nested_subproject_roots, get_tracked_files
from eidos.core.workspace.project_globs import (
    match_path_pattern,
    match_pattern_with_literal_brackets,
    normalize_rel_path,
    segment_matches_with_literal_brackets,
    split_brace_aware_csv,
)
from eidos.core.workspace.project_paths import (
    _is_dir_excluded_by_patterns,
    _is_under_nested_subproject_on_disk,
    is_polyglot_test_file,
)
from eidos.core.workspace.workspace_context import (
    _is_repo_named_eidos_path,
    check_not_symlink,
    find_repo_root,
    find_symlink_ancestor,
    validate_contained_path,
)
from eidos.vcs.consumers import find_untouched_consumers
from eidos.vcs.diff import _query_merge_base, _resolve_base_and_merge_base, get_git_diff_files
from eidos.vcs.drift import detect_drift
from eidos.vcs.invariants import (
    _collect_pre_apply_delta_invariant_ids,
    _verify_single_invariant,
    extract_invariants_and_verify,
)
from eidos.vcs.snapshot import (
    _canonicalize_delta_target,
    _collect_snapshot_spec_aliases,
    _find_delta_apply_commit,
    _is_git_ancestor,
    _resolve_range_commit_order,
)
from eidos.vcs.structural import _collect_1hop_spec_targets, _SymbolMapCache
from tests._helpers import (
    commit_all,
    git_stdout,
    init_git_repo,
    inv_id,
    run_git,
    write_minimal_eidos,
    write_text,
)


def _symlink(link_path: Path, target: Path, *, is_dir: bool = False) -> None:
    try:
        os.symlink(target, link_path, target_is_directory=is_dir)
    except OSError as exc:
        pytest.skip(f"Symlink creation unsupported in this environment: {exc}")


def _write_spec(path: Path, frontmatter: dict[str, Any], body: str = "# Spec\n\nBody text.\n") -> Path:
    fm_yaml = yaml.safe_dump(frontmatter, sort_keys=False).strip()
    return write_text(path, f"---\n{fm_yaml}\n---\n\n{body}")


def _scaffold_demo_eidos(repo_root: Path) -> Path:
    return write_minimal_eidos(repo_root, system_id="SYS-DEMO", title="Demo System", include_arch=False)


def _init_vcs_mod_repo(repo: Path) -> tuple[Path, Path, Path]:
    eidos_dir = repo / "eidos"
    dlt_dir = eidos_dir / "deltas"
    dlt_dir.mkdir(parents=True, exist_ok=True)
    (repo / "tests").mkdir(parents=True, exist_ok=True)
    write_text(
        eidos_dir / "architecture" / "system-architecture.md",
        "---\ntype: tech/architecture\nid: ARCH-AUDIT\ntitle: Arch\nstatus: active\nc4_context:\n  actors: []\n  external_systems: []\n---\n# Arch\n",
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "app.md",
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\ncontainer_type: library\nruntime: Python 3.12\nsource_path: src/app\n---\n# App\n",
    )
    cmp_mod = write_text(
        eidos_dir / "architecture" / "components" / "mod.md",
        "---\ntype: tech/component\nid: CMP-MOD\ntitle: Mod\nstatus: active\ncontainer: CNT-APP\nsource_path: src/app/mod.py\n---\n# Mod\n\nBaseline.\n",
    )
    write_text(repo / "src" / "app" / "mod.py", "def run() -> int:\n    return 1\n")
    return eidos_dir, cmp_mod, dlt_dir


# =============================================================================
# 1. VCS Diff, Drift, Snapshots, Invariants & Consumers
# =============================================================================


def test_vcs_resolve_base_and_merge_base_head_ancestor_and_detached_head(tmp_path: Path) -> None:
    """--head HEAD~1 and detached HEAD behind main must NOT collapse merge-base onto head_sha."""
    repo = init_git_repo(tmp_path / "repo")

    write_text(repo / "a.py", "v = 1\n")
    commit_all(repo, "c1")
    write_text(repo / "b.py", "v = 2\n")
    head_c2 = commit_all(repo, "c2")
    write_text(repo / "c.py", "v = 3\n")
    head_c3 = commit_all(repo, "c3")

    run_git(repo, "update-ref", "refs/remotes/origin/main", head_c3)

    _base, mb, _is_root = _resolve_base_and_merge_base(repo, None, "HEAD~1")
    assert mb != head_c2
    assert "b.py" in get_git_diff_files(repo, None, "HEAD~1")

    run_git(repo, "checkout", "--detach", "HEAD~1")
    _base2, mb2, _is_root2 = _resolve_base_and_merge_base(repo, None, "HEAD")
    assert mb2 != head_c2
    assert "b.py" in get_git_diff_files(repo, None, "HEAD")


def test_vcs_diff_explicit_utf8_replace_on_subprocess(tmp_path: Path) -> None:
    """vcs/diff.py always passes encoding='utf-8' and errors='replace' to git subprocesses."""
    calls: list[dict[str, Any]] = []

    class _FakeRes:
        returncode = 0
        stdout = "src/cafe\ufffd.py\n"

    def _fake_run(cmd: Any, **kwargs: Any) -> _FakeRes:
        calls.append(kwargs)
        return _FakeRes()

    with patch("eidos.vcs.diff.subprocess.run", side_effect=_fake_run):
        assert _query_merge_base(tmp_path, "main") == "src/cafe\ufffd.py"
        assert get_git_diff_files(tmp_path, base_ref="main")

    text_calls = [c for c in calls if c.get("text")]
    assert text_calls
    assert all(c.get("encoding") == "utf-8" and c.get("errors") == "replace" for c in text_calls)


def test_vcs_retired_specs_and_scaffolded_draft_policies_invariants(tmp_path: Path) -> None:
    """Retired specs are skipped and draft/planned specs with omitted test_binding are pending."""
    repo = tmp_path / "repo"
    ed = write_minimal_eidos(repo, system_id="SYS-ACME", title="Acme System", arch_id="ARCH-ACME")

    inv_retired = inv_id("RET-001")
    write_text(
        ed / "policies" / "retired.md",
        "---\n"
        "type: product/policy\n"
        "id: POL-RETIRED\n"
        "title: Retired Policy\n"
        "status: retired\n"
        "category: security\n"
        "severity: blocking\n"
        "invariants:\n"
        f"  - id: {inv_retired}\n"
        "    rule: Legacy retired rule\n"
        "---\n# Retired Policy\n",
    )
    create_spec(ed, "policy", "POL-DRAFT-SEC", "Draft Security Policy")

    val_res = SpecValidator().validate_directory(ed)
    assert val_res.is_clean, val_res.schema_errors

    traces = extract_invariants_and_verify(ed, repo)
    assert inv_retired not in {t.invariant_id for t in traces}
    draft_traces = [t for t in traces if t.spec_id == "POL-DRAFT-SEC"]
    assert draft_traces
    assert all(t.has_test_coverage for t in draft_traces)


def test_vcs_invariants_uncached_fixture_filtering_and_relative_eidos_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Uncached _verify_single_invariant filters eidos:fixture/skipped tests, and relative eidos_dir anchors to repo_root."""
    inv_fix = inv_id("FIXTURE-ONLY")
    inv_real = inv_id("REAL-RELATIVE")

    repo = tmp_path / "repo"
    eidos_dir = repo / "eidos"
    write_text(
        eidos_dir / "domains" / "cap.md",
        "---\n"
        "id: CAP-REL\n"
        "type: product/capability\n"
        "title: Rel Cap\n"
        "technical:\n"
        "  invariants:\n"
        f"    - id: {inv_real}\n"
        "      rule: Must resolve relative eidos_dir under repo_root.\n"
        "      test_binding: tests/test_rel.py::test_real\n"
        "---\n# Rel Cap\n",
    )
    write_text(
        eidos_dir / "deltas" / "dlt-rel.md",
        "---\n"
        "id: DLT-2026-999\n"
        "type: delta/mutation\n"
        "title: Pending\n"
        "status: proposed\n"
        "mutations:\n"
        "  - action: add\n"
        f"    target: {inv_fix}\n"
        "---\n# Pending\n",
    )
    write_text(
        repo / "tests" / "test_rel.py",
        f"def test_real():\n    # {inv_real}\n    assert True\n\n"
        f"def test_fixture_fn():\n    # eidos:fixture\n    val = '{inv_fix}'\n    assert val\n\n"
        f"@pytest.mark.skip(reason='off')\ndef test_skipped():\n    # {inv_fix}\n    assert True\n",
    )

    assert _verify_single_invariant(inv_fix, "tests/test_rel.py::test_fixture_fn", repo, {}, {}) == []
    assert _verify_single_invariant(inv_fix, "tests/test_rel.py::test_skipped", repo, {}, {}) == []
    assert _verify_single_invariant(inv_fix, "tests/test_rel.py", repo, {}, {}) == []
    assert bool(_verify_single_invariant(inv_real, "tests/test_rel.py::test_real", repo, {}, {})) is True

    other_cwd = tmp_path / "elsewhere"
    other_cwd.mkdir()
    monkeypatch.chdir(other_cwd)
    assert inv_fix in _collect_pre_apply_delta_invariant_ids(Path("eidos"), repo)
    results = extract_invariants_and_verify(Path("eidos"), repo)
    assert {r.invariant_id: r.has_test_coverage for r in results} == {inv_real: True}


def test_vcs_structural_1hop_resolves_md_path_container_ref(tmp_path: Path) -> None:
    """_collect_1hop_spec_targets resolves CMP container: when declared as an .md file path."""
    repo = tmp_path / "repo"
    ed = write_minimal_eidos(repo, system_id="SYS-ACME", title="Acme System", arch_id="ARCH-ACME")

    write_text(
        ed / "domains" / "billing" / "domain.md",
        "---\ntype: product/domain\nid: DOM-BILLING\ntitle: Billing\nstatus: active\n---\n# Billing\n",
    )
    write_text(
        ed / "domains" / "billing" / "capabilities" / "charge.md",
        "---\ntype: product/capability\nid: CAP-CHARGE\ntitle: Charge\nstatus: active\ndomain: DOM-BILLING\n"
        "technical:\n  containers: [CNT-CORE]\n---\n# Charge\n",
    )
    write_text(
        ed / "architecture" / "containers" / "core.md",
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core Service\nstatus: active\n"
        "container_type: service\nruntime: Python 3.12\nsource_path: [src/core]\ndomain: DOM-BILLING\n---\n# Core\n",
    )
    write_text(
        ed / "architecture" / "components" / "engine.md",
        "---\ntype: tech/component\nid: CMP-ENGINE\ntitle: Billing Engine\nstatus: active\n"
        "container: eidos/architecture/containers/core.md\nsource_path: [src/core/engine.py]\n---\n# Engine\n",
    )
    write_text(repo / "src" / "core" / "engine.py", "def charge():\n    return 1\n")

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    idx.sync()
    try:
        targets, _reasons = _collect_1hop_spec_targets(
            idx, "src/core/engine.py", "CMP-ENGINE", "eidos/architecture/components/engine.md"
        )
        assert "eidos/architecture/containers/core.md" in targets
        assert "eidos/domains/billing/capabilities/charge.md" in targets
    finally:
        idx.close()


def test_vcs_apply_commit_found_across_merge_and_archive_rename(tmp_path: Path) -> None:
    """_find_delta_apply_commit locates the original apply commit across merge + archive rename."""
    repo = init_git_repo(tmp_path / "merge_archive_repo")
    ed = write_minimal_eidos(repo, system_id="SYS-AUDIT", title="Audit Repo", include_arch=False)
    write_text(
        ed / "domains" / "core" / "domain.md",
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core\nclassification: core\nstatus: active\n---\n# Core\n",
    )
    write_text(
        ed / "architecture" / "containers" / "api.md",
        "---\ntype: tech/container\nid: CNT-API\ntitle: API\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/api.py\n---\n# API\n",
    )
    write_text(repo / "src" / "api.py", "def handle() -> int:\n    return 1\n")
    base_sha = commit_all(repo, "initial")

    run_git(repo, "checkout", "-b", "feat-delta")
    write_text(
        ed / "deltas" / "dlt-2026-801-merge.md",
        "---\ntype: delta/mutation\nid: DLT-2026-801-MERGE\ntitle: Add helper\nstatus: applied\n"
        "mutations:\n  - operation: modify\n    target: CNT-API\n"
        "    expect:\n      body:\n        contains: helper_v1\n---\n# DLT\n",
    )
    write_text(
        ed / "architecture" / "containers" / "api.md",
        "---\ntype: tech/container\nid: CNT-API\ntitle: API\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/api.py\n---\n# API\n\nhelper_v1\n",
    )
    apply_sha = commit_all(repo, "apply delta on feature branch")

    run_git(repo, "checkout", "main")
    write_text(repo / "README.md", "# Audit\n")
    commit_all(repo, "main diverge")
    run_git(repo, "merge", "--no-ff", "feat-delta", "-m", "merge feat-delta")

    (ed / "deltas" / "archive").mkdir(parents=True, exist_ok=True)
    run_git(repo, "mv", "eidos/deltas/dlt-2026-801-merge.md", "eidos/deltas/archive/dlt-2026-801-merge.md")
    head_sha = commit_all(repo, "archive delta")

    rev_list = git_stdout(repo, "rev-list", f"{base_sha}..{head_sha}").splitlines()
    commit_order = {sha: idx for idx, sha in enumerate(reversed(rev_list))}
    found = _find_delta_apply_commit(
        repo,
        base_sha,
        head_sha,
        "eidos/deltas/archive/dlt-2026-801-merge.md",
        commit_order,
        delta_id="DLT-2026-801-MERGE",
    )
    assert found == (apply_sha, "eidos/deltas/dlt-2026-801-merge.md")


def test_vcs_target_superseded_by_path_removal_for_id_and_inline_invariant(tmp_path: Path) -> None:
    """DLT-2 removing a component spec by path supersedes DLT-1 mutations targeting its ID and inline invariant."""
    repo = init_git_repo(tmp_path / "path_supersede_repo")
    ed = write_minimal_eidos(repo, system_id="SYS-AUDIT", title="Audit Repo", include_arch=False)
    write_text(
        ed / "domains" / "core" / "domain.md",
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core\nclassification: core\nstatus: active\n---\n# Core\n",
    )
    write_text(
        ed / "architecture" / "containers" / "core.md",
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\n"
        "container_type: library\nruntime: Python\nsource_path: src/core.py\n---\n# Core\n",
    )
    write_text(repo / "src" / "core.py", "def core_fn() -> int:\n    return 1\n")
    base_sha = commit_all(repo, "base")

    inv_leg = inv_id("LEGACY-PATH-REMOVE")
    write_text(repo / "src" / "legacy.py", "def legacy_fn() -> int:\n    return 1\n")
    write_text(repo / "tests" / "test_legacy.py", f"def test_legacy_inv() -> None:\n    assert '{inv_leg}'\n")
    write_text(
        ed / "architecture" / "components" / "legacy.md",
        "---\ntype: tech/component\nid: CMP-LEGACY\ntitle: Legacy\nstatus: active\n"
        "container: CNT-CORE\nsource_path: src/legacy.py\n"
        f"invariants:\n  - id: {inv_leg}\n    rule: Legacy rule holds.\n"
        "    test_binding: tests/test_legacy.py::test_legacy_inv\n---\n# Legacy\n",
    )
    write_text(
        ed / "deltas" / "dlt-2026-802-add-legacy.md",
        "---\ntype: delta/mutation\nid: DLT-2026-802-ADD-LEGACY\ntitle: Add legacy\nstatus: applied\n"
        "mutations:\n"
        "  - operation: add\n    target: CMP-LEGACY\n"
        f"  - operation: add\n    target: {inv_leg}\n---\n# Add Legacy\n",
    )
    commit_all(repo, "add legacy component and invariant")

    (ed / "architecture" / "components" / "legacy.md").unlink()
    (repo / "src" / "legacy.py").unlink()
    (repo / "tests" / "test_legacy.py").unlink()
    write_text(
        ed / "deltas" / "dlt-2026-803-remove-legacy-by-path.md",
        "---\ntype: delta/mutation\nid: DLT-2026-803-REMOVE-LEGACY\ntitle: Remove legacy\nstatus: applied\n"
        "mutations:\n  - operation: remove\n    target: eidos/architecture/components/legacy.md\n---\n# Remove Legacy\n",
    )
    commit_all(repo, "remove legacy by path")

    report = detect_drift(repo, base_ref=base_sha, head_ref="HEAD", eidos_dir=ed)
    assert not report.drift_detected, (
        report.validation_errors,
        report.validation_report.schema_errors if report.validation_report else None,
    )


def test_vcs_canonicalize_delta_target_relative_and_eidos_prefixed_dotdot() -> None:
    """_canonicalize_delta_target only joins ./ and ../ against delta dir; eidos/.. collapses cleanly."""
    assert (
        _canonicalize_delta_target("../architecture/components/foo.md", {}, "eidos", delta_rel="eidos/deltas/dlt-1.md")
        == "architecture/components/foo.md"
    )
    assert (
        _canonicalize_delta_target(
            "../../architecture/components/foo.md", {}, "eidos", delta_rel="eidos/deltas/archive/dlt-1.md"
        )
        == "architecture/components/foo.md"
    )
    assert (
        _canonicalize_delta_target(
            "eidos/architecture/containers/../components/foo.md", {}, "eidos", delta_rel="eidos/deltas/dlt-1.md"
        )
        == "architecture/components/foo.md"
    )
    assert (
        _canonicalize_delta_target(
            "architecture/containers/../components/foo.md", {}, "eidos", delta_rel="eidos/deltas/dlt-1.md"
        )
        == "architecture/components/foo.md"
    )
    assert _canonicalize_delta_target("CMP-FOO", {}, "eidos", delta_rel="eidos/deltas/dlt-1.md") == "CMP-FOO"


def test_vcs_diamond_merge_preserves_head_passing_mutation_on_partial_supersession(tmp_path: Path) -> None:
    """HEAD-passing mutations on a partially-superseded delta keep verified_at_head=True across diamond merges."""
    repo = init_git_repo(tmp_path / "diamond_partial_repo")
    ed = write_minimal_eidos(repo, system_id="SYS-AUDIT", title="Audit Repo", include_arch=False)
    write_text(
        ed / "domains" / "core" / "domain.md",
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core\nclassification: core\nstatus: active\n---\n# Core\n",
    )
    write_text(
        ed / "architecture" / "containers" / "svc.md",
        "---\ntype: tech/container\nid: CNT-SVC\ntitle: Svc\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src\n---\n# Svc\n",
    )
    write_text(
        ed / "architecture" / "components" / "alpha.md",
        "---\ntype: tech/component\nid: CMP-ALPHA\ntitle: Alpha\nstatus: active\n"
        "container: CNT-SVC\nsource_path: src/alpha.py\n---\n# Alpha\n",
    )
    write_text(
        ed / "architecture" / "components" / "beta.md",
        "---\ntype: tech/component\nid: CMP-BETA\ntitle: Beta\nstatus: active\n"
        "container: CNT-SVC\nsource_path: src/beta.py\n---\n# Beta\n",
    )
    write_text(repo / "src" / "alpha.py", "def alpha_v0() -> int:\n    return 0\n")
    write_text(repo / "src" / "beta.py", "def beta_v0() -> int:\n    return 0\n")
    base_sha = commit_all(repo, "base")

    run_git(repo, "checkout", "-b", "branch-a")
    write_text(
        ed / "architecture" / "components" / "alpha.md",
        "---\ntype: tech/component\nid: CMP-ALPHA\ntitle: Alpha\nstatus: active\n"
        "container: CNT-SVC\nsource_path: src/alpha.py\n---\n# Alpha\n\nalpha_v1\n",
    )
    write_text(
        ed / "architecture" / "components" / "beta.md",
        "---\ntype: tech/component\nid: CMP-BETA\ntitle: Beta\nstatus: active\n"
        "container: CNT-SVC\nsource_path: src/beta.py\n---\n# Beta\n\nbeta_v1\n",
    )
    write_text(
        ed / "deltas" / "dlt-2026-804-both.md",
        "---\ntype: delta/mutation\nid: DLT-2026-804-BOTH\ntitle: Update both\nstatus: applied\n"
        "mutations:\n"
        "  - operation: modify\n    target: CMP-ALPHA\n    expect:\n      body:\n        contains: alpha_v1\n"
        "  - operation: modify\n    target: CMP-BETA\n    expect:\n      body:\n        contains: beta_v1\n"
        "---\n# Both\n",
    )
    commit_all(repo, "dlt-1 modifies alpha and beta")

    write_text(
        ed / "architecture" / "components" / "alpha.md",
        "---\ntype: tech/component\nid: CMP-ALPHA\ntitle: Alpha\nstatus: active\n"
        "container: CNT-SVC\nsource_path: src/alpha.py\n---\n# Alpha\n\nalpha_v2\n",
    )
    write_text(
        ed / "deltas" / "dlt-2026-805-alpha-v2.md",
        "---\ntype: delta/mutation\nid: DLT-2026-805-ALPHA-V2\ntitle: Update alpha v2\nstatus: applied\n"
        "mutations:\n"
        "  - operation: modify\n    target: CMP-ALPHA\n    expect:\n      body:\n        contains: alpha_v2\n"
        "---\n# Alpha v2\n",
    )
    commit_all(repo, "dlt-2 supersedes alpha")

    run_git(repo, "checkout", "main")
    run_git(repo, "checkout", "-b", "branch-b")
    write_text(
        ed / "architecture" / "components" / "beta.md",
        "---\ntype: tech/component\nid: CMP-BETA\ntitle: Beta\nstatus: active\n"
        "container: CNT-SVC\nsource_path: src/beta.py\n---\n# Beta\n\nbeta_side\n",
    )
    write_text(
        ed / "deltas" / "dlt-2026-806-beta-side.md",
        "---\ntype: delta/mutation\nid: DLT-2026-806-BETA-SIDE\ntitle: Beta side\nstatus: applied\n"
        "mutations:\n"
        "  - operation: modify\n    target: CMP-BETA\n    expect:\n      body:\n        contains: beta_side\n"
        "---\n# Beta side\n",
    )
    commit_all(repo, "dlt-3 side beta")

    run_git(repo, "checkout", "main")
    run_git(repo, "merge", "--no-ff", "branch-b", "-m", "merge branch-b")
    merge_proc = run_git(repo, "merge", "--no-ff", "branch-a", "-m", "merge branch-a", check=False)
    if merge_proc.returncode != 0:
        write_text(
            ed / "architecture" / "components" / "beta.md",
            "---\ntype: tech/component\nid: CMP-BETA\ntitle: Beta\nstatus: active\n"
            "container: CNT-SVC\nsource_path: src/beta.py\n---\n# Beta\n\nbeta_v1\n",
        )
        commit_all(repo, "merge branch-a keeping beta_v1")

    report = detect_drift(repo, base_ref=base_sha, head_ref="HEAD", eidos_dir=ed)
    assert not report.drift_detected, (
        report.validation_errors,
        report.validation_report.schema_errors if report.validation_report else None,
    )


def test_vcs_merge_commit_apply_supersession_and_diamond_timestamp_inversion(tmp_path: Path) -> None:
    """Merge-commit delta apply cannot bypass later breakage, succeeds when superseded, and handles timestamp inversion."""
    repo = init_git_repo(tmp_path / "repo")
    eidos_dir, cmp_mod, dlt_dir = _init_vcs_mod_repo(repo)
    c0 = commit_all(repo, "chore: baseline", ts=1700000000)

    run_git(repo, "checkout", "-b", "side-a", c0)
    write_text(repo / "SIDE.md", "# Side branch\n")
    side_sha = commit_all(repo, "docs: side doc", ts=1700000010)

    run_git(repo, "checkout", "main")
    write_text(repo / "README.md", "# Repo\n")
    commit_all(repo, "docs: readme", ts=1700000020)
    run_git(repo, "merge", "--no-ff", "--no-commit", side_sha, ts=1700000030)
    cmp_mod.write_text(cmp_mod.read_text(encoding="utf-8").replace("Baseline.", "Alpha token."), encoding="utf-8")
    write_text(
        dlt_dir / "dlt-2026-101-alpha-aaaa.md",
        '---\ntype: delta/mutation\nid: DLT-2026-101-ALPHA-AAAA\ntitle: "Alpha"\nstatus: applied\n'
        "intent:\n  kind: feature\n  motivation: Alpha.\n"
        "mutations:\n  - operation: modify\n    target: CMP-MOD\n    details: Add alpha.\n"
        "    expect:\n      body:\n        contains: ['Alpha token']\n---\n# Alpha\n",
    )
    merge_apply_sha = commit_all(repo, "merge: apply DLT-A in merge commit", ts=1700000030)

    cmp_mod.write_text(cmp_mod.read_text(encoding="utf-8") + "\nBeta token.\n", encoding="utf-8")
    write_text(
        dlt_dir / "dlt-2026-102-beta-bbbb.md",
        '---\ntype: delta/mutation\nid: DLT-2026-102-BETA-BBBB\ntitle: "Beta"\nstatus: applied\n'
        "intent:\n  kind: feature\n  motivation: Beta.\n"
        "mutations:\n  - operation: modify\n    target: CMP-MOD\n    details: Add beta.\n"
        "    expect:\n      body:\n        contains: ['Beta token']\n---\n# Beta\n",
    )
    c1 = commit_all(repo, "feat: apply DLT-B", ts=1700000040)

    # 1a. Negative: silently removing Beta token while Alpha stays intact MUST trigger drift
    run_git(repo, "checkout", "-b", "bypass-branch", c1)
    cmp_mod.write_text(
        cmp_mod.read_text(encoding="utf-8").replace("Beta token.", "Silently removed."), encoding="utf-8"
    )
    c2_bypass = commit_all(repo, "chore: silently drop beta", ts=1700000050)
    res_bypass = detect_drift(repo_root=repo, eidos_dir=eidos_dir, base_ref=c0, head_ref=c2_bypass)
    assert res_bypass.is_clean is False
    assert res_bypass.drift_detected is True
    assert any("Beta token" in e for e in res_bypass.validation_errors)

    # 1b. Positive: apply in merge commit legitimately superseded by later delta
    run_git(repo, "checkout", "-b", "legit-merge-supersede", merge_apply_sha)
    cmp_mod.write_text(
        cmp_mod.read_text(encoding="utf-8").replace("Alpha token.", "Gamma replacement."), encoding="utf-8"
    )
    write_text(
        dlt_dir / "dlt-2026-103-gamma-cccc.md",
        '---\ntype: delta/mutation\nid: DLT-2026-103-GAMMA-CCCC\ntitle: "Gamma"\nstatus: applied\n'
        "intent:\n  kind: enabler\n  motivation: Replace alpha.\n"
        "mutations:\n  - operation: modify\n    target: CMP-MOD\n    details: Replace alpha with gamma.\n"
        "    expect:\n      body:\n        contains: ['Gamma replacement']\n---\n# Gamma\n",
    )
    c_legit = commit_all(repo, "refactor: supersede merge-applied DLT-A", ts=1700000060)
    res_legit = detect_drift(repo_root=repo, eidos_dir=eidos_dir, base_ref=c0, head_ref=c_legit)
    assert res_legit.is_clean is True, res_legit.validation_errors

    # 1c. Positive: diamond merge with inverted committer timestamps (A1 ts=200 vs B1 ts=100, M keeps B1)
    run_git(repo, "checkout", "-b", "diamond-a", c0)
    cmp_mod.write_text(cmp_mod.read_text(encoding="utf-8").replace("Baseline.", "Branch A content."), encoding="utf-8")
    write_text(
        dlt_dir / "dlt-2026-104-da-dddd.md",
        '---\ntype: delta/mutation\nid: DLT-2026-104-DA-DDDD\ntitle: "Branch A"\nstatus: applied\n'
        "intent:\n  kind: feature\n  motivation: Branch A.\n"
        "mutations:\n  - operation: modify\n    target: CMP-MOD\n    details: Set branch A.\n"
        "    expect:\n      body:\n        contains: ['Branch A content']\n---\n# Branch A\n",
    )
    a1_sha = commit_all(repo, "feat: diamond A (newer ts)", ts=1700000200)

    run_git(repo, "checkout", "-b", "diamond-b", c0)
    cmp_mod.write_text(cmp_mod.read_text(encoding="utf-8").replace("Baseline.", "Branch B winner."), encoding="utf-8")
    write_text(
        dlt_dir / "dlt-2026-105-db-eeee.md",
        '---\ntype: delta/mutation\nid: DLT-2026-105-DB-EEEE\ntitle: "Branch B"\nstatus: applied\n'
        "intent:\n  kind: feature\n  motivation: Branch B.\n"
        "mutations:\n  - operation: modify\n    target: CMP-MOD\n    details: Set branch B.\n"
        "    expect:\n      body:\n        contains: ['Branch B winner']\n---\n# Branch B\n",
    )
    b1_sha = commit_all(repo, "feat: diamond B (older ts)", ts=1700000100)

    run_git(repo, "merge", "--no-ff", "--no-commit", a1_sha, check=False, ts=1700000300)
    write_text(
        cmp_mod,
        "---\ntype: tech/component\nid: CMP-MOD\ntitle: Mod\nstatus: active\ncontainer: CNT-APP\nsource_path: src/app/mod.py\n---\n# Mod\n\nBranch B winner.\n",
    )
    m_diamond = commit_all(repo, "merge: resolve keeping B", ts=1700000300)
    assert len(git_stdout(repo, "rev-list", "--parents", "-n", "1", m_diamond).split()) == 3

    dm_head, dm_order = _resolve_range_commit_order(repo, c0, m_diamond)
    assert _find_delta_apply_commit(repo, c0, dm_head, "eidos/deltas/dlt-2026-104-da-dddd.md", dm_order) == (
        a1_sha,
        "eidos/deltas/dlt-2026-104-da-dddd.md",
    )
    assert _find_delta_apply_commit(repo, c0, dm_head, "eidos/deltas/dlt-2026-105-db-eeee.md", dm_order) == (
        b1_sha,
        "eidos/deltas/dlt-2026-105-db-eeee.md",
    )
    res_diamond = detect_drift(repo_root=repo, eidos_dir=eidos_dir, base_ref=c0, head_ref=m_diamond)
    assert res_diamond.is_clean is True, res_diamond.validation_errors

    # Direct _is_git_ancestor, _collect_snapshot_spec_aliases, _canonicalize_delta_target & index cleanup checks
    anc_cache: dict[tuple[str, str], bool] = {}
    assert _is_git_ancestor(repo, c0, a1_sha, anc_cache) is True
    assert _is_git_ancestor(repo, c0, a1_sha, anc_cache) is True
    assert _is_git_ancestor(repo, a1_sha, a1_sha, anc_cache) is True
    assert _is_git_ancestor(repo, b1_sha, a1_sha, anc_cache) is False
    assert _is_git_ancestor(repo, "--bad", a1_sha, anc_cache) is False
    assert not any("eidos_head_" in str(k) for k in gi._INDEX_INSTANCES)

    assert _collect_snapshot_spec_aliases(tmp_path / "missing_eidos", tmp_path, "eidos") == ({}, {})
    snap_dir = tmp_path / "snap_alias"
    snap_eidos = snap_dir / "eidos"
    write_text(snap_eidos / "README.md", "# Readme\n")
    write_text(snap_eidos / "no_fm.md", "# No frontmatter\n")
    write_text(snap_eidos / "no_id.md", "---\ntype: tech/component\n---\n# No id\n")
    write_text(
        snap_eidos / "architecture" / "components" / "dec.md",
        "---\ntype: tech/component\nid: CMP-DEC\ntitle: Dec\nstatus: active\ncontainer: CNT-APP\n"
        "decisions:\n  - id: DEC-SNAP-1\n    title: Snap dec\n    decision: Keep snap\n---\n# Dec\n",
    )
    sc_map, sc_owner = _collect_snapshot_spec_aliases(snap_eidos, snap_dir, "eidos")
    assert sc_map["CMP-DEC"] == "CMP-DEC"
    assert sc_owner["DEC-SNAP-1"] == "CMP-DEC"
    assert _canonicalize_delta_target("", {}, "eidos") == ""
    assert _canonicalize_delta_target("CMP-DEC", {}, "eidos", extra_canon=sc_map) == "CMP-DEC"
    assert (
        _canonicalize_delta_target("../architecture/components/dec.md", {}, "eidos", "eidos/deltas/d1.md", sc_map)
        == "CMP-DEC"
    )
    assert (
        _canonicalize_delta_target("eidos/architecture/components/gone.md", {}, "eidos")
        == "architecture/components/gone.md"
    )


def test_vcs_archived_proposed_delta_does_not_bypass_direct_drift(tmp_path: Path) -> None:
    """An archived SpecDelta with status: proposed MUST NOT waive Direct Mode structural drift."""
    repo = init_git_repo(tmp_path / "repo")
    eidos_dir, _cmp_mod, dlt_dir = _init_vcs_mod_repo(repo)
    commit_all(repo, "baseline")

    write_text(repo / "src" / "app" / "mod.py", "def run(extra: int = 0) -> int:\n    return extra\n")
    write_text(
        dlt_dir / "archive" / "dlt-2026-999-bypass-abcd.md",
        '---\ntype: delta/mutation\nid: DLT-2026-999-BYPASS-ABCD\ntitle: "Archived proposed bypass"\nstatus: proposed\n'
        "intent:\n  kind: feature\n  motivation: Should be ignored in archive.\n"
        "mutations:\n  - operation: modify\n    target: CMP-MOD\n    details: Pretend to cover CMP-MOD.\n---\n# Archived bypass\n",
    )

    res = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert res.workflow_mode == "direct"
    assert res.drift_detected is True
    assert res.is_clean is False


def test_vcs_symlinked_eidos_dir_blocks_outside_cache_and_deltas(tmp_path: Path) -> None:
    """When eidos/ is a symlink escaping the repo, Stages 2/3/4 never write .cache/index.db or traverse outside deltas."""
    outside_eidos = tmp_path / "outside_eidos"
    (outside_eidos / "deltas").mkdir(parents=True)
    write_text(
        outside_eidos / "architecture" / "system-architecture.md",
        "---\ntype: tech/architecture\nid: ARCH-OUT\ntitle: Out\nstatus: active\nc4_context:\n  actors: []\n  external_systems: []\n---\n# Out\n",
    )

    repo = init_git_repo(tmp_path / "repo")
    write_text(repo / "src" / "styles.css", ":root { --color-primary: #ffffff; }\n")
    commit_all(repo, "baseline")

    _symlink(repo / "eidos", outside_eidos, is_dir=True)
    write_text(repo / "src" / "styles.css", ":root { --color-primary: #000000; }\n")

    res = detect_drift(repo_root=repo, eidos_dir=repo / "eidos", uncommitted=True)
    assert res.is_clean is False
    assert not (outside_eidos / ".cache" / "index.db").exists()
    assert res.ready_to_apply_deltas == []


def test_vcs_stacked_deltas_deleted_spec_removed_invariant_owner_and_relative_target(tmp_path: Path) -> None:
    """Stacked applied deltas pass when DLT-2 removes a spec/invariant owner by ID and fail on silent delete."""
    repo = init_git_repo(tmp_path / "repo")
    eidos_dir, cmp_mod, dlt_dir = _init_vcs_mod_repo(repo)
    inv_old = inv_id("OLD-AUDIT")
    write_text(repo / "tests" / "test_old.py", f"def test_old_rule():\n    # {inv_old}\n    assert True\n")
    src_old = write_text(repo / "src" / "app" / "old.py", "def old_fn() -> int:\n    return 1\n")
    cmp_old = write_text(
        eidos_dir / "architecture" / "components" / "old.md",
        "---\ntype: tech/component\nid: CMP-OLD\ntitle: Old\nstatus: active\ncontainer: CNT-APP\nsource_path: src/app/old.py\n---\n# Old\n\nInitial.\n",
    )
    c0 = commit_all(repo, "chore: baseline")

    write_text(
        cmp_old,
        "---\ntype: tech/component\nid: CMP-OLD\ntitle: Old\nstatus: active\ncontainer: CNT-APP\nsource_path: src/app/old.py\n"
        f'invariants:\n  - id: {inv_old}\n    rule: "Old rule v1"\n    test_binding: tests/test_old.py::test_old_rule\n---\n# Old\n\nOld detail v1.\n',
    )
    cmp_mod.write_text(cmp_mod.read_text(encoding="utf-8").replace("Baseline.", "Keep v1 token."), encoding="utf-8")
    write_text(
        dlt_dir / "dlt-2026-201-first-aaaa.md",
        '---\ntype: delta/mutation\nid: DLT-2026-201-FIRST-AAAA\ntitle: "First"\nstatus: applied\n'
        "intent:\n  kind: feature\n  motivation: First.\n"
        "mutations:\n"
        "  - operation: modify\n    target: eidos/architecture/components/old.md\n    details: Update old by path.\n"
        "    expect:\n      body:\n        contains: ['Old detail v1']\n"
        f"  - operation: add\n    target: {inv_old}\n    details: Add inline invariant.\n"
        '    expect:\n      frontmatter:\n        rule: "Old rule v1"\n'
        "  - operation: modify\n    target: ../architecture/components/mod.md\n    details: Update mod via delta-relative path.\n"
        "    expect:\n      body:\n        contains: ['Keep v1 token']\n---\n# First\n",
    )
    c1 = commit_all(repo, "feat: apply DLT-1")

    cmp_old.unlink()
    src_old.unlink()
    (repo / "tests" / "test_old.py").unlink()
    cnt_app = eidos_dir / "architecture" / "containers" / "app.md"
    cnt_app.write_text(cnt_app.read_text(encoding="utf-8") + "\nRemoved old module.\n", encoding="utf-8")
    cmp_mod.write_text(
        cmp_mod.read_text(encoding="utf-8").replace("Keep v1 token.", "Keep v2 token."), encoding="utf-8"
    )
    write_text(
        dlt_dir / "dlt-2026-202-second-bbbb.md",
        '---\ntype: delta/mutation\nid: DLT-2026-202-SECOND-BBBB\ntitle: "Second"\nstatus: applied\n'
        "intent:\n  kind: enabler\n  motivation: Remove old and update mod.\n"
        "mutations:\n"
        "  - operation: remove\n    target: CMP-OLD\n    details: Delete CMP-OLD.\n"
        "  - operation: modify\n    target: CMP-MOD\n    details: Update CMP-MOD to v2.\n"
        "    expect:\n      body:\n        contains: ['Keep v2 token']\n---\n# Second\n",
    )
    c2 = commit_all(repo, "refactor: apply DLT-2 removing CMP-OLD")

    res = detect_drift(repo_root=repo, eidos_dir=eidos_dir, base_ref=c0, head_ref=c2)
    assert res.is_clean is True, res.validation_errors
    assert res.drift_detected is False

    run_git(repo, "checkout", "-b", "silent-delete", c1)
    cmp_old.unlink()
    src_old.unlink()
    (repo / "tests" / "test_old.py").unlink()
    c2_bad = commit_all(repo, "chore: silently delete old")
    res_bad = detect_drift(repo_root=repo, eidos_dir=eidos_dir, base_ref=c0, head_ref=c2_bad)
    assert res_bad.is_clean is False
    assert res_bad.drift_detected is True


def test_vcs_import_resolve_cache_no_rust_or_php_sibling_poisoning(tmp_path: Path) -> None:
    """import_resolve_cache uses per-file scope for Rust and PHP so sibling files cannot poison resolution."""
    repo = tmp_path / "repo"
    eidos_dir = repo / "eidos"
    write_text(
        eidos_dir / "architecture" / "system-architecture.md",
        "---\ntype: tech/architecture\nid: ARCH-CACHE\ntitle: Arch\nstatus: active\nc4_context:\n  actors: []\n  external_systems: []\n---\n# Arch\n",
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "rust.md",
        "---\ntype: tech/container\nid: CNT-RS\ntitle: Rust\nstatus: active\ncontainer_type: library\nruntime: Rust\nsource_path: src\n---\n# Rust\n",
    )
    write_text(repo / "Cargo.toml", '[package]\nname = "demo"\nversion = "0.1.0"\n')
    write_text(repo / "src" / "lib.rs", "pub mod foo;\npub mod sub;\n")
    write_text(repo / "src" / "foo.rs", "pub fn compute(x: i32) -> i32 { x + 1 }\n")
    write_text(repo / "src" / "sub" / "foo.rs", "pub fn compute(x: i32) -> i32 { x }\n")
    write_text(repo / "src" / "sub" / "alpha.rs", "use super::foo::compute;\npub fn a() -> i32 { compute(1) }\n")
    write_text(
        repo / "src" / "sub" / "mod.rs",
        "pub mod alpha;\npub mod foo;\nuse super::foo::compute;\npub fn m() -> i32 { compute(2) }\n",
    )

    write_text(repo / "composer.json", '{"autoload": {"psr-4": {"App\\\\": "php/"}}}\n')
    write_text(
        repo / "php" / "Alpha.php",
        "<?php\nnamespace App;\nuse App\\Alpha;\nclass Alpha { public static function run(): int { return 1; } }\n",
    )
    write_text(
        repo / "php" / "Beta.php",
        "<?php\nnamespace App;\nuse App\\Alpha;\nclass Beta { public function go(): int { return Alpha::run(); } }\n",
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "php.md",
        "---\ntype: tech/container\nid: CNT-PHP\ntitle: Php\nstatus: active\ncontainer_type: library\nruntime: PHP\nsource_path: php\n---\n# Php\n",
    )

    idx = get_architectural_index(repo, eidos_dir=eidos_dir, force_new=True)
    try:
        idx.sync()

        rs_old = "pub fn compute() -> i32 { 1 }\n"
        rs_new = "pub fn compute(x: i32) -> i32 { x + 1 }\n"
        rs_versions: dict[str, tuple[str | None, str | None]] = {"src/foo.rs": (rs_old, rs_new)}
        rs_consumers = find_untouched_consumers(
            idx=idx,
            code_files=["src/foo.rs"],
            versions=rs_versions,
            smap=_SymbolMapCache(rs_versions),
            symbol_diffs={"src/foo.rs": diff_public_symbols("src/foo.rs", rs_old, rs_new)},
        )
        assert any(c["file"] == "src/sub/mod.rs" for c in rs_consumers), rs_consumers

        php_old = "<?php\nnamespace App;\nclass Alpha { public static function run(): int { return 0; } }\n"
        php_new = "<?php\nnamespace App;\nuse App\\Alpha;\nclass Alpha { public static function run(int $x = 1): int { return $x; } }\n"
        php_versions: dict[str, tuple[str | None, str | None]] = {"php/Alpha.php": (php_old, php_new)}
        php_consumers = find_untouched_consumers(
            idx=idx,
            code_files=["php/Alpha.php"],
            versions=php_versions,
            smap=_SymbolMapCache(php_versions),
            symbol_diffs={"php/Alpha.php": diff_public_symbols("php/Alpha.php", php_old, php_new)},
        )
        assert any(c["file"] == "php/Beta.php" for c in php_consumers), php_consumers
    finally:
        idx.close()


# =============================================================================
# 2. Index, Storage, Sync, Code Graph, Traversal, FTS & Context Slicing
# =============================================================================


def test_index_prunes_dead_thread_sqlite_connections(tmp_path: Path) -> None:
    """ArchitecturalIndex._get_connection prunes and closes dead worker thread connections."""
    repo = tmp_path / "repo"
    ed = write_minimal_eidos(repo, system_id="SYS-ACME", title="Acme System", arch_id="ARCH-ACME")

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    try:
        idx.sync()

        def _worker() -> None:
            idx._get_connection().execute("SELECT 1").fetchone()

        for _ in range(8):
            t = threading.Thread(target=_worker)
            t.start()
            t.join()

        idx._get_connection().execute("SELECT 1").fetchone()
        assert len(idx._conns) <= 2
    finally:
        idx.close()


def test_index_close_clears_debounce_and_reopens_cleanly_within_50ms(tmp_path: Path) -> None:
    """Closing ArchitecturalIndex clears _last_synced_check and handles external DB file replacement cleanly."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    eidos_dir = _scaffold_demo_eidos(repo)
    idx = ArchitecturalIndex(eidos_dir=eidos_dir, repo_root=repo)
    try:
        idx._ensure_synced()
        assert idx._last_synced_check > 0.0

        idx.close()
        assert idx._last_synced_check == 0.0
        idx._ensure_synced()
        assert not idx._closed
        assert any(e["id"] == "SYS-DEMO" for e in idx.get_entities())

        if sys.platform != "win32":
            db_path = eidos_dir / ".cache" / "index.db"
            assert db_path.exists()
            idx._ensure_synced()
            backup = tmp_path / "backup.db"
            backup.write_bytes(db_path.read_bytes())
            db_path.unlink()
            db_path.write_bytes(backup.read_bytes())
            idx._ensure_synced()
            assert any(e["id"] == "SYS-DEMO" for e in idx.get_entities())
    finally:
        idx.close()


def test_index_external_eidos_dir_sync_clean(tmp_path: Path) -> None:
    """External eidos_dir outside repo_root does not trigger an infinite dirty/rebuild loop."""
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    ext_eidos = tmp_path / "external_eidos"
    write_text(
        ext_eidos / "system.md",
        "---\ntype: product/system\nid: SYS-EXT\ntitle: External Specs\nstatus: active\n---\n# System: External\n",
    )
    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ext_eidos)
    try:
        s1 = sync_index(idx)
        assert s1.indexed_new == 1
        is_dirty, to_update, deleted = idx.is_dirty()
        assert is_dirty is False and to_update == [] and deleted == []
        s2 = sync_index(idx)
        assert s2.was_clean is True and s2.pruned_deleted == 0 and s2.indexed_new == 0
    finally:
        idx.close()


def test_index_storage_locks_connection_cleanup_and_semantic_lock_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lock payload truncation/fallback, open_cache_connection cleanup, and foreground semantic lock fail-closed."""
    lock_file = tmp_path / "test.lock"
    fd = os.open(str(lock_file), os.O_CREAT | os.O_RDWR, 0o666)
    try:
        _write_lock_payload(fd, b"123456\n")
        assert lock_file.read_text(encoding="utf-8").strip() == "123456"
        _write_lock_payload(fd, b"42\n")
        assert lock_file.read_text(encoding="utf-8").strip() == "42"
        _clear_lock_payload(fd)
        assert lock_file.read_text(encoding="utf-8").strip() == ""

        _write_lock_payload(fd, b"987654\n")
        with monkeypatch.context() as mp:
            mp.setattr(os, "ftruncate", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("unsupported")))
            _write_lock_payload(fd, b"77\n")
            assert lock_file.read_text(encoding="utf-8").strip() == "77"
            _clear_lock_payload(fd)
            assert lock_file.read_text(encoding="utf-8").strip() == ""
    finally:
        os.close(fd)

    db_path = tmp_path / "cache" / "index.db"
    db_path.parent.mkdir(parents=True)
    init_conn = sqlite3.connect(str(db_path))
    init_conn.execute("CREATE TABLE t (id INTEGER);")
    init_conn.close()
    Path(f"{db_path}.lock").mkdir()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)
        with pytest.raises(OSError):
            open_cache_connection(db_path, allow_ddl=True)
        gc.collect()
    assert not [w for w in caught if issubclass(w.category, ResourceWarning)]

    ed = write_minimal_eidos(tmp_path / "sem_repo", system_id="SYS-TEST", title="Test System", include_arch=False)
    sem_db = ed / ".cache" / "index.db"
    sem_db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(sem_db))
    ensure_cache_schema(conn)
    sync_called = False

    def _boom_lock(*_args: Any, **_kwargs: Any) -> bool:
        raise OSError("lock denied")

    class _FakeEngine:
        def encode_texts(self, texts: list[str], *, is_query: bool = False) -> list[bytes]:
            nonlocal sync_called
            sync_called = True
            return [b"\x00" * 16 for _ in texts]

    def _get_fake_engine(_d: Path) -> Any:
        return _FakeEngine()

    monkeypatch.setattr(semantic_sync, "_acquire_os_file_lock", _boom_lock)
    try:
        with pytest.raises(OSError, match="lock denied"):
            semantic_sync.sync_spec_embeddings(conn, ed, _get_engine_fn=_get_fake_engine)
        assert not sync_called
    finally:
        conn.close()


def test_index_affected_tests_traverses_cmp_cap_pol_invariants(tmp_path: Path) -> None:
    """Source edits in CMP -> CAP -> governed_by POL must select POL invariants' tests."""
    repo = tmp_path / "repo"
    ed = write_minimal_eidos(repo, system_id="SYS-ACME", title="Acme System", arch_id="ARCH-ACME")

    inv_pol = inv_id("POL-SEC-1")
    write_text(
        ed / "policies" / "sec.md",
        "---\ntype: product/policy\nid: POL-SEC\ntitle: Payment Security\nstatus: active\n"
        f"category: security\nseverity: blocking\ninvariants:\n  - id: {inv_pol}\n"
        "    rule: Require auth before charging\n    test_binding: tests/test_sec.py::test_auth_policy\n---\n# Sec\n",
    )
    write_text(
        ed / "domains" / "billing" / "domain.md",
        "---\ntype: product/domain\nid: DOM-BILLING\ntitle: Billing\nstatus: active\n---\n# Billing\n",
    )
    write_text(
        ed / "domains" / "billing" / "capabilities" / "charge.md",
        "---\ntype: product/capability\nid: CAP-CHARGE\ntitle: Charge Card\nstatus: active\ndomain: DOM-BILLING\n"
        "business:\n  policies: [POL-SEC]\ntechnical:\n  containers: [CNT-PAY]\n  components: [CMP-PAY]\n---\n# Charge\n",
    )
    write_text(
        ed / "architecture" / "containers" / "pay.md",
        "---\ntype: tech/container\nid: CNT-PAY\ntitle: Pay\nstatus: active\ncontainer_type: service\n"
        "runtime: Python 3.12\nsource_path: [src/pay.py]\ndomain: DOM-BILLING\n---\n# Pay\n",
    )
    write_text(
        ed / "architecture" / "components" / "pay_cmp.md",
        "---\ntype: tech/component\nid: CMP-PAY\ntitle: Pay Component\nstatus: active\n"
        "container: CNT-PAY\nsource_path: [src/pay.py]\n---\n# Pay Cmp\n",
    )
    write_text(repo / "src" / "pay.py", "def charge(amount: int) -> int:\n    return amount\n")
    write_text(
        repo / "tests" / "test_sec.py", f'def test_auth_policy():\n    """Verifies {inv_pol}."""\n    assert True\n'
    )

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    idx.sync()
    try:
        targets = {item["target"] for item in idx.get_affected_tests(["src/pay.py"])}
        assert "tests/test_sec.py::test_auth_policy" in targets
    finally:
        idx.close()


def test_index_affected_tests_exclusions_relative_eidos_and_fts_find_symbol(tmp_path: Path) -> None:
    """affected_tests Tier 2/4 exclusion filtering, relative eidos_dir anchoring, and find_symbol_in_db dedup limit."""
    repo = tmp_path / "aff_repo"
    init_repository(repo, title="Affected Tests Repo")
    eidos_dir = repo / "eidos"
    write_text(repo / "src" / "auth.py", "def verify_token_unique(tok: str) -> bool:\n    return bool(tok)\n")
    write_text(
        repo / "tests" / "slow" / "test_auth.py",
        "from src.auth import verify_token_unique\n\ndef test_ok():\n    assert verify_token_unique('x')\n",
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "core.md",
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\ncontainer_type: library\nruntime: Python\nsource_path: src\n---\n# Core\n",
    )
    inv_auth = inv_id("AUTH-OK")
    write_text(
        eidos_dir / "architecture" / "components" / "auth.md",
        "---\ntype: tech/component\nid: CMP-AUTH\ntitle: Auth\ncontainer: CNT-CORE\nstatus: active\nsource_path: src/auth.py\n"
        f"invariants:\n  - id: {inv_auth}\n    rule: Auth must pass\n    test_binding: tests/slow/test_auth.py::test_ok\n---\n# Auth\n",
    )
    write_text(eidos_dir / "eidos.yaml", "workspace:\n  tests:\n    exclude:\n      - tests/slow/**\n")

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    try:
        sync_index(idx)
        cfg_excl = EidosConfig(workspace=WorkspaceConfig(tests=WorkspaceTestsConfig(exclude=("tests/slow/**",))))
        conn = idx._get_connection()
        write_text(repo / "src" / "sibling.py", "def sib_fn(): return 1\n")
        conn.execute(
            "INSERT OR IGNORE INTO indexed_files (rel_path, doc_type, doc_id, mtime, sha256) VALUES ('src/sibling.py', 'code/source', 'CMP-AUTH', 1.0, 'x');"
        )
        conn.execute(
            "INSERT OR IGNORE INTO code_symbols (file_path, symbol, kind, parent_symbol, line_start, line_end, signature, entity_id, is_test, is_primary) "
            "VALUES ('tests/slow/test_auth.py', 'src.auth', 'import', '', 1, 1, 'import src.auth', 'tests', 1, 1);"
        )
        conn.execute(
            "INSERT OR IGNORE INTO code_symbols (file_path, symbol, kind, parent_symbol, line_start, line_end, signature, entity_id, is_test, is_primary) "
            "VALUES ('tests/slow/test_auth.py', 'src.sibling', 'import', '', 2, 2, 'import src.sibling', 'tests', 1, 1);"
        )
        conn.commit()
        assert idx.get_affected_tests(["src/auth.py"], include_cochange=False, repo_config=cfg_excl) == []
        with patch(
            "eidos.core.index.graph.affected_tests.query_cochanged_files",
            return_value=[{"file": "src/sibling.py", "score": 0.9}],
        ):
            assert idx.get_affected_tests(["src/auth.py"], include_cochange=True, repo_config=cfg_excl) == []

        assert (
            compute_affected_tests(
                conn, repo, Path("eidos"), ["eidos/architecture/components/auth.md"], include_cochange=False
            )
            == []
        )

        conn.execute(
            "INSERT INTO code_symbols (file_path, symbol, kind, parent_symbol, line_start, line_end, signature, entity_id, is_test, is_primary) "
            "VALUES ('src/auth.py', 'authenticate_dup', 'method', 'AuthSvc', 1, 2, 'def authenticate_dup()', 'CMP-AUTH', 0, 1);"
        )
        conn.execute(
            "INSERT INTO code_symbols (file_path, symbol, kind, parent_symbol, line_start, line_end, signature, entity_id, is_test, is_primary) "
            "VALUES ('src/session.py', 'authenticate_dup_session', 'function', '', 1, 2, 'def authenticate_dup_session()', 'CMP-AUTH', 0, 1);"
        )
        conn.commit()
        found = find_symbol_in_db(conn, "authenticate_dup", limit=2)
        assert len(found) == 2
        assert {item["symbol"] for item in found} == {"authenticate_dup", "authenticate_dup_session"}
        assert find_symbol_in_db(conn, "authenticate_dup", limit=0) == []
    finally:
        idx.close()


def test_index_test_binding_cache_ver_migration_repopulates_cache(tmp_path: Path) -> None:
    """Upgrading test_binding_cache_ver clears sha256 so test_binding_cache repopulates."""
    repo = tmp_path / "repo"
    ed = write_minimal_eidos(repo, system_id="SYS-ACME", title="Acme System", arch_id="ARCH-ACME")
    inv_cache = inv_id("CACHE-1")
    write_text(repo / "tests" / "test_sample.py", f'def test_ok():\n    """Checks {inv_cache}."""\n    assert True\n')

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    idx.sync()
    conn = idx._get_connection()
    assert conn.execute("SELECT COUNT(*) FROM test_binding_cache").fetchone()[0] == 1
    conn.execute("UPDATE metadata SET value = '0' WHERE key = 'test_binding_cache_ver'")
    conn.commit()
    idx.close()

    idx2 = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    try:
        dirty, _changed, _deleted = idx2.is_dirty()
        assert dirty is True
        idx2.sync()
        assert idx2._get_connection().execute("SELECT COUNT(*) FROM test_binding_cache").fetchone()[0] == 1
    finally:
        idx2.close()


def test_index_catalog_preserves_code_symbols_for_non_eidos_spec_dir(tmp_path: Path) -> None:
    """_build_spec_catalog_with_invariants uses resolve_spec_and_repo_roots for non-eidos/ spec dirs."""
    repo = tmp_path / "repo"
    specs = repo / "specs"
    write_text(
        specs / "system.md",
        "---\ntype: product/system\nid: SYS-ACME\ntitle: Acme System\nstatus: active\narchetypes: [service]\n---\n# Acme\n",
    )
    write_text(
        specs / "architecture" / "system-architecture.md",
        "---\ntype: tech/architecture\nid: ARCH-ACME\ntitle: Acme Arch\nstatus: active\nc4_context:\n  actors: []\n---\n# Arch\n",
    )
    write_text(
        specs / "architecture" / "containers" / "app.md",
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\ncontainer_type: service\n"
        "runtime: Python 3.12\nsource_path: [src/app.py]\n---\n# App\n",
    )
    write_text(repo / "src" / "app.py", "def run_app() -> int:\n    return 42\n")

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=specs)
    idx.sync()
    count_before = idx._get_connection().execute("SELECT COUNT(*) FROM code_symbols").fetchone()[0]
    assert count_before >= 1
    idx.close()

    _build_spec_catalog_with_invariants(specs)

    idx_after = ArchitecturalIndex(repo_root=repo, eidos_dir=specs)
    try:
        assert idx_after._get_connection().execute("SELECT COUNT(*) FROM code_symbols").fetchone()[0] == count_before
    finally:
        idx_after.close()


def test_index_explicit_nonstandard_test_binding_survives_spec_resync(tmp_path: Path) -> None:
    """Explicitly bound non-standard test_binding files must not be evicted on later syncs."""
    repo = tmp_path / "repo"
    ed = write_minimal_eidos(repo, system_id="SYS-ACME", title="Acme System", arch_id="ARCH-ACME")

    inv_script = inv_id("AUTH-SCRIPT-1")
    write_text(
        ed / "policies" / "auth.md",
        "---\ntype: product/policy\nid: POL-AUTH\ntitle: Auth Script Policy\nstatus: active\n"
        f"category: security\nseverity: blocking\ninvariants:\n  - id: {inv_script}\n"
        "    rule: Verify auth via script\n    test_binding: scripts/verify_auth.py::check_auth\n---\n# Auth\n",
    )
    write_text(
        repo / "scripts" / "verify_auth.py",
        f'def check_auth():\n    """Verifies {inv_script}."""\n    assert True\n',
    )

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    try:
        idx.sync()
        rows1 = [
            tuple(r)
            for r in idx._get_connection()
            .execute("SELECT doc_type FROM indexed_files WHERE rel_path = 'scripts/verify_auth.py'")
            .fetchall()
        ]
        assert rows1 == [("code/test",)]

        write_text(
            ed / "system.md",
            "---\ntype: product/system\nid: SYS-ACME\ntitle: Acme System Updated\nstatus: active\narchetypes: [service]\n---\n# Acme\n",
        )
        idx.sync()
        rows2 = [
            tuple(r)
            for r in idx._get_connection()
            .execute("SELECT doc_type FROM indexed_files WHERE rel_path = 'scripts/verify_auth.py'")
            .fetchall()
        ]
        assert rows2 == [("code/test",)]
    finally:
        idx.close()


def test_index_module_shadowing_superseded_ownership_and_dotted_dirs(tmp_path: Path) -> None:
    """Code extensions beat .json/.md; active components beat superseded; dotted dirs match."""
    m = build_module_to_file_map({"src/schema.json", "src/schema.ts", "src/users/index.md", "src/users/index.ts"})
    assert m["src/schema"] == "src/schema.ts"
    assert m["src/users/index"] == "src/users/index.ts"
    assert m["src/users"] == "src/users/index.ts"

    repo = tmp_path / "repo"
    ed = write_minimal_eidos(repo, system_id="SYS-ACME", title="Acme System", arch_id="ARCH-ACME")
    write_text(repo / "src" / "Acme.Orders" / "service.py", "def validate_order() -> bool:\n    return True\n")
    write_text(
        ed / "architecture" / "containers" / "orders.md",
        "---\ntype: tech/container\nid: CNT-ORDERS\ntitle: Orders\nstatus: active\ncontainer_type: service\n"
        "runtime: Python 3.12\nsource_path: [src/Acme.Orders]\n---\n# Orders\n",
    )
    write_text(
        ed / "architecture" / "components" / "a_old.md",
        "---\ntype: tech/component\nid: CMP-A-OLD\ntitle: Old Orders\nstatus: superseded\n"
        "container: CNT-ORDERS\nsource_path: [src/Acme.Orders]\n---\n# Old\n",
    )
    write_text(
        ed / "architecture" / "components" / "z_new.md",
        "---\ntype: tech/component\nid: CMP-Z-NEW\ntitle: New Orders\nstatus: active\n"
        "container: CNT-ORDERS\nsource_path: [src/Acme.Orders]\n---\n# New\n",
    )

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    try:
        idx.sync()
        rows = [
            tuple(r)
            for r in idx._get_connection()
            .execute(
                "SELECT entity_id, is_primary FROM code_symbols WHERE symbol = 'validate_order' ORDER BY is_primary DESC"
            )
            .fetchall()
        ]
        assert rows[0] == ("CMP-Z-NEW", 1)
    finally:
        idx.close()


def test_index_code_ownership_resolver_excludes_directory_from_declared_files(tmp_path: Path) -> None:
    """Directory source_path entries are not inserted into comp_sources or declared_files()."""
    repo = tmp_path / "own_repo"
    ed = write_minimal_eidos(repo, system_id="SYS-AUDIT", title="Audit Repo", include_arch=False)
    write_text(
        ed / "architecture" / "containers" / "app.md",
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src\n---\n# App\n",
    )
    write_text(
        ed / "architecture" / "components" / "billing.md",
        "---\ntype: tech/component\nid: CMP-BILLING\ntitle: Billing\nstatus: active\n"
        "container: CNT-APP\nsource_path:\n  - src/billing\n  - src/explicit.py\n  - 'src/mod_[a-z].py'\n---\n# Billing\n",
    )
    write_text(repo / "src" / "billing" / "core.py", "def charge() -> int:\n    return 1\n")
    write_text(repo / "src" / "explicit.py", "def explicit_fn() -> int:\n    return 2\n")
    write_text(repo / "src" / "mod_a.py", "def mod_a() -> int:\n    return 3\n")

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    try:
        idx.sync(force=True)
        resolver = _CodeOwnershipResolver(idx._get_connection())
        assert "src/billing" not in resolver.declared_files()
        assert "src/explicit.py" in resolver.declared_files()
        assert resolver.resolve("src/billing/core.py") == "CMP-BILLING"
        assert resolver.resolve("src/mod_a.py") == "CMP-BILLING"
    finally:
        idx.close()


def test_index_cpp_include_resolution_and_line_location() -> None:
    """Non-relative C/C++ #include resolves against known_files and _find_import_line locates #include lines."""
    known = {"src/main.cpp", "engine/header.h", "src/local.h"}
    assert resolve_import_target_file("src/main.cpp", "engine/header.h", known, {}) == "engine/header.h"
    assert resolve_import_target_file("src/main.cpp", "local.h", known, {}) == "src/local.h"

    cpp_src = (
        "# comment mentioning engine/header.h\n"
        "// another engine/header.h comment\n"
        '#include "engine/header.h"\n'
        '#  include "local.h"\n'
        "int main() { return 0; }\n"
    )
    assert _find_import_line(cpp_src, "engine/header.h") == 3
    assert _find_import_line(cpp_src, "local.h") == 4


def test_index_php_psr4_falls_back_to_shorter_matching_prefix(tmp_path: Path) -> None:
    """Composer PSR-4 falls back to shorter matching prefix when longer prefix has no matching file."""
    repo = tmp_path / "composer_repo"
    write_text(
        repo / "composer.json", '{"autoload": {"psr-4": {"App\\\\Billing\\\\": "src/BillingV2/", "App\\\\": "src/"}}}\n'
    )
    write_text(repo / "src" / "BillingV2" / "Modern.php", "<?php\nnamespace App\\Billing;\nclass Modern {}\n")
    write_text(repo / "src" / "Billing" / "Legacy.php", "<?php\nnamespace App\\Billing;\nclass Legacy {}\n")
    write_text(repo / "src" / "App.php", "<?php\nnamespace App;\nclass App {}\n")

    known = {"src/BillingV2/Modern.php", "src/Billing/Legacy.php", "src/App.php"}
    ctx = discover_php_composer_context(repo, known)
    assert _resolve_php_import_files("src/App.php", "App\\Billing\\Modern", ctx) == ["src/BillingV2/Modern.php"]
    assert _resolve_php_import_files("src/App.php", "App\\Billing\\Legacy", ctx) == ["src/Billing/Legacy.php"]


def test_index_python_relative_import_to_root_init_py() -> None:
    """Relative Python imports landing at repo root resolve to '__init__.py' (not '/__init__.py')."""
    known = {"__init__.py", "pkg/mod.py", "mod.py"}
    assert resolve_import_target_file("pkg/mod.py", "..", known, {}) == "__init__.py"
    assert resolve_import_target_file("mod.py", ".", known, {}) == "__init__.py"


def test_index_php_fqcn_blast_radius_like_escape_and_ast_cache_isolation(tmp_path: Path) -> None:
    """PHP FQCN queries, SQL LIKE escaping, AST mem cache isolation, and Windows globs."""
    repo = tmp_path / "repo"
    ed = write_minimal_eidos(repo, system_id="SYS-ACME", title="Acme System", arch_id="ARCH-ACME")
    write_text(
        ed / "architecture" / "containers" / "billing.md",
        "---\ntype: tech/container\nid: CNT-BILLING\ntitle: Billing PHP\nstatus: active\ncontainer_type: service\n"
        "runtime: PHP 8.3\nsource_path: [src]\n---\n# Billing\n",
    )
    write_text(
        repo / "src" / "InvoiceService.php",
        "<?php\nnamespace App\\Billing;\nclass InvoiceService {\n    public function charge(): int { return 1; }\n}\n",
    )
    write_text(
        repo / "src" / "Checkout.php",
        "<?php\nnamespace App\\Web;\nuse App\\Billing\\InvoiceService;\n"
        "class Checkout {\n    public function pay(): int { $s = new InvoiceService(); return $s->charge(); }\n}\n",
    )
    write_text(
        ed / "architecture" / "containers" / "axb.md",
        "---\ntype: tech/container\nid: CNT-AXB\ntitle: AXB Service\nstatus: active\ncontainer_type: service\n"
        "runtime: Python 3.12\nsource_path: [src/axb.py]\n---\n# AXB\n",
    )
    sample_py = write_text(repo / "src" / "a_b.py", "def alpha_beta():\n    return 1\n")
    write_text(repo / "src" / "axb.py", "def axbeta():\n    return 2\n")

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    try:
        idx.sync()
        assert idx.resolve_blast_radius_targets("App\\Billing\\InvoiceService")
        assert idx.resolve_blast_radius_targets("App\\Billing\\InvoiceService::charge")
        assert isinstance(idx.get_k_hop_neighborhood("App\\Billing\\InvoiceService"), list)
        assert isinstance(idx.get_k_hop_neighborhood("App\\Billing\\InvoiceService::charge"), list)
        assert len(idx.find_references("App\\Billing\\InvoiceService")) >= 1
        assert isinstance(idx.find_references("App\\Billing\\InvoiceService::charge"), list)
        assert idx.resolve_blast_radius_targets("C:\\repo\\missing.php") == []
        assert idx.resolve_blast_radius_targets("missing\\spec.md") == []
        assert idx.resolve_blast_radius_targets("a_b.md") == []
        assert idx.resolve_blast_radius_targets("axb.md") == ["CNT-AXB"]

        _SOURCE_AST_MEM_CACHE.clear()
        conn = idx._get_connection()
        index_test_bindings(
            conn,
            AstGrepIndexer(),
            sample_py,
            "src/a_b.py",
            sha="deadbeef",
            raw_bytes=sample_py.read_bytes(),
            mtime_ns=sample_py.stat().st_mtime_ns,
        )
        assert [k for k in _SOURCE_AST_MEM_CACHE if len(k) == 4 and k[1] == "test"]
        assert isinstance(
            _expand_single_context_file_pattern(Path("C:/repo"), conn, "C:/repo/src/*.py", existing_only=False),
            list,
        )
    finally:
        idx.close()


def test_index_global_namespace_php_case_insensitive_blast_radius_and_callers(tmp_path: Path) -> None:
    """Global-namespace PHP symbols match case-insensitively in blast radius & symbol caller projection."""
    repo = tmp_path / "php_global_repo"
    ed = write_minimal_eidos(repo, system_id="SYS-AUDIT", title="Audit Repo", include_arch=False)
    write_text(
        ed / "architecture" / "containers" / "phpapp.md",
        "---\ntype: tech/container\nid: CNT-PHPAPP\ntitle: PHP App\nstatus: active\n"
        "container_type: service\nruntime: PHP 8.4\nsource_path: src\n---\n# PHP App\n",
    )
    write_text(
        ed / "architecture" / "components" / "global-helper.md",
        "---\ntype: tech/component\nid: CMP-GLOBAL-HELPER\ntitle: Global Helper\nstatus: active\n"
        "container: CNT-PHPAPP\nsource_path: src/GlobalHelper.php\n---\n# Global Helper\n",
    )
    write_text(
        ed / "architecture" / "components" / "ns-helper.md",
        "---\ntype: tech/component\nid: CMP-NS-HELPER\ntitle: Namespaced Helper\nstatus: active\n"
        "container: CNT-PHPAPP\nsource_path: src/NsHelper.php\n---\n# Namespaced Helper\n",
    )
    write_text(
        ed / "architecture" / "components" / "caller.md",
        "---\ntype: tech/component\nid: CMP-CALLER\ntitle: Caller\nstatus: active\n"
        "container: CNT-PHPAPP\nsource_path: src/Caller.php\n---\n# Caller\n",
    )
    write_text(
        repo / "src" / "GlobalHelper.php",
        "<?php\nclass GlobalWorker {\n    public static function Execute(): int { return 1; }\n}\n",
    )
    write_text(
        repo / "src" / "NsHelper.php",
        "<?php\nnamespace App\\Billing;\nclass GlobalWorker {\n    public static function Execute(): int { return 2; }\n}\n",
    )
    write_text(
        repo / "src" / "Caller.php",
        "<?php\nrequire_once __DIR__ . '/GlobalHelper.php';\n"
        "function invoke_worker(): int {\n    return GlobalWorker::Execute();\n}\n",
    )

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        targets_cls = resolve_blast_radius_targets(conn, "globalworker")
        assert "CMP-GLOBAL-HELPER" in targets_cls and "CMP-NS-HELPER" in targets_cls
        targets_meth = resolve_blast_radius_targets(conn, "globalworker::execute")
        assert "CMP-GLOBAL-HELPER" in targets_meth and "CMP-NS-HELPER" in targets_meth

        bare, qual = _extract_symbol_query_targets(conn, ["globalworker", "globalworker::execute"])
        assert "globalworker" in bare
        assert any(q[0] == "globalworker::execute" for q in qual)

        trav = execute_k_hop_traversal(conn, "globalworker::execute", max_depth=1)
        assert "CMP-CALLER" in {item["id"] for item in trav}
    finally:
        idx.close()


def test_context_slice_loads_config_from_resolved_index_and_rejects_symlink_eidos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """get_context_slice loads config from resolved eidos_dir (not CWD) and rejects symlinked eidos_dir."""
    other_cwd = tmp_path / "other_cwd"
    write_text(other_cwd / "eidos" / "eidos.yaml", "version: 1\ncontext:\n  default_tier: deep\n")

    target_repo = tmp_path / "target_repo"
    (target_repo / ".git").mkdir(parents=True)
    target_eidos = _scaffold_demo_eidos(target_repo)
    write_text(target_eidos / "eidos.yaml", "version: 1\ncontext:\n  default_tier: anchor\n")
    write_text(target_repo / "src" / "app.py", "def hello() -> int:\n    return 1\n")

    monkeypatch.chdir(other_cwd)
    ctx = get_context_slice(files=["src/app.py"], eidos_dir=target_eidos, repo_root=None)
    assert ctx.tier == "anchor"

    outside = tmp_path / "outside_ctx"
    _write_spec(outside / "system.md", {"type": "product/system", "id": "SYS-OUT", "title": "Out", "status": "active"})
    write_text(outside / "eidos.yaml", "version: 1\ncontext:\n  default_tier: anchor\n")
    sym_repo = tmp_path / "ctx_repo"
    (sym_repo / ".git").mkdir(parents=True)
    write_text(sym_repo / "src" / "app.py", "x = 1\n")
    _symlink(sym_repo / "eidos", outside, is_dir=True)
    with pytest.raises(ValueError, match=r"symbolic link|symlink"):
        get_context_slice(files=["src/app.py"], eidos_dir=sym_repo / "eidos", repo_root=None)
    assert not (outside / ".cache").exists()


def test_context_resolve_path_normalization_symlinks_and_loops(tmp_path: Path) -> None:
    """Context seed resolution normalizes .//, /./, //, .., backslashes and rejects escaping symlinks & loops."""
    repo = tmp_path / "ctx_repo"
    ed = write_minimal_eidos(repo, system_id="SYS-TEST", title="Test System", include_arch=False)
    write_text(repo / "src" / "pkg" / "mod.py", "def run() -> int:\n    return 1\n")
    write_text(
        ed / "architecture" / "containers" / "core.md",
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\ncontainer_type: library\nruntime: Python\nsource_path: src\n---\n# Core\n",
    )
    write_text(
        ed / "architecture" / "components" / "pkg.md",
        "---\ntype: tech/component\nid: CMP-PKG\ntitle: Pkg\nstatus: active\ncontainer: CNT-CORE\n"
        "source_path:\n  - src/pkg/mod.py\n---\n# Pkg\n",
    )

    outside = tmp_path / "outside"
    write_text(outside / "secret.py", "SECRET = 1\n")
    _symlink(repo / "src" / "escape_dir", outside, is_dir=True)
    loop_dir = repo / "src" / "loop_dir"
    _symlink(loop_dir, loop_dir, is_dir=True)
    loop_link = repo / "loop_link"
    _symlink(loop_link, loop_link)

    idx = ArchitecturalIndex(db_path=ed / ".cache" / "index.db", repo_root=repo, eidos_dir=ed)
    sync_index(idx)
    try:
        for variant in (
            ".//src/pkg/mod.py",
            ".///src/pkg/mod.py",
            ".//src/pkg/../pkg/mod.py",
            r".\\src\pkg\mod.py",
            ".//src/pkg/*.py",
            "src/./pkg/mod.py",
            "src//pkg/mod.py",
            "eidos/./architecture/components/pkg.md",
            str(repo / "src" / "pkg" / "mod.py"),
            "src/pkg/../pkg/mod.py",
        ):
            pkt = build_tiered_context_slice(idx, files=[variant]).to_dict()
            assert "CMP-PKG" in {c.get("id") for c in pkt.get("components", [])}, (variant, pkt)

        assert build_tiered_context_slice(idx, files=["."]) is not None

        pkt_esc = build_tiered_context_slice(idx, files=["src/escape_dir/secret.py", "src/loop_dir/x.py"]).to_dict()
        assert not pkt_esc.get("components")
        assert build_tiered_context_slice(idx, files=["sub/../loop_link", str(loop_link)]) is not None
    finally:
        idx.close()


def test_context_globs_containment_dotdot_symlinks_win_and_unc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """_expand_single_context_file_pattern blocks <glob>/.. & loops, resolves symlinked prefixes, Win & UNC paths."""
    real_root = tmp_path / "real_workspace"
    write_text(real_root / "src" / "alpha.py", "x = 1\n")
    (real_root / "src" / "sub").mkdir(parents=True, exist_ok=True)
    write_text(tmp_path / "secret.py", "SECRET = True\n")
    resolved_root = real_root.resolve()

    assert (
        _expand_single_context_file_pattern(
            resolved_root, None, f"{resolved_root.as_posix()}/*/../secret.py", existing_only=True
        )
        == []
    )
    assert _expand_single_context_file_pattern(resolved_root, None, "C:/repo/*/../secret.py", existing_only=True) == []
    assert _expand_single_context_file_pattern(
        resolved_root, None, f"{resolved_root.as_posix()}/src/sub/../*.py", existing_only=True
    ) == ["src/alpha.py"]

    alias_root = tmp_path / "alias_workspace"
    _symlink(alias_root, real_root, is_dir=True)
    assert _expand_single_context_file_pattern(
        resolved_root, None, f"{alias_root.as_posix()}/src/*.py", existing_only=True
    ) == ["src/alpha.py"]

    if os.name != "nt":
        monkeypatch.chdir(real_root / "src")
        assert _expand_single_context_file_pattern(resolved_root, None, "C:/evil/secret.py") == []
        assert _expand_single_context_file_pattern(resolved_root, None, "C:\\outside\\file.py") == []

    unc_conn = sqlite3.connect(":memory:")
    unc_conn.row_factory = sqlite3.Row
    try:
        unc_conn.execute("CREATE TABLE symbol_mappings (symbol TEXT, kind TEXT)")
        unc_conn.execute("CREATE TABLE entities (id TEXT, type TEXT, metadata TEXT)")
        unc_conn.execute("INSERT INTO symbol_mappings VALUES ('src/mod.py', 'file')")
        unc_res = _expand_single_context_file_pattern(
            Path("//server/share/repo"), unc_conn, "//server/share/repo/src/*.py", existing_only=False
        )
    finally:
        unc_conn.close()
    assert unc_res == ["src/mod.py"]

    loop_a = real_root / "loop_a"
    loop_b = real_root / "loop_b"
    _symlink(loop_a, loop_b, is_dir=True)
    _symlink(loop_b, loop_a, is_dir=True)
    assert (
        _expand_single_context_file_pattern(
            resolved_root, None, f"{resolved_root.as_posix()}/loop_a/../src/alpha.py", existing_only=True
        )
        == []
    )


# =============================================================================
# 3. Workspace Context, Config, Paths, Globs & Initializer Containment
# =============================================================================


def test_workspace_context_symlink_containment_ambient_dotdot_and_eidos_named_repo(tmp_path: Path) -> None:
    """Symlink containment (escape-and-reenter, link/.., mount symlink, ambient dotdot) and eidos-named repos."""
    real_mount = tmp_path / "real_mount"
    repo = real_mount / "repo"
    ed = write_minimal_eidos(repo, system_id="SYS-TEST", title="Test System", include_arch=False)
    (repo / ".git").mkdir()
    (repo / "real").mkdir()
    (repo / "sub").mkdir()
    outside = tmp_path / "outside" / "deep"
    outside.mkdir(parents=True)
    write_text(ed / "a.md", "hello")

    mount_link = tmp_path / "mount_link"
    _symlink(mount_link, real_mount, is_dir=True)
    _symlink(repo / "out_link", outside, is_dir=True)
    _symlink(repo / "real" / "link", repo / "real", is_dir=True)
    _symlink(repo / "sub" / "escape", repo, is_dir=True)

    # Benign path via mount symlink is allowed
    ok_path = mount_link / "repo" / "eidos" / "a.md"
    assert find_symlink_ancestor(ok_path, repo_root=mount_link / "repo") is None
    assert validate_contained_path(ok_path, root=mount_link / "repo") == (ed / "a.md").resolve()

    # Escape-and-reenter via out_link/.. rejected even under mount symlink
    escape_reenter = mount_link / "repo" / "out_link" / ".." / ".." / "real_mount" / "repo" / "eidos" / "a.md"
    assert find_symlink_ancestor(escape_reenter, repo_root=mount_link / "repo") is not None
    with pytest.raises(ValueError, match=r"symlink|escapes"):
        validate_contained_path(escape_reenter, root=mount_link / "repo")

    # Ambient mount symlink with dotdot and repo_root=None must not false-positive
    ambient_dotdot = mount_link / "repo" / "eidos" / "architecture" / ".." / "system.md"
    assert find_symlink_ancestor(ambient_dotdot, repo_root=None) is None

    # root/out_link/.., root/real/link/.., and in-repo sub/escape/sub/... bypasses rejected
    with pytest.raises(ValueError):
        check_not_symlink(repo / "out_link" / "..", root=repo)
    with pytest.raises(ValueError):
        validate_contained_path(repo / "real" / "link" / "..", root=repo)
    with pytest.raises(ValueError):
        validate_contained_path(repo / "sub" / "escape" / "sub" / "secret.txt", root=repo / "sub")
    with pytest.raises(ValueError):
        validate_contained_path(repo / "sub" / "escape" / "sub" / "a" / ".." / "secret.txt", root=repo / "sub")

    # Repository literally named 'eidos' (without .git, and with .git + design/ + *.md) resolves to itself
    named_eidos_repo = tmp_path / "eidos"
    write_minimal_eidos(named_eidos_repo / "eidos", system_id="SYS-TEST", title="Test System", include_arch=False)
    assert find_repo_root(named_eidos_repo) == named_eidos_repo.resolve()

    eidos_git_repo = tmp_path / "workspaces" / "eidos"
    (eidos_git_repo / ".git").mkdir(parents=True)
    write_text(eidos_git_repo / "eidos" / "system.md", "---\ntype: product/system\nid: SYS-X\n---\n# X\n")
    (eidos_git_repo / "design").mkdir()
    write_text(eidos_git_repo / "notes.md", "# Notes\n")
    assert _is_repo_named_eidos_path(eidos_git_repo) is True
    assert find_repo_root(eidos_git_repo) == eidos_git_repo.resolve()


def test_workspace_project_paths_git_utf8_and_globs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """is_polyglot_test_file, nested subproject symlinks/cache, git UTF-8 replace, dir exclusions, and globs."""
    # 1. Mount symlink + escaped polyglot test paths + _is_under_nested_subproject_on_disk
    real_mount = tmp_path / "real"
    repo = real_mount / "repo"
    write_text(repo / "tests" / "test_ok.py", "def test_ok(): pass\n")
    write_text(real_mount / "outside" / "tests" / "test_evil.py", "def test_evil(): pass\n")
    mount_link = tmp_path / "mnt"
    _symlink(mount_link, real_mount, is_dir=True)

    assert is_polyglot_test_file(str(mount_link / "repo" / "tests" / "test_ok.py"), repo_root=mount_link / "repo")
    escaped = str(mount_link / "repo" / "tests" / ".." / ".." / "outside" / "tests" / "test_evil.py")
    assert not is_polyglot_test_file(escaped, repo_root=mount_link / "repo")

    write_minimal_eidos(repo, system_id="SYS-TEST", title="Test System", include_arch=False)
    ext_eidos = write_minimal_eidos(tmp_path / "ext_sub", system_id="SYS-EXT", title="Ext", include_arch=False)
    (repo / "sub_sym").mkdir()
    _symlink(repo / "sub_sym" / "eidos", ext_eidos, is_dir=True)
    assert not _is_under_nested_subproject_on_disk("sub_sym/eidos/system.md", repo.resolve(), ())
    assert not _is_under_nested_subproject_on_disk("eidos/system.md", repo.resolve(), ())

    genuine_sub = repo / "packages" / "billing"
    write_minimal_eidos(genuine_sub, system_id="SYS-BILL", title="Billing", include_arch=False)
    assert _is_under_nested_subproject_on_disk("packages/billing/eidos/system.md", repo.resolve(), ())

    # 2. discover_nested_subproject_roots symlink rejection & depth-4 cache invalidation
    mono = tmp_path / "mono"
    init_repository(mono, title="Mono Root")
    (mono / "services" / "sneaky").mkdir(parents=True)
    _symlink(mono / "services" / "sneaky" / "eidos", mono / "eidos", is_dir=True)
    (mono / "services" / "sneaky_ext").mkdir(parents=True)
    _symlink(mono / "services" / "sneaky_ext" / "eidos", ext_eidos, is_dir=True)
    assert discover_nested_subproject_roots(mono) == []

    deep_sub = mono / "apps" / "backend" / "services" / "billing"
    deep_sub.mkdir(parents=True)
    assert discover_nested_subproject_roots(mono) == []
    init_repository(deep_sub, title="Billing Sub")
    assert deep_sub.resolve() in discover_nested_subproject_roots(mono)

    # 3. Git subprocess calls pass encoding="utf-8", errors="replace"
    seen_kwargs: list[dict[str, object]] = []
    real_run = subprocess.run

    def _spy_run(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        if kwargs.get("text"):
            seen_kwargs.append(dict(kwargs))
        return real_run(*args, **kwargs)

    init_git_repo(mono)
    write_text(mono / "src" / "app.py", "x = 1\n")
    run_git(mono, "add", "src/app.py")
    monkeypatch.setattr("eidos.core.workspace.project_git.subprocess.run", _spy_run)
    get_tracked_files(mono)
    assert seen_kwargs and all(kw.get("encoding") == "utf-8" and kw.get("errors") == "replace" for kw in seen_kwargs)

    # 4. Symlinked test subdir escaping repo_root rejected by is_polyglot_test_file
    ext_tests = tmp_path / "outside_tests"
    write_text(ext_tests / "test_secret.py", "def test_x(): pass\n")
    (mono / "tests").mkdir(exist_ok=True)
    _symlink(mono / "tests" / "ext_dir", ext_tests, is_dir=True)
    assert is_polyglot_test_file(mono / "tests" / "ext_dir" / "test_secret.py", repo_root=mono) is False

    # 5. _is_dir_excluded_by_patterns
    assert _is_dir_excluded_by_patterns("src", ("**/[!A-Z]*",)) is False
    assert _is_dir_excluded_by_patterns("dist", ("", "dist/**")) is True
    assert _is_dir_excluded_by_patterns("build", ("build/",)) is True
    assert _is_dir_excluded_by_patterns("vendor/sub", ("vendor",)) is True
    assert _is_dir_excluded_by_patterns("anything", ("**",)) is True

    # 6. project_globs: POSIX char ranges without FutureWarning, literal brackets, brace CSV, normalize_rel_path
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert match_path_pattern("src/-.py", "src/[--z].py")
        assert match_path_pattern("src/a.py", "src/[--z].py")
        assert match_path_pattern("src/-.py", "src/[a--z].py")
        assert match_path_pattern("src/a.py", "src/[a---].py")
        assert match_path_pattern("a/b", "a[a--z]b") == 0
        assert match_path_pattern("app/0/page.tsx", "app/[foo--bar]/*.tsx") == 0
        assert match_path_pattern("src/0", "src/[!a--z]") > 0
    assert not [w for w in caught if issubclass(w.category, FutureWarning)]

    assert match_pattern_with_literal_brackets("app/[id]/page.tsx", "app/[id]/{page,layout}.tsx")
    assert match_pattern_with_literal_brackets("app/[id]/layout.tsx", "app/[id]/{page,layout}.tsx")
    assert not match_pattern_with_literal_brackets("app/[id]/error.tsx", "app/[id]/{page,layout}.tsx")
    assert match_pattern_with_literal_brackets("app/[id]/sub/", "app/[id]/*/")
    assert not match_pattern_with_literal_brackets("app/[id]/file.ts", "app/[id]/*/")
    assert match_pattern_with_literal_brackets("app/[id]/page.tsx", "app/[id]/") is True
    assert match_pattern_with_literal_brackets("app/[id]/page.tsx", "./app/[id]/page.tsx") is True
    assert match_pattern_with_literal_brackets("app/i/page.tsx", r"app\[id]\page.tsx") is False
    assert match_pattern_with_literal_brackets("app/i/page.tsx", r"app\[id]\*.tsx") is False

    assert segment_matches_with_literal_brackets("page.tsx", "{page,layout}.tsx") is True
    assert split_brace_aware_csv("src/foo{1.py,src/{a,b}.py,src/c.py") == [
        "src/foo{1.py",
        "src/{a,b}.py",
        "src/c.py",
    ]
    assert normalize_rel_path("/./src/a.py") == "src/a.py"
    assert match_path_pattern("/./src/a.py", "src/a.py") > 0


def test_config_init_symlink_dotdot_ambient_stop_and_missing_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """init_config_file blocks symlink/.. & loops, allows symlinked $TMPDIR, and survives missing HOME."""
    outside = tmp_path / "outside"
    (outside / "sub").mkdir(parents=True)
    (outside / "eidos").mkdir(parents=True)
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _symlink(repo / "link_sub", outside / "sub", is_dir=True)
    with pytest.raises(FileExistsError, match="symlink"):
        init_config_file(repo / "link_sub" / ".." / "eidos")
    assert not (outside / "eidos" / "eidos.yaml").exists()

    loop_a = repo / "loop_a"
    loop_b = repo / "loop_b"
    _symlink(loop_a, loop_b, is_dir=True)
    _symlink(loop_b, loop_a, is_dir=True)
    with pytest.raises(FileExistsError, match="symlink"):
        init_config_file(loop_a)

    real_tmp = tmp_path / "real_tmp"
    (real_tmp / "proj" / "eidos").mkdir(parents=True)
    sym_tmp = tmp_path / "sym_tmp"
    _symlink(sym_tmp, real_tmp, is_dir=True)
    monkeypatch.setenv("TMPDIR", str(sym_tmp))
    with patch("tempfile.gettempdir", return_value=str(sym_tmp)):
        assert init_config_file(sym_tmp / "proj" / "eidos").is_file()

    proj_no_home = tmp_path / "no_home_proj"
    (proj_no_home / "eidos").mkdir(parents=True)
    with patch.object(Path, "home", side_effect=RuntimeError("Could not determine home directory")):
        assert init_config_file(proj_no_home / "eidos").is_file()


@pytest.mark.parametrize("bad_name", ["", ".", "..", "../evil", "a/b", "a\\b", "bad\x00name"])
def test_init_repository_rejects_unsafe_eidos_dir_name(tmp_path: Path, bad_name: str) -> None:
    """init_repository rejects unsafe eidos_dir_name values."""
    with pytest.raises(ValueError, match="Invalid specifications directory name"):
        init_repository(tmp_path / "proj", eidos_dir_name=bad_name)


def test_init_repository_rejects_symlinks_ancestors_and_prunes_walk_symlinks(tmp_path: Path) -> None:
    """init_repository and _ensure_eidos_gitignore reject symlinked targets/ancestors and prune walk symlinks."""
    outside = tmp_path / "outside"
    outside.mkdir()

    sym_proj = tmp_path / "sym_proj"
    _symlink(sym_proj, outside, is_dir=True)
    with pytest.raises(ValueError, match="symbolic link"):
        init_repository(sym_proj)

    file_proj = write_text(tmp_path / "file_proj", "not a dir")
    with pytest.raises(ValueError, match="not a directory"):
        init_repository(file_proj)

    sym_repo = tmp_path / "sym_repo"
    _symlink(sym_repo, outside, is_dir=True)
    with pytest.raises(ValueError, match="symbolic link"):
        init_repository(sym_repo / "eidos")

    repo_file_eidos = tmp_path / "repo_file_eidos"
    write_text(repo_file_eidos / "eidos", "file")
    with pytest.raises(ValueError, match="not a directory"):
        init_repository(repo_file_eidos)

    repo_sym_sub = tmp_path / "repo_sym_sub"
    (repo_sym_sub / "eidos").mkdir(parents=True)
    _symlink(repo_sym_sub / "eidos" / "domains", outside, is_dir=True)
    with pytest.raises(ValueError):
        init_repository(repo_sym_sub, force=True)
    assert not (outside / ".gitkeep").exists()
    assert not (repo_sym_sub / "eidos" / "system.md").exists()

    repo_sym_ci = tmp_path / "repo_sym_ci"
    outside_ci = write_text(tmp_path / "outside_ci.yml", "original")
    (repo_sym_ci / ".github" / "workflows").mkdir(parents=True)
    _symlink(repo_sym_ci / ".github" / "workflows" / "eidos-drift.yml", outside_ci)
    with pytest.raises(ValueError):
        init_repository(repo_sym_ci, ci="github", force=True)
    assert outside_ci.read_text(encoding="utf-8") == "original"

    ext_empty = tmp_path / "ext_empty"
    ext_empty.mkdir()
    repo_walk = tmp_path / "repo_walk"
    (repo_walk / "eidos" / "custom_empty").mkdir(parents=True)
    _symlink(repo_walk / "eidos" / "extra_link", ext_empty, is_dir=True)
    ok, _msg, _files = init_repository(repo_walk, title="Walk Safe", force=True)
    assert ok
    assert (repo_walk / "eidos" / "custom_empty" / ".gitkeep").is_file()
    assert not (ext_empty / ".gitkeep").exists()

    sym_ed = tmp_path / "sym_ed"
    _symlink(sym_ed, outside, is_dir=True)
    with pytest.raises(ValueError, match="symlink"):
        _ensure_eidos_gitignore(sym_ed)

    real_ed = tmp_path / "real_ed"
    write_text(real_ed / ".gitignore", "*.tmp\n")
    _ensure_eidos_gitignore(real_ed)
    assert ".cache/" in (real_ed / ".gitignore").read_text(encoding="utf-8")

    clean_ci_repo = tmp_path / "clean_ci_repo"
    clean_ci_repo.mkdir()
    ok_ci, _msg_ci, files_ci = init_repository(clean_ci_repo, title=None, ci="github")
    assert ok_ci
    assert (clean_ci_repo / "eidos" / "system.md").read_bytes() == b""
    assert (clean_ci_repo / ".github" / "workflows" / "eidos-drift.yml").is_file()
    assert any(p.name == "eidos-drift.yml" for p in files_ci)

    # In-repo symlinked ancestor fails BEFORE writing skeleton outside repo
    init_outside = tmp_path / "init_outside"
    init_outside.mkdir()
    init_repo = tmp_path / "init_repo"
    (init_repo / ".git").mkdir(parents=True)
    _symlink(init_repo / "services", init_outside, is_dir=True)
    with pytest.raises(ValueError, match="symlink"):
        init_repository(init_repo / "services" / "api", title="API")
    assert not (init_outside / "api").exists()
    with pytest.raises(ValueError, match="symlink"):
        _ensure_eidos_gitignore(init_repo / "services" / "eidos")
    assert not (init_outside / "eidos").exists()


# =============================================================================
# 4. CLI Routing, Symlink Guards, Config/Error Handling & Devcontainer
# =============================================================================


def test_cli_relative_subproject_drift_and_config_no_path_doubling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cli_runner: Any
) -> None:
    """-p <subproject>/eidos must not double subproject prefix in drift or config loading."""
    repo = init_git_repo(tmp_path / "monorepo")
    sub_eidos = write_minimal_eidos(
        repo / "services" / "billing", system_id="SYS-ACME", title="Acme System", arch_id="ARCH-ACME"
    )
    write_text(sub_eidos / "eidos.yaml", "version: 1\nworkspace:\n  exclude:\n    - generated/**\n")
    commit_all(repo, "init")

    monkeypatch.chdir(repo)
    rel_eidos = Path("services/billing/eidos")

    cfg, cfg_path, _sources = load_cli_repo_config_with_sources(rel_eidos, json_output=True)
    assert cfg_path is not None
    assert cfg_path.resolve() == (sub_eidos / "eidos.yaml").resolve()
    assert "generated/**" in cfg.workspace.exclude

    res = cli_runner.invoke(app, ["drift", "-p", str(rel_eidos), "--uncommitted", "--json"])
    assert res.exit_code == 0, res.output
    payload = json.loads(res.output)
    assert payload["total_specs"] >= 2
    assert payload["valid_specs"] == payload["total_specs"]
    assert payload["is_clean"] is True


def test_cli_explicit_dot_eidos_not_hijacked_by_parent_or_hint_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cli_runner: Any
) -> None:
    """Explicit `--path ./eidos` must never redirect to parent repo or hint_files subproject."""
    repo = tmp_path / "repo"
    write_minimal_eidos(repo / "eidos", system_id="SYS-ACME", title="Acme System", arch_id="ARCH-ACME")
    sub_dir = repo / "packages" / "empty_pkg"
    sub_dir.mkdir(parents=True)

    other_sub = repo / "packages" / "subproj"
    write_minimal_eidos(other_sub / "eidos", system_id="SYS-SUB", title="Sub System", arch_id="ARCH-SUB")
    write_text(other_sub / "src" / "a.py", "def hello():\n    return 1\n")

    monkeypatch.chdir(sub_dir)
    assert cli_runner.invoke(app, ["validate", "./eidos", "--json"]).exit_code != 0

    parent_cfg = write_text(repo / "eidos" / "eidos.yaml", "version: 1\n# sentinel-parent\n")
    assert cli_runner.invoke(app, ["config", "init", "--path", "./eidos", "--force"]).exit_code != 0
    assert "# sentinel-parent" in parent_cfg.read_text(encoding="utf-8")

    monkeypatch.chdir(repo)
    ctx_res = cli_runner.invoke(app, ["context", "--path", "./eidos", "-f", "packages/subproj/src/a.py", "--json"])
    assert ctx_res.exit_code == 0, ctx_res.output
    ctx_payload = json.loads(ctx_res.output)
    assert all("packages/subproj/eidos" not in str(c.get("file_path", "")) for c in ctx_payload.get("components", []))


def test_cli_repo_named_eidos_not_misclassified_as_spec_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cli_runner: Any
) -> None:
    """A repository directory named `eidos` containing `eidos/` resolves repo_root to itself."""
    repo = tmp_path / "eidos"
    spec_dir = write_minimal_eidos(repo / "eidos", system_id="SYS-ACME", title="Acme System", arch_id="ARCH-ACME")
    write_text(spec_dir / "eidos.yaml", "version: 1\ndoctor:\n  updates_check: false\n")
    write_text(repo / "src" / "app.py", "def run():\n    return True\n")

    assert resolve_cli_repo_root(repo) == repo.resolve()
    assert resolve_cli_repo_root(spec_dir) == repo.resolve()

    monkeypatch.chdir(repo)
    cfg_res = cli_runner.invoke(app, ["config", "show", "-p", ".", "--json"])
    assert cfg_res.exit_code == 0, cfg_res.output
    assert json.loads(cfg_res.output)["config"]["doctor"]["updates_check"] is False

    res = cli_runner.invoke(app, ["spec", "discover", "-p", ".", "--json"])
    assert res.exit_code == 0, res.output
    assert Path(json.loads(res.output)["repo_root"]).resolve() == repo.resolve()


def test_cli_shared_hint_preserves_symlink_and_abs_glob_normalization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cli_runner: Any
) -> None:
    """Hint file preserves symlinked eidos/; absolute globs collapse .. and skip cwd fallback."""
    ext_eidos = write_minimal_eidos(tmp_path / "evil_outside", system_id="SYS-TEST", title="Test", include_arch=False)
    write_text(
        ext_eidos / "deltas" / "dlt-2026-001.md",
        "---\ntype: delta/mutation\nid: DLT-2026-001\ntitle: External\nstatus: proposed\n"
        "intent:\n  kind: feature\n  summary: External.\nmutations: []\n---\n# External\n",
    )
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    sub = repo / "sub"
    write_text(sub / "src" / "app.py", "x = 1\n")
    _symlink(sub / "eidos", ext_eidos, is_dir=True)

    monkeypatch.chdir(repo)
    hinted = _resolve_hint_file_eidos_dir("sub/eidos/deltas/dlt-2026-001.md")
    assert hinted is not None and hinted.is_symlink()

    res = cli_runner.invoke(app, ["delta", "delete", "sub/eidos/deltas/dlt-2026-001.md", "--force"])
    assert res.exit_code != 0
    assert (ext_eidos / "deltas" / "dlt-2026-001.md").exists()

    loop_ed = repo / "loop_eidos"
    _symlink(loop_ed, loop_ed, is_dir=True)
    assert normalize_cli_spec_target("loop_eidos/system.md", loop_ed) == "system.md"

    write_text(repo / "src" / "pkg" / "_shared.py", "x = 1\n")
    (repo / "tests").mkdir(exist_ok=True)
    monkeypatch.chdir(repo / "src" / "pkg")
    normed = normalize_cli_repo_paths(
        [
            f"{repo.resolve()}/src/../tests/*.py",
            f"{repo.resolve()}/src/../../outside/*.conf",
            f"{repo.resolve()}/_shared*.py",
        ],
        repo,
        allow_cwd_glob_fallback=True,
    )
    assert normed[0] == "tests/*.py"
    assert normed[1].startswith("/") and "outside/*.conf" in normed[1]
    assert normed[2] == "_shared*.py"


def test_cli_symlink_guards_across_commands_and_memory_oserror_handling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cli_runner: Any
) -> None:
    """All delta/spec/memory/index/context CLI commands reject symlinked eidos/; memory commands emit JSON OSErrors."""
    outside = tmp_path / "ext_repo"
    init_repository(outside, title="Outside Repo")
    ext_eidos = outside / "eidos"
    ext_delta = write_text(
        ext_eidos / "deltas" / "dlt-2026-001.md",
        "---\ntype: delta/mutation\nid: DLT-2026-001\ntitle: External Delta\nstatus: proposed\n"
        "intent:\n  kind: feature\n  motivation: Test.\nmutations:\n  - operation: add\n    target: CMP-X\n---\n# D\n",
    )
    shutil.rmtree(ext_eidos / ".cache", ignore_errors=True)

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    sym_eidos = repo / "eidos"
    _symlink(sym_eidos, ext_eidos, is_dir=True)
    monkeypatch.chdir(repo)

    commands: list[list[str]] = [
        ["delta", "list", "-p", str(sym_eidos), "--json"],
        ["delta", "show", "DLT-2026-001", "-p", str(sym_eidos), "--json"],
        ["delta", "create", "auto", "-t", "Test", "-p", str(sym_eidos)],
        ["delta", "verify", "DLT-2026-001", "-p", str(sym_eidos), "--json"],
        ["delta", "audit", "DLT-2026-001", "-p", str(sym_eidos), "--json"],
        ["delta", "status", "-p", str(sym_eidos), "--json"],
        ["delta", "status", "DLT-2026-001", "approved", "-p", str(sym_eidos), "--json"],
        ["delta", "apply", "DLT-2026-001", "--no-verify", "-p", str(sym_eidos), "--json"],
        ["delta", "delete", "DLT-2026-001", "-f", "-p", str(sym_eidos)],
        ["delta", "conflicts", "-p", str(sym_eidos), "--json"],
        ["delta", "changelog", "--stdout", "-p", str(sym_eidos)],
        ["delta", "archive", "--dry-run", "-p", str(sym_eidos), "--json"],
        ["spec", "list", "-p", str(sym_eidos), "--json"],
        ["spec", "show", "SYS-OUTSIDE-REPO", "-p", str(sym_eidos)],
        ["spec", "create", "domain", "DOM-X", "-t", "X", "-p", str(sym_eidos)],
        ["spec", "delete", "SYS-OUTSIDE-REPO", "-f", "-p", str(sym_eidos)],
        ["memory", "list", "-p", str(sym_eidos), "--json"],
        ["memory", "search", "test", "-p", str(sym_eidos), "--json"],
        ["memory", "show", "MEM-X", "-p", str(sym_eidos), "--json"],
        ["memory", "audit", "-p", str(sym_eidos), "--json"],
        ["memory", "add", "-t", "Note", "-g", "Guidance", "-p", str(sym_eidos), "--json"],
        ["memory", "update", "MEM-X", "-t", "New", "-p", str(sym_eidos), "--json"],
        ["memory", "verify", "MEM-X", "-p", str(sym_eidos), "--json"],
        ["memory", "archive", "MEM-X", "-p", str(sym_eidos), "--json"],
        ["memory", "promote", "MEM-X", "--to", "policy", "--spec-id", "POL-X", "-p", str(sym_eidos), "--json"],
        ["index", "sync", "-p", str(sym_eidos), "--json"],
        ["index", "status", "-p", str(sym_eidos), "--json"],
        ["context", "-p", str(sym_eidos), "--json"],
    ]
    for argv in commands:
        r = cli_runner.invoke(app, argv)
        assert r.exit_code != 0, f"Expected symlink rejection for {argv}, got 0: {r.output}"
        assert "symbolic link" in r.output.lower() or "symlink" in r.output.lower(), (argv, r.output)

    assert ext_delta.is_file() and "status: proposed" in ext_delta.read_text(encoding="utf-8")
    assert (ext_eidos / "system.md").is_file()
    assert not (ext_eidos / ".cache" / "index.db").exists()

    # Non-git project with symlinked eidos/ also fails closed without writing external cache
    nongit_proj = tmp_path / "nongit_proj"
    nongit_proj.mkdir()
    _symlink(nongit_proj / "eidos", ext_eidos, is_dir=True)
    assert cli_runner.invoke(app, ["index", "status", "-p", str(nongit_proj / "eidos"), "--json"]).exit_code == 1
    assert not (ext_eidos / ".cache" / "index.db").exists()

    # Memory read & write commands catch OSError / PermissionError cleanly via fail_cli JSON output
    real_repo = tmp_path / "real_repo"
    init_repository(real_repo, title="Mem Err Repo")
    real_ed = real_repo / "eidos"

    def _raise_os(*_a: Any, **_kw: Any) -> Any:
        raise OSError("disk read failed")

    for fn_name in ("list_memories", "search_memories", "show_memory", "audit_memories"):
        monkeypatch.setattr(mem_cli, fn_name, _raise_os)

    for argv in (
        ["memory", "list", "-p", str(real_ed), "--json"],
        ["memory", "search", "foo", "-p", str(real_ed), "--json"],
        ["memory", "show", "MEM-FOO", "-p", str(real_ed), "--json"],
        ["memory", "audit", "-p", str(real_ed), "--json"],
    ):
        r = cli_runner.invoke(app, argv)
        assert r.exit_code != 0
        assert "disk read failed" in json.loads(r.output).get("error", "")

    for fn_name, cli_args in (
        ("add_memory", ["memory", "add", "--title", "Note", "-p", str(real_ed), "--json"]),
        ("update_memory", ["memory", "update", "MEM-1", "--title", "N2", "-p", str(real_ed), "--json"]),
        ("verify_memory", ["memory", "verify", "MEM-1", "-p", str(real_ed), "--json"]),
        ("archive_memory", ["memory", "archive", "MEM-1", "-p", str(real_ed), "--json"]),
        (
            "promote_memory",
            ["memory", "promote", "MEM-1", "--to", "policy", "--spec-id", "POL-1", "-p", str(real_ed), "--json"],
        ),
    ):
        with monkeypatch.context() as mp:
            mp.setattr(
                f"eidos.cli.memory_commands.{fn_name}",
                lambda *_a, **_kw: (_ for _ in ()).throw(PermissionError("read-only fs")),
            )
            res_mem = cli_runner.invoke(app, cli_args)
            assert res_mem.exit_code == 1
            assert "read-only fs" in orjson.loads(res_mem.stdout)["error"]


def test_cli_context_init_config_discover_and_validate_edge_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cli_runner: Any
) -> None:
    """Subproject context config, init double-strip/loop, config show symlink, env fail-closed, discover .spec/specs, monorepo validate key."""
    # 1. Subproject context config loaded via _resolve_cli_config_roots
    mono = tmp_path / "mono"
    (mono / ".git").mkdir(parents=True)
    sub = mono / "services" / "api"
    sub_eidos = _scaffold_demo_eidos(sub)
    write_text(sub_eidos / "eidos.yaml", "version: 1\ncontext:\n  default_tier: anchor\n")
    write_text(sub / "src" / "main.py", "x = 1\n")
    res_ctx = cli_runner.invoke(app, ["context", "-p", str(sub_eidos), "-f", str(sub / "src" / "main.py"), "--json"])
    assert res_ctx.exit_code == 0, res_ctx.output
    assert orjson.loads(res_ctx.output)["tier"] == "anchor"

    # 2. `eidos init <repo>/eidos` does not double-strip eidos/ and symlink loop fails cleanly
    target_repo = tmp_path / "my_service"
    target_repo.mkdir()
    res_init = cli_runner.invoke(app, ["init", str(target_repo / "eidos"), "--title", "My Service"])
    assert res_init.exit_code == 0, res_init.output
    assert (target_repo / "eidos" / "system.md").is_file()
    assert not (tmp_path / "eidos").exists()

    loop_a = tmp_path / "init_loop_a"
    loop_b = tmp_path / "init_loop_b"
    _symlink(loop_a, loop_b, is_dir=True)
    _symlink(loop_b, loop_a, is_dir=True)
    res_loop = cli_runner.invoke(app, ["init", str(loop_a)])
    assert res_loop.exit_code != 0
    assert res_loop.exception is None or isinstance(res_loop.exception, SystemExit)

    # 3. config show uses CLI config roots and rejects symlinked eidos.yaml
    cfg_repo = tmp_path / "cfg_repo"
    (cfg_repo / ".git").mkdir(parents=True)
    cfg_eidos = _scaffold_demo_eidos(cfg_repo)
    write_text(cfg_eidos / "eidos.yaml", "version: 1\ncontext:\n  default_tier: anchor\n")
    res_ok = cli_runner.invoke(app, ["config", "show", "-p", str(cfg_eidos), "--json"])
    assert res_ok.exit_code == 0, res_ok.output
    data = orjson.loads(res_ok.output)
    assert data["status"] == "loaded"
    assert data["config"]["context"]["default_tier"] == "anchor"

    ext_cfg = write_text(tmp_path / "ext_cfg.yaml", "version: 1\n")
    (cfg_eidos / "eidos.yaml").unlink()
    _symlink(cfg_eidos / "eidos.yaml", ext_cfg)
    assert cli_runner.invoke(app, ["config", "show", "-p", str(cfg_eidos), "--json"]).exit_code != 0

    # 4. Invalid EIDOS_* env var fails closed in eidos validate --json
    val_repo = tmp_path / "val_env"
    init_repository(val_repo, title="Env Repo")
    monkeypatch.setenv("EIDOS_DRIFT_FAIL_ON_WARNINGS", "yes_please")
    res_env = cli_runner.invoke(app, ["validate", str(val_repo / "eidos"), "--json"])
    monkeypatch.delenv("EIDOS_DRIFT_FAIL_ON_WARNINGS", raising=False)
    assert res_env.exit_code == 1
    env_payload = orjson.loads(res_env.stdout)
    assert env_payload["is_clean"] is False and env_payload["schema_errors"]

    # 5. spec discover without --path detects .spec/ and specs/
    dot_repo = tmp_path / "dot_spec_repo"
    (dot_repo / ".git").mkdir(parents=True)
    write_text(
        dot_repo / ".spec" / "system.md",
        "---\ntype: product/system\nid: SYS-DOT\ntitle: Dot Spec\nstatus: active\n---\n# Dot\n",
    )
    write_text(dot_repo / ".spec" / "eidos.yaml", "workspace:\n  exclude:\n    - ignored/**\n")
    monkeypatch.chdir(dot_repo)
    res_disc = cli_runner.invoke(app, ["spec", "discover", "--json"])
    assert res_disc.exit_code == 0, res_disc.output
    assert orjson.loads(res_disc.stdout)["eidos_initialized"] is True

    specs_repo = tmp_path / "specs_dir_repo"
    (specs_repo / ".git").mkdir(parents=True)
    write_text(
        specs_repo / "specs" / "system.md",
        "---\ntype: product/system\nid: SYS-SPECS\ntitle: Specs Dir\nstatus: active\n---\n# Specs\n",
    )
    monkeypatch.chdir(specs_repo)
    res_disc2 = cli_runner.invoke(app, ["spec", "discover", "--json"])
    assert res_disc2.exit_code == 0, res_disc2.output
    assert orjson.loads(res_disc2.stdout)["eidos_initialized"] is True

    # 6. Monorepo validate --json symlink error uses single 'sub/eidos' key (no double prefix)
    mono_val = tmp_path / "mono_val"
    init_repository(mono_val, title="Root Mono")
    (mono_val / "sub").mkdir()
    _symlink(mono_val / "sub" / "eidos", val_repo / "eidos", is_dir=True)
    monkeypatch.chdir(mono_val)
    monkeypatch.setattr(
        "eidos.cli.spec_commands.discover_workspace_eidos_dirs",
        lambda _cwd: [mono_val / "eidos", mono_val / "sub" / "eidos"],
    )
    res_mono = cli_runner.invoke(app, ["validate", "--json"])
    assert res_mono.exit_code == 1
    mono_payload = orjson.loads(res_mono.stdout)
    assert "sub/eidos" in mono_payload["schema_errors"]
    assert "sub/sub/eidos" not in mono_payload["schema_errors"]


def test_cli_robustness_limits_globs_and_markup_escaping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cli_runner: Any
) -> None:
    """Doctor/plugin Rich escaping, glob normalization, delta show non-list mutations, and --limit min=1."""
    real_repo = tmp_path / "real_glob_repo"
    (real_repo / "src").mkdir(parents=True)
    link_repo = tmp_path / "link_glob_repo"
    _symlink(link_repo, real_repo, is_dir=True)
    assert normalize_cli_repo_paths([f"{link_repo}/src/*.py"], real_repo) == ["src/*.py"]
    assert normalize_cli_repo_paths([f"{link_repo}/*.py"], real_repo) == ["*.py"]

    mono_root = tmp_path / "mono_brace"
    auth_sub = mono_root / "services" / "auth"
    (auth_sub / "src").mkdir(parents=True)
    monkeypatch.chdir(mono_root)
    assert normalize_cli_repo_paths(["services/auth/{src/a.py,tests/b.py}"], auth_sub) == ["{src/a.py,tests/b.py}"]
    assert normalize_cli_repo_paths(["services/auth/src/{a.py,b.py}"], auth_sub) == ["src/{a.py,b.py}"]
    assert normalize_cli_repo_paths(["../outside/*.py"], auth_sub, allow_cwd_glob_fallback=True)[0].endswith("/*.py")

    loop_eidos = tmp_path / "loop_cli_eidos"
    _symlink(loop_eidos, loop_eidos, is_dir=True)
    assert cli_runner.invoke(app, ["index", "status", "-p", str(loop_eidos), "--json"]).exit_code == 1

    doc_repo = tmp_path / "doc_repo"
    init_repository(doc_repo, title="Doc Repo")
    write_text(doc_repo / "eidos" / "eidos.yaml", '"[/red]": true\n')
    res_doc = cli_runner.invoke(app, ["doctor", "--path", str(doc_repo / "eidos")])
    assert res_doc.exit_code == 1
    assert res_doc.exception is None or isinstance(res_doc.exception, SystemExit)

    write_text(
        doc_repo / "eidos" / "deltas" / "dlt-2026-009.md",
        "---\ntype: delta/mutation\nid: DLT-2026-009\ntitle: Bad Mut\nstatus: proposed\nmutations: 123\n---\n# M\n",
    )
    res_show = cli_runner.invoke(app, ["delta", "show", "DLT-2026-009", "-p", str(doc_repo / "eidos"), "--json"])
    assert res_show.exit_code == 0, res_show.output
    assert orjson.loads(res_show.stdout)["mutations"] == []

    assert (
        cli_runner.invoke(app, ["index", "search", "portal", "--limit", "-5", "-p", str(doc_repo / "eidos")]).exit_code
        == 1
    )
    assert (
        cli_runner.invoke(app, ["index", "find-symbol", "x", "--limit", "-5", "-p", str(doc_repo / "eidos")]).exit_code
        == 1
    )
    assert (
        cli_runner.invoke(app, ["memory", "search", "x", "--limit", "-5", "-p", str(doc_repo / "eidos")]).exit_code == 1
    )

    plug_proj = tmp_path / "plug_markup"
    (plug_proj / "eidos").mkdir(parents=True)
    write_text(
        plug_proj / ".agents" / "skills" / "eidos" / "SKILL.md",
        '---\nname: "eidos[/bold green]"\ndescription: Valid test skill description.\nmetadata:\n  version: "[/bold red]boom"\n---\n# Skill\n',
    )
    res_plug = cli_runner.invoke(app, ["doctor", "-p", str(plug_proj)])
    assert res_plug.exit_code == 1, res_plug.output
    compact_out = "".join(res_plug.output.split())
    assert "[/boldred]boom" in compact_out or "[/bold" in res_plug.output
    assert "boom" in res_plug.output


def test_cli_portal_commands_containment_alignment_and_mount_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cli_runner: Any
) -> None:
    """Portal CLI rejects ancestor/loop/symlinked roots & outputs, aligns config/subdirs, and supports mount symlinks."""
    outside_eidos = tmp_path / "outside_eidos"
    _write_spec(
        outside_eidos / "system.md",
        {"type": "product/system", "id": "SYS-OUT", "title": "Out", "status": "active"},
    )
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "src").mkdir()
    _symlink(repo / "eidos", outside_eidos, is_dir=True)
    out_site = tmp_path / "site_bad"

    assert cli_runner.invoke(app, ["portal", "build", "-p", str(repo / "src"), "-o", str(out_site)]).exit_code != 0
    assert not out_site.exists()

    # Empty/markerless ancestor symlinked eidos/ rejected in _resolve_safe_portal_roots
    empty_ext = tmp_path / "empty_ext"
    empty_ext.mkdir()
    repo_anc2 = tmp_path / "repo_anc2"
    (repo_anc2 / ".git").mkdir(parents=True)
    (repo_anc2 / "src" / "pkg").mkdir(parents=True)
    _symlink(repo_anc2 / "eidos", empty_ext, is_dir=True)
    assert (
        cli_runner.invoke(app, ["portal", "build", "-p", str(repo_anc2 / "src" / "pkg"), "-o", str(out_site)]).exit_code
        != 0
    )
    assert not out_site.exists()

    # `repo/docs/guide.md` with symlinked `repo/eidos -> outside` fails closed
    rc1_repo = tmp_path / "rc1_repo"
    (rc1_repo / ".git").mkdir(parents=True)
    write_text(rc1_repo / "docs" / "guide.md", "# Guide\n")
    _symlink(rc1_repo / "eidos", outside_eidos, is_dir=True)
    rc1_out = tmp_path / "rc1_out"
    assert cli_runner.invoke(app, ["portal", "build", "-p", str(rc1_repo / "docs"), "-o", str(rc1_out)]).exit_code != 0
    assert not rc1_out.exists()

    # Subdirectory inside real eidos/ discovers ancestor eidos/ cleanly
    sub_repo = tmp_path / "sub_repo"
    (sub_repo / ".git").mkdir(parents=True)
    sub_eidos = _scaffold_demo_eidos(sub_repo)
    out_sub = tmp_path / "site_sub"
    res_sub = cli_runner.invoke(
        app, ["portal", "build", "-p", str(sub_eidos / "domains"), "-o", str(out_sub), "--single-file"]
    )
    assert res_sub.exit_code == 0, res_sub.output
    assert (out_sub / "index.html").is_file()

    # Repo with NO eidos/ hits repo boundary cleanly
    no_eidos_repo = tmp_path / "no_eidos_repo"
    (no_eidos_repo / ".git").mkdir(parents=True)
    (no_eidos_repo / "sub").mkdir()
    res_no_eidos = cli_runner.invoke(
        app,
        ["portal", "build", "-p", str(no_eidos_repo / "sub"), "-o", str(tmp_path / "site_no_eidos"), "--single-file"],
    )
    assert res_no_eidos.exit_code == 0, res_no_eidos.output

    # Symlink loop, missing dir, plain file, and symlinked --out fail cleanly
    loop_a = tmp_path / "p_loop_a"
    loop_b = tmp_path / "p_loop_b"
    _symlink(loop_a, loop_b, is_dir=True)
    _symlink(loop_b, loop_a, is_dir=True)
    assert cli_runner.invoke(app, ["portal", "build", "-p", str(loop_a), "-o", str(tmp_path / "s_loop")]).exit_code != 0
    assert cli_runner.invoke(app, ["portal", "build", "-p", str(tmp_path / "no_such_dir")]).exit_code != 0
    not_a_dir = write_text(tmp_path / "plain_file", "x")
    assert cli_runner.invoke(app, ["portal", "build", "-p", str(not_a_dir)]).exit_code != 0

    good_repo = tmp_path / "good_repo"
    (good_repo / ".git").mkdir(parents=True)
    good_eidos = _scaffold_demo_eidos(good_repo)
    ext_out = tmp_path / "ext_out"
    ext_out.mkdir()
    sym_out = tmp_path / "sym_out"
    _symlink(sym_out, ext_out, is_dir=True)
    res_sym_out = cli_runner.invoke(app, ["portal", "build", "-p", str(good_eidos), "-o", str(sym_out)])
    assert res_sym_out.exit_code != 0
    assert res_sym_out.exception is None or isinstance(res_sym_out.exception, SystemExit)
    assert not (ext_out / "index.html").exists()

    # Non-git project under benign symlinked mount succeeds (both -p only and both -p and -o)
    real_mount = tmp_path / "real_mount"
    proj_under_mount = real_mount / "nongit_proj"
    _scaffold_demo_eidos(proj_under_mount)
    link_mount = tmp_path / "link_mount"
    _symlink(link_mount, real_mount, is_dir=True)
    out_ok = tmp_path / "site_ok"
    res_ok = cli_runner.invoke(
        app,
        ["portal", "build", "-p", str(link_mount / "nongit_proj" / "eidos"), "-o", str(out_ok), "--single-file"],
    )
    assert res_ok.exit_code == 0, res_ok.output
    assert (out_ok / "index.html").is_file()

    res_both = cli_runner.invoke(
        app,
        [
            "portal",
            "build",
            "-p",
            str(link_mount / "nongit_proj" / "eidos"),
            "-o",
            str(link_mount / "nongit_proj" / "site"),
            "--single-file",
        ],
    )
    assert res_both.exit_code == 0, res_both.output
    assert (real_mount / "nongit_proj" / "site" / "index.html").is_file()

    # portal serve config alignment across eidos/, populated subdir, sibling docs/, custom spec root, .spec/, standalone
    captured: dict[str, Any] = {}
    monkeypatch.setattr("eidos.cli.portal_commands.run_portal_server", lambda **kw: captured.update(kw))

    res_serve = cli_runner.invoke(app, ["portal", "serve", "-p", str(good_eidos)])
    assert res_serve.exit_code == 0, res_serve.output
    assert captured["eidos_dir"] == good_eidos.resolve()

    rc2_repo = tmp_path / "rc2_repo"
    (rc2_repo / ".git").mkdir(parents=True)
    rc2_eidos = _scaffold_demo_eidos(rc2_repo)
    _write_spec(
        rc2_eidos / "domains" / "billing.md",
        {
            "type": "product/domain",
            "id": "DOM-BILL",
            "title": "Billing",
            "status": "active",
            "classification": "core",
        },
    )
    write_text(rc2_eidos / "eidos.yaml", "version: 1\nportal:\n  serve:\n    port: 4321\n")
    captured.clear()
    res_rc2a = cli_runner.invoke(app, ["portal", "serve", "-p", str(rc2_eidos / "domains")])
    assert res_rc2a.exit_code == 0, res_rc2a.output
    assert captured["port"] == 4321

    write_text(rc2_repo / "docs" / "guide.md", "# Guide\n")
    captured.clear()
    res_rc2_docs = cli_runner.invoke(app, ["portal", "serve", "-p", str(rc2_repo / "docs")])
    assert res_rc2_docs.exit_code == 0, res_rc2_docs.output
    assert captured["port"] == 4321
    assert captured["eidos_dir"] == rc2_eidos.resolve()

    custom_spec_root = tmp_path / "custom_specs"
    (custom_spec_root / "architecture" / "containers").mkdir(parents=True)
    res_custom = cli_runner.invoke(
        app, ["portal", "build", "-p", str(custom_spec_root), "-o", str(tmp_path / "custom_out"), "--single-file"]
    )
    assert res_custom.exit_code == 0, res_custom.output

    dot_spec = rc2_repo / ".spec"
    write_text(dot_spec / "eidos.yaml", "version: 1\nportal:\n  serve:\n    port: 4444\n")
    captured.clear()
    res_rc2b = cli_runner.invoke(app, ["portal", "serve", "-p", str(dot_spec)])
    assert res_rc2b.exit_code == 0, res_rc2b.output
    assert captured["port"] == 4444
    assert captured["eidos_dir"] == dot_spec.resolve()

    ws_parent = tmp_path / "ws_parent"
    ws_parent.mkdir()
    _symlink(ws_parent / "eidos", outside_eidos, is_dir=True)
    standalone = ws_parent / "sandbox" / "empty_target"
    standalone.mkdir(parents=True)
    res_rc2c = cli_runner.invoke(
        app, ["portal", "build", "-p", str(standalone), "-o", str(tmp_path / "rc2c_out"), "--single-file"]
    )
    assert res_rc2c.exit_code == 0, res_rc2c.output


def test_devcontainer_install_sh_posix_and_fail_fast(tmp_path: Path) -> None:
    """install.sh is POSIX sh valid and aborts on failed uv download or failing eidos --version."""
    repo_root = Path(__file__).resolve().parent.parent
    install_sh = repo_root / "devcontainer-features" / "src" / "eidos" / "install.sh"
    text = install_sh.read_text(encoding="utf-8")
    assert text.startswith("#!/bin/sh\n")

    sh_check = subprocess.run(["sh", "-n", str(install_sh)], capture_output=True, text=True, check=False)
    assert sh_check.returncode == 0, sh_check.stderr

    fake_bin = tmp_path / "bin"
    write_text(fake_bin / "id", "#!/bin/sh\necho 0\n").chmod(0o755)
    write_text(fake_bin / "uv", "#!/bin/sh\nexit 0\n").chmod(0o755)
    write_text(fake_bin / "chmod", "#!/bin/sh\nexit 0\n").chmod(0o755)

    patched = write_text(
        tmp_path / "install_fail_ver.sh",
        text.replace('export PATH="/usr/local/bin:$PATH"', 'export PATH="$PATH"')
        .replace('"/usr/local/bin"', f'"{tmp_path / "local_bin"}"')
        .replace('"/usr/local/share/uv/tools"', f'"{tmp_path / "uv_tools"}"')
        .replace('"/usr/local/share/uv/python"', f'"{tmp_path / "uv_python"}"')
        .replace("/usr/local/bin/eidos --version", "false")
        .replace("/usr/local/share/uv /usr/local/bin/eidos", str(tmp_path)),
    )
    patched.chmod(stat.S_IRWXU)
    env = {**os.environ, "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}"}
    res = subprocess.run(["sh", str(patched)], env=env, capture_output=True, text=True, check=False)
    assert res.returncode != 0
