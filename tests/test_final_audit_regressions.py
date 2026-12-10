"""Regression tests for all 24 real functional bugs uncovered in the final repo-wide adversarial audit."""

from __future__ import annotations

import os
import re
import subprocess as sp
from pathlib import Path

from eidos.core.index.ast.indexer import AstGrepIndexer
from eidos.core.index.ast.lexers import blank_comments_outside_strings
from eidos.core.index.ast.signatures import _extract_header_signature, _parse_python_ast
from eidos.core.index.ast.visibility import _extract_signature_modifiers_ast
from eidos.core.index.http.ast_http import _extract_polyglot_http_endpoints, _extract_polyglot_http_requests
from eidos.core.index.http.expr import _normalize_cs_empty_raw_strings as _http_normalize_cs_raw
from eidos.core.spec.contracts.dsl_parsers import (
    parse_graphql_declarations,
    parse_proto_declarations,
    parse_sql_ddl_declarations,
)
from eidos.core.spec.contracts.source_cli import (
    _extract_cs_cli_ast,
    _extract_go_cobra_cli_ast,
    _extract_js_ts_cli_ast,
    _extract_rust_clap_cli_ast,
)
from eidos.core.spec.contracts.source_parity import (
    _extract_js_ts_websocket_events_ast,
    _extract_python_websocket_events_ast,
    _extract_signalr_hub_methods_ast,
)
from eidos.core.spec.contracts.source_rpc import (
    _extract_trpc_file_procedures_ast,
    _scan_js_ts_handlers_ast,
    _scan_python_handlers_sg_fallback,
)
from eidos.core.spec.references import schema_error_key
from eidos.core.spec.test_bindings import extract_cached_test_symbols
from eidos.core.spec.validator import SpecValidator
from eidos.vcs.consumers import find_untouched_consumers
from eidos.vcs.drift import detect_drift
from eidos.vcs.snapshot import _canonicalize_delta_target, _collect_snapshot_spec_aliases, _is_git_ancestor


def _make_git_env(timestamp: int | None = None) -> dict[str, str]:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Audit",
        "GIT_AUTHOR_EMAIL": "audit@eidos.local",
        "GIT_COMMITTER_NAME": "Audit",
        "GIT_COMMITTER_EMAIL": "audit@eidos.local",
    }
    if timestamp is not None:
        ts_str = f"{timestamp} +0000"
        env["GIT_AUTHOR_DATE"] = ts_str
        env["GIT_COMMITTER_DATE"] = ts_str
    return env


