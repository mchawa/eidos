"""Regression tests for Wave B monorepo, root-glob, memory-freshness, and glob/test-classifier fixes (B1, B2, B10, B13, B19, B20, B21)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import warnings
from pathlib import Path

import pytest
from typer.testing import CliRunner

from eidos.cli._workspace import (
    discover_workspace_eidos_dirs,
    require_cli_eidos_dir,
    resolve_git_diff_workspace_eidos_dirs,
    resolve_uncommitted_workspace_eidos_dirs,
)
from eidos.cli.main import app
from eidos.core.index.context.memories import (
    _prefix_git_pathspec,
    _resolve_git_context_and_prefix,
    _resolve_squash_merge_baseline,
    evaluate_memory_freshness,
    resolve_memory_freshness_batch,
)
from eidos.core.index.graph.affected_tests import format_affected_tests
from eidos.core.index.graph.graph_index import get_architectural_index
from eidos.core.workspace.project import (
    clear_subproject_roots_cache,
    discover_nested_subproject_prefixes,
    discover_nested_subproject_roots,
    escape_literal_bracket_segments,
    is_excluded_by_config,
    is_polyglot_test_file,
)
from eidos.core.workspace.project_git import _discover_eidos_dirs_at_ref
from eidos.core.workspace.project_paths import _iter_root_glob_files
from eidos.vcs.diff import POLYGLOT_TEST_PATTERNS, classify_changed_files

runner = CliRunner()


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _git(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test User",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test User",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    res = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "commit.gpgsign", "false")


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
    sp_yaml = "\n".join(f'  - "{p}"' for p in sp)
    _write(
        proj_root / "eidos" / "system.md",
        f"""---
type: product/system
id: {sys_id}
title: {sys_id} System
status: active
archetypes:
  - library
---
# {sys_id}
""",
    )
    _write(
        proj_root / "eidos" / "architecture" / "containers" / f"{cnt_id.lower()}.md",
        f"""---
type: tech/container
id: {cnt_id}
title: {cnt_id} Container
status: active
version: "1.0.0"
container_type: service
runtime: Python 3.12
source_path:
{sp_yaml}
---
# {cnt_id}
""",
    )
    _write(
        proj_root / "eidos" / "architecture" / "components" / f"{cmp_id.lower()}.md",
        f"""---
type: tech/component
id: {cmp_id}
title: {cmp_id} Component
status: active
version: "1.0.0"
container: {cnt_id}
source_path:
{sp_yaml}
---
# {cmp_id}

