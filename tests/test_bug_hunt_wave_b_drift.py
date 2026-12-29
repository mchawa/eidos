"""Regression tests for Bug Hunt v1.3.1 Wave B: Drift, Snapshot Co-Change, Invariants,
linguist-generated Filtering, Wildcard Re-Exports, Cross-Layer Deleted Path Refs, Config base_ref,
and Monorepo Multi-Project JSON Aggregation (B9, B11, B12, B17, B18, B22, B23).
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from eidos.cli.main import app as cli_app
from eidos.core.index.graph.graph_index import get_architectural_index
from eidos.core.index.sync import sync_index
from eidos.core.index.sync.cochange import (
    _bind_index_cochange_git_source,
    _get_index_cochange_git_source,
    _resolve_git_commit_sha,
    is_cochange_dirty,
    sync_git_cochange,
)
from eidos.core.workspace.config import (
    ConfigValidationError,
    load_repo_config,
    load_repo_config_with_errors,
    parse_config_yaml_text,
)
from eidos.vcs.cross_layer import _delta_targets_system_spec
from eidos.vcs.drift import detect_drift
from eidos.vcs.structural import _has_effective_structural_diff, _SymbolMapCache


def _git(cwd: Path, *args: str, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Eidos Test",
        "GIT_AUTHOR_EMAIL": "test@eidos.dev",
        "GIT_COMMITTER_NAME": "Eidos Test",
        "GIT_COMMITTER_EMAIL": "test@eidos.dev",
    }
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Eidos Test")
    _git(repo, "config", "user.email", "test@eidos.dev")


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _commit_all(repo: Path, msg: str, *, ts: int | None = None) -> str:
    _git(repo, "add", "-A")
    extra = {"GIT_AUTHOR_DATE": f"{ts} +0000", "GIT_COMMITTER_DATE": f"{ts} +0000"} if ts is not None else None
    _git(repo, "commit", "-m", msg, env_extra=extra)
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


def _base_system_md(sys_id: str = "SYS-TEST") -> str:
    return (
        "---\n"
        "type: product/system\n"
        f"id: {sys_id}\n"
        "title: Test System\n"
        "status: active\n"
        "archetypes:\n"
        "  - library\n"
        "---\n\n"
        "# Test System\n"
    )


def _container_md(
    cnt_id: str,
    title: str,
    source_paths: list[str],
    *,
    tier: str | None = None,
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
        "container_type: library",
        "runtime: python",
    ]
    if tier:
        lines.append(f"tier: {tier}")
    lines.append("source_path:")
    for sp in source_paths:
        lines.append(f"  - {sp}")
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


def _domain_md(dom_id: str = "DOM-CORE", title: str = "Core Domain") -> str:
    return f"---\ntype: product/domain\nid: {dom_id}\ntitle: {title}\nstatus: active\nclassification: core\n---\n\n# {title}\n"


# ---------------------------------------------------------------------------
# B9: Commit-range drift preserves Git co-change tables & Tier-4 affected_tests
# ---------------------------------------------------------------------------


def test_b9_commit_range_drift_preserves_git_cochange_and_tier4_tests(tmp_path: Path) -> None:
    """Commit-range detect_drift must read co-change from real Git history up to head_ref on both fresh and warm caches."""
    repo = tmp_path / "repo_b9"
    _init_git_repo(repo)

    _write(repo / "eidos" / "system.md", _base_system_md())
    _write(
        repo / "eidos" / "architecture" / "containers" / "cnt-app.md",
        _container_md("CNT-APP", "App", ["src/**"]),
    )
    _write(repo / "src" / "__init__.py", "")
    _write(repo / "src" / "a.py", "def alpha(x: int) -> int:\n    return x\n")
    _write(repo / "src" / "b.py", "def beta(x: int) -> int:\n    return x\n")
    _write(repo / "src" / "c.py", "def gamma(x: int) -> int:\n    return x\n")
    _write(
        repo / "tests" / "test_b.py",
        "from src.b import beta\n\ndef test_beta():\n    assert beta(2) == 4\n",
    )
    base_ts = 1_760_000_000
    _commit_all(repo, "init", ts=base_ts)

    # 25 background commits on src/c.py to make co-change lift between src/a.py and src/b.py high
    for i in range(1, 26):
        _write(repo / "src" / "c.py", f"def gamma(x: int) -> int:\n    return x + {i}\n")
        _commit_all(repo, f"bg {i}", ts=base_ts + i * 3600)

    # 4 co-change commits touching src/a.py and src/b.py together
    for j in range(1, 5):
        _write(repo / "src" / "a.py", f"def alpha(x: int) -> int:\n    return x + {10 + j}\n")
        _write(repo / "src" / "b.py", f"def beta(x: int) -> int:\n    return x * {10 + j}\n")
        _commit_all(repo, f"cochange {j}", ts=base_ts + (30 + j) * 3600)

    c_base = _git(repo, "rev-parse", "HEAD").stdout.strip()

    # Commit a body-only edit to src/a.py (c_base..c_head)
    _write(repo / "src" / "a.py", "def alpha(x: int) -> int:\n    return x + 99\n")
    c_head = _commit_all(repo, "edit a", ts=base_ts + 40 * 3600)

    # 1. Fresh cache (no eidos/.cache/index.db on disk)
    assert not (repo / "eidos" / ".cache" / "index.db").exists()
    res_fresh = detect_drift(repo, base_ref=c_base, head_ref=c_head)
    tier4_fresh = [t for t in res_fresh.affected_tests if t.get("tier") == "git_cochange_sibling_tests"]
    assert any(t.get("target") == "tests/test_b.py" and t.get("tier_rank") == 4 for t in tier4_fresh), (
        f"Expected Tier-4 tests/test_b.py on fresh cache, got: {res_fresh.affected_tests}"
    )

    # 2. Warm cache (pre-synced eidos/.cache/index.db copied into snapshot)
    idx = get_architectural_index(repo_root=repo, eidos_dir=repo / "eidos")
    idx.sync(force=True)
    idx.close()
    assert (repo / "eidos" / ".cache" / "index.db").is_file()

    res_warm = detect_drift(repo, base_ref=c_base, head_ref=c_head)
    tier4_warm = [t for t in res_warm.affected_tests if t.get("tier") == "git_cochange_sibling_tests"]
    assert any(t.get("target") == "tests/test_b.py" and t.get("tier_rank") == 4 for t in tier4_warm), (
        f"Expected Tier-4 tests/test_b.py on warm cache, got: {res_warm.affected_tests}"
    )

    # 3. Warm cache ahead of head_ref: add another commit c_newer, sync cache at c_newer, evaluate c_base..c_head
    _write(repo / "src" / "c.py", "def gamma(x: int) -> int:\n    return x + 500\n")
    _commit_all(repo, "newer commit", ts=base_ts + 45 * 3600)
    idx2 = get_architectural_index(repo_root=repo, eidos_dir=repo / "eidos")
    idx2.sync()
    idx2.close()

    res_older_head = detect_drift(repo, base_ref=c_base, head_ref=c_head)
    tier4_older = [t for t in res_older_head.affected_tests if t.get("tier") == "git_cochange_sibling_tests"]
    assert any(t.get("target") == "tests/test_b.py" and t.get("tier_rank") == 4 for t in tier4_older)


def test_b9_cochange_git_source_helpers_and_direct_sync_index_kwargs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise bind/get helpers, _resolve_git_commit_sha guards, is_cochange_dirty, and direct sync_index kwargs."""
    import eidos.core.index.sync.cochange as cc_mod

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

    def _rc129_fallback(cmd, **kwargs):
        calls["n"] += 1
        if "--end-of-options" in cmd:
            return subprocess.CompletedProcess(cmd, 129, stdout="", stderr="unknown option")
        return subprocess.CompletedProcess(cmd, 0, stdout=f"{fake_sha}\n", stderr="")

    monkeypatch.setattr(cc_mod.subprocess, "run", _rc129_fallback)
    assert _resolve_git_commit_sha(tmp_path, "HEAD") == fake_sha
    assert calls["n"] == 2

    def _raise_oserror(cmd, **kwargs):
        raise OSError("git missing")

    monkeypatch.setattr(cc_mod.subprocess, "run", _raise_oserror)
    assert _resolve_git_commit_sha(tmp_path, "HEAD") is None
    monkeypatch.setattr(cc_mod.subprocess, "run", real_run)

    # Direct sync_index(..., git_repo_root=..., head_ref=...) against a .git-less snapshot copy
    repo = tmp_path / "git_src"
    _init_git_repo(repo)
    _write(repo / "eidos" / "system.md", _base_system_md())
    _write(repo / "eidos" / "architecture" / "containers" / "cnt-a.md", _container_md("CNT-A", "A", ["src/**"]))
    _write(repo / "src" / "x.py", "def fx(): return 1\n")
    _write(repo / "src" / "y.py", "def fy(): return 1\n")
    for i in range(6):
        _write(repo / "src" / "x.py", f"def fx(): return {i}\n")
        _write(repo / "src" / "y.py", f"def fy(): return {i}\n")
        _commit_all(repo, f"c{i}", ts=1_760_100_000 + i * 600)
    head_sha = _git(repo, "rev-parse", "HEAD").stdout.strip().lower()
    assert _resolve_git_commit_sha(repo, "HEAD") == head_sha

    snap = tmp_path / "snap_copy"
    _write(snap / "eidos" / "system.md", _base_system_md())
    _write(snap / "eidos" / "architecture" / "containers" / "cnt-a.md", _container_md("CNT-A", "A", ["src/**"]))
    _write(snap / "src" / "x.py", "def fx(): return 5\n")
    _write(snap / "src" / "y.py", "def fy(): return 5\n")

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

        # Also test direct sync_git_cochange with non-git git_repo_root -> non_git
        ng_res = sync_git_cochange(conn, snap, git_repo_root=tmp_path / "not_a_git_dir", head_ref="HEAD")
        assert ng_res["mode"] == "non_git"
        # And recover via explicit git_repo_root without head_ref (uses read_git_head_sha)
        ok_res = sync_git_cochange(conn, snap, eidos_dir=snap / "eidos", git_repo_root=repo, head_ref=None)
        assert ok_res["mode"] == "full_rebuild"
    finally:
        snap_idx.close()


