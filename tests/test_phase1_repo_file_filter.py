"""Phase 1.3 tests for unified RepoFileFilter, boundary/consumer/memory wiring, active SQLite views, and typos fixes."""

from __future__ import annotations

import os
import sqlite3
import subprocess
from datetime import date
from pathlib import Path
from typing import Any

import orjson
import pytest

from eidos.core.index.context import build_tiered_context_slice
from eidos.core.index.context import expand as ctx_expand
from eidos.core.index.context import resolve as ctx_resolve
from eidos.core.index.context.memories import (
    _prefix_git_pathspec,
    _resolve_git_context_and_prefix,
    evaluate_memory_freshness,
)
from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.index.graph.storage import ensure_cache_schema, has_active_entity_views
from eidos.core.spec.boundary_validator import evaluate_import_boundaries
from eidos.core.spec.surface_ast import _extract_polyglot_type_members_by_scope
from eidos.core.workspace import project_paths
from eidos.core.workspace.config import load_repo_config_with_errors
from eidos.core.workspace.project_paths import (
    RepoFileFilter,
    _check_attr_from_tree_fallback,
    _find_git_root_local,
    is_test_binding_path_allowed,
)
from eidos.vcs.consumers import _extract_py_rs_reexport_aliases, find_untouched_consumers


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


def _seed_boundary_specs(repo: Path, *, extra_eidos_yaml: str = "") -> Path:
    eidos_dir = repo / "eidos"
    _write(
        eidos_dir / "system.md",
        "---\ntype: tech/system\nid: SYS-FLT\ntitle: Filter System\nstatus: active\n---\n# Filter System\n",
    )
    _write(
        eidos_dir / "domains" / "core.md",
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core\nstatus: active\nclassification: core\n---\n# Core\n",
    )
    _write(
        eidos_dir / "architecture" / "containers" / "core.md",
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\nversion: 1.0.0\n"
        "container_type: library\nruntime: Python 3.12\ntier: core\ndomain: DOM-CORE\n"
        "source_path:\n  - src/core/**\n---\n# Core\n",
    )
    _write(
        eidos_dir / "architecture" / "containers" / "ui.md",
        "---\ntype: tech/container\nid: CNT-UI\ntitle: UI\nstatus: active\nversion: 1.0.0\n"
        "container_type: library\nruntime: Python 3.12\ntier: presentation\ndomain: DOM-CORE\n"
        "source_path:\n  - src/ui/**\n---\n# UI\n",
    )
    _write(
        eidos_dir / "architecture" / "architecture.md",
        "---\ntype: tech/architecture\nid: ARCH-MAIN\ntitle: Main Arch\nstatus: active\nversion: 1.0.0\n"
        "c4_context:\n  actors: []\n  external_systems: []\n"
        "import_boundaries:\n  tier_rules:\n    core:\n      deny: [presentation]\n---\n# Arch\n",
    )
    if extra_eidos_yaml:
        _write(eidos_dir / "eidos.yaml", extra_eidos_yaml)
    return eidos_dir


def test_repo_file_filter_workspace_exclude_and_dirs(tmp_path: Path) -> None:
    """RepoFileFilter enforces workspace.exclude globs across files, directories, and batch filtering."""
    repo = tmp_path / "ws_excl"
    _write(
        repo / "eidos" / "eidos.yaml",
        "version: 1\nworkspace:\n  exclude:\n    - generated/**\n    - 'src/**/*.{pb,gen}.py'\n    - tmp_dir/\n",
    )
    _write(repo / "generated" / "a.py", "X = 1\n")
    _write(repo / "src" / "models" / "user.pb.py", "X = 1\n")
    _write(repo / "src" / "models" / "user.py", "X = 1\n")

    flt = RepoFileFilter.for_repo(repo)
    assert flt.has_git_root is False
    assert flt.is_excluded("generated/a.py") is True
    assert flt.is_excluded("src/models/user.pb.py") is True
    assert flt.is_excluded("src/models/user.gen.py") is True
    assert flt.is_excluded(repo / "src" / "models" / "user.pb.py") is True
    assert flt.is_excluded("src/models/user.py") is False
    assert flt.is_dir_excluded("generated") is True
    assert flt.is_dir_excluded("tmp_dir") is True
    assert flt.is_dir_excluded("src/models") is False

    excluded = flt.excluded_paths(
        ["generated/a.py", "src/models/user.pb.py", "src/models/user.py", "", "bad\x00path.py"],
        include_generated=False,
    )
    assert excluded == {"generated/a.py", "src/models/user.pb.py"}
    assert flt.excluded_paths([], include_generated=False) == set()
    assert flt.excluded_paths("generated/a.py", include_generated=False) == {"generated/a.py"}

    # Repo without eidos.yaml defaults to empty exclude list
    bare = tmp_path / "bare_repo"
    bare.mkdir()
    bare_flt = RepoFileFilter.for_repo(bare)
    assert bare_flt.is_excluded("generated/a.py") is False
    assert bare_flt.is_dir_excluded("generated") is False
    assert bare_flt.generated_or_vendored("generated/a.py") == set()


