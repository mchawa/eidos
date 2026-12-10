"""Regression tests for v44 Track 2 bug fixes (Bugs 6, 7, 8, and 9)."""

from __future__ import annotations

import os
import subprocess
from datetime import date
from pathlib import Path

import pytest

from eidos.core.index.context.globs import (
    _expand_context_file_pattern,
    _glob_with_literal_brackets,
    _is_char_class_bracket_segment,
)
from eidos.core.index.context.memories import (
    _best_path_anchor_score,
    _check_target_paths,
    evaluate_memory_freshness,
)
from eidos.core.index.graph.affected_tests import compute_affected_tests
from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.index.graph.storage import build_spec_path_resolver, parse_json_dict
from eidos.core.index.graph.traversal import compute_governance_health
from eidos.core.index.sync.dirty import _extract_test_include_targets
from eidos.core.index.sync.spec_edges import (
    _declared_invariant_test_binding_files,
    _resolve_and_prune_dangling_spec_edges,
    _resolve_contained_spec_file,
    _validate_contained_spec_path,
)
from eidos.core.workspace.project_git import discover_polyglot_test_files, get_tracked_files
from eidos.core.workspace.project_paths import (
    is_test_binding_path_allowed,
    parse_test_binding,
)
from eidos.vcs.drift import detect_drift
from eidos.vcs.invariants import _verify_single_invariant, extract_invariants_and_verify


def _inv(suffix: str) -> str:
    """Build synthetic invariant IDs without triggering orphan invariant scans."""
    return f"{'INV'}-{suffix}"


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _bootstrap_minimal_repo(root: Path, *, eidos_subdir: str = "eidos") -> Path:
    eidos_dir = root / eidos_subdir
    _write(
        eidos_dir / "system.adoc",
        "---\ntype: product/system\nid: SYS-TEST\ntitle: Test System\nstatus: active\n---\n= Test System\n",
    )
    _write(
        eidos_dir / "domains" / "core" / "domain.adoc",
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core Domain\nstatus: active\n---\n= Core Domain\n",
    )
    _write(
        eidos_dir / "architecture" / "containers" / "app.adoc",
        "---\n"
        "type: tech/container\n"
        "id: CNT-APP\n"
        "title: App Container\n"
        "container_type: service\n"
        "runtime: python\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "source_path: src\n"
        "---\n"
        "= App Container\n",
    )
    return eidos_dir


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@eidos.dev", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )


# ---------------------------------------------------------------------------
# Bug 6 [HIGH]: Monorepo subproject isolation for test bindings & governance health
# ---------------------------------------------------------------------------


def test_bug_6_monorepo_subproject_test_binding_isolation_and_governance_health(tmp_path: Path) -> None:
    repo = tmp_path / "repo_b6_monorepo"
    eidos_dir = _bootstrap_minimal_repo(repo)
    _write(repo / "src" / "app.py", "def run() -> int:\n    return 1\n")

    # Independent nested subproject under services/billing/
    _write(
        repo / "services" / "billing" / "eidos" / "system.adoc",
        "---\ntype: product/system\nid: SYS-BILL\ntitle: Billing Subproject\nstatus: active\n---\n= Billing\n",
    )
    inv_nested_fn = _inv("NESTED-FUNC-01")
    inv_nested_bare = _inv("NESTED-BARE-02")
    inv_link_to_nested = _inv("LINK-NESTED-03")
    inv_nested_link_root = _inv("NESTED-LINK-04")
    inv_root_ok = _inv("ROOT-VALID-05")

    nested_test = _write(
        repo / "services" / "billing" / "tests" / "test_bill.py",
        f"def test_bill():\n    # {inv_nested_fn} {inv_nested_bare} {inv_link_to_nested}\n    assert True\n",
    )
    root_test = _write(
        repo / "tests" / "test_root.py",
        f"def test_root_ok():\n    # {inv_root_ok} {inv_nested_link_root}\n    assert True\n",
    )

    # Symlink vectors crossing the monorepo boundary in both directions
    link_to_nested = repo / "tests" / "link_to_billing.py"
    link_to_nested.symlink_to(nested_test)
    nested_link_to_root = repo / "services" / "billing" / "tests" / "link_to_root.py"
    nested_link_to_root.symlink_to(root_test)

    _write(
        eidos_dir / "domains" / "core" / "capabilities" / "iso.adoc",
        "---\n"
        "type: product/capability\n"
        "id: CAP-ISO\n"
        "title: Isolation Check\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "technical:\n"
        "  containers: [CNT-APP]\n"
        "  invariants:\n"
        f"    - id: {inv_nested_fn}\n"
        "      rule: Nested subproject test_binding file::func must be rejected\n"
        "      test_binding: services/billing/tests/test_bill.py::test_bill\n"
        f"    - id: {inv_nested_bare}\n"
        "      rule: Nested subproject bare test_binding must be rejected\n"
        "      test_binding: services/billing/tests/test_bill.py\n"
        f"    - id: {inv_link_to_nested}\n"
        "      rule: Root symlink targeting nested subproject test must be rejected\n"
        "      test_binding: tests/link_to_billing.py::test_bill\n"
        f"    - id: {inv_nested_link_root}\n"
        "      rule: Nested symlink targeting root test must be rejected\n"
        "      test_binding: services/billing/tests/link_to_root.py::test_root_ok\n"
        f"    - id: {inv_root_ok}\n"
        "      rule: Root test binding must be accepted and verified\n"
        "      test_binding: tests/test_root.py::test_root_ok\n"
        "---\n"
        "= Isolation Check\n",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()

        # Root sync must never insert nested subproject test files into any index table
        for table, col in (
            ("indexed_files", "rel_path"),
            ("symbol_mappings", "symbol"),
            ("code_symbols", "file_path"),
            ("symbol_references", "source_file"),
            ("test_binding_cache", "file_path"),
            ("file_tokens_fts", "rel_path"),
        ):
            leaked = [
                r[0]
                for r in conn.execute(f"SELECT {col} FROM {table};").fetchall()
                if str(r[0]).startswith("services/billing/") or str(r[0]) == "tests/link_to_billing.py"
            ]
            assert leaked == [], f"Leaked nested subproject rows in {table}.{col}: {leaked}"

        leaked_edges = [
            (r[0], r[1])
            for r in conn.execute("SELECT source_id, target_id FROM edges WHERE rel_type = 'asserts';").fetchall()
            if str(r[0]).startswith("services/billing/") or str(r[0]).startswith("tests/link_to_billing.py")
        ]
        assert leaked_edges == [], f"Leaked asserts edges from nested subproject: {leaked_edges}"

        # Invariant coverage reconciliation must reject all 4 nested/cross-boundary bindings and accept only root
        for bad_inv in (inv_nested_fn, inv_nested_bare, inv_link_to_nested, inv_nested_link_root):
            row = conn.execute("SELECT data_json FROM entities WHERE id = ?;", (bad_inv,)).fetchone()
            assert row is not None
            data = parse_json_dict(row[0])
            assert data["has_test_coverage"] is False, (bad_inv, data)
            assert data["matching_tests"] == [], (bad_inv, data)

        ok_row = conn.execute("SELECT data_json FROM entities WHERE id = ?;", (inv_root_ok,)).fetchone()
        assert ok_row is not None
        ok_data = parse_json_dict(ok_row[0])
        assert ok_data["has_test_coverage"] is True
        assert ok_data["matching_tests"] == ["tests/test_root.py::test_root_ok"]

        # _declared_invariant_test_binding_files excludes nested subproject paths even without explicit nested_prefixes
        declared = _declared_invariant_test_binding_files(conn, repo, eidos_dir=eidos_dir)
        assert declared == {"tests/test_root.py"}

        # compute_governance_health must not count nested subproject bindings as bound
        health = compute_governance_health(conn, repo, eidos_dir)
        assert health["capabilities"]["total_invariants"] == 5
        assert health["capabilities"]["bound_invariants"] == 1
        assert health["capabilities"]["with_bound_invariants"] == 1

        # Clean dirty check after sync (no dirty loops)
        assert idx.is_dirty() == (False, [], [])
    finally:
        idx.close()


def test_bug_6_newly_nested_subproject_evicts_prior_test_binding_state(tmp_path: Path) -> None:
    repo = tmp_path / "repo_b6_migrate"
    eidos_dir = _bootstrap_minimal_repo(repo)
    inv_pay = _inv("PAY-MIG-01")
    _write(
        repo / "services" / "payments" / "tests" / "test_pay.py",
        f"def test_pay():\n    # {inv_pay}\n    assert True\n",
    )
    _write(
        eidos_dir / "domains" / "core" / "capabilities" / "pay.adoc",
        "---\n"
        "type: product/capability\n"
        "id: CAP-PAY-MIG\n"
        "title: Payments\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "technical:\n"
        "  containers: [CNT-APP]\n"
        "  invariants:\n"
        f"    - id: {inv_pay}\n"
        "      rule: Payments test binding\n"
        "      test_binding: services/payments/tests/test_pay.py::test_pay\n"
        "---\n"
        "= Payments\n",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()
        before_data = parse_json_dict(
            conn.execute("SELECT data_json FROM entities WHERE id = ?;", (inv_pay,)).fetchone()[0]
        )
        assert before_data["has_test_coverage"] is True

        # Promote services/payments/ into an independent nested Eidos subproject
        _write(
            repo / "services" / "payments" / "eidos" / "system.adoc",
            "---\ntype: product/system\nid: SYS-PAY\ntitle: Payments Subproject\nstatus: active\n---\n= Payments\n",
        )
        dirty, _, deleted = idx.is_dirty()
        assert dirty is True
        assert Path("services/payments/tests/test_pay.py") in deleted

        idx.sync()
        after_data = parse_json_dict(
            conn.execute("SELECT data_json FROM entities WHERE id = ?;", (inv_pay,)).fetchone()[0]
        )
        assert after_data["has_test_coverage"] is False
        assert after_data["matching_tests"] == []
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM symbol_mappings WHERE symbol = 'services/payments/tests/test_pay.py';"
            ).fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM test_binding_cache WHERE file_path = 'services/payments/tests/test_pay.py';"
            ).fetchone()[0]
            == 0
        )
        assert compute_governance_health(conn, repo, eidos_dir)["capabilities"]["bound_invariants"] == 0
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Bug 7 [HIGH]: Spec path resolver & dangling edge SQL uniqueness guards
# ---------------------------------------------------------------------------


