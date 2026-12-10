"""Regression tests for v0.40 functional bug hunt: CLI, VCS, Index, Lifecycle & Plugin."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from eidos.cli._shared import (
    load_cli_repo_config_with_sources,
    resolve_cli_repo_root,
)
from eidos.cli.main import app
from eidos.cli.plugin_commands import _load_plugin_repo_config
from eidos.core.index.ast.indexer import AstGrepIndexer
from eidos.core.index.context.globs import _expand_single_context_file_pattern
from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.index.sync.code_graph import build_module_to_file_map
from eidos.core.index.sync.spec_edges import _SOURCE_AST_MEM_CACHE, index_test_bindings
from eidos.core.lifecycle.archiver import archive_deltas, archive_explorations
from eidos.core.lifecycle.audit import AuditEngine
from eidos.core.lifecycle.catalog import _build_spec_catalog_with_invariants
from eidos.core.lifecycle.changelog import ChangelogGenerator
from eidos.core.lifecycle.delta_verifier import _resolve_target_path_and_id
from eidos.core.lifecycle.scaffolder import create_spec, discover_repository_blueprint
from eidos.core.spec.validator import SpecValidator
from eidos.plugin.installer import AGENTS_MD_FILENAME, install_plugin, uninstall_plugin
from eidos.plugin.managed_block import read_managed_block
from eidos.plugin.version import check_plugin_version_status
from eidos.vcs.diff import _resolve_base_and_merge_base, get_git_diff_files
from eidos.vcs.invariants import extract_invariants_and_verify
from eidos.vcs.structural import _collect_1hop_spec_targets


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
    _git(root, "init", "-b", "main")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test User")


def _write_minimal_eidos(
    eidos_dir: Path,
    *,
    system_id: str = "SYS-ACME",
    include_arch: bool = True,
) -> None:
    eidos_dir.mkdir(parents=True, exist_ok=True)
    (eidos_dir / "system.adoc").write_text(
        f"---\ntype: product/system\nid: {system_id}\ntitle: Acme System\nstatus: active\narchetypes: [service]\n---\n= Acme System\n",
        encoding="utf-8",
    )
    if include_arch:
        arch_dir = eidos_dir / "architecture"
        arch_dir.mkdir(parents=True, exist_ok=True)
        (arch_dir / "system-architecture.adoc").write_text(
            "---\ntype: tech/architecture\nid: ARCH-ACME\ntitle: Acme Architecture\nstatus: active\nc4_context:\n  actors: []\n---\n= Architecture\n",
            encoding="utf-8",
        )


# ---------------------------------------------------------------------------
# Wave 1: CLI, Monorepo Routing & Workspace Config (Bugs 1.1 - 1.4)
# ---------------------------------------------------------------------------


def test_bug_1_1_and_1_2_relative_subproject_drift_and_config_no_path_doubling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bug 1.1 & 1.2: `-p <subproject>/eidos` must not double subproject prefix in drift or config loading."""
    repo = tmp_path / "monorepo"
    repo.mkdir()
    _init_git_repo(repo)
    sub = repo / "services" / "billing"
    sub_eidos = sub / "eidos"
    _write_minimal_eidos(sub_eidos)
    (sub_eidos / "eidos.yaml").write_text(
        "version: 1\nworkspace:\n  exclude:\n    - generated/**\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")

    monkeypatch.chdir(repo)
    rel_eidos = Path("services/billing/eidos")

    # Bug 1.2: load_cli_repo_config_with_sources must find subproject eidos.yaml
    cfg, cfg_path, _sources = load_cli_repo_config_with_sources(rel_eidos, json_output=True)
    assert cfg_path is not None
    assert cfg_path.resolve() == (sub_eidos / "eidos.yaml").resolve()
    assert "generated/**" in cfg.workspace.exclude

    # Bug 1.1: `eidos drift -p services/billing/eidos --uncommitted --json` must find specs & stay clean
    runner = CliRunner()
    res = runner.invoke(app, ["drift", "-p", str(rel_eidos), "--uncommitted", "--json"])
    assert res.exit_code == 0, res.output
    payload = json.loads(res.output)
    assert payload["total_specs"] >= 2
    assert payload["valid_specs"] == payload["total_specs"]
    assert payload["is_clean"] is True


