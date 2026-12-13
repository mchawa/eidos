"""Regression tests for Track 3A VCS drift containment, subproject diff, barrel consumers, and AST diff hardening."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from eidos.core.index.ast_diff import (
    boundary_symbol_map,
    classify_design_changes,
    diff_public_symbols,
    has_structural_changes,
)
from eidos.core.index.graph.graph_index import get_architectural_index
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.spec.models import ValidationReport
from eidos.core.workspace.project import resolve_workspace_context
from eidos.vcs.consumers import _barrel_reexport_tokens, find_untouched_consumers
from eidos.vcs.diff import (
    GitResolutionError,
    _get_files_versions_batch,
    _parse_porcelain_v1_z,
    get_git_diff_files,
)
from eidos.vcs.drift import detect_drift
from eidos.vcs.snapshot import (
    _find_delta_apply_commit,
    _materialize_head_snapshot,
    _materialize_snapshot_symlink,
    _validate_onboarding_governance,
)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "ci@example.com")
    _git(repo, "config", "user.name", "CI Bot")


def _seed_minimal_eidos(repo: Path) -> Path:
    init_repository(repo, force=True)
    eidos_dir = repo / "eidos"
    comp = eidos_dir / "architecture" / "components" / "billing.adoc"
    comp.parent.mkdir(parents=True, exist_ok=True)
    comp.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-BILLING\n"
        "title: Billing\n"
        "container: CNT-SAMPLE-CORE\n"
        "status: active\n"
        "source_path:\n"
        "  - src/billing/**\n"
        "---\n"
        "= Component: Billing\n\n"
        "Handles billing operations.\n",
        encoding="utf-8",
    )
    cnt = eidos_dir / "architecture" / "containers" / "core.adoc"
    cnt.parent.mkdir(parents=True, exist_ok=True)
    cnt.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-SAMPLE-CORE\n"
        "title: Core\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python\n"
        "source_path: src/\n"
        "---\n"
        "= Container: Core\n\n"
        "Core container.\n",
        encoding="utf-8",
    )
    return eidos_dir


def test_v1_commit_range_outside_eidos_dir_fails_closed(tmp_path: Path) -> None:
    """V1: Commit-range detect_drift refuses outside-repo eidos_dir instead of rebinding to HEAD:eidos."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    eidos_dir = _seed_minimal_eidos(repo)
    (eidos_dir / "eidos.yaml").write_text("drift:\n  warn_only: true\n", encoding="utf-8")
    (repo / "src" / "billing").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "billing" / "svc.py").write_text("def pay(x: int) -> int:\n    return x\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")

    (repo / "src" / "billing" / "svc.py").write_text("def pay(x: int) -> int:\n    return x + 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "second")

    outside_eidos = tmp_path / "outside_eidos"
    outside_eidos.mkdir()
    (outside_eidos / "eidos.yaml").write_text("drift:\n  warn_only: true\n", encoding="utf-8")

    # Without pre-built WorkspaceContext
    res_direct = detect_drift(repo, base_ref="HEAD~1", head_ref="HEAD", eidos_dir=outside_eidos)
    assert res_direct.drift_detected is True
    assert res_direct.is_clean is False
    assert res_direct.eval_config is not None
    assert res_direct.eval_config.drift.warn_only is False
    assert any("outside repository root" in err.lower() for err in res_direct.eval_config_errors)

    # With pre-built WorkspaceContext
    ws = resolve_workspace_context(repo_root=repo, eidos_dir=outside_eidos)
    res_ws = detect_drift(repo, base_ref="HEAD~1", head_ref="HEAD", eidos_dir=outside_eidos, workspace=ws)
    assert res_ws.drift_detected is True
    assert res_ws.is_clean is False
    assert res_ws.eval_config is not None
    assert res_ws.eval_config.drift.warn_only is False


def test_v2_monorepo_subproject_diff_ignores_diff_relative_true(tmp_path: Path) -> None:
    """V2: get_git_diff_files preserves subproject changed files even when git diff.relative=true."""
    mono = tmp_path / "mono"
    _init_git_repo(mono)
    _git(mono, "config", "diff.relative", "true")

    sub = mono / "services" / "api"
    (sub / "src").mkdir(parents=True, exist_ok=True)
    _seed_minimal_eidos(sub)
    (sub / "src" / "app.py").write_text("def handle() -> int:\n    return 1\n", encoding="utf-8")
    _git(mono, "add", ".")
    _git(mono, "commit", "-m", "base")

    # Commit-range edit inside subproject
    (sub / "src" / "app.py").write_text("def handle(x: int) -> int:\n    return x\n", encoding="utf-8")
    _git(mono, "add", ".")
    _git(mono, "commit", "-m", "feat")

    range_files = get_git_diff_files(sub, base_ref="HEAD~1", head_ref="HEAD")
    assert "src/app.py" in range_files

    # Uncommitted edit inside subproject
    (sub / "src" / "app.py").write_text("def handle(x: int) -> int:\n    return x + 2\n", encoding="utf-8")
    uncommitted_files = get_git_diff_files(sub, uncommitted=True)
    assert "src/app.py" in uncommitted_files


def test_v3_uncommitted_diff_and_onboarding_block_outside_symlinks(tmp_path: Path) -> None:
    """V3: Uncommitted version reader and onboarding governance refuse to follow symlinks outside repo."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    _seed_minimal_eidos(repo)
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP_SECRET_LEAK\n<!-- eidos:agents-md off -->\n", encoding="utf-8")

    (repo / "src").mkdir(exist_ok=True)
    (repo / "src" / "real.py").write_text("def ok() -> int:\n    return 1\n", encoding="utf-8")
    link_target = repo / "src" / "link.py"
    os.symlink(str(secret), link_target)

    # Also test symlinked parent directory escaping repo
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    (outside_dir / "leak.py").write_text("OUTSIDE_DIR_SECRET\n", encoding="utf-8")
    os.symlink(str(outside_dir), repo / "src" / "extdir")

    _git(repo, "add", "src/real.py", "src/link.py")
    _git(repo, "commit", "-m", "init")

    versions = _get_files_versions_batch(
        repo,
        ["src/link.py", "src/extdir/leak.py", "../secret.txt", "src/real.py"],
        uncommitted=True,
    )
    # Committed symlink: old and new both equal the raw link target string, never secret file content
    old_link, new_link = versions["src/link.py"]
    assert old_link == str(secret)
    assert new_link == str(secret)
    assert "TOP_SECRET_LEAK" not in (new_link or "")
    # Symlink parent and ../ traversal are blocked
    assert versions["src/extdir/leak.py"][1] is None
    assert versions["../secret.txt"][1] is None
    assert "def ok()" in (versions["src/real.py"][1] or "")

    # Onboarding governance refuses symlinked AGENTS.md pointing to an external opt-out file
    skill_md = repo / ".agents" / "skills" / "eidos" / "SKILL.md"
    skill_md.parent.mkdir(parents=True, exist_ok=True)
    skill_md.write_text("---\nname: eidos\ndescription: Core Eidos workflow\n---\n# Eidos\n", encoding="utf-8")
    agents_md = repo / "AGENTS.md"
    agents_md.write_text(
        "<!-- eidos:begin agents-md -->\nEidos rules\n<!-- eidos:end agents-md -->\n", encoding="utf-8"
    )
    _git(repo, "add", "AGENTS.md", ".agents/skills/eidos/SKILL.md")
    _git(repo, "commit", "-m", "add onboarding")

    agents_md.unlink(missing_ok=True)
    os.symlink(str(secret), agents_md)
    report = ValidationReport()
    ob_drift = _validate_onboarding_governance(
        eval_root=repo,
        repo_root=repo,
        onboarding_files=["AGENTS.md"],
        effective_uncommitted=True,
        fetch_versions_fn=lambda p: _get_files_versions_batch(repo, [p], uncommitted=True)[p],
        validation_report=report,
    )
    assert ob_drift is True
    assert "AGENTS.md" in report.schema_errors

    # Dangling symlink whose target string itself spoofs an opt-out marker must also fail closed
    agents_md.unlink(missing_ok=True)
    os.symlink("<!-- eidos:agents-md off -->", agents_md)
    report_spoof = ValidationReport()
    ob_drift_spoof = _validate_onboarding_governance(
        eval_root=repo,
        repo_root=repo,
        onboarding_files=["AGENTS.md"],
        effective_uncommitted=True,
        fetch_versions_fn=lambda p: _get_files_versions_batch(repo, [p], uncommitted=True)[p],
        validation_report=report_spoof,
    )
    assert ob_drift_spoof is True
    assert "AGENTS.md" in report_spoof.schema_errors


def test_v4_two_hop_named_barrel_propagates_class_method_changes(tmp_path: Path) -> None:
    """V4: Named re-export barrels propagate class/struct method changes to 2-hop untouched consumers."""
    assert {"charge", "billingclient"} <= _barrel_reexport_tokens("BillingClient.charge", "charge")
    assert {"run", "billing", "worker"} <= _barrel_reexport_tokens("billing::Worker.run", "run")
    assert {"exec", "crate", "engine"} <= _barrel_reexport_tokens("crate::Engine::exec", "exec")

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    eidos_dir = _seed_minimal_eidos(repo)

    pkg = repo / "src" / "billing"
    pkg.mkdir(parents=True, exist_ok=True)
    old_client = "class BillingClient:\n    def charge(self, amount: int) -> int:\n        return amount\n"
    new_client = (
        "class BillingClient:\n    def charge(self, amount: int, currency: str) -> int:\n        return amount\n"
    )
    (pkg / "client.py").write_text(old_client, encoding="utf-8")
    (pkg / "__init__.py").write_text("from .client import BillingClient\n", encoding="utf-8")
    (repo / "src" / "checkout.py").write_text(
        "from billing import BillingClient\n\ndef run_checkout() -> int:\n    return BillingClient().charge(10)\n",
        encoding="utf-8",
    )
    (repo / "src" / "unused_method.py").write_text(
        "from billing import BillingClient\n\ndef ping() -> BillingClient:\n    return BillingClient()\n",
        encoding="utf-8",
    )

    idx = get_architectural_index(repo_root=repo, eidos_dir=eidos_dir)
    idx.sync(force=True)

    # Simulate breaking signature edit on BillingClient.charge
    (pkg / "client.py").write_text(new_client, encoding="utf-8")
    sym_diff = diff_public_symbols(old_client, new_client, "src/billing/client.py")

    class _SimpleSmap:
        def supports(self, _cf: str) -> bool:
            return True

        def get(self, _cf: str, _which: int) -> dict:
            return {}

        def get_boundary(self, _cf: str, _which: int) -> dict:
            return {}

    consumers = find_untouched_consumers(
        idx=idx,
        code_files=["src/billing/client.py"],
        versions={"src/billing/client.py": (old_client, new_client)},
        smap=_SimpleSmap(),
        symbol_diffs={"src/billing/client.py": sym_diff},
        all_changed_files=["src/billing/client.py"],
    )
    by_file = {c["file"]: c for c in consumers}
    assert "src/checkout.py" in by_file
    assert "BillingClient.charge" in by_file["src/checkout.py"]["symbols"]
    assert by_file["src/checkout.py"].get("via") == "src/billing/__init__.py"
    assert "src/unused_method.py" not in by_file


def test_v5_indented_sass_and_data_uri_css_custom_properties() -> None:
    """V5: Indented .sass variables and data-URI CSS custom properties classify as token design changes."""
    old_css = ':root {\n  --icon-bg: url("data:image/svg+xml;base64,AAA");\n}\n'
    new_css = ':root {\n  --icon-bg: url("data:image/svg+xml;base64,BBB");\n}\n'
    cat_css, reasons_css = classify_design_changes(old_css, new_css, "src/theme.css")
    assert cat_css == "token"
    assert any("--icon-bg" in r for r in reasons_css)

    # Unquoted url(...) with data URI semicolon
    old_unq = ":root { --bg: url(data:image/svg+xml;utf8,AAA); }\n"
    new_unq = ":root { --bg: url(data:image/svg+xml;utf8,BBB); }\n"
    cat_unq, _ = classify_design_changes(old_unq, new_unq, "src/theme.css")
    assert cat_unq == "token"

    # Indented .sass tokens without semicolons
    old_sass = '$primary: #111111\n$icon: url("data:image/svg+xml;base64,AAA")\n:root\n  --accent: #222222\n'
    new_sass = '$primary: #ff0000\n$icon: url("data:image/svg+xml;base64,AAA")\n:root\n  --accent: #222222\n'
    cat_sass, reasons_sass = classify_design_changes(old_sass, new_sass, "src/tokens.sass")
    assert cat_sass == "token"
    assert any("$primary" in r for r in reasons_sass)

    new_sass_prop = '$primary: #111111\n$icon: url("data:image/svg+xml;base64,AAA")\n:root\n  --accent: #333333\n'
    cat_sass_prop, _ = classify_design_changes(old_sass, new_sass_prop, "src/tokens.sass")
    assert cat_sass_prop == "token"

    # SCSS variable with data URI semicolon and escaped quotes, plus missing-semicolon non-sass var
    old_scss = '$icon: url("data:image/svg+xml;base64,AAA\\"1");\n$unterminated: #111\n'
    new_scss = '$icon: url("data:image/svg+xml;base64,BBB\\"1");\n$unterminated: #222\n'
    cat_scss, _ = classify_design_changes(old_scss, new_scss, "src/tokens.scss")
    assert cat_scss == "token"

    # CSS custom property with escaped quote inside value and without trailing semicolon before '}'
    old_esc = ':root { --label: "a\\"b;c" }\n'
    new_esc = ':root { --label: "a\\"b;d" }\n'
    cat_esc, _ = classify_design_changes(old_esc, new_esc, "src/tokens.css")
    assert cat_esc == "token"

    # Non-sass var inside block without semicolon before '}' is ignored (require_semicolon=True)
    assert classify_design_changes("$x: 1 }", "$x: 2 }", "src/tokens.scss")[0] == "body_only"

    # SCSS #{...} and Less @{...} interpolations in variables and custom properties remain token changes
    assert (
        classify_design_changes("$name: a;\n$cls: btn-#{$name}-1;\n", "$name: a;\n$cls: btn-#{$name}-2;\n", "t.scss")[0]
        == "token"
    )
    assert (
        classify_design_changes("@base: a;\n@cls: @{base}-1;\n", "@base: a;\n@cls: @{base}-2;\n", "t.less")[0]
        == "token"
    )
    assert (
        classify_design_changes(":root { --cls: btn-#{$name}-1; }\n", ":root { --cls: btn-#{$name}-2; }\n", "t.scss")[0]
        == "token"
    )
    assert classify_design_changes("$cls: btn-#{$name}-1\n", "$cls: btn-#{$name}-2\n", "t.sass")[0] == "token"


def test_v6_wildcard_barrel_reexport_changes_detected() -> None:
    """V6: TS/JS, Python, and Rust scoped-list wildcard barrel re-export changes are structural."""
    # TS/JS export * from ...
    ts_old = 'export * from "./alpha";\n'
    ts_new = 'export * from "./beta";\n'
    ts_struct, ts_reasons = has_structural_changes(ts_old, ts_new, "src/index.ts")
    assert ts_struct is True
    assert ts_reasons
    assert has_structural_changes(ts_old, 'export * from "./alpha"; // comment\n', "src/index.ts")[0] is False

    # Python from .a import *
    py_old = "from .alpha import *\n"
    py_new = "from .beta import *\n"
    py_struct, py_reasons = has_structural_changes(py_old, py_new, "src/pkg/__init__.py")
    assert py_struct is True
    assert py_reasons
    assert has_structural_changes(py_old, "from .alpha import *  # note\n", "src/pkg/__init__.py")[0] is False

    # Rust pub use crate::x::{*}; and nested scoped_use_list
    rs_old = "pub use crate::x::{*};\npub use crate::a::{b::{*}};\n"
    rs_new = "pub use crate::y::{*};\npub use crate::a::{b::{*}};\n"
    rs_map_old = boundary_symbol_map(rs_old, "src/lib.rs")
    rs_map_new = boundary_symbol_map(rs_new, "src/lib.rs")
    assert ("export", "", "crate::x::*") in rs_map_old
    assert ("export", "", "crate::a::b::*") in rs_map_old
    assert ("export", "", "crate::y::*") in rs_map_new
    rs_struct, _ = has_structural_changes(rs_old, rs_new, "src/lib.rs")
    assert rs_struct is True


def test_v7_snapshot_symlink_oserror_fallback_and_fail_loudly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """V7: _materialize_snapshot_symlink falls back on OSError and _materialize_head_snapshot fails loudly."""
    snap_dir = tmp_path / "snap"
    snap_dir.mkdir(parents=True, exist_ok=True)

    def _deny_symlink(*_args, **_kwargs):
        raise OSError("privilege not held")

    monkeypatch.setattr(os, "symlink", _deny_symlink)
    res = _materialize_snapshot_symlink(tmp_path, "deadbeef", "dir/link.txt", snap_dir)
    assert res is None
    assert (snap_dir / "dir" / "link.txt").read_text(encoding="utf-8").strip() == "__eidos_outside_symlink__"

    # fail_loudly=True raises GitResolutionError instead of silently falling back to working tree
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    _seed_minimal_eidos(repo)
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")
    with pytest.raises(GitResolutionError):
        _materialize_head_snapshot(repo, repo, repo / "eidos", "eidos", "NONEXISTENT_REF", fail_loudly=True)

    # Also verify detect_drift propagates GitResolutionError when head snapshot materialization fails
    def _fail_checkout(cmd, *args, **kwargs):
        if isinstance(cmd, list) and "checkout-index" in cmd:
            return SimpleNamespace(returncode=1, stdout=b"", stderr=b"checkout failed")
        return orig_run(cmd, *args, **kwargs)

    orig_run = subprocess.run
    monkeypatch.setattr("eidos.vcs.snapshot.subprocess.run", _fail_checkout)
    with pytest.raises(GitResolutionError):
        detect_drift(repo, base_ref="HEAD", head_ref="HEAD", eidos_dir=repo / "eidos")


def test_v8_mode_only_chmod_and_copy_source_do_not_fail_strict_drift(tmp_path: Path) -> None:
    """V8: Untouched copy sources and mode-only (chmod +x) edits do not fail --strict drift."""
    # _parse_porcelain_v1_z keeps rename source but drops untouched copy source
    porcelain_copy = "C  src/copied.py\0src/original.py\0R  src/new_name.py\0src/old_name.py\0"
    parsed = _parse_porcelain_v1_z(porcelain_copy)
    assert "src/copied.py" in parsed
    assert "src/original.py" not in parsed
    assert "src/new_name.py" in parsed
    assert "src/old_name.py" in parsed

    # Real git chmod +x mode-only change passes detect_drift(..., strict=True)
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    eidos_dir = _seed_minimal_eidos(repo)
    svc = repo / "src" / "billing" / "script.py"
    svc.parent.mkdir(parents=True, exist_ok=True)
    svc.write_text("def run() -> int:\n    return 0\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")

    svc.chmod(svc.stat().st_mode | stat.S_IXUSR)
    res_strict = detect_drift(repo, uncommitted=True, strict=True, eidos_dir=eidos_dir)
    assert res_strict.body_only_code_files == []
    assert res_strict.structural_code_files == []
    assert res_strict.drift_detected is False
    assert res_strict.is_clean is True


def test_v9_find_delta_apply_commit_uses_utf8_replace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """V9: _find_delta_apply_commit passes encoding='utf-8', errors='replace' and tolerates UnicodeError."""
    seen_kwargs: list[dict] = []

    def _fake_run(cmd, **kwargs):
        if "show" in cmd:
            return SimpleNamespace(returncode=0, stdout=b"---\ntype: delta/mutation\nstatus: applied\n---\n")
        seen_kwargs.append(kwargs)
        raise UnicodeDecodeError("ascii", b"\xff", 0, 1, "invalid byte")

    monkeypatch.setattr("eidos.vcs.snapshot.subprocess.run", _fake_run)
    res = _find_delta_apply_commit(
        git_root=tmp_path,
        base_ref="HEAD~1",
        head_sha="abc123",
        git_rel_path="eidos/deltas/dlt-utf8.adoc",
        commit_order={"abc123": 0},
    )
    assert res is None
    assert seen_kwargs
    assert all(kw.get("encoding") == "utf-8" and kw.get("errors") == "replace" for kw in seen_kwargs)


def test_inv_vcs_drift_containment_and_ast_parity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify INV-VCS-DRIFT-CONTAINMENT-AND-AST-PARITY end-to-end across Track 3A invariants."""
    test_v1_commit_range_outside_eidos_dir_fails_closed(tmp_path / "t1")
    test_v2_monorepo_subproject_diff_ignores_diff_relative_true(tmp_path / "t2")
    test_v3_uncommitted_diff_and_onboarding_block_outside_symlinks(tmp_path / "t3")
    test_v4_two_hop_named_barrel_propagates_class_method_changes(tmp_path / "t4")
    test_v5_indented_sass_and_data_uri_css_custom_properties()
    test_v6_wildcard_barrel_reexport_changes_detected()
    test_v8_mode_only_chmod_and_copy_source_do_not_fail_strict_drift(tmp_path / "t8")
    with monkeypatch.context() as mp:
        test_v9_find_delta_apply_commit_uses_utf8_replace(tmp_path / "t9", mp)
    with monkeypatch.context() as mp:
        test_v7_snapshot_symlink_oserror_fallback_and_fail_loudly(tmp_path / "t7", mp)