def test_bug_7_spec_path_resolver_rejects_ambiguous_and_broken_relative_refs(tmp_path: Path) -> None:
    # 1. Multi-domain / colliding-basename repo
    repo = tmp_path / "repo_b7_ambig"
    eidos_dir = _bootstrap_minimal_repo(repo)
    _write(
        eidos_dir / "domains" / "auth" / "domain.adoc",
        "---\ntype: product/domain\nid: DOM-AUTH\ntitle: Auth\nstatus: active\n---\n= Auth\n",
    )
    _write(
        eidos_dir / "domains" / "billing" / "domain.adoc",
        "---\ntype: product/domain\nid: DOM-BILLING\ntitle: Billing\nstatus: active\n---\n= Billing\n",
    )
    _write(
        eidos_dir / "architecture" / "containers" / "api.adoc",
        "---\ntype: tech/container\nid: CNT-API\ntitle: API\ncontainer_type: service\nruntime: python\n"
        "domain: DOM-AUTH\nstatus: active\n---\n= API\n",
    )
    _write(
        eidos_dir / "architecture" / "contracts" / "api.adoc",
        "---\ntype: tech/contract\nid: CTR-API\ntitle: API Contract\ncontainer: CNT-API\nprotocol: rest_http\n"
        "status: active\n---\n= API Contract\n",
    )
    _write(
        eidos_dir / "architecture" / "containers" / "unique-worker.adoc",
        "---\ntype: tech/container\nid: CNT-WORKER\ntitle: Worker\ncontainer_type: worker\nruntime: python\n"
        "domain: DOM-BILLING\nstatus: active\n---\n= Worker\n",
    )
    _write(
        eidos_dir / "design" / "systems" / "web" / "system.adoc",
        "---\ntype: design/system\nid: DS-WEB\ntitle: Web DS\nstatus: active\n---\n= Web DS\n",
    )
    # Capability with ambiguous bare filename 'domain.adoc'
    _write(
        eidos_dir / "domains" / "billing" / "capabilities" / "ambig.adoc",
        "---\ntype: product/capability\nid: CAP-AMBIG\ntitle: Ambiguous\ndomain: domain.adoc\nstatus: active\n---\n= Ambig\n",
    )
    # Client with broken './system.adoc' (no design/mobile/system.adoc exists, though eidos/system.adoc does!)
    _write(
        eidos_dir / "design" / "mobile" / "client.adoc",
        "---\ntype: design/client\nid: CLT-BROKEN-DOT\ntitle: Mobile\ncontainer: CNT-API\n"
        "design_system: ./system.adoc\nstatus: active\n---\n= Mobile\n",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()
        resolver = build_spec_path_resolver(conn)

        # Ambiguous bare filenames & ambiguous stripped ../ MUST stay unresolved
        assert resolver("domain.adoc") == "domain.adoc"
        assert resolver("api.adoc") == "api.adoc"
        assert resolver("../domain.adoc") == "../domain.adoc"
        assert resolver("../system.adoc") == "../system.adoc"

        # Valid explicit relative paths resolve accurately via source_file_path
        assert (
            resolver("../domain.adoc", source_file_path="eidos/domains/billing/capabilities/ambig.adoc")
            == "DOM-BILLING"
        )
        assert resolver("./system.adoc", source_file_path="eidos/design/systems/web/client.adoc") == "DS-WEB"

        # Broken explicit relative ./system.adoc MUST NOT fall back to eidos/system.adoc (SYS-TEST)
        assert resolver("./system.adoc", source_file_path="eidos/design/mobile/client.adoc") == "./system.adoc"

        # Unique shorthand and exact/qualified paths STILL resolve cleanly
        assert resolver("unique-worker.adoc") == "CNT-WORKER"
        assert resolver("../containers/unique-worker.adoc") == "CNT-WORKER"
        assert resolver("containers/api.adoc") == "CNT-API"
        assert resolver("contracts/api.adoc") == "CTR-API"
        assert resolver("eidos/architecture/containers/api.adoc") == "CNT-API"
        assert resolver("architecture/containers/api.adoc") == "CNT-API"
        assert resolver("./architecture/containers/api.adoc") == "CNT-API"

        # Graph must contain NO fabricated edges for CAP-AMBIG or CLT-BROKEN-DOT
        edges = {
            (r[0], r[1], r[2]) for r in conn.execute("SELECT source_id, target_id, rel_type FROM edges;").fetchall()
        }
        assert not any(src == "CAP-AMBIG" and rel == "realizes" for src, _, rel in edges), edges
        assert not any(src == "CLT-BROKEN-DOT" and rel == "styled_by" for src, _, rel in edges), edges

        # Direct SQL verification of _resolve_and_prune_dangling_spec_edges on both target_id and source_id
        with conn:
            conn.executemany(
                "INSERT OR REPLACE INTO edges (source_id, target_id, rel_type, provenance, evidence) VALUES (?, ?, ?, 'declared_spec', 'test');",
                [
                    ("CAP-AMBIG", "domain.adoc", "realizes"),
                    ("domain.adoc", "CAP-AMBIG", "implements"),
                    ("CAP-AMBIG", "unique-worker.adoc", "implements"),
                    ("unique-worker.adoc", "DOM-BILLING", "realizes"),
                    ("CAP-AMBIG", "domains/billing/domain.adoc", "realizes"),
                    ("CNT-API", "GET /v1/health", "consumes_api"),
                ],
            )
            _resolve_and_prune_dangling_spec_edges(conn)

        after_edges = {
            (r[0], r[1], r[2]) for r in conn.execute("SELECT source_id, target_id, rel_type FROM edges;").fetchall()
        }
        # Ambiguous suffix 'domain.adoc' on source_id & target_id was pruned (never fabricated DOM-AUTH/DOM-CORE)
        assert ("CAP-AMBIG", "DOM-AUTH", "realizes") not in after_edges
        assert ("CAP-AMBIG", "DOM-CORE", "realizes") not in after_edges
        assert ("DOM-AUTH", "CAP-AMBIG", "implements") not in after_edges
        assert ("DOM-CORE", "CAP-AMBIG", "implements") not in after_edges
        # Unique suffix 'unique-worker.adoc' resolved on both target_id and source_id
        assert ("CAP-AMBIG", "CNT-WORKER", "implements") in after_edges
        assert ("CNT-WORKER", "DOM-BILLING", "realizes") in after_edges
        # Exact eidos-relative path resolved cleanly
        assert ("CAP-AMBIG", "DOM-BILLING", "realizes") in after_edges
        # Non-entity consumes_api edge preserved
        assert ("CNT-API", "GET /v1/health", "consumes_api") in after_edges
    finally:
        idx.close()

    # 2. Single-domain repo: broken ../domain.adoc MUST NOT fall back to the sole unrelated domain.adoc!
    single_repo = tmp_path / "repo_b7_single_domain"
    single_ed = single_repo / "eidos"
    _write(
        single_ed / "system.adoc",
        "---\ntype: product/system\nid: SYS-ONE\ntitle: Single\nstatus: active\n---\n= Single\n",
    )
    _write(
        single_ed / "domains" / "auth" / "domain.adoc",
        "---\ntype: product/domain\nid: DOM-AUTH\ntitle: Auth\nstatus: active\n---\n= Auth\n",
    )
    # Payments directory has NO domain.adoc, yet checkout.adoc references ../domain.adoc
    _write(
        single_ed / "domains" / "payments" / "capabilities" / "checkout.adoc",
        "---\ntype: product/capability\nid: CAP-CHECKOUT\ntitle: Checkout\ndomain: ../domain.adoc\nstatus: active\n---\n= Checkout\n",
    )
    idx_single = ArchitecturalIndex(
        db_path=single_ed / ".cache" / "index.db", repo_root=single_repo, eidos_dir=single_ed
    )
    try:
        idx_single.sync()
        conn_s = idx_single._get_connection()
        resolver_s = build_spec_path_resolver(conn_s)
        assert (
            resolver_s("../domain.adoc", source_file_path="eidos/domains/payments/capabilities/checkout.adoc")
            == "../domain.adoc"
        )
        realizes_targets = [
            r[0]
            for r in conn_s.execute(
                "SELECT target_id FROM edges WHERE source_id = 'CAP-CHECKOUT' AND rel_type = 'realizes';"
            ).fetchall()
        ]
        assert realizes_targets == [], f"Broken ../domain.adoc fabricated edge: {realizes_targets}"
    finally:
        idx_single.close()


# ---------------------------------------------------------------------------
# Bug 8 [HIGH]: Spec .adoc symlink containment & broken-symlink ghost pruning
# ---------------------------------------------------------------------------


def test_bug_8_spec_adoc_symlink_containment_and_broken_symlink_pruning(tmp_path: Path) -> None:
    outside_spec = _write(
        tmp_path / "outside_secret.adoc",
        "---\ntype: product/domain\nid: DOM-OUTSIDE\ntitle: Secret Outside\nstatus: active\n---\n= Secret\n",
    )
    outside_dir = tmp_path / "outside_specs_dir"
    _write(
        outside_dir / "leaked.adoc",
        "---\ntype: product/domain\nid: DOM-LEAK-DIR\ntitle: Leaked Dir\nstatus: active\n---\n= Leaked\n",
    )

    repo = tmp_path / "repo_b8_symlinks"
    eidos_dir = _bootstrap_minimal_repo(repo)
    repo_outside_eidos = _write(
        repo / "notes.adoc",
        "---\ntype: product/domain\nid: DOM-NOTES\ntitle: Repo Root Notes\nstatus: active\n---\n= Notes\n",
    )
    payments_spec = _write(
        eidos_dir / "domains" / "payments" / "domain.adoc",
        "---\ntype: product/domain\nid: DOM-PAYMENTS\ntitle: Payments Domain\nstatus: active\n---\n= Payments\n",
    )
    _write(
        eidos_dir / "domains" / "payments" / "capabilities" / "pay.adoc",
        "---\ntype: product/capability\nid: CAP-PAY\ntitle: Pay\ndomain: DOM-PAYMENTS\nstatus: active\n---\n= Pay\n",
    )

    # Symlink attack / broken / loop vectors inside eidos/
    esc_outside = eidos_dir / "domains" / "esc_outside.adoc"
    esc_outside.symlink_to(outside_spec)

    esc_repo = eidos_dir / "domains" / "esc_repo.adoc"
    esc_repo.symlink_to(repo_outside_eidos)

    esc_dir_link = eidos_dir / "domains" / "ext_dir"
    esc_dir_link.symlink_to(outside_dir)

    parent_link = eidos_dir / "parent_link"
    parent_link.symlink_to(tmp_path)

    broken_link = eidos_dir / "domains" / "broken.adoc"
    broken_link.symlink_to(eidos_dir / "domains" / "does_not_exist.adoc")

    loop_a = eidos_dir / "domains" / "loop_a.adoc"
    loop_b = eidos_dir / "domains" / "loop_b.adoc"
    os.symlink("loop_b.adoc", loop_a)
    os.symlink("loop_a.adoc", loop_b)

    dir_as_adoc = eidos_dir / "domains" / "dir_as_adoc.adoc"
    dir_as_adoc.symlink_to(eidos_dir / "domains" / "payments")

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()

        indexed_paths = {r[0] for r in conn.execute("SELECT rel_path FROM indexed_files;").fetchall()}
        entity_ids = {r[0] for r in conn.execute("SELECT id FROM entities;").fetchall()}

        assert {"SYS-TEST", "DOM-CORE", "CNT-APP", "DOM-PAYMENTS", "CAP-PAY"} <= entity_ids
        assert "eidos/domains/payments/domain.adoc" in indexed_paths

        for forbidden_id in ("DOM-OUTSIDE", "DOM-LEAK-DIR", "DOM-NOTES"):
            assert forbidden_id not in entity_ids, entity_ids
        for forbidden_path in (
            "eidos/domains/esc_outside.adoc",
            "eidos/domains/esc_repo.adoc",
            "eidos/domains/ext_dir/leaked.adoc",
            "eidos/domains/broken.adoc",
            "eidos/domains/loop_a.adoc",
            "eidos/domains/loop_b.adoc",
            "eidos/domains/dir_as_adoc.adoc",
        ):
            assert forbidden_path not in indexed_paths, indexed_paths

        # Clean dirty check (no infinite dirty loop on symlinks)
        assert idx.is_dirty() == (False, [], [])

        # Direct dirty_state injection into sync_index MUST also reject escaping/reentering/broken spec symlinks
        reenter_spec = eidos_dir / "parent_link" / repo.name / "eidos" / "system.adoc"
        idx.sync(dirty_state=(True, [esc_outside, esc_repo, broken_link, loop_a, reenter_spec, outside_spec], []))
        entity_ids_after_inject = {r[0] for r in conn.execute("SELECT id FROM entities;").fetchall()}
        assert "DOM-OUTSIDE" not in entity_ids_after_inject
        assert "DOM-NOTES" not in entity_ids_after_inject
        assert "eidos/parent_link" not in " ".join(
            r[0] for r in conn.execute("SELECT rel_path FROM indexed_files;").fetchall()
        )

        # Replace previously synced payments/domain.adoc with a BROKEN symlink -> must prune ghost entity/edges/FTS!
        payments_spec.unlink()
        payments_spec.symlink_to(eidos_dir / "domains" / "payments" / "deleted_target.adoc")

        dirty, to_upd, deleted = idx.is_dirty()
        assert dirty is True
        assert to_upd == []
        assert Path("eidos/domains/payments/domain.adoc") in deleted

        idx.sync()
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM indexed_files WHERE rel_path = 'eidos/domains/payments/domain.adoc';"
            ).fetchone()[0]
            == 0
        )
        assert conn.execute("SELECT COUNT(*) FROM entities WHERE id = 'DOM-PAYMENTS';").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM specs_fts WHERE entity_id = 'DOM-PAYMENTS';").fetchone()[0] == 0
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM file_tokens_fts WHERE rel_path = 'eidos/domains/payments/domain.adoc';"
            ).fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM edges WHERE target_id = 'DOM-PAYMENTS' OR source_id = 'DOM-PAYMENTS';"
            ).fetchone()[0]
            == 0
        )
        assert idx.is_dirty() == (False, [], [])

        # Restore payments/domain.adoc as a real file -> cleanly re-indexed!
        payments_spec.unlink()
        _write(
            payments_spec,
            "---\ntype: product/domain\nid: DOM-PAYMENTS\ntitle: Payments Restored\nstatus: active\n---\n= Payments\n",
        )
        idx.sync()
        assert conn.execute("SELECT COUNT(*) FROM entities WHERE id = 'DOM-PAYMENTS';").fetchone()[0] == 1
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM edges WHERE source_id = 'CAP-PAY' AND target_id = 'DOM-PAYMENTS';"
            ).fetchone()[0]
            == 1
        )

        # Replace synced payments/domain.adoc with an ESCAPING symlink -> must also prune cleanly!
        payments_spec.unlink()
        payments_spec.symlink_to(outside_spec)
        dirty_esc, _, deleted_esc = idx.is_dirty()
        assert dirty_esc is True
        assert Path("eidos/domains/payments/domain.adoc") in deleted_esc
        idx.sync()
        assert conn.execute("SELECT COUNT(*) FROM entities WHERE id = 'DOM-PAYMENTS';").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM entities WHERE id = 'DOM-OUTSIDE';").fetchone()[0] == 0
        assert idx.is_dirty() == (False, [], [])
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Bug 9 [MEDIUM]: Character-class bracket globs in memory target paths
# ---------------------------------------------------------------------------