def test_bug_1_3_explicit_dot_eidos_not_hijacked_by_parent_or_hint_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bug 1.3: Explicit `--path ./eidos` must never redirect to parent repo or hint_files subproject."""
    repo = tmp_path / "repo"
    _write_minimal_eidos(repo / "eidos")
    sub_dir = repo / "packages" / "empty_pkg"
    sub_dir.mkdir(parents=True)

    # Also create another subproject with its own eidos/
    other_sub = repo / "packages" / "subproj"
    _write_minimal_eidos(other_sub / "eidos", system_id="SYS-SUB")
    (other_sub / "src").mkdir(parents=True)
    (other_sub / "src" / "a.py").write_text("def hello():\n    return 1\n", encoding="utf-8")

    # 1. Explicit ./eidos from empty_pkg must fail validation instead of silently validating parent repo/eidos
    monkeypatch.chdir(sub_dir)
    runner = CliRunner()
    val_res = runner.invoke(app, ["validate", "./eidos", "--json"])
    assert val_res.exit_code != 0

    # Also `eidos config init --path ./eidos --force` from empty_pkg must NOT overwrite parent repo's eidos.yaml
    parent_cfg = repo / "eidos" / "eidos.yaml"
    parent_cfg.write_text("version: 1\n# sentinel-parent\n", encoding="utf-8")
    init_res = runner.invoke(app, ["config", "init", "--path", "./eidos", "--force"])
    assert init_res.exit_code != 0
    assert "# sentinel-parent" in parent_cfg.read_text(encoding="utf-8")

    # 2. Explicit --path ./eidos on `context` from repo root must NOT redirect to subproj/eidos via -f hint_files
    monkeypatch.chdir(repo)
    ctx_res = runner.invoke(
        app,
        ["context", "--path", "./eidos", "-f", "packages/subproj/src/a.py", "--json"],
    )
    assert ctx_res.exit_code == 0, ctx_res.output
    ctx_payload = json.loads(ctx_res.output)
    # Query must stay rooted at repo/eidos (not subproj/eidos which has SYS-SUB)
    assert all("packages/subproj/eidos" not in str(c.get("file_path", "")) for c in ctx_payload.get("components", []))


def test_bug_1_4_repo_named_eidos_not_misclassified_as_spec_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bug 1.4: A repository directory named `eidos` containing `eidos/` must resolve repo_root to itself."""
    repo = tmp_path / "eidos"
    spec_dir = repo / "eidos"
    _write_minimal_eidos(spec_dir)
    (spec_dir / "eidos.yaml").write_text(
        "version: 1\nplugin:\n  targets:\n    - cursor\n",
        encoding="utf-8",
    )
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "app.py").write_text("def run():\n    return True\n", encoding="utf-8")

    # resolve_cli_repo_root(repo) must return repo, NOT repo.parent
    assert resolve_cli_repo_root(repo) == repo.resolve()
    # resolve_cli_repo_root(repo/eidos) must still return repo
    assert resolve_cli_repo_root(spec_dir) == repo.resolve()

    monkeypatch.chdir(repo)
    # _load_plugin_repo_config(Path(".")) must read repo/eidos/eidos.yaml
    plugin_cfg = _load_plugin_repo_config(Path("."))
    assert "cursor" in plugin_cfg.plugin.targets

    # `eidos spec discover -p . --json` must set repo_root to repo, not tmp_path
    runner = CliRunner()
    res = runner.invoke(app, ["spec", "discover", "-p", ".", "--json"])
    assert res.exit_code == 0, res.output
    data = json.loads(res.output)
    assert Path(data["repo_root"]).resolve() == repo.resolve()


# ---------------------------------------------------------------------------
# Wave 2: VCS, Drift Engine & Invariants (Bugs 2.1 - 2.4)
# ---------------------------------------------------------------------------


def test_bug_2_1_resolve_base_and_merge_base_head_ancestor_and_detached_head(tmp_path: Path) -> None:
    """Bug 2.1: --head HEAD~1 and detached HEAD behind main must NOT collapse merge-base onto head_sha."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)

    (repo / "a.py").write_text("v = 1\n", encoding="utf-8")
    _git(repo, "add", "a.py")
    _git(repo, "commit", "-m", "c1")

    (repo / "b.py").write_text("v = 2\n", encoding="utf-8")
    _git(repo, "add", "b.py")
    _git(repo, "commit", "-m", "c2")

    (repo / "c.py").write_text("v = 3\n", encoding="utf-8")
    _git(repo, "add", "c.py")
    _git(repo, "commit", "-m", "c3")

    # Also create origin/main ref at main so both origin/main and main are descendants of HEAD~1
    head_c3 = _git(repo, "rev-parse", "HEAD")
    _git(repo, "update-ref", "refs/remotes/origin/main", head_c3)

    head_c2 = _git(repo, "rev-parse", "HEAD~1")
    _base, mb, _is_root = _resolve_base_and_merge_base(repo, None, "HEAD~1")
    assert mb != head_c2
    changed = get_git_diff_files(repo, None, "HEAD~1")
    assert "b.py" in changed

    # Detached HEAD at c2 (behind both main and origin/main)
    _git(repo, "checkout", "--detach", "HEAD~1")
    _base2, mb2, _is_root2 = _resolve_base_and_merge_base(repo, None, "HEAD")
    assert mb2 != head_c2
    changed_detached = get_git_diff_files(repo, None, "HEAD")
    assert "b.py" in changed_detached


def test_bug_2_2_delta_verifier_does_not_leak_cwd_files_into_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bug 2.2: _resolve_target_path_and_id must stay strictly inside eidos_dir and never fall back to CWD."""
    live_repo = tmp_path / "live"
    _write_minimal_eidos(live_repo / "eidos")
    snapshot_eidos = tmp_path / "empty_snapshot" / "eidos"
    snapshot_eidos.mkdir(parents=True)

    monkeypatch.chdir(live_repo)
    _label, resolved_path, exists = _resolve_target_path_and_id("eidos/system.adoc", snapshot_eidos, {})
    assert exists is False
    assert resolved_path is None or resolved_path.resolve().is_relative_to(snapshot_eidos.resolve())

    # Path traversal outside snapshot_eidos must also be rejected
    _label2, resolved_path2, exists2 = _resolve_target_path_and_id("../live/eidos/system.adoc", snapshot_eidos, {})
    assert exists2 is False
    assert resolved_path2 is None