def _init_minimal_repo(repo: Path) -> tuple[Path, Path, Path]:
    eidos_dir = repo / "eidos"
    cnt_dir = eidos_dir / "architecture" / "containers"
    cmp_dir = eidos_dir / "architecture" / "components"
    dlt_dir = eidos_dir / "deltas"
    src_app = repo / "src" / "app"
    tests_dir = repo / "tests"
    for d in (cnt_dir, cmp_dir, dlt_dir, src_app, tests_dir):
        d.mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "system-architecture.adoc").write_text(
        "---\ntype: tech/architecture\nid: ARCH-AUDIT\ntitle: Arch\nstatus: active\nc4_context:\n  actors: []\n  external_systems: []\n---\n= Arch\n",
        encoding="utf-8",
    )
    (cnt_dir / "app.adoc").write_text(
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\ncontainer_type: library\nruntime: Python 3.12\nsource_path: src/app\n---\n= App\n",
        encoding="utf-8",
    )
    cmp_mod = cmp_dir / "mod.adoc"
    cmp_mod.write_text(
        "---\ntype: tech/component\nid: CMP-MOD\ntitle: Mod\nstatus: active\ncontainer: CNT-APP\nsource_path: src/app/mod.py\n---\n= Mod\n\nBaseline.\n",
        encoding="utf-8",
    )
    (src_app / "mod.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
    return eidos_dir, cmp_mod, dlt_dir


# ---------------------------------------------------------------------------
# P0 VCS Drift & Snapshot Regressions (Bugs #1, #2, #3, #7, #14)
# ---------------------------------------------------------------------------


def test_bug1_merge_commit_apply_supersession_and_diamond_merge_timestamp_inversion(tmp_path: Path) -> None:
    """Bug #1: merge-commit delta apply cannot bypass later breakage, succeeds when legitimately superseded, and handles diamond-merge timestamp inversion."""
    repo = tmp_path / "repo"
    eidos_dir, cmp_mod, dlt_dir = _init_minimal_repo(repo)
    env = _make_git_env(1700000000)

    def _git(*args: str, ts: int | None = None) -> str:
        res = sp.run(
            ["git", *args],
            cwd=repo,
            env=_make_git_env(ts) if ts is not None else env,
            check=True,
            capture_output=True,
            text=True,
        )
        return res.stdout.strip()

    _git("init", "-b", "main")
    _git("add", ".")
    _git("commit", "-m", "chore: baseline")
    c0 = _git("rev-parse", "HEAD")

    # Side branch adds unrelated doc file so merge commit M is a real 2-parent merge commit.
    _git("checkout", "-b", "side-a", c0)
    (repo / "SIDE.md").write_text("# Side branch\n", encoding="utf-8")
    _git("add", ".")
    _git("commit", "-m", "docs: side doc", ts=1700000010)
    side_sha = _git("rev-parse", "HEAD")

    # Merge commit M transitions DLT-A to applied on CMP-MOD.
    _git("checkout", "main")
    (repo / "README.md").write_text("# Repo\n", encoding="utf-8")
    _git("add", ".")
    _git("commit", "-m", "docs: readme", ts=1700000020)
    _git("merge", "--no-ff", "--no-commit", side_sha)
    cmp_mod.write_text(
        cmp_mod.read_text(encoding="utf-8").replace("Baseline.", "Alpha token."),
        encoding="utf-8",
    )
    (dlt_dir / "dlt-2026-101-alpha-aaaa.adoc").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-101-ALPHA-AAAA\n"
        'title: "Alpha"\n'
        "status: applied\n"
        "intent:\n  kind: feature\n  motivation: Alpha.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CMP-MOD\n"
        "    details: Add alpha.\n"
        "    expect:\n"
        "      body:\n"
        "        contains: ['Alpha token']\n"
        "---\n= Alpha\n",
        encoding="utf-8",
    )
    _git("add", ".")
    _git("commit", "-m", "merge: apply DLT-A in merge commit", ts=1700000030)
    merge_apply_sha = _git("rev-parse", "HEAD")

    # Commit C1 applies DLT-B on CMP-MOD (keeping Alpha token AND adding Beta token).
    cmp_mod.write_text(
        cmp_mod.read_text(encoding="utf-8") + "\nBeta token.\n",
        encoding="utf-8",
    )
    (dlt_dir / "dlt-2026-102-beta-bbbb.adoc").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-102-BETA-BBBB\n"
        'title: "Beta"\n'
        "status: applied\n"
        "intent:\n  kind: feature\n  motivation: Beta.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CMP-MOD\n"
        "    details: Add beta.\n"
        "    expect:\n"
        "      body:\n"
        "        contains: ['Beta token']\n"
        "---\n= Beta\n",
        encoding="utf-8",
    )
    _git("add", ".")
    _git("commit", "-m", "feat: apply DLT-B", ts=1700000040)
    c1 = _git("rev-parse", "HEAD")

    # 1a. Negative (drift bypass blocked): C2 silently removes Beta token while Alpha token stays intact!
    _git("checkout", "-b", "bypass-branch", c1)
    cmp_mod.write_text(
        cmp_mod.read_text(encoding="utf-8").replace("Beta token.", "Silently removed."),
        encoding="utf-8",
    )
    _git("add", ".")
    _git("commit", "-m", "chore: silently drop beta", ts=1700000050)
    c2_bypass = _git("rev-parse", "HEAD")
    res_bypass = detect_drift(repo_root=repo, eidos_dir=eidos_dir, base_ref=c0, head_ref=c2_bypass)
    assert res_bypass.is_clean is False
    assert res_bypass.drift_detected is True
    assert any("Beta token" in e for e in res_bypass.validation_errors)

    # 1b. Positive (apply in merge commit legitimately superseded by later delta):
    _git("checkout", "-b", "legit-merge-supersede", merge_apply_sha)
    cmp_mod.write_text(
        cmp_mod.read_text(encoding="utf-8").replace("Alpha token.", "Gamma replacement."),
        encoding="utf-8",
    )
    (dlt_dir / "dlt-2026-103-gamma-cccc.adoc").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-103-GAMMA-CCCC\n"
        'title: "Gamma"\n'
        "status: applied\n"
        "intent:\n  kind: enabler\n  motivation: Replace alpha.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CMP-MOD\n"
        "    details: Replace alpha with gamma.\n"
        "    expect:\n"
        "      body:\n"
        "        contains: ['Gamma replacement']\n"
        "---\n= Gamma\n",
        encoding="utf-8",
    )
    _git("add", ".")
    _git("commit", "-m", "refactor: supersede merge-applied DLT-A", ts=1700000060)
    c_legit = _git("rev-parse", "HEAD")
    res_legit = detect_drift(repo_root=repo, eidos_dir=eidos_dir, base_ref=c0, head_ref=c_legit)
    assert res_legit.is_clean is True, res_legit.validation_errors

    # 1c. Positive (diamond merge with inverted committer timestamps: A1 ts=200 vs B1 ts=100, M keeps B1):
    _git("checkout", "-b", "diamond-a", c0)
    dlt_dir.mkdir(parents=True, exist_ok=True)
    cmp_mod.write_text(
        cmp_mod.read_text(encoding="utf-8").replace("Baseline.", "Branch A content."),
        encoding="utf-8",
    )
    (dlt_dir / "dlt-2026-104-da-dddd.adoc").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-104-DA-DDDD\n"
        'title: "Branch A"\n'
        "status: applied\n"
        "intent:\n  kind: feature\n  motivation: Branch A.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CMP-MOD\n"
        "    details: Set branch A.\n"
        "    expect:\n"
        "      body:\n"
        "        contains: ['Branch A content']\n"
        "---\n= Branch A\n",
        encoding="utf-8",
    )
    _git("add", ".")
    _git("commit", "-m", "feat: diamond A (newer ts)", ts=1700000200)
    a1_sha = _git("rev-parse", "HEAD")

    _git("checkout", "-b", "diamond-b", c0)
    dlt_dir.mkdir(parents=True, exist_ok=True)
    cmp_mod.write_text(
        cmp_mod.read_text(encoding="utf-8").replace("Baseline.", "Branch B winner."),
        encoding="utf-8",
    )
    (dlt_dir / "dlt-2026-105-db-eeee.adoc").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-105-DB-EEEE\n"
        'title: "Branch B"\n'
        "status: applied\n"
        "intent:\n  kind: feature\n  motivation: Branch B.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CMP-MOD\n"
        "    details: Set branch B.\n"
        "    expect:\n"
        "      body:\n"
        "        contains: ['Branch B winner']\n"
        "---\n= Branch B\n",
        encoding="utf-8",
    )
    _git("add", ".")
    _git("commit", "-m", "feat: diamond B (older ts)", ts=1700000100)
    b1_sha = _git("rev-parse", "HEAD")

    # Merge diamond-a into diamond-b, resolving conflict in favor of Branch B winner
    sp.run(["git", "merge", "--no-ff", "--no-commit", a1_sha], cwd=repo, env=_make_git_env(1700000300), check=False)
    cmp_mod.write_text(
        "---\ntype: tech/component\nid: CMP-MOD\ntitle: Mod\nstatus: active\ncontainer: CNT-APP\nsource_path: src/app/mod.py\n---\n= Mod\n\nBranch B winner.\n",
        encoding="utf-8",
    )
    _git("add", ".")
    _git("commit", "-m", "merge: resolve keeping B", ts=1700000300)
    m_diamond = _git("rev-parse", "HEAD")
    assert len(_git("rev-list", "--parents", "-n", "1", m_diamond).split()) == 3
    from eidos.vcs.snapshot import _find_delta_apply_commit, _resolve_range_commit_order

    dm_head, dm_order = _resolve_range_commit_order(repo, c0, m_diamond)
    assert _find_delta_apply_commit(repo, c0, dm_head, "eidos/deltas/dlt-2026-104-da-dddd.adoc", dm_order) == (
        a1_sha,
        "eidos/deltas/dlt-2026-104-da-dddd.adoc",
    )
    assert _find_delta_apply_commit(repo, c0, dm_head, "eidos/deltas/dlt-2026-105-db-eeee.adoc", dm_order) == (
        b1_sha,
        "eidos/deltas/dlt-2026-105-db-eeee.adoc",
    )
    res_diamond = detect_drift(repo_root=repo, eidos_dir=eidos_dir, base_ref=c0, head_ref=m_diamond)
    assert res_diamond.is_clean is True, res_diamond.validation_errors

    # Direct _is_git_ancestor, _collect_snapshot_spec_aliases, _canonicalize_delta_target & index cleanup checks
    import eidos.core.index.graph.graph_index as gi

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
    (snap_eidos / "architecture" / "components").mkdir(parents=True)
    (snap_eidos / "README.adoc").write_text("= Readme\n", encoding="utf-8")
    (snap_eidos / "no_fm.adoc").write_text("= No frontmatter\n", encoding="utf-8")
    (snap_eidos / "no_id.adoc").write_text("---\ntype: tech/component\n---\n= No id\n", encoding="utf-8")
    (snap_eidos / "architecture" / "components" / "dec.adoc").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-DEC\n"
        "title: Dec\n"
        "status: active\n"
        "container: CNT-APP\n"
        "decisions:\n"
        "  - id: DEC-SNAP-1\n"
        "    title: Snap dec\n"
        "    decision: Keep snap\n"
        "---\n= Dec\n",
        encoding="utf-8",
    )
    sc_map, sc_owner = _collect_snapshot_spec_aliases(snap_eidos, snap_dir, "eidos")
    assert sc_map["CMP-DEC"] == "CMP-DEC"
    assert sc_owner["DEC-SNAP-1"] == "CMP-DEC"
    assert _canonicalize_delta_target("", {}, "eidos") == ""
    assert _canonicalize_delta_target("CMP-DEC", {}, "eidos", extra_canon=sc_map) == "CMP-DEC"
    assert (
        _canonicalize_delta_target("../architecture/components/dec.adoc", {}, "eidos", "eidos/deltas/d1.adoc", sc_map)
        == "CMP-DEC"
    )
    assert (
        _canonicalize_delta_target("eidos/architecture/components/gone.adoc", {}, "eidos")
        == "architecture/components/gone.adoc"
    )


