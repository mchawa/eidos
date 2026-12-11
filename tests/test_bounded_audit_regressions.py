"""Comprehensive regression tests for all 27 real bugs from the bounded 2-scope audit."""

from __future__ import annotations

import os
import subprocess as sp
from pathlib import Path
from unittest.mock import patch

import pytest

from eidos.core.index.ast.preprocess import CodeSymbol
from eidos.core.index.ast.signatures import _extract_header_signature
from eidos.core.index.ast.visibility import (
    _extract_signature_modifiers_ast,
    _is_component_surface_symbol,
    _is_public_symbol,
)
from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.index.graph.traversal import (
    _extract_symbol_query_targets,
    execute_k_hop_traversal,
    resolve_blast_radius_targets,
)
from eidos.core.index.sync.code_graph import (
    _CodeOwnershipResolver,
    _find_import_line,
    _resolve_php_import_files,
    discover_php_composer_context,
    resolve_import_target_file,
)
from eidos.core.lifecycle.delta_verifier import verify_delta_mutations
from eidos.core.spec.contracts.dsl_parsers import parse_sql_ddl_declarations
from eidos.core.spec.parser import safe_load_yaml
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.config import init_config_file
from eidos.plugin.installer import (
    AGENTS_MD_FILENAME,
    PluginInstallTarget,
    _canonical_matches_bundle,
    _has_local_skill_modifications,
    _install_linked_or_copied_skill,
    _maybe_run_external_skills_install,
    _remove_project_aider_conf,
    _update_project_aider_conf,
    install_plugin,
    locate_plugin_bundle,
    project_claude_import_block,
    uninstall_plugin,
)
from eidos.vcs.drift import detect_drift
from eidos.vcs.snapshot import _canonicalize_delta_target, _find_delta_apply_commit


def _git_env() -> dict[str, str]:
    return {
        **os.environ,
        "GIT_AUTHOR_NAME": "Audit Test",
        "GIT_AUTHOR_EMAIL": "audit@example.com",
        "GIT_COMMITTER_NAME": "Audit Test",
        "GIT_COMMITTER_EMAIL": "audit@example.com",
    }


def _git(repo: Path, *args: str) -> str:
    res = sp.run(["git", *args], cwd=repo, env=_git_env(), check=True, capture_output=True, text=True)
    return res.stdout.strip()


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _init_min_eidos(eidos_dir: Path, title: str = "Audit Repo") -> None:
    _write(
        eidos_dir / "system.adoc",
        f"---\ntype: product/system\nid: SYS-AUDIT\ntitle: {title}\nstatus: active\narchetypes:\n  - service\n---\n= {title}\n",
    )
    _write(
        eidos_dir / "domains" / "core" / "domain.adoc",
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core\nclassification: core\nstatus: active\n---\n= Core\n",
    )


def _init_git_repo(repo: Path) -> None:
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Audit Test")
    _git(repo, "config", "user.email", "audit@example.com")


# ===========================================================================
# Scope 1 - Bugs #1-#7 + spaced JSONB subscript
# ===========================================================================


def test_bug01_apply_commit_found_across_merge_and_archive_rename(tmp_path: Path) -> None:
    """Bug #1: _find_delta_apply_commit locates the original apply commit across merge + archive rename."""
    repo = tmp_path / "merge_archive_repo"
    ed = repo / "eidos"
    _init_min_eidos(ed)
    _write(
        ed / "architecture" / "containers" / "api.adoc",
        "---\ntype: tech/container\nid: CNT-API\ntitle: API\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/api.py\n---\n= API\n",
    )
    _write(repo / "src" / "api.py", "def handle() -> int:\n    return 1\n")
    _init_git_repo(repo)
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")
    base_sha = _git(repo, "rev-parse", "HEAD")

    # Feature branch applies DLT-2026-801
    _git(repo, "checkout", "-b", "feat-delta")
    dlt_live = ed / "deltas" / "dlt-2026-801-merge.adoc"
    _write(
        dlt_live,
        "---\ntype: delta/mutation\nid: DLT-2026-801-MERGE\ntitle: Add helper\nstatus: applied\n"
        "mutations:\n  - operation: modify\n    target: CNT-API\n"
        "    expect:\n      body:\n        contains: helper_v1\n---\n= DLT\n",
    )
    _write(
        ed / "architecture" / "containers" / "api.adoc",
        "---\ntype: tech/container\nid: CNT-API\ntitle: API\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/api.py\n---\n= API\n\nhelper_v1\n",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "apply delta on feature branch")
    apply_sha = _git(repo, "rev-parse", "HEAD")

    # Merge feature branch into main (non-fast-forward)
    _git(repo, "checkout", "main")
    _write(repo / "README.md", "# Audit\n")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "main diverge")
    _git(repo, "merge", "--no-ff", "feat-delta", "-m", "merge feat-delta")

    # Archive delta via git mv and touch another file
    archived = ed / "deltas" / "archive" / "dlt-2026-801-merge.adoc"
    archived.parent.mkdir(parents=True, exist_ok=True)
    _git(repo, "mv", "eidos/deltas/dlt-2026-801-merge.adoc", "eidos/deltas/archive/dlt-2026-801-merge.adoc")
    _git(repo, "commit", "-m", "archive delta")
    head_sha = _git(repo, "rev-parse", "HEAD")

    rev_list = _git(repo, "rev-list", f"{base_sha}..{head_sha}").splitlines()
    commit_order = {sha: idx for idx, sha in enumerate(reversed(rev_list))}
    found = _find_delta_apply_commit(
        repo,
        base_sha,
        head_sha,
        "eidos/deltas/archive/dlt-2026-801-merge.adoc",
        commit_order,
        delta_id="DLT-2026-801-MERGE",
    )
    assert found == (apply_sha, "eidos/deltas/dlt-2026-801-merge.adoc")


