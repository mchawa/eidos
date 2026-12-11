"""Regression tests for v0.44 bug hunt Track 5: VCS / Drift & Lifecycle (Bugs 1, 2, 31-35)."""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import tarfile
import tempfile
from datetime import date
from pathlib import Path

import pytest

import eidos.core.index.graph.graph_index as _graph_index_mod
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
from eidos.core.spec.models import ValidationReport
from eidos.core.spec.parser import dump_spec_document, parse_spec_file
from eidos.core.workspace.project import _safe_resolve_or_none
from eidos.plugin.agents_md import project_agents_md_block
from eidos.plugin.managed_block import remove_managed_block, render_managed_block
from eidos.vcs.drift import detect_drift
from eidos.vcs.snapshot import (
    _materialize_head_snapshot,
    _neutralized_symlink_target,
    _safe_extract_member,
    _validate_onboarding_governance,
)


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return res.stdout.strip()


def _init_git_repo(root: Path) -> None:
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test User")


def _write_minimal_eidos(eidos_dir: Path) -> Path:
    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "domains" / "core" / "capabilities").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "system.adoc").write_text(
        "---\n"
        "type: product/system\n"
        "id: SYS-APP\n"
        "title: Sample App\n"
        "status: active\n"
        "version: 1.0.0\n"
        "archetypes: [service]\n"
        "---\n"
        "= Sample App\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "system-architecture.adoc").write_text(
        "---\n"
        "type: tech/architecture\n"
        "id: ARCH-APP\n"
        "title: Sample Architecture\n"
        "status: active\n"
        "c4_context:\n"
        "  actors: []\n"
        "  external_systems: []\n"
        "---\n"
        "= Architecture\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "core" / "domain.adoc").write_text(
        "---\n"
        "type: product/domain\n"
        "id: DOM-CORE\n"
        "title: Core Domain\n"
        "status: active\n"
        "classification: core\n"
        "---\n"
        "= Core Domain\n",
        encoding="utf-8",
    )
    return eidos_dir