def test_bug_9_memory_target_paths_char_class_globs_and_literal_route_preservation(tmp_path: Path) -> None:
    repo = tmp_path / "repo_b9_mem_globs"
    repo.mkdir()
    _git(repo, "init")

    worker1 = _write(repo / "src" / "worker1.py", "def run() -> int:\n    return 1\n")
    worker2 = _write(repo / "src" / "worker2.py", "def run() -> int:\n    return 2\n")
    _write(repo / "src" / "shard_a.py", "SHARD = 'a'\n")
    _write(repo / "tests" / "test_bug_hunt_v41_index_context.py", "def test_v41():\n    assert True\n")
    _write(repo / "tests" / "test_bug_hunt_v42_index_context.py", "def test_v42():\n    assert True\n")
    locale_page = _write(repo / "app" / "[locale]" / "page.tsx", "export default 1;\n")
    _write(repo / "app" / "a" / "page.tsx", "export default 'a';\n")
    locale_worker = _write(repo / "app" / "[locale]" / "worker1.tsx", "export const W = 1;\n")
    _write(repo / "app" / "a" / "worker1.tsx", "export const WA = 1;\n")

    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")
    head_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()

    # 1. Character-class bracket globs match existing files and emit :(glob) git pathspecs
    missing_num, specs_num = _check_target_paths(repo, ["src/worker[0-9].py"])
    assert missing_num == []
    assert specs_num == [":(glob)src/worker[0-9].py"]

    missing_v4, specs_v4 = _check_target_paths(repo, ["tests/test_bug_hunt_v4[1-3]_index_context.py"])
    assert missing_v4 == []
    assert specs_v4 == [":(glob)tests/test_bug_hunt_v4[1-3]_index_context.py"]

    for pat in ("src/worker[123].py", "src/worker[!9].py", "src/shard_[ab].py"):
        miss, specs = _check_target_paths(repo, [pat])
        assert miss == [], pat
        assert specs == [f":(glob){pat}"], (pat, specs)

    # Non-matching character-class glob reports missing
    missing_none, specs_none = _check_target_paths(repo, ["src/worker[7-9].py"])
    assert missing_none == ["src/worker[7-9].py"]
    assert specs_none == []

    # Mixed literal route [locale] + char-class leaf escapes ONLY [locale]
    missing_mix, specs_mix = _check_target_paths(repo, ["app/[locale]/worker[0-9].tsx"])
    assert missing_mix == []
    assert specs_mix == [":(glob)app/[[]locale[]]/worker[0-9].tsx"]

    # 2. End-to-end Git freshness evaluation marks valid char-class memories "fresh", then detects real commit drift
    mem_fm = {
        "targets": {
            "paths": [
                "src/worker[0-9].py",
                "tests/test_bug_hunt_v4[1-3]_index_context.py",
                "app/[locale]/worker[0-9].tsx",
            ]
        },
        "verified_at": "2026-12-09",
        "verified_commit": head_sha,
    }
    freshness, reason = evaluate_memory_freshness(
        repo,
        mem_fm,
        catalog_ids=set(),
        today=date(2026, 12, 10),
        commit_drift_threshold=2,
    )
    assert freshness == "fresh", (freshness, reason)

    # Two commits modifying worker2.py exceed threshold=2 via :(glob) pathspec
    _write(worker2, "def run() -> int:\n    return 20\n")
    _git(repo, "add", "src/worker2.py")
    _git(repo, "commit", "-m", "update worker2 #1")
    _write(worker2, "def run() -> int:\n    return 21\n")
    _git(repo, "add", "src/worker2.py")
    _git(repo, "commit", "-m", "update worker2 #2")

    drifted, drift_reason = evaluate_memory_freshness(
        repo,
        mem_fm,
        catalog_ids=set(),
        today=date(2026, 12, 10),
        commit_drift_threshold=2,
    )
    assert drifted == "stale", (drifted, drift_reason)
    assert "2 commits modified target path(s)" in drift_reason

    # Deleting both matched worker files marks the char-class glob missing/stale
    worker1.unlink()
    worker2.unlink()
    miss_after_del, _ = _check_target_paths(repo, ["src/worker[0-9].py"])
    assert miss_after_del == ["src/worker[0-9].py"]

    # 3. MEM-PRESERVE-LITERAL-BRACKETED-ROUTE-79D7: literal [locale] route preservation remains airtight
    assert _check_target_paths(repo, ["app/[locale]/page.tsx"]) == ([], [":(literal)app/[locale]/page.tsx"])
    locale_page.unlink()
    assert _check_target_paths(repo, ["app/[locale]/page.tsx"]) == (["app/[locale]/page.tsx"], [])

    # Deleting app/[locale]/worker1.tsx MUST NOT fall back to app/a/worker1.tsx!
    locale_worker.unlink()
    assert _check_target_paths(repo, ["app/[locale]/worker[0-9].tsx"]) == (["app/[locale]/worker[0-9].tsx"], [])

    # Path anchor scoring also preserves literal [locale] routes while supporting char-class globs
    assert _best_path_anchor_score(["app/[locale]/page.tsx"], ["app/a/page.tsx"]) == 0
    assert _best_path_anchor_score(["app/[locale]/page.tsx"], ["app/[locale]/page.tsx"]) > 0
    assert _best_path_anchor_score(["src/worker[0-9].py"], ["src/worker1.py"]) > 0