# ---------------------------------------------------------------------------
# B11: extract_invariants_and_verify scans eidos/product/
# ---------------------------------------------------------------------------


def test_b11_extract_invariants_scans_eidos_product_dir(tmp_path: Path) -> None:
    """Capabilities and policies under eidos/product/ must be scanned for invariants without false orphans."""
    repo = tmp_path / "repo_b11"
    _init_git_repo(repo)

    _write(repo / "eidos" / "system.md", _base_system_md())
    _write(repo / "eidos" / "domains" / "dom-billing.md", _domain_md("DOM-BILLING", "Billing"))
    _write(
        repo / "eidos" / "architecture" / "containers" / "cnt-billing.md",
        _container_md("CNT-BILLING", "Billing", ["src/**"]),
    )
    _write(
        repo / "eidos" / "product" / "cap-billing.md",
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
        "    - id: INV-BILL-NO-NEG\n"  # eidos:fixture
        "      rule: Amounts must never be negative.\n"
        "      test_binding: tests/test_billing.py::test_no_neg\n"
        "    - id: INV-BILL-BROKEN\n"  # eidos:fixture
        "      rule: Missing test binding must be caught.\n"
        "      test_binding: tests/test_billing.py::test_does_not_exist\n"
        "---\n\n"
        "# Billing Capability\n",
    )
    _write(
        repo / "eidos" / "product" / "pol-limits.md",
        "---\n"
        "type: product/policy\n"
        "id: POL-LIMITS\n"
        "title: Billing Limits Policy\n"
        "status: active\n"
        "category: architecture\n"
        "invariants:\n"
        "  - id: INV-POL-CAP\n"  # eidos:fixture
        "    rule: Policy invariant under eidos/product/ is verified.\n"
        "    test_binding: tests/test_billing.py::test_pol_cap\n"
        "---\n\n"
        "# Billing Limits Policy\n",
    )
    _write(repo / "src" / "billing.py", "def charge(amount: int) -> int:\n    return max(0, amount)\n")
    _write(
        repo / "tests" / "test_billing.py",
        "def test_no_neg():\n"
        "    # INV-BILL-NO-NEG\n"  # eidos:fixture
        "    assert True\n\n"
        "def test_pol_cap():\n"
        "    # INV-POL-CAP\n"  # eidos:fixture
        "    assert True\n",
    )
    _commit_all(repo, "init")

    res = detect_drift(repo, uncommitted=True)
    assert res.validation_errors == [
        e
        for e in res.validation_errors
        if "INV-BILL-BROKEN" in e or "test_does_not_exist" in e  # eidos:fixture
    ]
    extracted_ids = {inv.invariant_id for inv in res.invariants}
    assert extracted_ids == {"INV-BILL-NO-NEG", "INV-BILL-BROKEN", "INV-POL-CAP"}  # eidos:fixture
    assert res.orphan_invariants == []
    assert [inv.invariant_id for inv in res.uncovered_invariants] == ["INV-BILL-BROKEN"]  # eidos:fixture
    assert res.is_clean is False

    # Bind the missing invariant test and verify clean pass
    _write(
        repo / "tests" / "test_billing.py",
        "def test_no_neg():\n"
        "    # INV-BILL-NO-NEG\n"  # eidos:fixture
        "    assert True\n\n"
        "def test_does_not_exist():\n"
        "    # INV-BILL-BROKEN\n"  # eidos:fixture
        "    assert True\n\n"
        "def test_pol_cap():\n"
        "    # INV-POL-CAP\n"  # eidos:fixture
        "    assert True\n",
    )
    res_clean = detect_drift(repo, uncommitted=True)
    assert res_clean.validation_errors == []
    assert res_clean.orphan_invariants == []
    assert res_clean.uncovered_invariants == []
    assert res_clean.is_clean is True


