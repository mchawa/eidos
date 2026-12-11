"""Regression tests for v0.41 functional bug hunt Section 2: VCS, Drift Engine & Invariant Coverage."""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path

import orjson
import pytest

from eidos.core.index.ast.indexer import get_ast_indexer
from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.index.graph.storage import save_test_binding_cache
from eidos.core.spec.models import ValidationReport
from eidos.core.workspace.config import DEFAULT_CONFIG
from eidos.vcs.diff import (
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
from eidos.vcs.snapshot import _load_head_commit_config, _validate_onboarding_governance
from eidos.vcs.structural import (
    _collect_design_subgraph,
    _resolve_bound_design_ids,
    _SpecDiffInspector,
    _structural_addition_for,
    _SymbolMapCache,
)


def _inv(suffix: str) -> str:
    """Build synthetic invariant IDs without triggering orphan invariant scans."""
    return f"{'INV'}-{suffix}"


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


def _write_minimal_eidos(root: Path) -> Path:
    eidos_dir = root / "eidos"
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


# ---------------------------------------------------------------------------
# Bug 2.1: _load_or_update_test_binding_cache must never trust unfiltered
# TS/JS file_tokens_json from idx.sync() or stale cache rows.
# ---------------------------------------------------------------------------


def test_bug_2_1_ts_js_cache_never_trusts_unfiltered_skip_or_describe_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bug 2.1: test.skip and bare describe(...) headers in TS/JS must never satisfy invariant coverage via cache hits."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)
    eidos_dir = _write_minimal_eidos(repo)

    inv_skip = _inv("SKIPPED-001")
    inv_suite = _inv("SUITE-ONLY")
    inv_active = _inv("ACTIVE-001")
    inv_dis_only = _inv("DISABLED-FILE-001")

    (repo / "src" / "auth").mkdir(parents=True)
    (repo / "src" / "auth" / "auth.ts").write_text(
        "export function authenticate(token: string): boolean { return Boolean(token); }\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "cnt-auth.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-AUTH\n"
        "title: Auth Container\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: TypeScript\n"
        "domain: DOM-CORE\n"
        "source_path: src/auth\n"
        "---\n"
        "= Auth Container\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "core" / "capabilities" / "cap-auth.adoc").write_text(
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
        "= Auth Capability\n",
        encoding="utf-8",
    )

    tests_dir = repo / "tests"
    tests_dir.mkdir(parents=True)
    auth_test_path = tests_dir / "auth.test.ts"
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
    auth_test_path.write_text(auth_test_text, encoding="utf-8")

    disabled_only_path = tests_dir / "disabled_only.test.ts"
    disabled_only_text = (
        f'describe("{inv_dis_only} bare suite", () => {{\n'
        f'  test.skip("skipped", () => {{\n    // {inv_dis_only}\n  }});\n'
        "});\n"
    )
    disabled_only_path.write_text(disabled_only_text, encoding="utf-8")

    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "baseline")

    # Seed SQLite test_binding_cache via idx.sync() first (exact end-to-end detect_drift ordering)
    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
    finally:
        idx.close()

    # End-to-end detect_drift must reject inv_skip, inv_suite, and inv_dis_only while covering inv_active
    dr = detect_drift(repo, uncommitted=True, eidos_dir=eidos_dir)
    uncovered_ids = {inv.invariant_id for inv in dr.uncovered_invariants}
    covered_ids = {inv.invariant_id for inv in dr.invariants if inv.has_test_coverage}
    assert {inv_skip, inv_suite, inv_dis_only} <= uncovered_ids
    assert inv_active in covered_ids
    assert dr.is_clean is False

    # Also verify explicit poisoned/unfiltered cache rows (both exact mtime_ns hit and sha256-only hit)
    db_path = eidos_dir / ".cache" / "index.db"
    raw_bytes = auth_test_path.read_bytes()
    sha = hashlib.sha256(raw_bytes).hexdigest()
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

    import eidos.vcs.invariants as inv_mod

    def _forbid_ast_reparse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("Cache hit should filter TS/JS tokens without calling extract_test_file_cache_payload")

    with monkeypatch.context() as m:
        m.setattr(inv_mod, "extract_test_file_cache_payload", _forbid_ast_reparse)
        # 1) Exact mtime_ns hit sanitizes poisoned tokens and self-heals the DB row
        cached_mtime = _load_or_update_test_binding_cache(repo, eidos_dir=eidos_dir)
        assert cached_mtime["tests/auth.test.ts"].file_tokens == {inv_active}
        assert list(cached_mtime["tests/auth.test.ts"].functions.keys()) == ["active auth test"]

        # 2) SHA-256 hit (stale mtime_ns, identical sha256) also sanitizes poisoned tokens
        save_test_binding_cache(
            db_path,
            [("tests/auth.test.ts", st_mtime - 999, sha, poisoned_funcs, poisoned_tokens)],
            [],
        )
        cached_sha = _load_or_update_test_binding_cache(repo, eidos_dir=eidos_dir)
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