# ---------------------------------------------------------------------------
# F8 [HIGH]: workspace.tests.include directory symlink canonicalization & isolation
# ---------------------------------------------------------------------------


def test_f8_tests_include_dir_symlink_no_dirty_loop_and_no_duplicate_indexing(tmp_path: Path) -> None:
    repo = tmp_path / "repo_f8_test_inc_sym"
    eidos_dir = _bootstrap_minimal_repo(repo)
    _write(repo / "src" / "app.py", "def run() -> int:\n    return 1\n")

    # 1. Valid intra-repo QA directory + symlink pointing to it
    real_qa = repo / "real_qa"
    _write(real_qa / "test_foo.py", "def test_foo():\n    assert True\n")
    qa_link = repo / "qa_link"
    qa_link.symlink_to(real_qa)

    # 2. Excluded directory + symlink pointing to it
    gen_qa = repo / "generated" / "qa"
    _write(gen_qa / "test_gen.py", "def test_gen():\n    assert True\n")
    gen_link = repo / "gen_link"
    gen_link.symlink_to(gen_qa)

    # 3. Lexical excluded symlink pointing to a non-excluded directory
    excl_link = repo / "excluded_link"
    excl_link.symlink_to(real_qa)

    # 4. Nested subproject directory + symlink pointing inside it
    _write(
        repo / "subproj" / "eidos" / "system.adoc",
        "---\ntype: product/system\nid: SYS-SUB\ntitle: Sub\nstatus: active\n---\n= Sub\n",
    )
    sub_qa = repo / "subproj" / "qa"
    _write(sub_qa / "test_sub.py", "def test_sub():\n    assert True\n")
    nested_link = repo / "nested_link"
    nested_link.symlink_to(sub_qa)

    # 5. Bounce-back parent symlink + symlinked subdir nested inside real_qa
    parent_link = repo / "parent_link"
    parent_link.symlink_to(tmp_path)
    (real_qa / "sub_gen_link").symlink_to(gen_qa)
    (real_qa / "sub_nested_link").symlink_to(sub_qa)

    _write(
        eidos_dir / "eidos.yaml",
        "workspace:\n"
        "  exclude:\n"
        "    - generated/**\n"
        "    - excluded_link/**\n"
        "  tests:\n"
        "    include:\n"
        "      - qa_link/**\n"
        "      - gen_link/**\n"
        "      - excluded_link/**\n"
        "      - nested_link/**\n"
        f"      - parent_link/{repo.name}/real_qa/**\n",
    )

    # Direct unit test on _extract_test_include_targets
    nested_strs = {os.path.normpath(str((repo / "subproj").resolve()))}
    inc_dirs, inc_files = _extract_test_include_targets(
        repo,
        (
            "qa_link/**",
            "gen_link/**",
            "excluded_link/**",
            "nested_link/**",
            f"parent_link/{repo.name}/real_qa/**",
        ),
        nested_strs,
        ("generated/**", "excluded_link/**"),
    )
    assert inc_dirs == [os.path.normpath(str(real_qa.resolve()))]
    assert inc_files == []

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()
        indexed = {r[0]: r[1] for r in conn.execute("SELECT rel_path, doc_type FROM indexed_files;").fetchall()}

        # real_qa/test_foo.py indexed ONCE under its canonical path; symlinked/excluded/nested paths absent
        assert indexed.get("real_qa/test_foo.py") == "code/test"
        for forbidden in (
            "qa_link/test_foo.py",
            "gen_link/test_gen.py",
            "generated/qa/test_gen.py",
            "excluded_link/test_foo.py",
            "nested_link/test_sub.py",
            "subproj/qa/test_sub.py",
            "real_qa/sub_gen_link/test_gen.py",
            "real_qa/sub_nested_link/test_sub.py",
        ):
            assert forbidden not in indexed, (forbidden, indexed)

        # No infinite dirty loop immediately after sync
        assert idx.is_dirty() == (False, [], [])
        second_stats = idx.sync()
        assert second_stats.was_clean is True
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# F9 [HIGH]: _reconcile_invariant_coverage validates test_binding via parse_test_binding
# ---------------------------------------------------------------------------