def test_bug2_archived_proposed_delta_does_not_bypass_direct_drift(tmp_path: Path) -> None:
    """Bug #2: an archived SpecDelta with status: proposed MUST NOT waive Direct Mode structural drift."""
    repo = tmp_path / "repo"
    eidos_dir, _cmp_mod, dlt_dir = _init_minimal_repo(repo)
    env = _make_git_env()

    sp.run(["git", "init", "-b", "main"], cwd=repo, env=env, check=True, capture_output=True)
    sp.run(["git", "add", "."], cwd=repo, env=env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "baseline"], cwd=repo, env=env, check=True, capture_output=True)

    # Structural change on CMP-MOD without updating living specs + sneaky archived proposed delta
    (repo / "src" / "app" / "mod.py").write_text(
        "def run(extra: int = 0) -> int:\n    return extra\n", encoding="utf-8"
    )
    arch_dir = dlt_dir / "archive"
    arch_dir.mkdir(parents=True, exist_ok=True)
    (arch_dir / "dlt-2026-999-bypass-abcd.adoc").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-999-BYPASS-ABCD\n"
        'title: "Archived proposed bypass"\n'
        "status: proposed\n"
        "intent:\n  kind: feature\n  motivation: Should be ignored in archive.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CMP-MOD\n"
        "    details: Pretend to cover CMP-MOD.\n"
        "---\n= Archived bypass\n",
        encoding="utf-8",
    )

    res = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert res.workflow_mode == "direct"
    assert res.drift_detected is True
    assert res.is_clean is False