def test_bug02_target_superseded_by_path_removal_for_id_and_inline_invariant(tmp_path: Path) -> None:
    """Bug #2: DLT-2 removing a component spec by path supersedes DLT-1 mutations targeting its ID and inline invariant."""
    repo = tmp_path / "path_supersede_repo"
    ed = repo / "eidos"
    _init_min_eidos(ed)
    _write(
        ed / "architecture" / "containers" / "core.adoc",
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\n"
        "container_type: library\nruntime: Python\nsource_path: src/core.py\n---\n= Core\n",
    )
    _write(repo / "src" / "core.py", "def core_fn() -> int:\n    return 1\n")
    _init_git_repo(repo)
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    base_sha = _git(repo, "rev-parse", "HEAD")

    inv_id = f"{'INV'}-LEGACY-PATH-REMOVE"
    # Commit 1: DLT-1 adds CMP-LEGACY + inline invariant in eidos/architecture/components/legacy.adoc
    _write(repo / "src" / "legacy.py", "def legacy_fn() -> int:\n    return 1\n")
    _write(
        repo / "tests" / "test_legacy.py",
        f"def test_legacy_inv() -> None:\n    assert '{inv_id}'\n",
    )
    _write(
        ed / "architecture" / "components" / "legacy.adoc",
        "---\ntype: tech/component\nid: CMP-LEGACY\ntitle: Legacy\nstatus: active\n"
        "container: CNT-CORE\nsource_path: src/legacy.py\n"
        f"invariants:\n  - id: {inv_id}\n    rule: Legacy rule holds.\n"
        "    test_binding: tests/test_legacy.py::test_legacy_inv\n---\n= Legacy\n",
    )
    _write(
        ed / "deltas" / "dlt-2026-802-add-legacy.adoc",
        "---\ntype: delta/mutation\nid: DLT-2026-802-ADD-LEGACY\ntitle: Add legacy\nstatus: applied\n"
        "mutations:\n"
        "  - operation: add\n    target: CMP-LEGACY\n"
        f"  - operation: add\n    target: {inv_id}\n---\n= Add Legacy\n",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "add legacy component and invariant")

    # Commit 2: DLT-2 removes eidos/architecture/components/legacy.adoc BY PATH (not by ID)
    (ed / "architecture" / "components" / "legacy.adoc").unlink()
    (repo / "src" / "legacy.py").unlink()
    (repo / "tests" / "test_legacy.py").unlink()
    _write(
        ed / "deltas" / "dlt-2026-803-remove-legacy-by-path.adoc",
        "---\ntype: delta/mutation\nid: DLT-2026-803-REMOVE-LEGACY\ntitle: Remove legacy\nstatus: applied\n"
        "mutations:\n"
        "  - operation: remove\n    target: eidos/architecture/components/legacy.adoc\n---\n= Remove Legacy\n",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "remove legacy by path")

    report = detect_drift(repo, base_ref=base_sha, head_ref="HEAD", eidos_dir=ed)
    assert not report.drift_detected, (
        report.drift_reasons,
        report.validation_report.schema_errors if report.validation_report else None,
    )


def test_bug03_canonicalize_delta_target_relative_and_eidos_prefixed_dotdot() -> None:
    """Bug #3: _canonicalize_delta_target only joins ./ and ../ against delta dir; eidos/.. collapses cleanly."""
    assert (
        _canonicalize_delta_target(
            "../architecture/components/foo.adoc",
            {},
            "eidos",
            delta_rel="eidos/deltas/dlt-1.adoc",
        )
        == "architecture/components/foo.adoc"
    )
    assert (
        _canonicalize_delta_target(
            "../../architecture/components/foo.adoc",
            {},
            "eidos",
            delta_rel="eidos/deltas/archive/dlt-1.adoc",
        )
        == "architecture/components/foo.adoc"
    )
    assert (
        _canonicalize_delta_target(
            "eidos/architecture/containers/../components/foo.adoc",
            {},
            "eidos",
            delta_rel="eidos/deltas/dlt-1.adoc",
        )
        == "architecture/components/foo.adoc"
    )
    assert (
        _canonicalize_delta_target(
            "architecture/containers/../components/foo.adoc",
            {},
            "eidos",
            delta_rel="eidos/deltas/dlt-1.adoc",
        )
        == "architecture/components/foo.adoc"
    )
    assert (
        _canonicalize_delta_target(
            "CMP-FOO",
            {},
            "eidos",
            delta_rel="eidos/deltas/dlt-1.adoc",
        )
        == "CMP-FOO"
    )


def test_bug04_diamond_merge_preserves_head_passing_mutation_on_partial_supersession(tmp_path: Path) -> None:
    """Bug #4: HEAD-passing mutations on a partially-superseded delta keep verified_at_head=True across diamond merges."""
    repo = tmp_path / "diamond_partial_repo"
    ed = repo / "eidos"
    _init_min_eidos(ed)
    _write(
        ed / "architecture" / "containers" / "svc.adoc",
        "---\ntype: tech/container\nid: CNT-SVC\ntitle: Svc\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src\n---\n= Svc\n",
    )
    _write(
        ed / "architecture" / "components" / "alpha.adoc",
        "---\ntype: tech/component\nid: CMP-ALPHA\ntitle: Alpha\nstatus: active\n"
        "container: CNT-SVC\nsource_path: src/alpha.py\n---\n= Alpha\n",
    )
    _write(
        ed / "architecture" / "components" / "beta.adoc",
        "---\ntype: tech/component\nid: CMP-BETA\ntitle: Beta\nstatus: active\n"
        "container: CNT-SVC\nsource_path: src/beta.py\n---\n= Beta\n",
    )
    _write(repo / "src" / "alpha.py", "def alpha_v0() -> int:\n    return 0\n")
    _write(repo / "src" / "beta.py", "def beta_v0() -> int:\n    return 0\n")
    _init_git_repo(repo)
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    base_sha = _git(repo, "rev-parse", "HEAD")

    # Branch A: DLT-1 modifies both CMP-ALPHA and CMP-BETA
    _git(repo, "checkout", "-b", "branch-a")
    _write(
        ed / "architecture" / "components" / "alpha.adoc",
        "---\ntype: tech/component\nid: CMP-ALPHA\ntitle: Alpha\nstatus: active\n"
        "container: CNT-SVC\nsource_path: src/alpha.py\n---\n= Alpha\n\nalpha_v1\n",
    )
    _write(
        ed / "architecture" / "components" / "beta.adoc",
        "---\ntype: tech/component\nid: CMP-BETA\ntitle: Beta\nstatus: active\n"
        "container: CNT-SVC\nsource_path: src/beta.py\n---\n= Beta\n\nbeta_v1\n",
    )
    _write(
        ed / "deltas" / "dlt-2026-804-both.adoc",
        "---\ntype: delta/mutation\nid: DLT-2026-804-BOTH\ntitle: Update both\nstatus: applied\n"
        "mutations:\n"
        "  - operation: modify\n    target: CMP-ALPHA\n    expect:\n      body:\n        contains: alpha_v1\n"
        "  - operation: modify\n    target: CMP-BETA\n    expect:\n      body:\n        contains: beta_v1\n"
        "---\n= Both\n",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "dlt-1 modifies alpha and beta")

    # Still on branch-a: DLT-2 supersedes ONLY CMP-ALPHA (replaces alpha_v1 with alpha_v2); beta_v1 still passes at HEAD
    _write(
        ed / "architecture" / "components" / "alpha.adoc",
        "---\ntype: tech/component\nid: CMP-ALPHA\ntitle: Alpha\nstatus: active\n"
        "container: CNT-SVC\nsource_path: src/alpha.py\n---\n= Alpha\n\nalpha_v2\n",
    )
    _write(
        ed / "deltas" / "dlt-2026-805-alpha-v2.adoc",
        "---\ntype: delta/mutation\nid: DLT-2026-805-ALPHA-V2\ntitle: Update alpha v2\nstatus: applied\n"
        "mutations:\n"
        "  - operation: modify\n    target: CMP-ALPHA\n    expect:\n      body:\n        contains: alpha_v2\n"
        "---\n= Alpha v2\n",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "dlt-2 supersedes alpha")

    # Side branch B (diamond sibling): independent change to CMP-BETA superseded on merge
    _git(repo, "checkout", "main")
    _git(repo, "checkout", "-b", "branch-b")
    _write(
        ed / "architecture" / "components" / "beta.adoc",
        "---\ntype: tech/component\nid: CMP-BETA\ntitle: Beta\nstatus: active\n"
        "container: CNT-SVC\nsource_path: src/beta.py\n---\n= Beta\n\nbeta_side\n",
    )
    _write(
        ed / "deltas" / "dlt-2026-806-beta-side.adoc",
        "---\ntype: delta/mutation\nid: DLT-2026-806-BETA-SIDE\ntitle: Beta side\nstatus: applied\n"
        "mutations:\n"
        "  - operation: modify\n    target: CMP-BETA\n    expect:\n      body:\n        contains: beta_side\n"
        "---\n= Beta side\n",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "dlt-3 side beta")

    # Merge branch-a and branch-b onto main resolving beta.adoc to beta_v1 (so DLT-1's beta_v1 passes at HEAD and supersedes DLT-3)
    _git(repo, "checkout", "main")
    _git(repo, "merge", "--no-ff", "branch-b", "-m", "merge branch-b")
    merge_proc = sp.run(
        ["git", "merge", "--no-ff", "branch-a", "-m", "merge branch-a"],
        cwd=repo,
        env=_git_env(),
        capture_output=True,
        text=True,
    )
    if merge_proc.returncode != 0:
        _write(
            ed / "architecture" / "components" / "beta.adoc",
            "---\ntype: tech/component\nid: CMP-BETA\ntitle: Beta\nstatus: active\n"
            "container: CNT-SVC\nsource_path: src/beta.py\n---\n= Beta\n\nbeta_v1\n",
        )
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "merge branch-a keeping beta_v1")

    report = detect_drift(repo, base_ref=base_sha, head_ref="HEAD", eidos_dir=ed)
    assert not report.drift_detected, (
        report.drift_reasons,
        report.validation_report.schema_errors if report.validation_report else None,
    )