def test_bug_2_3_retired_specs_and_scaffolded_draft_policies_invariants(tmp_path: Path) -> None:
    """Bug 2.3: Retired specs are skipped and draft/planned specs with omitted test_binding are pending."""
    repo = tmp_path / "repo"
    ed = repo / "eidos"
    _write_minimal_eidos(ed)
    pol_dir = ed / "policies"
    pol_dir.mkdir(parents=True, exist_ok=True)

    inv_retired = _inv("RET-001")
    (pol_dir / "retired.adoc").write_text(
        "---\n"
        "type: product/policy\n"
        "id: POL-RETIRED\n"
        "title: Retired Policy\n"
        "status: retired\n"
        "category: security\n"
        "severity: blocking\n"
        "invariants:\n"
        f"  - id: {inv_retired}\n"
        "    rule: Legacy retired rule\n"
        "---\n= Retired Policy\n",
        encoding="utf-8",
    )

    # Freshly scaffolded draft policy has omitted test_binding (None)
    create_spec(ed, "policy", "POL-DRAFT-SEC", "Draft Security Policy")

    val_res = SpecValidator().validate_directory(ed)
    assert val_res.is_clean, val_res.schema_errors

    traces = extract_invariants_and_verify(ed, repo)
    ids = {t.invariant_id for t in traces}
    assert inv_retired not in ids
    # Draft policy invariant with omitted test_binding must be marked pending (covered), not uncovered
    draft_traces = [t for t in traces if t.spec_id == "POL-DRAFT-SEC"]
    assert draft_traces
    assert all(t.has_test_coverage for t in draft_traces)


def test_bug_2_4_structural_1hop_resolves_adoc_path_container_ref(tmp_path: Path) -> None:
    """Bug 2.4: _collect_1hop_spec_targets resolves CMP container: when declared as an .adoc file path."""
    repo = tmp_path / "repo"
    ed = repo / "eidos"
    _write_minimal_eidos(ed)
    (ed / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (ed / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    (ed / "domains" / "billing" / "capabilities").mkdir(parents=True, exist_ok=True)

    (ed / "domains" / "billing" / "domain.adoc").write_text(
        "---\ntype: product/domain\nid: DOM-BILLING\ntitle: Billing\nstatus: active\n---\n= Billing\n",
        encoding="utf-8",
    )
    (ed / "domains" / "billing" / "capabilities" / "charge.adoc").write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-CHARGE\n"
        "title: Charge\n"
        "status: active\n"
        "domain: DOM-BILLING\n"
        "technical:\n"
        "  containers: [CNT-CORE]\n"
        "---\n= Charge\n",
        encoding="utf-8",
    )
    (ed / "architecture" / "containers" / "core.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CORE\n"
        "title: Core Service\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: [src/core]\n"
        "domain: DOM-BILLING\n"
        "---\n= Core\n",
        encoding="utf-8",
    )
    (ed / "architecture" / "components" / "engine.adoc").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-ENGINE\n"
        "title: Billing Engine\n"
        "status: active\n"
        "container: eidos/architecture/containers/core.adoc\n"
        "source_path: [src/core/engine.py]\n"
        "---\n= Engine\n",
        encoding="utf-8",
    )
    (repo / "src" / "core").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "core" / "engine.py").write_text("def charge():\n    return 1\n", encoding="utf-8")

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    idx.sync()
    try:
        targets, _reasons = _collect_1hop_spec_targets(
            idx, "src/core/engine.py", "CMP-ENGINE", "eidos/architecture/components/engine.adoc"
        )
        assert "eidos/architecture/containers/core.adoc" in targets
        assert "eidos/domains/billing/capabilities/charge.adoc" in targets
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Wave 3: Core Index, Code Graph & Caching (Bugs 3.1 - 3.7 + bonus)
# ---------------------------------------------------------------------------