def test_f9_reconcile_invariant_coverage_rejects_malformed_and_placeholder_bindings(tmp_path: Path) -> None:
    repo = tmp_path / "repo_f9_malformed_tb"
    eidos_dir = _bootstrap_minimal_repo(repo)
    _write(repo / "src" / "app.py", "def run() -> int:\n    return 1\n")

    inv_empty_sym = _inv("MALFORMED-EMPTY-01")
    inv_tbd_sym = _inv("MALFORMED-TBD-02")
    inv_na_sym = _inv("MALFORMED-NA-03")
    inv_double_colon = _inv("MALFORMED-DC-04")
    inv_non_test_empty = _inv("MALFORMED-NONTEST-05")
    inv_valid_fn = _inv("VALID-FN-06")
    inv_valid_bare = _inv("VALID-BARE-07")

    _write(
        repo / "tests" / "test_a.py",
        "def test_ok():\n"
        f"    # {inv_empty_sym} {inv_tbd_sym} {inv_na_sym} {inv_double_colon} {inv_valid_fn} {inv_valid_bare}\n"
        "    assert True\n",
    )
    # Non-test-named file outside tests/ targeted ONLY by a malformed binding must never be indexed or mapped
    _write(
        repo / "custom" / "check_helper.py",
        f"def check_it():\n    # {inv_non_test_empty}\n    assert True\n",
    )

    _write(
        eidos_dir / "domains" / "core" / "capabilities" / "cap_f9.adoc",
        "---\n"
        "type: product/capability\n"
        "id: CAP-F9\n"
        "title: Malformed Test Bindings\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "technical:\n"
        "  containers: [CNT-APP]\n"
        "  invariants:\n"
        f"    - id: {inv_empty_sym}\n"
        '      rule: "Reject empty symbol after ::"\n'
        '      test_binding: "tests/test_a.py::"\n'
        f"    - id: {inv_tbd_sym}\n"
        "      rule: Reject TBD symbol\n"
        '      test_binding: "tests/test_a.py::TBD"\n'
        f"    - id: {inv_na_sym}\n"
        "      rule: Reject N/A symbol\n"
        '      test_binding: "tests/test_a.py::N/A"\n'
        f"    - id: {inv_double_colon}\n"
        '      rule: "Reject empty segment in ::"\n'
        '      test_binding: "tests/test_a.py::Cls::"\n'
        f"    - id: {inv_non_test_empty}\n"
        "      rule: Malformed binding must not insert symbol_mappings or index target file\n"
        '      test_binding: "custom/check_helper.py::"\n'
        f"    - id: {inv_valid_fn}\n"
        '      rule: "Valid file::func binding succeeds"\n'
        '      test_binding: "tests/test_a.py::test_ok"\n'
        f"    - id: {inv_valid_bare}\n"
        "      rule: Valid bare file binding succeeds\n"
        "      test_binding: tests/test_a.py\n"
        "---\n"
        "= Malformed Test Bindings\n",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()

        for bad_inv in (inv_empty_sym, inv_tbd_sym, inv_na_sym, inv_double_colon, inv_non_test_empty):
            row = conn.execute("SELECT data_json FROM entities WHERE id = ?;", (bad_inv,)).fetchone()
            assert row is not None
            data = parse_json_dict(row[0])
            assert data["has_test_coverage"] is False, (bad_inv, data)
            assert data["matching_tests"] == [], (bad_inv, data)

        # custom/check_helper.py must NOT be inserted into symbol_mappings, indexed_files, or test_binding_cache
        assert (
            conn.execute("SELECT COUNT(*) FROM symbol_mappings WHERE symbol = 'custom/check_helper.py';").fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM test_binding_cache WHERE file_path = 'custom/check_helper.py';"
            ).fetchone()[0]
            == 0
        )

        # Valid bindings still verify cleanly
        for ok_inv in (inv_valid_fn, inv_valid_bare):
            row = conn.execute("SELECT data_json FROM entities WHERE id = ?;", (ok_inv,)).fetchone()
            assert row is not None
            data = parse_json_dict(row[0])
            assert data["has_test_coverage"] is True, (ok_inv, data)
            assert data["matching_tests"], (ok_inv, data)

        # Consistent across _declared_invariant_test_binding_files and compute_governance_health
        assert _declared_invariant_test_binding_files(conn, repo, eidos_dir=eidos_dir) == {"tests/test_a.py"}
        health = compute_governance_health(conn, repo, eidos_dir)
        assert health["capabilities"]["total_invariants"] == 7
        assert health["capabilities"]["bound_invariants"] == 2
        assert idx.is_dirty() == (False, [], [])
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# F10 [MEDIUM]: parse_test_binding & is_test_binding_path_allowed reject .. and bounce-back symlinks
# ---------------------------------------------------------------------------


def test_f10_test_binding_rejects_parent_traversal_and_bounce_back_symlinks(tmp_path: Path) -> None:
    outside_dir = tmp_path / "outside_f10"
    outside_dir.mkdir(parents=True)

    repo = tmp_path / "repo_f10_tb"
    eidos_dir = _bootstrap_minimal_repo(repo)
    _write(repo / "tests" / "test_a.py", "def test_ok():\n    assert True\n")
    _write(
        eidos_dir / "eidos.yaml",
        "workspace:\n  tests:\n    exclude:\n      - tests/excluded.py\n",
    )
    _write(repo / "tests" / "excluded.py", "def test_excl():\n    assert True\n")

    # Bounce-back symlink vectors: escape_dir -> tmp_path (and outside_dir/back -> repo)
    (repo / "escape_dir").symlink_to(tmp_path)
    (outside_dir / "back_to_repo").symlink_to(repo)
    (repo / "tests" / "out_link").symlink_to(outside_dir)
    # Valid intra-repo symlink
    (repo / "tests" / "link_valid.py").symlink_to(repo / "tests" / "test_a.py")

    # 1. parse_test_binding rejects any '..' segment (both bare and file::sym, POSIX & Windows)
    for bad_tb in (
        "tests/../tests/test_a.py::test_ok",
        r"tests\..\tests\test_a.py::test_ok",
        f"escape_dir/../../{repo.name}/tests/test_a.py::test_ok",
        "../outside.py::test_ok",
        "./../outside.py::test_ok",
        "..::test_ok",
        ".::test_ok",
    ):
        assert parse_test_binding(bad_tb) is None, bad_tb
        assert parse_test_binding(bad_tb, allow_bare_file=True) is None, bad_tb

    for bad_bare in ("tests/../tests/test_a.py", "..", ".", "../outside.py"):
        assert parse_test_binding(bad_bare, allow_bare_file=True) is None, bad_bare

    # Valid relative paths remain accepted
    assert parse_test_binding("./tests/test_a.py::test_ok") == ("tests/test_a.py", "test_ok")
    assert parse_test_binding("./tests/test_a.py", allow_bare_file=True) == ("tests/test_a.py", "")
    assert parse_test_binding("tests/[...doc-id]/test_a.py::test_ok") == ("tests/[...doc-id]/test_a.py", "test_ok")

    # 2. is_test_binding_path_allowed rejects '..' and step-wise escaping/bounce-back symlinks
    for bad_path in (
        "tests/../tests/test_a.py",
        r"tests\..\tests\test_a.py",
        f"escape_dir/../../{repo.name}/tests/test_a.py",
        f"escape_dir/{repo.name}/tests/test_a.py",
        "tests/out_link/back_to_repo/tests/test_a.py",
        "tests/./excluded.py",
        ".",
        "..",
    ):
        assert is_test_binding_path_allowed(bad_path, repo, eidos_dir=eidos_dir) == (False, None), bad_path

    # Valid contained paths (including ./ prefix and intra-repo symlink) remain allowed
    ok_rel, abs_rel = is_test_binding_path_allowed("./tests/test_a.py", repo, eidos_dir=eidos_dir)
    assert ok_rel is True and abs_rel == (repo / "tests" / "test_a.py").resolve()
    ok_sym, abs_sym = is_test_binding_path_allowed("tests/link_valid.py", repo, eidos_dir=eidos_dir)
    assert ok_sym is True and abs_sym == (repo / "tests" / "test_a.py").resolve()


# ---------------------------------------------------------------------------
# F12 [MEDIUM]: Catch-all kebab-case route segments ([...doc-id]) are not char classes
# ---------------------------------------------------------------------------