def test_bug3_symlinked_eidos_dir_does_not_write_outside_cache_or_read_outside_deltas(tmp_path: Path) -> None:
    """Bug #3: when eidos/ is a symlink escaping the repo, Stages 2/3/4 never write .cache/index.db or traverse outside-repo deltas."""
    outside_eidos = tmp_path / "outside_eidos"
    (outside_eidos / "architecture").mkdir(parents=True)
    (outside_eidos / "deltas").mkdir(parents=True)
    (outside_eidos / "architecture" / "system-architecture.adoc").write_text(
        "---\ntype: tech/architecture\nid: ARCH-OUT\ntitle: Out\nstatus: active\nc4_context:\n  actors: []\n  external_systems: []\n---\n= Out\n",
        encoding="utf-8",
    )

    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "styles.css").write_text(":root { --color-primary: #ffffff; }\n", encoding="utf-8")
    env = _make_git_env()
    sp.run(["git", "init", "-b", "main"], cwd=repo, env=env, check=True, capture_output=True)
    sp.run(["git", "add", "."], cwd=repo, env=env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "baseline"], cwd=repo, env=env, check=True, capture_output=True)

    # Symlink eidos -> outside_eidos and make an uncommitted CSS token change
    (repo / "eidos").symlink_to(outside_eidos)
    (repo / "src" / "styles.css").write_text(":root { --color-primary: #000000; }\n", encoding="utf-8")

    res = detect_drift(repo_root=repo, eidos_dir=repo / "eidos", uncommitted=True)
    assert res.is_clean is False
    assert not (outside_eidos / ".cache" / "index.db").exists()
    assert res.ready_to_apply_deltas == []


def test_bug7_stacked_deltas_deleted_spec_removed_invariant_owner_and_relative_target(tmp_path: Path) -> None:
    """Bug #7: stacked applied deltas pass when DLT-2 removes a spec (or invariant owner) referenced by path/ID in DLT-1, and when using ../ delta-relative targets."""
    repo = tmp_path / "repo"
    eidos_dir, cmp_mod, dlt_dir = _init_minimal_repo(repo)
    cmp_old = eidos_dir / "architecture" / "components" / "old.adoc"
    src_old = repo / "src" / "app" / "old.py"
    inv_id = f"{'INV'}-OLD-AUDIT"
    (repo / "tests" / "test_old.py").write_text(
        f"def test_old_rule():\n    # {inv_id}\n    assert True\n", encoding="utf-8"
    )
    src_old.write_text("def old_fn() -> int:\n    return 1\n", encoding="utf-8")
    cmp_old.write_text(
        "---\ntype: tech/component\nid: CMP-OLD\ntitle: Old\nstatus: active\ncontainer: CNT-APP\nsource_path: src/app/old.py\n---\n= Old\n\nInitial.\n",
        encoding="utf-8",
    )
    env = _make_git_env()

    def _git(*args: str) -> str:
        return sp.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True, text=True).stdout.strip()

    _git("init", "-b", "main")
    _git("add", ".")
    _git("commit", "-m", "chore: baseline")
    c0 = _git("rev-parse", "HEAD")

    # C1: DLT-1 modifies CMP-OLD by path, adds inline invariant on CMP-OLD, and modifies CMP-MOD via ../ delta-relative path
    cmp_old.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-OLD\n"
        "title: Old\n"
        "status: active\n"
        "container: CNT-APP\n"
        "source_path: src/app/old.py\n"
        "invariants:\n"
        f"  - id: {inv_id}\n"
        '    rule: "Old rule v1"\n'
        "    test_binding: tests/test_old.py::test_old_rule\n"
        "---\n= Old\n\nOld detail v1.\n",
        encoding="utf-8",
    )
    cmp_mod.write_text(
        cmp_mod.read_text(encoding="utf-8").replace("Baseline.", "Keep v1 token."),
        encoding="utf-8",
    )
    (dlt_dir / "dlt-2026-201-first-aaaa.adoc").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-201-FIRST-AAAA\n"
        'title: "First"\n'
        "status: applied\n"
        "intent:\n  kind: feature\n  motivation: First.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: eidos/architecture/components/old.adoc\n"
        "    details: Update old by path.\n"
        "    expect:\n"
        "      body:\n"
        "        contains: ['Old detail v1']\n"
        "  - operation: add\n"
        f"    target: {inv_id}\n"
        "    details: Add inline invariant.\n"
        "    expect:\n"
        "      frontmatter:\n"
        '        rule: "Old rule v1"\n'
        "  - operation: modify\n"
        "    target: ../architecture/components/mod.adoc\n"
        "    details: Update mod via delta-relative path.\n"
        "    expect:\n"
        "      body:\n"
        "        contains: ['Keep v1 token']\n"
        "---\n= First\n",
        encoding="utf-8",
    )
    _git("add", ".")
    _git("commit", "-m", "feat: apply DLT-1")
    c1 = _git("rev-parse", "HEAD")

    # C2: DLT-2 removes CMP-OLD (and its inline invariant) by ID and supersedes CMP-MOD
    cmp_old.unlink()
    src_old.unlink()
    (repo / "tests" / "test_old.py").unlink()
    cnt_app = eidos_dir / "architecture" / "containers" / "app.adoc"
    cnt_app.write_text(
        cnt_app.read_text(encoding="utf-8") + "\nRemoved old module.\n",
        encoding="utf-8",
    )
    cmp_mod.write_text(
        cmp_mod.read_text(encoding="utf-8").replace("Keep v1 token.", "Keep v2 token."),
        encoding="utf-8",
    )
    (dlt_dir / "dlt-2026-202-second-bbbb.adoc").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-202-SECOND-BBBB\n"
        'title: "Second"\n'
        "status: applied\n"
        "intent:\n  kind: enabler\n  motivation: Remove old and update mod.\n"
        "mutations:\n"
        "  - operation: remove\n"
        "    target: CMP-OLD\n"
        "    details: Delete CMP-OLD.\n"
        "  - operation: modify\n"
        "    target: CMP-MOD\n"
        "    details: Update CMP-MOD to v2.\n"
        "    expect:\n"
        "      body:\n"
        "        contains: ['Keep v2 token']\n"
        "---\n= Second\n",
        encoding="utf-8",
    )
    _git("add", "-A")
    _git("commit", "-m", "refactor: apply DLT-2 removing CMP-OLD")
    c2 = _git("rev-parse", "HEAD")

    res = detect_drift(repo_root=repo, eidos_dir=eidos_dir, base_ref=c0, head_ref=c2)
    assert res.is_clean is True, res.validation_errors
    assert res.drift_detected is False

    # Negative control: silently deleting CMP-OLD after C1 without a delta removing CMP-OLD MUST fail
    _git("checkout", "-b", "silent-delete", c1)
    cmp_old.unlink()
    src_old.unlink()
    (repo / "tests" / "test_old.py").unlink()
    _git("add", "-A")
    _git("commit", "-m", "chore: silently delete old")
    c2_bad = _git("rev-parse", "HEAD")
    res_bad = detect_drift(repo_root=repo, eidos_dir=eidos_dir, base_ref=c0, head_ref=c2_bad)
    assert res_bad.is_clean is False
    assert res_bad.drift_detected is True


