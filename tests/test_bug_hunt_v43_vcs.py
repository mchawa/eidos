"""Regression tests for v0.43 bug hunt Track 5: VCS Structural & Snapshot (Bugs 5, 15, 52-55)."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from eidos.core.index.ast_diff import PublicSymbolDiff
from eidos.core.spec.models import ValidationReport
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.config import validate_config_file
from eidos.core.workspace.project import _safe_resolve_or_none
from eidos.plugin.agents_md import project_agents_md_block, project_claude_import_block
from eidos.plugin.managed_block import remove_managed_block, render_managed_block
from eidos.vcs.drift import detect_drift
from eidos.vcs.snapshot import (
    _head_tree_has_symlink,
    _materialize_head_snapshot,
    _validate_onboarding_governance,
)
from eidos.vcs.structural import (
    _clean_symbol_name,
    _has_effective_structural_diff,
    _strip_overload_suffix,
    _structural_addition_for,
    _SymbolMapCache,
)


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        encoding="utf-8",
        errors="surrogateescape",
    )
    return res.stdout.strip()


def _init_git_repo(root: Path) -> None:
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test User")


def _write_minimal_eidos(root: Path) -> Path:
    eidos_dir = root / "eidos"
    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "domains" / "core" / "capabilities").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "system.md").write_text(
        "---\n"
        "type: product/system\n"
        "id: SYS-APP\n"
        "title: Sample App\n"
        "status: active\n"
        "version: 1.0.0\n"
        "archetypes: [service]\n"
        "---\n"
        "# Sample App\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "system-architecture.md").write_text(
        "---\n"
        "type: tech/architecture\n"
        "id: ARCH-APP\n"
        "title: Sample Architecture\n"
        "status: active\n"
        "c4_context:\n"
        "  actors: []\n"
        "  external_systems: []\n"
        "---\n"
        "# Architecture\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "core" / "domain.md").write_text(
        "---\n"
        "type: product/domain\n"
        "id: DOM-CORE\n"
        "title: Core Domain\n"
        "status: active\n"
        "classification: core\n"
        "---\n"
        "# Core Domain\n",
        encoding="utf-8",
    )
    return eidos_dir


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


# ---------------------------------------------------------------------------
# Bug 15: Template-qualified parents & C++ operator names in structural.py
# ---------------------------------------------------------------------------


def test_bug_15_strip_overload_suffix_and_clean_symbol_name_templates_and_cpp_operators() -> None:
    """Bug 15: _strip_overload_suffix and _clean_symbol_name preserve template qualifiers and C++ operators."""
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


def test_bug_15_structural_addition_preserves_template_parent_methods_and_cpp_operators() -> None:
    """Bug 15: Removing a template-parent method or C++ operator is not suppressed by sibling collisions."""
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


# ---------------------------------------------------------------------------
# Bug 5: Multi-hop escaping and ELOOP symlinks stay dangling symlinks
# ---------------------------------------------------------------------------


def test_bug_5_snapshot_post_verification_neutralizes_multihop_and_eloop_as_dangling_symlinks(
    tmp_path: Path,
) -> None:
    """Bug 5: Post-verification replaces escaping multi-hop chains and ELOOP cycles with dangling symlinks."""
    repo = tmp_path / "sym_snap_repo"
    repo.mkdir()
    _init_git_repo(repo)
    eidos_dir = _write_minimal_eidos(repo)

    (eidos_dir / "eidos.yaml").write_text(
        "version: 1\nportal:\n  build:\n    out_dir: site\n",
        encoding="utf-8",
    )
    (repo / "README.md").write_text("# Sample\n", encoding="utf-8")
    (repo / "docs").mkdir()
    (repo / "sub" / "deep").mkdir(parents=True)

    # Multi-hop escape: "site" sorts before "sub/deep/hop", so both pass single-hop validation initially
    os.symlink("sub/deep/hop/..", repo / "site")
    os.symlink("../..", repo / "sub" / "deep" / "hop")

    # ELOOP cycle inside eidos/
    os.symlink("loop_b.md", eidos_dir / "loop_a.md")
    os.symlink("loop_a.md", eidos_dir / "loop_b.md")

    # Valid in-repo symlink must remain working
    os.symlink("../README.md", repo / "docs" / "valid_link.txt")

    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "commit symlinks")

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

        # Multi-hop escaping symlink 'site' must be a dangling symlink (NOT a regular file)
        snap_site = snap_res / "site"
        assert snap_site.is_symlink() is True
        assert stat.S_ISLNK(os.lstat(snap_site).st_mode) is True
        assert os.readlink(snap_site) == "__eidos_outside_symlink__"
        assert snap_site.exists() is False
        assert snap_site.is_file() is False

        # Config validation must still catch portal.build.out_dir traversing the symlink!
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


def test_bug_5_snapshot_eloop_config_file_and_windows_symlink_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bug 5: ELOOP eidos.yaml is rejected as a broken symlink, and OSError on os.symlink falls back cleanly."""
    repo = tmp_path / "eloop_cfg_repo"
    repo.mkdir()
    _init_git_repo(repo)
    eidos_dir = _write_minimal_eidos(repo)

    # ELOOP cycle directly on eidos/eidos.yaml
    os.symlink("loop_cfg", eidos_dir / "eidos.yaml")
    os.symlink("eidos.yaml", eidos_dir / "loop_cfg")
    # Pathological symlink literally named __eidos_outside_symlink__ pointing outside
    os.symlink("/nonexistent_outside_path", repo / "__eidos_outside_symlink__")

    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "eloop config")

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
        git_root=repo,
        repo_root=repo,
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


