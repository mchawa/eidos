"""Consolidated regression tests for VCS diff/snapshot, drift engine, invariants,
onboarding governance, lifecycle deltas/memory, and monorepo subproject routing.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import tarfile
import tempfile
import warnings
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import orjson
import pytest
import typer

import eidos.core.index.sync.cochange as cc_mod
import eidos.vcs.invariants as inv_mod
from eidos.cli._workspace import (
    discover_workspace_eidos_dirs,
    require_cli_eidos_dir,
    resolve_git_diff_workspace_eidos_dirs,
    resolve_uncommitted_workspace_eidos_dirs,
)
from eidos.cli.main import app as cli_app
from eidos.core.index.ast.indexer import get_ast_indexer
from eidos.core.index.ast_diff import PublicSymbolDiff
from eidos.core.index.context.memories import (
    _prefix_git_pathspec,
    _resolve_git_context_and_prefix,
    _resolve_squash_merge_baseline,
    evaluate_memory_freshness,
    resolve_memory_freshness_batch,
)
from eidos.core.index.graph.affected_tests import format_affected_tests
from eidos.core.index.graph.graph_index import ArchitecturalIndex, get_architectural_index
from eidos.core.index.graph.storage import save_test_binding_cache
from eidos.core.index.sync import sync_index
from eidos.core.index.sync.cochange import (
    _bind_index_cochange_git_source,
    _get_index_cochange_git_source,
    _resolve_git_commit_sha,
    is_cochange_dirty,
    sync_git_cochange,
)
from eidos.core.lifecycle.audit import AuditEngine, _tombstone_pattern_matches
from eidos.core.lifecycle.delta_verifier import (
    _inspect_delta_git_creation,
    _lexical_eidos_rel_path,
    detect_delta_conflicts,
    is_delta_ready_to_apply,
    verify_delta_mutations,
)
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.lifecycle.memory import (
    add_memory,
    archive_memory,
    find_memory_by_id_or_path,
    update_memory,
)
from eidos.core.lifecycle.memory.format import _check_memory_write_dirs_not_symlink
from eidos.core.lifecycle.scaffolder import (
    _is_contract_target_mapped,
    create_spec,
    discover_repository_blueprint,
)
from eidos.core.spec.boundary_validator import evaluate_import_boundaries
from eidos.core.spec.models import ValidationReport
from eidos.core.spec.parser import dump_spec_document, parse_spec_file
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.config import (
    DEFAULT_CONFIG,
    ConfigValidationError,
    load_repo_config,
    load_repo_config_with_errors,
    parse_config_yaml_text,
    validate_config_file,
)
from eidos.core.workspace.config_validation import validate_config_data
from eidos.core.workspace.project import (
    _safe_resolve_or_none,
    clear_subproject_roots_cache,
    discover_nested_subproject_prefixes,
    discover_nested_subproject_roots,
    escape_literal_bracket_segments,
    is_excluded_by_config,
    is_polyglot_test_file,
)
from eidos.core.workspace.project_git import _discover_eidos_dirs_at_ref
from eidos.core.workspace.project_paths import _iter_root_glob_files
from eidos.plugin.agents_md import project_agents_md_block, project_claude_import_block
from eidos.plugin.managed_block import remove_managed_block, render_managed_block
from eidos.vcs.cross_layer import _delta_targets_system_spec
from eidos.vcs.diff import (
    POLYGLOT_TEST_PATTERNS,
    GitResolutionError,
    _resolve_base_and_merge_base,
    _resolve_base_ref,
    classify_changed_files,
    get_git_diff_files,
)
from eidos.vcs.drift import detect_drift
from eidos.vcs.invariants import (
    _build_cached_test_file_entry,
    _filter_valid_test_functions,
    _load_or_update_test_binding_cache,
    _scan_and_strip_ts_calls,
    _strip_ts_disabled_and_suite_calls,
)
from eidos.vcs.snapshot import (
    _head_tree_has_symlink,
    _load_head_commit_config,
    _materialize_head_snapshot,
    _neutralized_symlink_target,
    _safe_extract_member,
    _validate_onboarding_governance,
)
from eidos.vcs.structural import (
    _clean_symbol_name,
    _collect_design_subgraph,
    _has_effective_structural_diff,
    _resolve_bound_design_ids,
    _SpecDiffInspector,
    _strip_overload_suffix,
    _structural_addition_for,
    _SymbolMapCache,
)
from tests._helpers import (
    commit_all,
    git_stdout,
    init_git_repo,
    inv_id,
    run_git,
    write_minimal_eidos,
    write_text,
)

# ---------------------------------------------------------------------------
# Shared domain scaffolding helpers
# ---------------------------------------------------------------------------


def _domain_md(dom_id: str = "DOM-CORE", title: str = "Core Domain") -> str:
    return (
        "---\n"
        "type: product/domain\n"
        f"id: {dom_id}\n"
        f"title: {title}\n"
        "status: active\n"
        "classification: core\n"
        "---\n\n"
        f"# {title}\n"
    )


def _write_eidos_with_domain(
    target: Path,
    *,
    direct: bool = False,
    system_id: str = "SYS-APP",
    title: str = "Sample App",
    include_arch: bool = True,
    include_domain: bool = True,
) -> Path:
    """Write a minimal ``eidos/`` workspace (or custom-named spec dir when ``direct=True``) with ``DOM-CORE``."""
    if direct:
        eidos_dir = target
        (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
        (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
        (eidos_dir / "domains" / "core" / "capabilities").mkdir(parents=True, exist_ok=True)
        write_text(
            eidos_dir / "system.md",
            "---\n"
            "type: product/system\n"
            f"id: {system_id}\n"
            f"title: {title}\n"
            "status: active\n"
            "version: 1.0.0\n"
            "archetypes: [service]\n"
            "---\n"
            f"# {title}\n",
        )
        if include_arch:
            write_text(
                eidos_dir / "architecture" / "system-architecture.md",
                "---\n"
                "type: tech/architecture\n"
                "id: ARCH-APP\n"
                f"title: {title} Architecture\n"
                "status: active\n"
                "c4_context:\n"
                "  actors: []\n"
                "  external_systems: []\n"
                "---\n"
                f"# {title} Architecture\n",
            )
    else:
        eidos_dir = write_minimal_eidos(target, system_id=system_id, title=title, include_arch=include_arch)
    if include_domain:
        write_text(eidos_dir / "domains" / "core" / "domain.md", _domain_md())
    return eidos_dir


def _container_md(
    cnt_id: str,
    title: str,
    source_paths: str | list[str],
    *,
    container_type: str = "library",
    runtime: str = "python",
    domain: str | None = None,
    tier: str | None = None,
    version: str | None = None,
    provides: list[str] | None = None,
    consumes: list[str] | None = None,
    body: str = "",
) -> str:
    lines = [
        "---",
        "type: tech/container",
        f"id: {cnt_id}",
        f"title: {title}",
        "status: active",
    ]
    if version:
        lines.append(f'version: "{version}"')
    lines.extend([f"container_type: {container_type}", f"runtime: {runtime}"])
    if domain:
        lines.append(f"domain: {domain}")
    if tier:
        lines.append(f"tier: {tier}")
    if isinstance(source_paths, str):
        lines.append(f"source_path: {source_paths}")
    else:
        lines.append("source_path:")
        for sp in source_paths:
            lines.append(f'  - "{sp}"' if any(ch in sp for ch in "*?[]") else f"  - {sp}")
    if provides or consumes:
        lines.append("contracts:")
        if provides:
            lines.append("  provides:")
            for p in provides:
                lines.append(f"    - {p}")
        if consumes:
            lines.append("  consumes:")
            for c in consumes:
                lines.append(f"    - {c}")
    lines.extend(["---", "", f"# {title}", "", body or f"Container {cnt_id}."])
    return "\n".join(lines) + "\n"


def _component_md(
    cmp_id: str,
    title: str,
    container: str,
    source_paths: str | list[str],
    *,
    version: str | None = None,
    body: str = "",
) -> str:
    lines = [
        "---",
        "type: tech/component",
        f"id: {cmp_id}",
        f"title: {title}",
        "status: active",
    ]
    if version:
        lines.append(f'version: "{version}"')
    lines.append(f"container: {container}")
    if isinstance(source_paths, str):
        lines.append(f"source_path: {source_paths}")
    else:
        lines.append("source_path:")
        for sp in source_paths:
            lines.append(f'  - "{sp}"' if any(ch in sp for ch in "*?[]") else f"  - {sp}")
    lines.extend(["---", f"# {title}"])
    if body:
        lines.extend(["", body.strip()])
    return "\n".join(lines) + "\n"


def _delta_md(
    delta_id: str,
    title: str,
    mutations_yaml: str,
    *,
    status: str = "proposed",
    kind: str = "feature",
    motivation: str | None = None,
    base_commit: str | None = None,
    tombstone_yaml: str = "",
) -> str:
    vcs_section = f"vcs:\n  base_commit: {base_commit}\n" if base_commit else ""
    return (
        "---\n"
        "type: delta/mutation\n"
        f"id: {delta_id}\n"
        f"title: {title}\n"
        f"status: {status}\n"
        f"{vcs_section}"
        "intent:\n"
        f"  kind: {kind}\n"
        f"  motivation: {motivation or title}\n"
        "mutations:\n"
        f"{mutations_yaml}"
        f"{tombstone_yaml}"
        "---\n\n"
        f"# {title}\n"
    )


def _write_memory_doc(path: Path, mem_id: str, title: str) -> Path:
    return write_text(
        path,
        "---\n"
        "type: agent/memory\n"
        f"id: {mem_id}\n"
        f"title: {title}\n"
        "category: feedback\n"
        "status: active\n"
        f"summary: Summary for {title}.\n"
        "verified_at: '2026-12-01'\n"
        "---\n"
        f"# {title}\n\n"
        "## Guidance\n\n"
        f"Guidance for {title}.\n",
    )


def _init_minimal_subproject(
    proj_root: Path,
    *,
    sys_id: str,
    cnt_id: str,
    cmp_id: str,
    source_paths: list[str] | None = None,
    code_rel: str = "src/api.py",
    code_body: str = "def compute(x: int) -> int:\n    return x + 1\n",
) -> None:
    sp = source_paths or ["src/**"]
    write_text(
        proj_root / "eidos" / "system.md",
        "---\n"
        "type: product/system\n"
        f"id: {sys_id}\n"
        f"title: {sys_id} System\n"
        "status: active\n"
        "archetypes:\n"
        "  - library\n"
        "---\n"
        f"# {sys_id}\n",
    )
    write_text(
        proj_root / "eidos" / "architecture" / "containers" / f"{cnt_id.lower()}.md",
        _container_md(
            cnt_id,
            f"{cnt_id} Container",
            sp,
            container_type="service",
            runtime="Python 3.12",
            version="1.0.0",
        ),
    )
    write_text(
        proj_root / "eidos" / "architecture" / "components" / f"{cmp_id.lower()}.md",
        _component_md(
            cmp_id,
            f"{cmp_id} Component",
            cnt_id,
            sp,
            version="1.0.0",
            body="## Public Surface\n- `compute(x: int) -> int`\n",
        ),
    )
    if code_rel:
        write_text(proj_root / code_rel, code_body)


def _run_onboarding_check(
    onboarding_files: list[str],
    eval_root: Path,
    old_text: str | None,
    new_text: str | None,
    *,
    repo_root: Path | None = None,
) -> tuple[bool, ValidationReport]:
    report = ValidationReport()
    drifted = _validate_onboarding_governance(
        onboarding_files=onboarding_files,
        repo_root=repo_root or eval_root,
        eval_root=eval_root,
        effective_uncommitted=True,
        fetch_versions_fn=lambda _p: (old_text, new_text),
        validation_report=report,
    )
    return drifted, report


def _setup_linguist_generated_repo(repo: Path, *, ratchet_max: int | None = None) -> None:
    init_git_repo(repo)
    write_minimal_eidos(repo, system_id="SYS-TEST", title="Test System", include_arch=False)
    ratchet_yaml = ""
    if ratchet_max is not None:
        ratchet_yaml = (
            "  ratchet_baseline:\n"
            "    - source: CNT-CORE\n"
            "      target: CNT-UI\n"
            f"      max_imports: {ratchet_max}\n"
            "      reason: legacy coupling\n"
        )
    write_text(
        repo / "eidos" / "architecture" / "system-architecture.md",
        "---\n"
        "type: tech/architecture\n"
        "id: ARCH-MAIN\n"
        "title: System Architecture\n"
        "status: active\n"
        "c4_context:\n"
        "  actors: []\n"
        "  external_systems: []\n"
        "import_boundaries:\n"
        "  tier_rules:\n"
        "    core:\n"
        "      deny:\n"
        "        - presentation\n"
        "    presentation:\n"
        "      allow:\n"
        "        - core\n"
        f"{ratchet_yaml}"
        "---\n\n"
        "# System Architecture\n",
    )
    write_text(
        repo / "eidos" / "architecture" / "containers" / "cnt-core.md",
        _container_md("CNT-CORE", "Core", ["src/core/**"], tier="core"),
    )
    write_text(
        repo / "eidos" / "architecture" / "containers" / "cnt-ui.md",
        _container_md("CNT-UI", "UI", ["src/ui/**"], tier="presentation"),
    )
    write_text(
        repo / ".gitattributes",
        "src/core/gen_bad.py linguist-generated=true\nsrc/core/gen_consumer.py linguist-generated=true\n",
    )
    write_text(repo / "src" / "__init__.py", "")
    write_text(repo / "src" / "core" / "__init__.py", "")
    write_text(repo / "src" / "ui" / "__init__.py", "")
    write_text(repo / "src" / "ui" / "widget.py", "def render_widget(x: int) -> str:\n    return str(x)\n")
    write_text(
        repo / "src" / "core" / "gen_bad.py", "from src.ui.widget import render_widget\nOUT = render_widget(1)\n"
    )
    write_text(
        repo / "src" / "core" / "gen_consumer.py",
        "from src.ui.widget import render_widget\nGEN = render_widget(2)\n",
    )
    write_text(
        repo / "src" / "ui" / "real_consumer.py",
        "from src.ui.widget import render_widget\nREAL = render_widget(3)\n",
    )


class _StubSymbolMapCache(_SymbolMapCache):
    """Test double providing prebuilt public/boundary symbol maps for deterministic diff evaluation."""

    def __init__(
        self,
        cf: str,
        old_map: dict[tuple[str, str, str], str],
        new_map: dict[tuple[str, str, str], str],
    ) -> None:
        super().__init__({cf: ("// old\n", "// new\n")})
        self._maps[(cf, 0)] = dict(old_map)
        self._maps[(cf, 1)] = dict(new_map)
        self._boundary_maps[(cf, 0)] = dict(old_map)
        self._boundary_maps[(cf, 1)] = dict(new_map)


# ===========================================================================
# Section 1: Git Diff, Base Ref Resolution & drift.base_ref Config Validation
# ===========================================================================


def test_annotated_tag_peels_to_commit_oid_for_diff_resolution(git_repo: Path) -> None:
    """Annotated tags must peel via ^{commit} so auto base-ref resolution diffs against tag~1 instead of []."""
    write_text(git_repo / "a.py", "def a() -> int:\n    return 1\n")
    c1_sha = commit_all(git_repo, "c1")

    write_text(git_repo / "b.py", "def b() -> int:\n    return 2\n")
    c2_sha = commit_all(git_repo, "c2")
    run_git(git_repo, "tag", "-a", "v1.0.0", "-m", "Release 1.0.0")

    write_text(git_repo / "c.py", "def c() -> int:\n    return 3\n")
    c3_sha = commit_all(git_repo, "c3")
    run_git(git_repo, "tag", "-a", "v2.0.0", "-m", "Release 2.0.0")
    # Create origin/main at c3 (matching main) so v1.0.0 is an ancestor of origin/main
    run_git(git_repo, "update-ref", "refs/remotes/origin/main", c3_sha)

    # Verify v1.0.0 tag object OID actually differs from c2 commit OID
    assert git_stdout(git_repo, "rev-parse", "v1.0.0") != c2_sha
    assert git_stdout(git_repo, "rev-parse", "v1.0.0^{commit}") == c2_sha

    # 1. Ancestor annotated tag v1.0.0 must resolve to v1.0.0~1 (c1), NOT origin/main with merge-base == c2
    resolved_base, resolved_mb, fell_back = _resolve_base_and_merge_base(git_repo, base_ref=None, head_ref="v1.0.0")
    assert fell_back is False
    assert resolved_base == "v1.0.0~1"
    assert resolved_mb == c1_sha
    assert get_git_diff_files(git_repo, base_ref=None, head_ref="v1.0.0") == ["b.py"]

    # 2. Annotated tag at HEAD (v2.0.0 == origin/main == main) must advance to v2.0.0~1 (c2)
    resolved_base2, resolved_mb2, fell_back2 = _resolve_base_and_merge_base(git_repo, base_ref=None, head_ref="v2.0.0")
    assert fell_back2 is False
    assert resolved_base2 == "v2.0.0~1"
    assert resolved_mb2 == c2_sha
    assert get_git_diff_files(git_repo, base_ref=None, head_ref="v2.0.0") == ["c.py"]

    # 3. Explicit annotated tag range v1.0.0..v2.0.0 works
    assert get_git_diff_files(git_repo, base_ref="v1.0.0", head_ref="v2.0.0") == ["c.py"]

    # 4. Non-commit blob object ref must fail closed instead of resolving as a commit
    with pytest.raises(GitResolutionError):
        _resolve_base_ref(git_repo, base_ref="HEAD:a.py")


def test_config_rejects_option_like_and_invalid_drift_base_ref(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cli_runner: Any
) -> None:
    """config.py must reject leading '-' and whitespace/control Git refs for drift.base_ref in env, YAML, and validators."""
    eidos_dir = tmp_path / "eidos"
    eidos_dir.mkdir(parents=True)

    # 1. EIDOS_DRIFT_BASE_REF option-like ref rejected
    cfg_env, errs_env = load_repo_config_with_errors(
        eidos_dir=eidos_dir,
        repo_root=tmp_path,
        env={"EIDOS_DRIFT_BASE_REF": "--upload-pack=evil"},
    )
    assert cfg_env.drift.base_ref is None
    assert any("EIDOS_DRIFT_BASE_REF" in e and "invalid Git ref" in e for e in errs_env)
    with pytest.raises(ConfigValidationError):
        load_repo_config(eidos_dir=eidos_dir, repo_root=tmp_path, env={"EIDOS_DRIFT_BASE_REF": "--upload-pack=evil"})

    # 2. YAML drift.base_ref option-like and whitespace refs rejected in parse_config_yaml_text and disk loader
    for bad_ref in ("--upload-pack=evil", "-main", "main branch", "main\x00bad"):
        yaml_text = f"version: 1\ndrift:\n  base_ref: {json.dumps(bad_ref)}\n"
        cfg_txt, errs_txt, _src = parse_config_yaml_text(yaml_text, repo_root=tmp_path, env={})
        assert cfg_txt.drift.base_ref is None
        assert any("drift.base_ref" in e and "invalid Git ref" in e for e in errs_txt)

    write_text(eidos_dir / "eidos.yaml", 'version: 1\ndrift:\n  base_ref: "--upload-pack=evil"\n')
    cfg_disk, errs_disk = load_repo_config_with_errors(eidos_dir=eidos_dir, repo_root=tmp_path, env={})
    assert cfg_disk.drift.base_ref is None
    assert any("drift.base_ref" in e and "invalid Git ref" in e for e in errs_disk)

    # 3. validate_config_data & validate_config_file reject invalid drift.base_ref even alongside another error
    bad_cfg_errs = validate_config_data({"version": 1, "drift": {"base_ref": "--upload-pack=evil", "strict": "bad"}})
    assert any("drift.base_ref" in e for e in bad_cfg_errs), bad_cfg_errs
    cfg_file = write_text(tmp_path / "eidos_bad.yaml", 'version: 1\ndrift:\n  base_ref: "--upload-pack=evil"\n')
    file_errs = validate_config_file(cfg_file)
    assert any("drift.base_ref" in e for e in file_errs), file_errs

    # 4. Valid refs still accepted in both YAML and env
    write_text(eidos_dir / "eidos.yaml", 'version: 1\ndrift:\n  base_ref: "origin/main"\n')
    cfg_ok = load_repo_config(eidos_dir=eidos_dir, repo_root=tmp_path, env={})
    assert cfg_ok.drift.base_ref == "origin/main"

    cfg_env_ok = load_repo_config(eidos_dir=eidos_dir, repo_root=tmp_path, env={"EIDOS_DRIFT_BASE_REF": "release/v1.3"})
    assert cfg_env_ok.drift.base_ref == "release/v1.3"

    # 5. CLI `eidos config show --json` exits non-zero on option-like EIDOS_DRIFT_BASE_REF
    monkeypatch.setenv("EIDOS_DRIFT_BASE_REF", "--upload-pack=evil")
    cli_res = cli_runner.invoke(cli_app, ["config", "show", "-p", str(eidos_dir), "--json"])
    assert cli_res.exit_code != 0


# ===========================================================================
# Section 2: Head Snapshot Materialization, Symlink Guards & Non-UTF-8 Paths
# ===========================================================================


def test_load_head_commit_config_fails_closed_on_non_utf8_eidos_yaml(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Non-UTF-8 eidos/eidos.yaml must fail closed in _load_head_commit_config and surface in eval_config_errors."""
    eidos_dir = _write_eidos_with_domain(git_repo)
    write_text(git_repo / "src" / "app.py", "def run() -> int:\n    return 1\n")
    write_text(eidos_dir / "eidos.yaml", "version: 1\n")
    commit_all(git_repo, "c1 valid config")

    # Commit invalid UTF-8 bytes into eidos/eidos.yaml
    (eidos_dir / "eidos.yaml").write_bytes(b"version: 1\ndrift:\n  base_ref: evil\n# \xff invalid utf8\n")
    commit_all(git_repo, "c2 invalid utf8 config")

    # 1. Direct _load_head_commit_config must not raise UnicodeDecodeError and must fail closed to DEFAULT_CONFIG
    loaded = _load_head_commit_config(git_repo, git_repo, "eidos", "HEAD")
    assert loaded == DEFAULT_CONFIG
    assert loaded.drift.base_ref is None

    # Env overrides still work when file bytes fail UTF-8 decoding
    with monkeypatch.context() as m:
        m.setenv("EIDOS_DRIFT_BASE_REF", "develop")
        loaded_env = _load_head_commit_config(git_repo, git_repo, "eidos", "HEAD")
        assert loaded_env.drift.base_ref == "develop"

    # 2. End-to-end commit-range detect_drift must not crash and must surface the UTF-8 error in eval_config_errors
    dr = detect_drift(git_repo, base_ref="HEAD~1", head_ref="HEAD", eidos_dir=eidos_dir, uncommitted=False)
    assert dr.is_clean is False
    assert dr.eval_config_errors
    assert any("utf-8" in err.lower() or "decode" in err.lower() for err in dr.eval_config_errors)
    # Ensure no temporary snapshot directory path leaks into eval_config_errors
    assert not any("eidos_head_" in err for err in dr.eval_config_errors)
    assert os.path.exists(git_repo / "eidos" / "eidos.yaml")


def test_snapshot_post_verification_neutralizes_multihop_and_eloop_symlinks(git_repo: Path) -> None:
    """Post-verification replaces escaping multi-hop chains and ELOOP cycles with dangling symlinks."""
    eidos_dir = _write_eidos_with_domain(git_repo)
    write_text(eidos_dir / "eidos.yaml", "version: 1\nportal:\n  build:\n    out_dir: site\n")
    write_text(git_repo / "README.md", "# Sample\n")
    (git_repo / "docs").mkdir()
    (git_repo / "sub" / "deep").mkdir(parents=True)

    # Multi-hop escape: "site" sorts before "sub/deep/hop", so both pass single-hop validation initially
    os.symlink("sub/deep/hop/..", git_repo / "site")
    os.symlink("../..", git_repo / "sub" / "deep" / "hop")

    # ELOOP cycle inside eidos/
    os.symlink("loop_b.md", eidos_dir / "loop_a.md")
    os.symlink("loop_a.md", eidos_dir / "loop_b.md")

    # Valid in-repo symlink must remain working
    os.symlink("../README.md", git_repo / "docs" / "valid_link.txt")
    commit_all(git_repo, "commit symlinks")

    snap_tmp = _materialize_head_snapshot(
        git_root=git_repo,
        repo_root=git_repo,
        target_eidos=eidos_dir,
        eidos_rel_prefix="eidos",
        head_ref="HEAD",
    )
    assert snap_tmp is not None
    try:
        snap_res = Path(snap_tmp.name).resolve()

        # Multi-hop escaping symlink 'site' must be a dangling symlink (NOT a regular file)
        snap_site = snap_res / "site"
        assert snap_site.is_symlink() is True
        assert stat.S_ISLNK(os.lstat(snap_site).st_mode) is True
        assert os.readlink(snap_site) == "__eidos_outside_symlink__"
        assert snap_site.exists() is False
        assert snap_site.is_file() is False

        # Config validation must still catch portal.build.out_dir traversing the symlink
        cfg_errs = validate_config_file(snap_res / "eidos" / "eidos.yaml", repo_root=snap_res)
        assert any("symbolic link" in err for err in cfg_errs), f"expected symlink error, got: {cfg_errs}"

        # ELOOP cycle symlinks must be neutralized into non-looping dangling symlinks
        for loop_name in ("loop_a.md", "loop_b.md"):
            loop_p = snap_res / "eidos" / loop_name
            assert loop_p.is_symlink() is True
            assert os.readlink(loop_p) == "__eidos_outside_symlink__"
            assert loop_p.exists() is False
            assert loop_p.is_file() is False
            resolved_loop = _safe_resolve_or_none(loop_p)
            assert resolved_loop is not None
            assert resolved_loop.is_relative_to(snap_res)

        # SpecValidator skips dangling .md symlinks cleanly instead of parsing placeholder text
        report = SpecValidator().validate_directory(snap_res / "eidos")
        assert not any("loop_a.md" in k or "loop_b.md" in k for k in report.schema_errors)
        assert any("eidos.yaml" in k for k in report.schema_errors)

        # Legitimate in-repo relative symlink stays intact and resolves inside snapshot
        valid_link = snap_res / "docs" / "valid_link.txt"
        assert valid_link.is_symlink() is True
        assert valid_link.resolve() == (snap_res / "README.md").resolve()
        assert valid_link.read_text(encoding="utf-8") == "# Sample\n"
    finally:
        snap_tmp.cleanup()