# ---------------------------------------------------------------------------
# Bug 2.2: _resolve_bound_design_ids reads via_rel_type for 2-hop expansion
# ---------------------------------------------------------------------------


def test_bug_2_2_resolve_bound_design_ids_reads_via_rel_type(tmp_path: Path) -> None:
    """Bug 2.2: 2-hop CMP -> CAP -> DS and CMP -> CNT -> CLT design bindings must resolve via via_rel_type."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)
    eidos_dir = _write_minimal_eidos(repo)

    (eidos_dir / "design" / "systems" / "core").mkdir(parents=True)
    (eidos_dir / "design" / "clients" / "web").mkdir(parents=True)
    (repo / "src" / "ui").mkdir(parents=True)
    (repo / "src" / "web").mkdir(parents=True)

    (repo / "src" / "ui" / "theme.css").write_text(":root { --brand-primary: #112233; }\n", encoding="utf-8")
    (repo / "src" / "web" / "panel.css").write_text(":root { --panel-gap: 8px; }\n", encoding="utf-8")

    (eidos_dir / "design" / "systems" / "core" / "system.adoc").write_text(
        "---\n"
        "type: design/system\n"
        "id: DS-CORE\n"
        "title: Core Design System\n"
        "status: active\n"
        "version: 1.0.0\n"
        "tokens:\n"
        "  manifest: tokens.json\n"
        "---\n"
        "= Core Design System\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "systems" / "core" / "tokens.json").write_text(
        '{"brand": {"primary": {"$value": "#112233", "$type": "color"}}}\n',
        encoding="utf-8",
    )
    (eidos_dir / "design" / "clients" / "web" / "client.adoc").write_text(
        "---\n"
        "type: design/client\n"
        "id: CLT-WEB\n"
        "title: Web Client\n"
        "status: active\n"
        "platform: web\n"
        "container: CNT-WEB\n"
        "design_system: DS-CORE\n"
        "---\n"
        "= Web Client\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "cnt-app.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-APP\n"
        "title: App Container\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: TypeScript\n"
        "domain: DOM-CORE\n"
        "source_path: src/ui\n"
        "---\n"
        "= App Container\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "cnt-web.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-WEB\n"
        "title: Web Container\n"
        "status: active\n"
        "container_type: web_app\n"
        "runtime: TypeScript\n"
        "domain: DOM-CORE\n"
        "source_path: src/web\n"
        "---\n"
        "= Web Container\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "cmp-ui.adoc").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-UI\n"
        "title: UI Theme Component\n"
        "container: CNT-APP\n"
        "status: active\n"
        "source_path: src/ui/theme.css\n"
        "---\n"
        "= UI Theme Component\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "cmp-web.adoc").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-WEB\n"
        "title: Web Panel Component\n"
        "container: CNT-WEB\n"
        "status: active\n"
        "source_path: src/web/panel.css\n"
        "---\n"
        "= Web Panel Component\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "core" / "capabilities" / "cap-theme.adoc").write_text(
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
        "= Theme Capability\n",
        encoding="utf-8",
    )

    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "baseline")

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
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
    (repo / "src" / "ui" / "theme.css").write_text(":root { --brand-primary: #ff00aa; }\n", encoding="utf-8")
    dr = detect_drift(repo, uncommitted=True, eidos_dir=eidos_dir)
    assert dr.drift_detected is True
    assert "src/ui/theme.css" in dr.uncovered_design_files


# ---------------------------------------------------------------------------
# Bug 2.3: Annotated tags peel to commit OID in _resolve_base_ref &
# _resolve_base_and_merge_base
# ---------------------------------------------------------------------------


def test_bug_2_3_annotated_tag_peels_to_commit_oid(tmp_path: Path) -> None:
    """Bug 2.3: Annotated tags must peel via ^{commit} so auto base-ref resolution diffs against tag~1 instead of []."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)

    (repo / "a.py").write_text("def a() -> int:\n    return 1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "c1")
    c1_sha = _git(repo, "rev-parse", "HEAD")

    (repo / "b.py").write_text("def b() -> int:\n    return 2\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "c2")
    c2_sha = _git(repo, "rev-parse", "HEAD")
    _git(repo, "tag", "-a", "v1.0.0", "-m", "Release 1.0.0")

    (repo / "c.py").write_text("def c() -> int:\n    return 3\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "c3")
    _git(repo, "tag", "-a", "v2.0.0", "-m", "Release 2.0.0")
    c3_sha = _git(repo, "rev-parse", "HEAD")
    # Create origin/main at c3 (matching main) so v1.0.0 is an ancestor of origin/main
    _git(repo, "update-ref", "refs/remotes/origin/main", c3_sha)

    # Verify v1.0.0 tag object OID actually differs from c2 commit OID
    assert _git(repo, "rev-parse", "v1.0.0") != c2_sha
    assert _git(repo, "rev-parse", "v1.0.0^{commit}") == c2_sha

    # 1. Ancestor annotated tag v1.0.0 must resolve to v1.0.0~1 (c1), NOT origin/main with merge-base == c2
    resolved_base, resolved_mb, fell_back = _resolve_base_and_merge_base(repo, base_ref=None, head_ref="v1.0.0")
    assert fell_back is False
    assert resolved_base == "v1.0.0~1"
    assert resolved_mb == c1_sha
    assert get_git_diff_files(repo, base_ref=None, head_ref="v1.0.0") == ["b.py"]

    # 2. Annotated tag at HEAD (v2.0.0 == origin/main == main) must advance to v2.0.0~1 (c2)
    resolved_base2, resolved_mb2, fell_back2 = _resolve_base_and_merge_base(repo, base_ref=None, head_ref="v2.0.0")
    assert fell_back2 is False
    assert resolved_base2 == "v2.0.0~1"
    assert resolved_mb2 == c2_sha
    assert get_git_diff_files(repo, base_ref=None, head_ref="v2.0.0") == ["c.py"]

    # 3. Explicit annotated tag range v1.0.0..v2.0.0 works
    assert get_git_diff_files(repo, base_ref="v1.0.0", head_ref="v2.0.0") == ["c.py"]

    # 4. Non-commit blob object ref must fail closed instead of resolving as a commit
    with pytest.raises(GitResolutionError):
        _resolve_base_ref(repo, base_ref="HEAD:a.py")


# ---------------------------------------------------------------------------
# Bug 2.4: Deleted governed code files populate removed_symbol_names and
# enforce stale_removed_symbol
# ---------------------------------------------------------------------------


def test_bug_2_4_deleted_code_file_enforces_stale_removed_symbol(tmp_path: Path) -> None:
    """Bug 2.4: Deleting a governed code file must populate removed_symbol_names and flag stale_removed_symbol."""
    old_legacy = "def legacy_charge(amount: int) -> int:\n    return amount\n"
    smap_unit = _SymbolMapCache({"src/billing/legacy.py": (old_legacy, None)})
    addition = _structural_addition_for("src/billing/legacy.py", smap_unit)
    assert addition is not None
    assert addition.removed_symbol_names == ["legacy_charge"]
    assert addition.symbol_names == []
    assert addition.boundary_symbol_names == []
    assert addition.is_new_file is False

    # End-to-end detect_drift test
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)
    eidos_dir = _write_minimal_eidos(repo)

    (repo / "src" / "billing").mkdir(parents=True)
    legacy_py = repo / "src" / "billing" / "legacy.py"
    core_py = repo / "src" / "billing" / "core.py"
    legacy_py.write_text(old_legacy, encoding="utf-8")
    core_py.write_text("def active_charge(amount: int) -> int:\n    return amount\n", encoding="utf-8")

    (eidos_dir / "architecture" / "containers" / "cnt-billing.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-BILLING\n"
        "title: Billing Container\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "domain: DOM-CORE\n"
        "source_path: src/billing\n"
        "---\n"
        "= Billing Container\n",
        encoding="utf-8",
    )
    cmp_spec = eidos_dir / "architecture" / "components" / "billing.adoc"
    cmp_spec.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-BILLING\n"
        "title: Billing Component\n"
        "container: CNT-BILLING\n"
        "status: active\n"
        "source_path: src/billing\n"
        "---\n"
        "= Billing Component\n\n"
        "== Public Surface\n"
        "* `active_charge(amount: int) -> int`\n"
        "* `legacy_charge(amount: int) -> int`\n",
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "baseline")

    # 1. Delete legacy.py and make an unrelated substantive edit to billing.adoc while leaving `legacy_charge()`
    legacy_py.unlink()
    cmp_spec.write_text(
        cmp_spec.read_text(encoding="utf-8") + "\nUpdated billing architecture notes.\n",
        encoding="utf-8",
    )
    dr_stale = detect_drift(repo, uncommitted=True, eidos_dir=eidos_dir)
    assert dr_stale.drift_detected is True
    assert dr_stale.is_clean is False
    assert any(
        rec.get("file") == "src/billing/legacy.py" and rec.get("rule") == "stale_removed_symbol"
        for rec in dr_stale.trivially_covered_files
    )

    # 2. Removing the stale symbol reference from billing.adoc makes drift clean
    cmp_spec.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-BILLING\n"
        "title: Billing Component\n"
        "container: CNT-BILLING\n"
        "status: active\n"
        "source_path: src/billing\n"
        "---\n"
        "= Billing Component\n\n"
        "Updated billing architecture notes.\n\n"
        "== Public Surface\n"
        "* `active_charge(amount: int) -> int`\n",
        encoding="utf-8",
    )
    dr_clean = detect_drift(repo, uncommitted=True, eidos_dir=eidos_dir)
    assert dr_clean.drift_detected is False
    assert dr_clean.is_clean is True

    # 3. Relocating legacy_charge into sibling src/billing/core.py (same CMP-BILLING) does NOT false-positive
    core_py.write_text(
        "def active_charge(amount: int) -> int:\n    return amount\n\n" + old_legacy,
        encoding="utf-8",
    )
    cmp_spec.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-BILLING\n"
        "title: Billing Component\n"
        "container: CNT-BILLING\n"
        "status: active\n"
        "source_path: src/billing\n"
        "---\n"
        "= Billing Component\n\n"
        "Relocated legacy_charge into core.py.\n\n"
        "== Public Surface\n"
        "* `active_charge(amount: int) -> int`\n"
        "* `legacy_charge(amount: int) -> int`\n",
        encoding="utf-8",
    )
    dr_reloc = detect_drift(repo, uncommitted=True, eidos_dir=eidos_dir)
    assert dr_reloc.drift_detected is False
    assert dr_reloc.is_clean is True