# ---------------------------------------------------------------------------
# Bug 52: Clean Claude plugin uninstall passes onboarding governance & drift
# ---------------------------------------------------------------------------


def test_bug_52_clean_claude_plugin_uninstall_passes_onboarding_governance(tmp_path: Path) -> None:
    """Bug 52: Uninstalling Claude removes .claude/skills/eidos and must not falsely fail drift on CLAUDE.md."""
    # 1. Unit tests on _validate_onboarding_governance
    old_claude = render_managed_block("claude-import", "@AGENTS.md\n")

    # 1a. Clean uninstall retaining user prose in CLAUDE.md (.claude/skills/eidos absent -> claude_active=False)
    eval_clean = tmp_path / "clean_keep"
    eval_clean.mkdir()
    (eval_clean / "CLAUDE.md").write_text("# Team Notes\nCustom project notes.\n", encoding="utf-8")
    rep_keep = ValidationReport()
    drift_keep = _validate_onboarding_governance(
        onboarding_files=["CLAUDE.md"],
        repo_root=eval_clean,
        eval_root=eval_clean,
        effective_uncommitted=True,
        fetch_versions_fn=lambda _p: (old_claude, "# Team Notes\nCustom project notes.\n"),
        validation_report=rep_keep,
    )
    assert drift_keep is False
    assert rep_keep.schema_errors == {}

    # 1b. Clean uninstall deleting CLAUDE.md completely (.claude/skills/eidos absent)
    eval_del = tmp_path / "clean_del"
    eval_del.mkdir()
    rep_del = ValidationReport()
    drift_del = _validate_onboarding_governance(
        onboarding_files=["CLAUDE.md"],
        repo_root=eval_del,
        eval_root=eval_del,
        effective_uncommitted=True,
        fetch_versions_fn=lambda _p: (old_claude, None),
        validation_report=rep_del,
    )
    assert drift_del is False
    assert rep_del.schema_errors == {}

    # 1c. Regression guard: wiping CLAUDE.md while .claude/skills/eidos IS active MUST still fail drift
    eval_active = tmp_path / "still_active"
    (eval_active / ".claude" / "skills" / "eidos").mkdir(parents=True)
    (eval_active / "CLAUDE.md").write_text("# Wiped import\n", encoding="utf-8")
    rep_active = ValidationReport()
    drift_active = _validate_onboarding_governance(
        onboarding_files=["CLAUDE.md"],
        repo_root=eval_active,
        eval_root=eval_active,
        effective_uncommitted=True,
        fetch_versions_fn=lambda _p: (old_claude, "# Wiped import\n"),
        validation_report=rep_active,
    )
    assert drift_active is True
    assert "CLAUDE.md" in rep_active.schema_errors

    # 1d. Malformed markers in CLAUDE.md remain caught even after uninstall
    eval_bad = tmp_path / "malformed_after"
    eval_bad.mkdir()
    bad_text = "<!-- eidos:begin claude-import -->\nunclosed\n"
    (eval_bad / "CLAUDE.md").write_text(bad_text, encoding="utf-8")
    rep_bad = ValidationReport()
    drift_bad = _validate_onboarding_governance(
        onboarding_files=["CLAUDE.md"],
        repo_root=eval_bad,
        eval_root=eval_bad,
        effective_uncommitted=True,
        fetch_versions_fn=lambda _p: (old_claude, bad_text),
        validation_report=rep_bad,
    )
    assert drift_bad is True
    assert "CLAUDE.md" in rep_bad.schema_errors

    # 2. End-to-end setup -> commit -> remove claude skill & import block -> detect_drift (uncommitted & commit-range)
    import shutil

    repo = tmp_path / "claude_uninstall_e2e"
    repo.mkdir()
    _init_git_repo(repo)
    eidos_dir = _write_minimal_eidos(repo)
    (repo / "CLAUDE.md").write_text("# Custom Team Instructions\n", encoding="utf-8")
    (repo / ".agents" / "skills" / "eidos").mkdir(parents=True)
    (repo / ".agents" / "skills" / "eidos" / "SKILL.md").write_text(
        "---\nname: eidos\ndescription: Eidos.\n---\n# Eidos\n", encoding="utf-8"
    )
    (repo / ".claude" / "skills" / "eidos").mkdir(parents=True)
    (repo / ".claude" / "skills" / "eidos" / "SKILL.md").write_text(
        "---\nname: eidos\ndescription: Eidos.\n---\n# Eidos\n", encoding="utf-8"
    )
    project_agents_md_block(repo, force=True)
    project_claude_import_block(repo, force=True)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "install cursor and claude skills")

    shutil.rmtree(repo / ".claude")
    remove_managed_block(repo / "CLAUDE.md", "claude-import", root=repo)
    assert not (repo / ".claude" / "skills" / "eidos").exists()

    dr_uncommitted = detect_drift(repo, uncommitted=True, eidos_dir=eidos_dir)
    assert dr_uncommitted.drift_detected is False
    assert dr_uncommitted.is_clean is True
    assert "CLAUDE.md" not in dr_uncommitted.validation_report.schema_errors

    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "uninstall claude plugin")
    dr_range = detect_drift(repo, base_ref="HEAD~1", head_ref="HEAD", uncommitted=False, eidos_dir=eidos_dir)
    assert dr_range.drift_detected is False
    assert dr_range.is_clean is True
    assert "CLAUDE.md" not in dr_range.validation_report.schema_errors