# ---------------------------------------------------------------------------
# B12: .gitattributes linguist-generated=true excluded from boundaries, ratchets, and consumers
# ---------------------------------------------------------------------------


def _setup_b12_repo(repo: Path, *, ratchet_max: int | None = None) -> None:
    _init_git_repo(repo)
    _write(repo / "eidos" / "system.md", _base_system_md())
    ratchet_yaml = ""
    if ratchet_max is not None:
        ratchet_yaml = (
            "  ratchet_baseline:\n"
            "    - source: CNT-CORE\n"
            "      target: CNT-UI\n"
            f"      max_imports: {ratchet_max}\n"
            "      reason: legacy coupling\n"
        )
    _write(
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
    _write(
        repo / "eidos" / "architecture" / "containers" / "cnt-core.md",
        _container_md("CNT-CORE", "Core", ["src/core/**"], tier="core"),
    )
    _write(
        repo / "eidos" / "architecture" / "containers" / "cnt-ui.md",
        _container_md("CNT-UI", "UI", ["src/ui/**"], tier="presentation"),
    )
    _write(
        repo / ".gitattributes",
        "src/core/gen_bad.py linguist-generated=true\nsrc/core/gen_consumer.py linguist-generated=true\n",
    )
    _write(repo / "src" / "__init__.py", "")
    _write(repo / "src" / "core" / "__init__.py", "")
    _write(repo / "src" / "ui" / "__init__.py", "")
    _write(repo / "src" / "ui" / "widget.py", "def render_widget(x: int) -> str:\n    return str(x)\n")
    _write(repo / "src" / "core" / "gen_bad.py", "from src.ui.widget import render_widget\nOUT = render_widget(1)\n")
    _write(
        repo / "src" / "core" / "gen_consumer.py",
        "from src.ui.widget import render_widget\nGEN = render_widget(2)\n",
    )
    _write(
        repo / "src" / "ui" / "real_consumer.py",
        "from src.ui.widget import render_widget\nREAL = render_widget(3)\n",
    )


def test_b12_linguist_generated_excluded_from_boundaries_and_consumers_both_modes(tmp_path: Path) -> None:
    """linguist-generated=true files must never trigger boundary_violations or untouched_consumers in uncommitted or commit-range modes."""
    repo = tmp_path / "repo_b12"
    _setup_b12_repo(repo)
    c_base = _commit_all(repo, "init")

    # Modify render_widget body (triggers untouched_consumers check on callers)
    _write(repo / "src" / "ui" / "widget.py", "def render_widget(x: int) -> str:\n    return f'v2:{x}'\n")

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
    c_head = _commit_all(repo, "update widget")
    res_rng = detect_drift(repo, base_ref=c_base, head_ref=c_head)
    assert res_rng.validation_errors == []
    assert res_rng.boundary_violations == [], f"Unexpected boundary violations: {res_rng.boundary_violations}"
    assert res_rng.is_clean is True
    consumer_files_rng = {c["file"] for c in res_rng.untouched_consumers}
    assert "src/ui/real_consumer.py" in consumer_files_rng
    assert "src/core/gen_bad.py" not in consumer_files_rng
    assert "src/core/gen_consumer.py" not in consumer_files_rng


def test_b12_mixed_generated_and_real_violations_plus_ratchet_counts(tmp_path: Path) -> None:
    """When generated and hand-written violations coexist, only hand-written imports count toward violations and ratchets."""
    # Case A: No ratchet, mixed generated + hand-written forbidden imports -> only hand-written reported
    repo_mix = tmp_path / "repo_b12_mix"
    _setup_b12_repo(repo_mix, ratchet_max=None)
    _write(repo_mix / "src" / "core" / "real_bad.py", "from src.ui.widget import render_widget\nX = render_widget(1)\n")
    _commit_all(repo_mix, "init")
    res_mix = detect_drift(repo_mix, uncommitted=True)
    assert len(res_mix.boundary_violations) == 1
    assert res_mix.boundary_violations[0]["observed_imports"] == 1
    assert all(
        "gen_bad.py" not in ev and "gen_consumer.py" not in ev for ev in res_mix.boundary_violations[0]["evidence"]
    )
    assert any("real_bad.py" in ev for ev in res_mix.boundary_violations[0]["evidence"])

    # Case B: Ratchet max_imports=1 with 1 real + 2 generated -> raw=3 > 1, filtered=1 == 1 -> clean, no shrink
    repo_eq = tmp_path / "repo_b12_eq"
    _setup_b12_repo(repo_eq, ratchet_max=1)
    _write(repo_eq / "src" / "core" / "real_bad.py", "from src.ui.widget import render_widget\nX = render_widget(1)\n")
    _commit_all(repo_eq, "init")
    res_eq = detect_drift(repo_eq, uncommitted=True)
    assert res_eq.boundary_violations == []
    assert res_eq.ratchet_shrink_candidates == []
    assert res_eq.is_clean is True

    # Case C: Ratchet max_imports=3 with 1 real + 2 generated -> raw=3 == 3 (silent), filtered=1 < 3 -> shrink to 1
    repo_sh = tmp_path / "repo_b12_shrink"
    _setup_b12_repo(repo_sh, ratchet_max=3)
    _write(repo_sh / "src" / "core" / "real_bad.py", "from src.ui.widget import render_widget\nX = render_widget(1)\n")
    _commit_all(repo_sh, "init")
    res_sh = detect_drift(repo_sh, uncommitted=True)
    assert res_sh.boundary_violations == []
    assert len(res_sh.ratchet_shrink_candidates) == 1
    assert res_sh.ratchet_shrink_candidates[0]["observed_imports"] == 1
    assert res_sh.ratchet_shrink_candidates[0]["suggested_max_imports"] == 1

    # Case D: Ratchet max_imports=2 with 0 real + 2 generated -> raw=2 == 2, filtered=0 -> remove_entry
    repo_zero = tmp_path / "repo_b12_zero"
    _setup_b12_repo(repo_zero, ratchet_max=2)
    _commit_all(repo_zero, "init")
    res_zero = detect_drift(repo_zero, uncommitted=True)
    assert res_zero.boundary_violations == []
    assert len(res_zero.ratchet_shrink_candidates) == 1
    assert res_zero.ratchet_shrink_candidates[0]["observed_imports"] == 0
    assert res_zero.ratchet_shrink_candidates[0]["action"] == "remove_entry"

    # Case E: Ratchet max_imports=1 with 2 real + 2 generated -> raw=4, filtered=2 > 1 -> violation obs=2
    repo_over = tmp_path / "repo_b12_over"
    _setup_b12_repo(repo_over, ratchet_max=1)
    _write(
        repo_over / "src" / "core" / "real_bad.py", "from src.ui.widget import render_widget\nX = render_widget(1)\n"
    )
    _write(
        repo_over / "src" / "core" / "real_bad2.py", "from src.ui.widget import render_widget\nY = render_widget(2)\n"
    )
    _commit_all(repo_over, "init")
    res_over = detect_drift(repo_over, uncommitted=True)
    assert len(res_over.boundary_violations) == 1
    assert res_over.boundary_violations[0]["observed_imports"] == 2

    # Case F: Ratchet max_imports=5 with 1 real + 2 generated -> raw shrink obs=3, filtered shrink obs=1
    repo_sh2 = tmp_path / "repo_b12_shrink2"
    _setup_b12_repo(repo_sh2, ratchet_max=5)
    _write(repo_sh2 / "src" / "core" / "real_bad.py", "from src.ui.widget import render_widget\nX = render_widget(1)\n")
    _commit_all(repo_sh2, "init")
    res_sh2 = detect_drift(repo_sh2, uncommitted=True)
    assert res_sh2.boundary_violations == []
    assert len(res_sh2.ratchet_shrink_candidates) == 1
    assert res_sh2.ratchet_shrink_candidates[0]["observed_imports"] == 1

    # Case G: Ratchet max_imports=1 with 0 real + 2 generated via violation-drop -> shrink remove_entry
    repo_drop = tmp_path / "repo_b12_drop"
    _setup_b12_repo(repo_drop, ratchet_max=1)
    _commit_all(repo_drop, "init")
    res_drop = detect_drift(repo_drop, uncommitted=True)
    assert res_drop.boundary_violations == []
    assert len(res_drop.ratchet_shrink_candidates) == 1
    assert res_drop.ratchet_shrink_candidates[0]["observed_imports"] == 0
    assert res_drop.ratchet_shrink_candidates[0]["action"] == "remove_entry"


# ---------------------------------------------------------------------------
# B17: Planned Mode pre-apply SpecDelta covers unmapped code for new container/component or system.md
# ---------------------------------------------------------------------------


def _delta_md(delta_id: str, title: str, mutations_yaml: str, *, kind: str = "feature") -> str:
    return (
        "---\n"
        "type: delta/mutation\n"
        f"id: {delta_id}\n"
        f"title: {title}\n"
        "status: proposed\n"
        "intent:\n"
        f"  kind: {kind}\n"
        f"  motivation: {title}\n"
        "mutations:\n"
        f"{mutations_yaml}"
        "---\n\n"
        f"# {title}\n"
    )


def test_b17_planned_mode_pre_apply_delta_covers_unmapped_code(tmp_path: Path) -> None:
    """Valid pre-apply SpecDelta targeting SYS-* or architecture/(containers|components) add clears unmapped drift."""
    repo = tmp_path / "repo_b17"
    _init_git_repo(repo)
    _write(repo / "eidos" / "system.md", _base_system_md("SYS-T"))
    _write(
        repo / "eidos" / "architecture" / "containers" / "cnt-core.md",
        _container_md("CNT-CORE", "Core", ["src/core/**"]),
    )
    _write(repo / "src" / "core" / "init.py", "def boot() -> int:\n    return 1\n")
    _commit_all(repo, "init")

    # Add unmapped code file under new billing/ directory
    _write(repo / "billing" / "pay.py", "def charge(amount: int) -> int:\n    return amount\n")
    delta_path = repo / "eidos" / "deltas" / "dlt-2026-001-billing.md"

    # 1. Exact repro: modify SYS-T + add container spec
    _write(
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
    res_both = detect_drift(repo, uncommitted=True)
    assert res_both.workflow_mode == "planned"
    assert res_both.validation_errors == []
    assert res_both.unmapped_code_files == []
    assert res_both.drift_detected is False
    assert res_both.is_clean is True

    # 2. Only target: SYS-T (ID-only system spec reference)
    _write(
        delta_path,
        _delta_md(
            "DLT-2026-001-BILLING",
            "System Update",
            "  - operation: modify\n    target: SYS-T\n",
        ),
    )
    res_sys = detect_drift(repo, uncommitted=True)
    assert res_sys.validation_errors == []
    assert res_sys.unmapped_code_files == []
    assert res_sys.is_clean is True

    # 3. Only add mutation under architecture/components/
    _write(
        delta_path,
        _delta_md(
            "DLT-2026-001-BILLING",
            "Add Billing Component",
            "  - operation: add\n    target: eidos/architecture/components/cmp-billing.md\n",
        ),
    )
    res_cmp_add = detect_drift(repo, uncommitted=True)
    assert res_cmp_add.validation_errors == []
    assert res_cmp_add.unmapped_code_files == []
    assert res_cmp_add.is_clean is True

    # 4. Negative guard: modify on unrelated existing container MUST still report unmapped code drift
    _write(
        delta_path,
        _delta_md(
            "DLT-2026-001-BILLING",
            "Modify Core Only",
            "  - operation: modify\n    target: CNT-CORE\n",
        ),
    )
    res_unrel = detect_drift(repo, uncommitted=True)
    assert res_unrel.unmapped_code_files == ["billing/pay.py"]
    assert res_unrel.drift_detected is True
    assert res_unrel.is_clean is False

    # 5. Fallback path when ctx.idx is None
    fake_ctx = SimpleNamespace(idx=None, eval_root=repo, system_spec_paths=("eidos/system.md",))
    assert _delta_targets_system_spec(fake_ctx, set()) is False
    assert _delta_targets_system_spec(fake_ctx, {"sys-t"}) is True
    assert _delta_targets_system_spec(fake_ctx, {"cnt-core"}) is False


# ---------------------------------------------------------------------------
# B18: Wildcard re-export refactors export { foo } <-> export * stay body_only
# ---------------------------------------------------------------------------


def test_b18_wildcard_reexport_refactor_is_body_only_and_guards_real_changes(tmp_path: Path) -> None:
    """Behavior-preserving export { foo } <-> export * refactors must be body_only; net additions/removals remain structural."""
    repo = tmp_path / "repo_b18"
    _init_git_repo(repo)
    _write(repo / "eidos" / "system.md", _base_system_md())
    _write(
        repo / "eidos" / "architecture" / "containers" / "cnt-ts.md",
        _container_md("CNT-TS", "TS Lib", ["src/**"]),
    )
    _write(repo / "src" / "helpers.ts", "export function foo(): number {\n  return 1;\n}\n")
    _write(repo / "src" / "index.ts", "export { foo } from './helpers';\n")
    c0 = _commit_all(repo, "init named re-export")

    # 1. Named -> Wildcard (uncommitted & commit-range) when helpers.ts exports ONLY foo
    _write(repo / "src" / "index.ts", "export * from './helpers';\n")
    res_to_wc_unc = detect_drift(repo, uncommitted=True)
    assert res_to_wc_unc.validation_errors == []
    assert res_to_wc_unc.structural_code_files == []
    assert res_to_wc_unc.body_only_code_files == ["src/index.ts"]
    assert res_to_wc_unc.drift_detected is False
    assert res_to_wc_unc.is_clean is True

    c1 = _commit_all(repo, "refactor to wildcard")
    res_to_wc_rng = detect_drift(repo, base_ref=c0, head_ref=c1)
    assert res_to_wc_rng.structural_code_files == []
    assert res_to_wc_rng.body_only_code_files == ["src/index.ts"]
    assert res_to_wc_rng.is_clean is True

    # 2. Reverse: Wildcard -> Named (uncommitted & commit-range) when helpers.ts exports ONLY foo
    _write(repo / "src" / "index.ts", "export { foo } from './helpers';\n")
    res_to_named_unc = detect_drift(repo, uncommitted=True)
    assert res_to_named_unc.structural_code_files == []
    assert res_to_named_unc.body_only_code_files == ["src/index.ts"]
    assert res_to_named_unc.is_clean is True

    c2 = _commit_all(repo, "refactor back to named")
    res_to_named_rng = detect_drift(repo, base_ref=c1, head_ref=c2)
    assert res_to_named_rng.structural_code_files == []
    assert res_to_named_rng.body_only_code_files == ["src/index.ts"]
    assert res_to_named_rng.is_clean is True

    # 3. Non-behavior-preserving guard: helpers.ts also exports bar -> switching exposes/hides bar (MUST be structural!)
    _write(
        repo / "src" / "helpers.ts",
        "export function foo(): number {\n  return 1;\n}\nexport function bar(): number {\n  return 2;\n}\n",
    )
    _commit_all(repo, "add bar to helpers")

    _write(repo / "src" / "index.ts", "export * from './helpers';\n")
    res_adds_bar = detect_drift(repo, uncommitted=True)
    assert res_adds_bar.structural_code_files == ["src/index.ts"]
    assert res_adds_bar.drift_detected is True

    _commit_all(repo, "now export *")
    _write(repo / "src" / "index.ts", "export { foo } from './helpers';\n")
    res_drops_bar = detect_drift(repo, uncommitted=True)
    assert res_drops_bar.structural_code_files == ["src/index.ts"]
    assert res_drops_bar.drift_detected is True

    # 4. Unresolvable wildcard target guard -> MUST remain structural
    smap_unres = _SymbolMapCache(
        {"src/index.ts": ("export { foo } from './helpers';\n", "export * from './missing';\n")},
        repo_root=repo,
    )
    assert _has_effective_structural_diff("src/index.ts", smap_unres, smap_unres.diff("src/index.ts")) is True


# ---------------------------------------------------------------------------
# B22: cross_layer_review deleted path refs + config.py drift.base_ref validation
# ---------------------------------------------------------------------------


def test_b22_cross_layer_review_includes_path_referenced_deleted_specs(tmp_path: Path) -> None:
    """Deleting a spec referenced by repo-relative, eidos-relative, or ../ relative path must surface untouched neighbors."""
    repo = tmp_path / "repo_b22"
    _init_git_repo(repo)
    _write(repo / "eidos" / "system.md", _base_system_md())
    _write(repo / "eidos" / "domains" / "dom-auth.md", _domain_md("DOM-AUTH", "Auth"))
    _write(
        repo / "eidos" / "architecture" / "contracts" / "ctr-auth.md",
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
    _write(
        repo / "eidos" / "architecture" / "containers" / "cnt-web.md",
        _container_md(
            "CNT-WEB",
            "Web",
            ["src/web/**"],
            consumes=["eidos/architecture/contracts/ctr-auth.md"],
        ),
    )
    _write(
        repo / "eidos" / "architecture" / "containers" / "cnt-api.md",
        _container_md(
            "CNT-API",
            "API",
            ["src/api/**"],
            provides=["../contracts/ctr-auth.md"],
        ),
    )
    _write(
        repo / "eidos" / "architecture" / "containers" / "cnt-wrong.md",
        _container_md(
            "CNT-WRONG",
            "Wrong Rel Path",
            ["src/wrong/**"],
            consumes=["../other/ctr-auth.md"],
        ),
    )
    _write(
        repo / "eidos" / "architecture" / "containers" / "cnt-tail.md",
        _container_md(
            "CNT-TAIL",
            "Tail Path Ref",
            ["src/tail/**"],
            consumes=["contracts/ctr-auth.md"],
        ),
    )
    _write(
        repo / "eidos" / "domains" / "cap-login.md",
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
    _write(
        repo / "eidos" / "architecture" / "containers" / "cnt-legacy.md",
        _container_md("CNT-LEGACY", "Legacy", ["src/legacy/**"]),
    )
    _write(
        repo / "eidos" / "architecture" / "contracts" / "ctr-legacy.md",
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
    _commit_all(repo, "init")

    # Delete path-referenced CTR-AUTH and CNT-LEGACY
    (repo / "eidos" / "architecture" / "contracts" / "ctr-auth.md").unlink()
    (repo / "eidos" / "architecture" / "containers" / "cnt-legacy.md").unlink()

    res = detect_drift(repo, uncommitted=True)
    target_ids = {item["target_id"] for item in res.cross_layer_review}
    assert "CNT-WEB" in target_ids
    assert "CNT-API" in target_ids
    assert "CNT-TAIL" in target_ids
    assert "CAP-LOGIN" in target_ids
    assert "CTR-LEGACY" in target_ids
    assert "CNT-WRONG" not in target_ids


def test_b22_config_rejects_option_like_and_invalid_drift_base_ref(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """config.py must reject leading '-' and whitespace/control Git refs for drift.base_ref in both env and YAML."""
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

    _write(eidos_dir / "eidos.yaml", 'version: 1\ndrift:\n  base_ref: "--upload-pack=evil"\n')
    cfg_disk, errs_disk = load_repo_config_with_errors(eidos_dir=eidos_dir, repo_root=tmp_path, env={})
    assert cfg_disk.drift.base_ref is None
    assert any("drift.base_ref" in e and "invalid Git ref" in e for e in errs_disk)

    # 3. Valid refs still accepted in both YAML and env
    _write(eidos_dir / "eidos.yaml", 'version: 1\ndrift:\n  base_ref: "origin/main"\n')
    cfg_ok = load_repo_config(eidos_dir=eidos_dir, repo_root=tmp_path, env={})
    assert cfg_ok.drift.base_ref == "origin/main"

    cfg_env_ok = load_repo_config(eidos_dir=eidos_dir, repo_root=tmp_path, env={"EIDOS_DRIFT_BASE_REF": "release/v1.3"})
    assert cfg_env_ok.drift.base_ref == "release/v1.3"

    # 4. CLI `eidos config show --json` exits non-zero on option-like EIDOS_DRIFT_BASE_REF
    monkeypatch.setenv("EIDOS_DRIFT_BASE_REF", "--upload-pack=evil")
    runner = CliRunner()
    cli_res = runner.invoke(cli_app, ["config", "show", "-p", str(eidos_dir), "--json"])
    assert cli_res.exit_code != 0


# ---------------------------------------------------------------------------
# B23: Multi-project monorepo eidos drift --json aggregates all 6 top-level fields
# ---------------------------------------------------------------------------


def test_b23_monorepo_drift_json_aggregates_all_six_top_level_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rootless monorepo `eidos drift --json` must aggregate ready_to_apply_deltas, unmapped_code_files,
    untouched_consumers, affected_memories, ratchet_shrink_candidates, and trivially_covered_files at top level."""
    mono = tmp_path / "mono_b23"
    _init_git_repo(mono)

    # Package A: ready-to-apply delta, affected memory, untouched consumer, and ratchet shrink candidate
    pkg_a = mono / "packages" / "a"
    _write(pkg_a / "eidos" / "system.md", _base_system_md("SYS-A"))
    _write(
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
    _write(
        pkg_a / "eidos" / "architecture" / "containers" / "cnt-a-core.md",
        _container_md("CNT-A-CORE", "A Core", ["src/core/**"], tier="core"),
    )
    _write(
        pkg_a / "eidos" / "architecture" / "containers" / "cnt-a-ui.md",
        _container_md("CNT-A-UI", "A UI", ["src/ui/**"], tier="presentation"),
    )
    _write(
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
    _write(pkg_a / "src" / "__init__.py", "")
    _write(pkg_a / "src" / "core" / "__init__.py", "")
    _write(pkg_a / "src" / "core" / "api.py", "def compute(x: int) -> int:\n    return x + 1\n")
    _write(
        pkg_a / "src" / "core" / "caller.py",
        "from src.core.api import compute\nVAL = compute(1)\n",
    )
    _write(pkg_a / "src" / "ui" / "__init__.py", "")
    _write(pkg_a / "src" / "ui" / "view.py", "def view() -> str:\n    return 'ok'\n")

    # Package B: will hold unmapped_code_files and trivially_covered_files
    pkg_b = mono / "packages" / "b"
    _write(pkg_b / "eidos" / "system.md", _base_system_md("SYS-B"))
    _write(
        pkg_b / "eidos" / "architecture" / "containers" / "cnt-b.md",
        _container_md("CNT-B", "B Service", ["src/svc/**"]),
    )
    _write(pkg_b / "src" / "svc" / "handler.py", "def handle(x: int) -> int:\n    return x\n")

    _commit_all(mono, "init monorepo")

    # Uncommitted edits in pkg_a:
    # - body edit to src/core/api.py (triggers affected_memories + untouched_consumers on caller.py)
    # - update cnt-a-core.md AND add ready-to-apply proposed DLT-2026-001 verifying that edit
    _write(pkg_a / "src" / "core" / "api.py", "def compute(x: int) -> int:\n    return x + 42\n")
    _write(
        pkg_a / "eidos" / "architecture" / "containers" / "cnt-a-core.md",
        _container_md("CNT-A-CORE", "A Core", ["src/core/**"], tier="core", body="Updated core notes."),
    )
    _write(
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

    # First check the exact finding #10 repro: pkg_b has only clean body edit, so is_clean=True yet --fail-on-warnings exits 1
    _write(pkg_b / "src" / "svc" / "handler.py", "def handle(x: int) -> int:\n    return x + 1\n")

    monkeypatch.chdir(mono)
    runner = CliRunner()
    res_warn_fail = runner.invoke(cli_app, ["drift", "--uncommitted", "--fail-on-warnings", "--json"])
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

    # Now add unmapped code + trivial spec edit in pkg_b to verify unmapped_code_files & trivially_covered_files aggregation
    _write(pkg_b / "extra" / "orphan.py", "def orphan_fn() -> int:\n    return 7\n")
    _write(
        pkg_b / "src" / "svc" / "handler.py",
        "def handle(x: int) -> int:\n    return x\n\ndef new_public_api(y: int) -> int:\n    return y\n",
    )
    # Whitespace-only edit to cnt-b.md -> triggers trivially_covered_files
    _write(
        pkg_b / "eidos" / "architecture" / "containers" / "cnt-b.md",
        _container_md("CNT-B", "B Service", ["src/svc/**"]) + "\n   \n",
    )

    res_all = runner.invoke(cli_app, ["drift", "--uncommitted", "--json"])
    assert res_all.exit_code == 1
    data_all = json.loads(res_all.stdout)
    assert "packages/b/extra/orphan.py" in data_all["unmapped_code_files"]
    assert len(data_all["trivially_covered_files"]) >= 1
    tcf = next(t for t in data_all["trivially_covered_files"] if t["project_root"] == "packages/b")
    assert tcf["file"] == "packages/b/src/svc/handler.py"
    assert tcf["owner"].startswith("packages/b/")
    assert all(sf.startswith("packages/b/") for sf in tcf["spec_files"])


def test_wave_f_b12_b16_b17_b22_regressions(tmp_path: Path) -> None:
    """Wave F: B12 validate/drift generated-file boundary parity, B16 stale ratchet on removed deny rule, B17 ID-targeted add delta, and B22 validate_config_data base_ref."""
    from eidos.core.spec.boundary_validator import evaluate_import_boundaries
    from eidos.core.spec.validator import SpecValidator
    from eidos.core.workspace.config_validation import validate_config_data, validate_config_file

    # 1. B22: validate_config_data & validate_config_file reject invalid drift.base_ref even with another error
    bad_cfg_errs = validate_config_data({"version": 1, "drift": {"base_ref": "--upload-pack=evil", "strict": "bad"}})
    assert any("drift.base_ref" in e for e in bad_cfg_errs), bad_cfg_errs
    cfg_file = tmp_path / "eidos_bad.yaml"
    cfg_file.write_text('version: 1\ndrift:\n  base_ref: "--upload-pack=evil"\n', encoding="utf-8")
    file_errs = validate_config_file(cfg_file)
    assert any("drift.base_ref" in e for e in file_errs), file_errs

    # 2. B12 + B16: generated file ignored by both SpecValidator and detect_drift; removing deny rule emits remove_entry
    repo = tmp_path / "repo_b12_b16"
    _init_git_repo(repo)
    _write(repo / "eidos" / "system.md", _base_system_md())
    _write(repo / "eidos" / "domains" / "dom-core.md", _domain_md("DOM-CORE", "Core"))
    _write(
        repo / "eidos" / "architecture" / "containers" / "cnt-core.md",
        _container_md("CNT-CORE", "Core", ["src/core/**"], tier="core"),
    )
    _write(
        repo / "eidos" / "architecture" / "containers" / "cnt-ui.md",
        _container_md("CNT-UI", "UI", ["src/ui/**"], tier="presentation"),
    )
    arch_file = repo / "eidos" / "architecture" / "system-architecture.md"
    _write(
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
        "  tier_rules:\n"
        "    core:\n"
        "      deny: [presentation]\n"
        "---\n\n"
        "# Main Architecture\n",
    )
    _write(repo / ".gitattributes", "src/core/gen_bad.py linguist-generated=true\n")
    _write(repo / "src" / "ui" / "__init__.py", "")
    _write(repo / "src" / "ui" / "view.py", "def render() -> str:\n    return 'ok'\n")
    _write(repo / "src" / "core" / "__init__.py", "")
    _write(repo / "src" / "core" / "gen_bad.py", "from src.ui.view import render\n\nX = render()\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")

    # B12: SpecValidator.validate_directory agrees with detect_drift on linguist-generated=true
    val_rep = SpecValidator().validate_directory(repo / "eidos", check_import_boundaries=True)
    assert val_rep.is_clean, val_rep.schema_errors

    # B16: Add real non-generated import + ratchet baseline, then remove deny rule (no explicit allow) -> remove_entry!
    _write(repo / "src" / "core" / "real_call.py", "from src.ui.view import render\n\nY = render()\n")
    for max_imp in (1, 5):
        _write(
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
        viols, shrinks = evaluate_import_boundaries(repo / "eidos", repo_root=repo)
        assert viols == []
        assert len(shrinks) == 1
        assert shrinks[0]["observed_imports"] == 0
        assert shrinks[0]["suggested_max_imports"] == 0
        assert shrinks[0]["action"] == "remove_entry"

    # 3. B17: Pre-apply SpecDelta with entity-ID target `operation: add, target: CNT-BILLING` clears unmapped code drift
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "commit b16 edits")
    _write(repo / "billing" / "pay.py", "def charge(cents: int) -> int:\n    return cents\n")
    _write(
        repo / "eidos" / "deltas" / "dlt-2026-088-add-billing.md",
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-088-ADD-BILLING\n"
        "title: Add Billing Container\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: feature\n"
        "  motivation: Plan new billing container before code lands.\n"
        "mutations:\n"
        "  - operation: add\n"
        "    target: CNT-BILLING\n"
        "    details: Add billing container spec.\n"
        "---\n\n"
        "# Add Billing\n",
    )
    drift_res = detect_drift(repo, uncommitted=True, eidos_dir=repo / "eidos")
    assert drift_res.is_clean is True, (drift_res.unmapped_code_files, drift_res.remediation_suggestions)
    assert drift_res.unmapped_code_files == []