## Public Surface
- `compute(x: int) -> int`
""",
    )
    if code_rel:
        _write(proj_root / code_rel, code_body)


# ---------------------------------------------------------------------------
# B1: 2+-level nested monorepo subprojects discovered & routed in both modes
# ---------------------------------------------------------------------------


def test_b1_two_level_nested_monorepo_subproject_drift_uncommitted_and_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_subproject_roots_cache()
    mono = tmp_path / "mono_b1"
    _init_git_repo(mono)

    app_root = mono / "packages" / "app"
    sub_root = app_root / "sub"
    leaf_root = sub_root / "leaf"
    _init_minimal_subproject(app_root, sys_id="SYS-APP", cnt_id="CNT-APP", cmp_id="CMP-APP")
    _init_minimal_subproject(sub_root, sys_id="SYS-SUB", cnt_id="CNT-SUB", cmp_id="CMP-SUB")
    _init_minimal_subproject(leaf_root, sys_id="SYS-LEAF", cnt_id="CNT-LEAF", cmp_id="CMP-LEAF")
    _git(mono, "add", ".")
    _git(mono, "commit", "-m", "init 3-level nested monorepo")
    c0 = _git(mono, "rev-parse", "HEAD")

    # Non-recursive discovery stays direct-child-only for exclusion prefixes; recursive sees all depths
    assert discover_nested_subproject_roots(mono) == [app_root.resolve()]
    assert discover_nested_subproject_prefixes(mono) == ("packages/app/",)
    assert discover_nested_subproject_roots(mono, recursive=True) == [
        app_root.resolve(),
        sub_root.resolve(),
        leaf_root.resolve(),
    ]
    # Calling non-recursive again hits its independent cache entry without contamination
    assert discover_nested_subproject_roots(mono) == [app_root.resolve()]
    assert discover_workspace_eidos_dirs(mono) == [
        app_root.resolve() / "eidos",
        sub_root.resolve() / "eidos",
        leaf_root.resolve() / "eidos",
    ]

    # Rootless monorepo require_cli_eidos_dir surfaces nested subprojects
    import typer

    monkeypatch.chdir(mono)
    with pytest.raises(typer.Exit):
        require_cli_eidos_dir(None, json_output=False)

    # 1. Uncommitted structural edit in 2-level nested subproject (packages/app/sub/src/api.py)
    _write(sub_root / "src" / "api.py", "def compute(x: int, y: int) -> int:\n    return x + y\n")
    assert resolve_uncommitted_workspace_eidos_dirs(mono) == [sub_root.resolve() / "eidos"]

    res_unc = runner.invoke(app, ["drift", "--uncommitted", "--json"])
    assert res_unc.exit_code == 1, res_unc.output
    data_unc = json.loads(res_unc.output)
    assert data_unc["is_clean"] is False
    assert data_unc["drift_detected"] is True
    assert data_unc["code_files"] == ["src/api.py"]
    assert data_unc["eidos_dir"] == "packages/app/sub/eidos"

    # 2. Commit-range structural edit in 2-level nested subproject (c0..c1)
    _git(mono, "add", ".")
    _git(mono, "commit", "-m", "breaking change in nested sub")
    c1 = _git(mono, "rev-parse", "HEAD")

    assert resolve_git_diff_workspace_eidos_dirs(mono, base_ref=c0, head_ref=c1, uncommitted=False) == [
        sub_root.resolve() / "eidos"
    ]
    res_rng = runner.invoke(app, ["drift", "--base", c0, "--head", c1, "--json"])
    assert res_rng.exit_code == 1, res_rng.output
    data_rng = json.loads(res_rng.output)
    assert data_rng["is_clean"] is False
    assert data_rng["drift_detected"] is True
    assert data_rng["code_files"] == ["src/api.py"]
    assert data_rng["eidos_dir"] == "packages/app/sub/eidos"

    # 3. 3-level nested longest-prefix routing (packages/app/sub/leaf/src/api.py)
    _write(leaf_root / "src" / "api.py", "def compute(x: int, z: str) -> str:\n    return f'{x}:{z}'\n")
    assert resolve_uncommitted_workspace_eidos_dirs(mono) == [leaf_root.resolve() / "eidos"]


# ---------------------------------------------------------------------------
# B2: Root-level globs (*.tf, **/*.tf, *.yaml) index files & detect changes
# ---------------------------------------------------------------------------


def test_b2_root_level_globs_index_and_dirty_detection(tmp_path: Path) -> None:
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
    _write(
        repo / "eidos" / "eidos.yaml",
        "workspace:\n  exclude:\n    - excluded/**\ndrift:\n  structural_globs:\n    - './*.yaml'\n    - '.*.yaml'\n",
    )
    _write(repo / "main.tf", 'resource "aws_s3_bucket" "data" {\n  bucket = "demo"\n}\n')
    _write(
        repo / "deploy.yaml",
        "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: app-cfg\ndata:\n  env: prod\n",
    )
    _write(repo / ".custom.yaml", "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: dot-cfg\n")
    _write(repo / ".hidden.tf", 'variable "hidden_v" {}\n')
    _write(repo / "modules" / "net.tf", 'variable "vpc_cidr" {\n  type = string\n}\n')
    _write(repo / "node_modules" / "ignored.tf", 'variable "nm" {}\n')
    _write(repo / "excluded" / "skip.tf", 'variable "ex" {}\n')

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
    outside_tf = tmp_path / "outside.tf"
    _write(outside_tf, 'variable "outside" {}\n')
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
        dirty, to_upd, deleted = idx.is_dirty()
        assert (dirty, to_upd, deleted) == (False, [], [])

        # Adding new root-level & nested .tf files is detected by is_dirty() and indexed incrementally
        extra_tf = _write(repo / "extra.tf", 'variable "extra_var" {}\n')
        vpc_tf = _write(repo / "modules" / "vpc.tf", 'variable "subnet_id" {}\n')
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


def test_b2_depth1_root_glob_does_not_recurse_into_subdirs(tmp_path: Path) -> None:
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
    _write(repo / "root.tf", 'variable "top" {}\n')
    _write(repo / "modules" / "deep.tf", 'variable "deep" {}\n')
    # Symlink escaping root must be skipped by depth-1 scan too
    outside = _write(tmp_path / "ext_d1.tf", 'variable "ext" {}\n')
    if os.name != "nt":
        (repo / "bad_link.tf").symlink_to(outside)

    # Depth-1 helper edge cases: empty patterns, excluded root file, and subdir ignored
    _write(repo / "ignored_root.tf", 'variable "ign" {}\n')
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
    _write(repo / "[id]" / "page.tsx", "export function Page() { return 1; }\n")
    _write(
        repo / "eidos" / "architecture" / "components" / "cmp-route.md",
        """---