def _write_memory_doc(path: Path, mem_id: str, title: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n"
        "type: agent/memory\n"
        f"id: {mem_id}\n"
        f"title: {title}\n"
        "category: feedback\n"
        "status: active\n"
        f"summary: Summary for {title}.\n"
        "verified_at: '2026-12-01'\n"
        "---\n"
        f"= {title}\n\n"
        "== Guidance\n\n"
        f"Guidance for {title}.\n",
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# Bug 1 (drift.py slice): detect_drift() preserves raw eidos_dir for eidos.yaml
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_bug_1_detect_drift_rejects_symlinked_eidos_and_outside_config(tmp_path: Path) -> None:
    """Bug 1: detect_drift does not pre-resolve eidos_dir before loading eidos.yaml and fails closed on symlinks."""
    # 1. Internal symlink repo/eidos -> repo/real_eidos with warn_only: true
    repo = tmp_path / "internal_sym_repo"
    repo.mkdir()
    _init_git_repo(repo)
    real_eidos = _write_minimal_eidos(repo / "real_eidos")
    (real_eidos / "eidos.yaml").write_text(
        "version: 1\ndrift:\n  warn_only: true\n  checks:\n    broken_references: off\n",
        encoding="utf-8",
    )
    (repo / "eidos").symlink_to("real_eidos")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "initial with symlinked eidos")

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
    (repo / "src" / "app.py").write_text("def run() -> int:\n    return 2\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "modify app")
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
    ext_eidos = _write_minimal_eidos(outside / "ext_eidos")
    (ext_eidos / "eidos.yaml").write_text("version: 1\ndrift:\n  warn_only: true\n", encoding="utf-8")
    repo2 = tmp_path / "external_sym_repo"
    repo2.mkdir()
    _init_git_repo(repo2)
    (repo2 / "eidos").symlink_to(ext_eidos)
    _git(repo2, "add", "-A")
    _git(repo2, "commit", "-qm", "external symlink")
    res_ext_sym = detect_drift(repo2, uncommitted=True)
    assert res_ext_sym.eval_config is not None
    assert res_ext_sym.eval_config.drift.warn_only is False
    assert res_ext_sym.eval_config_errors
    assert any("symbolic link" in err.lower() for err in res_ext_sym.validation_errors)
    assert res_ext_sym.is_clean is False

    # 3. Direct outside-repo eidos_dir (not symlink, outside repo_root containment)
    repo3 = tmp_path / "containment_repo"
    repo3.mkdir()
    _init_git_repo(repo3)
    (repo3 / "README.md").write_text("# Repo3\n", encoding="utf-8")
    _git(repo3, "add", "-A")
    _git(repo3, "commit", "-qm", "init repo3")
    res_outside = detect_drift(repo3, uncommitted=True, eidos_dir=ext_eidos)
    assert res_outside.eval_config is not None
    assert res_outside.eval_config.drift.warn_only is False
    assert res_outside.eval_config_errors
    assert any("outside repository root" in err.lower() for err in res_outside.validation_errors)
    assert res_outside.is_clean is False

    # 4. Positive control: legitimate symlinked workspace root with real eidos/ directory honors valid eidos.yaml
    real_ws = tmp_path / "real_ws_ok"
    real_ws.mkdir()
    _init_git_repo(real_ws)
    ok_eidos = _write_minimal_eidos(real_ws / "eidos")
    (ok_eidos / "eidos.yaml").write_text("version: 1\ndrift:\n  warn_only: true\n", encoding="utf-8")
    _git(real_ws, "add", "-A")
    _git(real_ws, "commit", "-qm", "init valid")
    sym_ws = tmp_path / "sym_ws_ok"
    sym_ws.symlink_to(real_ws)
    res_ok = detect_drift(sym_ws, uncommitted=True)
    assert res_ok.eval_config is not None
    assert res_ok.eval_config.drift.warn_only is True
    assert res_ok.eval_config_errors == []
    assert res_ok.is_clean is True


# ---------------------------------------------------------------------------
# Bug 2 (memory_format.py slice) + Bug 34: _check_memory_write_dirs_not_symlink
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_bug_2_and_34_memory_write_dirs_symlink_guards_and_host_roots(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bugs 2 & 34: Relative ./tmp|./var|./etc symlinks are rejected; symlinked HOME/TMPDIR/cwd succeed."""
    # 1. Relative ./tmp/eidos, ./var/eidos, ./etc/eidos with symlinked parent MUST be rejected
    outside = tmp_path / "outside_mem"
    _write_minimal_eidos(outside / "eidos")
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
    _write_minimal_eidos(real_home / "proj_nogit" / "eidos")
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
    _write_minimal_eidos(real_tmp / "proj_tmp" / "eidos")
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
    _write_minimal_eidos(real_proj / "eidos")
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


# ---------------------------------------------------------------------------
# Bug 31: Uninstalling the last Eidos plugin passes drift on AGENTS.md
# ---------------------------------------------------------------------------


def test_bug_31_uninstall_last_plugin_passes_agents_md_drift(tmp_path: Path) -> None:
    """Bug 31: Cleanly uninstalling the last Eidos plugin does not falsely fail drift on AGENTS.md."""
    old_agents = render_managed_block("agents-md", "# Eidos Managed Onboarding\n")

    # 1a. Unit: deleted AGENTS.md after all plugins uninstalled (repo_has_onboarding=False) -> clean
    eval_del = tmp_path / "eval_del"
    eval_del.mkdir()
    rep_del = ValidationReport()
    assert (
        _validate_onboarding_governance(
            onboarding_files=["AGENTS.md"],
            repo_root=eval_del,
            eval_root=eval_del,
            effective_uncommitted=True,
            fetch_versions_fn=lambda _p: (old_agents, None),
            validation_report=rep_del,
        )
        is False
    )
    assert rep_del.schema_errors == {}

    # 1b. Unit: AGENTS.md with managed block cleanly stripped preserving user prose -> clean
    eval_prose = tmp_path / "eval_prose"
    eval_prose.mkdir()
    (eval_prose / "AGENTS.md").write_text("# Team Guidelines\nCustom rules.\n", encoding="utf-8")
    rep_prose = ValidationReport()
    assert (
        _validate_onboarding_governance(
            onboarding_files=["AGENTS.md"],
            repo_root=eval_prose,
            eval_root=eval_prose,
            effective_uncommitted=True,
            fetch_versions_fn=lambda _p: (old_agents, "# Team Guidelines\nCustom rules.\n"),
            validation_report=rep_prose,
        )
        is False
    )
    assert rep_prose.schema_errors == {}

    # 1c. Unit: malformed markers STILL flagged even when repo_has_onboarding=False
    eval_bad = tmp_path / "eval_bad"
    eval_bad.mkdir()
    bad_agents = "<!-- eidos:begin agents-md -->\nunclosed marker\n"
    (eval_bad / "AGENTS.md").write_text(bad_agents, encoding="utf-8")
    rep_bad = ValidationReport()
    assert (
        _validate_onboarding_governance(
            onboarding_files=["AGENTS.md"],
            repo_root=eval_bad,
            eval_root=eval_bad,
            effective_uncommitted=True,
            fetch_versions_fn=lambda _p: (old_agents, bad_agents),
            validation_report=rep_bad,
        )
        is True
    )
    assert "AGENTS.md" in rep_bad.schema_errors

    # 1d. Unit: active onboarding + stripped AGENTS.md without opt-out STILL fails
    eval_active = tmp_path / "eval_active"
    (eval_active / ".agents" / "skills" / "eidos").mkdir(parents=True)
    (eval_active / ".agents" / "skills" / "eidos" / "SKILL.md").write_text(
        "---\nname: eidos\ndescription: Core Eidos workflow.\n---\n# Eidos\n",
        encoding="utf-8",
    )
    (eval_active / "AGENTS.md").write_text("# Wiped\n", encoding="utf-8")
    rep_active = ValidationReport()
    assert (
        _validate_onboarding_governance(
            onboarding_files=["AGENTS.md"],
            repo_root=eval_active,
            eval_root=eval_active,
            effective_uncommitted=True,
            fetch_versions_fn=lambda _p: (old_agents, "# Wiped\n"),
            validation_report=rep_active,
        )
        is True
    )
    assert "AGENTS.md" in rep_active.schema_errors

    # 2. End-to-end: project agents-md -> commit -> remove managed block -> detect_drift (both deleted & prose-preserved AGENTS.md)
    for preserve_prose in (False, True):
        repo = tmp_path / f"e2e_uninstall_{'prose' if preserve_prose else 'delete'}"
        repo.mkdir()
        _init_git_repo(repo)
        eidos_dir = _write_minimal_eidos(repo / "eidos")
        if preserve_prose:
            (repo / "AGENTS.md").write_text("# Existing Team Rules\nKeep tests green.\n", encoding="utf-8")
        project_agents_md_block(repo, force=True)
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "init agents-md")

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

        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "uninstall last plugin")
        dr_range = detect_drift(repo, base_ref="HEAD~1", head_ref="HEAD", uncommitted=False, eidos_dir=eidos_dir)
        assert dr_range.drift_detected is False
        assert dr_range.is_clean is True
        assert "AGENTS.md" not in dr_range.validation_report.schema_errors

    # 3. Stripping AGENTS.md while .agents/skills/eidos/SKILL.md remains installed MUST still fail drift
    repo_multi = tmp_path / "e2e_multi_plugin"
    repo_multi.mkdir()
    _init_git_repo(repo_multi)
    eidos_multi = _write_minimal_eidos(repo_multi / "eidos")
    (repo_multi / ".agents" / "skills" / "eidos").mkdir(parents=True)
    (repo_multi / ".agents" / "skills" / "eidos" / "SKILL.md").write_text(
        "---\nname: eidos\ndescription: Eidos.\n---\n# Eidos\n", encoding="utf-8"
    )
    project_agents_md_block(repo_multi, force=True)
    _git(repo_multi, "add", "-A")
    _git(repo_multi, "commit", "-qm", "install skill and agents-md")
    (repo_multi / "AGENTS.md").write_text("# Stripped while skill still installed\n", encoding="utf-8")
    dr_strip = detect_drift(repo_multi, uncommitted=True, eidos_dir=eidos_multi)
    assert dr_strip.drift_detected is True
    assert "AGENTS.md" in dr_strip.validation_report.schema_errors


# ---------------------------------------------------------------------------
# Bug 32: Commit-range detect_drift resolves SpecDelta baselines against head_ref/base_ref
# ---------------------------------------------------------------------------


def test_bug_32_commit_range_delta_baseline_uses_head_ref_not_checked_out_head(tmp_path: Path) -> None:
    """Bug 32: Commit-range drift evaluates SpecDelta modify baselines against --head/--base instead of checked-out HEAD."""
    repo = tmp_path / "delta_ref_repo"
    repo.mkdir()
    _init_git_repo(repo)
    eidos_dir = _write_minimal_eidos(repo / "eidos")
    (eidos_dir / "deltas").mkdir(parents=True, exist_ok=True)

    (eidos_dir / "architecture" / "containers" / "cnt-core.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CORE\n"
        "title: Core Service\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "domain: DOM-CORE\n"
        "source_path: src\n"
        "---\n"
        "= Core Service\n",
        encoding="utf-8",
    )
    cmp_v1 = (
        "---\n"
        "type: tech/component\n"
        "id: CMP-AUTH\n"
        "title: Auth Component\n"
        "container: CNT-CORE\n"
        "status: active\n"
        "version: 1.0.0\n"
        "source_path: src/auth.py\n"
        "---\n"
        "= Auth Component\n\n"
        "Handles authentication v1.\n"
    )
    cmp_v2 = (
        "---\n"
        "type: tech/component\n"
        "id: CMP-AUTH\n"
        "title: Auth Component\n"
        "container: CNT-CORE\n"
        "status: active\n"
        "version: 2.0.0\n"
        "source_path: src/auth.py\n"
        "---\n"
        "= Auth Component\n\n"
        "Handles authentication v2 with PKCE.\n"
    )
    cmp_path = eidos_dir / "architecture" / "components" / "cmp-auth.adoc"
    cmp_path.write_text(cmp_v1, encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src" / "auth.py").write_text("def login() -> bool:\n    return True\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "M0 baseline")
    m0_sha = _git(repo, "rev-parse", "HEAD")

    def _delta_text(dlt_id: str, status: str, *, base_commit: str | None = None) -> str:
        vcs_section = f"vcs:\n  base_commit: {base_commit}\n" if base_commit else ""
        return (
            "---\n"
            "type: delta/mutation\n"
            f"id: {dlt_id}\n"
            f"title: Update Auth ({dlt_id})\n"
            f"status: {status}\n"
            f"{vcs_section}"
            "intent:\n"
            "  kind: feature\n"
            "  motivation: Upgrade auth flow.\n"
            "mutations:\n"
            "  - operation: modify\n"
            "    target: CMP-AUTH\n"
            "    details: Update CMP-AUTH specification.\n"
            "---\n"
            f"= Update Auth ({dlt_id})\n"
        )

    # Branch 1: feat_unmod adds applied + proposed deltas (NO vcs.base_commit) WITHOUT modifying CMP-AUTH
    _git(repo, "checkout", "-qb", "feat_unmod", m0_sha)
    (eidos_dir / "deltas").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "deltas" / "dlt-2026-010.adoc").write_text(_delta_text("DLT-2026-010", "applied"), encoding="utf-8")
    (eidos_dir / "deltas" / "dlt-2026-020.adoc").write_text(_delta_text("DLT-2026-020", "proposed"), encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "feat_unmod: applied+proposed deltas without modifying CMP-AUTH")

    # Branch 2: feat_same adds applied + proposed deltas (NO vcs.base_commit) AND modifies CMP-AUTH to v2
    _git(repo, "checkout", "-qb", "feat_same", m0_sha)
    (eidos_dir / "deltas").mkdir(parents=True, exist_ok=True)
    cmp_path.write_text(cmp_v2, encoding="utf-8")
    (eidos_dir / "deltas" / "dlt-2026-011.adoc").write_text(_delta_text("DLT-2026-011", "applied"), encoding="utf-8")
    (eidos_dir / "deltas" / "dlt-2026-021.adoc").write_text(_delta_text("DLT-2026-021", "proposed"), encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "feat_same: applied+proposed deltas with CMP-AUTH v2")

    # Branch 3: feat_stale_base has unreachable vcs.base_commit and leaves CMP-AUTH unmodified
    _git(repo, "checkout", "-qb", "feat_stale_base", m0_sha)
    (eidos_dir / "deltas").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "deltas" / "dlt-2026-012.adoc").write_text(
        _delta_text("DLT-2026-012", "applied", base_commit="0" * 40),
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "feat_stale_base: unreachable base_commit without modifying CMP-AUTH")

    # Advance main (checked-out HEAD!) to M1 with the EXACT SAME CMP-AUTH v2 content as feat_same
    _git(repo, "checkout", "-q", "main")
    cmp_path.write_text(cmp_v2, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "M1 main updates CMP-AUTH to v2")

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
        repo, "eidos/deltas/dlt-2026-010.adoc", check_in_head=True, head_ref="HEAD"
    )
    in_feat, commit_feat, has_parent_feat = _inspect_delta_git_creation(
        repo, "eidos/deltas/dlt-2026-010.adoc", check_in_head=True, head_ref="feat_unmod"
    )
    assert in_main is False
    assert commit_main is None
    assert in_feat is True
    assert commit_feat is not None
    assert has_parent_feat is True

    # 5. Direct unit check on verify_delta_mutations and is_delta_ready_to_apply with head_ref + base_ref
    # Simulate evaluating a snapshot where delta was renamed/not found by diff-filter=A -> must use base_ref, not HEAD
    snap_dir = tmp_path / "manual_snap"
    snap_eidos = _write_minimal_eidos(snap_dir / "eidos")
    (snap_eidos / "deltas").mkdir(parents=True, exist_ok=True)
    (snap_eidos / "architecture" / "components" / "cmp-auth.adoc").write_text(cmp_v1, encoding="utf-8")
    renamed_dlt = snap_eidos / "deltas" / "dlt-2026-099-renamed.adoc"
    renamed_dlt.write_text(_delta_text("DLT-2026-099", "proposed"), encoding="utf-8")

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


# ---------------------------------------------------------------------------
# Bug 33: _is_contract_target_mapped & discover_repository_blueprint partial dir coverage
# ---------------------------------------------------------------------------


def test_bug_33_contract_target_mapped_and_partial_route_dir_discovery(tmp_path: Path) -> None:
    """Bug 33: Partial coverage of a route directory must NOT hide unmapped sibling HTTP route files."""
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

    # 2. End-to-end discover_repository_blueprint with partial CTR-* coverage, partial OpenAPI coverage & root multi-files
    repo = tmp_path / "partial_routes_repo"
    init_repository(repo, title="Partial Routes Repo")
    eidos_dir = repo / "eidos"

    # 2a. Directory src/routers/ with users.py (mapped by CTR-USERS-HTTP) and payments.py (UNMAPPED)
    routers_dir = repo / "src" / "routers"
    routers_dir.mkdir(parents=True)
    (routers_dir / "users.py").write_text(
        'from fastapi import APIRouter\nrouter = APIRouter()\n@router.get("/users")\ndef list_users():\n    return []\n',
        encoding="utf-8",
    )
    (routers_dir / "payments.py").write_text(
        "from fastapi import APIRouter\nrouter = APIRouter()\n"
        '@router.get("/payments")\ndef list_payments():\n    return []\n'
        '@router.post("/payments")\ndef create_payment():\n    return {}\n',
        encoding="utf-8",
    )

    ctr_users = create_spec(eidos_dir, "contract", "CTR-USERS-HTTP", "Users HTTP Contract")
    d_users = parse_spec_file(ctr_users)
    d_users.frontmatter["status"] = "active"
    d_users.frontmatter["protocol"] = "rest_http"
    d_users.frontmatter["specification_file"] = "src/routers/users.py"
    ctr_users.write_text(dump_spec_document(d_users.frontmatter, d_users.body), encoding="utf-8")

    # 2b. Directory src/api_routes/ with public.py (covered by OpenAPI component) and internal.py (UNMAPPED)
    api_routes = repo / "src" / "api_routes"
    api_routes.mkdir(parents=True)
    (api_routes / "public.py").write_text(
        'from fastapi import APIRouter\nrouter = APIRouter()\n@router.get("/public")\ndef pub():\n    return {}\n',
        encoding="utf-8",
    )
    (api_routes / "internal.py").write_text(
        'from fastapi import APIRouter\nrouter = APIRouter()\n@router.post("/internal")\ndef intern():\n    return {}\n',
        encoding="utf-8",
    )
    (repo / "contracts").mkdir(parents=True, exist_ok=True)
    (repo / "contracts" / "public-openapi.yaml").write_text("openapi: 3.1.0\n", encoding="utf-8")
    ctr_oapi = create_spec(eidos_dir, "contract", "CTR-PUBLIC-OPENAPI", "Public OpenAPI")
    d_oapi = parse_spec_file(ctr_oapi)
    d_oapi.frontmatter["status"] = "active"
    d_oapi.frontmatter["protocol"] = "openapi"
    d_oapi.frontmatter["specification_file"] = "contracts/public-openapi.yaml"
    ctr_oapi.write_text(dump_spec_document(d_oapi.frontmatter, d_oapi.body), encoding="utf-8")
    cnt_pub = create_spec(eidos_dir, "container", "CNT-PUBLIC", "Public Container")
    d_cnt = parse_spec_file(cnt_pub)
    d_cnt.frontmatter["status"] = "active"
    d_cnt.frontmatter["source_path"] = "src/api_routes/public.py"
    d_cnt.frontmatter["contracts"] = {"provides": ["CTR-PUBLIC-OPENAPI"], "consumes": []}
    cnt_pub.write_text(dump_spec_document(d_cnt.frontmatter, d_cnt.body), encoding="utf-8")

    bp = discover_repository_blueprint(repo_root=repo, eidos_dir=eidos_dir)
    rest_by_path = {c["specification_file"]: c for c in bp["contracts"] if c["protocol"] == "rest_http"}

    # src/routers must NOT collapse into a falsely-mapped directory; payments.py must surface as unmapped!
    assert "src/routers" not in rest_by_path
    assert "src/routers/payments.py" in rest_by_path
    assert rest_by_path["src/routers/payments.py"]["already_mapped"] is False
    assert rest_by_path["src/routers/payments.py"]["route_count"] == 2
    assert "src/routers/users.py" in rest_by_path
    assert rest_by_path["src/routers/users.py"]["already_mapped"] is True
    assert rest_by_path["src/routers/users.py"]["route_count"] == 1

    # Partial OpenAPI: public.py is omitted (covered by OpenAPI), internal.py surfaces as unmapped!
    assert "src/api_routes" not in rest_by_path
    assert "src/api_routes/public.py" not in rest_by_path
    assert "src/api_routes/internal.py" in rest_by_path
    assert rest_by_path["src/api_routes/internal.py"]["already_mapped"] is False
    assert rest_by_path["src/api_routes/internal.py"]["route_count"] == 1

    # Full unmapped count: payments.py + internal.py = 2 (public-openapi.yaml is mapped by CTR-PUBLIC-OPENAPI)
    assert bp["summary"]["contracts_unmapped"] == 2


# ---------------------------------------------------------------------------
# Bug 35: find_memory_by_id_or_path resolves relative paths against target eidos_dir before CWD
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_bug_35_find_memory_monorepo_relative_path_and_containment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bug 35: find_memory_by_id_or_path prioritizes target subproject eidos_dir over CWD while preserving security."""
    monorepo = tmp_path / "monorepo"
    root_eidos = _write_minimal_eidos(monorepo / "eidos")
    api_eidos = _write_minimal_eidos(monorepo / "apps" / "api" / "eidos")

    # Same-named memories exist in BOTH root eidos/memory/ and apps/api/eidos/memory/
    root_mem = root_eidos / "memory" / "mem-shared-1111.adoc"
    api_mem = api_eidos / "memory" / "mem-shared-1111.adoc"
    _write_memory_doc(root_mem, "MEM-SHARED-1111", "Root Shared Memory")
    _write_memory_doc(api_mem, "MEM-SHARED-1111", "API Shared Memory")

    # Root-only memory that does NOT exist in apps/api
    root_only_mem = root_eidos / "memory" / "mem-root-only-2222.adoc"
    _write_memory_doc(root_only_mem, "MEM-ROOT-ONLY-2222", "Root Only Memory")

    # Same-named archived memories in BOTH root and subproject
    root_arch = root_eidos / "memory" / "archive" / "mem-old-3333.adoc"
    api_arch = api_eidos / "memory" / "archive" / "mem-old-3333.adoc"
    _write_memory_doc(root_arch, "MEM-OLD-3333", "Root Archived Memory")
    _write_memory_doc(api_arch, "MEM-OLD-3333", "API Archived Memory")

    # Run from monorepo root (simulating `eidos memory show -p apps/api/eidos ...`)
    monkeypatch.chdir(monorepo)

    assert find_memory_by_id_or_path(api_eidos, "eidos/memory/mem-shared-1111.adoc") == api_mem.resolve()
    assert find_memory_by_id_or_path(api_eidos, "memory/mem-shared-1111.adoc") == api_mem.resolve()
    assert find_memory_by_id_or_path(api_eidos, "mem-shared-1111.adoc") == api_mem.resolve()
    # CWD-relative full monorepo path still works as fallback when contained in api_eidos/memory
    assert find_memory_by_id_or_path(api_eidos, "apps/api/eidos/memory/mem-shared-1111.adoc") == api_mem.resolve()

    # Archived subproject resolution respects include_archived flag
    assert (
        find_memory_by_id_or_path(api_eidos, "eidos/memory/archive/mem-old-3333.adoc", include_archived=True)
        == api_arch.resolve()
    )
    with pytest.raises(ValueError, match="archived"):
        find_memory_by_id_or_path(api_eidos, "eidos/memory/archive/mem-old-3333.adoc", include_archived=False)

    # Root-only memory queried against api_eidos MUST be rejected (not leaked from CWD)
    with pytest.raises(ValueError, match="not 'agent/memory'"):
        find_memory_by_id_or_path(api_eidos, "eidos/memory/mem-root-only-2222.adoc")

    # Path traversal and absolute outside paths MUST still be rejected
    with pytest.raises(ValueError, match="not 'agent/memory'"):
        find_memory_by_id_or_path(api_eidos, "../system.adoc")
    with pytest.raises(ValueError, match="not 'agent/memory'"):
        find_memory_by_id_or_path(api_eidos, str(root_mem))

    # Symlink inside apps/api/eidos/memory/ MUST still be rejected
    sym_mem = api_eidos / "memory" / "mem-sym-4444.adoc"
    sym_mem.symlink_to(root_only_mem)
    with pytest.raises(ValueError, match="symlink"):
        find_memory_by_id_or_path(api_eidos, "eidos/memory/mem-sym-4444.adoc")
    with pytest.raises(ValueError, match="symlink"):
        find_memory_by_id_or_path(api_eidos, "mem-sym-4444.adoc")
    with pytest.raises(ValueError, match="symlink"):
        find_memory_by_id_or_path(api_eidos, "apps/api/eidos/memory/mem-sym-4444.adoc")
    sym_mem.unlink()


# ---------------------------------------------------------------------------
# F19: _lexical_eidos_rel_path & detect_delta_conflicts on non-existent targets
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_f19_lexical_eidos_rel_path_and_detect_delta_conflicts_nonexistent_targets(tmp_path: Path) -> None:
    """F19: eidos/-prefixed, standard eidos-relative, and doc-relative ../ non-existent targets canonicalize identically."""
    eidos_dir = _write_minimal_eidos(tmp_path / "eidos")
    deltas_dir = eidos_dir / "deltas"
    deltas_dir.mkdir(parents=True, exist_ok=True)
    outside = tmp_path / "outside_f19"
    outside.mkdir()
    (eidos_dir / "sym_out").symlink_to(outside)

    dlt_anchor = deltas_dir / "dlt-2026-901.adoc"

    # 1. All three forms for a not-yet-created component spec canonicalize identically
    expected = "architecture/components/new-auth.adoc"
    assert _lexical_eidos_rel_path("eidos/architecture/components/new-auth.adoc", eidos_dir, dlt_anchor) == expected
    assert _lexical_eidos_rel_path("architecture/components/new-auth.adoc", eidos_dir, dlt_anchor) == expected
    assert _lexical_eidos_rel_path("../architecture/components/new-auth.adoc", eidos_dir, dlt_anchor) == expected
    assert _lexical_eidos_rel_path("./../architecture/components/new-auth.adoc", eidos_dir, dlt_anchor) == expected

    # 2. Other standard eidos top-level dirs & root specs canonicalize identically across all forms
    for top_dir in ("domains", "policies", "personas", "design", "deltas", "explorations", "memory"):
        rel = f"{top_dir}/new-item.adoc"
        assert _lexical_eidos_rel_path(f"eidos/{rel}", eidos_dir, dlt_anchor) == rel
        assert _lexical_eidos_rel_path(rel, eidos_dir, dlt_anchor) == rel
        assert _lexical_eidos_rel_path(f"../{rel}", eidos_dir, dlt_anchor) == rel

    for root_spec in ("system.adoc", "architecture.adoc"):
        assert _lexical_eidos_rel_path(root_spec, eidos_dir, dlt_anchor) == root_spec
        assert _lexical_eidos_rel_path(f"eidos/{root_spec}", eidos_dir, dlt_anchor) == root_spec
        assert _lexical_eidos_rel_path(f"../{root_spec}", eidos_dir, dlt_anchor) == root_spec

    # 3. Explicitly doc-relative paths and bare non-root filenames anchor at delta_file.parent
    assert _lexical_eidos_rel_path("./sibling-delta.adoc", eidos_dir, dlt_anchor) == "deltas/sibling-delta.adoc"
    assert _lexical_eidos_rel_path("sibling-delta.adoc", eidos_dir, dlt_anchor) == "deltas/sibling-delta.adoc"

    # 4. Containment & symlink rejection still hold
    assert _lexical_eidos_rel_path("../../outside.adoc", eidos_dir, dlt_anchor) is None
    assert _lexical_eidos_rel_path("eidos/../outside.adoc", eidos_dir, dlt_anchor) is None
    assert _lexical_eidos_rel_path("architecture/../../outside.adoc", eidos_dir, dlt_anchor) is None
    assert _lexical_eidos_rel_path("../sym_out/evil.adoc", eidos_dir, dlt_anchor) is None

    # 5. End-to-end detect_delta_conflicts on three active deltas targeting non-existent new-auth.adoc
    def _write_add_delta(dlt_id: str, target_str: str) -> None:
        (deltas_dir / f"{dlt_id.lower()}.adoc").write_text(
            "---\n"
            "type: delta/mutation\n"
            f"id: {dlt_id}\n"
            f"title: Add New Auth ({dlt_id})\n"
            "status: proposed\n"
            "intent:\n"
            "  kind: feature\n"
            "  motivation: Introduce new auth component.\n"
            "mutations:\n"
            "  - operation: add\n"
            f"    target: {target_str}\n"
            "    details: Create new auth component spec.\n"
            "---\n"
            f"= Add New Auth ({dlt_id})\n",
            encoding="utf-8",
        )

    _write_add_delta("DLT-2026-901", "eidos/architecture/components/new-auth.adoc")
    _write_add_delta("DLT-2026-902", "architecture/components/new-auth.adoc")
    _write_add_delta("DLT-2026-903", "../architecture/components/new-auth.adoc")

    report = detect_delta_conflicts(eidos_dir, include_blast_radius=False)
    assert report["has_direct_conflicts"] is True
    assert len(report["direct_target_conflicts"]) == 3
    assert {c["target"] for c in report["direct_target_conflicts"]} == {expected}
    assert {(c["delta_a"], c["delta_b"]) for c in report["direct_target_conflicts"]} == {
        ("DLT-2026-901", "DLT-2026-902"),
        ("DLT-2026-901", "DLT-2026-903"),
        ("DLT-2026-902", "DLT-2026-903"),
    }


# ---------------------------------------------------------------------------
# F20 & F21: AuditEngine tombstone regex context & metacharacter ID isolation
# ---------------------------------------------------------------------------


def test_f20_f21_audit_tombstone_context_regex_and_metachar_id_isolation(tmp_path: Path) -> None:
    """F20 & F21: ID-led context regexes match their ID while metacharacter ID patterns maintain strict ID isolation."""
    # 1. Direct unit checks covering F20 + F21 edge cases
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
    deltas_dir = eidos_dir / "deltas"
    src_dir = tmp_path / "src"
    deltas_dir.mkdir(parents=True)
    src_dir.mkdir(parents=True)

    (deltas_dir / "dlt-2026-910.adoc").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-910\n"
        "title: Tombstone Regex Isolation\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: enabler\n"
        "  motivation: Retire multiple legacy components.\n"
        "mutations:\n"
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
        "    target: CMP-SECRET\n"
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
        "---\n"
        "= Tombstone Regex Isolation\n",
        encoding="utf-8",
    )

    (src_dir / "ctx_space.py").write_text("# CMP-OLD-1 deprecated CMP-OTHER\n", encoding="utf-8")
    (src_dir / "ctx_dot.py").write_text("x = 'CMP-OLD-1.legacy'; y = 'CMP-OTHER'\n", encoding="utf-8")
    (src_dir / "ctx_colon.py").write_text("# CMP-OLD-1:retired CMP-OTHER\n", encoding="utf-8")
    (src_dir / "ctx_paren.py").write_text("# CMP-OLD-1(removed) CMP-OTHER\n", encoding="utf-8")
    (src_dir / "ctx_wild.py").write_text("# CMP-OLD-1 deprecated CMP-OTHER\n", encoding="utf-8")
    (src_dir / "meta_digits.py").write_text("refs = ['CMP-123', 'CMP-SECRET']\n", encoding="utf-8")
    (src_dir / "meta_group.py").write_text("refs = ['CMP-OLD-AUTH', 'CMP-SECRET']\n", encoding="utf-8")
    (src_dir / "meta_prefix_alt.py").write_text("refs = ['CNT-LEGACY', 'CMP-LEGACY', 'CMP-SECRET']\n", encoding="utf-8")

    try:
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
    finally:
        if _graph_index_mod._INDEX_INSTANCE is not None:
            _graph_index_mod._INDEX_INSTANCE.close()
            _graph_index_mod._INDEX_INSTANCE = None


# ---------------------------------------------------------------------------
# F22: Guaranteed-unique dangling symlink neutralization in snapshot.py
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_f22_snapshot_symlink_neutralization_unique_placeholders_no_eloop_or_collision(tmp_path: Path) -> None:
    """F22: Neutralizing symlinks when placeholder sibling names exist never creates ELOOP cycles or non-dangling targets."""
    # 1. Direct unit checks on _neutralized_symlink_target
    sandbox = (tmp_path / "ph_sandbox").resolve()
    sandbox.mkdir()
    assert _neutralized_symlink_target(sandbox / "escape_link") == "__eidos_outside_symlink__"
    assert _neutralized_symlink_target(sandbox / "__eidos_outside_symlink__") == "__eidos_outside_symlink_target__"

    (sandbox / "__eidos_outside_symlink__").write_text("real file\n", encoding="utf-8")
    tok1 = _neutralized_symlink_target(sandbox / "escape_link")
    assert tok1.startswith("__eidos_outside_symlink_") and tok1.endswith("__")
    assert tok1 != "__eidos_outside_symlink__"
    assert not (sandbox / tok1).exists() and not (sandbox / tok1).is_symlink()

    (sandbox / "__eidos_outside_symlink_target__").write_text("real target\n", encoding="utf-8")
    tok2 = _neutralized_symlink_target(sandbox / "__eidos_outside_symlink__")
    assert tok2.startswith("__eidos_outside_symlink_") and tok2.endswith("__")
    assert tok2 not in ("__eidos_outside_symlink__", "__eidos_outside_symlink_target__")
    assert not (sandbox / tok2).exists() and not (sandbox / tok2).is_symlink()

    # 2. _safe_extract_member avoids colliding with an existing sibling regular file __eidos_outside_symlink__
    tar_dir = (tmp_path / "tar_sandbox").resolve()
    (tar_dir / "sub").mkdir(parents=True)
    (tar_dir / "sub" / "__eidos_outside_symlink__").write_text("real sibling\n", encoding="utf-8")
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
    repo = tmp_path / "adv_snap_repo"
    repo.mkdir()
    _init_git_repo(repo)
    eidos_dir = _write_minimal_eidos(repo / "eidos")
    (repo / "README.md").write_text("# Adv Snap\n", encoding="utf-8")

    # (a) Root: BOTH placeholder names are escaping symlinks (previously created a mutual ELOOP cycle!)
    os.symlink("/etc/passwd", repo / "__eidos_outside_symlink__")
    os.symlink("/etc/shadow", repo / "__eidos_outside_symlink_target__")

    # (b) dir_cycle: Literal mutual ELOOP cycle between the two placeholder names
    (repo / "dir_cycle").mkdir()
    os.symlink("__eidos_outside_symlink_target__", repo / "dir_cycle" / "__eidos_outside_symlink__")
    os.symlink("__eidos_outside_symlink__", repo / "dir_cycle" / "__eidos_outside_symlink_target__")

    # (c) dir_file_target: Regular file __eidos_outside_symlink_target__ + escaping __eidos_outside_symlink__
    (repo / "dir_file_target").mkdir()
    (repo / "dir_file_target" / "__eidos_outside_symlink_target__").write_text("secret sibling\n", encoding="utf-8")
    os.symlink("/etc/passwd", repo / "dir_file_target" / "__eidos_outside_symlink__")

    # (d) dir_file_primary: Regular file __eidos_outside_symlink__ + escaping escape_sym
    (repo / "dir_file_primary").mkdir()
    (repo / "dir_file_primary" / "__eidos_outside_symlink__").write_text("primary sibling\n", encoding="utf-8")
    os.symlink("/etc/passwd", repo / "dir_file_primary" / "escape_sym")

    # (e) dir_valid_sym: Valid in-repo symlink __eidos_outside_symlink_target__ -> ../README.md + escaping __eidos_outside_symlink__
    (repo / "dir_valid_sym").mkdir()
    os.symlink("../README.md", repo / "dir_valid_sym" / "__eidos_outside_symlink_target__")
    os.symlink("/etc/passwd", repo / "dir_valid_sym" / "__eidos_outside_symlink__")

    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "adversarial placeholder symlinks")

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