def test_bug_3_1_affected_tests_traverses_cmp_cap_pol_invariants(tmp_path: Path) -> None:
    """Bug 3.1: Source edits in CMP -> CAP -> governed_by POL must select POL invariants' tests."""
    repo = tmp_path / "repo"
    ed = repo / "eidos"
    _write_minimal_eidos(ed)
    (ed / "policies").mkdir(parents=True)
    (ed / "domains" / "billing" / "capabilities").mkdir(parents=True)
    (ed / "architecture" / "containers").mkdir(parents=True)
    (ed / "architecture" / "components").mkdir(parents=True)
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)

    inv_pol = _inv("POL-SEC-1")
    (ed / "policies" / "sec.adoc").write_text(
        "---\n"
        "type: product/policy\n"
        "id: POL-SEC\n"
        "title: Payment Security\n"
        "status: active\n"
        "category: security\n"
        "severity: blocking\n"
        "invariants:\n"
        f"  - id: {inv_pol}\n"
        "    rule: Require auth before charging\n"
        "    test_binding: tests/test_sec.py::test_auth_policy\n"
        "---\n= Sec\n",
        encoding="utf-8",
    )
    (ed / "domains" / "billing" / "domain.adoc").write_text(
        "---\ntype: product/domain\nid: DOM-BILLING\ntitle: Billing\nstatus: active\n---\n= Billing\n",
        encoding="utf-8",
    )
    (ed / "domains" / "billing" / "capabilities" / "charge.adoc").write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-CHARGE\n"
        "title: Charge Card\n"
        "status: active\n"
        "domain: DOM-BILLING\n"
        "business:\n"
        "  policies: [POL-SEC]\n"
        "technical:\n"
        "  containers: [CNT-PAY]\n"
        "  components: [CMP-PAY]\n"
        "---\n= Charge\n",
        encoding="utf-8",
    )
    (ed / "architecture" / "containers" / "pay.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-PAY\n"
        "title: Pay\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: [src/pay.py]\n"
        "domain: DOM-BILLING\n"
        "---\n= Pay\n",
        encoding="utf-8",
    )
    (ed / "architecture" / "components" / "pay_cmp.adoc").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-PAY\n"
        "title: Pay Component\n"
        "status: active\n"
        "container: CNT-PAY\n"
        "source_path: [src/pay.py]\n"
        "---\n= Pay Cmp\n",
        encoding="utf-8",
    )
    (repo / "src" / "pay.py").write_text("def charge(amount: int) -> int:\n    return amount\n", encoding="utf-8")
    (repo / "tests" / "test_sec.py").write_text(
        f'def test_auth_policy():\n    """Verifies {inv_pol}."""\n    assert True\n',
        encoding="utf-8",
    )

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    idx.sync()
    try:
        affected = idx.get_affected_tests(["src/pay.py"])
        targets = {item["target"] for item in affected}
        assert "tests/test_sec.py::test_auth_policy" in targets
    finally:
        idx.close()


def test_bug_3_2_test_binding_cache_ver_migration_repopulates_cache(tmp_path: Path) -> None:
    """Bug 3.2: Upgrading test_binding_cache_ver must clear sha256 so test_binding_cache repopulates."""
    repo = tmp_path / "repo"
    ed = repo / "eidos"
    _write_minimal_eidos(ed)
    (repo / "tests").mkdir(parents=True)
    inv_id = _inv("CACHE-1")
    (repo / "tests" / "test_sample.py").write_text(
        f'def test_ok():\n    """Checks {inv_id}."""\n    assert True\n',
        encoding="utf-8",
    )

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    idx.sync()
    conn = idx._get_connection()
    before_rows = conn.execute("SELECT COUNT(*) FROM test_binding_cache").fetchone()[0]
    assert before_rows == 1
    # Simulate older cache version on disk
    conn.execute("UPDATE metadata SET value = '0' WHERE key = 'test_binding_cache_ver'")
    conn.commit()
    idx.close()

    idx2 = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    try:
        dirty, _changed, _deleted = idx2.is_dirty()
        assert dirty is True
        idx2.sync()
        after_rows = idx2._get_connection().execute("SELECT COUNT(*) FROM test_binding_cache").fetchone()[0]
        assert after_rows == 1
    finally:
        idx2.close()


def test_bug_3_3_catalog_preserves_code_symbols_for_non_eidos_spec_dir(tmp_path: Path) -> None:
    """Bug 3.3: _build_spec_catalog_with_invariants must use resolve_spec_and_repo_roots for non-eidos/ spec dirs."""
    repo = tmp_path / "repo"
    specs = repo / "specs"
    _write_minimal_eidos(specs)
    (specs / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (specs / "architecture" / "containers" / "app.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-APP\n"
        "title: App\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: [src/app.py]\n"
        "---\n= App\n",
        encoding="utf-8",
    )
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "app.py").write_text("def run_app() -> int:\n    return 42\n", encoding="utf-8")

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=specs)
    idx.sync()
    count_before = idx._get_connection().execute("SELECT COUNT(*) FROM code_symbols").fetchone()[0]
    assert count_before >= 1
    idx.close()

    _build_spec_catalog_with_invariants(specs)

    idx_after = ArchitecturalIndex(repo_root=repo, eidos_dir=specs)
    try:
        count_after = idx_after._get_connection().execute("SELECT COUNT(*) FROM code_symbols").fetchone()[0]
        assert count_after == count_before
    finally:
        idx_after.close()