def test_bug14_import_resolve_cache_no_rust_or_php_sibling_poisoning(tmp_path: Path) -> None:
    """Bug #14: import_resolve_cache uses per-file scope for Rust and PHP so sibling files cannot poison resolution."""
    repo = tmp_path / "repo"
    eidos_dir = repo / "eidos"
    (eidos_dir / "architecture" / "containers").mkdir(parents=True)
    (eidos_dir / "architecture" / "system-architecture.adoc").write_text(
        "---\ntype: tech/architecture\nid: ARCH-CACHE\ntitle: Arch\nstatus: active\nc4_context:\n  actors: []\n  external_systems: []\n---\n= Arch\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "rust.adoc").write_text(
        "---\ntype: tech/container\nid: CNT-RS\ntitle: Rust\nstatus: active\ncontainer_type: library\nruntime: Rust\nsource_path: src\n---\n= Rust\n",
        encoding="utf-8",
    )
    (repo / "Cargo.toml").write_text('[package]\nname = "demo"\nversion = "0.1.0"\n', encoding="utf-8")
    (repo / "src" / "sub").mkdir(parents=True)
    (repo / "src" / "lib.rs").write_text("pub mod foo;\npub mod sub;\n", encoding="utf-8")
    (repo / "src" / "foo.rs").write_text("pub fn compute(x: i32) -> i32 { x + 1 }\n", encoding="utf-8")
    (repo / "src" / "sub" / "foo.rs").write_text("pub fn compute(x: i32) -> i32 { x }\n", encoding="utf-8")
    # Alphabetically earlier alpha.rs resolves `super::foo` to src/sub/foo.rs; mod.rs MUST resolve `super::foo` to src/foo.rs!
    (repo / "src" / "sub" / "alpha.rs").write_text(
        "use super::foo::compute;\npub fn a() -> i32 { compute(1) }\n",
        encoding="utf-8",
    )
    (repo / "src" / "sub" / "mod.rs").write_text(
        "pub mod alpha;\npub mod foo;\nuse super::foo::compute;\npub fn m() -> i32 { compute(2) }\n",
        encoding="utf-8",
    )

    # Also test PHP self-import poisoning in same directory
    (repo / "composer.json").write_text('{"autoload": {"psr-4": {"App\\\\": "php/"}}}\n', encoding="utf-8")
    (repo / "php").mkdir(parents=True)
    (repo / "php" / "Alpha.php").write_text(
        "<?php\nnamespace App;\nuse App\\Alpha;\nclass Alpha { public static function run(): int { return 1; } }\n",
        encoding="utf-8",
    )
    (repo / "php" / "Beta.php").write_text(
        "<?php\nnamespace App;\nuse App\\Alpha;\nclass Beta { public function go(): int { return Alpha::run(); } }\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "php.adoc").write_text(
        "---\ntype: tech/container\nid: CNT-PHP\ntitle: Php\nstatus: active\ncontainer_type: library\nruntime: PHP\nsource_path: php\n---\n= Php\n",
        encoding="utf-8",
    )

    from eidos.core.index.ast_diff import diff_public_symbols
    from eidos.core.index.graph.graph_index import get_architectural_index
    from eidos.vcs.structural import _SymbolMapCache

    idx = get_architectural_index(repo, eidos_dir=eidos_dir, force_new=True)
    idx.sync()

    rs_old = "pub fn compute() -> i32 { 1 }\n"
    rs_new = "pub fn compute(x: i32) -> i32 { x + 1 }\n"
    rs_versions = {"src/foo.rs": (rs_old, rs_new)}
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
    php_versions = {"php/Alpha.php": (php_old, php_new)}
    php_consumers = find_untouched_consumers(
        idx=idx,
        code_files=["php/Alpha.php"],
        versions=php_versions,
        smap=_SymbolMapCache(php_versions),
        symbol_diffs={"php/Alpha.php": diff_public_symbols("php/Alpha.php", php_old, php_new)},
    )
    assert any(c["file"] == "php/Beta.php" for c in php_consumers), php_consumers


# ---------------------------------------------------------------------------
# P0 Spec Validator & CLI Crash Regressions (Bugs #4, #5, #6)
# ---------------------------------------------------------------------------


def test_bug4_test_bindings_catches_python_syntax_error_and_falls_back() -> None:
    """Bug #4: broken Python test file falls back to Tree-sitter without raising SyntaxError."""
    broken = "def test_ok():\n    assert True\ndef test_broken(\n"
    unq, _qual = extract_cached_test_symbols(Path("tests/test_broken.py"), broken.encode("utf-8"), broken)
    assert "test_ok" in unq


def test_bug5_whitespace_only_cli_names_do_not_raise_index_error() -> None:
    """Bug #5: whitespace-only Go Cobra Use and JS/TS command names return empty without IndexError."""
    assert _extract_go_cobra_cli_ast('package p\nvar c = &cobra.Command{Use: "   "}') == ([], [])
    assert _extract_js_ts_cli_ast('program.command("   ")', ".ts") == ([], [])