def test_snapshot_eloop_config_file_and_windows_symlink_fallback(
    git_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ELOOP eidos.yaml is rejected as a broken symlink, and OSError on os.symlink falls back cleanly."""
    eidos_dir = _write_eidos_with_domain(git_repo)

    # ELOOP cycle directly on eidos/eidos.yaml
    os.symlink("loop_cfg", eidos_dir / "eidos.yaml")
    os.symlink("eidos.yaml", eidos_dir / "loop_cfg")
    # Pathological symlink literally named __eidos_outside_symlink__ pointing outside
    os.symlink("/nonexistent_outside_path", git_repo / "__eidos_outside_symlink__")
    commit_all(git_repo, "eloop config")

    snap_tmp = _materialize_head_snapshot(
        git_root=git_repo,
        repo_root=git_repo,
        target_eidos=eidos_dir,
        eidos_rel_prefix="eidos",
        head_ref="HEAD",
    )
    assert snap_tmp is not None
    try:
        snap_res = Path(snap_tmp.name).resolve()
        snap_cfg = snap_res / "eidos" / "eidos.yaml"
        assert snap_cfg.is_symlink() is True
        assert snap_cfg.is_file() is False
        assert os.readlink(snap_cfg) == "__eidos_outside_symlink__"

        errs = validate_config_file(snap_cfg, repo_root=snap_res)
        assert any("broken symbolic link" in err for err in errs), f"expected broken symlink error, got: {errs}"

        # Literal __eidos_outside_symlink__ avoids self-looping
        lit_sym = snap_res / "__eidos_outside_symlink__"
        assert lit_sym.is_symlink() is True
        assert os.readlink(lit_sym) == "__eidos_outside_symlink_target__"
        resolved_lit = _safe_resolve_or_none(lit_sym)
        assert resolved_lit is not None and resolved_lit.is_relative_to(snap_res)
    finally:
        snap_tmp.cleanup()

    # Simulate unprivileged Windows where post-verification os.symlink raises OSError
    real_symlink = os.symlink
    calls = 0

    def _flaky_symlink(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
        nonlocal calls
        calls += 1
        # First 3 calls materialize the 3 tracked symlinks; subsequent post-verification calls fail
        if calls > 3:
            raise OSError("symlink privilege unavailable")
        real_symlink(src, dst, *args, **kwargs)

    monkeypatch.setattr("eidos.vcs.snapshot.os.symlink", _flaky_symlink)
    snap_fallback = _materialize_head_snapshot(
        git_root=git_repo,
        repo_root=git_repo,
        target_eidos=eidos_dir,
        eidos_rel_prefix="eidos",
        head_ref="HEAD",
    )
    assert snap_fallback is not None
    try:
        fb_cfg = Path(snap_fallback.name).resolve() / "eidos" / "eidos.yaml"
        assert fb_cfg.is_file() is True
        assert fb_cfg.read_text(encoding="utf-8") == "__eidos_outside_symlink__\n"
    finally:
        snap_fallback.cleanup()


def test_snapshot_and_head_tree_symlink_handle_non_utf8_paths(
    git_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_materialize_head_snapshot and _head_tree_has_symlink decode raw ls-tree bytes via surrogateescape."""
    eidos_dir = _write_eidos_with_domain(git_repo)
    (git_repo / "portal").mkdir()
    write_text(git_repo / "docs" / "日本語.txt", "hello\n")
    os.symlink("../../outside_dir", git_repo / "portal" / "日本語")

    raw_non_utf8_created = False
    try:
        raw_file = os.fsencode(git_repo / "docs") + b"/latin1_\xe9_note.txt"
        with open(raw_file, "wb") as fh:
            fh.write(b"latin1 path\n")
        raw_sym = os.fsencode(git_repo / "docs") + b"/bad_\xff_link"
        os.symlink(b"/outside_target", raw_sym)
        raw_non_utf8_created = True
    except OSError:
        raw_non_utf8_created = False

    commit_all(git_repo, "track non-ascii and non-utf8 paths")

    assert _head_tree_has_symlink(git_repo, "HEAD", "", "portal/日本語") is True
    assert _head_tree_has_symlink(git_repo, "HEAD", "", "docs/日本語.txt") is False
    if raw_non_utf8_created:
        real_raw_sym_rel = b"docs/bad_\xff_link".decode("utf-8", errors="surrogateescape")
        real_raw_file_rel = b"docs/latin1_\xe9_note.txt".decode("utf-8", errors="surrogateescape")
        assert _head_tree_has_symlink(git_repo, "HEAD", "", real_raw_sym_rel) is True
        assert _head_tree_has_symlink(git_repo, "HEAD", "", real_raw_file_rel) is False

    snap_tmp = _materialize_head_snapshot(
        git_root=git_repo,
        repo_root=git_repo,
        target_eidos=eidos_dir,
        eidos_rel_prefix="eidos",
        head_ref="HEAD",
    )
    assert snap_tmp is not None
    try:
        snap_res = Path(snap_tmp.name).resolve()
        assert (snap_res / "eidos" / "system.md").is_file()
        assert (snap_res / "docs" / "日本語.txt").is_file()
        assert (snap_res / "portal" / "日本語").is_symlink()
        assert os.readlink(snap_res / "portal" / "日本語") == "__eidos_outside_symlink__"
        if raw_non_utf8_created:
            snap_raw_file = os.fsencode(snap_res / "docs") + b"/latin1_\xe9_note.txt"
            assert os.path.isfile(snap_raw_file)
            snap_raw_sym = os.fsencode(snap_res / "docs") + b"/bad_\xff_link"
            assert os.path.islink(snap_raw_sym)
            assert os.readlink(snap_raw_sym) == b"__eidos_outside_symlink__"
    finally:
        snap_tmp.cleanup()

    # 2. Deterministic subprocess spy verifying raw bytes mode (no text=True) and surrogateescape decoding/encoding
    recorded_ls_tree_kwargs: list[dict[str, Any]] = []
    recorded_update_index_stdin: list[bytes] = []
    real_run = subprocess.run

    def _spy_run(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
        if "ls-tree" in cmd:
            recorded_ls_tree_kwargs.append(dict(kwargs))
            assert not kwargs.get("text"), f"git ls-tree must capture raw bytes (text=False), got: {kwargs}"
        if "update-index" in cmd and isinstance(kwargs.get("input"), bytes):
            recorded_update_index_stdin.append(kwargs["input"])
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr("eidos.vcs.snapshot.subprocess.run", _spy_run)
    assert _head_tree_has_symlink(git_repo, "HEAD", "", "portal/日本語") is True
    snap_spy = _materialize_head_snapshot(
        git_root=git_repo,
        repo_root=git_repo,
        target_eidos=eidos_dir,
        eidos_rel_prefix="eidos",
        head_ref="HEAD",
    )
    assert snap_spy is not None
    snap_spy.cleanup()
    assert len(recorded_ls_tree_kwargs) >= 2
    if raw_non_utf8_created:
        assert any(b"docs/bad_\xff_link\x00" in payload for payload in recorded_update_index_stdin)

    # 3. Direct non-UTF-8 raw bytes output in _head_tree_has_symlink (guaranteed on all OSes/locales)
    surrogate_target = b"sub/bad_\xff_link".decode("utf-8", errors="surrogateescape")

    def _mock_ls_tree_non_utf8(_cmd: list[str], *_args: Any, **kwargs: Any) -> Any:
        assert not kwargs.get("text")
        payload = (
            b"100644 blob "
            + (b"a" * 40)
            + b"\tsub/ok_\x80.txt\x00120000 blob "
            + (b"b" * 40)
            + b"\tsub/bad_\xff_link\x00"
        )
        return SimpleNamespace(returncode=0, stdout=payload, stderr=b"")

    monkeypatch.setattr("eidos.vcs.snapshot.subprocess.run", _mock_ls_tree_non_utf8)
    assert _head_tree_has_symlink(git_repo, "HEAD", "", surrogate_target) is True
    assert _head_tree_has_symlink(git_repo, "HEAD", "", "sub/other") is False


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_snapshot_symlink_neutralization_avoids_placeholder_collisions(tmp_path: Path) -> None:
    """Neutralizing symlinks when placeholder sibling names exist never creates ELOOP cycles or non-dangling targets."""
    # 1. Direct unit checks on _neutralized_symlink_target
    sandbox = (tmp_path / "ph_sandbox").resolve()
    sandbox.mkdir()
    assert _neutralized_symlink_target(sandbox / "escape_link") == "__eidos_outside_symlink__"
    assert _neutralized_symlink_target(sandbox / "__eidos_outside_symlink__") == "__eidos_outside_symlink_target__"

    write_text(sandbox / "__eidos_outside_symlink__", "real file\n")
    tok1 = _neutralized_symlink_target(sandbox / "escape_link")
    assert tok1.startswith("__eidos_outside_symlink_") and tok1.endswith("__")
    assert tok1 != "__eidos_outside_symlink__"
    assert not (sandbox / tok1).exists() and not (sandbox / tok1).is_symlink()

    write_text(sandbox / "__eidos_outside_symlink_target__", "real target\n")
    tok2 = _neutralized_symlink_target(sandbox / "__eidos_outside_symlink__")
    assert tok2.startswith("__eidos_outside_symlink_") and tok2.endswith("__")
    assert tok2 not in ("__eidos_outside_symlink__", "__eidos_outside_symlink_target__")
    assert not (sandbox / tok2).exists() and not (sandbox / tok2).is_symlink()

    # 2. _safe_extract_member avoids colliding with an existing sibling regular file __eidos_outside_symlink__
    tar_dir = (tmp_path / "tar_sandbox").resolve()
    write_text(tar_dir / "sub" / "__eidos_outside_symlink__", "real sibling\n")
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w") as tw:
        ti = tarfile.TarInfo("sub/escape_tar")
        ti.type = tarfile.SYMTYPE
        ti.linkname = "/etc/hosts"
        tw.addfile(ti)
    tar_buf.seek(0)
    with tarfile.open(fileobj=tar_buf, mode="r") as tr:
        _safe_extract_member(tr, tr.getmembers()[0], tar_dir, tar_dir)
    tar_sym = tar_dir / "sub" / "escape_tar"
    assert tar_sym.is_symlink() is True
    assert tar_sym.exists() is False
    assert os.readlink(tar_sym) != "__eidos_outside_symlink__"

    # 3. End-to-end _materialize_head_snapshot with adversarial placeholder name collisions & mutual ELOOP
    repo = init_git_repo(tmp_path / "adv_snap_repo")
    eidos_dir = _write_eidos_with_domain(repo)
    write_text(repo / "README.md", "# Adv Snap\n")

    # (a) Root: BOTH placeholder names are escaping symlinks (previously created a mutual ELOOP cycle)
    os.symlink("/etc/passwd", repo / "__eidos_outside_symlink__")
    os.symlink("/etc/shadow", repo / "__eidos_outside_symlink_target__")

    # (b) dir_cycle: Literal mutual ELOOP cycle between the two placeholder names
    (repo / "dir_cycle").mkdir()
    os.symlink("__eidos_outside_symlink_target__", repo / "dir_cycle" / "__eidos_outside_symlink__")
    os.symlink("__eidos_outside_symlink__", repo / "dir_cycle" / "__eidos_outside_symlink_target__")

    # (c) dir_file_target: Regular file __eidos_outside_symlink_target__ + escaping __eidos_outside_symlink__
    write_text(repo / "dir_file_target" / "__eidos_outside_symlink_target__", "secret sibling\n")
    os.symlink("/etc/passwd", repo / "dir_file_target" / "__eidos_outside_symlink__")

    # (d) dir_file_primary: Regular file __eidos_outside_symlink__ + escaping escape_sym
    write_text(repo / "dir_file_primary" / "__eidos_outside_symlink__", "primary sibling\n")
    os.symlink("/etc/passwd", repo / "dir_file_primary" / "escape_sym")

    # (e) dir_valid_sym: Valid in-repo symlink __eidos_outside_symlink_target__ -> ../README.md + escaping sibling
    (repo / "dir_valid_sym").mkdir()
    os.symlink("../README.md", repo / "dir_valid_sym" / "__eidos_outside_symlink_target__")
    os.symlink("/etc/passwd", repo / "dir_valid_sym" / "__eidos_outside_symlink__")

    commit_all(repo, "adversarial placeholder symlinks")

    snap_tmp = _materialize_head_snapshot(
        git_root=repo,
        repo_root=repo,
        target_eidos=eidos_dir,
        eidos_rel_prefix="eidos",
        head_ref="HEAD",
    )
    assert snap_tmp is not None
    try:
        snap_res = Path(snap_tmp.name).resolve()
        neutralized_paths = [
            snap_res / "__eidos_outside_symlink__",
            snap_res / "__eidos_outside_symlink_target__",
            snap_res / "dir_cycle" / "__eidos_outside_symlink__",
            snap_res / "dir_cycle" / "__eidos_outside_symlink_target__",
            snap_res / "dir_file_target" / "__eidos_outside_symlink__",
            snap_res / "dir_file_primary" / "escape_sym",
            snap_res / "dir_valid_sym" / "__eidos_outside_symlink__",
        ]
        for p in neutralized_paths:
            assert p.is_symlink() is True, f"expected symlink at {p}"
            assert p.exists() is False, f"neutralized symlink {p} must remain dangling (readlink={os.readlink(p)!r})"
            resolved_p = _safe_resolve_or_none(p)
            assert resolved_p is not None, f"ELOOP survived at {p} (readlink={os.readlink(p)!r})"
            assert resolved_p.is_relative_to(snap_res), f"{p} escaped {snap_res}"
            lnk_target = p.parent / os.readlink(p)
            assert not lnk_target.exists() and not lnk_target.is_symlink(), (
                f"{p} points to existing sibling {lnk_target}"
            )

        # Sibling real files and valid in-repo symlink remain intact
        assert (snap_res / "dir_file_target" / "__eidos_outside_symlink_target__").read_text(
            encoding="utf-8"
        ) == "secret sibling\n"
        assert (snap_res / "dir_file_primary" / "__eidos_outside_symlink__").read_text(
            encoding="utf-8"
        ) == "primary sibling\n"
        valid_sym = snap_res / "dir_valid_sym" / "__eidos_outside_symlink_target__"
        assert valid_sym.is_symlink() is True
        assert valid_sym.read_text(encoding="utf-8") == "# Adv Snap\n"
    finally:
        snap_tmp.cleanup()


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_detect_drift_rejects_symlinked_eidos_and_outside_config(tmp_path: Path) -> None:
    """detect_drift does not pre-resolve eidos_dir before loading eidos.yaml and fails closed on symlinks."""
    # 1. Internal symlink repo/eidos -> repo/real_eidos with warn_only: true
    repo = init_git_repo(tmp_path / "internal_sym_repo")
    real_eidos = _write_eidos_with_domain(repo / "real_eidos", direct=True)
    write_text(
        real_eidos / "eidos.yaml",
        "version: 1\ndrift:\n  warn_only: true\n  checks:\n    broken_references: off\n",
    )
    (repo / "eidos").symlink_to("real_eidos")
    write_text(repo / "src" / "app.py", "def run() -> int:\n    return 1\n")
    commit_all(repo, "initial with symlinked eidos")

    # 1a. Uncommitted runs with eidos_dir=None, relative Path("eidos"), and absolute repo/"eidos"
    for ed_arg in (None, Path("eidos"), repo / "eidos"):
        res = detect_drift(repo, uncommitted=True, eidos_dir=ed_arg)
        assert res.eval_config is not None
        assert res.eval_config.drift.warn_only is False
        assert res.eval_config_errors
        assert any("symbolic link" in err.lower() for err in res.eval_config_errors)
        assert any("symbolic link" in err.lower() for err in res.validation_errors)
        assert res.validation_passed is False
        assert res.is_clean is False

    # 1b. Commit-range run when repo/eidos -> real_eidos is committed in Git
    write_text(repo / "src" / "app.py", "def run() -> int:\n    return 2\n")
    commit_all(repo, "modify app")
    res_range = detect_drift(repo, base_ref="HEAD~1", head_ref="HEAD", uncommitted=False, eidos_dir=repo / "eidos")
    assert res_range.eval_config is not None
    assert res_range.eval_config.drift.warn_only is False
    assert res_range.eval_config_errors
    assert any("symbolic link" in err.lower() for err in res_range.eval_config_errors)
    assert not any("eidos_head_" in err for err in res_range.eval_config_errors)
    assert any("symbolic link" in err.lower() for err in res_range.validation_errors)
    assert res_range.is_clean is False

    # 2. External symlink repo2/eidos -> outside/ext_eidos with warn_only: true
    outside = tmp_path / "outside_eidos_root"
    ext_eidos = _write_eidos_with_domain(outside / "ext_eidos", direct=True)
    write_text(ext_eidos / "eidos.yaml", "version: 1\ndrift:\n  warn_only: true\n")
    repo2 = init_git_repo(tmp_path / "external_sym_repo")
    (repo2 / "eidos").symlink_to(ext_eidos)
    commit_all(repo2, "external symlink")
    res_ext_sym = detect_drift(repo2, uncommitted=True)
    assert res_ext_sym.eval_config is not None
    assert res_ext_sym.eval_config.drift.warn_only is False
    assert res_ext_sym.eval_config_errors
    assert any("symbolic link" in err.lower() for err in res_ext_sym.validation_errors)
    assert res_ext_sym.is_clean is False

    # 3. Direct outside-repo eidos_dir (not symlink, outside repo_root containment)
    repo3 = init_git_repo(tmp_path / "containment_repo")
    write_text(repo3 / "README.md", "# Repo3\n")
    commit_all(repo3, "init repo3")
    res_outside = detect_drift(repo3, uncommitted=True, eidos_dir=ext_eidos)
    assert res_outside.eval_config is not None
    assert res_outside.eval_config.drift.warn_only is False
    assert res_outside.eval_config_errors
    assert any("outside repository root" in err.lower() for err in res_outside.validation_errors)
    assert res_outside.is_clean is False

    # 4. Positive control: legitimate symlinked workspace root with real eidos/ directory honors valid eidos.yaml
    real_ws = init_git_repo(tmp_path / "real_ws_ok")
    ok_eidos = _write_eidos_with_domain(real_ws)
    write_text(ok_eidos / "eidos.yaml", "version: 1\ndrift:\n  warn_only: true\n")
    commit_all(real_ws, "init valid")
    sym_ws = tmp_path / "sym_ws_ok"
    sym_ws.symlink_to(real_ws)
    res_ok = detect_drift(sym_ws, uncommitted=True)
    assert res_ok.eval_config is not None
    assert res_ok.eval_config.drift.warn_only is True
    assert res_ok.eval_config_errors == []
    assert res_ok.is_clean is True


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_commit_range_and_zero_config_eidos_symlinks_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """External/internal eidos symlinks fail closed in commit-range & uncommitted zero-config runs."""
    outside = tmp_path / "outside_f4"
    ext_eidos = _write_eidos_with_domain(outside / "ext_eidos", direct=True)

    # 1. Commit-range: PR branch replaces eidos/ with external symlink (no eidos.yaml) AND working tree points outside
    repo = init_git_repo(tmp_path / "pr_ext_sym_repo")
    _write_eidos_with_domain(repo)
    write_text(repo / "README.md", "# Base\n")
    base_sha = commit_all(repo, "base valid eidos")

    write_text(repo / "README.md", "# Base v2\n")
    clean_head_sha = commit_all(repo, "second clean commit on main")

    run_git(repo, "checkout", "-qb", "pr_ext_sym", base_sha)
    run_git(repo, "rm", "-rfq", "eidos")
    shutil.rmtree(repo / "eidos", ignore_errors=True)
    (repo / "eidos").symlink_to(ext_eidos)
    run_git(repo, "add", "eidos")
    run_git(repo, "commit", "-qm", "replace eidos with external symlink")

    # 1a. Commit-range against PR branch MUST fail closed even without eidos.yaml and with EIDOS_DRIFT_WARN_ONLY=1
    with monkeypatch.context() as mp:
        mp.setenv("EIDOS_DRIFT_WARN_ONLY", "1")
        dr_pr = detect_drift(repo, base_ref="main", head_ref="pr_ext_sym", uncommitted=False)
    assert dr_pr.is_clean is False
    assert dr_pr.drift_detected is True
    assert dr_pr.validation_passed is False
    assert dr_pr.eval_config is not None
    assert dr_pr.eval_config.drift.warn_only is False
    assert dr_pr.eval_config_errors
    assert any("symbolic link" in err.lower() for err in dr_pr.eval_config_errors)
    assert not any("eidos_head_" in err for err in dr_pr.eval_config_errors)
    assert any("symbolic link" in err.lower() for err in dr_pr.validation_errors)

    # 1b. While working tree still has external symlink eidos -> ext_eidos, commit-range on clean main passes
    snap_tmp = _materialize_head_snapshot(
        git_root=repo,
        repo_root=repo,
        target_eidos=ext_eidos,
        eidos_rel_prefix="eidos",
        head_ref=clean_head_sha,
    )
    assert snap_tmp is not None
    snap_tmp.cleanup()

    dr_clean_main = detect_drift(repo, base_ref=base_sha, head_ref=clean_head_sha, uncommitted=False)
    assert dr_clean_main.is_clean is True
    assert dr_clean_main.drift_detected is False
    assert dr_clean_main.eval_config_errors == []

    # 2. Zero-config (NO eidos.yaml) internal symlink in BOTH uncommitted and commit-range modes MUST fail closed
    repo_int = init_git_repo(tmp_path / "zero_cfg_internal_sym")
    _write_eidos_with_domain(repo_int / "real_eidos", direct=True)
    (repo_int / "eidos").symlink_to("real_eidos")
    commit_all(repo_int, "initial zero-config internal symlink")
    write_text(repo_int / "README.md", "# Touch\n")
    commit_all(repo_int, "touch readme")

    with monkeypatch.context() as mp:
        mp.setenv("EIDOS_DRIFT_WARN_ONLY", "true")
        dr_int_unc = detect_drift(repo_int, uncommitted=True)
        dr_int_rng = detect_drift(repo_int, base_ref="HEAD~1", head_ref="HEAD", uncommitted=False)
    for dr in (dr_int_unc, dr_int_rng):
        assert dr.is_clean is False
        assert dr.drift_detected is True
        assert dr.validation_passed is False
        assert dr.eval_config is not None
        assert dr.eval_config.drift.warn_only is False
        assert any("symbolic link" in err.lower() for err in dr.eval_config_errors)
        assert not any("eidos_head_" in err for err in dr.eval_config_errors)
        assert any("symbolic link" in err.lower() for err in dr.validation_errors)

    # 3. Zero-config uncommitted external symlink + symlinked parent dir MUST fail closed and not touch external .cache
    repo_ext_unc = init_git_repo(tmp_path / "zero_cfg_ext_unc")
    (repo_ext_unc / "eidos").symlink_to(ext_eidos)
    commit_all(repo_ext_unc, "external symlink zero-config")
    dr_ext_unc = detect_drift(repo_ext_unc, uncommitted=True)
    assert dr_ext_unc.is_clean is False
    assert dr_ext_unc.drift_detected is True
    assert any("symbolic link" in err.lower() for err in dr_ext_unc.eval_config_errors)
    assert not (ext_eidos / ".cache").exists()

    repo_parent_sym = init_git_repo(tmp_path / "zero_cfg_parent_sym")
    _write_eidos_with_domain(repo_parent_sym / "real_sub")
    (repo_parent_sym / "sub_sym").symlink_to("real_sub")
    commit_all(repo_parent_sym, "parent symlink zero-config")
    dr_parent_sym = detect_drift(repo_parent_sym, uncommitted=True, eidos_dir=Path("sub_sym/eidos"))
    assert dr_parent_sym.is_clean is False
    assert dr_parent_sym.drift_detected is True
    assert any("symbolic link" in err.lower() for err in dr_parent_sym.eval_config_errors)

    # 4. Positive controls: legitimate zero-config repos under symlinked $TMPDIR, $HOME, and cwd remain clean
    real_base = tmp_path / "real_host_base"
    sym_base = tmp_path / "sym_host_base"
    real_base.mkdir()
    sym_base.symlink_to(real_base)
    valid_repo = init_git_repo(real_base / "valid_repo")
    _write_eidos_with_domain(valid_repo)
    commit_all(valid_repo, "valid zero-config repo")

    with monkeypatch.context() as mp:
        mp.setenv("TMPDIR", str(sym_base))
        mp.setattr(tempfile, "tempdir", None)
        dr_tmp = detect_drift(sym_base / "valid_repo", uncommitted=True)
        assert dr_tmp.is_clean is True
        assert dr_tmp.drift_detected is False
        assert dr_tmp.eval_config_errors == []

    with monkeypatch.context() as mp:
        mp.setenv("HOME", str(sym_base))
        dr_home = detect_drift(sym_base / "valid_repo", uncommitted=True)
        assert dr_home.is_clean is True
        assert dr_home.drift_detected is False
        assert dr_home.eval_config_errors == []

    with monkeypatch.context() as mp:
        mp.chdir(sym_base / "valid_repo")
        dr_cwd = detect_drift(Path("."), uncommitted=True)
        assert dr_cwd.is_clean is True
        assert dr_cwd.drift_detected is False
        assert dr_cwd.eval_config_errors == []


# ===========================================================================
# Section 3: Onboarding Governance (AGENTS.md, CLAUDE.md, SKILL.md)
# ===========================================================================


def test_onboarding_governance_covers_generic_dotdir_skill_roots(tmp_path: Path) -> None:
    """classify_changed_files recognizes SKILL.md under generic top-level dot-directory skill roots while excluding .git/.venv/.cache and non-dot skills/."""
    expected_paths = [
        ".agents/skills/eidos/SKILL.md",
        ".claude/skills/eidos/SKILL.md",
        ".cursor/skills/eidos/SKILL.md",
        ".kilocode/skills/eidos/SKILL.md",
        ".windsurf/skills/eidos/SKILL.md",
        ".custom-client/skills/eidos/SKILL.md",
    ]
    non_onboarding_paths = [
        ".kilocode/README.md",
        ".git/skills/eidos/SKILL.md",
        ".venv/skills/eidos/SKILL.md",
        ".cache/skills/eidos/SKILL.md",
        "skills/eidos/SKILL.md",
        "docs/skills/eidos/SKILL.md",
    ]
    cls = classify_changed_files([*expected_paths, *non_onboarding_paths], repo_root=tmp_path)
    for skill_path in expected_paths:
        assert skill_path in cls.onboarding_files, f"Missing onboarding skill path: {skill_path}"
    for non_path in non_onboarding_paths:
        assert non_path not in cls.onboarding_files

    # Also verify _validate_onboarding_governance flags corrupted .kilocode/skills/eidos/SKILL.md
    kilo_text = "# Broken skill with no YAML frontmatter\n"
    write_text(tmp_path / ".kilocode" / "skills" / "eidos" / "SKILL.md", kilo_text)
    drift, report = _run_onboarding_check([".kilocode/skills/eidos/SKILL.md"], tmp_path, None, kilo_text)
    assert drift is True
    assert ".kilocode/skills/eidos/SKILL.md" in report.schema_errors


def test_clean_claude_plugin_uninstall_passes_onboarding_governance(tmp_path: Path) -> None:
    """Uninstalling Claude removes .claude/skills/eidos and must not falsely fail drift on CLAUDE.md."""
    old_claude = render_managed_block("claude-import", "@AGENTS.md\n")

    # 1a. Clean uninstall retaining user prose in CLAUDE.md (.claude/skills/eidos absent -> claude_active=False)
    eval_clean = tmp_path / "clean_keep"
    write_text(eval_clean / "CLAUDE.md", "# Team Notes\nCustom project notes.\n")
    drift_keep, rep_keep = _run_onboarding_check(
        ["CLAUDE.md"], eval_clean, old_claude, "# Team Notes\nCustom project notes.\n"
    )
    assert drift_keep is False
    assert rep_keep.schema_errors == {}

    # 1b. Clean uninstall deleting CLAUDE.md completely (.claude/skills/eidos absent)
    eval_del = tmp_path / "clean_del"
    eval_del.mkdir()
    drift_del, rep_del = _run_onboarding_check(["CLAUDE.md"], eval_del, old_claude, None)
    assert drift_del is False
    assert rep_del.schema_errors == {}

    # 1c. Regression guard: wiping CLAUDE.md while .claude/skills/eidos IS active MUST still fail drift
    eval_active = tmp_path / "still_active"
    (eval_active / ".claude" / "skills" / "eidos").mkdir(parents=True)
    write_text(eval_active / "CLAUDE.md", "# Wiped import\n")
    drift_active, rep_active = _run_onboarding_check(["CLAUDE.md"], eval_active, old_claude, "# Wiped import\n")
    assert drift_active is True
    assert "CLAUDE.md" in rep_active.schema_errors

    # 1d. Malformed markers in CLAUDE.md remain caught even after uninstall
    eval_bad = tmp_path / "malformed_after"
    bad_text = "<!-- eidos:begin claude-import -->\nunclosed\n"
    write_text(eval_bad / "CLAUDE.md", bad_text)
    drift_bad, rep_bad = _run_onboarding_check(["CLAUDE.md"], eval_bad, old_claude, bad_text)
    assert drift_bad is True
    assert "CLAUDE.md" in rep_bad.schema_errors

    # 2. End-to-end setup -> commit -> remove claude skill & import block -> detect_drift (uncommitted & commit-range)
    repo = init_git_repo(tmp_path / "claude_uninstall_e2e")
    eidos_dir = _write_eidos_with_domain(repo)
    write_text(repo / "CLAUDE.md", "# Custom Team Instructions\n")
    skill_md = "---\nname: eidos\ndescription: Eidos.\n---\n# Eidos\n"
    write_text(repo / ".agents" / "skills" / "eidos" / "SKILL.md", skill_md)
    write_text(repo / ".claude" / "skills" / "eidos" / "SKILL.md", skill_md)
    project_agents_md_block(repo, force=True)
    project_claude_import_block(repo, force=True)
    commit_all(repo, "install cursor and claude skills")

    shutil.rmtree(repo / ".claude")
    remove_managed_block(repo / "CLAUDE.md", "claude-import", root=repo)
    assert not (repo / ".claude" / "skills" / "eidos").exists()

    dr_uncommitted = detect_drift(repo, uncommitted=True, eidos_dir=eidos_dir)
    assert dr_uncommitted.drift_detected is False
    assert dr_uncommitted.is_clean is True
    assert "CLAUDE.md" not in dr_uncommitted.validation_report.schema_errors

    commit_all(repo, "uninstall claude plugin")
    dr_range = detect_drift(repo, base_ref="HEAD~1", head_ref="HEAD", uncommitted=False, eidos_dir=eidos_dir)
    assert dr_range.drift_detected is False
    assert dr_range.is_clean is True
    assert "CLAUDE.md" not in dr_range.validation_report.schema_errors


def test_onboarding_opt_out_ignores_fenced_code_and_accepts_whitespace(tmp_path: Path) -> None:
    """Fenced-code/inline opt-out strings do not bypass governance; whitespace-padded markers are honored."""
    repo = tmp_path / "optout_repo"
    write_text(
        repo / ".agents" / "skills" / "eidos" / "SKILL.md",
        "---\nname: eidos\ndescription: Core Eidos workflow.\n---\n# Eidos\n",
    )
    (repo / ".claude" / "skills" / "eidos").mkdir(parents=True)

    old_agents = render_managed_block("agents-md", "# Eidos Onboarding\n")
    old_claude = render_managed_block("claude-import", "@AGENTS.md\n")

    # 1. Fenced and CommonMark indented code block bypasses MUST FAIL for AGENTS.md
    for content in (
        "# Custom\n```html\n<!-- eidos:agents-md off -->\n```\n",
        "# Custom\n~~~markdown\n<!-- eidos:agents-md off -->\n~~~\n",
        "# Custom\nNever put <!-- eidos:agents-md off --> inline.\n",
        "\t<!--\teidos:agents-md\toff\t-->\r\n# Custom\r\n",
        "    <!-- eidos:agents-md off -->\n# Custom\n",
    ):
        write_text(repo / "AGENTS.md", content)
        drifted, rep = _run_onboarding_check(["AGENTS.md"], repo, old_agents, content)
        assert drifted is True, f"fenced/indented/inline bypass must not opt out AGENTS.md: {content!r}"
        assert "AGENTS.md" in rep.schema_errors

    # 2. Fenced and CommonMark indented code block bypasses MUST FAIL for CLAUDE.md
    for content in (
        "# Custom\n```html\n<!-- eidos:claude-import off -->\n```\n",
        "# Custom\n~~~\n<!-- eidos:agents-md off -->\n~~~\n",
        "# Custom\nExample: <!-- eidos:claude-import off -->\n",
        "\t<!--  eidos:agents-md   off  -->\t\r\n# Custom\r\n",
    ):
        write_text(repo / "CLAUDE.md", content)
        drifted, rep = _run_onboarding_check(["CLAUDE.md"], repo, old_claude, content)
        assert drifted is True, f"fenced/indented/inline bypass must not opt out CLAUDE.md: {content!r}"
        assert "CLAUDE.md" in rep.schema_errors

    # 3. Valid CommonMark (0-3 leading spaces) whitespace-padded, CRLF, and UTF-8 BOM opt-out markers pass for AGENTS.md
    for content in (
        "  <!--   eidos:agents-md   off   -->  \n# Custom\n",
        "   <!--\teidos:agents-md\toff\t-->\r\n# Custom\r\n",
        "\ufeff<!-- eidos:agents-md off -->\n# Custom with BOM\n",
    ):
        write_text(repo / "AGENTS.md", content)
        drifted, rep = _run_onboarding_check(["AGENTS.md"], repo, old_agents, content)
        assert drifted is False, f"valid opt-out marker rejected for AGENTS.md: {content!r}"
        assert rep.schema_errors == {}

    # 4. Valid CommonMark (0-3 leading spaces) whitespace-padded opt-out markers pass for CLAUDE.md
    for content in (
        "  <!--   eidos:claude-import   off   -->  \n# Custom\n",
        " <!--  eidos:agents-md   off  -->\t\r\n# Custom\r\n",
    ):
        write_text(repo / "CLAUDE.md", content)
        drifted, rep = _run_onboarding_check(["CLAUDE.md"], repo, old_claude, content)
        assert drifted is False, f"valid opt-out marker rejected for CLAUDE.md: {content!r}"
        assert rep.schema_errors == {}


def test_skill_md_frontmatter_rejects_yaml_null_and_non_string_fields(tmp_path: Path) -> None:
    """SKILL.md validation rejects YAML null, empty, whitespace-only, and non-string name/description."""
    repo = tmp_path / "skill_fm_repo"
    skill_path = repo / ".agents" / "skills" / "eidos" / "SKILL.md"
    valid_skill = "---\nname: eidos\ndescription: Core Eidos workflow.\n---\n# Eidos\n"
    write_text(skill_path, valid_skill)

    invalid_skills = [
        "---\nname:\ndescription: Valid description.\n---\n# Empty name\n",
        "---\nname: null\ndescription: Valid description.\n---\n# Null name\n",
        "---\nname: ~\ndescription: Valid description.\n---\n# Tilde null name\n",
        "---\nname: eidos\ndescription:\n---\n# Empty description\n",
        "---\nname: eidos\ndescription: null\n---\n# Null description\n",
        "---\nname: eidos\ndescription: ~\n---\n# Tilde null description\n",
        "---\nname:\ndescription:\n---\n# Both null\n",
        '---\nname: "   "\ndescription: Valid description.\n---\n# Blank name\n',
        "---\nname: []\ndescription: Valid description.\n---\n# List name\n",
        "---\nname: eidos\ndescription: {}\n---\n# Dict description\n",
        "---\nname: 123\ndescription: Valid description.\n---\n# Int name\n",
        "---\nname: eidos\ndescription: true\n---\n# Bool description\n",
    ]
    for bad_skill in invalid_skills:
        write_text(skill_path, bad_skill)
        drifted, rep = _run_onboarding_check([".agents/skills/eidos/SKILL.md"], repo, valid_skill, bad_skill)
        assert drifted is True, f"invalid SKILL.md frontmatter was accepted: {bad_skill!r}"
        assert ".agents/skills/eidos/SKILL.md" in rep.schema_errors

    # Valid string frontmatter continues to pass
    write_text(skill_path, valid_skill)
    drifted_ok, rep_ok = _run_onboarding_check([".agents/skills/eidos/SKILL.md"], repo, valid_skill, valid_skill)
    assert drifted_ok is False
    assert rep_ok.schema_errors == {}


def test_uninstall_last_plugin_passes_agents_md_drift(tmp_path: Path) -> None:
    """Cleanly uninstalling the last Eidos plugin does not falsely fail drift on AGENTS.md."""
    old_agents = render_managed_block("agents-md", "# Eidos Managed Onboarding\n")

    # 1a. Unit: deleted AGENTS.md after all plugins uninstalled (repo_has_onboarding=False) -> clean
    eval_del = tmp_path / "eval_del"
    eval_del.mkdir()
    drifted_del, rep_del = _run_onboarding_check(["AGENTS.md"], eval_del, old_agents, None)
    assert drifted_del is False
    assert rep_del.schema_errors == {}

    # 1b. Unit: AGENTS.md with managed block cleanly stripped preserving user prose -> clean
    eval_prose = tmp_path / "eval_prose"
    write_text(eval_prose / "AGENTS.md", "# Team Guidelines\nCustom rules.\n")
    drifted_prose, rep_prose = _run_onboarding_check(
        ["AGENTS.md"], eval_prose, old_agents, "# Team Guidelines\nCustom rules.\n"
    )
    assert drifted_prose is False
    assert rep_prose.schema_errors == {}

    # 1c. Unit: malformed markers STILL flagged even when repo_has_onboarding=False
    eval_bad = tmp_path / "eval_bad"
    bad_agents = "<!-- eidos:begin agents-md -->\nunclosed marker\n"
    write_text(eval_bad / "AGENTS.md", bad_agents)
    drifted_bad, rep_bad = _run_onboarding_check(["AGENTS.md"], eval_bad, old_agents, bad_agents)
    assert drifted_bad is True
    assert "AGENTS.md" in rep_bad.schema_errors

    # 1d. Unit: active onboarding + stripped AGENTS.md without opt-out STILL fails
    eval_active = tmp_path / "eval_active"
    write_text(
        eval_active / ".agents" / "skills" / "eidos" / "SKILL.md",
        "---\nname: eidos\ndescription: Core Eidos workflow.\n---\n# Eidos\n",
    )
    write_text(eval_active / "AGENTS.md", "# Wiped\n")
    drifted_active, rep_active = _run_onboarding_check(["AGENTS.md"], eval_active, old_agents, "# Wiped\n")
    assert drifted_active is True
    assert "AGENTS.md" in rep_active.schema_errors

    # 2. End-to-end: project agents-md -> commit -> remove managed block -> detect_drift (deleted & prose-preserved)
    for preserve_prose in (False, True):
        repo = init_git_repo(tmp_path / f"e2e_uninstall_{'prose' if preserve_prose else 'delete'}")
        eidos_dir = _write_eidos_with_domain(repo)
        if preserve_prose:
            write_text(repo / "AGENTS.md", "# Existing Team Rules\nKeep tests green.\n")
        project_agents_md_block(repo, force=True)
        commit_all(repo, "init agents-md")

        remove_managed_block(repo / "AGENTS.md", "agents-md", root=repo)
        if preserve_prose:
            assert (repo / "AGENTS.md").is_file()
            assert "eidos:begin agents-md" not in (repo / "AGENTS.md").read_text(encoding="utf-8")
        else:
            assert not (repo / "AGENTS.md").exists()

        dr_uncommitted = detect_drift(repo, uncommitted=True, eidos_dir=eidos_dir)
        assert dr_uncommitted.drift_detected is False
        assert dr_uncommitted.is_clean is True
        assert "AGENTS.md" not in dr_uncommitted.validation_report.schema_errors

        commit_all(repo, "uninstall last plugin")
        dr_range = detect_drift(repo, base_ref="HEAD~1", head_ref="HEAD", uncommitted=False, eidos_dir=eidos_dir)
        assert dr_range.drift_detected is False
        assert dr_range.is_clean is True
        assert "AGENTS.md" not in dr_range.validation_report.schema_errors

    # 3. Stripping AGENTS.md while .agents/skills/eidos/SKILL.md remains installed MUST still fail drift
    repo_multi = init_git_repo(tmp_path / "e2e_multi_plugin")
    eidos_multi = _write_eidos_with_domain(repo_multi)
    write_text(
        repo_multi / ".agents" / "skills" / "eidos" / "SKILL.md",
        "---\nname: eidos\ndescription: Eidos.\n---\n# Eidos\n",
    )
    project_agents_md_block(repo_multi, force=True)
    commit_all(repo_multi, "install skill and agents-md")
    write_text(repo_multi / "AGENTS.md", "# Stripped while skill still installed\n")
    dr_strip = detect_drift(repo_multi, uncommitted=True, eidos_dir=eidos_multi)
    assert dr_strip.drift_detected is True
    assert "AGENTS.md" in dr_strip.validation_report.schema_errors


def test_malformed_agents_md_markers_fail_after_last_plugin_uninstall(tmp_path: Path) -> None:
    """Truncated/unclosed agents-md markers fail drift even when repo_has_onboarding is False."""
    old_agents = render_managed_block("agents-md", "# Eidos Managed Onboarding\n")

    # 1. Unit checks with repo_has_onboarding=False
    for idx, bad_text in enumerate(
        (
            "<!-- eidos:begin agents-md sha256:1234567890ab\n# Truncated begin\n",
            "<!-- eidos:end agents-md\n",
            "<!--  eidos:begin\tagents-md sha256:1234567890ab\n",
            "Prose before <!-- eidos:begin agents-md -->\n",
        )
    ):
        eval_dir = tmp_path / f"unclosed_{idx}"
        write_text(eval_dir / "AGENTS.md", bad_text)
        drifted, rep = _run_onboarding_check(["AGENTS.md"], eval_dir, old_agents, bad_text)
        assert drifted is True, f"Expected malformed drift for case {idx}: {bad_text!r}"
        assert "AGENTS.md" in rep.schema_errors
        assert any("malformed" in m.lower() for m in rep.schema_errors["AGENTS.md"])

    # 2. Positive controls: fenced code example & unrelated custom block name MUST NOT trigger false positive
    for idx, ok_text in enumerate(
        (
            "# Docs\n\n```markdown\n<!-- eidos:begin agents-md sha256:1234567890ab\n```\n",
            "# Custom Block\n<!-- eidos:begin agents-md-custom -->\nhello\n<!-- eidos:end agents-md-custom -->\n",
        )
    ):
        eval_ok = tmp_path / f"ok_marker_{idx}"
        write_text(eval_ok / "AGENTS.md", ok_text)
        drifted_ok, rep_ok = _run_onboarding_check(["AGENTS.md"], eval_ok, old_agents, ok_text)
        assert drifted_ok is False
        assert rep_ok.schema_errors == {}

    # 3. End-to-end: remove onboarding block then corrupt AGENTS.md with unclosed begin marker -> fails both modes
    repo = init_git_repo(tmp_path / "e2e_unclosed_agents")
    eidos_dir = _write_eidos_with_domain(repo)
    project_agents_md_block(repo, force=True)
    commit_all(repo, "init agents-md")

    remove_managed_block(repo / "AGENTS.md", "agents-md", root=repo)
    write_text(repo / "AGENTS.md", "<!-- eidos:begin agents-md sha256:1234567890ab\n")

    dr_unc = detect_drift(repo, uncommitted=True, eidos_dir=eidos_dir)
    assert dr_unc.drift_detected is True
    assert dr_unc.is_clean is False
    assert "AGENTS.md" in dr_unc.validation_report.schema_errors

    commit_all(repo, "corrupted agents marker after uninstall")
    dr_rng = detect_drift(repo, base_ref="HEAD~1", head_ref="HEAD", uncommitted=False, eidos_dir=eidos_dir)
    assert dr_rng.drift_detected is True
    assert dr_rng.is_clean is False
    assert "AGENTS.md" in dr_rng.validation_report.schema_errors


# ===========================================================================
# Section 4: Structural Symbol Diff, Wildcard Re-Exports, Consumers & Design
# ===========================================================================


def test_deleted_code_file_enforces_stale_removed_symbol(git_repo: Path) -> None:
    """Deleting a governed code file must populate removed_symbol_names and flag stale_removed_symbol."""
    old_legacy = "def legacy_charge(amount: int) -> int:\n    return amount\n"
    smap_unit = _SymbolMapCache({"src/billing/legacy.py": (old_legacy, None)})
    addition = _structural_addition_for("src/billing/legacy.py", smap_unit)
    assert addition is not None
    assert addition.removed_symbol_names == ["legacy_charge"]
    assert addition.symbol_names == []
    assert addition.boundary_symbol_names == []
    assert addition.is_new_file is False

    # End-to-end detect_drift test
    eidos_dir = _write_eidos_with_domain(git_repo)
    legacy_py = write_text(git_repo / "src" / "billing" / "legacy.py", old_legacy)
    core_py = write_text(
        git_repo / "src" / "billing" / "core.py",
        "def active_charge(amount: int) -> int:\n    return amount\n",
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "cnt-billing.md",
        _container_md(
            "CNT-BILLING",
            "Billing Container",
            "src/billing",
            container_type="service",
            runtime="Python 3.12",
            domain="DOM-CORE",
        ),
    )
    cmp_spec = write_text(
        eidos_dir / "architecture" / "components" / "billing.md",
        _component_md(
            "CMP-BILLING",
            "Billing Component",
            "CNT-BILLING",
            "src/billing",
            body="## Public Surface\n* `active_charge(amount: int) -> int`\n* `legacy_charge(amount: int) -> int`\n",
        ),
    )
    commit_all(git_repo, "baseline")

    # 1. Delete legacy.py and make an unrelated substantive edit to billing.md while leaving `legacy_charge()`
    legacy_py.unlink()
    write_text(cmp_spec, cmp_spec.read_text(encoding="utf-8") + "\nUpdated billing architecture notes.\n")
    dr_stale = detect_drift(git_repo, uncommitted=True, eidos_dir=eidos_dir)
    assert dr_stale.drift_detected is True
    assert dr_stale.is_clean is False
    assert any(
        rec.get("file") == "src/billing/legacy.py" and rec.get("rule") == "stale_removed_symbol"
        for rec in dr_stale.trivially_covered_files
    )

    # 2. Removing the stale symbol reference from billing.md makes drift clean
    write_text(
        cmp_spec,
        _component_md(
            "CMP-BILLING",
            "Billing Component",
            "CNT-BILLING",
            "src/billing",
            body="Updated billing architecture notes.\n\n## Public Surface\n* `active_charge(amount: int) -> int`\n",
        ),
    )
    dr_clean = detect_drift(git_repo, uncommitted=True, eidos_dir=eidos_dir)
    assert dr_clean.drift_detected is False
    assert dr_clean.is_clean is True

    # 3. Relocating legacy_charge into sibling src/billing/core.py (same CMP-BILLING) does NOT false-positive
    write_text(core_py, "def active_charge(amount: int) -> int:\n    return amount\n\n" + old_legacy)
    write_text(
        cmp_spec,
        _component_md(
            "CMP-BILLING",
            "Billing Component",
            "CNT-BILLING",
            "src/billing",
            body=(
                "Relocated legacy_charge into core.py.\n\n"
                "## Public Surface\n"
                "* `active_charge(amount: int) -> int`\n"
                "* `legacy_charge(amount: int) -> int`\n"
            ),
        ),
    )
    dr_reloc = detect_drift(git_repo, uncommitted=True, eidos_dir=eidos_dir)
    assert dr_reloc.drift_detected is False
    assert dr_reloc.is_clean is True


def test_stale_removed_symbols_ignores_bare_filenames_keeps_dotted_symbols(tmp_path: Path) -> None:
    """Bare filenames (charge_card.py, PaymentClient.ts, etc.) must not false-positive while dotted symbols still match."""

    def _check(body: str, removed: list[str]) -> bool:
        spec_text = "---\ntype: tech/component\nid: CMP-X\ntitle: X\n---\n# X\n\n" + body + "\n"
        insp = _SpecDiffInspector(
            tmp_path,
            base_ref=None,
            head_ref="HEAD",
            uncommitted=True,
            versions_fn=lambda _p: (None, spec_text),
        )
        return insp.has_stale_removed_symbols("eidos/x.md", removed)

    # Negative cases: bare filenames across code/doc/config extensions
    filename_cases = [
        ("Handles payments in `charge_card.py` via `process_charge()`.", ["charge_card"]),
        ("Handles payments in charge_card.py via process_charge().", ["charge_card"]),
        ("See `charge_card.py:42` and `charge_card.test.ts`.", ["charge_card"]),
        (
            "Files: `PaymentClient.ts`, `PaymentClient.tsx`, `PaymentClient.js`, `PaymentClient.jsx`, "
            "`PaymentClient.mjs`, `PaymentClient.cjs`, `PaymentClient.d.ts`.",
            ["PaymentClient"],
        ),
        (
            "Files: `UserService.java`, `UserService.cs`, `UserService.php`, `UserService.kt`, `UserService.swift`.",
            ["UserService"],
        ),
        (
            "Files: `order_svc.rs`, `order_svc.go`, `order_svc.rb`, `order_svc.cpp`, "
            "`order_svc.hpp`, `order_svc.c`, `order_svc.h`.",
            ["order_svc"],
        ),
        (
            "Artifacts: `billing_spec.md`, `billing_spec.json`, `billing_spec.yaml`, "
            "`billing_spec.yml`, `billing_spec.toml`, `billing_spec.sql`, `billing_spec.css`, `billing_spec.html`, "
            "`billing_spec.vue`, `billing_spec.svelte`, `billing_spec.proto`, `billing_spec.graphql`.",
            ["billing_spec"],
        ),
    ]
    for body, removed in filename_cases:
        assert _check(body, removed) is False, f"Unexpected false positive for {removed} in {body!r}"

    # Positive cases: genuine symbol references (dotted, calls, standalone, mixed with filename)
    positive_cases = [
        ("Calls `PaymentClient.charge` for billing.", ["PaymentClient"]),
        ("Invokes `PaymentClient.run` directly.", ["PaymentClient"]),
        ("Calls `Response.json()` to parse payload.", ["Response"]),
        ("Uses `Obj.charge_card` internally.", ["Obj.charge_card"]),
        ("Handles payments in `charge_card.py` via `charge_card()`.", ["charge_card"]),
        ("Removed charge_card.", ["charge_card"]),
        ("Rust method `OrderService::create` removed.", ["OrderService.create"]),
    ]
    for body, removed in positive_cases:
        assert _check(body, removed) is True, f"Missed genuine stale symbol {removed} in {body!r}"


def test_dunder_method_change_skips_unrelated_super_init_callers(git_repo: Path) -> None:
    """Modifying PaymentClient.__init__ must not flag unrelated super().__init__() callers as untouched consumers."""
    eidos_dir = _write_eidos_with_domain(git_repo)
    client_py = write_text(
        git_repo / "src" / "billing" / "client.py",
        "class PaymentClient:\n"
        "    def __init__(self, api_key: str) -> None:\n"
        "        self.api_key = api_key\n\n"
        "def format_currency(amount: int) -> str:\n"
        '    return f"${amount}"\n',
    )
    # Imports ONLY format_currency, calls super().__init__(), and mentions PaymentClient only in a comment
    write_text(
        git_repo / "src" / "api" / "report.py",
        "from src.billing.client import format_currency\n\n"
        "# Note: PaymentClient also delegates formatting here.\n"
        "class BaseReport:\n"
        "    def __init__(self) -> None:\n"
        "        self.ready = True\n\n"
        "class Report(BaseReport):\n"
        "    def __init__(self) -> None:\n"
        "        super().__init__()\n"
        "        self.label = format_currency(10)\n",
    )
    # Genuine consumer that instantiates PaymentClient
    write_text(
        git_repo / "src" / "api" / "checkout.py",
        "from src.billing.client import PaymentClient\n\n"
        "def create_client() -> PaymentClient:\n"
        '    return PaymentClient("secret")\n',
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "cnt-billing.md",
        _container_md(
            "CNT-BILLING",
            "Billing",
            "src/billing",
            container_type="library",
            runtime="Python 3.12",
            domain="DOM-CORE",
        ),
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "cnt-api.md",
        _container_md(
            "CNT-API",
            "API",
            "src/api",
            container_type="service",
            runtime="Python 3.12",
            domain="DOM-CORE",
        ),
    )
    commit_all(git_repo, "baseline")

    # Modify PaymentClient.__init__ signature
    write_text(
        client_py,
        "class PaymentClient:\n"
        "    def __init__(self, api_key: str, timeout: int = 30) -> None:\n"
        "        self.api_key = api_key\n"
        "        self.timeout = timeout\n\n"
        "def format_currency(amount: int) -> str:\n"
        '    return f"${amount}"\n',
    )

    dr = detect_drift(git_repo, uncommitted=True, eidos_dir=eidos_dir)
    consumers_by_file = {c["file"]: c for c in dr.untouched_consumers}
    assert "src/api/report.py" not in consumers_by_file
    assert "src/api/checkout.py" in consumers_by_file
    assert "PaymentClient.__init__" in consumers_by_file["src/api/checkout.py"]["symbols"]


def test_strip_overload_suffix_and_clean_symbol_name_preserve_templates_and_cpp_operators() -> None:
    """_strip_overload_suffix and _clean_symbol_name preserve template qualifiers and C++ operators."""
    # 1. Template-qualified parents and nested :: / . qualifiers
    assert _strip_overload_suffix("Box<int>.set") == "Box<int>.set"
    assert _strip_overload_suffix("Box<int>.get") == "Box<int>.get"
    assert _strip_overload_suffix("Box<int>.set(int x)") == "Box<int>.set"
    assert _strip_overload_suffix("Box<int, std::vector<double>>.set<U>(U val)") == "Box<int, std::vector<double>>.set"
    assert _strip_overload_suffix("Box<(x: number) => void>.invoke(x: number)") == "Box<(x: number) => void>.invoke"
    assert _strip_overload_suffix("Box[int].Set(x int)") == "Box[int].Set"
    assert _strip_overload_suffix("Outer<T>::Inner") == "Outer<T>::Inner"
    assert _strip_overload_suffix("Outer<T>::Inner::run<U>(std::string s)") == "Outer<T>::Inner::run"
    assert (
        _strip_overload_suffix("Outer<std::map<std::string, int>>::Inner<Foo.Bar>::run<T>(A.B x)")
        == "Outer<std::map<std::string, int>>::Inner<Foo.Bar>::run"
    )
    # Leaf generic/overload suffixes and parens containing dots/:: still strip cleanly
    assert _strip_overload_suffix("std::vector<int>") == "std::vector"
    assert _strip_overload_suffix("decode<T>(raw: Uint8Array)") == "decode"
    assert _strip_overload_suffix("foo<T>(a: std::string)") == "foo"
    assert _strip_overload_suffix("parse(System.IO.Stream s)") == "parse"
    assert _strip_overload_suffix("Codec.foo:ns::bar") == "Codec.foo"
    assert _strip_overload_suffix("foo[int]") == "foo"
    assert _strip_overload_suffix("foo:bar") == "foo"

    # 2. C++ operator names preserved (bare, overloaded, and qualified)
    op_cases = [
        ("operator<", "operator<"),
        ("operator<(const Box&)", "operator<"),
        ("operator<#2", "operator<"),
        ("operator<:1", "operator<"),
        ("operator<=", "operator<="),
        ("operator<=(const Box&)", "operator<="),
        ("operator<<", "operator<<"),
        ("operator<<(std::ostream&, const Box&)", "operator<<"),
        ("operator<<=", "operator<<="),
        ("operator<<=(int)", "operator<<="),
        ("operator<=>", "operator<=>"),
        ("operator<=>(const Box&)", "operator<=>"),
        ("operator()", "operator()"),
        ("operator()(int, double)", "operator()"),
        ("operator()()", "operator()"),
        ("operator()#2", "operator()"),
        ("operator[]", "operator[]"),
        ("operator[](size_t)", "operator[]"),
        ("operator==", "operator=="),
        ("operator==(const T&)", "operator=="),
        ("operator!=", "operator!="),
        ("operator!=(const T&)", "operator!="),
        ("operator>", "operator>"),
        ("operator>(const T&)", "operator>"),
        ("operator>=", "operator>="),
        ("operator>=(const T&)", "operator>="),
        ("operator>>", "operator>>"),
        ("operator>>(std::istream&)", "operator>>"),
        ("operator>>=", "operator>>="),
        ("operator>>=(int)", "operator>>="),
        ("operator+", "operator+"),
        ("operator+(const Vec&)", "operator+"),
        ("operator->", "operator->"),
        ("operator->()", "operator->"),
        ("operator->*(int)", "operator->*"),
        ("operator new(size_t)", "operator new"),
        ("operator new[](size_t)", "operator new[]"),
        ("operator delete(void*)", "operator delete"),
        ("operator delete[](void*)", "operator delete[]"),
        ("operator co_await()", "operator co_await"),
        ('operator""_km(unsigned long long)', 'operator""_km'),
        ("Box<int>.operator<(const Box<int>&)", "Box<int>.operator<"),
        ("ns::Box<int>::operator<<(std::ostream&, const ns::Box<int>&)", "ns::Box<int>::operator<<"),
        ("ns::Box<int>.operator()(const Foo.Bar& x)#2", "ns::Box<int>.operator()"),
    ]
    for raw, expected in op_cases:
        assert _strip_overload_suffix(raw) == expected, f"failed for {raw!r}"

    # 3. Non-operator identifiers starting with "operator" still strip normally
    assert _strip_overload_suffix("operator_less(int a, int b)") == "operator_less"
    assert _strip_overload_suffix("operators<T>(x: T)") == "operators"
    assert _strip_overload_suffix("operator<T>(x: T)") == "operator"
    assert _strip_overload_suffix("operator(int x)") == "operator"
    assert _strip_overload_suffix("operator[int]") == "operator"
    assert _strip_overload_suffix("operator new_item(int x)") == "operator new_item"

    # 4. _clean_symbol_name cleans leaf separately from parent across None, PublicSymbolDiff, and custom mocks
    pdiff = PublicSymbolDiff()
    custom_diff = SimpleNamespace(qualified_name=lambda k: f"{k[1]}.{k[2]}" if k[1] else k[2])
    for diff_obj in (None, pdiff, custom_diff):
        assert _clean_symbol_name(diff_obj, ("method", "Box<int>", "set")) == "Box<int>.set"
        assert _clean_symbol_name(diff_obj, ("method", "Box<int>", "get")) == "Box<int>.get"
        assert _clean_symbol_name(diff_obj, ("method", "Box<int>", "set(int x)")) == "Box<int>.set"
        assert (
            _clean_symbol_name(diff_obj, ("method", "Box<int>", "operator<(const Box<int>&)")) == "Box<int>.operator<"
        )
        assert _clean_symbol_name(diff_obj, ("method", "Box<int>", "operator()(int)")) == "Box<int>.operator()"
        assert _clean_symbol_name(diff_obj, ("method", "Box<int>", "operator[](size_t)")) == "Box<int>.operator[]"
        assert _clean_symbol_name(diff_obj, ("method", "Outer<T>::Inner", "run<U>(int)")) == "Outer<T>::Inner.run"
        assert _clean_symbol_name(diff_obj, ("class", "", "std::vector<int>")) == "std::vector"
        assert _clean_symbol_name(diff_obj, ("function", "", "decode<T>(raw: Uint8Array)")) == "decode"


def test_structural_addition_preserves_template_parent_methods_and_cpp_operators() -> None:
    """Removing a template-parent method or C++ operator is not suppressed by sibling collisions."""
    # 1. Real C++ explicit template specialization parsed by AstGrepIndexer via _SymbolMapCache
    cpp_old = "template<>\nstruct Box<int> {\n    void set(int v);\n    int get() const;\n};\n"
    cpp_removed_set = "template<>\nstruct Box<int> {\n    int get() const;\n};\n"
    cpp_added_reset = (
        "template<>\nstruct Box<int> {\n    void set(int v);\n    int get() const;\n    void reset();\n};\n"
    )

    smap_rem = _SymbolMapCache({"src/box.hpp": (cpp_old, cpp_removed_set)})
    diff_rem = smap_rem.diff("src/box.hpp")
    assert _has_effective_structural_diff("src/box.hpp", smap_rem, diff_rem) is True
    add_rem = _structural_addition_for("src/box.hpp", smap_rem, symbol_diff=diff_rem)
    assert add_rem is not None
    assert add_rem.removed_symbol_names == ["Box<int>.set"]
    assert any("Box<int>.set" in r for r in add_rem.reasons)

    smap_add = _SymbolMapCache({"src/box.hpp": (cpp_old, cpp_added_reset)})
    diff_add = smap_add.diff("src/box.hpp")
    add_new = _structural_addition_for("src/box.hpp", smap_add, symbol_diff=diff_add)
    assert add_new is not None
    assert add_new.symbol_names == ["Box<int>.reset"]
    assert any("Box<int>.reset" in r for r in add_new.reasons)

    # 2. Removing Vec.operator< while Vec.operator<<, operator(), operator[] remain must NOT collapse to Vec.operator
    old_ops = {
        ("method", "Vec", "operator<(const Vec&)"): "bool Vec::operator<(const Vec&)",
        ("method", "Vec", "operator<<(std::ostream&)"): "std::ostream& Vec::operator<<(std::ostream&)",
        ("method", "Vec", "operator()(int)"): "int Vec::operator()(int)",
        ("method", "Vec", "operator[](size_t)"): "int Vec::operator[](size_t)",
    }
    new_ops = {
        ("method", "Vec", "operator<<(std::ostream&)"): "std::ostream& Vec::operator<<(std::ostream&)",
        ("method", "Vec", "operator()(int)"): "int Vec::operator()(int)",
        ("method", "Vec", "operator[](size_t)"): "int Vec::operator[](size_t)",
    }
    op_smap = _StubSymbolMapCache("src/vec.hpp", old_ops, new_ops)
    op_diff = PublicSymbolDiff(
        removed=[("method", "Vec", "operator<(const Vec&)")],
        boundary_removed=[("method", "Vec", "operator<(const Vec&)")],
    )
    assert _has_effective_structural_diff("src/vec.hpp", op_smap, op_diff) is True
    op_add = _structural_addition_for("src/vec.hpp", op_smap, symbol_diff=op_diff)
    assert op_add is not None
    assert op_add.removed_symbol_names == ["Vec.operator<"]
    assert op_add.reasons == ["removed method 'Vec.operator<'"]

    # 3. Removing ONE overload of operator() while another overload remains does NOT false-report removal
    old_call_ov = {
        ("method", "Fn", "operator()(int)"): "int Fn::operator()(int)",
        ("method", "Fn", "operator()(double)"): "double Fn::operator()(double)",
    }
    new_call_ov = {
        ("method", "Fn", "operator()(int)"): "int Fn::operator()(int)",
    }
    ov_smap = _StubSymbolMapCache("src/fn.hpp", old_call_ov, new_call_ov)
    ov_diff = PublicSymbolDiff(
        removed=[("method", "Fn", "operator()(double)")],
        boundary_removed=[("method", "Fn", "operator()(double)")],
    )
    assert _structural_addition_for("src/fn.hpp", ov_smap, symbol_diff=ov_diff) is None

    # 4. Removing ALL overloads of operator() reports clean Fn.operator()
    ov_all_smap = _StubSymbolMapCache("src/fn.hpp", old_call_ov, {})
    ov_all_diff = PublicSymbolDiff(
        removed=[("method", "Fn", "operator()(int)"), ("method", "Fn", "operator()(double)")],
        boundary_removed=[("method", "Fn", "operator()(int)"), ("method", "Fn", "operator()(double)")],
    )
    ov_all_add = _structural_addition_for("src/fn.hpp", ov_all_smap, symbol_diff=ov_all_diff)
    assert ov_all_add is not None
    assert ov_all_add.removed_symbol_names == ["Fn.operator()"]


def test_wildcard_reexport_refactor_is_body_only_and_guards_real_changes(git_repo: Path) -> None:
    """Behavior-preserving export { foo } <-> export * refactors must be body_only; net additions/removals remain structural."""
    write_minimal_eidos(git_repo, system_id="SYS-TEST", title="Test System", include_arch=False)
    write_text(
        git_repo / "eidos" / "architecture" / "containers" / "cnt-ts.md",
        _container_md("CNT-TS", "TS Lib", ["src/**"]),
    )
    write_text(git_repo / "src" / "helpers.ts", "export function foo(): number {\n  return 1;\n}\n")
    write_text(git_repo / "src" / "index.ts", "export { foo } from './helpers';\n")
    c0 = commit_all(git_repo, "init named re-export")

    # 1. Named -> Wildcard (uncommitted & commit-range) when helpers.ts exports ONLY foo
    write_text(git_repo / "src" / "index.ts", "export * from './helpers';\n")
    res_to_wc_unc = detect_drift(git_repo, uncommitted=True)
    assert res_to_wc_unc.validation_errors == []
    assert res_to_wc_unc.structural_code_files == []
    assert res_to_wc_unc.body_only_code_files == ["src/index.ts"]
    assert res_to_wc_unc.drift_detected is False
    assert res_to_wc_unc.is_clean is True

    c1 = commit_all(git_repo, "refactor to wildcard")
    res_to_wc_rng = detect_drift(git_repo, base_ref=c0, head_ref=c1)
    assert res_to_wc_rng.structural_code_files == []
    assert res_to_wc_rng.body_only_code_files == ["src/index.ts"]
    assert res_to_wc_rng.is_clean is True

    # 2. Reverse: Wildcard -> Named (uncommitted & commit-range) when helpers.ts exports ONLY foo
    write_text(git_repo / "src" / "index.ts", "export { foo } from './helpers';\n")
    res_to_named_unc = detect_drift(git_repo, uncommitted=True)
    assert res_to_named_unc.structural_code_files == []
    assert res_to_named_unc.body_only_code_files == ["src/index.ts"]
    assert res_to_named_unc.is_clean is True

    c2 = commit_all(git_repo, "refactor back to named")
    res_to_named_rng = detect_drift(git_repo, base_ref=c1, head_ref=c2)
    assert res_to_named_rng.structural_code_files == []
    assert res_to_named_rng.body_only_code_files == ["src/index.ts"]
    assert res_to_named_rng.is_clean is True

    # 3. Non-behavior-preserving guard: helpers.ts also exports bar -> switching exposes/hides bar (MUST be structural)
    write_text(
        git_repo / "src" / "helpers.ts",
        "export function foo(): number {\n  return 1;\n}\nexport function bar(): number {\n  return 2;\n}\n",
    )
    commit_all(git_repo, "add bar to helpers")

    write_text(git_repo / "src" / "index.ts", "export * from './helpers';\n")
    res_adds_bar = detect_drift(git_repo, uncommitted=True)
    assert res_adds_bar.structural_code_files == ["src/index.ts"]
    assert res_adds_bar.drift_detected is True

    commit_all(git_repo, "now export *")
    write_text(git_repo / "src" / "index.ts", "export { foo } from './helpers';\n")
    res_drops_bar = detect_drift(git_repo, uncommitted=True)
    assert res_drops_bar.structural_code_files == ["src/index.ts"]
    assert res_drops_bar.drift_detected is True

    # 4. Unresolvable wildcard target guard -> MUST remain structural
    smap_unres = _SymbolMapCache(
        {"src/index.ts": ("export { foo } from './helpers';\n", "export * from './missing';\n")},
        repo_root=git_repo,
    )
    assert _has_effective_structural_diff("src/index.ts", smap_unres, smap_unres.diff("src/index.ts")) is True


def test_resolve_bound_design_ids_expands_two_hop_via_rel_type(git_repo: Path) -> None:
    """2-hop CMP -> CAP -> DS and CMP -> CNT -> CLT design bindings must resolve via via_rel_type."""
    eidos_dir = _write_eidos_with_domain(git_repo)
    write_text(git_repo / "src" / "ui" / "theme.css", ":root { --brand-primary: #112233; }\n")
    write_text(git_repo / "src" / "web" / "panel.css", ":root { --panel-gap: 8px; }\n")

    write_text(
        eidos_dir / "design" / "systems" / "core" / "system.md",
        "---\n"
        "type: design/system\n"
        "id: DS-CORE\n"
        "title: Core Design System\n"
        "status: active\n"
        "version: 1.0.0\n"
        "tokens:\n"
        "  manifest: tokens.json\n"
        "---\n"
        "# Core Design System\n",
    )
    write_text(
        eidos_dir / "design" / "systems" / "core" / "tokens.json",
        '{"brand": {"primary": {"$value": "#112233", "$type": "color"}}}\n',
    )
    write_text(
        eidos_dir / "design" / "clients" / "web" / "client.md",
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
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "cnt-app.md",
        _container_md(
            "CNT-APP",
            "App Container",
            "src/ui",
            container_type="service",
            runtime="TypeScript",
            domain="DOM-CORE",
        ),
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "cnt-web.md",
        _container_md(
            "CNT-WEB",
            "Web Container",
            "src/web",
            container_type="web_app",
            runtime="TypeScript",
            domain="DOM-CORE",
        ),
    )
    write_text(
        eidos_dir / "architecture" / "components" / "cmp-ui.md",
        _component_md("CMP-UI", "UI Theme Component", "CNT-APP", "src/ui/theme.css"),
    )
    write_text(
        eidos_dir / "architecture" / "components" / "cmp-web.md",
        _component_md("CMP-WEB", "Web Panel Component", "CNT-WEB", "src/web/panel.css"),
    )
    write_text(
        eidos_dir / "domains" / "core" / "capabilities" / "cap-theme.md",
        "---\n"
        "type: product/capability\n"
        "id: CAP-THEME\n"
        "title: Theme Capability\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "version: 1.0.0\n"
        "business:\n"
        "  jtbd: Apply brand design tokens.\n"
        "technical:\n"
        "  containers:\n"
        "    - CMP-UI\n"
        "    - DS-CORE\n"
        "---\n"
        "# Theme Capability\n",
    )
    commit_all(git_repo, "baseline")

    idx = ArchitecturalIndex(repo_root=git_repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        # 2-hop via CMP-UI -> CAP-THEME (implements) -> DS-CORE
        bound_ui = _resolve_bound_design_ids(idx, "src/ui/theme.css", {"CMP-UI"})
        assert "DS-CORE" in bound_ui
        # 2-hop via CMP-WEB -> CNT-WEB (part_of) -> CLT-WEB
        bound_web = _resolve_bound_design_ids(idx, "src/web/panel.css", {"CMP-WEB"})
        assert "CLT-WEB" in bound_web
    finally:
        idx.close()

    # End-to-end: mutating a CSS token in src/ui/theme.css without updating DS-CORE triggers design drift
    write_text(git_repo / "src" / "ui" / "theme.css", ":root { --brand-primary: #ff00aa; }\n")
    dr = detect_drift(git_repo, uncommitted=True, eidos_dir=eidos_dir)
    assert dr.drift_detected is True
    assert "src/ui/theme.css" in dr.uncovered_design_files


def test_collect_design_subgraph_resolves_markdown_path_refs_and_isolates_clients() -> None:
    """Relative and repo-relative .md paths in design_system and extends resolve cleanly while isolating sibling clients."""
    design_entities = [
        {
            "id": "DS-CORE",
            "type": "design/system",
            "file_path": "eidos/design/systems/core/system.md",
            "tokens": {"manifest": "tokens.json"},
        },
        {
            "id": "DS-DARK",
            "type": "design/system",
            "file_path": "eidos/design/systems/dark/system.md",
            "extends": "../core/system.md",
        },
        {
            "id": "CLT-WEB",
            "type": "design/client",
            "file_path": "eidos/design/clients/web/client.md",
            "design_system": "../../systems/core/system.md",
        },
        {
            "id": "UIC-BUTTON",
            "type": "design/ui-component",
            "file_path": "eidos/design/systems/core/components/button.md",
            "design_system": "eidos/design/systems/core/system.md",
        },
        {
            "id": "UIC-CARD",
            "type": "design/ui-component",
            "file_path": "eidos/design/systems/core/components/card.md",
            "design_system": "../system.md",
        },
        {
            "id": "UIC-DARK-ONLY",
            "type": "design/ui-component",
            "file_path": "eidos/design/systems/dark/components/badge.md",
            "design_system": "../system.md",
        },
    ]

    # 1. Bound to DS-CORE: includes UIC-BUTTON (repo-rel path) and UIC-CARD (relative ../ path), excludes UIC-DARK-ONLY
    core_paths, core_ids = _collect_design_subgraph(design_entities, {"DS-CORE"})
    assert core_ids == {"DS-CORE", "UIC-BUTTON", "UIC-CARD"}
    assert "eidos/design/systems/core/components/button.md" in core_paths
    assert "eidos/design/systems/core/components/card.md" in core_paths
    assert "UIC-DARK-ONLY" not in core_ids

    # 2. Bound to DS-DARK (extends ../core/system.md): walks up to DS-CORE and includes both systems' components
    dark_paths, dark_ids = _collect_design_subgraph(design_entities, {"DS-DARK"})
    assert dark_ids == {"DS-DARK", "DS-CORE", "UIC-BUTTON", "UIC-CARD", "UIC-DARK-ONLY"}
    assert "eidos/design/systems/core/tokens.json" in dark_paths

    # 3. Bound to CLT-WEB (design_system ../../systems/core/system.md): resolves DS-CORE and its UICs
    web_paths, web_ids = _collect_design_subgraph(design_entities, {"CLT-WEB"})
    assert web_ids == {"CLT-WEB", "DS-CORE", "UIC-BUTTON", "UIC-CARD"}
    assert "eidos/design/systems/core/system.md" in web_paths

    # 4. Dot-prefixed spec root (.specs/) preserves leading dot during path normalization
    dot_entities = [
        {
            "id": "DS-DOT",
            "type": "design/system",
            "file_path": ".specs/design/systems/core/system.md",
        },
        {
            "id": "UIC-DOT",
            "type": "design/ui-component",
            "file_path": ".specs/design/systems/core/components/btn.md",
            "design_system": ".specs/design/systems/core/system.md",
        },
    ]
    dot_paths, dot_ids = _collect_design_subgraph(dot_entities, {"DS-DOT"})
    assert dot_ids == {"DS-DOT", "UIC-DOT"}
    assert ".specs/design/systems/core/components/btn.md" in dot_paths

    # 5. Cross-client isolation: sibling clients with identical relative screen paths must not leak into each other
    multi_client_entities = [
        {
            "id": "CLT-WEB",
            "type": "design/client",
            "file_path": "eidos/design/clients/web/client.md",
            "screens": ["screens/dashboard.md", "settings.md"],
        },
        {
            "id": "CLT-MOBILE",
            "type": "design/client",
            "file_path": "eidos/design/clients/mobile/client.md",
            "screens": ["screens/dashboard.md", "settings.md"],
        },
        {
            "id": "SCR-WEB-DASH",
            "type": "design/screen",
            "file_path": "eidos/design/clients/web/screens/dashboard.md",
        },
        {
            "id": "SCR-MOBILE-DASH",
            "type": "design/screen",
            "file_path": "eidos/design/clients/mobile/screens/dashboard.md",
        },
        {
            "id": "SCR-WEB-SETTINGS",
            "type": "design/screen",
            "file_path": "eidos/design/clients/web/settings.md",
        },
        {
            "id": "SCR-MOBILE-SETTINGS",
            "type": "design/screen",
            "file_path": "eidos/design/clients/mobile/settings.md",
        },
    ]
    web_paths, web_ids = _collect_design_subgraph(multi_client_entities, {"CLT-WEB"})
    assert web_ids == {"CLT-WEB", "SCR-WEB-DASH", "SCR-WEB-SETTINGS"}
    assert "eidos/design/clients/mobile/screens/dashboard.md" not in web_paths
    assert "eidos/design/clients/mobile/settings.md" not in web_paths


# ===========================================================================
# Section 5: Invariant Coverage, TS/JS Test Scanner & Polyglot Classification
# ===========================================================================


def test_ts_js_binding_cache_rejects_unfiltered_skip_and_describe_tokens(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """test.skip and bare describe(...) headers in TS/JS must never satisfy invariant coverage via cache hits."""
    eidos_dir = _write_eidos_with_domain(git_repo)

    inv_skip = inv_id("SKIPPED-001")
    inv_suite = inv_id("SUITE-ONLY")
    inv_active = inv_id("ACTIVE-001")
    inv_dis_only = inv_id("DISABLED-FILE-001")

    write_text(
        git_repo / "src" / "auth" / "auth.ts",
        "export function authenticate(token: string): boolean { return Boolean(token); }\n",
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "cnt-auth.md",
        _container_md(
            "CNT-AUTH",
            "Auth Container",
            "src/auth",
            container_type="service",
            runtime="TypeScript",
            domain="DOM-CORE",
        ),
    )
    write_text(
        eidos_dir / "domains" / "core" / "capabilities" / "cap-auth.md",
        "---\n"
        "type: product/capability\n"
        "id: CAP-AUTH\n"
        "title: Auth Capability\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "version: 1.0.0\n"
        "business:\n"
        "  jtbd: Verify authentication invariants.\n"
        "technical:\n"
        "  invariants:\n"
        f"    - id: {inv_skip}\n"
        "      rule: Skipped tests must not satisfy coverage.\n"
        "      test_binding: tests/auth.test.ts\n"
        f"    - id: {inv_suite}\n"
        "      rule: Bare describe header must not satisfy coverage.\n"
        "      test_binding: tests/auth.test.ts\n"
        f"    - id: {inv_active}\n"
        "      rule: Active test must satisfy coverage.\n"
        "      test_binding: tests/auth.test.ts\n"
        f"    - id: {inv_dis_only}\n"
        "      rule: Disabled-only TS test file must not satisfy coverage.\n"
        "      test_binding: tests/disabled_only.test.ts\n"
        "---\n"
        "# Auth Capability\n",
    )

    auth_test_text = (
        f'describe("{inv_suite} suite", () => {{\n'
        f'  test.skip("{inv_skip} skipped case", () => {{\n'
        f"    // {inv_skip}\n"
        "    expect(true).toBe(true);\n"
        "  });\n"
        '  test("active auth test", () => {\n'
        f"    // {inv_active}\n"
        "    expect(true).toBe(true);\n"
        "  });\n"
        "});\n"
    )
    auth_test_path = write_text(git_repo / "tests" / "auth.test.ts", auth_test_text)
    write_text(
        git_repo / "tests" / "disabled_only.test.ts",
        f'describe("{inv_dis_only} bare suite", () => {{\n'
        f'  test.skip("skipped", () => {{\n    // {inv_dis_only}\n  }});\n'
        "});\n",
    )
    commit_all(git_repo, "baseline")

    # Seed SQLite test_binding_cache via idx.sync() first (exact end-to-end detect_drift ordering)
    idx = ArchitecturalIndex(repo_root=git_repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
    finally:
        idx.close()

    # End-to-end detect_drift must reject inv_skip, inv_suite, and inv_dis_only while covering inv_active
    dr = detect_drift(git_repo, uncommitted=True, eidos_dir=eidos_dir)
    uncovered_ids = {inv.invariant_id for inv in dr.uncovered_invariants}
    covered_ids = {inv.invariant_id for inv in dr.invariants if inv.has_test_coverage}
    assert {inv_skip, inv_suite, inv_dis_only} <= uncovered_ids
    assert inv_active in covered_ids
    assert dr.is_clean is False

    # Also verify explicit poisoned/unfiltered cache rows (both exact mtime_ns hit and sha256-only hit)
    db_path = eidos_dir / ".cache" / "index.db"
    sha = hashlib.sha256(auth_test_path.read_bytes()).hexdigest()
    st_mtime = auth_test_path.stat().st_mtime_ns
    poisoned_funcs = orjson.dumps(
        {
            f"{inv_skip} skipped case": [inv_skip],
            "active auth test": [inv_active],
        }
    ).decode("utf-8")
    poisoned_tokens = orjson.dumps([inv_skip, inv_suite, inv_active]).decode("utf-8")
    save_test_binding_cache(
        db_path,
        [("tests/auth.test.ts", st_mtime, sha, poisoned_funcs, poisoned_tokens)],
        [],
    )

    def _forbid_ast_reparse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("Cache hit should filter TS/JS tokens without calling extract_test_file_cache_payload")

    with monkeypatch.context() as m:
        m.setattr(inv_mod, "extract_test_file_cache_payload", _forbid_ast_reparse)
        # 1) Exact mtime_ns hit sanitizes poisoned tokens and self-heals the DB row
        cached_mtime = _load_or_update_test_binding_cache(git_repo, eidos_dir=eidos_dir)
        assert cached_mtime["tests/auth.test.ts"].file_tokens == {inv_active}
        assert list(cached_mtime["tests/auth.test.ts"].functions.keys()) == ["active auth test"]

        # 2) SHA-256 hit (stale mtime_ns, identical sha256) also sanitizes poisoned tokens
        save_test_binding_cache(
            db_path,
            [("tests/auth.test.ts", st_mtime - 999, sha, poisoned_funcs, poisoned_tokens)],
            [],
        )
        cached_sha = _load_or_update_test_binding_cache(git_repo, eidos_dir=eidos_dir)
        assert cached_sha["tests/auth.test.ts"].file_tokens == {inv_active}
        assert list(cached_sha["tests/auth.test.ts"].functions.keys()) == ["active auth test"]

    # 3) _build_cached_test_file_entry matches identical filtered output
    built_entry, _, _ = _build_cached_test_file_entry(
        "tests/auth.test.ts",
        auth_test_text,
        st_mtime,
        sha,
        get_ast_indexer(),
    )
    assert built_entry.file_tokens == {inv_active}
    assert built_entry.functions == {"active auth test": [inv_active]}


def test_ts_scanner_handles_playwright_each_regex_jsx_and_variable_titles() -> None:
    """_scan_and_strip_ts_calls handles Playwright test.describe, nested .each, regexes, JSX, and variable-titled tests."""
    inv_pw = inv_id("PW-001")
    inv_pw_suite = inv_id("PW-SUITE-001")
    inv_pw_active = inv_id("PW-ACTIVE-001")
    inv_each_skip = inv_id("EACH-SKIP-001")
    inv_each_keep = inv_id("EACH-KEEP-001")
    inv_md_skip = inv_id("MD-002")
    inv_md_keep = inv_id("MD-001")
    inv_jsx_skip = inv_id("JSX-SKIP-001")
    inv_jsx_keep = inv_id("JSX-KEEP-001")
    inv_var = inv_id("VAR-001")
    inv_seq = inv_id("SEQ-001")
    inv_fails = inv_id("FAILS-001")
    inv_chain = inv_id("CHAIN-001")

    # 1. Playwright test.describe.skip / todo / fixme / serial.skip + test.describe suite header
    pw_src = (
        f'test.describe.skip("{inv_pw_suite} skipped", () => {{\n'
        '  test("inner pw skipped", () => {\n'
        f"    // {inv_pw}\n"
        "  });\n"
        "});\n"
        f'test.describe.todo("todo suite {inv_pw}");\n'
        f'test.describe.fixme("fixme suite", () => {{\n  test("inner fixme", () => {{ /* {inv_pw} */ }});\n}});\n'
        f'test.describe.serial.skip("serial skip", () => {{\n  test("inner serial", () => {{ /* {inv_pw} */ }});\n}});\n'
        f'test.describe("{inv_pw_suite} active suite", () => {{\n'
        '  test("active pw test", () => {\n'
        f"    // {inv_pw_active}\n"
        "  });\n"
        "});\n"
    )
    pw_stripped, pw_active, pw_all = _scan_and_strip_ts_calls(pw_src)
    assert inv_pw not in pw_stripped
    assert inv_pw_suite not in pw_stripped
    assert inv_pw_active in pw_stripped
    assert "active pw test" in pw_active
    assert "inner pw skipped" in (pw_all - pw_active)
    filtered_pw = _filter_valid_test_functions(
        "tests/pw.spec.ts",
        pw_src,
        {
            "inner pw skipped": f'test("inner pw skipped", () => {{ // {inv_pw} }})',
            "active pw test": f'test("active pw test", () => {{ // {inv_pw_active} }})',
        },
    )
    assert list(filtered_pw.keys()) == ["active pw test"]

    # 2. Nested parentheses in .each(...) and tagged template .each`...`
    each_src = (
        'describe("suite", () => {\n'
        f'  test.skip.each(getCases(1, (x) => [x + 1]))("{inv_each_skip} skipped", (v) => {{\n'
        f"    // {inv_each_skip}\n"
        "  });\n"
        f'  test.skip.each`a | b\n1 | 2`("{inv_each_skip} tpl", () => {{}});\n'
        '  it.only.each(items.map((x) => [x]))("active each %s", (v) => {\n'
        f"    // {inv_each_keep}\n"
        "  });\n"
        "});\n"
    )
    each_stripped = _strip_ts_disabled_and_suite_calls(each_src)
    assert inv_each_skip not in each_stripped
    assert inv_each_keep in each_stripped

    # 3. Backtick regex literal /`/g does not start a template string, and JSX </div> + x++ / 2 do not start regexes
    regex_src = (
        "const backtickRe = /`/g;\n"
        f'test.skip("{inv_md_skip} after regex", () => {{\n'
        "  const closeParenRe = /)/g;\n"
        f"  // {inv_md_skip}\n"
        "});\n"
        'test("active after regex", () => {\n'
        f"  // {inv_md_keep}\n"
        "});\n"
    )
    regex_stripped = _strip_ts_disabled_and_suite_calls(regex_src)
    assert inv_md_skip not in regex_stripped
    assert inv_md_keep in regex_stripped

    jsx_div_src = (
        "const el = <div>a</div>;\n"
        "const ratio = x++ / 2 + y-- / 3;\n"
        f'test.skip("{inv_jsx_skip}", () => {{\n'
        f"  return <span>{inv_jsx_skip}</span>;\n"
        "});\n"
        'test("active jsx", () => {\n'
        f"  return <div>{inv_jsx_keep}</div>;\n"
        "});\n"
    )
    jsx_stripped = _strip_ts_disabled_and_suite_calls(jsx_div_src)
    assert inv_jsx_skip not in jsx_stripped
    assert inv_jsx_keep in jsx_stripped

    # 4. Variable-titled tests, sequential, fails, and chained modifiers inside describe(...) must NOT wipe output to ""
    var_src = f'describe("S", () => {{\n  test(NAME, () => {{\n    // {inv_var}\n  }});\n}});\n'
    var_stripped = _strip_ts_disabled_and_suite_calls(var_src)
    assert var_stripped != ""
    assert inv_var in var_stripped

    mods_src = (
        'describe("Modifiers", () => {\n'
        f'  test.sequential("seq", () => {{ // {inv_seq}\n  }});\n'
        f'  it.sequential("itseq", () => {{ // {inv_seq}\n  }});\n'
        f'  test.fails("fails", () => {{ // {inv_fails}\n  }});\n'
        f'  it.fails("itfails", () => {{ // {inv_fails}\n  }});\n'
        f'  test.concurrent.only("chained", () => {{ // {inv_chain}\n  }});\n'
        "});\n"
    )
    mods_stripped, mods_active, _ = _scan_and_strip_ts_calls(mods_src)
    assert inv_seq in mods_stripped
    assert inv_fails in mods_stripped
    assert inv_chain in mods_stripped
    assert {"seq", "itseq", "fails", "itfails", "chained"} <= mods_active


def test_extract_invariants_scans_eidos_product_directory(git_repo: Path) -> None:
    """Capabilities and policies under eidos/product/ must be scanned for invariants without false orphans."""
    inv_no_neg = inv_id("BILL-NO-NEG")
    inv_broken = inv_id("BILL-BROKEN")
    inv_pol_cap = inv_id("POL-CAP")

    write_minimal_eidos(git_repo, system_id="SYS-TEST", title="Test System", include_arch=False)
    write_text(git_repo / "eidos" / "domains" / "dom-billing.md", _domain_md("DOM-BILLING", "Billing"))
    write_text(
        git_repo / "eidos" / "architecture" / "containers" / "cnt-billing.md",
        _container_md("CNT-BILLING", "Billing", ["src/**"]),
    )
    write_text(
        git_repo / "eidos" / "product" / "cap-billing.md",
        "---\n"
        "type: product/capability\n"
        "id: CAP-BILLING\n"
        "title: Billing Capability\n"
        "status: active\n"
        "domain: DOM-BILLING\n"
        "technical:\n"
        "  containers:\n"
        "    - CNT-BILLING\n"
        "  invariants:\n"
        f"    - id: {inv_no_neg}\n"
        "      rule: Amounts must never be negative.\n"
        "      test_binding: tests/test_billing.py::test_no_neg\n"
        f"    - id: {inv_broken}\n"
        "      rule: Missing test binding must be caught.\n"
        "      test_binding: tests/test_billing.py::test_does_not_exist\n"
        "---\n\n"
        "# Billing Capability\n",
    )
    write_text(
        git_repo / "eidos" / "product" / "pol-limits.md",
        "---\n"
        "type: product/policy\n"
        "id: POL-LIMITS\n"
        "title: Billing Limits Policy\n"
        "status: active\n"
        "category: architecture\n"
        "invariants:\n"
        f"  - id: {inv_pol_cap}\n"
        "    rule: Policy invariant under eidos/product/ is verified.\n"
        "    test_binding: tests/test_billing.py::test_pol_cap\n"
        "---\n\n"
        "# Billing Limits Policy\n",
    )
    write_text(git_repo / "src" / "billing.py", "def charge(amount: int) -> int:\n    return max(0, amount)\n")
    write_text(
        git_repo / "tests" / "test_billing.py",
        f"def test_no_neg():\n    # {inv_no_neg}\n    assert True\n\ndef test_pol_cap():\n    # {inv_pol_cap}\n    assert True\n",
    )
    commit_all(git_repo, "init")

    res = detect_drift(git_repo, uncommitted=True)
    assert res.validation_errors == [e for e in res.validation_errors if inv_broken in e or "test_does_not_exist" in e]
    assert {inv.invariant_id for inv in res.invariants} == {inv_no_neg, inv_broken, inv_pol_cap}
    assert res.orphan_invariants == []
    assert [inv.invariant_id for inv in res.uncovered_invariants] == [inv_broken]
    assert res.is_clean is False

    # Bind the missing invariant test and verify clean pass
    write_text(
        git_repo / "tests" / "test_billing.py",
        f"def test_no_neg():\n    # {inv_no_neg}\n    assert True\n\n"
        f"def test_does_not_exist():\n    # {inv_broken}\n    assert True\n\n"
        f"def test_pol_cap():\n    # {inv_pol_cap}\n    assert True\n",
    )
    res_clean = detect_drift(git_repo, uncommitted=True)
    assert res_clean.validation_errors == []
    assert res_clean.orphan_invariants == []
    assert res_clean.uncovered_invariants == []
    assert res_clean.is_clean is True


def test_esm_cjs_test_classification_and_leading_dash_runner_formatting(tmp_path: Path) -> None:
    """ESM/CJS .test/.spec extensions classify as test files and leading-dash targets emit '--' separators."""
    esm_cjs_tests = [
        "src/calc.test.mts",
        "src/calc.spec.mts",
        "src/calc.test.cts",
        "src/calc.spec.cts",
        "src/calc.test.mjs",
        "src/calc.spec.mjs",
        "src/calc.test.cjs",
        "src/calc.spec.cjs",
    ]
    for path in esm_cjs_tests:
        assert is_polyglot_test_file(path) is True, path
    for prod in ("src/calc.mts", "src/calc.cts", "src/calc.mjs", "src/calc.cjs"):
        assert is_polyglot_test_file(prod) is False, prod

    for pat in (
        "*.test.mts",
        "*.spec.mts",
        "*.test.cts",
        "*.spec.cts",
        "*.test.mjs",
        "*.spec.mjs",
        "*.test.cjs",
        "*.spec.cjs",
    ):
        assert pat in POLYGLOT_TEST_PATTERNS

    cls = classify_changed_files([*esm_cjs_tests, "src/calc.mts"], repo_root=tmp_path)
    assert cls.test_files == esm_cjs_tests
    assert cls.code_files == ["src/calc.mts"]

    # vitest formatting accepts .mts/.cts/.mjs/.cjs tests and returns empty when none match
    assert format_affected_tests([{"file": "tests/test_only_py.py", "target": "tests/test_only_py.py"}], "vitest") == ""
    vitest_cmd = format_affected_tests(
        [
            {"file": "tests/calc.test.mts", "target": "tests/calc.test.mts"},
            {"file": "tests/calc.spec.cts", "target": "tests/calc.spec.cts"},
        ],
        "vitest",
    )
    assert vitest_cmd == "vitest run tests/calc.test.mts tests/calc.spec.cts"

    # Leading '-' targets insert '--' separator in both pytest and vitest; normal targets stay unchanged
    assert (
        format_affected_tests([{"file": "-weird_test.py", "target": "-weird_test.py"}], "pytest")
        == "pytest -- -weird_test.py"
    )
    assert (
        format_affected_tests(
            [
                {"file": "tests/test_ok.py", "target": "tests/test_ok.py"},
                {"file": "-weird_test.py", "target": "-weird_test.py"},
            ],
            "pytest",
        )
        == "pytest -- tests/test_ok.py -weird_test.py"
    )
    assert (
        format_affected_tests([{"file": "tests/test_ok.py", "target": "tests/test_ok.py"}], "pytest")
        == "pytest tests/test_ok.py"
    )
    assert (
        format_affected_tests([{"file": "-weird.test.mts", "target": "-weird.test.mts"}], "vitest")
        == "vitest run -- -weird.test.mts"
    )


# ===========================================================================
# Section 6: Drift Co-Change, Generated Boundaries, Ratchets & Cross-Layer
# ===========================================================================


def test_commit_range_drift_preserves_git_cochange_and_tier4_tests(git_repo: Path) -> None:
    """Commit-range detect_drift must read co-change from real Git history up to head_ref on fresh and warm caches."""
    write_minimal_eidos(git_repo, system_id="SYS-TEST", title="Test System", include_arch=False)
    write_text(
        git_repo / "eidos" / "architecture" / "containers" / "cnt-app.md",
        _container_md("CNT-APP", "App", ["src/**"]),
    )
    write_text(git_repo / "src" / "__init__.py", "")
    write_text(git_repo / "src" / "a.py", "def alpha(x: int) -> int:\n    return x\n")
    write_text(git_repo / "src" / "b.py", "def beta(x: int) -> int:\n    return x\n")
    write_text(git_repo / "src" / "c.py", "def gamma(x: int) -> int:\n    return x\n")
    write_text(
        git_repo / "tests" / "test_b.py",
        "from src.b import beta\n\ndef test_beta():\n    assert beta(2) == 4\n",
    )
    base_ts = 1_760_000_000
    commit_all(git_repo, "init", ts=base_ts)

    # 25 background commits on src/c.py to make co-change lift between src/a.py and src/b.py high
    for i in range(1, 26):
        write_text(git_repo / "src" / "c.py", f"def gamma(x: int) -> int:\n    return x + {i}\n")
        commit_all(git_repo, f"bg {i}", ts=base_ts + i * 3600)

    # 4 co-change commits touching src/a.py and src/b.py together
    for j in range(1, 5):
        write_text(git_repo / "src" / "a.py", f"def alpha(x: int) -> int:\n    return x + {10 + j}\n")
        write_text(git_repo / "src" / "b.py", f"def beta(x: int) -> int:\n    return x * {10 + j}\n")
        commit_all(git_repo, f"cochange {j}", ts=base_ts + (30 + j) * 3600)

    c_base = git_stdout(git_repo, "rev-parse", "HEAD")

    # Commit a body-only edit to src/a.py (c_base..c_head)
    write_text(git_repo / "src" / "a.py", "def alpha(x: int) -> int:\n    return x + 99\n")
    c_head = commit_all(git_repo, "edit a", ts=base_ts + 40 * 3600)

    # 1. Fresh cache (no eidos/.cache/index.db on disk)
    assert not (git_repo / "eidos" / ".cache" / "index.db").exists()
    res_fresh = detect_drift(git_repo, base_ref=c_base, head_ref=c_head)
    tier4_fresh = [t for t in res_fresh.affected_tests if t.get("tier") == "git_cochange_sibling_tests"]
    assert any(t.get("target") == "tests/test_b.py" and t.get("tier_rank") == 4 for t in tier4_fresh), (
        f"Expected Tier-4 tests/test_b.py on fresh cache, got: {res_fresh.affected_tests}"
    )

    # 2. Warm cache (pre-synced eidos/.cache/index.db copied into snapshot)
    idx = get_architectural_index(repo_root=git_repo, eidos_dir=git_repo / "eidos")
    idx.sync(force=True)
    idx.close()
    assert (git_repo / "eidos" / ".cache" / "index.db").is_file()

    res_warm = detect_drift(git_repo, base_ref=c_base, head_ref=c_head)
    tier4_warm = [t for t in res_warm.affected_tests if t.get("tier") == "git_cochange_sibling_tests"]
    assert any(t.get("target") == "tests/test_b.py" and t.get("tier_rank") == 4 for t in tier4_warm), (
        f"Expected Tier-4 tests/test_b.py on warm cache, got: {res_warm.affected_tests}"
    )

    # 3. Warm cache ahead of head_ref: add another commit c_newer, sync cache at c_newer, evaluate c_base..c_head
    write_text(git_repo / "src" / "c.py", "def gamma(x: int) -> int:\n    return x + 500\n")
    commit_all(git_repo, "newer commit", ts=base_ts + 45 * 3600)
    idx2 = get_architectural_index(repo_root=git_repo, eidos_dir=git_repo / "eidos")
    idx2.sync()
    idx2.close()

    res_older_head = detect_drift(git_repo, base_ref=c_base, head_ref=c_head)
    tier4_older = [t for t in res_older_head.affected_tests if t.get("tier") == "git_cochange_sibling_tests"]
    assert any(t.get("target") == "tests/test_b.py" and t.get("tier_rank") == 4 for t in tier4_older)


def test_cochange_git_source_helpers_and_direct_sync_index_kwargs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise bind/get helpers, _resolve_git_commit_sha guards, is_cochange_dirty, and direct sync_index kwargs."""
    # Non-weakrefable sentinel object gracefully ignored
    sentinel = object()
    _bind_index_cochange_git_source(sentinel, git_repo_root=tmp_path, head_ref="HEAD")
    assert _get_index_cochange_git_source(sentinel) == (None, None)

    class _Box:
        pass

    box = _Box()
    _bind_index_cochange_git_source(box, git_repo_root=tmp_path, head_ref="HEAD")
    assert _get_index_cochange_git_source(box) == (tmp_path, "HEAD")
    _bind_index_cochange_git_source(box, git_repo_root=None, head_ref=None)
    assert _get_index_cochange_git_source(box) == (None, None)

    # Unsafe / invalid git refs rejected safely
    assert _resolve_git_commit_sha(tmp_path, "--upload-pack=evil") is None
    assert _resolve_git_commit_sha(tmp_path, "nonexistent-ref-xyz") is None

    # Exercise rc=129 (--end-of-options unsupported on older Git) and OSError fallbacks in _resolve_git_commit_sha
    real_run = cc_mod.subprocess.run
    fake_sha = "a" * 40
    calls = {"n": 0}

    def _rc129_fallback(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls["n"] += 1
        if "--end-of-options" in cmd:
            return subprocess.CompletedProcess(cmd, 129, stdout="", stderr="unknown option")
        return subprocess.CompletedProcess(cmd, 0, stdout=f"{fake_sha}\n", stderr="")

    monkeypatch.setattr(cc_mod.subprocess, "run", _rc129_fallback)
    assert _resolve_git_commit_sha(tmp_path, "HEAD") == fake_sha
    assert calls["n"] == 2

    def _raise_oserror(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise OSError("git missing")

    monkeypatch.setattr(cc_mod.subprocess, "run", _raise_oserror)
    assert _resolve_git_commit_sha(tmp_path, "HEAD") is None
    monkeypatch.setattr(cc_mod.subprocess, "run", real_run)

    # Direct sync_index(..., git_repo_root=..., head_ref=...) against a .git-less snapshot copy
    repo = init_git_repo(tmp_path / "git_src")
    write_minimal_eidos(repo, system_id="SYS-TEST", title="Test System", include_arch=False)
    write_text(repo / "eidos" / "architecture" / "containers" / "cnt-a.md", _container_md("CNT-A", "A", ["src/**"]))
    for i in range(6):
        write_text(repo / "src" / "x.py", f"def fx(): return {i}\n")
        write_text(repo / "src" / "y.py", f"def fy(): return {i}\n")
        commit_all(repo, f"c{i}", ts=1_760_100_000 + i * 600)
    head_sha = git_stdout(repo, "rev-parse", "HEAD").lower()
    assert _resolve_git_commit_sha(repo, "HEAD") == head_sha

    snap = tmp_path / "snap_copy"
    write_minimal_eidos(snap, system_id="SYS-TEST", title="Test System", include_arch=False)
    write_text(snap / "eidos" / "architecture" / "containers" / "cnt-a.md", _container_md("CNT-A", "A", ["src/**"]))
    write_text(snap / "src" / "x.py", "def fx(): return 5\n")
    write_text(snap / "src" / "y.py", "def fy(): return 5\n")

    snap_idx = get_architectural_index(repo_root=snap, eidos_dir=snap / "eidos", force_new=True)
    try:
        sync_index(snap_idx, git_repo_root=repo, head_ref="HEAD")
        conn = snap_idx._get_connection()
        assert is_cochange_dirty(conn, snap, git_repo_root=repo, head_ref="HEAD") is False
        assert is_cochange_dirty(conn, snap, git_repo_root=repo) is False
        assert is_cochange_dirty(conn, snap, git_repo_root=tmp_path / "not_a_git_dir") is True
        # Second sync with clean files + matching cochange short-circuits cleanly without wiping
        st2 = sync_index(snap_idx, git_repo_root=repo, head_ref="HEAD")
        assert st2.was_clean is True
        cnt_rows = conn.execute("SELECT COUNT(*) FROM git_cochange_pairs;").fetchone()[0]
        assert cnt_rows >= 1
        # Verify unbinding restored after direct sync_index call
        assert _get_index_cochange_git_source(snap_idx) == (None, None)

        # Direct sync_git_cochange with non-git git_repo_root -> non_git
        ng_res = sync_git_cochange(conn, snap, git_repo_root=tmp_path / "not_a_git_dir", head_ref="HEAD")
        assert ng_res["mode"] == "non_git"
        # Recover via explicit git_repo_root without head_ref (uses read_git_head_sha)
        ok_res = sync_git_cochange(conn, snap, eidos_dir=snap / "eidos", git_repo_root=repo, head_ref=None)
        assert ok_res["mode"] == "full_rebuild"
    finally:
        snap_idx.close()


def test_linguist_generated_excluded_from_boundaries_consumers_and_validator(tmp_path: Path) -> None:
    """linguist-generated=true files never trigger boundary_violations, untouched_consumers, or SpecValidator boundary errors."""
    repo = tmp_path / "repo_linguist"
    _setup_linguist_generated_repo(repo)
    c_base = commit_all(repo, "init")

    # SpecValidator.validate_directory agrees with detect_drift on linguist-generated=true
    val_rep = SpecValidator().validate_directory(repo / "eidos", check_import_boundaries=True)
    assert val_rep.is_clean, val_rep.schema_errors

    # Modify render_widget body (triggers untouched_consumers check on callers)
    write_text(repo / "src" / "ui" / "widget.py", "def render_widget(x: int) -> str:\n    return f'v2:{x}'\n")

    # 1. Uncommitted mode
    res_unc = detect_drift(repo, uncommitted=True)
    assert res_unc.validation_errors == []
    assert res_unc.boundary_violations == [], f"Unexpected boundary violations: {res_unc.boundary_violations}"
    assert res_unc.is_clean is True
    consumer_files_unc = {c["file"] for c in res_unc.untouched_consumers}
    assert "src/ui/real_consumer.py" in consumer_files_unc
    assert "src/core/gen_bad.py" not in consumer_files_unc
    assert "src/core/gen_consumer.py" not in consumer_files_unc

    # 2. Commit-range mode (--base / --head)
    c_head = commit_all(repo, "update widget")
    res_rng = detect_drift(repo, base_ref=c_base, head_ref=c_head)
    assert res_rng.validation_errors == []
    assert res_rng.boundary_violations == [], f"Unexpected boundary violations: {res_rng.boundary_violations}"
    assert res_rng.is_clean is True
    consumer_files_rng = {c["file"] for c in res_rng.untouched_consumers}
    assert "src/ui/real_consumer.py" in consumer_files_rng
    assert "src/core/gen_bad.py" not in consumer_files_rng
    assert "src/core/gen_consumer.py" not in consumer_files_rng


def test_mixed_generated_and_real_boundary_violations_and_ratchet_counts(tmp_path: Path) -> None:
    """When generated and hand-written violations coexist, only hand-written imports count toward violations and ratchets."""
    # Case A: No ratchet, mixed generated + hand-written forbidden imports -> only hand-written reported
    repo_mix = tmp_path / "repo_mix"
    _setup_linguist_generated_repo(repo_mix, ratchet_max=None)
    write_text(
        repo_mix / "src" / "core" / "real_bad.py", "from src.ui.widget import render_widget\nX = render_widget(1)\n"
    )
    commit_all(repo_mix, "init")
    res_mix = detect_drift(repo_mix, uncommitted=True)
    assert len(res_mix.boundary_violations) == 1
    assert res_mix.boundary_violations[0]["observed_imports"] == 1
    assert all(
        "gen_bad.py" not in ev and "gen_consumer.py" not in ev for ev in res_mix.boundary_violations[0]["evidence"]
    )
    assert any("real_bad.py" in ev for ev in res_mix.boundary_violations[0]["evidence"])

    # Case B: Ratchet max_imports=1 with 1 real + 2 generated -> raw=3 > 1, filtered=1 == 1 -> clean, no shrink
    repo_eq = tmp_path / "repo_eq"
    _setup_linguist_generated_repo(repo_eq, ratchet_max=1)
    write_text(
        repo_eq / "src" / "core" / "real_bad.py", "from src.ui.widget import render_widget\nX = render_widget(1)\n"
    )
    commit_all(repo_eq, "init")
    res_eq = detect_drift(repo_eq, uncommitted=True)
    assert res_eq.boundary_violations == []
    assert res_eq.ratchet_shrink_candidates == []
    assert res_eq.is_clean is True

    # Case C: Ratchet max_imports=3 with 1 real + 2 generated -> raw=3 == 3 (silent), filtered=1 < 3 -> shrink to 1
    repo_sh = tmp_path / "repo_shrink"
    _setup_linguist_generated_repo(repo_sh, ratchet_max=3)
    write_text(
        repo_sh / "src" / "core" / "real_bad.py", "from src.ui.widget import render_widget\nX = render_widget(1)\n"
    )
    commit_all(repo_sh, "init")
    res_sh = detect_drift(repo_sh, uncommitted=True)
    assert res_sh.boundary_violations == []
    assert len(res_sh.ratchet_shrink_candidates) == 1
    assert res_sh.ratchet_shrink_candidates[0]["observed_imports"] == 1
    assert res_sh.ratchet_shrink_candidates[0]["suggested_max_imports"] == 1

    # Case D: Ratchet max_imports=2 with 0 real + 2 generated -> raw=2 == 2, filtered=0 -> remove_entry
    repo_zero = tmp_path / "repo_zero"
    _setup_linguist_generated_repo(repo_zero, ratchet_max=2)
    commit_all(repo_zero, "init")
    res_zero = detect_drift(repo_zero, uncommitted=True)
    assert res_zero.boundary_violations == []
    assert len(res_zero.ratchet_shrink_candidates) == 1
    assert res_zero.ratchet_shrink_candidates[0]["observed_imports"] == 0
    assert res_zero.ratchet_shrink_candidates[0]["action"] == "remove_entry"

    # Case E: Ratchet max_imports=1 with 2 real + 2 generated -> raw=4, filtered=2 > 1 -> violation obs=2
    repo_over = tmp_path / "repo_over"
    _setup_linguist_generated_repo(repo_over, ratchet_max=1)
    write_text(
        repo_over / "src" / "core" / "real_bad.py", "from src.ui.widget import render_widget\nX = render_widget(1)\n"
    )
    write_text(
        repo_over / "src" / "core" / "real_bad2.py", "from src.ui.widget import render_widget\nY = render_widget(2)\n"
    )
    commit_all(repo_over, "init")
    res_over = detect_drift(repo_over, uncommitted=True)
    assert len(res_over.boundary_violations) == 1
    assert res_over.boundary_violations[0]["observed_imports"] == 2

    # Case F: Ratchet max_imports=5 with 1 real + 2 generated -> raw shrink obs=3, filtered shrink obs=1
    repo_sh2 = tmp_path / "repo_shrink2"
    _setup_linguist_generated_repo(repo_sh2, ratchet_max=5)
    write_text(
        repo_sh2 / "src" / "core" / "real_bad.py", "from src.ui.widget import render_widget\nX = render_widget(1)\n"
    )
    commit_all(repo_sh2, "init")
    res_sh2 = detect_drift(repo_sh2, uncommitted=True)
    assert res_sh2.boundary_violations == []
    assert len(res_sh2.ratchet_shrink_candidates) == 1
    assert res_sh2.ratchet_shrink_candidates[0]["observed_imports"] == 1

    # Case G: Ratchet max_imports=1 with 0 real + 2 generated via violation-drop -> shrink remove_entry
    repo_drop = tmp_path / "repo_drop"
    _setup_linguist_generated_repo(repo_drop, ratchet_max=1)
    commit_all(repo_drop, "init")
    res_drop = detect_drift(repo_drop, uncommitted=True)
    assert res_drop.boundary_violations == []
    assert len(res_drop.ratchet_shrink_candidates) == 1
    assert res_drop.ratchet_shrink_candidates[0]["observed_imports"] == 0
    assert res_drop.ratchet_shrink_candidates[0]["action"] == "remove_entry"


def test_removed_deny_rule_emits_stale_ratchet_remove_entry(git_repo: Path) -> None:
    """Removing a deny rule with a lingering ratchet_baseline emits remove_entry even when real imports exist."""
    write_minimal_eidos(git_repo, system_id="SYS-TEST", title="Test System", include_arch=False)
    write_text(git_repo / "eidos" / "domains" / "dom-core.md", _domain_md("DOM-CORE", "Core"))
    write_text(
        git_repo / "eidos" / "architecture" / "containers" / "cnt-core.md",
        _container_md("CNT-CORE", "Core", ["src/core/**"], tier="core"),
    )
    write_text(
        git_repo / "eidos" / "architecture" / "containers" / "cnt-ui.md",
        _container_md("CNT-UI", "UI", ["src/ui/**"], tier="presentation"),
    )
    write_text(git_repo / "src" / "ui" / "__init__.py", "")
    write_text(git_repo / "src" / "ui" / "view.py", "def render() -> str:\n    return 'ok'\n")
    write_text(git_repo / "src" / "core" / "__init__.py", "")
    write_text(git_repo / "src" / "core" / "real_call.py", "from src.ui.view import render\n\nY = render()\n")
    arch_file = git_repo / "eidos" / "architecture" / "system-architecture.md"
    commit_all(git_repo, "initial")

    for max_imp in (1, 5):
        write_text(
            arch_file,
            "---\n"
            "type: tech/architecture\n"
            "id: ARCH-MAIN\n"
            "title: Main Architecture\n"
            "status: active\n"
            "version: 1.0.0\n"
            "c4_context:\n"
            "  actors: []\n"
            "  external_systems: []\n"
            "import_boundaries:\n"
            "  ratchet_baseline:\n"
            "    - source: CNT-CORE\n"
            "      target: CNT-UI\n"
            f"      max_imports: {max_imp}\n"
            "      reason: Legacy coupling\n"
            "---\n\n"
            "# Main Architecture\n",
        )
        viols, shrinks = evaluate_import_boundaries(git_repo / "eidos", repo_root=git_repo)
        assert viols == []
        assert len(shrinks) == 1
        assert shrinks[0]["observed_imports"] == 0
        assert shrinks[0]["suggested_max_imports"] == 0
        assert shrinks[0]["action"] == "remove_entry"


def test_cross_layer_review_includes_path_referenced_deleted_specs(git_repo: Path) -> None:
    """Deleting a spec referenced by repo-relative, eidos-relative, or ../ relative path surfaces untouched neighbors."""
    write_minimal_eidos(git_repo, system_id="SYS-TEST", title="Test System", include_arch=False)
    write_text(git_repo / "eidos" / "domains" / "dom-auth.md", _domain_md("DOM-AUTH", "Auth"))
    write_text(
        git_repo / "eidos" / "architecture" / "contracts" / "ctr-auth.md",
        "---\n"
        "type: tech/contract\n"
        "id: CTR-AUTH\n"
        "title: Auth Contract\n"
        "status: active\n"
        "protocol: rest\n"
        "container: CNT-API\n"
        "version: 1.0.0\n"
        "---\n\n"
        "# Auth Contract\n",
    )
    write_text(
        git_repo / "eidos" / "architecture" / "containers" / "cnt-web.md",
        _container_md(
            "CNT-WEB",
            "Web",
            ["src/web/**"],
            consumes=["eidos/architecture/contracts/ctr-auth.md"],
        ),
    )
    write_text(
        git_repo / "eidos" / "architecture" / "containers" / "cnt-api.md",
        _container_md(
            "CNT-API",
            "API",
            ["src/api/**"],
            provides=["../contracts/ctr-auth.md"],
        ),
    )
    write_text(
        git_repo / "eidos" / "architecture" / "containers" / "cnt-wrong.md",
        _container_md(
            "CNT-WRONG",
            "Wrong Rel Path",
            ["src/wrong/**"],
            consumes=["../other/ctr-auth.md"],
        ),
    )
    write_text(
        git_repo / "eidos" / "architecture" / "containers" / "cnt-tail.md",
        _container_md(
            "CNT-TAIL",
            "Tail Path Ref",
            ["src/tail/**"],
            consumes=["contracts/ctr-auth.md"],
        ),
    )
    write_text(
        git_repo / "eidos" / "domains" / "cap-login.md",
        "---\n"
        "type: product/capability\n"
        "id: CAP-LOGIN\n"
        "title: User Login\n"
        "status: active\n"
        "domain: DOM-AUTH\n"
        "technical:\n"
        "  contracts:\n"
        "    - architecture/contracts/ctr-auth.md\n"
        "---\n\n"
        "# User Login\n",
    )
    write_text(
        git_repo / "eidos" / "architecture" / "containers" / "cnt-legacy.md",
        _container_md("CNT-LEGACY", "Legacy", ["src/legacy/**"]),
    )
    write_text(
        git_repo / "eidos" / "architecture" / "contracts" / "ctr-legacy.md",
        "---\n"
        "type: tech/contract\n"
        "id: CTR-LEGACY\n"
        "title: Legacy Contract\n"
        "status: active\n"
        "protocol: rest\n"
        "container: ../containers/cnt-legacy.md\n"
        "---\n\n"
        "# Legacy Contract\n",
    )
    commit_all(git_repo, "init")

    # Delete path-referenced CTR-AUTH and CNT-LEGACY
    (git_repo / "eidos" / "architecture" / "contracts" / "ctr-auth.md").unlink()
    (git_repo / "eidos" / "architecture" / "containers" / "cnt-legacy.md").unlink()

    res = detect_drift(git_repo, uncommitted=True)
    target_ids = {item["target_id"] for item in res.cross_layer_review}
    assert "CNT-WEB" in target_ids
    assert "CNT-API" in target_ids
    assert "CNT-TAIL" in target_ids
    assert "CAP-LOGIN" in target_ids
    assert "CTR-LEGACY" in target_ids
    assert "CNT-WRONG" not in target_ids


# ===========================================================================
# Section 7: Planned Mode, SpecDelta Baselines, Conflicts, Audit & Blueprint
# ===========================================================================


def test_non_delta_files_in_deltas_dir_stay_in_direct_mode(git_repo: Path) -> None:
    """README.md, _*.md partials, frontmatter-less .md, and .yaml in eidos/deltas/ stay in Direct Mode."""
    eidos_dir = _write_eidos_with_domain(git_repo)
    (eidos_dir / "deltas" / "archive").mkdir(parents=True)
    commit_all(git_repo, "baseline")

    write_text(eidos_dir / "deltas" / "README.md", "# SpecDeltas Guide\n\nNotes.\n")
    write_text(eidos_dir / "deltas" / "archive" / "README.md", "# Archive Notes\n")
    write_text(
        eidos_dir / "deltas" / "_partial.md",
        "---\ntype: delta/mutation\nid: DLT-2026-999\ntitle: Partial\nstatus: proposed\n---\n# Partial\n",
    )
    write_text(eidos_dir / "deltas" / "notes.md", "# Unstructured Notes\n\nNo frontmatter.\n")
    write_text(eidos_dir / "deltas" / "meta.yaml", "key: value\n")

    dr_direct = detect_drift(git_repo, uncommitted=True, eidos_dir=eidos_dir)
    assert dr_direct.workflow_mode == "direct"

    # Positive control: an actual delta/mutation SpecDelta DOES enter Planned Mode
    write_text(
        eidos_dir / "deltas" / "dlt-2026-001.md",
        _delta_md(
            "DLT-2026-001",
            "Real Delta",
            "  - operation: modify\n    target: SYS-APP\n    details: Update system notes.\n",
            motivation="Test planned mode.",
        ),
    )
    dr_planned = detect_drift(git_repo, uncommitted=True, eidos_dir=eidos_dir)
    assert dr_planned.workflow_mode == "planned"


def test_planned_mode_pre_apply_delta_covers_unmapped_code(git_repo: Path) -> None:
    """Valid pre-apply SpecDelta targeting SYS-*, architecture/(containers|components) add, or entity-ID add clears unmapped drift."""
    write_minimal_eidos(git_repo, system_id="SYS-T", title="Test System", include_arch=False)
    write_text(
        git_repo / "eidos" / "architecture" / "containers" / "cnt-core.md",
        _container_md("CNT-CORE", "Core", ["src/core/**"]),
    )
    write_text(git_repo / "src" / "core" / "init.py", "def boot() -> int:\n    return 1\n")
    commit_all(git_repo, "init")

    # Add unmapped code file under new billing/ directory
    write_text(git_repo / "billing" / "pay.py", "def charge(amount: int) -> int:\n    return amount\n")
    delta_path = git_repo / "eidos" / "deltas" / "dlt-2026-001-billing.md"

    # 1. modify SYS-T + add container spec
    write_text(
        delta_path,
        _delta_md(
            "DLT-2026-001-BILLING",
            "Add Billing Container",
            "  - operation: modify\n"
            "    target: SYS-T\n"
            "  - operation: add\n"
            "    target: eidos/architecture/containers/cnt-billing.md\n",
        ),
    )
    res_both = detect_drift(git_repo, uncommitted=True)
    assert res_both.workflow_mode == "planned"
    assert res_both.validation_errors == []
    assert res_both.unmapped_code_files == []
    assert res_both.drift_detected is False
    assert res_both.is_clean is True

    # 2. Only target: SYS-T (ID-only system spec reference)
    write_text(
        delta_path,
        _delta_md("DLT-2026-001-BILLING", "System Update", "  - operation: modify\n    target: SYS-T\n"),
    )
    res_sys = detect_drift(git_repo, uncommitted=True)
    assert res_sys.validation_errors == []
    assert res_sys.unmapped_code_files == []
    assert res_sys.is_clean is True

    # 3. Only add mutation under architecture/components/
    write_text(
        delta_path,
        _delta_md(
            "DLT-2026-001-BILLING",
            "Add Billing Component",
            "  - operation: add\n    target: eidos/architecture/components/cmp-billing.md\n",
        ),
    )
    res_cmp_add = detect_drift(git_repo, uncommitted=True)
    assert res_cmp_add.validation_errors == []
    assert res_cmp_add.unmapped_code_files == []
    assert res_cmp_add.is_clean is True

    # 4. Pre-apply SpecDelta with entity-ID target `operation: add, target: CNT-BILLING`
    write_text(
        delta_path,
        _delta_md(
            "DLT-2026-001-BILLING",
            "Add Billing Container By ID",
            "  - operation: add\n    target: CNT-BILLING\n    details: Add billing container spec.\n",
        ),
    )
    res_id_add = detect_drift(git_repo, uncommitted=True)
    assert res_id_add.is_clean is True, (res_id_add.unmapped_code_files, res_id_add.remediation_suggestions)
    assert res_id_add.unmapped_code_files == []

    # 5. Negative guard: modify on unrelated existing container MUST still report unmapped code drift
    write_text(
        delta_path,
        _delta_md("DLT-2026-001-BILLING", "Modify Core Only", "  - operation: modify\n    target: CNT-CORE\n"),
    )
    res_unrel = detect_drift(git_repo, uncommitted=True)
    assert res_unrel.unmapped_code_files == ["billing/pay.py"]
    assert res_unrel.drift_detected is True
    assert res_unrel.is_clean is False

    # 6. Fallback path when ctx.idx is None
    fake_ctx = SimpleNamespace(idx=None, eval_root=git_repo, system_spec_paths=("eidos/system.md",))
    assert _delta_targets_system_spec(fake_ctx, set()) is False
    assert _delta_targets_system_spec(fake_ctx, {"sys-t"}) is True
    assert _delta_targets_system_spec(fake_ctx, {"cnt-core"}) is False


def test_commit_range_delta_baseline_uses_head_ref_not_checked_out_head(tmp_path: Path) -> None:
    """Commit-range drift evaluates SpecDelta modify baselines against --head/--base instead of checked-out HEAD."""
    repo = init_git_repo(tmp_path / "delta_ref_repo")
    eidos_dir = _write_eidos_with_domain(repo)
    (eidos_dir / "deltas").mkdir(parents=True, exist_ok=True)

    write_text(
        eidos_dir / "architecture" / "containers" / "cnt-core.md",
        _container_md(
            "CNT-CORE",
            "Core Service",
            "src",
            container_type="service",
            runtime="Python 3.12",
            domain="DOM-CORE",
        ),
    )
    cmp_v1 = _component_md(
        "CMP-AUTH",
        "Auth Component",
        "CNT-CORE",
        "src/auth.py",
        version="1.0.0",
        body="Handles authentication v1.\n",
    )
    cmp_v2 = _component_md(
        "CMP-AUTH",
        "Auth Component",
        "CNT-CORE",
        "src/auth.py",
        version="2.0.0",
        body="Handles authentication v2 with PKCE.\n",
    )
    cmp_path = write_text(eidos_dir / "architecture" / "components" / "cmp-auth.md", cmp_v1)
    write_text(repo / "src" / "auth.py", "def login() -> bool:\n    return True\n")
    m0_sha = commit_all(repo, "M0 baseline")

    def _auth_delta(dlt_id: str, status: str, *, base_commit: str | None = None) -> str:
        return _delta_md(
            dlt_id,
            f"Update Auth ({dlt_id})",
            "  - operation: modify\n    target: CMP-AUTH\n    details: Update CMP-AUTH specification.\n",
            status=status,
            motivation="Upgrade auth flow.",
            base_commit=base_commit,
        )

    # Branch 1: feat_unmod adds applied + proposed deltas (NO vcs.base_commit) WITHOUT modifying CMP-AUTH
    run_git(repo, "checkout", "-qb", "feat_unmod", m0_sha)
    write_text(eidos_dir / "deltas" / "dlt-2026-010.md", _auth_delta("DLT-2026-010", "applied"))
    write_text(eidos_dir / "deltas" / "dlt-2026-020.md", _auth_delta("DLT-2026-020", "proposed"))
    commit_all(repo, "feat_unmod: applied+proposed deltas without modifying CMP-AUTH")

    # Branch 2: feat_same adds applied + proposed deltas (NO vcs.base_commit) AND modifies CMP-AUTH to v2
    run_git(repo, "checkout", "-qb", "feat_same", m0_sha)
    write_text(cmp_path, cmp_v2)
    write_text(eidos_dir / "deltas" / "dlt-2026-011.md", _auth_delta("DLT-2026-011", "applied"))
    write_text(eidos_dir / "deltas" / "dlt-2026-021.md", _auth_delta("DLT-2026-021", "proposed"))
    commit_all(repo, "feat_same: applied+proposed deltas with CMP-AUTH v2")

    # Branch 3: feat_stale_base has unreachable vcs.base_commit and leaves CMP-AUTH unmodified
    run_git(repo, "checkout", "-qb", "feat_stale_base", m0_sha)
    write_text(
        eidos_dir / "deltas" / "dlt-2026-012.md",
        _auth_delta("DLT-2026-012", "applied", base_commit="0" * 40),
    )
    commit_all(repo, "feat_stale_base: unreachable base_commit without modifying CMP-AUTH")

    # Advance main (checked-out HEAD) to M1 with the EXACT SAME CMP-AUTH v2 content as feat_same
    run_git(repo, "checkout", "-q", "main")
    write_text(cmp_path, cmp_v2)
    commit_all(repo, "M1 main updates CMP-AUTH to v2")

    # 1. feat_unmod MUST FAIL (not falsely compare against main's v2) and NOT report DLT-2026-020 ready
    dr_unmod = detect_drift(repo, base_ref=m0_sha, head_ref="feat_unmod", uncommitted=False, eidos_dir=eidos_dir)
    assert dr_unmod.drift_detected is True
    assert dr_unmod.is_clean is False
    assert any("DLT-2026-010" in err and "no modification detected" in err for err in dr_unmod.validation_errors)
    assert all(item["id"] != "DLT-2026-020" for item in dr_unmod.ready_to_apply_deltas)

    # 2. feat_same MUST PASS (compares against M0 v1, not main's identical v2) AND report DLT-2026-021 ready
    dr_same = detect_drift(repo, base_ref=m0_sha, head_ref="feat_same", uncommitted=False, eidos_dir=eidos_dir)
    assert dr_same.drift_detected is False
    assert dr_same.is_clean is True
    assert dr_same.validation_errors == []
    assert any(item["id"] == "DLT-2026-021" for item in dr_same.ready_to_apply_deltas)

    # 3. feat_stale_base MUST FAIL after unreachable vcs.base_commit falls back to feat_stale_base/M0 (not HEAD M1)
    dr_stale = detect_drift(repo, base_ref=m0_sha, head_ref="feat_stale_base", uncommitted=False, eidos_dir=eidos_dir)
    assert dr_stale.drift_detected is True
    assert dr_stale.is_clean is False
    assert any("DLT-2026-012" in err and "no modification detected" in err for err in dr_stale.validation_errors)

    # 4. Direct unit check on _inspect_delta_git_creation with non-HEAD head_ref
    in_main, commit_main, _ = _inspect_delta_git_creation(
        repo, "eidos/deltas/dlt-2026-010.md", check_in_head=True, head_ref="HEAD"
    )
    in_feat, commit_feat, has_parent_feat = _inspect_delta_git_creation(
        repo, "eidos/deltas/dlt-2026-010.md", check_in_head=True, head_ref="feat_unmod"
    )
    assert in_main is False
    assert commit_main is None
    assert in_feat is True
    assert commit_feat is not None
    assert has_parent_feat is True

    # 5. Direct unit check on verify_delta_mutations and is_delta_ready_to_apply with head_ref + base_ref
    snap_dir = tmp_path / "manual_snap"
    snap_eidos = _write_eidos_with_domain(snap_dir)
    write_text(snap_eidos / "architecture" / "components" / "cmp-auth.md", cmp_v1)
    renamed_dlt = write_text(
        snap_eidos / "deltas" / "dlt-2026-099-renamed.md",
        _auth_delta("DLT-2026-099", "proposed"),
    )

    ok_v, _msg_v, rep_v = verify_delta_mutations(
        snap_eidos,
        str(renamed_dlt),
        git_repo_root=repo,
        snapshot_root=snap_dir,
        head_ref="feat_unmod",
        base_ref=m0_sha,
    )
    assert ok_v is False
    assert rep_v is not None and rep_v.mutations[0].status == "UNMODIFIED"
    assert (
        is_delta_ready_to_apply(
            snap_eidos,
            str(renamed_dlt),
            delta_status="proposed",
            git_repo_root=repo,
            snapshot_root=snap_dir,
            head_ref="feat_unmod",
            base_ref=m0_sha,
        )
        is None
    )


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_lexical_eidos_rel_path_and_delta_conflicts_on_nonexistent_targets(tmp_path: Path) -> None:
    """eidos/-prefixed, standard eidos-relative, and doc-relative ../ non-existent targets canonicalize identically."""
    eidos_dir = _write_eidos_with_domain(tmp_path)
    deltas_dir = eidos_dir / "deltas"
    deltas_dir.mkdir(parents=True, exist_ok=True)
    outside = tmp_path / "outside_f19"
    outside.mkdir()
    (eidos_dir / "sym_out").symlink_to(outside)

    dlt_anchor = deltas_dir / "dlt-2026-901.md"

    # 1. All three forms for a not-yet-created component spec canonicalize identically
    expected = "architecture/components/new-auth.md"
    assert _lexical_eidos_rel_path("eidos/architecture/components/new-auth.md", eidos_dir, dlt_anchor) == expected
    assert _lexical_eidos_rel_path("architecture/components/new-auth.md", eidos_dir, dlt_anchor) == expected
    assert _lexical_eidos_rel_path("../architecture/components/new-auth.md", eidos_dir, dlt_anchor) == expected
    assert _lexical_eidos_rel_path("./../architecture/components/new-auth.md", eidos_dir, dlt_anchor) == expected

    # 2. Other standard eidos top-level dirs & root specs canonicalize identically across all forms
    for top_dir in ("domains", "policies", "personas", "design", "deltas", "explorations", "memory"):
        rel = f"{top_dir}/new-item.md"
        assert _lexical_eidos_rel_path(f"eidos/{rel}", eidos_dir, dlt_anchor) == rel
        assert _lexical_eidos_rel_path(rel, eidos_dir, dlt_anchor) == rel
        assert _lexical_eidos_rel_path(f"../{rel}", eidos_dir, dlt_anchor) == rel

    for root_spec in ("system.md", "architecture.md"):
        assert _lexical_eidos_rel_path(root_spec, eidos_dir, dlt_anchor) == root_spec
        assert _lexical_eidos_rel_path(f"eidos/{root_spec}", eidos_dir, dlt_anchor) == root_spec
        assert _lexical_eidos_rel_path(f"../{root_spec}", eidos_dir, dlt_anchor) == root_spec

    # 3. Explicitly doc-relative paths and bare non-root filenames anchor at delta_file.parent
    assert _lexical_eidos_rel_path("./sibling-delta.md", eidos_dir, dlt_anchor) == "deltas/sibling-delta.md"
    assert _lexical_eidos_rel_path("sibling-delta.md", eidos_dir, dlt_anchor) == "deltas/sibling-delta.md"

    # 4. Containment & symlink rejection still hold
    assert _lexical_eidos_rel_path("../../outside.md", eidos_dir, dlt_anchor) is None
    assert _lexical_eidos_rel_path("eidos/../outside.md", eidos_dir, dlt_anchor) is None
    assert _lexical_eidos_rel_path("architecture/../../outside.md", eidos_dir, dlt_anchor) is None
    assert _lexical_eidos_rel_path("../sym_out/evil.md", eidos_dir, dlt_anchor) is None

    # 5. End-to-end detect_delta_conflicts on three active deltas targeting non-existent new-auth.md
    for dlt_id, target_str in (
        ("DLT-2026-901", "eidos/architecture/components/new-auth.md"),
        ("DLT-2026-902", "architecture/components/new-auth.md"),
        ("DLT-2026-903", "../architecture/components/new-auth.md"),
    ):
        write_text(
            deltas_dir / f"{dlt_id.lower()}.md",
            _delta_md(
                dlt_id,
                f"Add New Auth ({dlt_id})",
                f"  - operation: add\n    target: {target_str}\n    details: Create new auth component spec.\n",
                motivation="Introduce new auth component.",
            ),
        )

    report = detect_delta_conflicts(eidos_dir, include_blast_radius=False)
    assert report["has_direct_conflicts"] is True
    assert len(report["direct_target_conflicts"]) == 3
    assert {c["target"] for c in report["direct_target_conflicts"]} == {expected}
    assert {(c["delta_a"], c["delta_b"]) for c in report["direct_target_conflicts"]} == {
        ("DLT-2026-901", "DLT-2026-902"),
        ("DLT-2026-901", "DLT-2026-903"),
        ("DLT-2026-902", "DLT-2026-903"),
    }


def test_audit_tombstone_context_regex_and_metachar_id_isolation(tmp_path: Path) -> None:
    """ID-led context regexes match their ID while metacharacter ID patterns maintain strict ID isolation."""
    # 1. Direct unit checks covering ID-led context and metacharacter ID isolation edge cases
    assert (
        _tombstone_pattern_matches(r"CMP-OLD-1\s+deprecated", "CMP-OLD-1", "# CMP-OLD-1 deprecated CMP-OTHER") is True
    )
    assert (
        _tombstone_pattern_matches(r"CMP-OLD-1\s+deprecated", "CMP-OTHER", "# CMP-OLD-1 deprecated CMP-OTHER") is False
    )
    assert _tombstone_pattern_matches(r"CMP-OLD-1\s+deprecated", "CMP-OLD-1", "# CMP-OLD-1 active") is False

    assert (
        _tombstone_pattern_matches(r"CMP-OLD-1\.legacy", "CMP-OLD-1", "x = 'CMP-OLD-1.legacy'; y = 'CMP-OTHER'") is True
    )
    assert (
        _tombstone_pattern_matches(r"CMP-OLD-1\.legacy", "CMP-OTHER", "x = 'CMP-OLD-1.legacy'; y = 'CMP-OTHER'")
        is False
    )

    assert _tombstone_pattern_matches(r"CMP-OLD-1:retired", "CMP-OLD-1", "# CMP-OLD-1:retired CMP-OTHER") is True
    assert _tombstone_pattern_matches(r"CMP-OLD-1:retired", "CMP-OTHER", "# CMP-OLD-1:retired CMP-OTHER") is False

    assert _tombstone_pattern_matches(r"CMP-OLD-1\(removed\)", "CMP-OLD-1", "# CMP-OLD-1(removed) CMP-OTHER") is True
    assert _tombstone_pattern_matches(r"CMP-OLD-1\(removed\)", "CMP-OTHER", "# CMP-OLD-1(removed) CMP-OTHER") is False

    assert _tombstone_pattern_matches(r"CMP-OLD-1.*", "CMP-OLD-1", "# CMP-OLD-1 deprecated CMP-OTHER") is True
    assert _tombstone_pattern_matches(r"CMP-OLD-1.*", "CMP-OTHER", "# CMP-OLD-1 deprecated CMP-OTHER") is False

    assert _tombstone_pattern_matches(r"CMP-\d+", "CMP-123", "refs = ['CMP-123', 'CMP-SECRET']") is True
    assert _tombstone_pattern_matches(r"CMP-\d+", "CMP-SECRET", "refs = ['CMP-123', 'CMP-SECRET']") is False
    assert _tombstone_pattern_matches(r"CMP-\d+", "CMP-123-EXTRA", "refs = ['CMP-123', 'CMP-123-EXTRA']") is False

    assert (
        _tombstone_pattern_matches(r"CMP-(?:OLD|LEGACY)-AUTH", "CMP-OLD-AUTH", "refs = ['CMP-OLD-AUTH', 'CMP-SECRET']")
        is True
    )
    assert (
        _tombstone_pattern_matches(
            r"CMP-(?:OLD|LEGACY)-AUTH", "CMP-LEGACY-AUTH", "refs = ['CMP-LEGACY-AUTH', 'CMP-SECRET']"
        )
        is True
    )
    assert (
        _tombstone_pattern_matches(r"CMP-(?:OLD|LEGACY)-AUTH", "CMP-SECRET", "refs = ['CMP-OLD-AUTH', 'CMP-SECRET']")
        is False
    )

    assert (
        _tombstone_pattern_matches(r"(?:CNT|CMP)-LEGACY", "CNT-LEGACY", "refs = ['CNT-LEGACY', 'CMP-SECRET']") is True
    )
    assert (
        _tombstone_pattern_matches(r"(?:CNT|CMP)-LEGACY", "CMP-LEGACY", "refs = ['CMP-LEGACY', 'CMP-SECRET']") is True
    )
    assert (
        _tombstone_pattern_matches(r"(?:CNT|CMP)-LEGACY", "CMP-SECRET", "refs = ['CMP-LEGACY', 'CMP-SECRET']") is False
    )

    assert _tombstone_pattern_matches(r"\bCMP-\d+\b", "CMP-123", "refs = ['CMP-123', 'CMP-SECRET']") is True
    assert _tombstone_pattern_matches(r"\bCMP-\d+\b", "CMP-SECRET", "refs = ['CMP-123', 'CMP-SECRET']") is False

    assert _tombstone_pattern_matches(r"#.*CMP-\d+.*", "CMP-123", "# note CMP-123 and CMP-456 and CMP-SECRET") is True
    assert _tombstone_pattern_matches(r"#.*CMP-\d+.*", "CMP-456", "# note CMP-123 and CMP-456 and CMP-SECRET") is True
    assert (
        _tombstone_pattern_matches(r"#.*CMP-\d+.*", "CMP-SECRET", "# note CMP-123 and CMP-456 and CMP-SECRET") is False
    )

    # 2. End-to-end AuditEngine.audit_delta verification
    eidos_dir = tmp_path / "eidos"
    write_text(
        eidos_dir / "deltas" / "dlt-2026-910.md",
        _delta_md(
            "DLT-2026-910",
            "Tombstone Regex Isolation",
            "  - operation: remove\n"
            "    target: CMP-OLD-1\n"
            "  - operation: remove\n"
            "    target: CMP-OTHER\n"
            "  - operation: remove\n"
            "    target: CMP-123\n"
            "  - operation: remove\n"
            "    target: CMP-OLD-AUTH\n"
            "  - operation: remove\n"
            "    target: CNT-LEGACY\n"
            "  - operation: remove\n"
            "    target: CMP-LEGACY\n"
            "  - operation: remove\n"
            "    target: CMP-SECRET\n",
            kind="enabler",
            motivation="Retire multiple legacy components.",
            tombstone_yaml=(
                "tombstone:\n"
                "  allowed_reasons:\n"
                '    - path: "src/ctx_space.py"\n'
                '      pattern: "CMP-OLD-1\\\\s+deprecated"\n'
                '      reason: "ID-led whitespace context"\n'
                '    - path: "src/ctx_dot.py"\n'
                '      pattern: "CMP-OLD-1\\\\.legacy"\n'
                '      reason: "ID-led escaped dot context"\n'
                '    - path: "src/ctx_colon.py"\n'
                '      pattern: "CMP-OLD-1:retired"\n'
                '      reason: "ID-led colon context"\n'
                '    - path: "src/ctx_paren.py"\n'
                '      pattern: "CMP-OLD-1\\\\(removed\\\\)"\n'
                '      reason: "ID-led paren context"\n'
                '    - path: "src/ctx_wild.py"\n'
                '      pattern: "CMP-OLD-1.*"\n'
                '      reason: "ID-led wildcard"\n'
                '    - path: "src/meta_digits.py"\n'
                '      pattern: "CMP-\\\\d+"\n'
                '      reason: "Numeric CMP pattern"\n'
                '    - path: "src/meta_group.py"\n'
                '      pattern: "CMP-(?:OLD|LEGACY)-AUTH"\n'
                '      reason: "Grouped suffix pattern"\n'
                '    - path: "src/meta_prefix_alt.py"\n'
                '      pattern: "(?:CNT|CMP)-LEGACY"\n'
                '      reason: "Prefix alternation pattern"\n'
            ),
        ),
    )

    src_dir = tmp_path / "src"
    write_text(src_dir / "ctx_space.py", "# CMP-OLD-1 deprecated CMP-OTHER\n")
    write_text(src_dir / "ctx_dot.py", "x = 'CMP-OLD-1.legacy'; y = 'CMP-OTHER'\n")
    write_text(src_dir / "ctx_colon.py", "# CMP-OLD-1:retired CMP-OTHER\n")
    write_text(src_dir / "ctx_paren.py", "# CMP-OLD-1(removed) CMP-OTHER\n")
    write_text(src_dir / "ctx_wild.py", "# CMP-OLD-1 deprecated CMP-OTHER\n")
    write_text(src_dir / "meta_digits.py", "refs = ['CMP-123', 'CMP-SECRET']\n")
    write_text(src_dir / "meta_group.py", "refs = ['CMP-OLD-AUTH', 'CMP-SECRET']\n")
    write_text(src_dir / "meta_prefix_alt.py", "refs = ['CNT-LEGACY', 'CMP-LEGACY', 'CMP-SECRET']\n")

    res = AuditEngine(repo_root=tmp_path, eidos_dir=eidos_dir).audit_delta("DLT-2026-910")
    approved_by_file: dict[str, set[str]] = {}
    for f in res.approved_findings:
        if f.classification == "tombstone_exempt":
            approved_by_file.setdefault(f.file_path, set()).add(f.matched_term)
    unack_by_file: dict[str, set[str]] = {}
    for f in res.unacknowledged_findings:
        unack_by_file.setdefault(f.file_path, set()).add(f.matched_term)

    for ctx_file in (
        "src/ctx_space.py",
        "src/ctx_dot.py",
        "src/ctx_colon.py",
        "src/ctx_paren.py",
        "src/ctx_wild.py",
    ):
        assert approved_by_file.get(ctx_file) == {"CMP-OLD-1"}, f"{ctx_file}: {approved_by_file.get(ctx_file)}"
        assert unack_by_file.get(ctx_file) == {"CMP-OTHER"}, f"{ctx_file}: {unack_by_file.get(ctx_file)}"

    assert approved_by_file.get("src/meta_digits.py") == {"CMP-123"}
    assert unack_by_file.get("src/meta_digits.py") == {"CMP-SECRET"}

    assert approved_by_file.get("src/meta_group.py") == {"CMP-OLD-AUTH"}
    assert unack_by_file.get("src/meta_group.py") == {"CMP-SECRET"}

    assert approved_by_file.get("src/meta_prefix_alt.py") == {"CNT-LEGACY", "CMP-LEGACY"}
    assert unack_by_file.get("src/meta_prefix_alt.py") == {"CMP-SECRET"}


def test_contract_target_mapped_and_partial_route_dir_discovery(tmp_path: Path) -> None:
    """Partial coverage of a route directory must NOT hide unmapped sibling HTTP route files."""
    # 1. Unit tests on _is_contract_target_mapped
    members = ["src/routers/payments.py", "src/routers/users.py"]
    assert _is_contract_target_mapped("src/routers", members, ["src/routers/users.py"]) is False
    assert (
        _is_contract_target_mapped("src/routers", members, ["src/routers/users.py", "src/routers/payments.py"]) is True
    )
    assert _is_contract_target_mapped("src/routers", members, ["src/routers"]) is True
    assert _is_contract_target_mapped("src/routers", members, ["src/routers/"]) is True
    assert _is_contract_target_mapped("src/routers", members, ["src/routers/**"]) is True
    assert _is_contract_target_mapped("src/routers", members, ["src/routers/*.py"]) is True
    assert _is_contract_target_mapped("src/routers", [*members, "src/routers/admin.ts"], ["src/routers/*.py"]) is False
    assert _is_contract_target_mapped("src/routers", members, ["src"]) is True
    assert _is_contract_target_mapped("src/routers", members, ["."]) is True
    assert _is_contract_target_mapped("src/routers", members, ["src/router"]) is False
    assert _is_contract_target_mapped("src/routers", [], ["src/routers/users.py"]) is False
    assert _is_contract_target_mapped("admin.py", ["admin.py", "app.py"], ["admin.py"]) is False

    # 2. End-to-end discover_repository_blueprint with partial CTR-* coverage & partial OpenAPI coverage
    repo = tmp_path / "partial_routes_repo"
    init_repository(repo, title="Partial Routes Repo")
    eidos_dir = repo / "eidos"

    # 2a. Directory src/routers/ with users.py (mapped by CTR-USERS-HTTP) and payments.py (UNMAPPED)
    write_text(
        repo / "src" / "routers" / "users.py",
        'from fastapi import APIRouter\nrouter = APIRouter()\n@router.get("/users")\ndef list_users():\n    return []\n',
    )
    write_text(
        repo / "src" / "routers" / "payments.py",
        "from fastapi import APIRouter\nrouter = APIRouter()\n"
        '@router.get("/payments")\ndef list_payments():\n    return []\n'
        '@router.post("/payments")\ndef create_payment():\n    return {}\n',
    )

    ctr_users = create_spec(eidos_dir, "contract", "CTR-USERS-HTTP", "Users HTTP Contract")
    d_users = parse_spec_file(ctr_users)
    d_users.frontmatter["status"] = "active"
    d_users.frontmatter["protocol"] = "rest_http"
    d_users.frontmatter["specification_file"] = "src/routers/users.py"
    write_text(ctr_users, dump_spec_document(d_users.frontmatter, d_users.body))

    # 2b. Directory src/api_routes/ with public.py (covered by OpenAPI component) and internal.py (UNMAPPED)
    write_text(
        repo / "src" / "api_routes" / "public.py",
        'from fastapi import APIRouter\nrouter = APIRouter()\n@router.get("/public")\ndef pub():\n    return {}\n',
    )
    write_text(
        repo / "src" / "api_routes" / "internal.py",
        'from fastapi import APIRouter\nrouter = APIRouter()\n@router.post("/internal")\ndef intern():\n    return {}\n',
    )
    write_text(repo / "contracts" / "public-openapi.yaml", "openapi: 3.1.0\n")
    ctr_oapi = create_spec(eidos_dir, "contract", "CTR-PUBLIC-OPENAPI", "Public OpenAPI")
    d_oapi = parse_spec_file(ctr_oapi)
    d_oapi.frontmatter["status"] = "active"
    d_oapi.frontmatter["protocol"] = "openapi"
    d_oapi.frontmatter["specification_file"] = "contracts/public-openapi.yaml"
    write_text(ctr_oapi, dump_spec_document(d_oapi.frontmatter, d_oapi.body))

    cnt_pub = create_spec(eidos_dir, "container", "CNT-PUBLIC", "Public Container")
    d_cnt = parse_spec_file(cnt_pub)
    d_cnt.frontmatter["status"] = "active"
    d_cnt.frontmatter["source_path"] = "src/api_routes/public.py"
    d_cnt.frontmatter["contracts"] = {"provides": ["CTR-PUBLIC-OPENAPI"], "consumes": []}
    write_text(cnt_pub, dump_spec_document(d_cnt.frontmatter, d_cnt.body))

    bp = discover_repository_blueprint(repo_root=repo, eidos_dir=eidos_dir)
    rest_by_path = {c["specification_file"]: c for c in bp["contracts"] if c["protocol"] == "rest_http"}

    # src/routers must NOT collapse into a falsely-mapped directory; payments.py must surface as unmapped
    assert "src/routers" not in rest_by_path
    assert "src/routers/payments.py" in rest_by_path
    assert rest_by_path["src/routers/payments.py"]["already_mapped"] is False
    assert rest_by_path["src/routers/payments.py"]["route_count"] == 2
    assert "src/routers/users.py" in rest_by_path
    assert rest_by_path["src/routers/users.py"]["already_mapped"] is True
    assert rest_by_path["src/routers/users.py"]["route_count"] == 1

    # Partial OpenAPI: public.py is omitted (covered by OpenAPI), internal.py surfaces as unmapped
    assert "src/api_routes" not in rest_by_path
    assert "src/api_routes/public.py" not in rest_by_path
    assert "src/api_routes/internal.py" in rest_by_path
    assert rest_by_path["src/api_routes/internal.py"]["already_mapped"] is False
    assert rest_by_path["src/api_routes/internal.py"]["route_count"] == 1

    # Full unmapped count: payments.py + internal.py = 2 (public-openapi.yaml is mapped by CTR-PUBLIC-OPENAPI)
    assert bp["summary"]["contracts_unmapped"] == 2


# ===========================================================================
# Section 8: Memory Symlink Guards & Monorepo Memory Resolution / Freshness
# ===========================================================================


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_memory_write_dirs_symlink_guards_and_host_roots(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Relative ./tmp|./var|./etc symlinks are rejected; symlinked HOME/TMPDIR/cwd succeed."""
    # 1. Relative ./tmp/eidos, ./var/eidos, ./etc/eidos with symlinked parent MUST be rejected
    outside = tmp_path / "outside_mem"
    _write_eidos_with_domain(outside)
    ws = tmp_path / "rel_ws"
    ws.mkdir()
    for name in ("tmp", "var", "etc"):
        (ws / name).symlink_to(outside)

    monkeypatch.chdir(ws)
    for name in ("tmp", "var", "etc"):
        rel_eidos = Path(name) / "eidos"
        with pytest.raises(ValueError, match="symbolic link"):
            _check_memory_write_dirs_not_symlink(rel_eidos)
        with pytest.raises(ValueError, match="symbolic link"):
            add_memory(
                rel_eidos,
                title=f"Escape via {name}",
                category="feedback",
                guidance="Must not write outside workspace.",
                use_semantic=False,
                today=date(2026, 12, 1),
            )
    assert not (outside / "eidos" / "memory").exists()

    # 2. Symlinked $HOME (non-git project) succeeds for add/update/archive
    real_home = tmp_path / "real_home"
    sym_home = tmp_path / "sym_home"
    real_home.mkdir()
    sym_home.symlink_to(real_home)
    _write_eidos_with_domain(real_home / "proj_nogit")
    with monkeypatch.context() as mp:
        mp.setenv("HOME", str(sym_home))
        eidos_home = sym_home / "proj_nogit" / "eidos"
        added = add_memory(
            eidos_home,
            title="Home symlink memory",
            category="feedback",
            guidance="Works under symlinked HOME.",
            use_semantic=False,
            today=date(2026, 12, 1),
        )
        assert added["id"].startswith("MEM-")
        updated = update_memory(
            eidos_home,
            added["id"],
            guidance="Updated guidance under symlinked HOME.",
            use_semantic=False,
            today=date(2026, 12, 2),
        )
        assert updated["id"] == added["id"]
        archived = archive_memory(
            eidos_home,
            added["id"],
            reason="Done testing symlinked HOME.",
        )
        assert archived["status"] == "archived"

    # 3. Symlinked $TMPDIR (non-git project) succeeds
    real_tmp = tmp_path / "real_tmp"
    sym_tmp = tmp_path / "sym_tmp"
    real_tmp.mkdir()
    sym_tmp.symlink_to(real_tmp)
    _write_eidos_with_domain(real_tmp / "proj_tmp")
    with monkeypatch.context() as mp:
        mp.setenv("TMPDIR", str(sym_tmp))
        mp.setattr(tempfile, "tempdir", None)
        added_tmp = add_memory(
            sym_tmp / "proj_tmp" / "eidos",
            title="TMPDIR symlink memory",
            category="project",
            guidance="Works under symlinked TMPDIR.",
            use_semantic=False,
            today=date(2026, 12, 1),
        )
        assert added_tmp["id"].startswith("MEM-")

    # 4. Symlinked cwd (both Path.cwd() and chdir+$PWD) succeeds, while internal symlink inside cwd fails
    real_proj = tmp_path / "real_proj"
    sym_proj = tmp_path / "sym_proj"
    real_proj.mkdir()
    sym_proj.symlink_to(real_proj)
    _write_eidos_with_domain(real_proj)
    (real_proj / "evil_sub").symlink_to(outside)

    with monkeypatch.context() as mp:
        mp.setattr(Path, "cwd", classmethod(lambda cls: sym_proj))
        added_cwd = add_memory(
            sym_proj / "eidos",
            title="CWD symlink memory",
            category="reference",
            guidance="Works under symlinked cwd.",
            use_semantic=False,
            today=date(2026, 12, 1),
        )
        assert added_cwd["id"].startswith("MEM-")
        with pytest.raises(ValueError, match="symbolic link"):
            _check_memory_write_dirs_not_symlink(sym_proj / "evil_sub" / "eidos")

    with monkeypatch.context() as mp:
        mp.chdir(sym_proj)
        mp.setenv("PWD", str(sym_proj))
        _check_memory_write_dirs_not_symlink(sym_proj / "eidos")
        with pytest.raises(ValueError, match="symbolic link"):
            _check_memory_write_dirs_not_symlink(sym_proj / "evil_sub" / "eidos")


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_memory_write_dirs_rejects_nonexistent_parent_traversal_symlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_check_memory_write_dirs_not_symlink blocks <nonexistent>/../<symlink> traversal before mkdir."""
    outside = tmp_path / "outside_f1"
    _write_eidos_with_domain(outside)

    ws = tmp_path / "ws_f1"
    ws.mkdir()
    real_eidos = _write_eidos_with_domain(ws / "real_eidos", direct=True)
    (ws / "tmp").symlink_to(outside)
    (ws / "eidos").symlink_to(outside / "eidos")
    (ws / "sym_dir").symlink_to(outside)

    monkeypatch.chdir(ws)

    # 1. nonexist/../tmp/eidos (both relative and absolute) MUST be rejected and MUST NOT create nonexist/
    for bad_path in (
        Path("nonexist/../tmp/eidos"),
        ws / "nonexist" / ".." / "tmp" / "eidos",
        Path("a/b/../../tmp/eidos"),
        Path("nonexist/../eidos"),
        Path("sym_dir/../real_eidos"),
        Path("nonexist/../sym_dir/../real_eidos"),
    ):
        with pytest.raises(ValueError, match="symbolic link"):
            _check_memory_write_dirs_not_symlink(bad_path)
        with pytest.raises(ValueError, match="symbolic link"):
            add_memory(
                bad_path,
                title="Traversal escape attempt",
                category="feedback",
                guidance="Must not traverse symlink via nonexistent parent.",
                use_semantic=False,
                today=date(2026, 12, 9),
            )
    assert not (ws / "nonexist").exists()
    assert not (ws / "a").exists()
    assert not (outside / "eidos" / "memory").exists()

    # 2. nonexist/../real_eidos when real_eidos/memory or real_eidos/memory/archive is a symlink
    outside_mem = tmp_path / "outside_mem_dir"
    outside_mem.mkdir()
    (real_eidos / "memory").symlink_to(outside_mem)
    with pytest.raises(ValueError, match="symlink"):
        _check_memory_write_dirs_not_symlink(Path("nonexist/../real_eidos"))
    (real_eidos / "memory").unlink()

    (real_eidos / "memory").mkdir()
    (real_eidos / "memory" / "archive").symlink_to(outside_mem)
    with pytest.raises(ValueError, match="symlink"):
        _check_memory_write_dirs_not_symlink(Path("nonexist/../real_eidos"))
    (real_eidos / "memory" / "archive").unlink()

    # 3. Positive control: legitimate '..' under symlinked $HOME with no internal symlinks still succeeds
    real_home = tmp_path / "real_home_f1"
    sym_home = tmp_path / "sym_home_f1"
    real_home.mkdir()
    sym_home.symlink_to(real_home)
    _write_eidos_with_domain(real_home / "proj")
    (real_home / "proj" / "sub").mkdir()
    with monkeypatch.context() as mp:
        mp.setenv("HOME", str(sym_home))
        _check_memory_write_dirs_not_symlink(sym_home / "proj" / "sub" / ".." / "eidos")


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_find_memory_monorepo_relative_path_and_containment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """find_memory_by_id_or_path prioritizes target subproject eidos_dir over CWD while preserving security."""
    monorepo = tmp_path / "monorepo"
    root_eidos = _write_eidos_with_domain(monorepo)
    api_eidos = _write_eidos_with_domain(monorepo / "apps" / "api")

    # Same-named memories exist in BOTH root eidos/memory/ and apps/api/eidos/memory/
    root_mem = _write_memory_doc(root_eidos / "memory" / "mem-shared-1111.md", "MEM-SHARED-1111", "Root Shared Memory")
    api_mem = _write_memory_doc(api_eidos / "memory" / "mem-shared-1111.md", "MEM-SHARED-1111", "API Shared Memory")

    # Root-only memory that does NOT exist in apps/api
    root_only_mem = _write_memory_doc(
        root_eidos / "memory" / "mem-root-only-2222.md", "MEM-ROOT-ONLY-2222", "Root Only Memory"
    )

    # Same-named archived memories in BOTH root and subproject
    _write_memory_doc(root_eidos / "memory" / "archive" / "mem-old-3333.md", "MEM-OLD-3333", "Root Archived Memory")
    api_arch = _write_memory_doc(
        api_eidos / "memory" / "archive" / "mem-old-3333.md", "MEM-OLD-3333", "API Archived Memory"
    )

    # Run from monorepo root (simulating `eidos memory show -p apps/api/eidos ...`)
    monkeypatch.chdir(monorepo)

    assert find_memory_by_id_or_path(api_eidos, "eidos/memory/mem-shared-1111.md") == api_mem.resolve()
    assert find_memory_by_id_or_path(api_eidos, "memory/mem-shared-1111.md") == api_mem.resolve()
    assert find_memory_by_id_or_path(api_eidos, "mem-shared-1111.md") == api_mem.resolve()
    # CWD-relative full monorepo path still works as fallback when contained in api_eidos/memory
    assert find_memory_by_id_or_path(api_eidos, "apps/api/eidos/memory/mem-shared-1111.md") == api_mem.resolve()

    # Archived subproject resolution respects include_archived flag
    assert (
        find_memory_by_id_or_path(api_eidos, "eidos/memory/archive/mem-old-3333.md", include_archived=True)
        == api_arch.resolve()
    )
    with pytest.raises(ValueError, match="archived"):
        find_memory_by_id_or_path(api_eidos, "eidos/memory/archive/mem-old-3333.md", include_archived=False)

    # Root-only memory queried against api_eidos MUST be rejected (not leaked from CWD)
    with pytest.raises(ValueError, match="not 'agent/memory'"):
        find_memory_by_id_or_path(api_eidos, "eidos/memory/mem-root-only-2222.md")

    # Path traversal and absolute outside paths MUST still be rejected
    with pytest.raises(ValueError, match="not 'agent/memory'"):
        find_memory_by_id_or_path(api_eidos, "../system.md")
    with pytest.raises(ValueError, match="not 'agent/memory'"):
        find_memory_by_id_or_path(api_eidos, str(root_mem))

    # Symlink inside apps/api/eidos/memory/ MUST still be rejected
    sym_mem = api_eidos / "memory" / "mem-sym-4444.md"
    sym_mem.symlink_to(root_only_mem)
    with pytest.raises(ValueError, match="symlink"):
        find_memory_by_id_or_path(api_eidos, "eidos/memory/mem-sym-4444.md")
    with pytest.raises(ValueError, match="symlink"):
        find_memory_by_id_or_path(api_eidos, "mem-sym-4444.md")
    with pytest.raises(ValueError, match="symlink"):
        find_memory_by_id_or_path(api_eidos, "apps/api/eidos/memory/mem-sym-4444.md")
    sym_mem.unlink()


def test_monorepo_subproject_memory_freshness_and_squash_merge_snapshots(tmp_path: Path) -> None:
    """Monorepo subproject memory freshness prefixes Git pathspecs and resolves squash-merge baselines in snapshots."""
    mono = init_git_repo(tmp_path / "mono_b13")
    sub = mono / "services" / "api"
    write_text(sub / "src" / "handler.py", "def handle() -> int:\n    return 0\n")
    write_text(sub / "src" / "[id]" / "route.ts", "export const v = 0;\n")
    write_minimal_eidos(sub, system_id="SYS-API", title="API", include_arch=False)
    base_sha = commit_all(mono, "initial commit")

    fm_direct = {
        "id": "MEM-API-HANDLER",
        "status": "active",
        "targets": {"paths": ["src/handler.py"]},
        "verified_commit": base_sha,
        "verified_at": "2026-12-01",
    }
    fm_glob_and_bracket = {
        "id": "MEM-API-GLOB",
        "status": "active",
        "targets": {"paths": ["src/**/*.py", "src/[id]/route.ts"]},
        "verified_commit": base_sha,
        "verified_at": "2026-12-01",
    }

    # 22 commits touching services/api/src/handler.py
    for i in range(1, 23):
        write_text(sub / "src" / "handler.py", f"def handle() -> int:\n    return {i}\n")
        commit_all(mono, f"update handler {i}")

    # Direct without git_repo_root AND with git_repo_root=mono must both report stale (22 commits)
    f_no_gr, r_no_gr = evaluate_memory_freshness(sub, fm_direct, set(), eidos_dir=sub / "eidos")
    f_with_gr, r_with_gr = evaluate_memory_freshness(sub, fm_direct, set(), eidos_dir=sub / "eidos", git_repo_root=mono)
    assert f_no_gr == "stale" and "22 commits" in r_no_gr
    assert f_with_gr == "stale" and "22 commits" in r_with_gr

    # Glob and literal-bracket pathspecs are also prefixed cleanly under git_repo_root=mono
    f_glob, r_glob = evaluate_memory_freshness(
        sub, fm_glob_and_bracket, set(), eidos_dir=sub / "eidos", git_repo_root=mono
    )
    assert f_glob == "stale" and "22 commits" in r_glob

    # Batch API also resolves accurately with git_repo_root=mono
    batch = resolve_memory_freshness_batch(
        sub,
        [("MEM-API-HANDLER", fm_direct)],
        set(),
        eidos_dir=sub / "eidos",
        git_repo_root=mono,
    )
    assert batch["MEM-API-HANDLER"][0] == "stale"
    assert "22 commits" in batch["MEM-API-HANDLER"][1]

    # Squash-merged memory in services/api/eidos/memory/ evaluated from an isolated snapshot directory
    ephemeral_sha = "1" * 40  # unreachable branch SHA recorded before squash merge
    write_text(
        sub / "eidos" / "memory" / "mem-squash.md",
        f"---\n"
        f"type: agent/memory\n"
        f"id: MEM-SQUASH-API\n"
        f"title: Squash memory\n"
        f"status: active\n"
        f"category: gotcha\n"
        f"summary: Watch handler retries\n"
        f"targets:\n"
        f"  paths:\n"
        f"    - src/handler.py\n"
        f"verified_commit: {ephemeral_sha}\n"
        f'verified_at: "2026-12-01"\n'
        f"---\n"
        f"# Memory: Squash memory\n",
    )
    squash_sha = commit_all(mono, "squash-merge memory PR")

    # 3 commits after squash merge (< threshold 20 -> fresh, and >= threshold 2 -> stale)
    for j in range(1, 4):
        write_text(sub / "src" / "handler.py", f"def handle() -> int:\n    return {100 + j}\n")
        commit_all(mono, f"post-squash edit {j}")

    squash_fm = {
        "id": "MEM-SQUASH-API",
        "status": "active",
        "targets": {"paths": ["src/handler.py"]},
        "verified_commit": ephemeral_sha,
        "verified_at": "2026-12-01",
    }

    # Materialize external snapshot dir outside mono
    snap = tmp_path / "external_snap"
    shutil.copytree(sub, snap)

    # 1. detect_drift snapshot mode: repo_root=snap, eidos_dir=snap/eidos, git_repo_root=sub
    f_s1, r_s1 = evaluate_memory_freshness(
        snap, squash_fm, set(), eidos_dir=snap / "eidos", git_repo_root=sub, commit_drift_threshold=20
    )
    assert f_s1 == "fresh"
    assert f"3 commit(s) on target path(s) since {squash_sha[:7]}" in r_s1

    # 2. repo_root=snap, eidos_dir=sub/eidos, git_repo_root=mono
    f_s2, r_s2 = evaluate_memory_freshness(
        snap, squash_fm, set(), eidos_dir=sub / "eidos", git_repo_root=mono, commit_drift_threshold=2
    )
    assert f_s2 == "stale"
    assert f"3 commits modified target path(s) since {squash_sha[:7]}" in r_s2

    # 3. repo_root=snap, eidos_dir=snap/eidos, git_repo_root=mono (inferred subproject prefix via glob fallback)
    f_s3, r_s3 = evaluate_memory_freshness(
        snap, squash_fm, set(), eidos_dir=snap / "eidos", git_repo_root=mono, commit_drift_threshold=2
    )
    assert f_s3 == "stale"
    assert f"3 commits modified target path(s) since {squash_sha[:7]}" in r_s3

    # Direct helper checks
    assert (
        _resolve_squash_merge_baseline(mono, snap, snap / "eidos", ephemeral_sha, "HEAD", is_external_snapshot=True)
        == squash_sha
    )
    assert _prefix_git_pathspec(":(literal)src/[id]/a.ts", "services/api") == ":(literal)services/api/src/[id]/a.ts"
    assert _prefix_git_pathspec(":(glob)src/**/*.py", "packages/[v2]") == ":(glob)packages/[[]v2[]]/src/**/*.py"
    assert _prefix_git_pathspec("src/a.py", "") == "src/a.py"
    assert _resolve_git_context_and_prefix(sub, sub / "eidos", mono) == (mono.resolve(), "services/api", False)


# ===========================================================================
# Section 9: Monorepo Subproject Discovery, Drift JSON, Root Globs & Submodules
# ===========================================================================


def test_two_level_nested_monorepo_subproject_drift_uncommitted_and_range(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch, cli_runner: Any
) -> None:
    """2+-level nested monorepo subprojects are discovered and routed cleanly in uncommitted and commit-range modes."""
    clear_subproject_roots_cache()

    app_root = git_repo / "packages" / "app"
    sub_root = app_root / "sub"
    leaf_root = sub_root / "leaf"
    _init_minimal_subproject(app_root, sys_id="SYS-APP", cnt_id="CNT-APP", cmp_id="CMP-APP")
    _init_minimal_subproject(sub_root, sys_id="SYS-SUB", cnt_id="CNT-SUB", cmp_id="CMP-SUB")
    _init_minimal_subproject(leaf_root, sys_id="SYS-LEAF", cnt_id="CNT-LEAF", cmp_id="CMP-LEAF")
    c0 = commit_all(git_repo, "init 3-level nested monorepo")

    # Non-recursive discovery stays direct-child-only for exclusion prefixes; recursive sees all depths
    assert discover_nested_subproject_roots(git_repo) == [app_root.resolve()]
    assert discover_nested_subproject_prefixes(git_repo) == ("packages/app/",)
    assert discover_nested_subproject_roots(git_repo, recursive=True) == [
        app_root.resolve(),
        sub_root.resolve(),
        leaf_root.resolve(),
    ]
    # Calling non-recursive again hits its independent cache entry without contamination
    assert discover_nested_subproject_roots(git_repo) == [app_root.resolve()]
    assert discover_workspace_eidos_dirs(git_repo) == [
        app_root.resolve() / "eidos",
        sub_root.resolve() / "eidos",
        leaf_root.resolve() / "eidos",
    ]

    # Rootless monorepo require_cli_eidos_dir surfaces nested subprojects
    monkeypatch.chdir(git_repo)
    with pytest.raises(typer.Exit):
        require_cli_eidos_dir(None, json_output=False)

    # 1. Uncommitted structural edit in 2-level nested subproject (packages/app/sub/src/api.py)
    write_text(sub_root / "src" / "api.py", "def compute(x: int, y: int) -> int:\n    return x + y\n")
    assert resolve_uncommitted_workspace_eidos_dirs(git_repo) == [sub_root.resolve() / "eidos"]

    res_unc = cli_runner.invoke(cli_app, ["drift", "--uncommitted", "--json"])
    assert res_unc.exit_code == 1, res_unc.output
    data_unc = json.loads(res_unc.output)
    assert data_unc["is_clean"] is False
    assert data_unc["drift_detected"] is True
    assert data_unc["code_files"] == ["src/api.py"]
    assert data_unc["eidos_dir"] == "packages/app/sub/eidos"

    # 2. Commit-range structural edit in 2-level nested subproject (c0..c1)
    c1 = commit_all(git_repo, "breaking change in nested sub")

    assert resolve_git_diff_workspace_eidos_dirs(git_repo, base_ref=c0, head_ref=c1, uncommitted=False) == [
        sub_root.resolve() / "eidos"
    ]
    res_rng = cli_runner.invoke(cli_app, ["drift", "--base", c0, "--head", c1, "--json"])
    assert res_rng.exit_code == 1, res_rng.output
    data_rng = json.loads(res_rng.output)
    assert data_rng["is_clean"] is False
    assert data_rng["drift_detected"] is True
    assert data_rng["code_files"] == ["src/api.py"]
    assert data_rng["eidos_dir"] == "packages/app/sub/eidos"

    # 3. 3-level nested longest-prefix routing (packages/app/sub/leaf/src/api.py)
    write_text(leaf_root / "src" / "api.py", "def compute(x: int, z: str) -> str:\n    return f'{x}:{z}'\n")
    assert resolve_uncommitted_workspace_eidos_dirs(git_repo) == [leaf_root.resolve() / "eidos"]


def test_monorepo_commit_range_discovers_subprojects_from_head_ref(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cli_runner: Any
) -> None:
    """Monorepo commit-range routing discovers subprojects from the head_ref tree even when absent in working tree."""
    clear_subproject_roots_cache()
    mono = init_git_repo(tmp_path / "mono_b10")

    # c1: root eidos (with subprojects_exclude) + pkg_a + packages/app
    write_minimal_eidos(mono, system_id="SYS-ROOT", title="Root", include_arch=False)
    write_text(mono / "eidos" / "eidos.yaml", "workspace:\n  subprojects_exclude:\n    - ignored_pkg/**\n")
    _init_minimal_subproject(mono / "pkg_a", sys_id="SYS-A", cnt_id="CNT-A", cmp_id="CMP-A")
    _init_minimal_subproject(mono / "packages" / "app", sys_id="SYS-APP", cnt_id="CNT-APP", cmp_id="CMP-APP")
    c1 = commit_all(mono, "c1 initial")

    # c2: add pkg_b, excluded ignored_pkg, 2-level nested packages/app/sub, frontmatter-only custom_pkg,
    #     plus skip_dirs (docs/eidos/system.md), a symlink (120000), and extra top-level md in confirmed pkg_b/eidos
    _init_minimal_subproject(
        mono / "pkg_b",
        sys_id="SYS-B",
        cnt_id="CNT-B",
        cmp_id="CMP-B",
        code_rel="src/b.py",
        code_body="def compute(x: int) -> int:\n    return x * 2\n",
    )
    write_text(mono / "pkg_b" / "eidos" / "extra.md", "# Notes\n")
    _init_minimal_subproject(mono / "ignored_pkg", sys_id="SYS-IGN", cnt_id="CNT-IGN", cmp_id="CMP-IGN")
    _init_minimal_subproject(
        mono / "packages" / "app" / "sub", sys_id="SYS-APPSUB", cnt_id="CNT-APPSUB", cmp_id="CMP-APPSUB"
    )
    write_text(
        mono / "custom_pkg" / "eidos" / "custom.md",
        "---\ntype: product/system\nid: SYS-CUSTOM\ntitle: Custom\nstatus: active\narchetypes:\n  - library\n---\n# Custom\n",
    )
    write_text(
        mono / "docs" / "eidos" / "system.md",
        "---\ntype: product/system\nid: SYS-DOCS\ntitle: Docs\nstatus: active\narchetypes:\n  - library\n---\n# Docs\n",
    )
    if os.name != "nt":
        (mono / "sym_pkg").mkdir()
        (mono / "sym_pkg" / "eidos").symlink_to("../pkg_b/eidos")
    c2 = commit_all(mono, "c2 add pkg_b and nested sub")

    # c3: breaking structural change in pkg_b/src/b.py (without updating pkg_b/eidos)
    write_text(mono / "pkg_b" / "src" / "b.py", "def compute(x: int, factor: int) -> int:\n    return x * factor\n")
    c3 = commit_all(mono, "c3 breaking change in pkg_b")

    # Checkout c1 so pkg_b and packages/app/sub do NOT exist in working tree at all
    run_git(mono, "checkout", "-q", c1)
    assert not (mono / "pkg_b").exists()
    assert not (mono / "packages" / "app" / "sub").exists()

    # Discovery at c2 finds pkg_b, packages/app/sub, custom_pkg, and honors subprojects_exclude & skips docs/symlinks
    at_c2 = discover_workspace_eidos_dirs(mono, head_ref=c2)
    rel_at_c2 = [p.relative_to(mono.resolve()).as_posix() for p in at_c2]
    assert rel_at_c2 == [
        "eidos",
        "custom_pkg/eidos",
        "packages/app/eidos",
        "packages/app/sub/eidos",
        "pkg_a/eidos",
        "pkg_b/eidos",
    ]
    assert "ignored_pkg/eidos" not in rel_at_c2
    assert "docs/eidos" not in rel_at_c2
    assert "sym_pkg/eidos" not in rel_at_c2

    # Routing c1..c2 sees newly added subprojects and does NOT falsely blame packages/app for packages/app/sub
    dirty_c1_c2 = resolve_git_diff_workspace_eidos_dirs(mono, base_ref=c1, head_ref=c2, uncommitted=False)
    rel_dirty_12 = [p.relative_to(mono.resolve()).as_posix() for p in dirty_c1_c2]
    assert "pkg_b/eidos" in rel_dirty_12
    assert "packages/app/sub/eidos" in rel_dirty_12
    assert "packages/app/eidos" not in rel_dirty_12
    assert "pkg_a/eidos" not in rel_dirty_12

    # Routing c2..c3 from c1 checkout routes strictly to pkg_b/eidos and CLI drift detects the breaking change
    assert resolve_git_diff_workspace_eidos_dirs(mono, base_ref=c2, head_ref=c3, uncommitted=False) == [
        mono.resolve() / "pkg_b" / "eidos"
    ]
    monkeypatch.chdir(mono)
    res_cli = cli_runner.invoke(cli_app, ["drift", "--base", c2, "--head", c3, "--json"])
    assert res_cli.exit_code == 1, res_cli.output
    payload = json.loads(res_cli.output)
    assert payload["is_clean"] is False
    assert payload["drift_detected"] is True
    assert payload["code_files"] == ["src/b.py"]
    assert payload["eidos_dir"] == "pkg_b/eidos"

    # Deleting pkg_b in working tree while on c3 still evaluates pkg_b accurately from HEAD tree (both helper & CLI)
    run_git(mono, "checkout", "-q", c3)
    shutil.rmtree(mono / "pkg_b")
    assert not (mono / "pkg_b").exists()
    assert resolve_git_diff_workspace_eidos_dirs(mono, base_ref=c2, head_ref="HEAD", uncommitted=False) == [
        mono.resolve() / "pkg_b" / "eidos"
    ]
    res_head_cli = cli_runner.invoke(cli_app, ["drift", "--base", c2, "--json"])
    assert res_head_cli.exit_code == 1, res_head_cli.output
    head_payload = json.loads(res_head_cli.output)
    assert head_payload["is_clean"] is False
    assert head_payload["drift_detected"] is True
    assert head_payload["eidos_dir"] == "pkg_b/eidos"
    assert head_payload["code_files"] == ["src/b.py"]

    # Non-git dir and invalid ref gracefully return None from _discover_eidos_dirs_at_ref
    non_git = tmp_path / "non_git_b10"
    non_git.mkdir()
    assert _discover_eidos_dirs_at_ref(non_git, "HEAD") is None
    assert _discover_eidos_dirs_at_ref(mono, "--bad-ref") is None
    assert _discover_eidos_dirs_at_ref(mono, "nonexistent_ref_xyz") is None


def test_monorepo_drift_json_aggregates_all_six_top_level_fields(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch, cli_runner: Any
) -> None:
    """Rootless monorepo `eidos drift --json` aggregates ready_to_apply_deltas, unmapped_code_files,
    untouched_consumers, affected_memories, ratchet_shrink_candidates, and trivially_covered_files at top level."""
    # Package A: ready-to-apply delta, affected memory, untouched consumer, and ratchet shrink candidate
    pkg_a = git_repo / "packages" / "a"
    write_minimal_eidos(pkg_a, system_id="SYS-A", title="System A", include_arch=False)
    write_text(
        pkg_a / "eidos" / "architecture" / "system-architecture.md",
        "---\n"
        "type: tech/architecture\n"
        "id: ARCH-A\n"
        "title: Arch A\n"
        "status: active\n"
        "c4_context:\n"
        "  actors: []\n"
        "  external_systems: []\n"
        "import_boundaries:\n"
        "  tier_rules:\n"
        "    core:\n"
        "      deny:\n"
        "        - presentation\n"
        "  ratchet_baseline:\n"
        "    - source: CNT-A-CORE\n"
        "      target: CNT-A-UI\n"
        "      max_imports: 2\n"
        "      reason: shrink me\n"
        "---\n\n"
        "# Arch A\n",
    )
    write_text(
        pkg_a / "eidos" / "architecture" / "containers" / "cnt-a-core.md",
        _container_md("CNT-A-CORE", "A Core", ["src/core/**"], tier="core"),
    )
    write_text(
        pkg_a / "eidos" / "architecture" / "containers" / "cnt-a-ui.md",
        _container_md("CNT-A-UI", "A UI", ["src/ui/**"], tier="presentation"),
    )
    write_text(
        pkg_a / "eidos" / "memory" / "mem-2026-001-note.md",
        "---\n"
        "type: agent/memory\n"
        "id: MEM-2026-001-NOTE\n"
        "title: Core Gotcha\n"
        "category: feedback\n"
        "status: active\n"
        "summary: Remember core contract\n"
        "verified_at: '2026-12-28'\n"
        "targets:\n"
        "  entities:\n"
        "    - CNT-A-CORE\n"
        "  paths:\n"
        "    - src/core/**\n"
        "---\n\n"
        "# Core Gotcha\n",
    )
    write_text(pkg_a / "src" / "__init__.py", "")
    write_text(pkg_a / "src" / "core" / "__init__.py", "")
    write_text(pkg_a / "src" / "core" / "api.py", "def compute(x: int) -> int:\n    return x + 1\n")
    write_text(pkg_a / "src" / "core" / "caller.py", "from src.core.api import compute\nVAL = compute(1)\n")
    write_text(pkg_a / "src" / "ui" / "__init__.py", "")
    write_text(pkg_a / "src" / "ui" / "view.py", "def view() -> str:\n    return 'ok'\n")

    # Package B: will hold unmapped_code_files and trivially_covered_files
    pkg_b = git_repo / "packages" / "b"
    write_minimal_eidos(pkg_b, system_id="SYS-B", title="System B", include_arch=False)
    write_text(
        pkg_b / "eidos" / "architecture" / "containers" / "cnt-b.md",
        _container_md("CNT-B", "B Service", ["src/svc/**"]),
    )
    write_text(pkg_b / "src" / "svc" / "handler.py", "def handle(x: int) -> int:\n    return x\n")

    commit_all(git_repo, "init monorepo")

    # Uncommitted edits in pkg_a: body edit + container update + ready-to-apply proposed delta
    write_text(pkg_a / "src" / "core" / "api.py", "def compute(x: int) -> int:\n    return x + 42\n")
    write_text(
        pkg_a / "eidos" / "architecture" / "containers" / "cnt-a-core.md",
        _container_md("CNT-A-CORE", "A Core", ["src/core/**"], tier="core", body="Updated core notes."),
    )
    write_text(
        pkg_a / "eidos" / "deltas" / "dlt-2026-001-core.md",
        _delta_md(
            "DLT-2026-001-CORE",
            "Core Notes Update",
            "  - operation: modify\n"
            "    target: CNT-A-CORE\n"
            "    expect:\n"
            "      body:\n"
            "        contains:\n"
            "          - Updated core notes.\n",
        ),
    )

    # pkg_b has only clean body edit, so is_clean=True yet --fail-on-warnings exits 1
    write_text(pkg_b / "src" / "svc" / "handler.py", "def handle(x: int) -> int:\n    return x + 1\n")

    monkeypatch.chdir(git_repo)
    res_warn_fail = cli_runner.invoke(cli_app, ["drift", "--uncommitted", "--fail-on-warnings", "--json"])
    assert res_warn_fail.exit_code == 1
    data_warn = json.loads(res_warn_fail.stdout)
    assert data_warn["validation_errors"] == []
    assert data_warn["is_clean"] is True
    assert len(data_warn["ready_to_apply_deltas"]) == 1
    assert data_warn["ready_to_apply_deltas"][0]["project_root"] == "packages/a"
    assert data_warn["ready_to_apply_deltas"][0]["path"].startswith("packages/a/")
    assert len(data_warn["ratchet_shrink_candidates"]) == 1
    assert data_warn["ratchet_shrink_candidates"][0]["project_root"] == "packages/a"
    assert data_warn["ratchet_shrink_candidates"][0]["spec_path"].startswith("packages/a/")
    assert len(data_warn["untouched_consumers"]) >= 1
    assert data_warn["untouched_consumers"][0]["project_root"] == "packages/a"
    assert data_warn["untouched_consumers"][0]["file"] == "packages/a/src/core/caller.py"
    assert data_warn["untouched_consumers"][0]["target_file"] == "packages/a/src/core/api.py"
    assert len(data_warn["affected_memories"]) == 1
    assert data_warn["affected_memories"][0]["project_root"] == "packages/a"
    assert data_warn["affected_memories"][0]["relative_path"].startswith("packages/a/")
    assert "packages/a/src/core/api.py" in data_warn["affected_memories"][0]["matched_paths"]
    assert data_warn["unmapped_code_files"] == []
    assert data_warn["trivially_covered_files"] == []

    # Add unmapped code + trivial spec edit in pkg_b to verify unmapped_code_files & trivially_covered_files aggregation
    write_text(pkg_b / "extra" / "orphan.py", "def orphan_fn() -> int:\n    return 7\n")
    write_text(
        pkg_b / "src" / "svc" / "handler.py",
        "def handle(x: int) -> int:\n    return x\n\ndef new_public_api(y: int) -> int:\n    return y\n",
    )
    # Whitespace-only edit to cnt-b.md -> triggers trivially_covered_files
    write_text(
        pkg_b / "eidos" / "architecture" / "containers" / "cnt-b.md",
        _container_md("CNT-B", "B Service", ["src/svc/**"]) + "\n   \n",
    )

    res_all = cli_runner.invoke(cli_app, ["drift", "--uncommitted", "--json"])
    assert res_all.exit_code == 1
    data_all = json.loads(res_all.stdout)
    assert "packages/b/extra/orphan.py" in data_all["unmapped_code_files"]
    assert len(data_all["trivially_covered_files"]) >= 1
    tcf = next(t for t in data_all["trivially_covered_files"] if t["project_root"] == "packages/b")
    assert tcf["file"] == "packages/b/src/svc/handler.py"
    assert tcf["owner"].startswith("packages/b/")
    assert all(sf.startswith("packages/b/") for sf in tcf["spec_files"])


def test_root_level_globs_index_and_dirty_detection(tmp_path: Path) -> None:
    """Root-level globs (*.tf, **/*.tf, *.yaml) index code files and detect incremental adds/deletes cleanly."""
    clear_subproject_roots_cache()
    repo = tmp_path / "repo_b2"
    _init_minimal_subproject(
        repo,
        sys_id="SYS-INFRA",
        cnt_id="CNT-INFRA",
        cmp_id="CMP-INFRA",
        source_paths=["*.tf", "**/*.tf", "*.yaml"],
        code_rel="",
    )
    write_text(
        repo / "eidos" / "eidos.yaml",
        "workspace:\n  exclude:\n    - excluded/**\ndrift:\n  structural_globs:\n    - './*.yaml'\n    - '.*.yaml'\n",
    )
    write_text(repo / "main.tf", 'resource "aws_s3_bucket" "data" {\n  bucket = "demo"\n}\n')
    write_text(
        repo / "deploy.yaml",
        "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: app-cfg\ndata:\n  env: prod\n",
    )
    write_text(repo / ".custom.yaml", "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: dot-cfg\n")
    write_text(repo / ".hidden.tf", 'variable "hidden_v" {}\n')
    write_text(repo / "modules" / "net.tf", 'variable "vpc_cidr" {\n  type = string\n}\n')
    write_text(repo / "node_modules" / "ignored.tf", 'variable "nm" {}\n')
    write_text(repo / "excluded" / "skip.tf", 'variable "ex" {}\n')

    # Nested subproject must be excluded from parent root-glob scan
    _init_minimal_subproject(
        repo / "subpkg",
        sys_id="SYS-SUBPKG",
        cnt_id="CNT-SUBPKG",
        cmp_id="CMP-SUBPKG",
        source_paths=["*.tf"],
        code_rel="nested.tf",
        code_body='variable "sub_only" {}\n',
    )

    # Escaping symlink at repo root must be rejected cleanly
    outside_tf = write_text(tmp_path / "outside.tf", 'variable "outside" {}\n')
    if os.name != "nt":
        (repo / "escape.tf").symlink_to(outside_tf)

    idx = get_architectural_index(repo_root=repo, eidos_dir=repo / "eidos")
    try:
        idx.sync(force=True)

        conn = idx._get_connection()
        indexed_code = {
            row["rel_path"]: row["doc_id"]
            for row in conn.execute(
                "SELECT rel_path, doc_id FROM indexed_files WHERE doc_type = 'code/source';"
            ).fetchall()
        }
        assert "main.tf" in indexed_code
        assert "deploy.yaml" in indexed_code
        assert "modules/net.tf" in indexed_code
        assert ".custom.yaml" in indexed_code
        assert "eidos/eidos.yaml" not in indexed_code
        assert "node_modules/ignored.tf" not in indexed_code
        assert "excluded/skip.tf" not in indexed_code
        assert "subpkg/nested.tf" not in indexed_code
        assert "escape.tf" not in indexed_code
        assert ".hidden.tf" not in indexed_code

        syms = {
            (r["file_path"], r["symbol"])
            for r in conn.execute("SELECT file_path, symbol FROM code_symbols WHERE is_test = 0;").fetchall()
        }
        assert any(fp == "main.tf" for fp, _ in syms)
        assert any(fp == "modules/net.tf" for fp, _ in syms)
        assert any(fp == "deploy.yaml" for fp, _ in syms)

        # Clean immediately after force sync (no infinite dirty loop)
        assert idx.is_dirty() == (False, [], [])

        # Adding new root-level & nested .tf files is detected by is_dirty() and indexed incrementally
        extra_tf = write_text(repo / "extra.tf", 'variable "extra_var" {}\n')
        vpc_tf = write_text(repo / "modules" / "vpc.tf", 'variable "subnet_id" {}\n')
        dirty2, to_upd2, deleted2 = idx.is_dirty()
        assert dirty2 is True
        assert deleted2 == []
        upd_resolved = {p.resolve() for p in to_upd2}
        assert extra_tf.resolve() in upd_resolved
        assert vpc_tf.resolve() in upd_resolved

        idx.sync()
        assert idx.is_dirty() == (False, [], [])

        # Deleting extra.tf is detected and pruned
        extra_tf.unlink()
        dirty3, _to_upd3, deleted3 = idx.is_dirty()
        assert dirty3 is True
        assert Path("extra.tf") in deleted3
        idx.sync()
        assert idx.is_dirty() == (False, [], [])
    finally:
        idx.close()


def test_depth1_root_glob_does_not_recurse_into_subdirs(tmp_path: Path) -> None:
    """Depth-1 root globs (*.tf) ignore nested subdirs while bracketed route component paths index cleanly."""
    clear_subproject_roots_cache()
    repo = tmp_path / "repo_b2_depth1"
    _init_minimal_subproject(
        repo,
        sys_id="SYS-D1",
        cnt_id="CNT-D1",
        cmp_id="CMP-D1",
        source_paths=["*.tf"],
        code_rel="",
    )
    write_text(repo / "root.tf", 'variable "top" {}\n')
    write_text(repo / "modules" / "deep.tf", 'variable "deep" {}\n')
    # Symlink escaping root must be skipped by depth-1 scan too
    outside = write_text(tmp_path / "ext_d1.tf", 'variable "ext" {}\n')
    if os.name != "nt":
        (repo / "bad_link.tf").symlink_to(outside)

    # Depth-1 helper edge cases: empty patterns, excluded root file, and subdir ignored
    write_text(repo / "ignored_root.tf", 'variable "ign" {}\n')
    assert _iter_root_glob_files(repo.resolve(), []) == []
    hits = _iter_root_glob_files(
        repo.resolve(), ["*.tf"], eidos_res=(repo / "eidos").resolve(), ws_exclude=("ignored_root.tf",)
    )
    assert [rel for rel, _ in hits] == ["root.tf"]
    rec_hits = _iter_root_glob_files(
        repo.resolve(), ["**/*.tf"], eidos_res=(repo / "eidos").resolve(), ws_exclude=("modules/deep.tf",)
    )
    assert "modules/deep.tf" not in [rel for rel, _ in rec_hits]

    # Bracketed wildcard component source_path ([id]/*.tsx) exercises lit_parts scan-dir recording
    write_text(repo / "[id]" / "page.tsx", "export function Page() { return 1; }\n")
    write_text(
        repo / "eidos" / "architecture" / "components" / "cmp-route.md",
        _component_md("CMP-ROUTE", "Route Component", "CNT-D1", ["[id]/*.tsx"], version="1.0.0"),
    )

    idx = get_architectural_index(repo_root=repo, eidos_dir=repo / "eidos")
    try:
        idx.sync(force=True)
        conn = idx._get_connection()
        indexed = {
            r["rel_path"]
            for r in conn.execute("SELECT rel_path FROM indexed_files WHERE doc_type = 'code/source';").fetchall()
        }
        assert "root.tf" in indexed
        assert "[id]/page.tsx" in indexed
        assert "modules/deep.tf" not in indexed
        assert idx.is_dirty() == (False, [], [])

        # Adding a nested .tf file does NOT dirty a depth-1 *.tf glob, while a root .tf file DOES
        write_text(repo / "modules" / "deep2.tf", 'variable "deep2" {}\n')
        assert idx.is_dirty() == (False, [], [])
        root2 = write_text(repo / "root2.tf", 'variable "top2" {}\n')
        dirty, to_upd, _ = idx.is_dirty()
        assert dirty is True
        assert root2.resolve() in {p.resolve() for p in to_upd}
    finally:
        idx.close()


def test_project_globs_route_brackets_with_wildcards_and_negated_char_classes() -> None:
    """Route bracket tokens sharing a segment with */? are escaped while genuine & negated char classes work cleanly."""
    # Literal route bracket tokens sharing a segment with */? must be escaped
    assert escape_literal_bracket_segments("src/routes/[id].*") == "src/routes/[[]id[]].*"
    assert escape_literal_bracket_segments("src/routes/[[]id[]].*") == "src/routes/[[]id[]].*"
    assert is_excluded_by_config("src/routes/i.svelte", ["src/routes/[id].*"]) is False
    assert is_excluded_by_config("src/routes/d.svelte", ["src/routes/[id].*"]) is False
    assert is_excluded_by_config("src/routes/[id].svelte", ["src/routes/[id].*"]) is True

    assert is_excluded_by_config("src/routes/[...slug].ts", ["src/routes/[...slug].*"]) is True
    assert is_excluded_by_config("src/routes/s.ts", ["src/routes/[...slug].*"]) is False
    assert is_excluded_by_config("src/routes/[[opt]].tsx", ["src/routes/[[opt]].*"]) is True
    assert is_excluded_by_config("src/routes/o.tsx", ["src/routes/[[opt]].*"]) is False
    assert is_excluded_by_config("src/routes/[...doc-id]_3.tsx", ["src/routes/[...doc-id]_[0-9].*"]) is True
    assert is_excluded_by_config("src/routes/[...doc-id]_a.tsx", ["src/routes/[...doc-id]_[0-9].*"]) is False

    # Genuine glob character classes combined with */? stay char classes
    assert is_excluded_by_config("src/a1.py", ["src/[ab]*.py"]) is True
    assert is_excluded_by_config("src/c1.py", ["src/[ab]*.py"]) is False
    assert is_excluded_by_config("src/foo.py", ["src/[a-z]*.py"]) is True
    assert is_excluded_by_config("src/shard_e1.py", ["src/shard_[en]*.py"]) is True

    # Negated char classes [!]-z], [!--z], [!]--z], [!---z], [!]-], [!]-z/] never form bogus ranges or FutureWarnings
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert is_excluded_by_config("src/x_file.py", ["src/[!]-z]_file.py"]) is True
        assert is_excluded_by_config("src/]_file.py", ["src/[!]-z]_file.py"]) is False
        assert is_excluded_by_config("src/-_file.py", ["src/[!]-z]_file.py"]) is False
        assert is_excluded_by_config("src/z_file.py", ["src/[!]-z]_file.py"]) is False

        assert is_excluded_by_config("src/a_file.py", ["src/[!--z]_file.py"]) is True
        assert is_excluded_by_config("src/-_file.py", ["src/[!--z]_file.py"]) is False
        assert is_excluded_by_config("src/z_file.py", ["src/[!--z]_file.py"]) is False

        assert is_excluded_by_config("src/a_file.py", ["src/[!]--z]_file.py"]) is True
        assert is_excluded_by_config("src/a_file.py", ["src/[!---z]_file.py"]) is True
        assert is_excluded_by_config("src/a_file.py", ["src/[!]-]_file.py"]) is True
        assert is_excluded_by_config("src/-_file.py", ["src/[!]-]_file.py"]) is False
        assert is_excluded_by_config("src/x_file.py", ["src/[!]-z/]_file.py"]) is True
        assert is_excluded_by_config("src/]_file.py", ["src/[!]-z/]_file.py"]) is False
    assert not [w for w in caught if issubclass(w.category, FutureWarning)]


def test_git_submodules_with_eidos_pruned_from_parent_discovery_and_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cli_runner: Any
) -> None:
    """Git submodules (.git file) and nested standalone git repos (.git dir) are pruned from discovery and drift."""
    clear_subproject_roots_cache()

    # Build an external git repo to attach as a real git submodule
    ext_sub = init_git_repo(tmp_path / "external_vendor_repo")
    _init_minimal_subproject(
        ext_sub,
        sys_id="SYS-VENDOR",
        cnt_id="CNT-VENDOR",
        cmp_id="CMP-VENDOR",
        code_rel="lib.py",
        code_body="def vendor_fn() -> int:\n    return 1\n",
    )
    commit_all(ext_sub, "init vendor repo")

    parent = init_git_repo(tmp_path / "parent_repo")
    _init_minimal_subproject(parent, sys_id="SYS-PARENT", cnt_id="CNT-PARENT", cmp_id="CMP-PARENT")
    commit_all(parent, "init parent")

    # Add real git submodule (creates vendor_sub/.git file)
    run_git(parent, "-c", "protocol.file.allow=always", "submodule", "add", str(ext_sub), "vendor_sub")
    run_git(parent, "commit", "-q", "-m", "add vendor_sub submodule")
    assert (parent / "vendor_sub" / ".git").is_file()

    # Also add a nested standalone git repo (creates nested_git/.git directory)
    nested_git = init_git_repo(parent / "nested_git")
    _init_minimal_subproject(nested_git, sys_id="SYS-NG", cnt_id="CNT-NG", cmp_id="CMP-NG")
    assert (nested_git / ".git").is_dir()

    # Neither submodule (.git file) nor nested git repo (.git dir) is discovered as a monorepo subproject
    assert discover_nested_subproject_roots(parent) == []
    assert discover_nested_subproject_roots(parent, recursive=True) == []
    assert discover_workspace_eidos_dirs(parent) == [parent.resolve() / "eidos"]
    assert discover_workspace_eidos_dirs(parent, head_ref="HEAD") == [parent.resolve() / "eidos"]

    # Editing vendor_sub/lib.py must NOT hijack parent eidos drift into vendor_sub
    write_text(parent / "vendor_sub" / "lib.py", "def vendor_fn(x: int) -> int:\n    return x\n")
    monkeypatch.chdir(parent)
    res = cli_runner.invoke(cli_app, ["drift", "--uncommitted", "--json"])
    assert res.exit_code == 0, res.output
    data = json.loads(res.output)
    assert data["is_clean"] is True
    assert data["drift_detected"] is False
    assert data["code_files"] == []
    assert data["unmapped_code_files"] == []

    # Cache signature reacts when .git is added/removed in a child directory without manual cache clear
    plain_sub = parent / "plain_sub"
    _init_minimal_subproject(plain_sub, sys_id="SYS-PLAIN", cnt_id="CNT-PLAIN", cmp_id="CMP-PLAIN")
    assert discover_nested_subproject_roots(parent) == [plain_sub.resolve()]
    write_text(plain_sub / ".git", "gitdir: ../.git/modules/plain_sub\n")
    assert discover_nested_subproject_roots(parent) == []
    (plain_sub / ".git").unlink()
    assert discover_nested_subproject_roots(parent) == [plain_sub.resolve()]