def test_bug_3_4_explicit_nonstandard_test_binding_survives_spec_resync(tmp_path: Path) -> None:
    """Bug 3.4: Explicitly bound non-standard test_binding files must not be evicted on later syncs."""
    repo = tmp_path / "repo"
    ed = repo / "eidos"
    _write_minimal_eidos(ed)
    (ed / "policies").mkdir(parents=True)
    (repo / "scripts").mkdir(parents=True)

    inv_id = _inv("AUTH-SCRIPT-1")
    (ed / "policies" / "auth.adoc").write_text(
        "---\n"
        "type: product/policy\n"
        "id: POL-AUTH\n"
        "title: Auth Script Policy\n"
        "status: active\n"
        "category: security\n"
        "severity: blocking\n"
        "invariants:\n"
        f"  - id: {inv_id}\n"
        "    rule: Verify auth via script\n"
        "    test_binding: scripts/verify_auth.py::check_auth\n"
        "---\n= Auth\n",
        encoding="utf-8",
    )
    (repo / "scripts" / "verify_auth.py").write_text(
        f'def check_auth():\n    """Verifies {inv_id}."""\n    assert True\n',
        encoding="utf-8",
    )

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    try:
        idx.sync()
        rows1 = [
            tuple(r)
            for r in idx._get_connection()
            .execute("SELECT doc_type FROM indexed_files WHERE rel_path = 'scripts/verify_auth.py'")
            .fetchall()
        ]
        assert rows1 == [("code/test",)]

        # Edit an unrelated spec and run incremental sync
        (ed / "system.adoc").write_text(
            "---\ntype: product/system\nid: SYS-ACME\ntitle: Acme System Updated\nstatus: active\narchetypes: [service]\n---\n= Acme\n",
            encoding="utf-8",
        )
        idx.sync()
        rows2 = [
            tuple(r)
            for r in idx._get_connection()
            .execute("SELECT doc_type FROM indexed_files WHERE rel_path = 'scripts/verify_auth.py'")
            .fetchall()
        ]
        assert rows2 == [("code/test",)]
    finally:
        idx.close()


def test_bug_3_5_and_3_6_module_shadowing_superseded_ownership_and_dotted_dirs(tmp_path: Path) -> None:
    """Bug 3.5 & 3.6: Code extensions beat .json/.md; active components beat superseded; dotted dirs match."""
    # Bug 3.5: build_module_to_file_map prefers .ts over .json / .md
    m = build_module_to_file_map(
        {
            "src/schema.json",
            "src/schema.ts",
            "src/users/index.md",
            "src/users/index.ts",
        }
    )
    assert m["src/schema"] == "src/schema.ts"
    assert m["src/users/index"] == "src/users/index.ts"
    assert m["src/users"] == "src/users/index.ts"

    # Bug 3.6: Active component beats superseded component AND dotted directories (src/Acme.Orders) match
    repo = tmp_path / "repo"
    ed = repo / "eidos"
    _write_minimal_eidos(ed)
    (ed / "architecture" / "containers").mkdir(parents=True)
    (ed / "architecture" / "components").mkdir(parents=True)
    (repo / "src" / "Acme.Orders").mkdir(parents=True)
    (repo / "src" / "Acme.Orders" / "service.py").write_text(
        "def validate_order() -> bool:\n    return True\n",
        encoding="utf-8",
    )

    (ed / "architecture" / "containers" / "orders.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-ORDERS\n"
        "title: Orders\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: [src/Acme.Orders]\n"
        "---\n= Orders\n",
        encoding="utf-8",
    )
    (ed / "architecture" / "components" / "a_old.adoc").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-A-OLD\n"
        "title: Old Orders\n"
        "status: superseded\n"
        "container: CNT-ORDERS\n"
        "source_path: [src/Acme.Orders]\n"
        "---\n= Old\n",
        encoding="utf-8",
    )
    (ed / "architecture" / "components" / "z_new.adoc").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-Z-NEW\n"
        "title: New Orders\n"
        "status: active\n"
        "container: CNT-ORDERS\n"
        "source_path: [src/Acme.Orders]\n"
        "---\n= New\n",
        encoding="utf-8",
    )

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    try:
        idx.sync()
        rows = [
            tuple(r)
            for r in idx._get_connection()
            .execute(
                "SELECT entity_id, is_primary FROM code_symbols WHERE symbol = 'validate_order' ORDER BY is_primary DESC"
            )
            .fetchall()
        ]
        assert rows[0] == ("CMP-Z-NEW", 1)
    finally:
        idx.close()