def test_bug6_symlink_loop_does_not_crash_validator_or_schema_error_key(tmp_path: Path, monkeypatch) -> None:
    """Bug #6: self-referencing symlink skips cleanly in validate_directory and schema_error_key catches RuntimeError."""
    eidos_dir = tmp_path / "eidos"
    (eidos_dir / "architecture").mkdir(parents=True)
    (eidos_dir / "architecture" / "system-architecture.adoc").write_text(
        "---\ntype: tech/architecture\nid: ARCH-LOOP\ntitle: Arch\nstatus: active\nc4_context:\n  actors: []\n  external_systems: []\n---\n= Arch\n",
        encoding="utf-8",
    )
    loop_link = eidos_dir / "loop.adoc"
    loop_link.symlink_to(loop_link)

    val = SpecValidator()
    rep = val.validate_directory(eidos_dir)
    assert rep.is_clean is True

    # Simulate Python 3.11/3.12 Path.resolve() raising RuntimeError("Symlink loop")
    orig_resolve = Path.resolve

    def _fake_resolve(self: Path, *args, **kwargs):
        if self.name in ("loop.adoc", "regular_err.adoc", "bad_parent"):
            raise RuntimeError("Symlink loop")
        return orig_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", _fake_resolve)
    rep2 = val.validate_directory(eidos_dir)
    assert rep2.is_clean is True
    key = schema_error_key(loop_link, root_dir=eidos_dir, repo_root=tmp_path)
    assert "loop.adoc" in key

    bad_parent_dir = eidos_dir / "bad_parent"
    bad_parent_dir.mkdir()
    bad_link = bad_parent_dir / "loop.adoc"
    bad_link.symlink_to(bad_link)
    assert "loop.adoc" in schema_error_key(bad_link, root_dir=eidos_dir, repo_root=tmp_path)

    reg_err = eidos_dir / "regular_err.adoc"
    reg_err.write_text("= Regular\n", encoding="utf-8")
    assert "regular_err.adoc" in schema_error_key(reg_err, root_dir=eidos_dir, repo_root=tmp_path)


# ---------------------------------------------------------------------------
# P1 AST, Visibility, Signatures, Indexer & HTTP Regressions (Bugs #8-#13, #15-#17)
# ---------------------------------------------------------------------------


def test_bug8_visibility_modifiers_do_not_leak_nested_param_or_member_modifiers() -> None:
    """Bug #8: _extract_signature_modifiers_ast inspects only direct declaration modifiers across polyglot signatures."""
    assert _extract_signature_modifiers_ast("class UserService(private val repo: UserRepo)", ".kt") == set()
    assert _extract_signature_modifiers_ast("internal class InternalService(public val repo: UserRepo)", ".kt") == {
        "internal"
    }
    assert _extract_signature_modifiers_ast("constructor(private readonly repo: UserRepo)", ".ts") == set()
    assert _extract_signature_modifiers_ast("private constructor(readonly repo: UserRepo)", ".ts") == {"private"}
    assert (
        _extract_signature_modifiers_ast("interface PackageGateway { void charge(); private void log() }", ".java")
        == set()
    )
    assert _extract_signature_modifiers_ast("interface IInternal { public void Bar() }", ".cs") == set()
    assert (
        _extract_signature_modifiers_ast("interface IInternalService { void Execute(); private void Audit() }", ".cs")
        == set()
    )
    assert _extract_signature_modifiers_ast("public int Foo(int x)", ".cs") == {"public"}
    assert _extract_signature_modifiers_ast("public function __construct(private string $name)", ".php") == {"public"}
    assert _extract_signature_modifiers_ast("[[nodiscard]] static int helper(int x)", ".cpp") == {"static"}
    assert _extract_signature_modifiers_ast(
        '__attribute__((visibility("default"))) static int helper(int x)', ".c"
    ) == {"static"}
    assert "export" in _extract_signature_modifiers_ast("export function runApi()", ".ts")
    assert "export" in _extract_signature_modifiers_ast("export declare function runDecl(): void;", ".ts")
    assert _extract_signature_modifiers_ast("declare function localDecl(): void;", ".ts") == set()
    assert _extract_signature_modifiers_ast("pub struct S {}", ".rs") == {"pub"}
    assert _extract_signature_modifiers_ast("public class SwiftSvc {}", ".swift") == {"public"}
    assert _extract_signature_modifiers_ast("private func swiftHelper()", ".swift") == {"private"}


def test_bug9_bug15_bug16_bug17_signatures_regressions() -> None:
    """Bugs #9, #15, #16, #17: >4KB headers, standalone C#/TS methods, bodyless end.column, PEP 695 lines, empty Ruby class/module."""
    # Bug #9: >4096-char Rust/Java/C# declarations + standalone C#/TS methods
    big_rs = "pub fn big_fn(x: i32) -> i32 {\n" + ("    let a = 1;\n" * 400) + "}\n"
    assert _extract_header_signature(big_rs, lang="rust") == "pub fn big_fn(x: i32) -> i32"
    big_java = "public class BigJava {\n" + ("    int a = 1;\n" * 400) + "}\n"
    assert _extract_header_signature(big_java, lang="java") == "public class BigJava"
    assert (
        _extract_header_signature("public int Compute(int x) {\n    return x + 1;\n}", lang="csharp")
        == "public int Compute(int x)"
    )
    assert (
        _extract_header_signature("public compute(x: number): number {\n    return x + 1;\n}", lang="typescript")
        == "public compute(x: number): number"
    )

    # Bug #15: multiline bodyless TS type alias does not leak trailing statement
    idx = AstGrepIndexer()
    syms_ts = idx.extract_symbols("a.ts", 'export type T =\n  | "a"\n  | "b"; const AFTER = 1;\n')
    t_sym = next(s for s in syms_ts if s.name == "T")
    assert t_sym.signature == 'export type T = | "a" | "b";'

    # Bug #16: multiline PEP 695 type_parameter preserves line numbers
    py_695 = 'class Box[\n    T,\n    U,\n]:\n    pass\n\ndef fn[\n    V,\n](x: V) -> V:\n    return x\n\nAPI_VERSION = "2.0"\n'
    tree = _parse_python_ast(py_695)
    assert tree.body[-1].lineno == 12

    # Bug #17: empty Ruby class/module does not leak trailing end
    syms_rb = idx.extract_symbols("a.rb", "class Empty < Base\nend\nmodule EmptyMod\nend\n")
    sig_by_name = {s.name: s.signature for s in syms_rb}
    assert sig_by_name["Empty"] == "class Empty < Base"
    assert sig_by_name["EmptyMod"] == "module EmptyMod"