# ---------------------------------------------------------------------------
# Review Fixer 4: Findings 1, 3, and 4 (+ zero-config symlink fail-closed)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_review4_finding_1_memory_write_dirs_rejects_nonexistent_parent_traversal_symlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finding 1: _check_memory_write_dirs_not_symlink blocks <nonexistent>/../<symlink> traversal before mkdir."""
    outside = tmp_path / "outside_f1"
    _write_minimal_eidos(outside / "eidos")

    ws = tmp_path / "ws_f1"
    ws.mkdir()
    real_eidos = _write_minimal_eidos(ws / "real_eidos")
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
    _write_minimal_eidos(real_home / "proj" / "eidos")
    (real_home / "proj" / "sub").mkdir()
    with monkeypatch.context() as mp:
        mp.setenv("HOME", str(sym_home))
        _check_memory_write_dirs_not_symlink(sym_home / "proj" / "sub" / ".." / "eidos")


def test_review4_finding_3_unclosed_agents_md_marker_fails_after_last_plugin_uninstall(tmp_path: Path) -> None:
    """Finding 3: Truncated/unclosed agents-md markers fail drift even when repo_has_onboarding is False."""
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
        eval_dir.mkdir()
        (eval_dir / "AGENTS.md").write_text(bad_text, encoding="utf-8")
        rep = ValidationReport()
        assert (
            _validate_onboarding_governance(
                onboarding_files=["AGENTS.md"],
                repo_root=eval_dir,
                eval_root=eval_dir,
                effective_uncommitted=True,
                fetch_versions_fn=lambda _p, _old=old_agents, _new=bad_text: (_old, _new),
                validation_report=rep,
            )
            is True
        ), f"Expected malformed drift for case {idx}: {bad_text!r}"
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
        eval_ok.mkdir()
        (eval_ok / "AGENTS.md").write_text(ok_text, encoding="utf-8")
        rep_ok = ValidationReport()
        assert (
            _validate_onboarding_governance(
                onboarding_files=["AGENTS.md"],
                repo_root=eval_ok,
                eval_root=eval_ok,
                effective_uncommitted=True,
                fetch_versions_fn=lambda _p, _old=old_agents, _new=ok_text: (_old, _new),
                validation_report=rep_ok,
            )
            is False
        )
        assert rep_ok.schema_errors == {}

    # 3. End-to-end: remove onboarding block then corrupt AGENTS.md with unclosed begin marker -> fails uncommitted & commit-range
    repo = tmp_path / "e2e_unclosed_agents"
    repo.mkdir()
    _init_git_repo(repo)
    eidos_dir = _write_minimal_eidos(repo / "eidos")
    project_agents_md_block(repo, force=True)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init agents-md")

    remove_managed_block(repo / "AGENTS.md", "agents-md", root=repo)
    (repo / "AGENTS.md").write_text("<!-- eidos:begin agents-md sha256:1234567890ab\n", encoding="utf-8")

    dr_unc = detect_drift(repo, uncommitted=True, eidos_dir=eidos_dir)
    assert dr_unc.drift_detected is True
    assert dr_unc.is_clean is False
    assert "AGENTS.md" in dr_unc.validation_report.schema_errors

    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "corrupted agents marker after uninstall")
    dr_rng = detect_drift(repo, base_ref="HEAD~1", head_ref="HEAD", uncommitted=False, eidos_dir=eidos_dir)
    assert dr_rng.drift_detected is True
    assert dr_rng.is_clean is False
    assert "AGENTS.md" in dr_rng.validation_report.schema_errors


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_review4_finding_4_commit_range_and_zero_config_eidos_symlink_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finding 4 + zero-config symlink guard: external/internal eidos symlinks fail closed in commit-range & uncommitted runs."""
    outside = tmp_path / "outside_f4"
    ext_eidos = _write_minimal_eidos(outside / "ext_eidos")

    # 1. Commit-range: PR branch replaces eidos/ with external symlink (no eidos.yaml) AND working tree also points outside
    repo = tmp_path / "pr_ext_sym_repo"
    repo.mkdir()
    _init_git_repo(repo)
    _write_minimal_eidos(repo / "eidos")
    (repo / "README.md").write_text("# Base\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base valid eidos")
    base_sha = _git(repo, "rev-parse", "HEAD")

    (repo / "README.md").write_text("# Base v2\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "second clean commit on main")
    clean_head_sha = _git(repo, "rev-parse", "HEAD")

    _git(repo, "checkout", "-qb", "pr_ext_sym", base_sha)
    _git(repo, "rm", "-rfq", "eidos")
    shutil.rmtree(repo / "eidos", ignore_errors=True)
    (repo / "eidos").symlink_to(ext_eidos)
    _git(repo, "add", "eidos")
    _git(repo, "commit", "-qm", "replace eidos with external symlink")

    # 1a. Commit-range against PR branch MUST fail closed even without eidos.yaml and even with EIDOS_DRIFT_WARN_ONLY=1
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

    # 1b. While working tree STILL has external symlink eidos -> ext_eidos, commit-range on clean main commits MUST still
    # materialize snapshot and pass without leaking working-tree symlink or aborting snapshot materialization!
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
    repo_int = tmp_path / "zero_cfg_internal_sym"
    repo_int.mkdir()
    _init_git_repo(repo_int)
    _write_minimal_eidos(repo_int / "real_eidos")
    (repo_int / "eidos").symlink_to("real_eidos")
    _git(repo_int, "add", "-A")
    _git(repo_int, "commit", "-qm", "initial zero-config internal symlink")
    (repo_int / "README.md").write_text("# Touch\n", encoding="utf-8")
    _git(repo_int, "add", "-A")
    _git(repo_int, "commit", "-qm", "touch readme")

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
    repo_ext_unc = tmp_path / "zero_cfg_ext_unc"
    repo_ext_unc.mkdir()
    _init_git_repo(repo_ext_unc)
    (repo_ext_unc / "eidos").symlink_to(ext_eidos)
    _git(repo_ext_unc, "add", "-A")
    _git(repo_ext_unc, "commit", "-qm", "external symlink zero-config")
    dr_ext_unc = detect_drift(repo_ext_unc, uncommitted=True)
    assert dr_ext_unc.is_clean is False
    assert dr_ext_unc.drift_detected is True
    assert any("symbolic link" in err.lower() for err in dr_ext_unc.eval_config_errors)
    assert not (ext_eidos / ".cache").exists()

    repo_parent_sym = tmp_path / "zero_cfg_parent_sym"
    repo_parent_sym.mkdir()
    _init_git_repo(repo_parent_sym)
    _write_minimal_eidos(repo_parent_sym / "real_sub" / "eidos")
    (repo_parent_sym / "sub_sym").symlink_to("real_sub")
    _git(repo_parent_sym, "add", "-A")
    _git(repo_parent_sym, "commit", "-qm", "parent symlink zero-config")
    dr_parent_sym = detect_drift(repo_parent_sym, uncommitted=True, eidos_dir=Path("sub_sym/eidos"))
    assert dr_parent_sym.is_clean is False
    assert dr_parent_sym.drift_detected is True
    assert any("symbolic link" in err.lower() for err in dr_parent_sym.eval_config_errors)

    # 4. Positive controls: legitimate zero-config repos under symlinked $TMPDIR, $HOME, and cwd MUST remain clean
    real_base = tmp_path / "real_host_base"
    sym_base = tmp_path / "sym_host_base"
    real_base.mkdir()
    sym_base.symlink_to(real_base)
    valid_repo = real_base / "valid_repo"
    valid_repo.mkdir()
    _init_git_repo(valid_repo)
    _write_minimal_eidos(valid_repo / "eidos")
    _git(valid_repo, "add", "-A")
    _git(valid_repo, "commit", "-qm", "valid zero-config repo")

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