# ---------------------------------------------------------------------------
# Bug 53: Opt-out marker ignores fenced code blocks and allows whitespace
# ---------------------------------------------------------------------------


def test_bug_53_onboarding_opt_out_ignores_fenced_code_and_accepts_whitespace_padding(tmp_path: Path) -> None:
    """Bug 53: Fenced-code/inline opt-out strings do not bypass governance; whitespace-padded markers are honored."""
    repo = tmp_path / "optout_repo"
    (repo / ".agents" / "skills" / "eidos").mkdir(parents=True)
    (repo / ".agents" / "skills" / "eidos" / "SKILL.md").write_text(
        "---\nname: eidos\ndescription: Core Eidos workflow.\n---\n# Eidos\n",
        encoding="utf-8",
    )
    (repo / ".claude" / "skills" / "eidos").mkdir(parents=True)

    old_agents = render_managed_block("agents-md", "# Eidos Onboarding\n")
    old_claude = render_managed_block("claude-import", "@AGENTS.md\n")

    # 1. Fenced and CommonMark indented code block bypasses MUST FAIL for AGENTS.md (backticks, tildes, 4-space/tab indent, inline prose)
    bypass_agents_cases = [
        "# Custom\n```html\n<!-- eidos:agents-md off -->\n```\n",
        "# Custom\n~~~markdown\n<!-- eidos:agents-md off -->\n~~~\n",
        "# Custom\nNever put <!-- eidos:agents-md off --> inline.\n",
        "\t<!--\teidos:agents-md\toff\t-->\r\n# Custom\r\n",
        "    <!-- eidos:agents-md off -->\n# Custom\n",
    ]
    for content in bypass_agents_cases:
        (repo / "AGENTS.md").write_text(content, encoding="utf-8")
        rep = ValidationReport()
        drifted = _validate_onboarding_governance(
            onboarding_files=["AGENTS.md"],
            repo_root=repo,
            eval_root=repo,
            effective_uncommitted=True,
            fetch_versions_fn=lambda _p, c=content: (old_agents, c),
            validation_report=rep,
        )
        assert drifted is True, f"fenced/indented/inline bypass must not opt out AGENTS.md: {content!r}"
        assert "AGENTS.md" in rep.schema_errors

    # 2. Fenced and CommonMark indented code block bypasses MUST FAIL for CLAUDE.md
    bypass_claude_cases = [
        "# Custom\n```html\n<!-- eidos:claude-import off -->\n```\n",
        "# Custom\n~~~\n<!-- eidos:agents-md off -->\n~~~\n",
        "# Custom\nExample: <!-- eidos:claude-import off -->\n",
        "\t<!--  eidos:agents-md   off  -->\t\r\n# Custom\r\n",
    ]
    for content in bypass_claude_cases:
        (repo / "CLAUDE.md").write_text(content, encoding="utf-8")
        rep = ValidationReport()
        drifted = _validate_onboarding_governance(
            onboarding_files=["CLAUDE.md"],
            repo_root=repo,
            eval_root=repo,
            effective_uncommitted=True,
            fetch_versions_fn=lambda _p, c=content: (old_claude, c),
            validation_report=rep,
        )
        assert drifted is True, f"fenced/indented/inline bypass must not opt out CLAUDE.md: {content!r}"
        assert "CLAUDE.md" in rep.schema_errors

    # 3. Valid CommonMark (0-3 leading spaces) whitespace-padded, CRLF, and UTF-8 BOM opt-out markers MUST PASS for AGENTS.md
    valid_agents_cases = [
        "  <!--   eidos:agents-md   off   -->  \n# Custom\n",
        "   <!--\teidos:agents-md\toff\t-->\r\n# Custom\r\n",
        "\ufeff<!-- eidos:agents-md off -->\n# Custom with BOM\n",
    ]
    for content in valid_agents_cases:
        (repo / "AGENTS.md").write_text(content, encoding="utf-8")
        rep = ValidationReport()
        drifted = _validate_onboarding_governance(
            onboarding_files=["AGENTS.md"],
            repo_root=repo,
            eval_root=repo,
            effective_uncommitted=True,
            fetch_versions_fn=lambda _p, c=content: (old_agents, c),
            validation_report=rep,
        )
        assert drifted is False, f"valid opt-out marker rejected for AGENTS.md: {content!r}"
        assert rep.schema_errors == {}

    # 4. Valid CommonMark (0-3 leading spaces) whitespace-padded opt-out markers MUST PASS for CLAUDE.md
    valid_claude_cases = [
        "  <!--   eidos:claude-import   off   -->  \n# Custom\n",
        " <!--  eidos:agents-md   off  -->\t\r\n# Custom\r\n",
    ]
    for content in valid_claude_cases:
        (repo / "CLAUDE.md").write_text(content, encoding="utf-8")
        rep = ValidationReport()
        drifted = _validate_onboarding_governance(
            onboarding_files=["CLAUDE.md"],
            repo_root=repo,
            eval_root=repo,
            effective_uncommitted=True,
            fetch_versions_fn=lambda _p, c=content: (old_claude, c),
            validation_report=rep,
        )
        assert drifted is False, f"valid opt-out marker rejected for CLAUDE.md: {content!r}"
        assert rep.schema_errors == {}