type: tech/component
id: CMP-ROUTE
title: Route Component
status: active
version: "1.0.0"
container: CNT-D1
source_path:
  - "[id]/*.tsx"
---
# CMP-ROUTE
""",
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
        _write(repo / "modules" / "deep2.tf", 'variable "deep2" {}\n')
        assert idx.is_dirty() == (False, [], [])
        root2 = _write(repo / "root2.tf", 'variable "top2" {}\n')
        dirty, to_upd, _ = idx.is_dirty()
        assert dirty is True
        assert root2.resolve() in {p.resolve() for p in to_upd}
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# B10: Monorepo commit-range routing discovers subprojects from head_ref tree
# ---------------------------------------------------------------------------


def test_b10_monorepo_commit_range_discovers_subprojects_from_head_ref(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_subproject_roots_cache()
    mono = tmp_path / "mono_b10"
    _init_git_repo(mono)

    # c1: root eidos (with subprojects_exclude) + pkg_a + packages/app
    _write(
        mono / "eidos" / "system.md",
        "---\ntype: product/system\nid: SYS-ROOT\ntitle: Root\nstatus: active\narchetypes:\n  - library\n---\n# Root\n",
    )
    _write(
        mono / "eidos" / "eidos.yaml",
        "workspace:\n  subprojects_exclude:\n    - ignored_pkg/**\n",
    )
    _init_minimal_subproject(mono / "pkg_a", sys_id="SYS-A", cnt_id="CNT-A", cmp_id="CMP-A")
    _init_minimal_subproject(mono / "packages" / "app", sys_id="SYS-APP", cnt_id="CNT-APP", cmp_id="CMP-APP")
    _git(mono, "add", ".")
    _git(mono, "commit", "-m", "c1 initial")
    c1 = _git(mono, "rev-parse", "HEAD")

    # c2: add pkg_b, excluded ignored_pkg, 2-level nested packages/app/sub, frontmatter-only custom_pkg,
    #     plus skip_dirs (docs/eidos/system.md), a symlink (120000), and an extra top-level md in confirmed pkg_b/eidos
    _init_minimal_subproject(
        mono / "pkg_b",
        sys_id="SYS-B",
        cnt_id="CNT-B",
        cmp_id="CMP-B",
        code_rel="src/b.py",
        code_body="def compute(x: int) -> int:\n    return x * 2\n",
    )
    _write(mono / "pkg_b" / "eidos" / "extra.md", "# Notes\n")
    _init_minimal_subproject(mono / "ignored_pkg", sys_id="SYS-IGN", cnt_id="CNT-IGN", cmp_id="CMP-IGN")
    _init_minimal_subproject(
        mono / "packages" / "app" / "sub", sys_id="SYS-APPSUB", cnt_id="CNT-APPSUB", cmp_id="CMP-APPSUB"
    )
    _write(
        mono / "custom_pkg" / "eidos" / "custom.md",
        "---\ntype: product/system\nid: SYS-CUSTOM\ntitle: Custom\nstatus: active\narchetypes:\n  - library\n---\n# Custom\n",
    )
    _write(
        mono / "docs" / "eidos" / "system.md",
        "---\ntype: product/system\nid: SYS-DOCS\ntitle: Docs\nstatus: active\narchetypes:\n  - library\n---\n# Docs\n",
    )
    if os.name != "nt":
        (mono / "sym_pkg").mkdir()
        (mono / "sym_pkg" / "eidos").symlink_to("../pkg_b/eidos")
    _git(mono, "add", ".")
    _git(mono, "commit", "-m", "c2 add pkg_b and nested sub")
    c2 = _git(mono, "rev-parse", "HEAD")

    # c3: breaking structural change in pkg_b/src/b.py (without updating pkg_b/eidos)
    _write(mono / "pkg_b" / "src" / "b.py", "def compute(x: int, factor: int) -> int:\n    return x * factor\n")
    _git(mono, "add", ".")
    _git(mono, "commit", "-m", "c3 breaking change in pkg_b")
    c3 = _git(mono, "rev-parse", "HEAD")

    # Checkout c1 so pkg_b and packages/app/sub do NOT exist in working tree at all!
    _git(mono, "checkout", "-q", c1)
    assert not (mono / "pkg_b").exists()
    assert not (mono / "packages" / "app" / "sub").exists()

    # Discovery at c2/c3 finds pkg_b, packages/app/sub, custom_pkg, and honors subprojects_exclude & skips docs/symlinks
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

    # Routing c1..c2 sees newly added subprojects and does NOT falsely blame packages/app for packages/app/sub!
    dirty_c1_c2 = resolve_git_diff_workspace_eidos_dirs(mono, base_ref=c1, head_ref=c2, uncommitted=False)
    rel_dirty_12 = [p.relative_to(mono.resolve()).as_posix() for p in dirty_c1_c2]
    assert "pkg_b/eidos" in rel_dirty_12
    assert "packages/app/sub/eidos" in rel_dirty_12
    assert "packages/app/eidos" not in rel_dirty_12
    assert "pkg_a/eidos" not in rel_dirty_12

    # Routing c2..c3 from c1 checkout routes strictly to pkg_b/eidos and CLI drift detects the breaking change!
    assert resolve_git_diff_workspace_eidos_dirs(mono, base_ref=c2, head_ref=c3, uncommitted=False) == [
        mono.resolve() / "pkg_b" / "eidos"
    ]
    monkeypatch.chdir(mono)
    res_cli = runner.invoke(app, ["drift", "--base", c2, "--head", c3, "--json"])
    assert res_cli.exit_code == 1, res_cli.output
    payload = json.loads(res_cli.output)
    assert payload["is_clean"] is False
    assert payload["drift_detected"] is True
    assert payload["code_files"] == ["src/b.py"]
    assert payload["eidos_dir"] == "pkg_b/eidos"

    # Deleting pkg_b in working tree while on c3 still evaluates pkg_b accurately from HEAD tree (both helper & CLI)
    _git(mono, "checkout", "-q", c3)
    shutil.rmtree(mono / "pkg_b")
    assert not (mono / "pkg_b").exists()
    assert resolve_git_diff_workspace_eidos_dirs(mono, base_ref=c2, head_ref="HEAD", uncommitted=False) == [
        mono.resolve() / "pkg_b" / "eidos"
    ]
    res_head_cli = runner.invoke(app, ["drift", "--base", c2, "--json"])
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


# ---------------------------------------------------------------------------
# B13: Monorepo subproject memory freshness with git_repo_root != repo_root
# ---------------------------------------------------------------------------


def test_b13_monorepo_subproject_memory_freshness_and_squash_merge_snapshots(tmp_path: Path) -> None:
    mono = tmp_path / "mono_b13"
    _init_git_repo(mono)

    sub = mono / "services" / "api"
    _write(sub / "src" / "handler.py", "def handle() -> int:\n    return 0\n")
    _write(sub / "src" / "[id]" / "route.ts", "export const v = 0;\n")
    _write(
        sub / "eidos" / "system.md",
        "---\ntype: product/system\nid: SYS-API\ntitle: API\nstatus: active\narchetypes:\n  - library\n---\n# API\n",
    )
    _git(mono, "add", ".")
    _git(mono, "commit", "-m", "initial commit")
    base_sha = _git(mono, "rev-parse", "HEAD")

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
        _write(sub / "src" / "handler.py", f"def handle() -> int:\n    return {i}\n")
        _git(mono, "add", ".")
        _git(mono, "commit", "-m", f"update handler {i}")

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
    _write(
        sub / "eidos" / "memory" / "mem-squash.md",
        f"""---