def test_bug05_visibility_unwrap_rust_attrs_ts_decorators_cpp_templates_and_extern_c() -> None:
    """Bug #5: _unwrap_probe_decl unwraps Rust attributes, TS decorators, C++ template, and extern 'C'."""
    assert "pub" in _extract_signature_modifiers_ast("#[inline]\npub fn fast() -> i32", ".rs")
    assert "pub" not in _extract_signature_modifiers_ast("#[inline]\nfn hidden() -> i32", ".rs")
    assert "pub" in _extract_signature_modifiers_ast("#[derive(Debug)]\npub struct Model", ".rs")

    assert "private" in _extract_signature_modifiers_ast("@Memoize()\nprivate secret(): void", ".ts")
    assert "protected" in _extract_signature_modifiers_ast("@Memoize()\nprotected guarded(): void", ".ts")
    assert "public" in _extract_signature_modifiers_ast("@Memoize()\npublic openApi(): void", ".ts")

    assert "static" in _extract_signature_modifiers_ast("template<typename T>\nstatic void helper(T x)", ".cpp")
    assert "static" not in _extract_signature_modifiers_ast('extern "C" void exported_c_api()', ".cpp")
    assert "static" in _extract_signature_modifiers_ast('extern "C" { static void internal_c(); }', ".cpp")

    ts_priv = CodeSymbol(
        "secret", "method", "svc.ts", 1, 1, parent_symbol="Svc", signature="@Memoize()\nprivate secret()"
    )
    ts_pub = CodeSymbol(
        "openApi", "method", "svc.ts", 2, 2, parent_symbol="Svc", signature="@Memoize()\npublic openApi()"
    )
    assert _is_public_symbol(ts_priv) is False
    assert _is_component_surface_symbol(ts_priv) is False
    assert _is_public_symbol(ts_pub) is True


def test_bug06_signatures_decorated_ts_member_wrapped_fallback() -> None:
    """Bug #6: _extract_header_signature preserves decorators AND member header on decorated TS methods."""
    sig = _extract_header_signature(
        "@Memoize()\nprivate compute(x: number): number {\n    return x * 2;\n}",
        lang="typescript",
    )
    assert "@Memoize()" in sig
    assert "private compute(x: number): number" in sig
    assert "return x * 2" not in sig


def test_bug07_sql_go_batch_newline_privilege_and_spaced_jsonb_subscript() -> None:
    """Bug #7 + spaced JSONB: T-SQL GO batch, semicolon-less newline GRANT/CREATE, and spaced JSONB subscripts."""
    sql_go = "GRANT SELECT ON dbo.legacy TO app_role\nGO\nCREATE TABLE dbo.orders (id INT PRIMARY KEY);\n"
    decls_go = {name for name, _parts in parse_sql_ddl_declarations(sql_go)}
    assert "dbo.orders" in decls_go

    sql_nl = "GRANT SELECT ON dbo.legacy TO app_role\nCREATE VIEW dbo.v_orders AS SELECT id FROM dbo.orders;\n"
    decls_nl = {name for name, _parts in parse_sql_ddl_declarations(sql_nl)}
    assert "dbo.v_orders" in decls_nl

    sql_jsonb = (
        "CREATE TABLE events (id INT, payload JSONB);\n"
        "CREATE VIEW v_payload_tag AS SELECT payload[ 'a]b' ] AS tag FROM events;\n"
        "CREATE TABLE audit_log (id INT);\n"
    )
    decls_jsonb = {name for name, _parts in parse_sql_ddl_declarations(sql_jsonb)}
    assert "events" in decls_jsonb
    assert "v_payload_tag" in decls_jsonb
    assert "audit_log" in decls_jsonb


# ===========================================================================
# Scope 2 - Bugs #8-#16 (`delta_verifier`, `surface_validator`, `config`)
# ===========================================================================