def test_f12_catch_all_kebab_route_segments_not_misclassified_as_char_classes(tmp_path: Path) -> None:
    # 1. Direct unit assertions on _is_char_class_bracket_segment
    for route_seg in (
        "[...doc-id]",
        "[...app-slug]",
        "[...file-path]",
        "[...slug]",
        "[[...doc-id]]",
        "[doc-id]",
        "[locale]",
        "[id]",
        "[pk]",
    ):
        assert _is_char_class_bracket_segment(route_seg) is False, route_seg

    for cc_seg in ("[ab]", "mod_[a-z].py", "[0-9]", "[!0]", "[^a]", "worker[123].py", "[...doc-id]_[0-9].tsx"):
        assert _is_char_class_bracket_segment(cc_seg) is True, cc_seg

    # 2. Globbing & memory freshness preserve literal [...doc-id] without matching single-char dirs (e.g. 'e' in c-i)
    repo = tmp_path / "repo_f12_kebab_routes"
    doc_page = _write(repo / "app" / "[...doc-id]" / "page.tsx", "export default 'doc';\n")
    _write(repo / "app" / "e" / "page.tsx", "export default 'e';\n")
    slug_page = _write(repo / "apps" / "web" / "[...app-slug]" / "page.tsx", "export default 'slug';\n")
    _write(repo / "apps" / "web" / "p" / "page.tsx", "export default 'p';\n")

    hits, eff = _glob_with_literal_brackets(repo.resolve(), "apps/*/[...app-slug]/page.tsx")
    assert hits == [slug_page.resolve()]
    assert "[[]...app-slug[]]" in eff

    assert _check_target_paths(repo, ["app/[...doc-id]/page.tsx"]) == ([], [":(literal)app/[...doc-id]/page.tsx"])
    doc_page.unlink()
    # Deleting app/[...doc-id]/page.tsx MUST NOT be masked by app/e/page.tsx (where 'e' lies in range 'c-i')!
    assert _check_target_paths(repo, ["app/[...doc-id]/page.tsx"]) == (["app/[...doc-id]/page.tsx"], [])


# ---------------------------------------------------------------------------
# F13 [MEDIUM]: tokens.manifest lookup rejects escaping symlinks, broken symlinks, and ELOOP cycles
# ---------------------------------------------------------------------------


def test_f13_tokens_manifest_context_lookup_rejects_escaping_broken_and_looping_symlinks(tmp_path: Path) -> None:
    outside_tokens = _write(
        tmp_path / "outside_tokens.json",
        '{"color": {"brand": {"$type": "color", "$value": "#000000"}}}\n',
    )
    repo = tmp_path / "repo_f13_manifest_sym"
    eidos_dir = _bootstrap_minimal_repo(repo)
    valid_json = '{"color": {"primary": {"$type": "color", "$value": "#112233"}}}\n'

    # Legitimate existing file, legitimate intra-repo symlink, and legitimate non-existent planned file
    _write(eidos_dir / "design" / "systems" / "valid" / "tokens.json", valid_json)
    real_shared_tokens = _write(repo / "shared" / "tokens.json", valid_json)
    intra_dir = eidos_dir / "design" / "systems" / "intra"
    intra_dir.mkdir(parents=True, exist_ok=True)
    (intra_dir / "tokens_link.json").symlink_to(real_shared_tokens)

    # Escaping file symlink
    esc_dir = eidos_dir / "design" / "systems" / "escape"
    esc_dir.mkdir(parents=True, exist_ok=True)
    (esc_dir / "escape_tokens.json").symlink_to(outside_tokens)

    # ELOOP file cycle
    loop_dir = eidos_dir / "design" / "systems" / "loop"
    loop_dir.mkdir(parents=True, exist_ok=True)
    os.symlink("loop_b.json", loop_dir / "loop_a.json")
    os.symlink("loop_a.json", loop_dir / "loop_b.json")

    # ELOOP intermediate directory cycle
    os.symlink("cyc_b", repo / "cyc_a")
    os.symlink("cyc_a", repo / "cyc_b")

    # Bounce-back intermediate symlink escaping to tmp_path and re-entering repo
    (repo / "parent_link").symlink_to(tmp_path)

    # Broken intra-repo symlink
    broken_dir = eidos_dir / "design" / "systems" / "broken"
    broken_dir.mkdir(parents=True, exist_ok=True)
    (broken_dir / "broken.json").symlink_to(broken_dir / "missing.json")

    for ds_id, ds_fp, manifest in (
        ("DS-VALID", eidos_dir / "design" / "systems" / "valid" / "system.adoc", "tokens.json"),
        ("DS-INTRA", intra_dir / "system.adoc", "tokens_link.json"),
        ("DS-PLANNED", eidos_dir / "design" / "systems" / "planned" / "system.adoc", "planned_tokens.json"),
        ("DS-ESCAPE", esc_dir / "system.adoc", "escape_tokens.json"),
        ("DS-LOOP", loop_dir / "system.adoc", "loop_a.json"),
        ("DS-DIR-LOOP", eidos_dir / "design" / "systems" / "dirloop" / "system.adoc", "cyc_a/tokens.json"),
        (
            "DS-BOUNCE",
            eidos_dir / "design" / "systems" / "bounce" / "system.adoc",
            f"parent_link/{repo.name}/shared/tokens.json",
        ),
        ("DS-BROKEN", broken_dir / "system.adoc", "broken.json"),
    ):
        _write(
            ds_fp,
            "---\n"
            "type: design/system\n"
            f"id: {ds_id}\n"
            f"title: {ds_id}\n"
            "status: active\n"
            "tokens:\n"
            f"  manifest: {manifest}\n"
            "---\n"
            f"= {ds_id}\n",
        )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()

        # Escaping, looping, bounce-back, and broken symlinks must NEVER match via lexical_cands fallback
        for query_file, forbidden_ds in (
            ("eidos/design/systems/escape/escape_tokens.json", "DS-ESCAPE"),
            ("eidos/design/systems/loop/loop_a.json", "DS-LOOP"),
            ("cyc_a/tokens.json", "DS-DIR-LOOP"),
            (f"parent_link/{repo.name}/shared/tokens.json", "DS-BOUNCE"),
            ("shared/tokens.json", "DS-BOUNCE"),
            ("eidos/design/systems/broken/broken.json", "DS-BROKEN"),
        ):
            sl = idx.get_tiered_context_slice(files=[query_file], tier="guardrails", use_semantic=False)
            assert forbidden_ds not in sl.matched_reasons, (query_file, forbidden_ds, sl.matched_reasons)

        # Legitimate existing file, contained intra-repo symlink target, and non-existent planned file still match!
        for query_file, expected_ds in (
            ("eidos/design/systems/valid/tokens.json", "DS-VALID"),
            ("shared/tokens.json", "DS-INTRA"),
            ("eidos/design/systems/planned/planned_tokens.json", "DS-PLANNED"),
        ):
            sl = idx.get_tiered_context_slice(files=[query_file], tier="guardrails", use_semantic=False)
            assert expected_ds in sl.matched_reasons, (query_file, expected_ds, sl.matched_reasons)
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# F14 [MEDIUM]: Intra-repo symlink in component source_path stays clean post-sync
# ---------------------------------------------------------------------------