# ---------------------------------------------------------------------------
# Bug 2.5: Non-delta files inside eidos/deltas/ must not trigger Planned Mode
# ---------------------------------------------------------------------------


def test_bug_2_5_non_delta_files_in_deltas_dir_do_not_trigger_planned_mode(tmp_path: Path) -> None:
    """Bug 2.5: README.adoc, _*.adoc partials, frontmatter-less .adoc, and .yaml in eidos/deltas/ stay in Direct Mode."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)
    eidos_dir = _write_minimal_eidos(repo)
    (eidos_dir / "deltas" / "archive").mkdir(parents=True)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "baseline")

    (eidos_dir / "deltas" / "README.adoc").write_text("= SpecDeltas Guide\n\nNotes.\n", encoding="utf-8")
    (eidos_dir / "deltas" / "archive" / "README.adoc").write_text("= Archive Notes\n", encoding="utf-8")
    (eidos_dir / "deltas" / "_partial.adoc").write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-999\ntitle: Partial\nstatus: proposed\n---\n= Partial\n",
        encoding="utf-8",
    )
    (eidos_dir / "deltas" / "notes.adoc").write_text("= Unstructured Notes\n\nNo frontmatter.\n", encoding="utf-8")
    (eidos_dir / "deltas" / "meta.yaml").write_text("key: value\n", encoding="utf-8")

    dr_direct = detect_drift(repo, uncommitted=True, eidos_dir=eidos_dir)
    assert dr_direct.workflow_mode == "direct"

    # Positive control: an actual delta/mutation SpecDelta DOES enter Planned Mode
    (eidos_dir / "deltas" / "dlt-2026-001.adoc").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-001\n"
        "title: Real Delta\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: feature\n"
        "  motivation: Test planned mode.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: SYS-APP\n"
        "    details: Update system notes.\n"
        "---\n"
        "= Real Delta\n",
        encoding="utf-8",
    )
    dr_planned = detect_drift(repo, uncommitted=True, eidos_dir=eidos_dir)
    assert dr_planned.workflow_mode == "planned"


# ---------------------------------------------------------------------------
# Bug 2.6: has_stale_removed_symbols ignores bare filenames with extensions
# while still catching dotted symbol references
# ---------------------------------------------------------------------------


def test_bug_2_6_has_stale_removed_symbols_ignores_bare_filenames_keeps_dotted_symbols(tmp_path: Path) -> None:
    """Bug 2.6: Bare filenames (charge_card.py, PaymentClient.ts, etc.) must not false-positive while dotted symbols still match."""

    def _check(body: str, removed: list[str]) -> bool:
        spec_text = "---\ntype: tech/component\nid: CMP-X\ntitle: X\n---\n= X\n\n" + body + "\n"
        insp = _SpecDiffInspector(
            tmp_path,
            base_ref=None,
            head_ref="HEAD",
            uncommitted=True,
            versions_fn=lambda _p: (None, spec_text),
        )
        return insp.has_stale_removed_symbols("eidos/x.adoc", removed)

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
            "Artifacts: `billing_spec.adoc`, `billing_spec.md`, `billing_spec.json`, `billing_spec.yaml`, "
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


# ---------------------------------------------------------------------------
# Bug 2.7: _match_symbol_in_file must not query raw dunder/short leaf_low
# when _token_for_symbol remapped it to parent class
# ---------------------------------------------------------------------------


def test_bug_2_7_match_symbol_in_file_does_not_flag_unrelated_dunder_callers(tmp_path: Path) -> None:
    """Bug 2.7: Modifying PaymentClient.__init__ must not flag unrelated super().__init__() callers as untouched consumers."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)
    eidos_dir = _write_minimal_eidos(repo)

    (repo / "src" / "billing").mkdir(parents=True)
    (repo / "src" / "api").mkdir(parents=True)

    client_py = repo / "src" / "billing" / "client.py"
    client_py.write_text(
        "class PaymentClient:\n"
        "    def __init__(self, api_key: str) -> None:\n"
        "        self.api_key = api_key\n\n"
        "def format_currency(amount: int) -> str:\n"
        '    return f"${amount}"\n',
        encoding="utf-8",
    )
    # Imports ONLY format_currency, calls super().__init__(), and mentions PaymentClient only in a comment
    (repo / "src" / "api" / "report.py").write_text(
        "from src.billing.client import format_currency\n\n"
        "# Note: PaymentClient also delegates formatting here.\n"
        "class BaseReport:\n"
        "    def __init__(self) -> None:\n"
        "        self.ready = True\n\n"
        "class Report(BaseReport):\n"
        "    def __init__(self) -> None:\n"
        "        super().__init__()\n"
        "        self.label = format_currency(10)\n",
        encoding="utf-8",
    )
    # Genuine consumer that instantiates PaymentClient
    (repo / "src" / "api" / "checkout.py").write_text(
        "from src.billing.client import PaymentClient\n\n"
        "def create_client() -> PaymentClient:\n"
        '    return PaymentClient("secret")\n',
        encoding="utf-8",
    )

    (eidos_dir / "architecture" / "containers" / "cnt-billing.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-BILLING\n"
        "title: Billing\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: Python 3.12\n"
        "domain: DOM-CORE\n"
        "source_path: src/billing\n"
        "---\n"
        "= Billing\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "cnt-api.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-API\n"
        "title: API\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "domain: DOM-CORE\n"
        "source_path: src/api\n"
        "---\n"
        "= API\n",
        encoding="utf-8",
    )

    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "baseline")

    # Modify PaymentClient.__init__ signature
    client_py.write_text(
        "class PaymentClient:\n"
        "    def __init__(self, api_key: str, timeout: int = 30) -> None:\n"
        "        self.api_key = api_key\n"
        "        self.timeout = timeout\n\n"
        "def format_currency(amount: int) -> str:\n"
        '    return f"${amount}"\n',
        encoding="utf-8",
    )

    dr = detect_drift(repo, uncommitted=True, eidos_dir=eidos_dir)
    consumers_by_file = {c["file"]: c for c in dr.untouched_consumers}
    assert "src/api/report.py" not in consumers_by_file
    assert "src/api/checkout.py" in consumers_by_file
    assert "PaymentClient.__init__" in consumers_by_file["src/api/checkout.py"]["symbols"]