# ---------------------------------------------------------------------------
# Bug 54: SKILL.md frontmatter rejects YAML null / empty / non-string fields
# ---------------------------------------------------------------------------


def test_bug_54_skill_md_frontmatter_rejects_yaml_null_and_non_string_fields(tmp_path: Path) -> None:
    """Bug 54: SKILL.md validation rejects YAML null, empty, whitespace-only, and non-string name/description."""
    repo = tmp_path / "skill_fm_repo"
    skill_path = repo / ".agents" / "skills" / "eidos" / "SKILL.md"
    skill_path.parent.mkdir(parents=True)
    valid_skill = "---\nname: eidos\ndescription: Core Eidos workflow.\n---\n# Eidos\n"
    skill_path.write_text(valid_skill, encoding="utf-8")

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
        skill_path.write_text(bad_skill, encoding="utf-8")
        rep = ValidationReport()
        drifted = _validate_onboarding_governance(
            onboarding_files=[".agents/skills/eidos/SKILL.md"],
            repo_root=repo,
            eval_root=repo,
            effective_uncommitted=True,
            fetch_versions_fn=lambda _p, c=bad_skill: (valid_skill, c),
            validation_report=rep,
        )
        assert drifted is True, f"invalid SKILL.md frontmatter was accepted: {bad_skill!r}"
        assert ".agents/skills/eidos/SKILL.md" in rep.schema_errors

    # Valid string frontmatter continues to pass
    skill_path.write_text(valid_skill, encoding="utf-8")
    rep_ok = ValidationReport()
    drifted_ok = _validate_onboarding_governance(
        onboarding_files=[".agents/skills/eidos/SKILL.md"],
        repo_root=repo,
        eval_root=repo,
        effective_uncommitted=True,
        fetch_versions_fn=lambda _p: (valid_skill, valid_skill),
        validation_report=rep_ok,
    )
    assert drifted_ok is False
    assert rep_ok.schema_errors == {}