def test_bug08_delta_verifier_scalar_actual_vs_list_expectation(tmp_path: Path) -> None:
    """Bug #8: _evaluate_declarative_postcondition handles scalar actual vs list expectation symmetrically."""
    ed = tmp_path / "eidos"
    _init_min_eidos(ed)
    _write(
        ed / "architecture" / "containers" / "api.adoc",
        "---\ntype: tech/container\nid: CNT-API\ntitle: API\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/foo.py\n"
        "description: Handles incoming payment webhooks reliably.\n---\n= API\n",
    )

    # 1. Exact single-item list matches scalar string
    dlt_ok = _write(
        ed / "deltas" / "dlt-2026-810-ok.adoc",
        "---\ntype: delta/mutation\nid: DLT-2026-810-OK\ntitle: Ok\nstatus: applied\n"
        "mutations:\n  - operation: modify\n    target: CNT-API\n"
        "    expect:\n      frontmatter:\n        source_path: ['src/foo.py']\n"
        "        description: ['payment webhooks']\n---\n= Ok\n",
    )
    ok, msg, _ = verify_delta_mutations(ed, str(dlt_ok))
    assert ok is True, msg

    # 2. Multi-item list missing second item fails cleanly
    dlt_miss = _write(
        ed / "deltas" / "dlt-2026-811-miss.adoc",
        "---\ntype: delta/mutation\nid: DLT-2026-811-MISS\ntitle: Miss\nstatus: applied\n"
        "mutations:\n  - operation: modify\n    target: CNT-API\n"
        "    expect:\n      frontmatter:\n        source_path: ['src/foo.py', 'src/bar.py']\n---\n= Miss\n",
    )
    ok_miss, _msg_miss, rep_miss = verify_delta_mutations(ed, str(dlt_miss))
    assert ok_miss is False
    assert rep_miss is not None and any("src/bar.py" in (m.failure_reason or "") for m in rep_miss.mutations)

    # 3. Empty list expectation must NOT match a non-empty scalar string
    dlt_empty = _write(
        ed / "deltas" / "dlt-2026-812-empty.adoc",
        "---\ntype: delta/mutation\nid: DLT-2026-812-EMPTY\ntitle: Empty\nstatus: applied\n"
        "mutations:\n  - operation: modify\n    target: CNT-API\n"
        "    expect:\n      frontmatter:\n        source_path: []\n---\n= Empty\n",
    )
    ok_empty, _, _ = verify_delta_mutations(ed, str(dlt_empty))
    assert ok_empty is False


def test_bug09_delta_verifier_duplicate_decision_under_expect_custom(tmp_path: Path) -> None:
    """Bug #9: _extract_expected_decision_ids inspects expect.frontmatter.custom to block DUPLICATE_DECISION bypass."""
    ed = tmp_path / "eidos"
    _init_min_eidos(ed)
    _write(
        ed / "architecture" / "containers" / "api.adoc",
        "---\ntype: tech/container\nid: CNT-API\ntitle: API\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/foo.py\n"
        "decisions:\n  - id: DEC-CUSTOM-DUP\n    title: Dup\n    decision: Yes\n    rationale: Test\n"
        "  - id: DEC-CUSTOM-LIST\n    title: List\n    decision: Yes\n    rationale: Test\n---\n= API\n",
    )

    # 1. Bypass attempt via custom["decisions.id"] string
    dlt_str = _write(
        ed / "deltas" / "dlt-2026-813-custom-str.adoc",
        "---\ntype: delta/mutation\nid: DLT-2026-813-CUSTOM-STR\ntitle: Dup str\nstatus: applied\n"
        "decisions:\n  - id: DEC-CUSTOM-DUP\n    title: Dup\n    decision: Yes\n    rationale: Test\n"
        "mutations:\n  - operation: modify\n    target: CNT-API\n"
        "    expect:\n      frontmatter:\n        custom:\n          decisions.id: DEC-CUSTOM-DUP\n---\n= Dup\n",
    )
    ok_str, _, rep_str = verify_delta_mutations(ed, str(dlt_str))
    assert ok_str is False
    assert rep_str is not None and rep_str.mutations[0].status == "DUPLICATE_DECISION"

    # 2. Bypass attempt via custom["decisions.id"] list
    dlt_lst = _write(
        ed / "deltas" / "dlt-2026-814-custom-list.adoc",
        "---\ntype: delta/mutation\nid: DLT-2026-814-CUSTOM-LIST\ntitle: Dup list\nstatus: applied\n"
        "decisions:\n  - id: DEC-CUSTOM-LIST\n    title: List\n    decision: Yes\n    rationale: Test\n"
        "mutations:\n  - operation: modify\n    target: CNT-API\n"
        "    expect:\n      frontmatter:\n        custom:\n          decisions.id:\n            - DEC-CUSTOM-LIST\n---\n= Dup\n",
    )
    ok_lst, _, rep_lst = verify_delta_mutations(ed, str(dlt_lst))
    assert ok_lst is False
    assert rep_lst is not None and rep_lst.mutations[0].status == "DUPLICATE_DECISION"


def test_bug10_surface_validator_blocks_walked_escaping_and_cyclic_symlinks(tmp_path: Path) -> None:
    """Bug #10: PublicSurfaceValidator blocks escaping, dangling, and cyclic symlinks inside walked directories."""
    outside = tmp_path / "outside"
    _write(outside / "secret.py", "def secret_leaked_symbol() -> int:\n    return 42\n")
    _write(outside / "subdir" / "more.py", "def subdir_leaked_symbol() -> int:\n    return 7\n")

    repo = tmp_path / "repo"
    ed = repo / "eidos"
    _init_min_eidos(ed)
    _write(repo / "src" / "service.py", "def real_api() -> int:\n    return 1\n")
    (repo / "src" / "escape.py").symlink_to(outside / "secret.py")
    (repo / "src" / "ext_dir").symlink_to(outside / "subdir", target_is_directory=True)
    (repo / "src" / "dangling.py").symlink_to(repo / "src" / "nonexistent.py")
    (repo / "src" / "loop_a.py").symlink_to(repo / "src" / "loop_b.py")
    (repo / "src" / "loop_b.py").symlink_to(repo / "src" / "loop_a.py")

    _write(
        ed / "architecture" / "containers" / "svc.adoc",
        "---\ntype: tech/container\nid: CNT-SVC\ntitle: Svc\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src\n---\n= Svc\n\n"
        "== Public Surface\n* `real_api()`\n* `secret_leaked_symbol()`\n* `subdir_leaked_symbol()`\n",
    )
    report = SpecValidator().validate_directory(ed)
    assert any("secret_leaked_symbol" in err for err in report.broken_references)
    assert any("subdir_leaked_symbol" in err for err in report.broken_references)
    assert not any("real_api" in err for err in report.broken_references)

    # Also verify direct helper calls without allowed_roots and cyclic symlinks in import-link / overlap checks
    from eidos.core.spec.surface_validator import PublicSurfaceValidator

    walked = PublicSurfaceValidator._iter_public_surface_code_files(repo / "src")
    assert all(p.name == "service.py" for p in walked)
    assert (
        PublicSurfaceValidator._has_intra_component_import_link(
            [repo / "src" / "loop_a.py", repo / "src" / "service.py"],
            [repo / "src" / "loop_b.py"],
            repo,
        )
        is False
    )