# ---------------------------------------------------------------------------
# Bug 2.8: TS/JS scanner supports Playwright test.describe.skip, nested-paren
# .each(...), regex literals (without JSX/postfix++ false triggers), and
# variable-titled / sequential / fails / chained active tests
# ---------------------------------------------------------------------------


def test_bug_2_8_ts_scanner_playwright_each_regex_and_variable_titles() -> None:
    """Bug 2.8: _scan_and_strip_ts_calls handles Playwright test.describe, nested .each, regexes, and variable-titled tests."""
    inv_pw = _inv("PW-001")
    inv_pw_suite = _inv("PW-SUITE-001")
    inv_pw_active = _inv("PW-ACTIVE-001")
    inv_each_skip = _inv("EACH-SKIP-001")
    inv_each_keep = _inv("EACH-KEEP-001")
    inv_md_skip = _inv("MD-002")
    inv_md_keep = _inv("MD-001")
    inv_jsx_skip = _inv("JSX-SKIP-001")
    inv_jsx_keep = _inv("JSX-KEEP-001")
    inv_var = _inv("VAR-001")
    inv_seq = _inv("SEQ-001")
    inv_fails = _inv("FAILS-001")
    inv_chain = _inv("CHAIN-001")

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


# ---------------------------------------------------------------------------
# Bug 2.9: _is_onboarding_governance_file covers generic dot-directory skill roots
# ---------------------------------------------------------------------------