def test_repo_file_filter_gitattributes_live_snapshot_and_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """RepoFileFilter filters linguist-generated/vendored files in live, snapshot, and Git < 2.40 fallback modes."""
    repo = tmp_path / "gitattr_repo"
    _init_git_repo(repo)
    _write(repo / ".gitattributes", "*.gen.py linguist-generated=true\nvendor/** linguist-vendored\n")
    _write(repo / "src" / "pkg" / ".gitattributes", "auto.py linguist-generated\n")
    _write(repo / "src" / "schema.gen.py", "GEN = 1\n")
    _write(repo / "src" / "pkg" / "auto.py", "AUTO = 1\n")
    _write(repo / "vendor" / "lib.py", "V = 1\n")
    _write(repo / "src" / "real.py", "REAL = 1\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init gitattributes")
    c0 = _git(repo, "rev-parse", "HEAD")

    # _find_git_root_local resolves files, missing descendants, and non-git dirs
    assert _find_git_root_local(repo / "src" / "real.py") == repo.resolve()
    assert _find_git_root_local(repo / "src" / "missing_leaf.py") == repo.resolve()
    assert _find_git_root_local(tmp_path) is None

    # 1. Live mode checks root + nested .gitattributes for str, Path, and iterable inputs
    live_flt = RepoFileFilter.for_repo(repo)
    assert live_flt.has_git_root is True
    assert live_flt.generated_or_vendored("src/schema.gen.py") == {"src/schema.gen.py"}
    assert live_flt.generated_or_vendored(Path("vendor/lib.py")) == {"vendor/lib.py"}
    assert live_flt.generated_or_vendored(
        ["src/schema.gen.py", "src/pkg/auto.py", "vendor/lib.py", "src/real.py", "", "bad\x00.py"]
    ) == {"src/schema.gen.py", "src/pkg/auto.py", "vendor/lib.py"}
    assert live_flt.generated_or_vendored(["", "bad\x00.py"]) == set()

    # 2. Poison working tree .gitattributes; snapshot mode honors committed c0 strictly
    _write(repo / ".gitattributes", "src/real.py linguist-generated=true\n")
    _write(repo / "src" / "pkg" / ".gitattributes", "")
    snap_dir = tmp_path / "external_snap"
    snap_dir.mkdir()
    snap_flt = RepoFileFilter.for_repo(snap_dir, git_repo_root=repo, source_ref=c0)
    assert snap_flt.is_external_snapshot is True
    assert snap_flt.generated_or_vendored(["src/schema.gen.py", "src/pkg/auto.py", "src/real.py"]) == {
        "src/schema.gen.py",
        "src/pkg/auto.py",
    }

    # Unsafe source_ref fails closed to empty set
    for bad_ref in ("", "-bad", "HEAD main", "HEAD\n"):
        bad_flt = RepoFileFilter.for_repo(snap_dir, git_repo_root=repo, source_ref=bad_ref)
        assert bad_flt.generated_or_vendored(["src/schema.gen.py"]) == set()

    # 3. Git < 2.40 fallback via temporary index when check-attr --source fails with exit 129
    real_run = project_paths._run_git_cmd
    calls: list[list[str]] = []

    def _simulate_old_git(
        args: list[str], cwd: Path, *, input_data: str | None = None, env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        calls.append(list(args))
        if "check-attr" in args and any(a.startswith("--source=") for a in args):
            return subprocess.CompletedProcess(args, 129, "", "error: unknown option `source'")
        if "rev-parse" in args and "--end-of-options" in args:
            return subprocess.CompletedProcess(args, 129, "", "unknown option --end-of-options")
        return real_run(args, cwd, input_data=input_data, env=env)

    monkeypatch.setattr(project_paths, "_run_git_cmd", _simulate_old_git)
    fb_hits = snap_flt.generated_or_vendored(["src/schema.gen.py", "src/pkg/auto.py", "src/real.py"])
    assert fb_hits == {"src/schema.gen.py", "src/pkg/auto.py"}
    assert any("read-tree" in c for c in calls)
    assert any("--cached" in c for c in calls)

    # Fallback returns None cleanly for nonexistent ref or failed read-tree
    assert snap_flt.generated_or_vendored(["src/schema.gen.py"]) == {"src/schema.gen.py"}
    missing_ref_flt = RepoFileFilter.for_repo(snap_dir, git_repo_root=repo, source_ref="nonexistent-ref-xyz")
    assert missing_ref_flt.generated_or_vendored(["src/schema.gen.py"]) == set()

    def _fail_read_tree(
        args: list[str], cwd: Path, *, input_data: str | None = None, env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        if "read-tree" in args:
            return subprocess.CompletedProcess(args, 128, "", "fatal: read-tree failed")
        return real_run(args, cwd, input_data=input_data, env=env)

    monkeypatch.setattr(project_paths, "_run_git_cmd", _fail_read_tree)
    assert (
        _check_attr_from_tree_fallback(repo, c0, ["--stdin", "-z", "linguist-generated"], "src/schema.gen.py") is None
    )


def test_repo_file_filter_submodules_and_nested_subprojects(tmp_path: Path) -> None:
    """RepoFileFilter excludes Git submodules (.git file/dir) and nested Eidos subprojects consistently."""
    repo = tmp_path / "poly_repo"
    _init_git_repo(repo)
    _write(repo / "eidos" / "system.md", "---\ntype: tech/system\nid: SYS-ROOT\ntitle: Root\nstatus: active\n---\n")
    _write(repo / "src" / "main.py", "X = 1\n")

    # Nested Git submodule (.git file) and nested Git repo (.git dir)
    _write(repo / "libs" / "sub_file" / ".git", "gitdir: ../../.git/modules/sub_file\n")
    _write(repo / "libs" / "sub_file" / "mod.py", "A = 1\n")
    (repo / "libs" / "sub_dir" / ".git").mkdir(parents=True)
    _write(repo / "libs" / "sub_dir" / "mod.py", "B = 1\n")

    # Nested Eidos subprojects (one active, one excluded by subprojects_exclude)
    _write(
        repo / "services" / "billing" / "eidos" / "system.md",
        "---\ntype: tech/system\nid: SYS-BILL\ntitle: Billing\nstatus: active\n---\n",
    )
    _write(repo / "services" / "billing" / "src" / "charge.py", "C = 1\n")
    _write(
        repo / "examples" / "demo" / "eidos" / "system.md",
        "---\ntype: tech/system\nid: SYS-DEMO\ntitle: Demo\nstatus: active\n---\n",
    )
    _write(repo / "examples" / "demo" / "src" / "demo.py", "D = 1\n")
    _write(
        repo / "eidos" / "eidos.yaml",
        "version: 1\nworkspace:\n  subprojects_exclude:\n    - examples/**\n",
    )

    flt = RepoFileFilter.for_repo(repo, eidos_dir=Path("eidos"))
    assert flt.is_submodule_dir(repo) is False
    assert flt.is_submodule_dir(repo / "libs" / "sub_file") is True
    assert flt.is_submodule_dir(repo / "libs" / "sub_dir") is True
    assert flt.is_submodule_dir(repo / "src") is False

    assert flt.is_under_submodule("libs/sub_file/mod.py") is True
    assert flt.is_under_submodule("libs/sub_dir/mod.py") is True
    assert flt.is_under_submodule("src/main.py") is False

    assert flt.is_under_nested_subproject("services/billing/src/charge.py") is True
    assert flt.is_under_nested_subproject("examples/demo/src/demo.py") is False
    assert flt.is_under_nested_subproject("src/main.py") is False
    assert flt.is_under_nested_subproject("") is False

    batch_excl = flt.excluded_paths(
        ["libs/sub_file/mod.py", "services/billing/src/charge.py", "src/main.py"],
        include_generated=False,
        include_submodules=True,
        include_nested=True,
    )
    assert batch_excl == {"libs/sub_file/mod.py", "services/billing/src/charge.py"}

    # Explicit nested_prefixes mode (avoids disk walk)
    pref_flt = RepoFileFilter.for_repo(repo, nested_prefixes=("services/billing",))
    assert pref_flt.is_under_nested_subproject("services/billing/src/charge.py") is True
    assert pref_flt.is_under_nested_subproject("services/billing") is True
    assert pref_flt.is_under_nested_subproject("services/billing2/src/charge.py") is False

    empty_pref_flt = RepoFileFilter.for_repo(repo, nested_prefixes=())
    assert empty_pref_flt.is_under_nested_subproject("services/billing/src/charge.py") is False

    # is_test_binding_path_allowed delegates cleanly through RepoFileFilter
    ok_main, _ = is_test_binding_path_allowed("src/main.py", repo, eidos_dir=repo / "eidos")
    ok_nested, _ = is_test_binding_path_allowed("services/billing/src/charge.py", repo, eidos_dir=repo / "eidos")
    assert ok_main is True
    assert ok_nested is False


def test_repo_file_filter_monorepo_prefix_pathspecs_and_memories_integration(tmp_path: Path) -> None:
    """RepoFileFilter unifies monorepo git_repo_root prefixing and pathspec escaping for memories and gitattributes."""
    mono = tmp_path / "mono_flt"
    _init_git_repo(mono)
    sub = mono / "services" / "api"
    _write(mono / ".gitattributes", "*.gen.py linguist-generated=true\n")
    _write(sub / ".gitattributes", "src/local_auto.py linguist-generated=true\n")
    _write(sub / "eidos" / "system.md", "---\ntype: tech/system\nid: SYS-API\ntitle: API\nstatus: active\n---\n")
    _write(sub / "src" / "handler.py", "def handle() -> int:\n    return 1\n")
    _write(sub / "src" / "schema.gen.py", "GEN = 1\n")
    _write(sub / "src" / "local_auto.py", "AUTO = 1\n")
    _git(mono, "add", ".")
    _git(mono, "commit", "-m", "init subproject")
    c0 = _git(mono, "rev-parse", "HEAD")

    # Live subproject filter computes git_cwd + repo_rel_prefix and evaluates root + sub .gitattributes
    sub_flt = RepoFileFilter.for_repo(sub, eidos_dir=sub / "eidos")
    assert sub_flt.git_cwd == mono.resolve()
    assert sub_flt.repo_rel_prefix == "services/api"
    assert sub_flt.is_external_snapshot is False
    assert sub_flt.generated_or_vendored(["src/schema.gen.py", "src/local_auto.py", "src/handler.py"]) == {
        "src/schema.gen.py",
        "src/local_auto.py",
    }

    # Pathspec prefixing (instance & static) and memories.py wrapper parity
    assert sub_flt.prefix_git_pathspec("src/handler.py") == "services/api/src/handler.py"
    assert RepoFileFilter.prefix_pathspec("src/handler.py", "") == "src/handler.py"
    assert (
        RepoFileFilter.prefix_pathspec(":(literal)src/[id]/a.ts", "services/api")
        == ":(literal)services/api/src/[id]/a.ts"
    )
    assert (
        RepoFileFilter.prefix_pathspec(":(glob)src/**/*.py", "packages/[v2]") == ":(glob)packages/[[]v2[]]/src/**/*.py"
    )
    assert RepoFileFilter.prefix_pathspec("src/a.py", "packages/[v2]") == ":(literal)packages/[v2]/src/a.py"
    assert _prefix_git_pathspec(":(glob)src/*.py", "packages/[v2]") == ":(glob)packages/[[]v2[]]/src/*.py"

    # External snapshot prefix resolution variants (git_repo_root=sub, eidos_dir=sub/eidos, and generic mono root)
    snap = tmp_path / "snap_sub"
    _write(snap / "src" / "handler.py", "def handle() -> int:\n    return 2\n")
    _write(snap / "eidos" / "system.md", "---\ntype: tech/system\nid: SYS-API\ntitle: API\nstatus: active\n---\n")

    assert _resolve_git_context_and_prefix(sub, sub / "eidos", mono) == (mono.resolve(), "services/api", False)
    assert _resolve_git_context_and_prefix(snap, snap / "eidos", sub) == (mono.resolve(), "services/api", True)
    assert _resolve_git_context_and_prefix(snap, sub / "eidos", mono) == (mono.resolve(), "services/api", True)
    assert _resolve_git_context_and_prefix(snap, snap / "eidos", mono) == (mono.resolve(), "", True)

    # Snapshot RepoFileFilter on monorepo subproject honors committed .gitattributes
    snap_sub_flt = RepoFileFilter.for_repo(snap, git_repo_root=sub, source_ref=c0)
    assert snap_sub_flt.repo_rel_prefix == "services/api"
    assert snap_sub_flt.generated_or_vendored(["src/schema.gen.py", "src/local_auto.py", "src/handler.py"]) == {
        "src/schema.gen.py",
        "src/local_auto.py",
    }

    # Memory freshness evaluation uses shared prefix logic seamlessly
    _write(sub / "src" / "handler.py", "def handle() -> int:\n    return 2\n")
    _git(mono, "add", ".")
    _git(mono, "commit", "-m", "touch handler")
    fm = {
        "targets": {"paths": ["src/handler.py"]},
        "verified_commit": c0,
        "verified_at": "2026-12-01",
    }
    freshness, reason = evaluate_memory_freshness(
        snap, fm, set(), eidos_dir=sub / "eidos", git_repo_root=mono, commit_drift_threshold=1, today=date(2026, 12, 29)
    )
    assert freshness == "stale", reason
    assert "1 commits modified target path(s)" in reason


def test_boundary_validator_and_consumers_integration_and_typos_regression(tmp_path: Path) -> None:
    """boundary_validator and consumers route filtering through RepoFileFilter; Rust pub(in self) & Java record AST fixes stay accurate."""
    repo = tmp_path / "integ_repo"
    _init_git_repo(repo)
    eidos_dir = _seed_boundary_specs(
        repo,
        extra_eidos_yaml="version: 1\nworkspace:\n  exclude:\n    - src/core/excluded_mod.py\n",
    )
    _write(
        repo / ".gitattributes",
        "src/core/gen_bridge.py linguist-generated=true\nsrc/core/gen_consumer.py linguist-generated=true\n",
    )
    _write(repo / "src" / "ui" / "__init__.py", "")
    _write(repo / "src" / "ui" / "view.py", "def render_badge(label: str) -> str:\n    return label\n")
    _write(repo / "src" / "core" / "__init__.py", "")
    _write(repo / "src" / "core" / "lib.py", "def compute_total(x: int) -> int:\n    return x + 1\n")
    _write(repo / "src" / "core" / "gen_bridge.py", "from src.ui.view import render_badge\nOUT = render_badge('a')\n")
    _write(repo / "src" / "core" / "excluded_mod.py", "from src.ui.view import render_badge\nOUT = render_badge('b')\n")
    _write(
        repo / "src" / "core" / "gen_consumer.py", "from src.core.lib import compute_total\nVAL = compute_total(1)\n"
    )
    _write(
        repo / "src" / "core" / "real_consumer.py", "from src.core.lib import compute_total\nVAL = compute_total(2)\n"
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")
    c0 = _git(repo, "rev-parse", "HEAD")

    # 1. boundary_validator ignores both linguist-generated and workspace.exclude couplings
    violations, _ = evaluate_import_boundaries(eidos_dir, repo_root=repo)
    assert violations == []

    # Poison working tree .gitattributes; snapshot evaluation with source_ref=c0 still excludes gen_bridge.py
    _write(repo / ".gitattributes", "")
    snap_violations, _ = evaluate_import_boundaries(eidos_dir, repo_root=repo, git_repo_root=repo, source_ref=c0)
    assert snap_violations == []

    # Adding a real non-generated violating import IS caught by evaluate_import_boundaries
    _write(
        repo / "src" / "core" / "real_violation.py", "from src.ui.view import render_badge\nBAD = render_badge('c')\n"
    )
    real_violations, _ = evaluate_import_boundaries(eidos_dir, repo_root=repo)
    assert len(real_violations) == 1
    assert real_violations[0]["source"] == "CNT-CORE"
    assert real_violations[0]["target"] == "CNT-UI"

    # 2. consumers.find_untouched_consumers skips linguist-generated consumer in snapshot mode while flagging real_consumer.py
    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        cfg, _ = load_repo_config_with_errors(eidos_dir=eidos_dir, repo_root=repo)
        old_lib = "def compute_total(x: int) -> int:\n    return x + 1\n"
        new_lib = "def compute_total(x: int, tax: int) -> int:\n    return x + tax\n"
        hits = find_untouched_consumers(
            idx=idx,
            code_files=["src/core/lib.py"],
            versions={"src/core/lib.py": (old_lib, new_lib)},
            smap=None,
            symbol_diffs={},
            repo_config=cfg,
            git_repo_root=repo,
            source_ref=c0,
        )
        consumer_files = [h["file"] for h in hits]
        assert "src/core/real_consumer.py" in consumer_files
        assert "src/core/gen_consumer.py" not in consumer_files
    finally:
        idx.close()

    # 3. Direct regression checks for typos-cleaned Rust pub(in self) visibility & Java record param extraction
    rust_src = (
        "pub(in self) use inner::{HiddenOne, HiddenTwo as HiddenAlias};\n"
        "pub(self) use inner::AlsoHidden;\n"
        "pub use inner::{VisibleOne, VisibleTwo as VisAlias};\n"
    )
    aliases, unaliased = _extract_py_rs_reexport_aliases(rust_src, ".rs")
    assert "VisibleOne" in unaliased
    assert aliases.get("VisibleTwo") == {"VisAlias"}
    assert "HiddenOne" not in unaliased and "AlsoHidden" not in unaliased
    assert "HiddenTwo" not in aliases

    java_record = "public record PaymentRecord(String accountId, long amountCents) {}\n"
    pub_members, _cmp_members = _extract_polyglot_type_members_by_scope(java_record, ".java")
    assert pub_members.get("PaymentRecord") == {"accountId", "amountCents"}


def test_active_views_and_minimal_schema_fallback_in_resolve_and_expand(tmp_path: Path) -> None:
    """resolve.py and expand.py use active_entities/active_invariants SQLite views when present and fall back cleanly when absent."""
    # Re-export identity between expand.py and resolve.py (acyclic DAG)
    assert ctx_expand._active_entities_table is ctx_resolve._active_entities_table
    assert ctx_expand._active_invariants_table is ctx_resolve._active_invariants_table
    assert ctx_expand._active_all_entities_table is ctx_resolve._active_all_entities_table
    assert ctx_expand._has_active_entity_views is ctx_resolve._has_active_entity_views
    assert ctx_resolve._has_active_entity_views(None) is False

    repo = tmp_path / "views_repo"
    eidos_dir = repo / "eidos"
    _write(eidos_dir / "system.md", "---\ntype: tech/system\nid: SYS-V\ntitle: Views System\nstatus: active\n---\n")
    _write(
        eidos_dir / "domains" / "billing.md",
        "---\ntype: product/domain\nid: DOM-BILL\ntitle: Billing\nstatus: active\nclassification: core\n---\n",
    )
    _write(
        eidos_dir / "personas" / "operator.md",
        "---\ntype: product/persona\nid: PER-OPS\ntitle: Operator\nstatus: active\n---\n",
    )
    _write(
        eidos_dir / "design" / "tokens.md",
        "---\ntype: design/system\nid: DS-MAIN\ntitle: Main Design\nstatus: active\n"
        "tokens:\n  manifest: tokens.json\n---\n",
    )
    _write(eidos_dir / "design" / "tokens.json", '{"color": "#000"}\n')
    _write(repo / "src" / "billing.py", "def process_invoice(inv_id: str) -> bool:\n    return bool(inv_id)\n")
    _write(
        repo / "src" / "caller.py",
        "from src.billing import process_invoice\n\ndef run_job():\n    return process_invoice('1')\n",
    )
    _write(repo / "src" / "retired.py", "def legacy_charge() -> None:\n    pass\n")

    inv_active = "INV-BILL-ACTIVE-1"  # eidos:fixture
    inv_stale_retired = "INV-BILL-STALE-RET-1"  # eidos:fixture
    inv_active_pol = "INV-POL-ACTIVE-1"  # eidos:fixture
    inv_retired_pol = "INV-POL-STALE-RET-1"  # eidos:fixture
    inv_uic = "INV-UIC-ACTIVE-1"  # eidos:fixture

    _write(
        eidos_dir / "design" / "components" / "btn.md",
        "---\ntype: design/ui-component\nid: UIC-BTN\ntitle: Pay Button\nstatus: active\n"
        f"invariants:\n  - id: {inv_uic}\n    rule: Button must disable while submitting.\n---\n",
    )
    _write(
        eidos_dir / "architecture" / "containers" / "billing.md",
        "---\ntype: tech/container\nid: CNT-BILL\ntitle: Billing Container\nstatus: active\n"
        "container_type: service\nruntime: Python 3.12\ndomain: DOM-BILL\nsource_path: src/billing.py\n---\n",
    )
    _write(
        eidos_dir / "architecture" / "components" / "caller.md",
        "---\ntype: tech/component\nid: CMP-CALLER\ntitle: Billing Caller\nstatus: active\n"
        "container: CNT-BILL\ndomain: DOM-BILL\nsource_path: src/caller.py\n---\n",
    )
    _write(
        eidos_dir / "architecture" / "components" / "retired.md",
        "---\ntype: tech/component\nid: CMP-RET\ntitle: Retired Billing\nstatus: retired\n"
        "container: CNT-BILL\ndomain: DOM-BILL\nsource_path: src/retired.py\n"
        f"invariants:\n  - id: {inv_stale_retired}\n    rule: Retired invariant rule.\n---\n",
    )
    _write(
        eidos_dir / "architecture" / "contracts" / "billing-api.md",
        "---\ntype: tech/contract\nid: CTR-BILL\ntitle: Billing API\nstatus: active\n"
        "protocol: rest\ncontainer: CNT-BILL\n---\n",
    )
    _write(
        eidos_dir / "domains" / "billing" / "capabilities" / "invoicing.md",
        "---\ntype: product/capability\nid: CAP-INV\ntitle: Invoicing\nstatus: active\ndomain: DOM-BILL\n"
        "business:\n  personas: [PER-OPS]\n  policies: [POL-ACT, POL-RET]\n"
        "technical:\n  containers: [CNT-BILL]\n  contracts: [CTR-BILL]\n  invariants:\n"
        f"    - id: {inv_active}\n      rule: Invoice IDs must be non-empty.\n---\n",
    )
    _write(
        eidos_dir / "policies" / "active.md",
        "---\ntype: product/policy\nid: POL-ACT\ntitle: Active Billing Policy\nstatus: active\n"
        f"category: compliance\nseverity: blocking\ninvariants:\n  - id: {inv_active_pol}\n    rule: Keep audit logs.\n---\n",
    )
    _write(
        eidos_dir / "policies" / "retired.md",
        "---\ntype: product/policy\nid: POL-RET\ntitle: Retired Billing Policy\nstatus: retired\n"
        f"category: compliance\nseverity: blocking\ninvariants:\n  - id: {inv_retired_pol}\n    rule: Old audit rule.\n---\n",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        # Simulate stale cache rows where retired parents' invariants still carry status='active'
        with conn:
            conn.execute(
                "UPDATE entities SET status = 'active' WHERE id IN (?, ?);",
                (inv_stale_retired, inv_retired_pol),
            )

        assert has_active_entity_views(conn) is True
        assert ctx_resolve._active_entities_table(conn) == "active_entities"
        assert ctx_resolve._active_invariants_table(conn) == "active_invariants"
        assert "active_entities" in ctx_resolve._active_all_entities_table(conn)
        assert "active_invariants" in ctx_resolve._active_all_entities_table(conn)

        def _run_slice_matrix(connection: sqlite3.Connection) -> dict[str, Any]:
            sl_file = build_tiered_context_slice(
                idx, files=["src/billing.py"], tier="guardrails", use_semantic=False, conn=connection
            )
            sl_ret_file = build_tiered_context_slice(
                idx, files=["src/retired.py"], tier="guardrails", use_semantic=False, conn=connection
            )
            sl_comp = build_tiered_context_slice(
                idx, component="CNT-BILL", tier="deep", use_semantic=False, conn=connection
            )
            sl_ret_comp = build_tiered_context_slice(
                idx, component="CMP-RET", tier="guardrails", use_semantic=False, conn=connection
            )
            sl_ret_inv = build_tiered_context_slice(
                idx, component=inv_retired_pol, tier="guardrails", use_semantic=False, conn=connection
            )
            sl_act_inv = build_tiered_context_slice(
                idx, component=inv_active, tier="guardrails", use_semantic=False, conn=connection
            )
            sl_pol_inv = build_tiered_context_slice(
                idx, component=inv_active_pol, tier="guardrails", use_semantic=False, conn=connection
            )
            sl_uic_inv = build_tiered_context_slice(
                idx, component=inv_uic, tier="guardrails", use_semantic=False, conn=connection
            )
            sl_ctr = build_tiered_context_slice(
                idx, component="CTR-BILL", tier="guardrails", use_semantic=False, conn=connection
            )
            sl_dom = build_tiered_context_slice(
                idx, component="DOM-BILL", tier="guardrails", use_semantic=False, conn=connection
            )
            sl_per = build_tiered_context_slice(
                idx, component="PER-OPS", tier="guardrails", use_semantic=False, conn=connection
            )
            sl_task = build_tiered_context_slice(
                idx, task="process_invoice legacy_charge", tier="guardrails", use_semantic=False, conn=connection
            )
            sl_all = build_tiered_context_slice(idx, tier="guardrails", use_semantic=False, conn=connection)
            sl_tok = build_tiered_context_slice(
                idx, files=["eidos/design/tokens.json"], tier="guardrails", use_semantic=False, conn=connection
            )
            return {
                "file_comps": [c["id"] for c in sl_file.components],
                "file_invs": sorted(i["id"] for i in sl_file.invariants),
                "file_pols": [p["id"] for p in sl_file.policies],
                "ret_file_comps": [c["id"] for c in sl_ret_file.components],
                "comp_ctrs": [c["id"] for c in sl_comp.contracts],
                "ret_comp_comps": [c["id"] for c in sl_ret_comp.components],
                "ret_inv_invs": [i["id"] for i in sl_ret_inv.invariants],
                "act_inv_caps": [c["id"] for c in sl_act_inv.capabilities],
                "pol_inv_pols": [p["id"] for p in sl_pol_inv.policies],
                "uic_inv_reasons": sorted(sl_uic_inv.matched_reasons.keys()),
                "ctr_comps": [c["id"] for c in sl_ctr.components],
                "dom_comps": sorted(c["id"] for c in sl_dom.components),
                "per_caps": [c["id"] for c in sl_per.capabilities],
                "task_comps": [c["id"] for c in sl_task.components],
                "all_comps": sorted(c["id"] for c in sl_all.components),
                "tok_reasons": sorted(sl_tok.matched_reasons.keys()),
            }

        view_results = _run_slice_matrix(conn)
        assert "CNT-BILL" in view_results["file_comps"]
        assert "CMP-RET" not in view_results["file_comps"]
        assert inv_active in view_results["file_invs"]
        assert inv_active_pol in view_results["file_invs"]
        assert inv_stale_retired not in view_results["file_invs"]
        assert inv_retired_pol not in view_results["file_invs"]
        assert view_results["file_pols"] == ["POL-ACT"]
        assert view_results["ret_file_comps"] == []
        assert view_results["comp_ctrs"] == ["CTR-BILL"]
        assert view_results["ret_comp_comps"] == []
        assert view_results["ret_inv_invs"] == []
        assert "CAP-INV" in view_results["act_inv_caps"]
        assert view_results["pol_inv_pols"] == ["POL-ACT"]
        assert "UIC-BTN" in view_results["uic_inv_reasons"]
        assert "CNT-BILL" in view_results["ctr_comps"]
        assert "CMP-RET" not in view_results["dom_comps"]
        assert "CAP-INV" in view_results["per_caps"]
        assert "CNT-BILL" in view_results["task_comps"]
        assert "CMP-RET" not in view_results["task_comps"]
        assert "CMP-RET" not in view_results["all_comps"]
        assert "DS-MAIN" in view_results["tok_reasons"]

        # Drop active views to simulate a legacy/minimal schema DB -> fallback path MUST produce identical results!
        with conn:
            conn.execute("DROP VIEW active_entities;")
            conn.execute("DROP VIEW active_invariants;")

        assert has_active_entity_views(conn) is False
        assert ctx_resolve._active_entities_table(conn).startswith("(SELECT * FROM entities WHERE ")
        assert ctx_resolve._active_invariants_table(conn).startswith("(SELECT * FROM entities e WHERE ")
        assert ctx_resolve._active_all_entities_table(conn).startswith("(SELECT * FROM entities e WHERE ")

        fallback_results = _run_slice_matrix(conn)
        assert fallback_results == view_results
    finally:
        idx.close()

    # Minimal in-memory DB without entities table exercises OperationalError fallback in _resolve_task_symbol_path_and_ref_hits
    mem_conn = sqlite3.connect(":memory:")
    mem_conn.row_factory = sqlite3.Row
    try:
        mem_conn.execute("CREATE TABLE code_symbols (symbol TEXT, entity_id TEXT, kind TEXT, is_test INTEGER);")
        mem_conn.execute(
            "INSERT INTO code_symbols (symbol, entity_id, kind, is_test) VALUES ('render_widget', 'CMP-UI', 'function', 0);"
        )
        hits = ctx_resolve._resolve_task_symbol_path_and_ref_hits(mem_conn.cursor(), "Fix render_widget crash")
        assert hits and hits[0][0] == "CMP-UI"
    finally:
        mem_conn.close()

    # Full schema in-memory DB exercises active_invariants parent check with empty file_path + source_id
    full_mem = sqlite3.connect(":memory:")
    full_mem.row_factory = sqlite3.Row
    try:
        ensure_cache_schema(full_mem)
        inv_good = "INV-MEM-GOOD"  # eidos:fixture
        inv_bad = "INV-MEM-BAD"  # eidos:fixture
        full_mem.execute(
            "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) VALUES (?, ?, ?, ?, ?, ?, ?);",
            ("POL-OLD", "product/policy", "Old", "retired", None, "", "{}"),
        )
        full_mem.execute(
            "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) VALUES (?, ?, ?, ?, ?, ?, ?);",
            ("POL-NEW", "product/policy", "New", "active", None, "", "{}"),
        )
        full_mem.execute(
            "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) VALUES (?, ?, ?, ?, ?, ?, ?);",
            (inv_good, "invariant", "Good", "active", None, "", orjson.dumps({"source_id": "POL-NEW"}).decode()),
        )
        full_mem.execute(
            "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) VALUES (?, ?, ?, ?, ?, ?, ?);",
            (inv_bad, "invariant", "Bad", "active", None, "", orjson.dumps({"source_id": "POL-OLD"}).decode()),
        )
        full_mem.commit()
        inv_tbl = ctx_resolve._active_invariants_table(full_mem)
        assert inv_tbl == "active_invariants"
        rows = [r["id"] for r in full_mem.execute(f"SELECT id FROM {inv_tbl};").fetchall()]
        assert rows == [inv_good]
        assert (
            ctx_resolve._fetch_task_entity_hit(full_mem.cursor(), inv_bad, provenance="fts_bm25", reason_tag="t")
            is None
        )
        hit_good = ctx_resolve._fetch_task_entity_hit(
            full_mem.cursor(), inv_good, provenance="fts_bm25", reason_tag="t"
        )
        assert hit_good is not None and hit_good["id"] == inv_good
    finally:
        full_mem.close()