def test_bug10_cs_multiline_6quote_raw_string_and_bug11_form_feed_lines() -> None:
    """Bugs #10 and #11: C# 6-quote multiline raw string normalization and Tree-sitter line splitting on \\x0c / \\u2028."""
    cs_raw = 'var s = """"""\n    hello // not a comment\n    """""";\n// real comment after raw string\n'
    blanked = blank_comments_outside_strings(cs_raw, ".cs")
    assert "// not a comment" in blanked
    assert "real comment" not in blanked

    # 7-quote run inside multiline 6-quote raw string + unclosed multiline 6-quote raw string
    cs_seven = 'var s = """"""\n    """""""\n    """""";\n// after\n'
    assert "after" not in blank_comments_outside_strings(cs_seven, ".cs")
    cs_unclosed = 'var u = """"""\n    unclosed\n'
    assert '""""""' in blank_comments_outside_strings(cs_unclosed, ".cs")

    # Empty 3-quote raw strings concatenated with + are still normalized safely
    cs_concat = 'var a = """""" + """""";\n'
    assert _http_normalize_cs_raw(cs_concat) == 'var a = ""     + ""    ;\n'

    idx = AstGrepIndexer()
    syms_py = idx.extract_symbols("ff.py", 'SEP = "\x0c"\ndef after_ff(x: int) -> int:\n    return x\n')
    assert next(s for s in syms_py if s.name == "after_ff").signature == "def after_ff(x: int) -> int"
    syms_ts = idx.extract_symbols(
        "ls.ts", 'const sep = "\u2028";\nexport function afterSep(x: number): number {\n  return x;\n}\n'
    )
    assert next(s for s in syms_ts if s.name == "afterSep").signature == "export function afterSep(x: number): number"


def test_bug12_vue_sfc_request_offset_and_bug13_express_two_pass_mounts() -> None:
    """Bugs #12 and #13: Vue SFC fetch offset uses block_text; Express app.use works when declared after router.get."""
    idx = AstGrepIndexer()
    vue_src = (
        "<template><p>Welcome to Eidos app.</p></template>\n"
        '<script setup lang="ts">\n'
        "async function load() {\n"
        '  return fetch("/api/users");\n'
        "}\n"
        "</script>\n"
    )
    reqs = _extract_polyglot_http_requests(idx, Path("App.vue"), vue_src)
    assert any(r.name == "GET /api/users" for r in reqs), reqs

    express_src = (
        'import express from "express";\n'
        "const app = express();\n"
        "const usersRouter = express.Router();\n"
        'usersRouter.get("/profile", getProfile);\n'
        'app.use("/api/v1/users", usersRouter);\n'
    )
    eps = _extract_polyglot_http_endpoints(idx, Path("routes.ts"), express_src)
    assert any(e.name == "GET /api/v1/users/profile" for e in eps), eps


# ---------------------------------------------------------------------------
# P2 Contract Parity & DSL Parser Regressions (Bugs #18-#24)
# ---------------------------------------------------------------------------


