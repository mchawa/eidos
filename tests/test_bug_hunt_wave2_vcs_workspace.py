"""Wave 2 regression tests hardening Git ref safety, commit-range drift snapshots, consumers, invariants, and workspace globs."""

from __future__ import annotations

import contextlib
import os
import sqlite3
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import eidos.core.workspace.project as project_mod
import eidos.vcs.drift as drift_mod
from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.index.sync import sync_index
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.workspace.assets import render_spec_template
from eidos.core.workspace.config import CONFIG_FILENAME, find_config_file, load_repo_config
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
from eidos.vcs.consumers import find_untouched_consumers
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
    extract_invariants_and_verify,
)
from eidos.vcs.snapshot import (
    _head_tree_has_symlink,
    _load_head_commit_config,
    _materialize_head_snapshot,
    _materialize_snapshot_symlink,
    _safe_extract_member,
)
from eidos.vcs.structural import _SpecDiffInspector, _SymbolMapCache


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Wave2 Test",
        "GIT_AUTHOR_EMAIL": "wave2@example.com",
        "GIT_COMMITTER_NAME": "Wave2 Test",
        "GIT_COMMITTER_EMAIL": "wave2@example.com",
    }
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True)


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

    def _git_pre_240_check_attr(cmd: list[str], *a: object, **kw: object) -> subprocess.CompletedProcess[str]:
        if isinstance(cmd, list) and "check-attr" in cmd and any(str(x).startswith("--source=") for x in cmd):
            return subprocess.CompletedProcess(cmd, 129, stdout="", stderr="error: unknown option `source=HEAD'\n")
        return real_subproc_run(cmd, *a, **kw)  # type: ignore[arg-type]

    orig_proj_run = project_mod.subprocess.run
    project_mod.subprocess.run = _git_pre_240_check_attr  # type: ignore[assignment]
    try:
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
        project_mod.subprocess.run = orig_proj_run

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
        versions = {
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