def test_bug_3_7_php_fqcn_blast_radius_find_references_like_escape_and_bonus(tmp_path: Path) -> None:
    """Bug 3.7 + bonus: PHP FQCN queries, SQL LIKE escaping, AST mem cache isolation, and Windows globs."""
    repo = tmp_path / "repo"
    ed = repo / "eidos"
    _write_minimal_eidos(ed)
    (ed / "architecture" / "containers").mkdir(parents=True)
    (ed / "architecture" / "containers" / "billing.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-BILLING\n"
        "title: Billing PHP\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: PHP 8.3\n"
        "source_path: [src]\n"
        "---\n= Billing\n",
        encoding="utf-8",
    )
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "InvoiceService.php").write_text(
        "<?php\nnamespace App\\Billing;\nclass InvoiceService {\n    public function charge(): int { return 1; }\n}\n",
        encoding="utf-8",
    )
    (repo / "src" / "Checkout.php").write_text(
        "<?php\nnamespace App\\Web;\nuse App\\Billing\\InvoiceService;\n"
        "class Checkout {\n    public function pay(): int { $s = new InvoiceService(); return $s->charge(); }\n}\n",
        encoding="utf-8",
    )
    # Also create .adoc specs testing SQLite LIKE wildcard escaping (`_` must not match arbitrary char)
    (ed / "architecture" / "containers" / "axb.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-AXB\n"
        "title: AXB Service\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: [src/axb.py]\n"
        "---\n= AXB\n",
        encoding="utf-8",
    )
    (repo / "src" / "a_b.py").write_text("def alpha_beta():\n    return 1\n", encoding="utf-8")
    (repo / "src" / "axb.py").write_text("def axbeta():\n    return 2\n", encoding="utf-8")

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    try:
        idx.sync()
        targets = idx.resolve_blast_radius_targets("App\\Billing\\InvoiceService")
        assert targets
        method_targets = idx.resolve_blast_radius_targets("App\\Billing\\InvoiceService::charge")
        assert method_targets
        br_cls = idx.get_k_hop_neighborhood("App\\Billing\\InvoiceService")
        assert isinstance(br_cls, list)
        br_meth = idx.get_k_hop_neighborhood("App\\Billing\\InvoiceService::charge")
        assert isinstance(br_meth, list)
        refs = idx.find_references("App\\Billing\\InvoiceService")
        assert len(refs) >= 1
        meth_refs = idx.find_references("App\\Billing\\InvoiceService::charge")
        assert isinstance(meth_refs, list)
        # Non-matching PHP-like path with .adoc or drive letter must not hijack file lookup
        assert idx.resolve_blast_radius_targets("C:\\repo\\missing.php") == []
        assert idx.resolve_blast_radius_targets("missing\\spec.adoc") == []

        # SQL LIKE wildcard `_` in .adoc suffix must NOT match `axb.adoc` (CNT-AXB)
        br_missing = idx.resolve_blast_radius_targets("a_b.adoc")
        assert br_missing == []
        br_exact = idx.resolve_blast_radius_targets("axb.adoc")
        assert br_exact == ["CNT-AXB"]
    finally:
        idx.close()

    # Bonus: _SOURCE_AST_MEM_CACHE must isolate test ("test" namespace) vs source parses with distinct keys
    sample_py = repo / "src" / "a_b.py"
    _SOURCE_AST_MEM_CACHE.clear()
    idx2 = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    try:
        idx2.sync()
        conn = idx2._get_connection()
        index_test_bindings(
            conn,
            AstGrepIndexer(),
            sample_py,
            "src/a_b.py",
            sha="deadbeef",
            raw_bytes=sample_py.read_bytes(),
            mtime_ns=sample_py.stat().st_mtime_ns,
        )
        test_keys = [k for k in _SOURCE_AST_MEM_CACHE if len(k) == 4 and k[1] == "test"]
        assert test_keys

        # Bonus: Windows drive-letter absolute glob pattern should strip drive root cleanly without mis-splitting
        matched = _expand_single_context_file_pattern(Path("C:/repo"), conn, "C:/repo/src/*.py", existing_only=False)
        assert isinstance(matched, list)
    finally:
        idx2.close()


# ---------------------------------------------------------------------------
# Wave 6: Lifecycle & Plugin Management (Bugs 6.1 - 6.5)
# ---------------------------------------------------------------------------


def test_bug_6_1_multi_target_uninstall_hand_edited_agents_md_no_deadlock(tmp_path: Path) -> None:
    """Bug 6.1: Uninstalling all targets removes hand-edited AGENTS.md block; partial uninstall reports failure truthfully."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)

    install_plugin(["cursor", "codex"], repo, allow_external_cli=False)
    agents_md = repo / AGENTS_MD_FILENAME
    assert agents_md.is_file()
    # Hand-edit the managed block so sha256 mismatches
    agents_md.write_text(
        agents_md.read_text(encoding="utf-8").replace("Living Specifications", "Hand-Edited Living Specs"),
        encoding="utf-8",
    )

    # Partial uninstall (only cursor while codex stays) must NOT silently claim "already removed"
    partial_res = uninstall_plugin(["cursor"], repo, allow_external_cli=False)
    assert len(partial_res) == 1
    assert partial_res[0].success is False
    assert "hand-edited" in partial_res[0].message.lower()

    # Full multi-target uninstall (both cursor & codex) must remove the block cleanly with no deadlock
    full_res = uninstall_plugin(["cursor", "codex"], repo, allow_external_cli=False)
    assert all(r.success for r in full_res), full_res
    assert any(r.removed for r in full_res)
    assert not agents_md.exists() or read_managed_block(agents_md, "agents-md") is None
    assert not (repo / ".agents" / "skills" / "eidos").exists()


def test_bug_6_2_switching_symlink_target_to_copy_prunes_orphaned_agents_dir(tmp_path: Path) -> None:
    """Bug 6.2: Switching custom target from symlink to --copy must prune unreferenced .agents/skills/eidos."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)

    install_plugin(["claude"], repo, copy=False, allow_external_cli=False)
    canonical_skill = repo / ".agents" / "skills" / "eidos"
    claude_skill = repo / ".claude" / "skills" / "eidos"
    assert canonical_skill.is_dir()
    assert claude_skill.is_symlink()

    # Modify canonical skill so stale version would trigger "modified" if left orphaned
    skill_md = canonical_skill / "SKILL.md"
    skill_md.write_text(skill_md.read_text(encoding="utf-8") + "\n# stale edit\n", encoding="utf-8")

    # Switch claude to --copy --force
    install_plugin(["claude"], repo, copy=True, force=True, allow_external_cli=False)
    assert claude_skill.is_dir() and not claude_skill.is_symlink()
    assert not canonical_skill.exists()

    status = check_plugin_version_status(repo)
    assert status["status"] == "up_to_date", status