def test_bug_2_9_onboarding_governance_covers_generic_dotdir_skill_roots(tmp_path: Path) -> None:
    """Bug 2.9: classify_changed_files recognizes SKILL.md under generic top-level dot-directory skill roots while excluding .git/.venv/.cache and non-dot skills/."""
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
    kilo_skill = tmp_path / ".kilocode" / "skills" / "eidos" / "SKILL.md"
    kilo_skill.parent.mkdir(parents=True)
    kilo_skill.write_text("# Broken skill with no YAML frontmatter\n", encoding="utf-8")
    report = ValidationReport()
    drift = _validate_onboarding_governance(
        onboarding_files=[".kilocode/skills/eidos/SKILL.md"],
        repo_root=tmp_path,
        eval_root=tmp_path,
        effective_uncommitted=True,
        fetch_versions_fn=lambda _p: (None, kilo_skill.read_text(encoding="utf-8")),
        validation_report=report,
    )
    assert drift is True
    assert ".kilocode/skills/eidos/SKILL.md" in report.schema_errors


# ---------------------------------------------------------------------------
# Bug 2.10: _collect_design_subgraph resolves .adoc path refs in
# design_system and extends
# ---------------------------------------------------------------------------


def test_bug_2_10_collect_design_subgraph_resolves_adoc_path_refs() -> None:
    """Bug 2.10: Relative and repo-relative .adoc paths in design_system and extends must resolve in _collect_design_subgraph."""
    design_entities = [
        {
            "id": "DS-CORE",
            "type": "design/system",
            "file_path": "eidos/design/systems/core/system.adoc",
            "tokens": {"manifest": "tokens.json"},
        },
        {
            "id": "DS-DARK",
            "type": "design/system",
            "file_path": "eidos/design/systems/dark/system.adoc",
            "extends": "../core/system.adoc",
        },
        {
            "id": "CLT-WEB",
            "type": "design/client",
            "file_path": "eidos/design/clients/web/client.adoc",
            "design_system": "../../systems/core/system.adoc",
        },
        {
            "id": "UIC-BUTTON",
            "type": "design/ui-component",
            "file_path": "eidos/design/systems/core/components/button.adoc",
            "design_system": "eidos/design/systems/core/system.adoc",
        },
        {
            "id": "UIC-CARD",
            "type": "design/ui-component",
            "file_path": "eidos/design/systems/core/components/card.adoc",
            "design_system": "../system.adoc",
        },
        {
            "id": "UIC-DARK-ONLY",
            "type": "design/ui-component",
            "file_path": "eidos/design/systems/dark/components/badge.adoc",
            "design_system": "../system.adoc",
        },
    ]

    # 1. Bound to DS-CORE: includes UIC-BUTTON (repo-rel path) and UIC-CARD (relative ../ path), excludes UIC-DARK-ONLY
    core_paths, core_ids = _collect_design_subgraph(design_entities, {"DS-CORE"})
    assert {"DS-CORE", "UIC-BUTTON", "UIC-CARD"} == core_ids
    assert "eidos/design/systems/core/components/button.adoc" in core_paths
    assert "eidos/design/systems/core/components/card.adoc" in core_paths
    assert "UIC-DARK-ONLY" not in core_ids

    # 2. Bound to DS-DARK (extends ../core/system.adoc): walks up to DS-CORE and includes both systems' components
    dark_paths, dark_ids = _collect_design_subgraph(design_entities, {"DS-DARK"})
    assert {"DS-DARK", "DS-CORE", "UIC-BUTTON", "UIC-CARD", "UIC-DARK-ONLY"} == dark_ids
    assert "eidos/design/systems/core/tokens.json" in dark_paths

    # 3. Bound to CLT-WEB (design_system ../../systems/core/system.adoc): resolves DS-CORE and its UICs
    web_paths, web_ids = _collect_design_subgraph(design_entities, {"CLT-WEB"})
    assert {"CLT-WEB", "DS-CORE", "UIC-BUTTON", "UIC-CARD"} == web_ids
    assert "eidos/design/systems/core/system.adoc" in web_paths

    # 4. Dot-prefixed spec root (.specs/) preserves leading dot during path normalization
    dot_entities = [
        {
            "id": "DS-DOT",
            "type": "design/system",
            "file_path": ".specs/design/systems/core/system.adoc",
        },
        {
            "id": "UIC-DOT",
            "type": "design/ui-component",
            "file_path": ".specs/design/systems/core/components/btn.adoc",
            "design_system": ".specs/design/systems/core/system.adoc",
        },
    ]
    dot_paths, dot_ids = _collect_design_subgraph(dot_entities, {"DS-DOT"})
    assert dot_ids == {"DS-DOT", "UIC-DOT"}
    assert ".specs/design/systems/core/components/btn.adoc" in dot_paths

    # Cross-client isolation: sibling clients with identical relative screen paths must not leak into each other
    multi_client_entities = [
        {
            "id": "CLT-WEB",
            "type": "design/client",
            "file_path": "eidos/design/clients/web/client.adoc",
            "screens": ["screens/dashboard.adoc", "settings.adoc"],
        },
        {
            "id": "CLT-MOBILE",
            "type": "design/client",
            "file_path": "eidos/design/clients/mobile/client.adoc",
            "screens": ["screens/dashboard.adoc", "settings.adoc"],
        },
        {
            "id": "SCR-WEB-DASH",
            "type": "design/screen",
            "file_path": "eidos/design/clients/web/screens/dashboard.adoc",
        },
        {
            "id": "SCR-MOBILE-DASH",
            "type": "design/screen",
            "file_path": "eidos/design/clients/mobile/screens/dashboard.adoc",
        },
        {
            "id": "SCR-WEB-SETTINGS",
            "type": "design/screen",
            "file_path": "eidos/design/clients/web/settings.adoc",
        },
        {
            "id": "SCR-MOBILE-SETTINGS",
            "type": "design/screen",
            "file_path": "eidos/design/clients/mobile/settings.adoc",
        },
    ]
    web_paths, web_ids = _collect_design_subgraph(multi_client_entities, {"CLT-WEB"})
    assert web_ids == {"CLT-WEB", "SCR-WEB-DASH", "SCR-WEB-SETTINGS"}
    assert "eidos/design/clients/mobile/screens/dashboard.adoc" not in web_paths
    assert "eidos/design/clients/mobile/settings.adoc" not in web_paths