def test_bug11_12_13_php_public_surface_inheritance_dotted_and_prose(tmp_path: Path) -> None:
    """Bugs #11, #12, #13: PHP-only bogus dotted refs caught, inherited PHP public methods pass, namespaced prose clean."""
    repo = tmp_path / "php_repo"
    ed = repo / "eidos"
    _init_min_eidos(ed)
    _write(
        repo / "src" / "Billing" / "CoreBase.php",
        "<?php\nnamespace App\\Core;\nclass AuditBase {\n"
        "    public function audit(): void {}\n"
        "    private function internalSecret(): void {}\n"
        "}\n",
    )
    _write(
        repo / "src" / "Billing" / "Services.php",
        "<?php\nnamespace App\\Billing;\nuse App\\Core\\AuditBase as CoreBase;\nuse App\\Core;\n"
        "class BaseService extends CoreBase {\n"
        "    public function charge(): void {}\n"
        "    protected function guardCheck(): void {}\n"
        "}\n"
        "class AbsChild extends \\App\\Core\\AuditBase {}\n"
        "class AliasPrefixChild extends Core\\AuditBase {}\n"
        "class StripeService extends BaseService {\n"
        "    public function refund(): void {}\n"
        "}\n",
    )
    _write(
        repo / "src" / "Billing" / "GlobalPhp.php",
        "<?php\nclass GlobalBase { public function ping(): void {} }\nclass GlobalChild extends GlobalBase {}\n",
    )
    _write(
        repo / "src" / "Multi" / "Multi.php",
        "<?php\n"
        "namespace Alpha { class BaseA { public function alphaOnly(): void {} } class Worker extends BaseA {} }\n"
        "namespace Beta { class BaseB { public function betaOnly(): void {} } class Worker extends BaseB {} }\n",
    )
    _write(
        ed / "architecture" / "containers" / "billing.adoc",
        "---\ntype: tech/container\nid: CNT-BILLING\ntitle: Billing\nstatus: active\n"
        "container_type: service\nruntime: PHP 8.4\nsource_path: src/Billing\n---\n= Billing\n\n"
        "Calls `BaseService::charge()` and `StripeService::charge()` and `StripeService::audit()`.\n\n"
        "== Public Surface\n"
        "* `App\\Billing\\StripeService::charge()`\n"
        "* `StripeService::audit()`\n"
        "* `AbsChild::audit()`\n"
        "* `AliasPrefixChild::audit()`\n"
        "* `GlobalChild::ping()`\n"
        "* `StripeService::refund()`\n",
    )
    # 1. Valid inherited PHP Public Surface + short namespaced PHP prose -> completely clean!
    rep_ok = SpecValidator().validate_directory(ed)
    assert rep_ok.is_clean, (rep_ok.schema_errors, rep_ok.broken_references)
    assert not any("Prose symbol drift" in w for w in rep_ok.warnings), rep_ok.warnings

    # 2. Bogus dotted reference (Bug #11), private inherited method, missing method, and bogus prose member MUST be flagged!
    _write(
        ed / "architecture" / "containers" / "billing.adoc",
        "---\ntype: tech/container\nid: CNT-BILLING\ntitle: Billing\nstatus: active\n"
        "container_type: service\nruntime: PHP 8.4\nsource_path: src/Billing\n---\n= Billing\n\n"
        "Calls `BaseService::bogusProseCall()`.\n\n"
        "== Public Surface\n"
        "* `StripeService.completelyFakeMethod()`\n"
        "* `StripeService::internalSecret()`\n"
        "* `StripeService::nonExistentMethod()`\n",
    )
    rep_bad = SpecValidator().validate_directory(ed)
    assert any("StripeService.completelyFakeMethod" in e for e in rep_bad.broken_references)
    assert any("StripeService::internalSecret" in e for e in rep_bad.broken_references)
    assert any("StripeService::nonExistentMethod" in e for e in rep_bad.broken_references)
    assert any("BaseService.bogusProseCall()" in w for w in rep_bad.warnings)

    # 3. Braced multi-namespace isolation: Alpha\Worker inherits alphaOnly(), NOT betaOnly(), and Worker::/Worker. is ambiguous!
    _write(
        repo / "src" / "Multi" / "AmbigMethod.php",
        "<?php\n"
        "namespace Alpha { class Dup { public function run(): void {} } }\n"
        "namespace Beta { class Dup { public function run(): void {} } }\n",
    )
    _write(
        ed / "architecture" / "containers" / "multi.adoc",
        "---\ntype: tech/container\nid: CNT-MULTI\ntitle: Multi\nstatus: active\n"
        "container_type: service\nruntime: PHP 8.4\nsource_path: src/Multi\n---\n= Multi\n\n"
        "== Public Surface\n"
        "* `Alpha\\Worker::alphaOnly()`\n"
        "* `Alpha\\Worker::betaOnly()`\n"
        "* `Worker::alphaOnly()`\n"
        "* `Dup.run()`\n",
    )
    rep_multi = SpecValidator().validate_directory(ed)
    assert not any("Alpha\\Worker::alphaOnly" in e for e in rep_multi.broken_references)
    assert any("Alpha\\Worker::betaOnly" in e for e in rep_multi.broken_references)
    assert any("Worker::alphaOnly" in e for e in rep_multi.broken_references)
    assert any("Dup.run" in e and "ambiguous" in e for e in rep_multi.broken_references)


def test_bug14_15_16_init_config_file_symlink_dotdot_ambient_stop_and_missing_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bugs #14, #15, #16: init_config_file blocks symlink/.., allows symlinked $TMPDIR, and survives missing HOME."""
    # Bug #14: symlink/.. escape is rejected even though raw_dir.is_symlink() is False
    outside = tmp_path / "outside"
    (outside / "sub").mkdir(parents=True)
    (outside / "eidos").mkdir(parents=True)
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "link_sub").symlink_to(outside / "sub", target_is_directory=True)
    with pytest.raises(FileExistsError, match="symlink"):
        init_config_file(repo / "link_sub" / ".." / "eidos")
    assert not (outside / "eidos" / "eidos.yaml").exists()

    # Bug #14b: symlink loop at eidos_dir raises FileExistsError cleanly
    loop_a = repo / "loop_a"
    loop_b = repo / "loop_b"
    loop_a.symlink_to(loop_b)
    loop_b.symlink_to(loop_a)
    with pytest.raises(FileExistsError, match="symlink"):
        init_config_file(loop_a)

    # Bug #15: ambient symlinked $TMPDIR does NOT cause false FileExistsError
    real_tmp = tmp_path / "real_tmp"
    (real_tmp / "proj" / "eidos").mkdir(parents=True)
    sym_tmp = tmp_path / "sym_tmp"
    sym_tmp.symlink_to(real_tmp, target_is_directory=True)
    monkeypatch.setenv("TMPDIR", str(sym_tmp))
    with patch("tempfile.gettempdir", return_value=str(sym_tmp)):
        created_ambient = init_config_file(sym_tmp / "proj" / "eidos")
        assert created_ambient.is_file()

    # Bug #16: Path.home() raising RuntimeError does NOT crash init_config_file
    proj_no_home = tmp_path / "no_home_proj"
    (proj_no_home / "eidos").mkdir(parents=True)
    with patch.object(Path, "home", side_effect=RuntimeError("Could not determine home directory")):
        created_no_home = init_config_file(proj_no_home / "eidos")
        assert created_no_home.is_file()