# ---------------------------------------------------------------------------
# Bug 55: Non-UTF-8 / non-locale tracked Git paths in snapshot helpers
# ---------------------------------------------------------------------------


def test_bug_55_snapshot_and_head_tree_symlink_handle_non_utf8_and_non_locale_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bug 55: _materialize_head_snapshot and _head_tree_has_symlink decode raw ls-tree bytes via surrogateescape."""
    # 1. Real Git repo with UTF-8 non-ASCII paths & symlink (all OSes) plus raw non-UTF-8 paths on Linux
    repo = tmp_path / "non_utf8_repo"
    repo.mkdir()
    _init_git_repo(repo)
    eidos_dir = _write_minimal_eidos(repo)

    (repo / "docs").mkdir()
    (repo / "portal").mkdir()
    (repo / "docs" / "日本語.txt").write_text("hello\n", encoding="utf-8")
    os.symlink("../../outside_dir", repo / "portal" / "日本語")

    raw_non_utf8_created = False
    try:
        raw_file = os.fsencode(repo / "docs") + b"/latin1_\xe9_note.txt"
        with open(raw_file, "wb") as fh:
            fh.write(b"latin1 path\n")
        raw_sym = os.fsencode(repo / "docs") + b"/bad_\xff_link"
        os.symlink(b"/outside_target", raw_sym)
        raw_non_utf8_created = True
    except OSError:
        raw_non_utf8_created = False

    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "track non-ascii and non-utf8 paths")

    assert _head_tree_has_symlink(repo, "HEAD", "", "portal/日本語") is True
    assert _head_tree_has_symlink(repo, "HEAD", "", "docs/日本語.txt") is False
    if raw_non_utf8_created:
        real_raw_sym_rel = b"docs/bad_\xff_link".decode("utf-8", errors="surrogateescape")
        real_raw_file_rel = b"docs/latin1_\xe9_note.txt".decode("utf-8", errors="surrogateescape")
        assert _head_tree_has_symlink(repo, "HEAD", "", real_raw_sym_rel) is True
        assert _head_tree_has_symlink(repo, "HEAD", "", real_raw_file_rel) is False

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
    assert _head_tree_has_symlink(repo, "HEAD", "", "portal/日本語") is True
    snap_spy = _materialize_head_snapshot(
        git_root=repo,
        repo_root=repo,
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
    assert _head_tree_has_symlink(repo, "HEAD", "", surrogate_target) is True
    assert _head_tree_has_symlink(repo, "HEAD", "", "sub/other") is False