type: agent/memory
id: MEM-SQUASH-API
title: Squash memory
status: active
category: gotcha
summary: Watch handler retries
targets:
  paths:
    - src/handler.py
verified_commit: {ephemeral_sha}
verified_at: "2026-12-01"
---
# Memory: Squash memory
""",
    )
    _git(mono, "add", ".")
    _git(mono, "commit", "-m", "squash-merge memory PR")
    squash_sha = _git(mono, "rev-parse", "HEAD")

    # 3 commits after squash merge (< threshold 20 -> fresh, and >= threshold 2 -> stale)
    for j in range(1, 4):
        _write(sub / "src" / "handler.py", f"def handle() -> int:\n    return {100 + j}\n")
        _git(mono, "add", ".")
        _git(mono, "commit", "-m", f"post-squash edit {j}")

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

    # 3. repo_root=snap, eidos_dir=snap/eidos, git_repo_root=mono (inferred subproject prefix via glob fallback!)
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


# ---------------------------------------------------------------------------
# B19: .test/.spec for .mts/.cts/.mjs/.cjs + vitest + leading '-' targets
# ---------------------------------------------------------------------------


def test_b19_esm_cjs_test_classification_and_leading_dash_formatting(tmp_path: Path) -> None:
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


# ---------------------------------------------------------------------------
# B20: project_globs.py [id].* route brackets + [!]-z] / [!--z] negated classes
# ---------------------------------------------------------------------------


def test_b20_project_globs_route_brackets_with_wildcards_and_negated_char_classes() -> None:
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


# ---------------------------------------------------------------------------
# B21: Git submodules with eidos/ pruned from parent discovery & drift
# ---------------------------------------------------------------------------


def test_b21_git_submodules_with_eidos_pruned_from_parent_discovery_and_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_subproject_roots_cache()

    # Build an external git repo to attach as a real git submodule
    ext_sub = tmp_path / "external_vendor_repo"
    _init_git_repo(ext_sub)
    _init_minimal_subproject(
        ext_sub,
        sys_id="SYS-VENDOR",
        cnt_id="CNT-VENDOR",
        cmp_id="CMP-VENDOR",
        code_rel="lib.py",
        code_body="def vendor_fn() -> int:\n    return 1\n",
    )
    _git(ext_sub, "add", ".")
    _git(ext_sub, "commit", "-m", "init vendor repo")

    parent = tmp_path / "parent_repo"
    _init_git_repo(parent)
    _init_minimal_subproject(parent, sys_id="SYS-PARENT", cnt_id="CNT-PARENT", cmp_id="CMP-PARENT")
    _git(parent, "add", ".")
    _git(parent, "commit", "-m", "init parent")

    # Add real git submodule (creates vendor_sub/.git file)
    _git(parent, "-c", "protocol.file.allow=always", "submodule", "add", str(ext_sub), "vendor_sub")
    _git(parent, "commit", "-m", "add vendor_sub submodule")
    assert (parent / "vendor_sub" / ".git").is_file()

    # Also add a nested standalone git repo (creates nested_git/.git directory)
    nested_git = parent / "nested_git"
    _init_git_repo(nested_git)
    _init_minimal_subproject(nested_git, sys_id="SYS-NG", cnt_id="CNT-NG", cmp_id="CMP-NG")
    assert (nested_git / ".git").is_dir()

    # Neither submodule (.git file) nor nested git repo (.git dir) is discovered as a monorepo subproject
    assert discover_nested_subproject_roots(parent) == []
    assert discover_nested_subproject_roots(parent, recursive=True) == []
    assert discover_workspace_eidos_dirs(parent) == [parent.resolve() / "eidos"]
    assert discover_workspace_eidos_dirs(parent, head_ref="HEAD") == [parent.resolve() / "eidos"]

    # Editing vendor_sub/lib.py must NOT hijack parent eidos drift into vendor_sub
    _write(parent / "vendor_sub" / "lib.py", "def vendor_fn(x: int) -> int:\n    return x\n")
    monkeypatch.chdir(parent)
    res = runner.invoke(app, ["drift", "--uncommitted", "--json"])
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
    _write(plain_sub / ".git", "gitdir: ../.git/modules/plain_sub\n")
    assert discover_nested_subproject_roots(parent) == []
    (plain_sub / ".git").unlink()
    assert discover_nested_subproject_roots(parent) == [plain_sub.resolve()]