# ===========================================================================
# Scope 2 - Bugs #17-#27 (`code_graph`, `traversal`, `installer`)
# ===========================================================================


def test_bug17_code_ownership_resolver_excludes_directory_from_declared_files(tmp_path: Path) -> None:
    """Bug #17: Directory source_path entries are not inserted into comp_sources or declared_files()."""
    repo = tmp_path / "own_repo"
    ed = repo / "eidos"
    _init_min_eidos(ed)
    _write(
        ed / "architecture" / "containers" / "app.adoc",
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src\n---\n= App\n",
    )
    _write(
        ed / "architecture" / "components" / "billing.adoc",
        "---\ntype: tech/component\nid: CMP-BILLING\ntitle: Billing\nstatus: active\n"
        "container: CNT-APP\nsource_path:\n  - src/billing\n  - src/explicit.py\n  - 'src/mod_[a-z].py'\n---\n= Billing\n",
    )
    _write(repo / "src" / "billing" / "core.py", "def charge() -> int:\n    return 1\n")
    _write(repo / "src" / "explicit.py", "def explicit_fn() -> int:\n    return 2\n")
    _write(repo / "src" / "mod_a.py", "def mod_a() -> int:\n    return 3\n")

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()
        resolver = _CodeOwnershipResolver(conn)
        assert "src/billing" not in resolver.declared_files()
        assert "src/explicit.py" in resolver.declared_files()
        assert resolver.resolve("src/billing/core.py") == "CMP-BILLING"
        assert resolver.resolve("src/mod_a.py") == "CMP-BILLING"
    finally:
        idx.close()


def test_bug18_19_cpp_include_resolution_and_line_location() -> None:
    """Bugs #18 & #19: Non-relative C/C++ #include resolves against known_files and _find_import_line finds #include lines."""
    known = {"src/main.cpp", "engine/header.h", "src/local.h"}
    assert resolve_import_target_file("src/main.cpp", "engine/header.h", known, {}) == "engine/header.h"
    assert resolve_import_target_file("src/main.cpp", "local.h", known, {}) == "src/local.h"

    cpp_src = (
        "# comment mentioning engine/header.h\n"
        "// another engine/header.h comment\n"
        '#include "engine/header.h"\n'
        '#  include "local.h"\n'
        "int main() { return 0; }\n"
    )
    assert _find_import_line(cpp_src, "engine/header.h") == 3
    assert _find_import_line(cpp_src, "local.h") == 4


def test_bug20_php_psr4_falls_back_to_shorter_matching_prefix(tmp_path: Path) -> None:
    """Bug #20: Composer PSR-4 falls back to shorter matching prefix when longer prefix has no matching file."""
    repo = tmp_path / "composer_repo"
    _write(
        repo / "composer.json",
        '{"autoload": {"psr-4": {"App\\\\Billing\\\\": "src/BillingV2/", "App\\\\": "src/"}}}\n',
    )
    _write(repo / "src" / "BillingV2" / "Modern.php", "<?php\nnamespace App\\Billing;\nclass Modern {}\n")
    _write(repo / "src" / "Billing" / "Legacy.php", "<?php\nnamespace App\\Billing;\nclass Legacy {}\n")
    _write(repo / "src" / "App.php", "<?php\nnamespace App;\nclass App {}\n")

    known = {"src/BillingV2/Modern.php", "src/Billing/Legacy.php", "src/App.php"}
    ctx = discover_php_composer_context(repo, known)

    # Longer prefix matches Modern -> stays on longest prefix only
    assert _resolve_php_import_files("src/App.php", "App\\Billing\\Modern", ctx) == ["src/BillingV2/Modern.php"]
    # Longer prefix misses Legacy -> falls back to shorter prefix "App\\" -> resolves src/Billing/Legacy.php
    assert _resolve_php_import_files("src/App.php", "App\\Billing\\Legacy", ctx) == ["src/Billing/Legacy.php"]


def test_bug21_python_relative_import_to_root_init_py() -> None:
    """Bug #21: Relative Python imports landing at repo root resolve to '__init__.py' (not '/__init__.py')."""
    known = {"__init__.py", "pkg/mod.py", "mod.py"}
    assert resolve_import_target_file("pkg/mod.py", "..", known, {}) == "__init__.py"
    assert resolve_import_target_file("mod.py", ".", known, {}) == "__init__.py"


def test_bug22_global_namespace_php_case_insensitive_blast_radius_and_callers(tmp_path: Path) -> None:
    """Bug #22: Global-namespace PHP symbols match case-insensitively in blast radius & symbol caller projection."""
    repo = tmp_path / "php_global_repo"
    ed = repo / "eidos"
    _init_min_eidos(ed)
    _write(
        ed / "architecture" / "containers" / "phpapp.adoc",
        "---\ntype: tech/container\nid: CNT-PHPAPP\ntitle: PHP App\nstatus: active\n"
        "container_type: service\nruntime: PHP 8.4\nsource_path: src\n---\n= PHP App\n",
    )
    _write(
        ed / "architecture" / "components" / "global-helper.adoc",
        "---\ntype: tech/component\nid: CMP-GLOBAL-HELPER\ntitle: Global Helper\nstatus: active\n"
        "container: CNT-PHPAPP\nsource_path: src/GlobalHelper.php\n---\n= Global Helper\n",
    )
    _write(
        ed / "architecture" / "components" / "ns-helper.adoc",
        "---\ntype: tech/component\nid: CMP-NS-HELPER\ntitle: Namespaced Helper\nstatus: active\n"
        "container: CNT-PHPAPP\nsource_path: src/NsHelper.php\n---\n= Namespaced Helper\n",
    )
    _write(
        ed / "architecture" / "components" / "caller.adoc",
        "---\ntype: tech/component\nid: CMP-CALLER\ntitle: Caller\nstatus: active\n"
        "container: CNT-PHPAPP\nsource_path: src/Caller.php\n---\n= Caller\n",
    )
    _write(
        repo / "src" / "GlobalHelper.php",
        "<?php\nclass GlobalWorker {\n    public static function Execute(): int { return 1; }\n}\n",
    )
    _write(
        repo / "src" / "NsHelper.php",
        "<?php\nnamespace App\\Billing;\nclass GlobalWorker {\n    public static function Execute(): int { return 2; }\n}\n",
    )
    _write(
        repo / "src" / "Caller.php",
        "<?php\nrequire_once __DIR__ . '/GlobalHelper.php';\n"
        "function invoke_worker(): int {\n    return GlobalWorker::Execute();\n}\n",
    )

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        # Both global-namespace and namespaced PHP components resolve case-insensitively
        targets_cls = resolve_blast_radius_targets(conn, "globalworker")
        assert "CMP-GLOBAL-HELPER" in targets_cls
        assert "CMP-NS-HELPER" in targets_cls

        targets_meth = resolve_blast_radius_targets(conn, "globalworker::execute")
        assert "CMP-GLOBAL-HELPER" in targets_meth
        assert "CMP-NS-HELPER" in targets_meth

        # _extract_symbol_query_targets matches global-namespace PHP case-insensitively
        bare, qual = _extract_symbol_query_targets(conn, ["globalworker", "globalworker::execute"])
        assert "globalworker" in bare
        assert any(q[0] == "globalworker::execute" for q in qual)

        # execute_k_hop_traversal projects CMP-CALLER as depth-1 ast_reference caller on lowercase PHP query
        trav = execute_k_hop_traversal(conn, "globalworker::execute", max_depth=1)
        affected_ids = {item["id"] for item in trav}
        assert "CMP-CALLER" in affected_ids
    finally:
        idx.close()