def test_f14_component_source_path_intra_repo_symlink_clean_post_sync(tmp_path: Path) -> None:
    outside_py = _write(tmp_path / "outside_f14.py", "SECRET = 1\n")
    repo = tmp_path / "repo_f14_source_sym"
    eidos_dir = _bootstrap_minimal_repo(repo)
    _write(eidos_dir / "eidos.yaml", "workspace:\n  exclude:\n    - generated/**\n")

    _write(repo / "src" / "main.py", "def main() -> int:\n    return 0\n")
    real_mod = _write(repo / "real_pkg" / "mod.py", "def compute() -> int:\n    return 42\n")
    gen_mod = _write(repo / "generated" / "gen.py", "def gen() -> int:\n    return 1\n")
    _write(
        repo / "subproj" / "eidos" / "system.adoc",
        "---\ntype: product/system\nid: SYS-SUB14\ntitle: Sub14\nstatus: active\n---\n= Sub14\n",
    )
    sub_mod = _write(repo / "subproj" / "sub.py", "def sub() -> int:\n    return 2\n")

    alias_dir = repo / "alias_pkg"
    alias_dir.mkdir(parents=True)
    alias_link = alias_dir / "link.py"
    alias_link.symlink_to(real_mod)
    (alias_dir / "excl_link.py").symlink_to(gen_mod)
    (alias_dir / "nested_link.py").symlink_to(sub_mod)
    (alias_dir / "esc_link.py").symlink_to(outside_py)
    (repo / "generated" / "in_excl_link.py").symlink_to(real_mod)

    # Direct unit checks on _validate_contained_spec_path with preserve_symlink=True vs False
    root_res = repo.resolve()
    assert (
        _validate_contained_spec_path(
            "alias_pkg/link.py",
            root_res,
            allow_glob=False,
            preserve_symlink=True,
            ws_exclude=("generated/**",),
            nested_prefixes=("subproj/",),
        )
        == "alias_pkg/link.py"
    )
    assert (
        _validate_contained_spec_path(
            "alias_pkg/link.py",
            root_res,
            allow_glob=False,
            preserve_symlink=False,
            ws_exclude=("generated/**",),
            nested_prefixes=("subproj/",),
        )
        == "real_pkg/mod.py"
    )
    for bad_sp in (
        "alias_pkg/excl_link.py",
        "alias_pkg/nested_link.py",
        "alias_pkg/esc_link.py",
        "generated/in_excl_link.py",
    ):
        assert (
            _validate_contained_spec_path(
                bad_sp,
                root_res,
                allow_glob=False,
                preserve_symlink=True,
                ws_exclude=("generated/**",),
                nested_prefixes=("subproj/",),
            )
            is None
        ), bad_sp

    # Component declaring intra-repo symlink source_path
    _write(
        eidos_dir / "architecture" / "components" / "alias.adoc",
        "---\n"
        "type: tech/component\n"
        "id: CMP-ALIAS\n"
        "title: Alias Component\n"
        "container: CNT-APP\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "source_path: alias_pkg/link.py\n"
        "---\n"
        "= Alias Component\n",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()

        # All symbol_mappings kinds for CMP-ALIAS use the consistent lexical symlink path
        alias_mappings = {
            (r[0], r[1])
            for r in conn.execute("SELECT symbol, kind FROM symbol_mappings WHERE entity_id = 'CMP-ALIAS';").fetchall()
        }
        assert ("alias_pkg/link.py", "source_path") in alias_mappings
        assert ("alias_pkg/link.py", "package_path") in alias_mappings
        assert ("alias_pkg/link.py", "owned_path") in alias_mappings
        assert not any(sym == "real_pkg/mod.py" for sym, _ in alias_mappings), alias_mappings

        indexed = {r[0]: r[1] for r in conn.execute("SELECT rel_path, doc_id FROM indexed_files;").fetchall()}
        assert indexed.get("alias_pkg/link.py") == "CMP-ALIAS"
        assert "real_pkg/mod.py" not in indexed

        # Immediate post-sync dirty check is completely clean (zero churn!)
        assert idx.is_dirty() == (False, [], [])
        assert idx.sync().was_clean is True

        # Modifying the underlying file updates alias_pkg/link.py cleanly and returns to clean state
        _write(real_mod, "def compute() -> int:\n    return 99\n")
        dirty, to_update, deleted = idx.is_dirty()
        assert dirty is True
        assert deleted == []
        assert any(p.as_posix().endswith("alias_pkg/link.py") for p in to_update), to_update
        idx.sync()
        assert idx.is_dirty() == (False, [], [])
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Review Finding 4 [HIGH]: Monorepo subproject isolation in invariants, git discovery, affected_tests
# ---------------------------------------------------------------------------


def test_review_f4_monorepo_subproject_isolation_invariants_git_and_affected_tests(tmp_path: Path) -> None:
    """Finding 4: is_test_binding_path_allowed, vcs/invariants, project_git, and affected_tests enforce nested isolation."""
    outside_test = _write(tmp_path / "outside_f4_test.py", "def test_ext():\n    assert True\n")

    repo = tmp_path / "repo_f4_mono"
    eidos_dir = _bootstrap_minimal_repo(repo)
    _write(repo / "src" / "app.py", "def run() -> int:\n    return 1\n")

    # Nested independent subproject under services/billing/
    billing_root = repo / "services" / "billing"
    billing_eidos = _bootstrap_minimal_repo(billing_root)
    inv_nested = _inv("F4-NESTED-01")
    inv_link = _inv("F4-LINK-02")
    inv_root = _inv("F4-ROOT-03")
    inv_billing_own = _inv("F4-BILL-OWN-04")

    nested_test = _write(
        billing_root / "tests" / "test_bill.py",
        f"def test_bill():\n    # {inv_nested} {inv_link} {inv_billing_own}\n    assert True\n",
    )
    root_test = _write(
        repo / "tests" / "test_root.py",
        f"def test_root_ok():\n    # {inv_root}\n    assert True\n",
    )

    # Cross-boundary & escaping symlinks
    (repo / "tests" / "link_to_billing.py").symlink_to(nested_test)
    (billing_root / "tests" / "link_to_root.py").symlink_to(root_test)
    (repo / "tests" / "link_outside.py").symlink_to(outside_test)

    _write(
        eidos_dir / "domains" / "core" / "capabilities" / "f4_root.adoc",
        "---\n"
        "type: product/capability\n"
        "id: CAP-F4-ROOT\n"
        "title: Root Isolation\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "technical:\n"
        "  containers: [CNT-APP]\n"
        "  invariants:\n"
        f"    - id: {inv_nested}\n"
        "      rule: Nested subproject test binding rejected\n"
        "      test_binding: services/billing/tests/test_bill.py::test_bill\n"
        f"    - id: {inv_link}\n"
        "      rule: Symlink to nested subproject test binding rejected\n"
        "      test_binding: tests/link_to_billing.py::test_bill\n"
        f"    - id: {inv_root}\n"
        "      rule: Root test binding accepted\n"
        "      test_binding: tests/test_root.py::test_root_ok\n"
        "---\n"
        "= Root Isolation\n",
    )
    _write(
        billing_eidos / "domains" / "core" / "capabilities" / "f4_bill.adoc",
        "---\n"
        "type: product/capability\n"
        "id: CAP-F4-BILL\n"
        "title: Billing Own\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "technical:\n"
        "  containers: [CNT-APP]\n"
        "  invariants:\n"
        f"    - id: {inv_billing_own}\n"
        "      rule: Subproject own test binding accepted\n"
        "      test_binding: tests/test_bill.py::test_bill\n"
        "---\n"
        "= Billing Own\n",
    )

    # 1. Direct is_test_binding_path_allowed checks (root vs subproject-scoped)
    assert is_test_binding_path_allowed("services/billing/tests/test_bill.py", repo, eidos_dir=eidos_dir) == (
        False,
        None,
    )
    assert is_test_binding_path_allowed("tests/link_to_billing.py", repo, eidos_dir=eidos_dir) == (False, None)
    assert is_test_binding_path_allowed("services/billing/tests/link_to_root.py", repo, eidos_dir=eidos_dir) == (
        False,
        None,
    )
    assert is_test_binding_path_allowed("tests/link_outside.py", repo, eidos_dir=eidos_dir) == (False, None)
    assert is_test_binding_path_allowed("tests/test_root.py", repo, eidos_dir=eidos_dir)[0] is True
    # Subproject-scoped invocation remains 100% unaffected
    assert is_test_binding_path_allowed("tests/test_bill.py", billing_root, eidos_dir=billing_eidos)[0] is True

    # 2. Non-git get_tracked_files and discover_polyglot_test_files exclude nested & escaping symlinks
    nongit_tracked = set(get_tracked_files(repo, eidos_dir=eidos_dir))
    assert "tests/test_root.py" in nongit_tracked
    for forbidden in (
        "services/billing/tests/test_bill.py",
        "tests/link_to_billing.py",
        "tests/link_outside.py",
    ):
        assert forbidden not in nongit_tracked, (forbidden, nongit_tracked)
    nongit_tests = discover_polyglot_test_files(repo, eidos_dir=eidos_dir)
    assert "tests/test_root.py" in nongit_tests
    assert "tests/link_to_billing.py" not in nongit_tests
    assert "services/billing/tests/test_bill.py" not in nongit_tests

    # 3. Git-initialized repo: tracked + untracked symlinks to nested/outside also excluded
    _git(repo, "init")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial monorepo")
    # Also add an untracked symlink pointing to nested subproject
    (repo / "tests" / "untracked_link_to_billing.py").symlink_to(nested_test)

    git_tracked = set(get_tracked_files(repo, eidos_dir=eidos_dir))
    assert "tests/test_root.py" in git_tracked
    for forbidden in (
        "services/billing/tests/test_bill.py",
        "tests/link_to_billing.py",
        "tests/untracked_link_to_billing.py",
        "tests/link_outside.py",
    ):
        assert forbidden not in git_tracked, (forbidden, git_tracked)

    git_tests = discover_polyglot_test_files(repo, eidos_dir=eidos_dir)
    assert "tests/test_root.py" in git_tests
    assert "tests/link_to_billing.py" not in git_tests
    assert "tests/untracked_link_to_billing.py" not in git_tests
    assert "services/billing/tests/test_bill.py" not in git_tests

    # 4. vcs/invariants.py: extract_invariants_and_verify & _verify_single_invariant reject nested & symlink bindings
    traces = {t.invariant_id: t for t in extract_invariants_and_verify(eidos_dir, repo)}
    assert traces[inv_nested].has_test_coverage is False
    assert traces[inv_link].has_test_coverage is False
    assert traces[inv_root].has_test_coverage is True
    assert traces[inv_root].matching_tests == ["tests/test_root.py::test_root_ok"]

    assert _verify_single_invariant(inv_nested, "services/billing/tests/test_bill.py::test_bill", repo, {}, {}) == []
    assert _verify_single_invariant(inv_link, "tests/link_to_billing.py::test_bill", repo, {}, {}) == []

    # Subproject-scoped extract_invariants_and_verify succeeds on its own tests/test_bill.py
    bill_traces = {t.invariant_id: t for t in extract_invariants_and_verify(billing_eidos, billing_root)}
    assert bill_traces[inv_billing_own].has_test_coverage is True
    assert bill_traces[inv_billing_own].matching_tests == ["tests/test_bill.py::test_bill"]

    # End-to-end detect_drift also rejects nested & symlinked bindings on root while verifying subproject own binding
    root_drift = detect_drift(repo, uncommitted=True, eidos_dir=eidos_dir)
    uncovered_root_ids = {inv.invariant_id for inv in root_drift.uncovered_invariants}
    assert inv_nested in uncovered_root_ids
    assert inv_link in uncovered_root_ids
    assert inv_root not in uncovered_root_ids

    bill_drift = detect_drift(billing_root, uncommitted=True, eidos_dir=billing_eidos)
    uncovered_bill_ids = {inv.invariant_id for inv in bill_drift.uncovered_invariants}
    assert inv_billing_own not in uncovered_bill_ids

    # 5. compute_affected_tests filters out nested/cross-boundary test_binding targets
    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()
        affected = compute_affected_tests(conn, repo, eidos_dir, ["src/app.py"], include_cochange=False)
        targets = [item["target"] for item in affected]
        assert "tests/test_root.py::test_root_ok" in targets
        assert "services/billing/tests/test_bill.py::test_bill" not in targets
        assert "tests/link_to_billing.py::test_bill" not in targets
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Review Finding 5 [MEDIUM]: _resolve_contained_spec_file requires lexical containment
# ---------------------------------------------------------------------------


def test_review_f5_resolve_contained_spec_file_rejects_external_and_relative_reenter_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding 5: _resolve_contained_spec_file rejects external symlinks pointing in and relative re-entering paths."""
    repo = tmp_path / "repo_f5_spec_contain"
    eidos_dir = _bootstrap_minimal_repo(repo)
    eidos_res = eidos_dir.resolve()
    root_res = repo.resolve()

    # 1. External symlink outside eidos/ pointing INTO eidos/system.adoc
    ext_in_link = tmp_path / "ext_in_link.adoc"
    ext_in_link.symlink_to(eidos_dir / "system.adoc")

    # 2. Relative path traversing eidos/parent_link -> tmp_path and re-entering eidos/system.adoc
    (eidos_dir / "parent_link").symlink_to(tmp_path)
    monkeypatch.chdir(repo)
    rel_reenter = Path(f"eidos/parent_link/{repo.name}/eidos/system.adoc")
    rel_dotdot = Path("eidos/parent_link/../system.adoc")
    rel_valid = Path("eidos/system.adoc")

    assert _resolve_contained_spec_file(ext_in_link, eidos_res, root_res, eidos_dir=eidos_dir) is None
    assert _resolve_contained_spec_file(rel_reenter, eidos_res, root_res, eidos_dir=eidos_dir) is None
    assert _resolve_contained_spec_file(rel_dotdot, eidos_res, root_res, eidos_dir=eidos_dir) is None
    assert _resolve_contained_spec_file(rel_valid, eidos_res, root_res, eidos_dir=eidos_dir) == (
        eidos_res / "system.adoc"
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()
        idx.sync(dirty_state=(True, [ext_in_link, rel_reenter], []))
        indexed_paths = {r[0] for r in conn.execute("SELECT rel_path FROM indexed_files;").fetchall()}
        assert str(ext_in_link) not in indexed_paths
        assert not any("ext_in_link" in p or "parent_link" in p for p in indexed_paths), indexed_paths
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Review Finding 6 [HIGH/MEDIUM]: [^...] negation, 2-letter routes, and no-raw-fallback globbing
# ---------------------------------------------------------------------------


def test_review_f6_caret_negation_two_letter_routes_and_glob_no_raw_fallback(tmp_path: Path) -> None:
    """Finding 6: [^...] matches [!...] identically in Python & Git; 2-letter routes stay literal; no raw fallback."""
    repo = tmp_path / "repo_f6_globs"
    eidos_dir = _bootstrap_minimal_repo(repo)

    worker1 = _write(repo / "src" / "worker1.py", "def w1() -> int:\n    return 1\n")
    worker2 = _write(repo / "src" / "worker2.py", "def w2() -> int:\n    return 2\n")
    worker9 = _write(repo / "src" / "worker9.py", "def w9() -> int:\n    return 9\n")

    en_page = _write(repo / "app" / "[en]" / "page.tsx", "export default 'en';\n")
    _write(repo / "app" / "e" / "page.tsx", "export default 'e';\n")
    locale_worker = _write(repo / "app" / "[locale]" / "worker1.tsx", "export const W = 1;\n")
    _write(repo / "app" / "a" / "worker1.tsx", "export const WA = 1;\n")

    _git(repo, "init")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")
    head_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()

        # 1. Caret negation [^9] behaves identically to [!9] in expansion, _check_target_paths, and Git freshness
        assert _expand_context_file_pattern(repo, conn, "src/worker[^9].py") == [
            "src/worker1.py",
            "src/worker2.py",
        ]
        assert _check_target_paths(repo, ["src/worker[^9].py"]) == ([], [":(glob)src/worker[!9].py"])

        mem_fm = {
            "targets": {"paths": ["src/worker[^9].py"]},
            "verified_at": "2026-12-09",
            "verified_commit": head_sha,
        }
        assert (
            evaluate_memory_freshness(
                repo, mem_fm, catalog_ids=set(), today=date(2026, 12, 10), commit_drift_threshold=1
            )[0]
            == "fresh"
        )

        # Commit touching ONLY worker9.py must NOT trigger drift on src/worker[^9].py
        _write(worker9, "def w9() -> int:\n    return 99\n")
        _git(repo, "add", "src/worker9.py")
        _git(repo, "commit", "-m", "update worker9 only")
        assert (
            evaluate_memory_freshness(
                repo, mem_fm, catalog_ids=set(), today=date(2026, 12, 10), commit_drift_threshold=1
            )[0]
            == "fresh"
        )

        # Commit touching worker1.py DOES trigger drift on src/worker[^9].py
        _write(worker1, "def w1() -> int:\n    return 11\n")
        _git(repo, "add", "src/worker1.py")
        _git(repo, "commit", "-m", "update worker1")
        st_drift, _ = evaluate_memory_freshness(
            repo, mem_fm, catalog_ids=set(), today=date(2026, 12, 10), commit_drift_threshold=1
        )
        assert st_drift == "stale"

        # Removing worker1 & worker2 (leaving only worker9.py) marks src/worker[^9].py missing (not matching worker9)
        worker1.unlink()
        worker2.unlink()
        assert _check_target_paths(repo, ["src/worker[^9].py"]) == (["src/worker[^9].py"], [])

        # 2. 2-letter Next.js/SvelteKit literal routes ([en], [to], [ui], [db], [me]) are NOT char classes,
        #    while contiguous alphabetical pairs ([ab], [bc], [xy]) remain char classes
        for route_seg in ("[en]", "[to]", "[ui]", "[db]", "[me]", "[fr]", "[de]", "[id]", "[pk]"):
            assert _is_char_class_bracket_segment(route_seg) is False, route_seg
        for cc_seg in ("[ab]", "[bc]", "[xy]", "shard_[ab].py", "shard_[en].py", "worker[^9].py", "worker[!9].py"):
            assert _is_char_class_bracket_segment(cc_seg) is True, cc_seg

        assert _check_target_paths(repo, ["app/[en]/page.tsx"]) == ([], [":(literal)app/[en]/page.tsx"])
        en_page.unlink()
        (repo / "app" / "[en]").rmdir()
        assert _check_target_paths(repo, ["app/[en]/page.tsx"]) == (["app/[en]/page.tsx"], [])
        assert _best_path_anchor_score(["app/[en]/page.tsx"], ["app/e/page.tsx"]) == 0

        # 3. _glob_with_literal_brackets & _expand_context_file_pattern never fall back to raw glob when route escaped
        locale_worker.unlink()
        hits_after_del, _ = _glob_with_literal_brackets(repo.resolve(), "app/[locale]/worker[0-9].tsx")
        assert hits_after_del == []
        expanded_after_del = _expand_context_file_pattern(repo, conn, "app/[locale]/worker[0-9].tsx")
        assert "app/a/worker1.tsx" not in expanded_after_del, expanded_after_del
    finally:
        idx.close()