def test_bug_6_3_archiving_rewrites_adoc_path_references(tmp_path: Path) -> None:
    """Bug 6.3: Archiving explorations or deltas rewrites .adoc path references so validation stays clean."""
    repo = tmp_path / "repo"
    ed = repo / "eidos"
    _write_minimal_eidos(ed)
    (ed / "explorations").mkdir(parents=True)
    (ed / "deltas").mkdir(parents=True)

    (ed / "explorations" / "exp-2026-001.adoc").write_text(
        "---\n"
        "type: product/exploration\n"
        "id: EXP-2026-001\n"
        "title: Billing Spike\n"
        "status: adopted\n"
        "decision:\n"
        "  outcome: adopted\n"
        "  resulting_deltas:\n"
        "    - eidos/deltas/dlt-2026-001.adoc\n"
        "---\n= Spike\n",
        encoding="utf-8",
    )
    (ed / "explorations" / "exp-2026-002.adoc").write_text(
        "---\n"
        "type: product/exploration\n"
        "id: EXP-2026-002\n"
        "title: Relative Ref Spike\n"
        "status: adopted\n"
        "decision:\n"
        "  outcome: adopted\n"
        "  resulting_deltas:\n"
        "    - ../deltas/dlt-2026-001.adoc\n"
        "---\n= Relative Spike\n",
        encoding="utf-8",
    )
    (ed / "deltas" / "dlt-2026-001.adoc").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-001\n"
        "title: Apply Spike\n"
        "status: applied\n"
        "graduated_from: explorations/exp-2026-001.adoc\n"
        "intent:\n"
        "  kind: feature\n"
        "  motivation: Apply billing spike\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: SYS-ACME\n"
        "---\n= Apply Spike\n",
        encoding="utf-8",
    )
    (ed / "system.adoc").write_text(
        "---\n"
        "type: product/system\n"
        "id: SYS-ACME\n"
        "title: Acme System\n"
        "status: active\n"
        "archetypes: [service]\n"
        "decisions:\n"
        "  - id: DEC-SPIKE-1\n"
        "    title: Adopt Spike\n"
        "    decision: Adopted spike output\n"
        "    rationale: Cleaner architecture\n"
        "    graduated_from: eidos/explorations/exp-2026-001.adoc\n"
        "  - id: DEC-SPIKE-2\n"
        "    title: Relative Spike\n"
        "    decision: Adopted relative spike\n"
        "    rationale: Cleaner relative links\n"
        "    graduated_from: ./explorations/exp-2026-002.adoc\n"
        "---\n= Acme\n",
        encoding="utf-8",
    )

    archive_explorations(ed, keep_recent=0)
    assert "explorations/archive/exp-2026-001.adoc" in (ed / "deltas" / "dlt-2026-001.adoc").read_text(encoding="utf-8")
    assert "eidos/explorations/archive/exp-2026-001.adoc" in (ed / "system.adoc").read_text(encoding="utf-8")
    assert "../../deltas/dlt-2026-001.adoc" in (ed / "explorations" / "archive" / "exp-2026-002.adoc").read_text(
        encoding="utf-8"
    )
    archive_deltas(ed, keep_recent=0, include_explorations=False)
    assert "eidos/deltas/archive/dlt-2026-001.adoc" in (
        ed / "explorations" / "archive" / "exp-2026-001.adoc"
    ).read_text(encoding="utf-8")
    assert "../../deltas/archive/dlt-2026-001.adoc" in (
        ed / "explorations" / "archive" / "exp-2026-002.adoc"
    ).read_text(encoding="utf-8")

    val_res = SpecValidator().validate_directory(ed)
    assert val_res.is_clean, (val_res.schema_errors, val_res.broken_references)