# ---------------------------------------------------------------------------
# Bug 2.11: _load_head_commit_config handles non-UTF-8 eidos/eidos.yaml
# cleanly instead of crashing detect_drift with UnicodeDecodeError
# ---------------------------------------------------------------------------


def test_bug_2_11_load_head_commit_config_handles_non_utf8_eidos_yaml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bug 2.11: Non-UTF-8 eidos/eidos.yaml must fail closed in _load_head_commit_config and surface in eval_config_errors."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)
    eidos_dir = _write_minimal_eidos(repo)
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
    (eidos_dir / "eidos.yaml").write_text("version: 1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "c1 valid config")

    # Commit invalid UTF-8 bytes into eidos/eidos.yaml
    (eidos_dir / "eidos.yaml").write_bytes(b"version: 1\ndrift:\n  base_ref: evil\n# \xff invalid utf8\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "c2 invalid utf8 config")

    # 1. Direct _load_head_commit_config must not raise UnicodeDecodeError and must fail closed to DEFAULT_CONFIG
    loaded = _load_head_commit_config(repo, repo, "eidos", "HEAD")
    assert loaded == DEFAULT_CONFIG
    assert loaded.drift.base_ref is None

    # Env overrides still work when file bytes fail UTF-8 decoding
    with monkeypatch.context() as m:
        m.setenv("EIDOS_DRIFT_BASE_REF", "develop")
        loaded_env = _load_head_commit_config(repo, repo, "eidos", "HEAD")
        assert loaded_env.drift.base_ref == "develop"

    # 2. End-to-end commit-range detect_drift must not crash and must surface the UTF-8 error in eval_config_errors
    dr = detect_drift(repo, base_ref="HEAD~1", head_ref="HEAD", eidos_dir=eidos_dir, uncommitted=False)
    assert dr.is_clean is False
    assert dr.eval_config_errors
    assert any("utf-8" in err.lower() or "decode" in err.lower() for err in dr.eval_config_errors)
    # Ensure no temporary snapshot directory path leaks into eval_config_errors
    assert not any("eidos_head_" in err for err in dr.eval_config_errors)
    assert os.path.exists(repo / "eidos" / "eidos.yaml")