def test_bug18_comment_as_named_child_across_rpc_ws_and_cli() -> None:
    """Bug #18: leading/trailing inline comments in Tree-sitter AST never drop RPC, WS, or CLI symbols."""
    tok_re = re.compile(r"^[A-Za-z0-9_./:-]+$")

    # tRPC parenthesized & router call with comments
    trpc_src = (
        "const r1 = t.router({ ping: publicProcedure.query(() => 1) });\n"
        "const r2 = t.router((/* c */ { getUser: publicProcedure.query(() => 1) }));\n"
        "const r3 = t.router(\n  // main router\n  { listUsers: publicProcedure.query(() => 1) }\n);\n"
    )
    assert _extract_trpc_file_procedures_ast(trpc_src, ".ts") == [
        ("ping", "ping"),
        ("getUser", "getUser"),
        ("listUsers", "listUsers"),
    ]

    # MCP JS/TS registration with comment
    reg_ts, _ = _scan_js_ts_handlers_ast(
        ".ts",
        'server.registerTool(\n  // Search tool\n  "search_docs", schema, handler\n)',
        js_registrations=frozenset({"registerTool"}),
        token_re=tok_re,
        include_dispatch=False,
    )
    assert reg_ts == [("registerTool", "search_docs")]

    # Python SgRoot fallback (decorator trailing comment, arg comment, register_tool comment, comparison comment)
    py_fallback_src = (
        "@mcp.tool()  # expose search tool\n"
        "async def search_docs(): pass\n"
        '@mcp.tool(\n  # name\n  "custom_tool"\n)\n'
        "def _impl(): pass\n"
        'server.register_tool(\n  # tool\n  "run_query", handler\n)\n'
        'if (\n  method == # check\n  "rpc/ping"\n): pass\n'
        "def broken(\n"
    )
    reg_py, disp_py = _scan_python_handlers_sg_fallback(
        py_fallback_src,
        py_decorators=frozenset({"tool"}),
        py_registrations=frozenset({"register_tool"}),
        allow_uri=False,
        token_re=tok_re,
        include_dispatch=True,
    )
    assert ("tool", "search_docs") in reg_py
    assert ("tool", "custom_tool") in reg_py
    assert ("register_tool", "run_query") in reg_py
    assert "rpc/ping" in disp_py

    # WebSocket TS/JS & Python fallback with comments
    ws_ts = (
        '@SubscribeMessage(\n  // event\n  "chat:send"\n)\n'
        'class G { f() { socket.emit(\n  /* reply */\n  "chat:ack", {}); } }\n'
    )
    assert _extract_js_ts_websocket_events_ast(ws_ts, ".ts") == ["chat:send", "chat:ack"]
    assert _extract_python_websocket_events_ast('socket.emit(\n  # event\n  "chat:msg", payload\n)\ndef broken(') == [
        "chat:msg"
    ]

    # Polyglot CLI with comments
    assert _extract_go_cobra_cli_ast(
        'package p\nfunc f(){ rootCmd.Flags().String(\n// flag\n"output", "json", "fmt") }'
    ) == (
        [],
        ["--output"],
    )
    assert _extract_rust_clap_cli_ast('fn f(){ Command::new(\n// cmd\n"deploy"); }') == (["deploy"], [])
    assert _extract_js_ts_cli_ast(
        'program.command(\n// cmd\n"deploy <env>"\n).option(\n/* flag */\n"--dry-run", "desc"\n)',
        ".ts",
    ) == (["deploy"], ["--dry-run"])


def test_bug19_bug20_bug21_dsl_parsers_regressions() -> None:
    """Bugs #19, #20, #21: Protobuf option identifier, SQL JSONB/dollar/GRANT-REVOKE, GraphQL top-level @directive."""
    # Bug #19: Protobuf
    p1 = parse_proto_declarations(
        'syntax = "proto3";\n'
        "message Envelope {\n"
        "  oneof option { string a = 1; int32 b = 2; }\n"
        "  message InnerPayload { string data = 1; }\n"
        "  enum InnerStatus { UNKNOWN = 0; }\n"
        "}\n"
    )
    assert p1.all_types == frozenset({"Envelope", "InnerPayload", "InnerStatus"})

    p2 = parse_proto_declarations(
        'syntax = "proto2";\n'
        "extend acme.option.v1.Config { optional string custom_tag = 50001; }\n"
        "service BillingService { rpc Charge (ChargeRequest) returns (ChargeResponse); }\n"
        "message ChargeRequest { optional string id = 1; }\n"
    )
    assert p2.services == ("BillingService",)
    assert p2.rpcs == ("Charge",)
    assert p2.top_level_types == ("ChargeRequest",)

    # Bug #20: SQL DDL
    sql_jsonb = (
        "CREATE VIEW v_events AS SELECT payload['a]b'] FROM raw_events;\nCREATE TABLE orders (id INT PRIMARY KEY);\n"
    )
    assert ("orders", ["orders"]) in parse_sql_ddl_declarations(sql_jsonb)

    sql_dollar = "CREATE TABLE app$v1$users (id INT PRIMARY KEY);\nCREATE TABLE orders (id INT PRIMARY KEY);\n"
    assert parse_sql_ddl_declarations(sql_dollar) == [
        ("app$v1$users", ["app$v1$users"]),
        ("orders", ["orders"]),
    ]

    sql_priv = "GRANT CREATE TABLE TO app_role;\nREVOKE CREATE VIEW FROM legacy_role;\nDENY CREATE PROCEDURE TO public;\nCREATE TABLE users (id INT);\n"
    assert parse_sql_ddl_declarations(sql_priv) == [("users", ["users"])]

    # Bug #21: GraphQL top-level @directive
    gql = parse_graphql_declarations("scalar DateTime @type\ntype Query {\n  now: DateTime\n}\n")
    assert gql.operations == ("now",)


def test_bug22_bug23_bug24_cs_cli_signalr_and_trpc_fallback() -> None:
    """Bugs #22, #23, #24: C# System.CommandLine named args, SignalR policy:/static, tRPC nested callback object."""
    # Bug #22: C# named args + negative control on RootCommand(description: ...)
    cs_cli = (
        'var root = new RootCommand(description: "Root desc");\n'
        'var cmd = new Command(name: "deploy", description: "Deploy app");\n'
        'var opt = new Option<bool>(description: "Dry run", name: "--dry-run");\n'
    )
    assert _extract_cs_cli_ast(cs_cli) == (["deploy"], ["--dry-run"])

    # Bug #23: SignalR lowercase policy: + exclude public static helpers
    cs_hub = (
        "public class ChatHub : Hub {\n"
        '  [Authorize(policy: "AdminOnly")] public Task AdminAction() => Task.CompletedTask;\n'
        "  public static string Helper(string s) => s;\n"
        "}\n"
    )
    assert _extract_signalr_hub_methods_ast(cs_hub) == [("AdminAction", ("authorize", ("AdminOnly",), ()))]

    # Bug #24: tRPC fallback skips nested callback objects calling .query()
    trpc_cb = (
        "export const userProcedures = {\n"
        "  listUsers: publicProcedure.query(async ({ ctx }) => ({\n"
        '    rows: ctx.db.query("SELECT * FROM users"),\n'
        "  })),\n"
        "};\n"
    )
    assert _extract_trpc_file_procedures_ast(trpc_cb, ".ts") == [("listUsers", "listUsers")]