def test_bug23_aider_conf_and_claude_md_bom_and_multiline_nextline_flow_yaml(tmp_path: Path) -> None:
    """Bug #23: UTF-8 BOM in CLAUDE.md/.aider.conf.yml and multi-line/next-line flow sequences preserve valid YAML."""
    # 1. UTF-8 BOM in CLAUDE.md with @AGENTS.md -> skipped cleanly (no duplicate import block)
    claude_ws = tmp_path / "claude_bom"
    claude_ws.mkdir()
    claude_md = claude_ws / "CLAUDE.md"
    claude_md.write_bytes("\ufeff@AGENTS.md\n\n# Project notes\n".encode())
    assert project_claude_import_block(claude_ws) is None
    assert claude_md.read_text(encoding="utf-8").count("@AGENTS.md") == 1

    # 2. UTF-8 BOM in .aider.conf.yml
    aider_bom = tmp_path / "aider_bom.yml"
    aider_bom.write_bytes("\ufeffread: CONVENTIONS.md\nmodel: sonnet\n".encode())
    _update_project_aider_conf(aider_bom, AGENTS_MD_FILENAME)
    raw_after_bom = aider_bom.read_text(encoding="utf-8")
    assert raw_after_bom.startswith("\ufeff")
    parsed_bom = safe_load_yaml(raw_after_bom.lstrip("\ufeff"))
    assert parsed_bom == {"read": ["CONVENTIONS.md", "AGENTS.md"], "model": "sonnet"}
    assert _remove_project_aider_conf(aider_bom, AGENTS_MD_FILENAME) is True
    assert safe_load_yaml(aider_bom.read_text(encoding="utf-8").lstrip("\ufeff")) == {
        "read": ["CONVENTIONS.md"],
        "model": "sonnet",
    }

    # 3. Multi-line flow sequence with comments, single/double quote escapes, inline comments, and quoted comma
    aider_ml = tmp_path / "aider_ml.yml"
    aider_ml.write_text(
        "read: [\n  # keep comment\n  'it''s.md', # item comment\n  \"docs,\\\"guide\\\".md\"\n] # tail\nmodel: opus\n",
        encoding="utf-8",
    )
    _update_project_aider_conf(aider_ml, AGENTS_MD_FILENAME)
    ml_text = aider_ml.read_text(encoding="utf-8")
    assert "# keep comment" in ml_text
    assert "# tail" in ml_text
    assert safe_load_yaml(ml_text) == {
        "read": ["it's.md", 'docs,"guide".md', "AGENTS.md"],
        "model": "opus",
    }
    # Idempotent re-update
    _update_project_aider_conf(aider_ml, AGENTS_MD_FILENAME)
    assert safe_load_yaml(aider_ml.read_text(encoding="utf-8")) == {
        "read": ["it's.md", 'docs,"guide".md', "AGENTS.md"],
        "model": "opus",
    }
    # Remove AGENTS.md -> preserves remaining entries and comments
    assert _remove_project_aider_conf(aider_ml, AGENTS_MD_FILENAME) is True
    assert safe_load_yaml(aider_ml.read_text(encoding="utf-8")) == {
        "read": ["it's.md", 'docs,"guide".md'],
        "model": "opus",
    }

    # 3b. Single-line flow sequence + unclosed flow fallback
    aider_sl = tmp_path / "aider_sl.yml"
    aider_sl.write_text("read: [CONVENTIONS.md] # c\n", encoding="utf-8")
    _update_project_aider_conf(aider_sl, AGENTS_MD_FILENAME)
    assert safe_load_yaml(aider_sl.read_text(encoding="utf-8")) == {"read": ["CONVENTIONS.md", "AGENTS.md"]}
    assert _remove_project_aider_conf(aider_sl, AGENTS_MD_FILENAME) is True
    assert safe_load_yaml(aider_sl.read_text(encoding="utf-8")) == {"read": ["CONVENTIONS.md"]}

    aider_unclosed = tmp_path / "aider_unclosed.yml"
    aider_unclosed.write_text("read:\n  [unclosed\nmodel: sonnet\n", encoding="utf-8")
    assert _remove_project_aider_conf(aider_unclosed, AGENTS_MD_FILENAME) is False

    # 4. Next-line single-line flow sequence (read:\n  [CONVENTIONS.md])
    aider_nl1 = tmp_path / "aider_nl1.yml"
    aider_nl1.write_text("read:\n  [CONVENTIONS.md]\nmodel: sonnet\n", encoding="utf-8")
    _update_project_aider_conf(aider_nl1, AGENTS_MD_FILENAME)
    assert safe_load_yaml(aider_nl1.read_text(encoding="utf-8")) == {
        "read": ["CONVENTIONS.md", "AGENTS.md"],
        "model": "sonnet",
    }
    assert _remove_project_aider_conf(aider_nl1, AGENTS_MD_FILENAME) is True
    assert safe_load_yaml(aider_nl1.read_text(encoding="utf-8")) == {
        "read": ["CONVENTIONS.md"],
        "model": "sonnet",
    }

    # 5. Next-line multi-line flow sequence removing sole entry preserves interior and outer comments
    aider_nl2 = tmp_path / "aider_nl2.yml"
    aider_nl2.write_text(
        "read: # hdr\n  # mid\n  [\n    # inner\n    AGENTS.md\n  ] # end\nmodel: sonnet\n",
        encoding="utf-8",
    )
    assert _remove_project_aider_conf(aider_nl2, AGENTS_MD_FILENAME) is True
    nl2_after = aider_nl2.read_text(encoding="utf-8")
    assert "# hdr" in nl2_after and "# mid" in nl2_after and "# inner" in nl2_after and "# end" in nl2_after
    assert safe_load_yaml(nl2_after) == {"model": "sonnet"}