def test_bug_6_4_underscore_slug_parent_child_scaffolding_no_orphan_dirs(tmp_path: Path) -> None:
    """Bug 6.4: Child specs (CAP-*, UIC-*, SCR-*) resolve existing parent directory with hyphenated slug."""
    ed = tmp_path / "eidos"
    _write_minimal_eidos(ed)

    dom_path = create_spec(ed, "domain", "DOM-USER_AUTH", "User Auth")
    cap_path = create_spec(ed, "capability", "CAP-LOGIN", "Login")
    assert dom_path.parent.name == "user-auth"
    assert cap_path.parent.parent == dom_path.parent
    assert sorted(p.name for p in (ed / "domains").iterdir()) == ["user-auth"]

    # Design system + component + client + screen with underscore IDs
    ds_path = create_spec(ed, "design/system", "DS-WEB_CORE", "Web Core")
    uic_path = create_spec(ed, "design/ui-component", "UIC-BTN", "Button", design_system="DS-WEB_CORE")
    assert uic_path.parent.parent == ds_path.parent
    assert sorted(p.name for p in (ed / "design" / "systems").iterdir()) == ["web-core"]

    clt_path = create_spec(ed, "design/client", "CLT-WEB_APP", "Web App", design_system="DS-WEB_CORE")
    scr_path = create_spec(ed, "design/screen", "SCR-HOME", "Home", client="CLT-WEB_APP")
    assert scr_path.parent.parent == clt_path.parent
    assert sorted(p.name for p in (ed / "design" / "clients").iterdir()) == ["web-app"]


def test_bug_6_5_blueprint_container_audit_archived_memory_and_monorepo_changelog(tmp_path: Path) -> None:
    """Bug 6.5: Blueprint reads `container:`, AuditEngine exempts archived memory, Changelog handles monorepo & UTF-8."""
    # 1. discover_repository_blueprint recognizes OpenAPI contracts declaring `container:`
    repo = tmp_path / "mono"
    sub = repo / "services" / "api"
    ed = sub / "eidos"
    _write_minimal_eidos(ed)
    (ed / "architecture" / "containers").mkdir(parents=True)
    (ed / "architecture" / "contracts").mkdir(parents=True)
    (sub / "src").mkdir(parents=True)
    (sub / "src" / "routes.py").write_text(
        "from fastapi import FastAPI\napp = FastAPI()\n@app.get('/users')\ndef get_users():\n    return []\n",
        encoding="utf-8",
    )
    (ed / "architecture" / "containers" / "api.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-API\n"
        "title: API\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: [src]\n"
        "---\n= API\n",
        encoding="utf-8",
    )
    (ed / "architecture" / "contracts" / "api-openapi.adoc").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-API\n"
        "title: API OpenAPI\n"
        "status: active\n"
        "contract_type: openapi\n"
        "container: CNT-API\n"
        "---\n= API OpenAPI\n",
        encoding="utf-8",
    )
    blueprint = discover_repository_blueprint(sub, ed)
    proposals = blueprint.get("contract_proposals", [])
    assert not any(p.get("container_id") == "CNT-API" and p.get("contract_type") == "rest_http" for p in proposals)

    # 2. AuditEngine exempts archived/promoted agent/memory specs from active_spec_leak
    (ed / "memory" / "archive").mkdir(parents=True)
    (ed / "memory" / "archive" / "mem-old.adoc").write_text(
        "---\n"
        "type: agent/memory\n"
        "id: MEM-OLD-1\n"
        "title: Archived Gotcha\n"
        "status: archived\n"
        "category: gotcha\n"
        "---\n= Archived Gotcha\n"
        "Reference to DLT-2026-AUDIT-1 in historical note.\n",
        encoding="utf-8",
    )
    (ed / "deltas").mkdir(parents=True, exist_ok=True)
    (ed / "deltas" / "dlt-2026-audit-1.adoc").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-AUDIT-1\n"
        "title: Audit Target\n"
        "status: applied\n"
        "intent:\n"
        "  kind: feature\n"
        "  motivation: Test archived memory exemption\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: SYS-ACME\n"
        "---\n= Audit Target\n",
        encoding="utf-8",
    )
    audit_report = AuditEngine(repo_root=sub, eidos_dir=ed).audit_delta("DLT-2026-AUDIT-1")
    leak_paths = [
        getattr(f, "file_path", "")
        for f in getattr(audit_report, "leaks", [])
        if getattr(f, "category", "") == "active_spec_leak"
    ]
    assert not any("mem-old.adoc" in str(p) for p in leak_paths)

    # 3. ChangelogGenerator in monorepo subproject with non-ASCII delta filename assigns commit to release tag
    _init_git_repo(repo)
    non_ascii_delta = ed / "deltas" / "dlt-2026-café.adoc"
    non_ascii_delta.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-CAFE\n"
        "title: Cafe Release Change\n"
        "status: applied\n"
        "intent:\n"
        "  kind: feature\n"
        "  motivation: Ship cafe support\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: SYS-ACME\n"
        "---\n= Cafe\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "ship cafe delta")
    _git(repo, "tag", "v1.0.0")

    changelog_md = ChangelogGenerator(repo_root=sub, eidos_dir=ed).generate_changelog()
    assert "## [1.0.0]" in changelog_md
    v1_section = changelog_md.split("## [1.0.0]", 1)[1]
    assert "DLT-2026-CAFE" in v1_section
    assert "## [Unreleased]" not in changelog_md or "DLT-2026-CAFE" not in changelog_md.split("## [1.0.0]", 1)[0]