def test_bug24_reinstall_copied_skill_ignores_symlinked_canonical_dir(tmp_path: Path) -> None:
    """Bug #24: _install_linked_or_copied_skill never returns symlinked .agents/skills/eidos as lock_dir."""
    root = tmp_path / "ws_bug24"
    root.mkdir()
    outside_skill = tmp_path / "outside_skill"
    _write(outside_skill / "SKILL.md", "---\nname: eidos\ndescription: fake\n---\nOutside\n")
    (root / ".agents" / "skills").mkdir(parents=True)
    (root / ".agents" / "skills" / "eidos").symlink_to(outside_skill, target_is_directory=True)

    # Pre-install a real copied skill in .claude/skills/eidos
    source_dir = locate_plugin_bundle()
    target_skills_dir = root / ".claude" / "skills"
    _created1, lock1 = _install_linked_or_copied_skill(root, source_dir, target_skills_dir, copy=True)
    assert lock1 == target_skills_dir / "eidos"

    # Re-install with force=False and copy=False -> canonical dir is symlinked, so MUST return dest_skill_dir
    _created2, lock2 = _install_linked_or_copied_skill(root, source_dir, target_skills_dir, force=False, copy=False)
    assert lock2 == target_skills_dir / "eidos"


def test_bug25_symlinked_subdir_under_skill_dir_blocked_in_checks_and_external_cli(tmp_path: Path) -> None:
    """Bug #25: Symlinked subdir under .agents/skills/eidos fails bundle parity, skips local reads, and blocks external CLI."""
    root = tmp_path / "ws_bug25"
    root.mkdir()
    source_dir = locate_plugin_bundle()
    bundled_skill_dir = source_dir / "skills" / "eidos"

    # Install clean copy first
    install_plugin(PluginInstallTarget.CODEX, project_dir=root, allow_external_cli=False)
    canonical = root / ".agents" / "skills" / "eidos"
    bundled_ver = (bundled_skill_dir / "SKILL.md").read_text(encoding="utf-8")
    assert bundled_ver

    # Replace references/ subdirectory with a symlink pointing outside the repo containing modified content
    ext_refs = tmp_path / "ext_refs"
    ext_refs.mkdir()
    for f in (canonical / "references").iterdir():
        if f.is_file():
            (ext_refs / f.name).write_text(f.read_text(encoding="utf-8") + "\n# tampered\n", encoding="utf-8")
            f.unlink()
    (canonical / "references").rmdir()
    (canonical / "references").symlink_to(ext_refs, target_is_directory=True)

    # Must NOT read through symlinked subdir as local modification, and MUST NOT report canonical match
    assert _has_local_skill_modifications(canonical, bundled_skill_dir) is False
    assert _canonical_matches_bundle(canonical, bundled_skill_dir, "0.0.0") is False
    from eidos.plugin.version import get_bundled_plugin_version

    assert (
        _canonical_matches_bundle(canonical, bundled_skill_dir, get_bundled_plugin_version(bundle_dir=source_dir))
        is False
    )

    # Even with force=True, external CLI delegation must bail out (return False) when a nested symlink exists
    with patch("eidos.plugin.installer.run_external_skills_add") as mock_ext:
        used = _maybe_run_external_skills_install(
            root,
            source_dir,
            ["codex"],
            force=True,
            copy=False,
            allow_external_cli=True,
        )
        assert used is False
        mock_ext.assert_not_called()

    # Also verify nested symlink inside a custom copied skill dir (.claude/skills/eidos/references) blocks external CLI
    root_custom = tmp_path / "ws_bug25_custom"
    root_custom.mkdir()
    install_plugin(PluginInstallTarget.CLAUDE, project_dir=root_custom, copy=True, allow_external_cli=False)
    claude_skill = root_custom / ".claude" / "skills" / "eidos"
    for f in (claude_skill / "references").iterdir():
        if f.is_file():
            f.unlink()
    (claude_skill / "references").rmdir()
    (claude_skill / "references").symlink_to(ext_refs, target_is_directory=True)
    with patch("eidos.plugin.installer.run_external_skills_add") as mock_ext2:
        assert (
            _maybe_run_external_skills_install(
                root_custom,
                source_dir,
                ["claude"],
                force=True,
                copy=True,
                allow_external_cli=True,
            )
            is False
        )
        mock_ext2.assert_not_called()


def test_bug26_post_install_hook_does_not_mutate_when_skill_install_fails(tmp_path: Path) -> None:
    """Bug #26: TargetAdapter.install runs post_install_hook only AFTER skill installation succeeds."""
    root = tmp_path / "ws_bug26"
    (root / ".aider" / "skills").mkdir(parents=True)
    outside = tmp_path / "outside_dir"
    outside.mkdir()
    # Poison .aider/skills/eidos with an external symlink so _install_linked_or_copied_skill raises FileExistsError
    (root / ".aider" / "skills" / "eidos").symlink_to(outside, target_is_directory=True)

    with pytest.raises(FileExistsError):
        install_plugin(PluginInstallTarget.AIDER, project_dir=root, allow_external_cli=False)
    assert not (root / ".aider.conf.yml").exists()

    # Clean Aider install succeeds and runs post_install_hook after skill install
    clean_root = tmp_path / "ws_bug26_ok"
    clean_root.mkdir()
    res = install_plugin(PluginInstallTarget.AIDER, project_dir=clean_root, allow_external_cli=False)
    assert res[0].success is True
    assert (clean_root / ".aider.conf.yml").is_file()


def test_bug27_batch_uninstall_reports_removed_true_for_all_targets_on_hand_edited_agents_md(tmp_path: Path) -> None:
    """Bug #27: Multi-target uninstall reports removed=True for all targets when hand-edited AGENTS.md block is removed."""
    root = tmp_path / "ws_bug27"
    root.mkdir()
    install_plugin([PluginInstallTarget.CODEX, PluginInstallTarget.CURSOR], project_dir=root, allow_external_cli=False)

    agents_md = root / AGENTS_MD_FILENAME
    orig = agents_md.read_text(encoding="utf-8")
    # Hand-edit inside the managed block so sha256 no longer matches
    agents_md.write_text(orig.replace("Living Specifications", "Hand-Edited Living Specifications"), encoding="utf-8")

    results = uninstall_plugin(
        [PluginInstallTarget.CODEX, PluginInstallTarget.CURSOR],
        project_dir=root,
        allow_external_cli=False,
    )
    by_target = {r.target: r for r in results}
    assert by_target["codex"].removed is True
    assert by_target["cursor"].removed is True
    assert not agents_md.exists()

    # Partial batch on hand-edited AGENTS.md with remaining target: does NOT falsely claim removal of untouched block
    root2 = tmp_path / "ws_bug27_partial"
    root2.mkdir()
    install_plugin(
        [PluginInstallTarget.CODEX, PluginInstallTarget.CURSOR, PluginInstallTarget.CLINE],
        project_dir=root2,
        allow_external_cli=False,
    )
    agents_md2 = root2 / AGENTS_MD_FILENAME
    agents_md2.write_text(
        agents_md2.read_text(encoding="utf-8").replace("Living Specifications", "Hand-Edited Block"),
        encoding="utf-8",
    )
    res_partial = uninstall_plugin(
        [PluginInstallTarget.CODEX, PluginInstallTarget.CURSOR],
        project_dir=root2,
        allow_external_cli=False,
    )
    assert agents_md2.exists()
    assert all(r.removed is False for r in res_partial)
