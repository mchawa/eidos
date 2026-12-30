"""Tests for SpecDelta verification, stacked/ready-to-apply deltas, invariant traceability, and memory advisories."""

from pathlib import Path

import orjson
import pytest
from typer.testing import CliRunner

from eidos.cli.main import app
from eidos.vcs.drift import detect_drift

runner = CliRunner()


def _patch_versions(monkeypatch, fn):
    monkeypatch.setattr("eidos.vcs.drift._materialize_head_snapshot", lambda *args, **kwargs: None)
    monkeypatch.setattr("eidos.vcs.drift._get_file_versions", fn)
    monkeypatch.setattr(
        "eidos.vcs.drift._get_files_versions_batch",
        lambda repo_root, rel_paths, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: {
            p: fn(repo_root, p, base_ref=base_ref, head_ref=head_ref, uncommitted=uncommitted, merge_base=merge_base)
            for p in rel_paths
        },
    )


_SPEC_REL = "eidos/architecture/containers/x.md"
_SPEC_BASE = """---
type: tech/container
id: CNT-X
title: X
container_type: service
runtime: Python
source_path: src/pkg
---
# X

Original prose.
"""
_CODE_OLD = "def existing():\n    return 1\n"
_CODE_WITH_CLASS = _CODE_OLD + "\n\nclass Foo:\n    def run(self):\n        return 1\n"


def _diff_aware_env(tmp_path, monkeypatch, changed, versions, spec_text=_SPEC_BASE, extra_files=None):
    """Tmp repo with one container (CNT-X owning src/pkg) and mocked git diff / file versions."""
    eidos_dir = tmp_path / "eidos"
    (eidos_dir / "architecture" / "containers").mkdir(parents=True)
    (tmp_path / "src" / "pkg").mkdir(parents=True)
    (tmp_path / _SPEC_REL).write_text(spec_text, encoding="utf-8")
    (tmp_path / "src" / "pkg" / "svc.py").write_text(_CODE_WITH_CLASS, encoding="utf-8")
    for rel, content in (extra_files or {}).items():
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    monkeypatch.setattr(
        "eidos.vcs.drift.get_git_diff_files",
        lambda repo_root, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: list(changed),
    )
    _patch_versions(
        monkeypatch,
        lambda repo_root, rel_path, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: versions.get(
            rel_path, (None, None)
        ),
    )
    return eidos_dir


def test_polyglot_invariant_test_scanning(tmp_path):
    """Verify Initiative D: extract_invariants_and_verify accurately traces invariants across polyglot test suites."""  # eidos:fixture
    from eidos.vcs.drift import extract_invariants_and_verify

    eidos_dir = tmp_path / "eidos"
    cap_dir = eidos_dir / "domains" / "polyglot"
    cap_dir.mkdir(parents=True)

    # Capability declaring invariants verified across languages
    (cap_dir / "cap-polyglot.md").write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-POLY-001\n"
        "title: Polyglot Test Coverage\n"
        "domain: DOM-TEST\n"
        "status: active\n"
        "business:\n"
        "  personas: []\n"
        "  jtbd: Verify polyglot suites\n"
        "technical:\n"
        "  containers: []\n"
        "  invariants:\n"
        "    - id: INV-TS-UNIT\n"
        "      rule: TS unit tests\n"
        "    - id: INV-GO-HANDLER\n"
        "      rule: Go handler tests\n"
        "    - id: INV-RS-INTEGRATION\n"
        "      rule: Rust integration tests\n"
        "    - id: INV-JAVA-SERVICE\n"
        "      rule: Java service tests\n"
        "    - id: INV-KT-SPEC\n"
        "      rule: Kotlin spec tests\n"
        "    - id: INV-UNCOVERED\n"
        "      rule: Should be uncovered\n"
        "---\n"
        "# Cap\n"
    )

    # Create polyglot test suite in tmp_path
    ts_file = tmp_path / "packages" / "client" / "src" / "client.test.ts"
    ts_file.parent.mkdir(parents=True)
    ts_file.write_text("// Test implementation verifying INV-TS-UNIT\n")

    go_file = tmp_path / "cmd" / "server" / "handler_test.go"
    go_file.parent.mkdir(parents=True)
    go_file.write_text("// Test verifying INV-GO-HANDLER\n")

    rs_file = tmp_path / "tests" / "integration.rs"
    rs_file.parent.mkdir(parents=True)
    rs_file.write_text("// Test verifying INV-RS-INTEGRATION\n")

    java_file = tmp_path / "src" / "test" / "java" / "OrderServiceTest.java"
    java_file.parent.mkdir(parents=True)
    java_file.write_text("// Test verifying INV-JAVA-SERVICE\n")

    kt_file = tmp_path / "src" / "test" / "kotlin" / "OrderSpec.kt"
    kt_file.parent.mkdir(parents=True)
    kt_file.write_text("// Test verifying INV-KT-SPEC\n")

    invariants = extract_invariants_and_verify(eidos_dir, tmp_path)
    inv_map = {inv.invariant_id: inv for inv in invariants}

    assert inv_map["INV-TS-UNIT"].has_test_coverage
    assert "packages/client/src/client.test.ts" in inv_map["INV-TS-UNIT"].matching_tests

    assert inv_map["INV-GO-HANDLER"].has_test_coverage
    assert "cmd/server/handler_test.go" in inv_map["INV-GO-HANDLER"].matching_tests

    assert inv_map["INV-RS-INTEGRATION"].has_test_coverage
    assert "tests/integration.rs" in inv_map["INV-RS-INTEGRATION"].matching_tests

    assert inv_map["INV-JAVA-SERVICE"].has_test_coverage
    assert "src/test/java/OrderServiceTest.java" in inv_map["INV-JAVA-SERVICE"].matching_tests

    assert inv_map["INV-KT-SPEC"].has_test_coverage
    assert "src/test/kotlin/OrderSpec.kt" in inv_map["INV-KT-SPEC"].matching_tests

    assert not inv_map["INV-UNCOVERED"].has_test_coverage
    assert len(inv_map["INV-UNCOVERED"].matching_tests) == 0


def test_extract_invariants_none_frontmatter(tmp_path):
    """Verify extract_invariants_and_verify does not crash on None or empty technical frontmatter."""
    from eidos.vcs.drift import extract_invariants_and_verify

    eidos_dir = tmp_path / "eidos"
    cap_dir = eidos_dir / "domains" / "sub"
    pol_dir = eidos_dir / "policies"
    cap_dir.mkdir(parents=True)
    pol_dir.mkdir(parents=True)

    # Capability with empty technical section
    (cap_dir / "cap-empty.md").write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-EMPTY-001\n"
        "title: Empty Tech\n"
        "domain: DOM-TEST\n"
        "status: active\n"
        "business:\n"
        "  personas: []\n"
        "  jtbd: Test\n"
        "technical:\n"
        "---\n"
        "# Cap\n"
    )

    # Policy with empty technical section
    (pol_dir / "pol-empty.md").write_text(
        "---\n"
        "type: product/policy\n"
        "id: POL-EMPTY-001\n"
        "title: Empty Policy\n"
        "category: testing\n"
        "rule: Rule\n"
        "technical:\n"
        "---\n"
        "# Policy\n"
    )

    invariants = extract_invariants_and_verify(eidos_dir, tmp_path)
    assert isinstance(invariants, list)


def test_strict_static_invariant_binding_and_orphans(tmp_path):
    """Verify DLT-2026-027: strict file::func existence, exact word-boundary matching, decorator/comment binding, and orphan detection."""  # eidos:fixture
    from eidos.vcs.drift import detect_orphan_invariants, extract_invariants_and_verify

    eidos_dir = tmp_path / "eidos"
    cap_dir = eidos_dir / "domains" / "auth"
    cap_dir.mkdir(parents=True)
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir(parents=True)

    (cap_dir / "cap-auth.md").write_text(
        """---
type: product/capability
id: CAP-AUTH-001
title: Auth Capability
domain: DOM-AUTH
status: active
business:
  personas: []
  jtbd: Authenticate users
technical:
  containers: []
  invariants:
    - id: INV-AUTH-OK
      rule: Must verify auth token
      test_binding: tests/test_auth.py::test_valid_token
    - id: INV-AUTH-MISSING-FUNC
      rule: Points to non-existent function
      test_binding: tests/test_auth.py::test_does_not_exist
    - id: INV-AUTH-UNTAGGED-FUNC
      rule: Points to existing function that lacks invariant tag
      test_binding: tests/test_auth.py::test_untagged_helper
    - id: INV-AUTH-1
      rule: Must not false-match INV-AUTH-10
      test_binding: tests/test_auth.py::test_prefix_collision
---
# Auth Capability
""",
        encoding="utf-8",
    )

    (tests_dir / "test_auth.py").write_text(
        """# Preceding comment binding INV-AUTH-OK
def test_valid_token():
    assert True


def test_untagged_helper():
    assert True


def test_prefix_collision():
    # Mentions INV-AUTH-10 and an orphan INV-ORPHAN-999 only
    assert True
""",
        encoding="utf-8",
    )

    invariants = extract_invariants_and_verify(eidos_dir, tmp_path)
    inv_map = {inv.invariant_id: inv for inv in invariants}

    # 1. Preceding comment above bound function satisfies file::func binding
    assert inv_map["INV-AUTH-OK"].has_test_coverage is True
    assert "tests/test_auth.py::test_valid_token" in inv_map["INV-AUTH-OK"].matching_tests

    # 2. Missing function fails even though tests/test_auth.py exists
    assert inv_map["INV-AUTH-MISSING-FUNC"].has_test_coverage is False

    # 3. Existing function without INV-* tag fails
    assert inv_map["INV-AUTH-UNTAGGED-FUNC"].has_test_coverage is False

    # 4. Exact word-boundary regex prevents INV-AUTH-1 from matching INV-AUTH-10
    assert inv_map["INV-AUTH-1"].has_test_coverage is False

    # 5. Orphan invariant detection catches INV-AUTH-10 and INV-ORPHAN-999
    orphans = detect_orphan_invariants(tmp_path, set(inv_map.keys()))
    orphan_ids = {oid for oid, _ in orphans}
    assert "INV-AUTH-10" in orphan_ids
    assert "INV-ORPHAN-999" in orphan_ids


def test_component_invariants_are_verified(tmp_path):
    """Verify DLT-2026-031: tech/component and inline container component invariants are statically verified."""  # eidos:fixture
    from eidos.vcs.drift import detect_orphan_invariants, extract_invariants_and_verify

    eidos_dir = tmp_path / "eidos"
    comps_dir = eidos_dir / "architecture" / "components"
    cnts_dir = eidos_dir / "architecture" / "containers"
    comps_dir.mkdir(parents=True)
    cnts_dir.mkdir(parents=True)
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()

    (comps_dir / "billing.md").write_text(
        """---
type: tech/component
id: CMP-BILLING
title: Billing
container: CNT-APP
source_path: src/billing
invariants:
  - id: INV-CMP-BILLING-OK
    rule: Covered component invariant
    test_binding: tests/test_billing.py::test_billing_ok
  - id: INV-CMP-BILLING-BROKEN
    rule: Broken binding
    test_binding: tests/test_billing.py::test_missing
---
# Billing
""",
        encoding="utf-8",
    )
    (cnts_dir / "app.md").write_text(
        """---
type: tech/container
id: CNT-APP
title: App
source_path: src
---
# App
""",
        encoding="utf-8",
    )
    (comps_dir / "inline.md").write_text(
        """---
type: tech/component
id: CMP-INLINE
title: Inline
container: CNT-APP
source_path: src/inline.py
invariants:
  - id: INV-CMP-INLINE-OK
    rule: Component invariant
    test_binding: tests/test_billing.py::test_inline_ok
---
# Inline
""",
        encoding="utf-8",
    )
    (tests_dir / "test_billing.py").write_text(
        "# INV-CMP-BILLING-OK\ndef test_billing_ok():\n    assert True\n\n\n"
        "# INV-CMP-INLINE-OK\ndef test_inline_ok():\n    assert True\n",
        encoding="utf-8",
    )

    invariants = extract_invariants_and_verify(eidos_dir, tmp_path)
    inv_map = {inv.invariant_id: inv for inv in invariants}
    assert inv_map["INV-CMP-BILLING-OK"].has_test_coverage is True
    assert inv_map["INV-CMP-BILLING-OK"].spec_id == "CMP-BILLING"
    assert inv_map["INV-CMP-BILLING-BROKEN"].has_test_coverage is False
    assert inv_map["INV-CMP-INLINE-OK"].has_test_coverage is True
    assert inv_map["INV-CMP-INLINE-OK"].spec_id == "CMP-INLINE"

    # Component invariants referenced by tests are no longer reported as orphans
    orphans = {oid for oid, _ in detect_orphan_invariants(tmp_path, set(inv_map))}
    assert "INV-CMP-BILLING-OK" not in orphans
    assert "INV-CMP-INLINE-OK" not in orphans


def test_exact_delta_target_matching_rejects_substring_and_slug_collisions(tmp_path, monkeypatch):
    """Verify A2: delta targets match full entity IDs only (no slug shortening or substring false positives)."""
    eidos_dir = tmp_path / "eidos"
    cnts_dir = eidos_dir / "architecture" / "containers"
    deltas_dir = eidos_dir / "deltas"
    cnts_dir.mkdir(parents=True)
    deltas_dir.mkdir(parents=True)
    src_dir = tmp_path / "src" / "core"
    src_dir.mkdir(parents=True)
    (src_dir / "engine.py").write_text("def run_engine(x: int) -> int:\n    return x\n", encoding="utf-8")

    (cnts_dir / "core.md").write_text(
        """---
type: tech/container
id: CNT-EIDOS-CORE
title: Core Engine
source_path: src/core
---
# Core Engine
""",
        encoding="utf-8",
    )
    # Delta targets CMP-SCORE-ENGINE (contains 'core' as substring) and CNT-API (prefix of CNT-API-GATEWAY)
    (deltas_dir / "dlt-2026-099.md").write_text(
        """---
type: delta/mutation
id: DLT-2026-099
title: Unrelated Score Engine Delta
status: in_review
intent:
  kind: feature
  motivation: Modify score engine only.
mutations:
  - operation: modify
    target: CMP-SCORE-ENGINE
    details: Update score engine
---
# Unrelated Delta
""",
        encoding="utf-8",
    )

    monkeypatch.setattr(
        "eidos.vcs.drift.get_git_diff_files",
        lambda repo_root, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: [
            "src/core/engine.py",
            "eidos/deltas/dlt-2026-099.md",
        ],
    )
    _patch_versions(
        monkeypatch,
        lambda repo_root, rel_path, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: (
            (None, (tmp_path / rel_path).read_text(encoding="utf-8"))
            if "dlt-2026-099" in rel_path
            else (
                "def run_engine() -> int:\n    return 0\n",
                "def run_engine(x: int) -> int:\n    return x\n",
            )
        ),
    )

    res = detect_drift(repo_root=tmp_path, eidos_dir=eidos_dir)
    # CNT-EIDOS-CORE must NOT match CMP-SCORE-ENGINE via 'core' slug/substring -> drift detected!
    assert res.drift_detected is True
    assert any("CNT-EIDOS-CORE" in r for r in res.remediation_suggestions)


def test_rejected_and_preexisting_applied_deltas_do_not_activate_planned_mode(tmp_path, monkeypatch):
    """Verify rejected deltas and edits to already-applied deltas do not switch detect_drift into Planned Mode."""
    eidos_dir = tmp_path / "eidos"
    cnts_dir = eidos_dir / "architecture" / "containers"
    deltas_dir = eidos_dir / "deltas"
    cnts_dir.mkdir(parents=True)
    deltas_dir.mkdir(parents=True)
    src_dir = tmp_path / "src" / "core"
    src_dir.mkdir(parents=True)
    (src_dir / "engine.py").write_text("def run_engine(x: int) -> int:\n    return x\n", encoding="utf-8")

    (cnts_dir / "core.md").write_text(
        """---
type: tech/container
id: CNT-EIDOS-CORE
title: Core Engine
source_path: src/core
components: []
---
# Core Engine
""",
        encoding="utf-8",
    )
    rejected_delta = """---
type: delta/mutation
id: DLT-2026-101
title: Rejected Core Delta
status: rejected
intent:
  kind: enabler
  motivation: Rejected change.
mutations:
  - operation: modify
    target: CNT-EIDOS-CORE
    details: Touch core
---
# Rejected Delta
"""
    (deltas_dir / "dlt-2026-101.md").write_text(rejected_delta, encoding="utf-8")

    applied_old = """---
type: delta/mutation
id: DLT-2026-102
title: Old Applied Delta
status: applied
intent:
  kind: enabler
  motivation: Previously applied.
mutations:
  - operation: modify
    target: CNT-EIDOS-CORE
    details: Touch core
---
# Old Applied
"""
    applied_new = applied_old + "\n<!-- Minor typo fix in historical delta -->\n"
    (deltas_dir / "dlt-2026-102.md").write_text(applied_new, encoding="utf-8")

    monkeypatch.setattr(
        "eidos.vcs.drift.get_git_diff_files",
        lambda repo_root, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: [
            "src/core/engine.py",
            "eidos/deltas/dlt-2026-101.md",
            "eidos/deltas/dlt-2026-102.md",
        ],
    )
    _patch_versions(
        monkeypatch,
        lambda repo_root, rel_path, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: (
            (applied_old, applied_new)
            if "dlt-2026-102" in rel_path
            else (None, rejected_delta)
            if "dlt-2026-101" in rel_path
            else ("def run_engine() -> int:\n    return 0\n", "def run_engine(x: int) -> int:\n    return x\n")
        ),
    )

    res = detect_drift(repo_root=tmp_path, eidos_dir=eidos_dir)
    assert res.workflow_mode == "direct"
    assert res.drift_detected is True


def test_test_binding_cache_warm_drift_and_invalidation(tmp_path, monkeypatch):
    """INV-AGENT-GRAPH-INDEX-FRESHNESS & INV-DRIFT-DETECTION-ACCURACY: extract_invariants_and_verify and
    detect_orphan_invariants reuse test_binding_cache with zero ASTIndexer calls on warm runs, and invalidate
    on test file modification (including # eidos:fixture files) or deletion."""  # eidos:fixture
    import os
    import sqlite3

    from eidos.core.index.ast.indexer import get_ast_indexer
    from eidos.vcs.drift import detect_orphan_invariants, extract_invariants_and_verify

    ast_indexer_cls = type(get_ast_indexer())
    eidos_dir = tmp_path / "eidos"
    cap_dir = eidos_dir / "domains" / "core" / "capabilities"
    cap_dir.mkdir(parents=True)
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir(parents=True)

    cap_file = cap_dir / "cap.md"
    cap_file.write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-CACHE-001\n"
        "title: Cache Capability\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "version: 1.0.0\n"
        "business:\n"
        "  jtbd: Verify cached invariant bindings.\n"
        "technical:\n"
        "  invariants:\n"
        "    - id: INV-CACHE-BOUND\n"
        "      rule: Must be bound to a specific function.\n"
        "      test_binding: tests/test_alpha.py::test_bound_fn\n"
        "    - id: INV-CACHE-FILE\n"
        "      rule: Must be bound at file level.\n"
        "      test_binding: tests/test_beta.py\n"
        "---\n"
        "# Capability\n",
        encoding="utf-8",
    )

    test_alpha = tests_dir / "test_alpha.py"
    test_alpha.write_text(
        "def test_bound_fn():\n    # INV-CACHE-BOUND\n    assert True\n",
        encoding="utf-8",
    )

    test_beta = tests_dir / "test_beta.py"
    test_beta.write_text(
        "# Module-level reference to INV-CACHE-FILE\n"
        "def test_fixture_opt_out():\n"
        "    # eidos:fixture\n"
        "    fake = 'INV-SYNTHETIC-IGNORED'\n"
        "    assert fake\n\n"
        "def test_real_orphan():\n"
        "    # INV-ORPHAN-ONE\n"
        "    assert True\n",
        encoding="utf-8",
    )

    # Cold run populates test_binding_cache
    cold_invs = extract_invariants_and_verify(eidos_dir, tmp_path)
    cold_map = {i.invariant_id: i.has_test_coverage for i in cold_invs}
    assert cold_map == {"INV-CACHE-BOUND": True, "INV-CACHE-FILE": True}
    cold_orphans = detect_orphan_invariants(tmp_path, set(cold_map.keys()), eidos_dir=eidos_dir)
    assert cold_orphans == [("INV-ORPHAN-ONE", "tests/test_beta.py::test_real_orphan")]

    # 1. Warm run executes zero ASTIndexer.list_test_functions / extract_test_bindings calls
    ast_calls: list[str] = []
    orig_list_funcs = ast_indexer_cls.list_test_functions
    orig_extract_bindings = ast_indexer_cls.extract_test_bindings

    def _spy_list_funcs(self, file_path, content):
        ast_calls.append(f"list:{file_path}")
        return orig_list_funcs(self, file_path, content)

    def _spy_extract_bindings(self, file_path, content):
        ast_calls.append(f"bind:{file_path}")
        return orig_extract_bindings(self, file_path, content)

    monkeypatch.setattr(ast_indexer_cls, "list_test_functions", _spy_list_funcs)
    monkeypatch.setattr(ast_indexer_cls, "extract_test_bindings", _spy_extract_bindings)

    warm_invs = extract_invariants_and_verify(eidos_dir, tmp_path)
    warm_orphans = detect_orphan_invariants(tmp_path, {i.invariant_id for i in warm_invs}, eidos_dir=eidos_dir)
    assert ast_calls == []
    assert [(i.invariant_id, i.has_test_coverage, i.matching_tests) for i in warm_invs] == [
        (i.invariant_id, i.has_test_coverage, i.matching_tests) for i in cold_invs
    ]
    assert warm_orphans == cold_orphans

    # 2. Modify fixture-bearing test_beta.py: only test_beta.py is re-parsed and results match cold run
    test_beta.write_text(
        "# Module-level reference to INV-CACHE-FILE\n"
        "def test_fixture_opt_out():\n"
        "    # eidos:fixture\n"
        "    fake = 'INV-SYNTHETIC-IGNORED'\n"
        "    assert fake\n\n"
        "def test_real_orphan():\n"
        "    # INV-ORPHAN-TWO\n"
        "    assert True\n",
        encoding="utf-8",
    )
    st = test_beta.stat()
    os.utime(test_beta, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))

    updated_orphans = detect_orphan_invariants(tmp_path, set(cold_map.keys()), eidos_dir=eidos_dir)
    assert ast_calls == ["list:tests/test_beta.py"]
    assert updated_orphans == [("INV-ORPHAN-TWO", "tests/test_beta.py::test_real_orphan")]

    # 3. Delete test_alpha.py: row is pruned from test_binding_cache and INV-CACHE-BOUND becomes uncovered
    ast_calls.clear()
    test_alpha.unlink()
    after_del_invs = extract_invariants_and_verify(eidos_dir, tmp_path)
    assert ast_calls == []
    after_del_map = {i.invariant_id: i.has_test_coverage for i in after_del_invs}
    assert after_del_map == {"INV-CACHE-BOUND": False, "INV-CACHE-FILE": True}

    import contextlib

    db_path = eidos_dir / ".cache" / "index.db"
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        cached_test_files = {r[0] for r in conn.execute("SELECT file_path FROM test_binding_cache;")}
    assert cached_test_files == {"tests/test_beta.py"}


def test_multiple_test_classes_with_same_method_name_do_not_overwrite(tmp_path):
    """Verify two test classes defining the same method name do not overwrite each other and qualified bindings stay class-specific."""
    # eidos:fixture
    eidos_dir = tmp_path / "eidos"
    caps_dir = eidos_dir / "domains" / "core" / "capabilities"
    caps_dir.mkdir(parents=True)
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()

    (caps_dir / "cap.md").write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-CLASS-COLLISION\n"
        "title: Class Method Collision\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "technical:\n"
        "  invariants:\n"
        "    - id: INV-CLASS-FIRST\n"
        "      rule: First test class method must not be overwritten by second class\n"
        "      test_binding: tests/test_classes.py::test_shared_name\n"
        "    - id: INV-CLASS-QUALIFIED\n"
        "      rule: Qualified Class::method binding must resolve accurately\n"
        "      test_binding: tests/test_classes.py::TestSecondSuite::test_shared_name\n"
        "    - id: INV-CLASS-WRONG-SUITE\n"
        "      rule: Binding to TestFirstSuite must not be satisfied by token only in TestSecondSuite\n"
        "      test_binding: tests/test_classes.py::TestFirstSuite::test_shared_name\n"
        "---\n# Cap\n",
        encoding="utf-8",
    )

    (tests_dir / "test_classes.py").write_text(
        "class TestFirstSuite:\n"
        "    def test_shared_name(self):\n"
        '        """Verifies INV-CLASS-FIRST."""\n'
        "        assert True\n\n"
        "class TestSecondSuite:\n"
        "    def test_shared_name(self):\n"
        '        """Verifies INV-CLASS-QUALIFIED and INV-CLASS-WRONG-SUITE."""\n'
        "        assert True\n",
        encoding="utf-8",
    )

    from eidos.vcs.drift import detect_orphan_invariants, extract_invariants_and_verify

    invs = extract_invariants_and_verify(eidos_dir, tmp_path)
    inv_map = {i.invariant_id: i for i in invs}
    assert inv_map["INV-CLASS-FIRST"].has_test_coverage is True
    assert inv_map["INV-CLASS-QUALIFIED"].has_test_coverage is True
    assert inv_map["INV-CLASS-WRONG-SUITE"].has_test_coverage is False

    # Also verify uncached all_tests_content path and underscore-containing orphan invariant detection
    raw_content = {"tests/test_classes.py": (tests_dir / "test_classes.py").read_text(encoding="utf-8")}
    orphans = detect_orphan_invariants(
        tmp_path, {"INV-CLASS-FIRST", "INV-CLASS-QUALIFIED"}, all_tests_content=raw_content
    )
    assert orphans == [("INV-CLASS-WRONG-SUITE", "tests/test_classes.py::TestSecondSuite::test_shared_name")]


def test_dlt_2026_085_planned_mode_scope_from_mutations_targets_and_diff_helpers(tmp_path: Path, monkeypatch) -> None:
    """DLT-2026-085 (# eidos:fixture): Verify detect_drift derives Planned Mode scope strictly from
    mutations[].target (ignoring legacy affects/blast_radius) and cover vcs/diff.py helpers."""
    import subprocess

    from eidos.core.workspace.project import get_tracked_files
    from eidos.vcs.diff import (
        GitResolutionError,
        _has_structural_ast_change,
        collect_polyglot_test_files,
        get_git_diff_files,
    )

    # 1. DLT-2026-085: Active delta mutating CNT-OTHER does not authorize edits to src/pkg/svc.py (owned by CNT-X),
    #    even if legacy affects/blast_radius lists CNT-X.
    dlt_rel = "eidos/deltas/dlt-2026-085-test.md"
    dlt_unscoped = (
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-085\n"
        "title: Unscoped Delta\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: refactor\n"
        "  motivation: Test scope\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CNT-OTHER\n"
        "affects:\n"
        "  containers:\n"
        "    - CNT-X\n"
        "blast_radius:\n"
        "  impacted_containers:\n"
        "    - CNT-X\n"
        "---\n"
        "# Unscoped\n\nAdds `Foo` handler.\n"
    )
    root_unscoped = tmp_path / "unscoped_delta"
    env_unscoped = _diff_aware_env(
        root_unscoped,
        monkeypatch,
        changed=["src/pkg/svc.py", dlt_rel],
        versions={
            "src/pkg/svc.py": (_CODE_OLD, _CODE_WITH_CLASS),
            dlt_rel: (None, dlt_unscoped),
        },
        extra_files={dlt_rel: dlt_unscoped},
    )
    res_unscoped = detect_drift(repo_root=root_unscoped, eidos_dir=env_unscoped)
    assert res_unscoped.drift_detected is True
    assert any("src/pkg/svc.py" in s and "CNT-X" in s for s in res_unscoped.remediation_suggestions)

    # When mutations[].target targets CNT-X, Planned Mode authorizes src/pkg/svc.py
    dlt_scoped = (
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-085\n"
        "title: Scoped Delta\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: refactor\n"
        "  motivation: Test scope\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CNT-X\n"
        "---\n"
        "# Scoped\n\nAdds `Foo` handler.\n"
    )
    root_scoped = tmp_path / "scoped_delta"
    env_scoped = _diff_aware_env(
        root_scoped,
        monkeypatch,
        changed=["src/pkg/svc.py", dlt_rel],
        versions={
            "src/pkg/svc.py": (_CODE_OLD, _CODE_WITH_CLASS),
            dlt_rel: (None, dlt_scoped),
        },
        extra_files={dlt_rel: dlt_scoped},
    )
    res_scoped = detect_drift(repo_root=root_scoped, eidos_dir=env_scoped)
    assert res_scoped.drift_detected is False
    assert not any("src/pkg/svc.py" in s for s in res_scoped.remediation_suggestions)

    # 2. Cover vcs/diff.py helpers: _has_structural_ast_change, collect_polyglot_test_files (non-git + missing), get_git_diff_files
    assert _has_structural_ast_change("def a(): return 1\n", "def a(x): return x\n", "src/a.py") is True
    assert _has_structural_ast_change("def a(): return 1\n", "def a(): return 2\n", "src/a.py") is False
    assert collect_polyglot_test_files(tmp_path / "nonexistent_dir") == {}

    nongit_dir = tmp_path / "nongit_ws"
    (nongit_dir / "tests").mkdir(parents=True)
    (nongit_dir / "tests" / "test_sample.py").write_text("def test_one(): pass\n", encoding="utf-8")
    collected_nongit = collect_polyglot_test_files(nongit_dir)
    assert "tests/test_sample.py" in collected_nongit

    # Real git repo diff with merge_base, invalid base_ref raising GitResolutionError, and get_tracked_files
    git_ws = tmp_path / "git_diff_ws"
    git_ws.mkdir(parents=True)
    subprocess.run(["git", "init"], cwd=git_ws, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@eidos.dev"], cwd=git_ws, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=git_ws, check=True, capture_output=True)
    (git_ws / "a.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=git_ws, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "c1"], cwd=git_ws, check=True, capture_output=True)
    c1_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=git_ws, check=True, capture_output=True, text=True
    ).stdout.strip()
    (git_ws / "b.py").write_text("y = 2\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=git_ws, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "c2"], cwd=git_ws, check=True, capture_output=True)

    assert get_git_diff_files(git_ws, base_ref=c1_sha, head_ref="HEAD", merge_base=c1_sha) == ["b.py"]
    assert get_git_diff_files(git_ws, base_ref=c1_sha, head_ref="HEAD", merge_base="") == ["b.py"]
    assert set(get_tracked_files(git_ws, include_untracked=False)) == {"a.py", "b.py"}
    with pytest.raises(GitResolutionError):
        get_git_diff_files(
            git_ws, base_ref="bad_nonexistent_ref_xyz", head_ref="HEAD", merge_base="bad_nonexistent_ref_xyz"
        )


def test_class_qualified_test_binding_rejects_wrong_class_fallback(tmp_path: Path) -> None:
    """Verify B2: class-qualified test_binding (tests/test_cls.py::WrongClass::test_foo) is rejected when only
    RightClass::test_foo exists, while RightClass::test_foo and unqualified test_foo both match."""  # eidos:fixture
    from eidos.vcs.invariants import _verify_single_invariant, extract_invariants_and_verify

    repo = tmp_path / "cls_binding_repo"
    eidos_dir = repo / "eidos"
    pol_dir = eidos_dir / "policies"
    tests_dir = repo / "tests"
    pol_dir.mkdir(parents=True)
    tests_dir.mkdir(parents=True)

    test_code = (
        "class RightClass:\n"
        "    def test_foo(self):\n"
        "        # INV-CLS-RIGHT\n"
        "        # INV-CLS-WRONG\n"
        "        # INV-CLS-UNQUAL\n"
        "        assert True\n"
    )
    (tests_dir / "test_cls.py").write_text(test_code, encoding="utf-8")

    (pol_dir / "pol-cls.md").write_text(
        "---\n"
        "type: product/policy\n"
        "id: POL-CLS-001\n"
        "title: Class Binding Policy\n"
        "category: quality\n"
        "severity: blocking\n"
        "invariants:\n"
        "  - id: INV-CLS-RIGHT\n"
        "    rule: Matches RightClass::test_foo\n"
        "    test_binding: tests/test_cls.py::RightClass::test_foo\n"
        "  - id: INV-CLS-WRONG\n"
        "    rule: Must not match WrongClass::test_foo\n"
        "    test_binding: tests/test_cls.py::WrongClass::test_foo\n"
        "  - id: INV-CLS-UNQUAL\n"
        "    rule: Unqualified test_foo matches RightClass::test_foo\n"
        "    test_binding: tests/test_cls.py::test_foo\n"
        "---\n# Class Binding Policy\n",
        encoding="utf-8",
    )

    # 1. Cached path via extract_invariants_and_verify
    traces = {t.invariant_id: t for t in extract_invariants_and_verify(eidos_dir, repo)}
    assert traces["INV-CLS-RIGHT"].has_test_coverage is True
    assert traces["INV-CLS-WRONG"].has_test_coverage is False
    assert traces["INV-CLS-UNQUAL"].has_test_coverage is True

    # 2. Uncached string path via _verify_single_invariant
    raw_map: dict[str, object] = {"tests/test_cls.py": test_code}
    assert _verify_single_invariant("INV-CLS-RIGHT", "tests/test_cls.py::RightClass::test_foo", repo, raw_map, {}) != []
    assert _verify_single_invariant("INV-CLS-WRONG", "tests/test_cls.py::WrongClass::test_foo", repo, raw_map, {}) == []
    assert _verify_single_invariant("INV-CLS-UNQUAL", "tests/test_cls.py::test_foo", repo, raw_map, {}) != []


def test_group_c2_fixture_docstrings_decorators_class_top_level_orphans_and_combined_invariants(tmp_path: Path) -> None:
    """Verify C2: docstring/block-comment eidos:fixture with dict decorators, top-level + class same-name orphan retention, and combined invariants."""  # eidos:fixture
    from eidos.vcs.invariants import detect_orphan_invariants, extract_invariants_and_verify

    repo = tmp_path / "c2_repo"
    eidos_dir = repo / "eidos"
    dom_dir = eidos_dir / "domains" / "core"
    cap_dir = dom_dir / "capabilities"
    cnt_dir = eidos_dir / "architecture" / "containers"
    tests_dir = repo / "tests"
    for d in (dom_dir, cap_dir, cnt_dir, tests_dir):
        d.mkdir(parents=True, exist_ok=True)

    # 1. File with docstring-only eidos:fixture and a @decorator({"k": 1}) containing ':' and '{'
    test_doc_fix = (
        "import pytest\n\n"
        "@pytest.mark.parametrize(\n"
        "    'cfg',\n"
        "    [{'mode': 'strict'}],\n"
        ")\n"
        "def test_decorated_fixture(cfg: dict) -> None:\n"
        '    """Synthetic test fixture (eidos:fixture)."""\n'
        "    fake = 'INV-DOCSTRING-IGNORED-001'\n"
        "    assert fake and cfg\n\n"
        "def test_real_orphan() -> None:\n"
        "    x = 'INV-DOCSTRING-REAL-ORPHAN-002'\n"
        "    assert x\n"
    )
    (tests_dir / "test_doc_fixture.py").write_text(test_doc_fix, encoding="utf-8")

    # 2. File with both top-level test_same() and class TestSuite.test_same()
    test_collision = (
        "def test_same():\n"
        "    # INV-TOP-LEVEL-ORPHAN\n"
        "    assert True\n\n"
        "class TestSuite:\n"
        "    def test_same(self):\n"
        "        # INV-CLASS-LEVEL-ORPHAN\n"
        "        assert True\n"
    )
    (tests_dir / "test_collision.py").write_text(test_collision, encoding="utf-8")

    # Check both cached and uncached orphan detection
    cached_orphans = detect_orphan_invariants(repo, set(), eidos_dir=eidos_dir)
    uncached_orphans = detect_orphan_invariants(
        repo,
        set(),
        all_tests_content={
            "tests/test_doc_fixture.py": test_doc_fix,
            "tests/test_collision.py": test_collision,
        },
    )
    for orphan_list in (cached_orphans, uncached_orphans):
        orphan_ids = {oid for oid, _ in orphan_list}
        assert "INV-DOCSTRING-IGNORED-001" not in orphan_ids
        assert "INV-DOCSTRING-REAL-ORPHAN-002" in orphan_ids
        assert ("INV-TOP-LEVEL-ORPHAN", "tests/test_collision.py::test_same") in orphan_list
        assert ("INV-CLASS-LEVEL-ORPHAN", "tests/test_collision.py::TestSuite::test_same") in orphan_list
        assert ("INV-CLASS-LEVEL-ORPHAN", "tests/test_collision.py::test_same") not in orphan_list

    # 3. Domain and Container with BOTH top-level invariants and technical.invariants
    (dom_dir / "domain.md").write_text(
        """---
type: product/domain
id: DOM-CORE
title: Core Domain
invariants:
  - id: INV-DOM-TOP
    rule: Domain top invariant
    test_binding: tests/test_invs.py::test_all_invs
technical:
  invariants:
    - id: INV-DOM-TECH
      rule: Domain technical invariant
      test_binding: tests/test_invs.py::test_all_invs
---
# Core Domain
""",
        encoding="utf-8",
    )
    (cnt_dir / "cnt.md").write_text(
        """---
type: tech/container
id: CNT-BOTH
title: Both Container
source_path: src
invariants:
  - id: INV-CNT-TOP
    rule: Container top invariant
    test_binding: tests/test_invs.py::test_all_invs
technical:
  invariants:
    - id: INV-CNT-TECH
      rule: Container technical invariant
      test_binding: tests/test_invs.py::test_all_invs
---
# Both Container
""",
        encoding="utf-8",
    )
    (cap_dir / "cap.md").write_text(
        """---
type: product/capability
id: CAP-BOTH
title: Both Capability
domain: DOM-CORE
invariants:
  - id: INV-CAP-TOP
    rule: Capability top invariant
    test_binding: tests/test_invs.py::test_all_invs
technical:
  invariants:
    - id: INV-CAP-TECH
      rule: Capability technical invariant
      test_binding: tests/test_invs.py::test_all_invs
---
# Both Capability
""",
        encoding="utf-8",
    )
    (tests_dir / "test_invs.py").write_text(
        "def test_all_invs():\n"
        "    # INV-DOM-TOP INV-DOM-TECH INV-CNT-TOP INV-CNT-TECH INV-CAP-TOP INV-CAP-TECH\n"
        "    assert True\n",
        encoding="utf-8",
    )

    traces = {t.invariant_id: t for t in extract_invariants_and_verify(eidos_dir, repo)}
    for expected_id in ("INV-DOM-TOP", "INV-DOM-TECH", "INV-CNT-TOP", "INV-CNT-TECH", "INV-CAP-TOP", "INV-CAP-TECH"):
        assert expected_id in traces
        assert traces[expected_id].has_test_coverage is True


def test_group_c3_mode_only_noop_diff_and_delta_file_path_targets(tmp_path: Path, monkeypatch) -> None:
    """Verify C3: identical old/new content in real/versioned diff is not treated as structural/design drift, and file-path delta targets resolve."""  # eidos:fixture
    # 1. Identical old_c == new_c (e.g. git chmod mode-only change) on .py and .css -> zero drift!
    ws_noop = tmp_path / "c3_noop"
    env_noop = _diff_aware_env(
        ws_noop,
        monkeypatch,
        changed=["src/pkg/svc.py", "src/pkg/theme.css"],
        versions={
            "src/pkg/svc.py": (_CODE_OLD, _CODE_OLD),
            "src/pkg/theme.css": (":root { --c: #000; }\n", ":root { --c: #000; }\n"),
        },
        extra_files={"src/pkg/theme.css": ":root { --c: #000; }\n"},
    )
    res_noop = detect_drift(repo_root=ws_noop, eidos_dir=env_noop)
    assert res_noop.drift_detected is False
    assert res_noop.body_only_code_files == []
    assert res_noop.uncovered_design_files == []
    res_noop_strict = detect_drift(repo_root=ws_noop, eidos_dir=env_noop, strict=True)
    assert res_noop_strict.drift_detected is False
    assert res_noop_strict.body_only_code_files == []

    # 2. Active SpecDelta whose mutation target is a .md path (eidos/architecture/containers/x.md)
    #    and only exists in head_ref (_fetch_versions) satisfies Planned Mode!
    dlt_rel = "eidos/deltas/dlt-2026-090-path.md"
    dlt_content = """---
type: delta/mutation
id: DLT-2026-090
title: Path Target Delta
status: proposed
intent:
  kind: feature
  motivation: Support path target in mutations
mutations:
  - operation: modify
    target: eidos/architecture/containers/x.md
---
# Path Target Delta
"""
    ws_dlt = tmp_path / "c3_delta_path"
    env_dlt = _diff_aware_env(
        ws_dlt,
        monkeypatch,
        changed=["src/pkg/svc.py", dlt_rel],
        versions={
            "src/pkg/svc.py": (_CODE_OLD, _CODE_WITH_CLASS),
            dlt_rel: (None, dlt_content),
        },
    )
    res_dlt = detect_drift(repo_root=ws_dlt, eidos_dir=env_dlt, uncommitted=False)
    assert res_dlt.workflow_mode == "planned"
    assert res_dlt.drift_detected is False


def test_invariants_catalog_recommendations_and_uncached_branches(tmp_path: Path, monkeypatch) -> None:
    """Cover get_living_specs_catalog, recommend_invariants_for_unbound_tests input forms,
    and uncached / file-level / unanchored _verify_single_invariant branches."""  # eidos:fixture
    from eidos.core.index.graph.graph_index import ArchitecturalIndex
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec
    from eidos.core.spec.parser import dump_spec_document, parse_spec_file
    from eidos.vcs.invariants import (
        _CachedTestFile,
        _load_or_update_test_binding_cache,
        _verify_single_invariant,
        get_living_specs_catalog,
        recommend_invariants_for_unbound_tests,
    )

    # 1. Nonexistent repo_root and eidos_dir guards
    assert _load_or_update_test_binding_cache(tmp_path / "does_not_exist") == {}
    empty_cat = get_living_specs_catalog(tmp_path / "no_eidos", repo_root=tmp_path)
    assert empty_cat == {"capabilities": [], "components": [], "contracts": [], "policies": []}

    # 2. Scaffold repo with capability, container, component, contract, policy, and test file
    repo = tmp_path / "inv_cov_repo"
    init_repository(repo, title="inv-cov")
    eidos_dir = repo / "eidos"

    create_spec(eidos_dir, "domain", "DOM-COV", title="Coverage Domain")
    cnt_path = create_spec(eidos_dir, "container", "CNT-COV", title="Coverage Container")
    cmp_path = create_spec(eidos_dir, "component", "CMP-COV", title="Coverage Component")
    ctr_path = create_spec(eidos_dir, "contract", "CTR-COV", title="Coverage Contract")
    pol_path = create_spec(eidos_dir, "policy", "POL-COV-001", title="Coverage Policy")
    cap_path = create_spec(eidos_dir, "capability", "CAP-COV-001", title="Coverage Capability")

    cmp_doc = parse_spec_file(cmp_path)
    cmp_doc.frontmatter["container"] = "CNT-COV"
    cmp_doc.frontmatter["source_path"] = "src/cov.py"
    cmp_path.write_text(dump_spec_document(cmp_doc.frontmatter, cmp_doc.body), encoding="utf-8")

    ctr_doc = parse_spec_file(ctr_path)
    ctr_doc.frontmatter["container"] = "CNT-COV"
    ctr_path.write_text(dump_spec_document(ctr_doc.frontmatter, ctr_doc.body), encoding="utf-8")

    pol_doc = parse_spec_file(pol_path)
    pol_doc.frontmatter["invariants"] = [
        {
            "id": "INV-COV-FILE-ONLY",  # eidos:fixture
            "rule": "File-level invariant binding coverage rule.",
            "test_binding": "tests/test_cov.py",
        }
    ]
    pol_path.write_text(dump_spec_document(pol_doc.frontmatter, pol_doc.body), encoding="utf-8")
    _ = cnt_path, cap_path

    tests_dir = repo / "tests"
    tests_dir.mkdir(parents=True, exist_ok=True)
    test_cov = tests_dir / "test_cov.py"
    test_cov.write_text(
        "# Module token INV-COV-FILE-ONLY\n"
        "class TestCovSuite:\n"
        "    def test_method_bound(self):\n"
        "        # INV-COV-METHOD\n"
        "        assert True\n\n"
        "def test_unbound_coverage_rule():\n"
        "    assert True\n",
        encoding="utf-8",
    )

    # 3. _verify_single_invariant across uncached raw-string dict, lazy file loading, class suffix, and tb=None
    raw_tests: dict[str, str] = {"tests/other.py": "# unrelated\n"}
    assert _verify_single_invariant("INV-COV-METHOD", "tests/missing.py::test_x", repo, raw_tests, {}) == []
    assert _verify_single_invariant("INV-COV-METHOD", "tests/test_cov.py::test_method_bound", repo, raw_tests, {}) == [
        "tests/test_cov.py::test_method_bound"
    ]
    assert _verify_single_invariant(
        "INV-COV-METHOD", "tests/test_cov.py::TestCovSuite::test_method_bound", repo, raw_tests, {}
    ) == ["tests/test_cov.py::TestCovSuite::test_method_bound"]
    assert _verify_single_invariant("INV-COV-METHOD", "tests/test_cov.py::test_nonexistent", repo, raw_tests, {}) == []
    assert (
        _verify_single_invariant("INV-NOT-PRESENT", "tests/test_cov.py::test_method_bound", repo, raw_tests, {}) == []
    )
    assert _verify_single_invariant("INV-COV-FILE-ONLY", "tests/test_cov.py", repo, raw_tests, {}) == [
        "tests/test_cov.py"
    ]
    assert _verify_single_invariant("INV-NOT-PRESENT", "tests/test_cov.py", repo, raw_tests, {}) == []
    assert _verify_single_invariant("INV-COV-FILE-ONLY", None, repo, raw_tests, {}) == ["tests/test_cov.py"]

    # Lazy file load when uses_cached_entries=True (empty dict) + file-level miss + tb=None on _CachedTestFile
    cached_lazy: dict[str, _CachedTestFile] = {}
    assert _verify_single_invariant("INV-COV-FILE-ONLY", "tests/test_cov.py", repo, cached_lazy, {}) == [
        "tests/test_cov.py"
    ]
    assert _verify_single_invariant("INV-NOT-PRESENT", "tests/test_cov.py", repo, cached_lazy, {}) == []
    assert _verify_single_invariant("INV-COV-FILE-ONLY", None, repo, cached_lazy, {}) == ["tests/test_cov.py"]

    # 4. get_living_specs_catalog populates capabilities, components, contracts, and policies
    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        catalog = get_living_specs_catalog(eidos_dir, repo_root=repo)
        assert any(c["id"] == "CAP-COV-001" for c in catalog["capabilities"])
        assert {c["id"] for c in catalog["components"]} >= {"CNT-COV", "CMP-COV"}
        assert any(c["id"] == "CTR-COV" for c in catalog["contracts"])
        assert any(p["id"] == "POL-COV-001" for p in catalog["policies"])

        # 5. recommend_invariants_for_unbound_tests with warm cache, empty cache, and explicit list forms
        from eidos.vcs.invariants import _load_or_update_test_binding_cache

        _load_or_update_test_binding_cache(repo, eidos_dir=eidos_dir)
        recs_from_warm_cache = recommend_invariants_for_unbound_tests(
            idx, eidos_dir=eidos_dir, top_k=2, use_semantic=False
        )
        assert "tests/test_cov.py::test_unbound_coverage_rule" in recs_from_warm_cache

        conn = idx._get_connection()
        conn.execute("DELETE FROM test_binding_cache;")
        conn.commit()
        recs_from_empty_cache = recommend_invariants_for_unbound_tests(
            repo, eidos_dir=Path("eidos"), top_k=2, use_semantic=False
        )
        assert "tests/test_cov.py::test_unbound_coverage_rule" in recs_from_empty_cache

        recs_explicit = recommend_invariants_for_unbound_tests(
            idx,
            unbound_tests=[
                "tests/test_cov.py::test_unbound_coverage_rule",
                "test_unbound_coverage_rule",
                {
                    "test_ref": "tests/test_cov.py::test_custom_dict_target",
                    "docstring": "invariant binding coverage rule",
                },
                {
                    "file_path": "tests/test_cov.py",
                    "docstring": "invariant binding coverage rule",
                },
                "test_verify_check",  # noise-only tokens -> empty query_text -> []
            ],
            top_k=2,
            use_semantic=False,
        )
        assert recs_explicit["tests/test_cov.py::test_unbound_coverage_rule"]
        assert recs_explicit["test_unbound_coverage_rule"]
        assert recs_explicit["tests/test_cov.py::test_custom_dict_target"]
        assert recs_explicit["tests/test_cov.py::"]
        assert recs_explicit["test_verify_check"] == []
    finally:
        idx.close()
        _ = monkeypatch


def test_uic_invariants_planned_delta_verify_and_skipped_test_rejection(tmp_path):
    """Verify INV-DRIFT-UIC-AND-SKIPPED-TEST-GUARD: design UIC-* invariants, applied SpecDelta verification, exact INV-* boundaries, and skipped-test rejection."""
    import subprocess as sp
    from types import SimpleNamespace

    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec
    from eidos.vcs.invariants import (
        _verify_single_invariant,
        detect_orphan_invariants,
        extract_invariants_and_verify,
    )
    from eidos.vcs.structural import _SpecDiffInspector, _structural_addition_for, _SymbolMapCache

    git_env = {
        "PATH": "/usr/bin:/bin:/usr/local/bin",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "t@eidos.dev",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "t@eidos.dev",
    }

    # 1. UIC-* (`design/ui-component`) invariant scanning, exact INV-* boundaries, and TS/JS skipped/suite rejection
    repo = tmp_path / "uic_repo"
    init_repository(repo, title="uic-test")
    ds_spec = create_spec(repo / "eidos", "design-system", "DS-CORE", title="Core Design System")
    ds_spec.write_text(
        ds_spec.read_text(encoding="utf-8").replace("status: draft", "status: active", 1),
        encoding="utf-8",
    )
    uic_dir = ds_spec.parent / "components"
    cnt_dir = repo / "eidos" / "architecture" / "containers"
    dlt_dir = repo / "eidos" / "deltas"
    src_dir = repo / "src" / "core"
    tests_dir = repo / "tests"
    for d in (uic_dir, cnt_dir, dlt_dir, src_dir, tests_dir):
        d.mkdir(parents=True, exist_ok=True)

    sp.run(["git", "init", "-b", "main"], cwd=repo, env=git_env, check=True, capture_output=True)

    (uic_dir / "nav-bar.md").write_text(
        "---\n"
        "type: design/ui-component\n"
        "id: UIC-NAV-BAR\n"
        "title: Navigation Bar\n"
        "design_system: DS-CORE\n"
        "status: active\n"
        "invariants:\n"
        "  - id: INV-UIC-NAV-FOCUS\n"  # eidos:fixture
        "    rule: Nav bar traps keyboard focus when drawer opens\n"
        "    test_binding: tests/nav.test.ts::traps keyboard focus\n"
        "  - id: INV-UIC-NAV-UNCOVERED\n"  # eidos:fixture
        "    rule: Nav bar announces active route\n"
        "    test_binding: tests/nav.test.ts::announces route\n"
        "  - id: INV-AUTH-001\n"  # eidos:fixture
        "    rule: Session badge enforces auth rule\n"
        "    test_binding: tests/nav.test.ts::checks compliant prose suffix\n"
        "  - id: INV-AUTH-1\n"  # eidos:fixture
        "    rule: Must not match INV-AUTH-1-EXTENDED\n"  # eidos:fixture
        "    test_binding: tests/nav.test.ts::checks extended uppercase id\n"
        "  - id: INV-SKIP-GUARD\n"  # eidos:fixture
        "    rule: Must reject skipped/todo/fixme/describe bindings\n"
        "    test_binding: tests/skip.test.ts::skipped test case\n"
        "---\n"
        "# Navigation Bar\n",
        encoding="utf-8",
    )
    (uic_dir / "planned-modal.md").write_text(
        "---\n"
        "type: design/ui-component\n"
        "id: UIC-PLANNED-MODAL\n"
        "title: Planned Modal\n"
        "design_system: DS-CORE\n"
        "status: planned\n"
        "invariants:\n"
        "  - id: INV-UIC-PLANNED-TBD\n"  # eidos:fixture
        "    rule: Pending modal rule\n"
        "    test_binding: TBD\n"
        "---\n"
        "# Planned Modal\n",
        encoding="utf-8",
    )
    (uic_dir / "deprecated-widget.md").write_text(
        "---\n"
        "type: design/ui-component\n"
        "id: UIC-OLD-WIDGET\n"
        "title: Old Widget\n"
        "design_system: DS-CORE\n"
        "status: deprecated\n"
        "invariants:\n"
        "  - id: INV-UIC-DEPRECATED-IGNORED\n"  # eidos:fixture
        "    rule: Retired widget rule\n"
        "    test_binding: tests/missing.test.ts::gone\n"
        "---\n"
        "# Old Widget\n",
        encoding="utf-8",
    )
    (tests_dir / "nav.test.ts").write_text(
        'test("traps keyboard focus", () => {\n'
        "  // INV-UIC-NAV-FOCUS\n"  # eidos:fixture
        "  expect(true).toBe(true);\n"
        "});\n\n"
        'test("checks compliant prose suffix", () => {\n'
        "  // Enforces INV-AUTH-001-compliant session rendering\n"  # eidos:fixture
        "  expect(true).toBe(true);\n"
        "});\n\n"
        'test("checks extended uppercase id", () => {\n'
        "  // References INV-AUTH-1-EXTENDED only\n"  # eidos:fixture
        "  expect(true).toBe(true);\n"
        "});\n",
        encoding="utf-8",
    )
    skip_ts_content = (
        "// INV-SKIP-GUARD\n"  # eidos:fixture
        'describe("suite wrapper only", () => {\n'
        "  // Preceding comment on skipped test\n"
        '  test.skip("skipped \\"escaped\\" test case", () => {\n'
        "    // INV-SKIP-GUARD\n"  # eidos:fixture
        "  });\n"
        '  test.skip("skipped test case", () => {\n'
        "    // INV-SKIP-GUARD\n"  # eidos:fixture
        "  });\n"
        '  it.skip("it skipped", () => {\n'
        "    // INV-SKIP-GUARD\n"  # eidos:fixture
        "  });\n"
        '  test.todo("todo case");\n'
        '  test.fixme("fixme case", () => {\n'
        "    // INV-SKIP-GUARD\n"  # eidos:fixture
        "  });\n"
        '  xit("xit disabled", () => {\n'
        "    // INV-SKIP-GUARD\n"  # eidos:fixture
        "  });\n"
        '  xtest("xtest disabled", () => {\n'
        "    // INV-SKIP-GUARD\n"  # eidos:fixture
        "  });\n"
        '  test("unrelated active test", () => {\n'
        "    expect(1).toBe(1);\n"
        "  });\n"
        "});\n"
    )
    (tests_dir / "skip.test.ts").write_text(skip_ts_content, encoding="utf-8")

    traces = extract_invariants_and_verify(repo / "eidos", repo)
    by_id = {t.invariant_id: t for t in traces}
    assert "INV-UIC-DEPRECATED-IGNORED" not in by_id  # eidos:fixture
    assert by_id["INV-UIC-PLANNED-TBD"].has_test_coverage is True  # eidos:fixture
    assert by_id["INV-UIC-NAV-FOCUS"].has_test_coverage is True  # eidos:fixture
    assert by_id["INV-UIC-NAV-UNCOVERED"].has_test_coverage is False  # eidos:fixture
    assert by_id["INV-AUTH-001"].has_test_coverage is True  # eidos:fixture
    assert by_id["INV-AUTH-1"].has_test_coverage is False  # eidos:fixture
    assert by_id["INV-SKIP-GUARD"].has_test_coverage is False  # eidos:fixture

    # Also verify uncached raw-string fallback rejects disabled TS/JS modifiers and uppercase ID extensions
    raw_map = {
        "tests/skip.test.ts": skip_ts_content,
        "tests/nav.test.ts": (tests_dir / "nav.test.ts").read_text(encoding="utf-8"),
    }
    assert (
        _verify_single_invariant(
            "INV-SKIP-GUARD",  # eidos:fixture
            "tests/skip.test.ts::skipped test case",
            repo,
            raw_map,
            {},
        )
        == []
    )
    assert _verify_single_invariant("INV-SKIP-GUARD", "tests/skip.test.ts", repo, raw_map, {}) == []  # eidos:fixture
    assert _verify_single_invariant("INV-SKIP-GUARD", None, repo, raw_map, {}) == []  # eidos:fixture
    assert _verify_single_invariant(
        "INV-AUTH-001",  # eidos:fixture
        "tests/nav.test.ts::checks compliant prose suffix",
        repo,
        raw_map,
        {},
    ) == ["tests/nav.test.ts::checks compliant prose suffix"]
    assert (
        _verify_single_invariant(
            "INV-AUTH-1",  # eidos:fixture
            "tests/nav.test.ts::checks extended uppercase id",
            repo,
            raw_map,
            {},
        )
        == []
    )

    # Verify INV-UIC-NAV-FOCUS is NOT flagged as orphan, while undeclared INV-AUTH-1-EXTENDED IS flagged as orphan  # eidos:fixture
    orphans = detect_orphan_invariants(repo, {t.invariant_id for t in traces}, eidos_dir=repo / "eidos")
    orphan_ids = {oid for oid, _ in orphans}
    assert "INV-UIC-NAV-FOCUS" not in orphan_ids  # eidos:fixture
    assert "INV-AUTH-001" not in orphan_ids  # eidos:fixture
    assert "INV-AUTH-1-EXTENDED" in orphan_ids  # eidos:fixture

    # 2. Planned-mode `status: applied` SpecDelta verification & `_spec_coverage_verdict` enforcement
    (uic_dir / "nav-bar.md").write_text(
        "---\n"
        "type: design/ui-component\n"
        "id: UIC-NAV-BAR\n"
        "title: Navigation Bar\n"
        "design_system: DS-CORE\n"
        "status: active\n"
        "invariants:\n"
        "  - id: INV-UIC-NAV-FOCUS\n"  # eidos:fixture
        "    rule: Nav bar traps keyboard focus when drawer opens\n"
        "    test_binding: tests/nav.test.ts::traps keyboard focus\n"
        "---\n"
        "# Navigation Bar\n",
        encoding="utf-8",
    )
    (uic_dir / "planned-modal.md").unlink()
    (uic_dir / "deprecated-widget.md").unlink()
    (tests_dir / "nav.test.ts").write_text(
        'test("traps keyboard focus", () => {\n'
        "  // INV-UIC-NAV-FOCUS\n"  # eidos:fixture
        "  expect(true).toBe(true);\n"
        "});\n",
        encoding="utf-8",
    )
    (tests_dir / "skip.test.ts").unlink()
    (cnt_dir / "core.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CORE\n"
        "title: Core Service\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src/core\n"
        "---\n"
        "# Core Service\n\nProvides `boot`.\n",
        encoding="utf-8",
    )
    (src_dir / "mod.py").write_text("def boot() -> bool:\n    return True\n", encoding="utf-8")
    sp.run(["git", "add", "."], cwd=repo, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "baseline uic + core"], cwd=repo, env=git_env, check=True, capture_output=True)

    delta_header = (
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-900-PLAN\n"
        "title: Planned Export Feature\n"
        "status: {status}\n"
        "intent:\n"
        "  kind: feature\n"
        "  severity: medium\n"
        "  motivation: Add export_bundle capability\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: {target}\n"
        "    details: Update Core Service\n"
        "    expect:\n"
        "      body:\n"
        "        contains:\n"
        "          - {needle}\n"
        "---\n"
        "# SpecDelta: Planned Export Feature\n"
    )

    # (a) `status: proposed` SpecDelta-only authoring (no code_files) passes cleanly in Planned Mode
    (dlt_dir / "dlt-2026-900-plan.md").write_text(
        delta_header.format(status="proposed", target="architecture/containers/core.md", needle="export_bundle"),
        encoding="utf-8",
    )
    res_proposed_only = detect_drift(repo_root=repo, eidos_dir=repo / "eidos", uncommitted=True)
    assert res_proposed_only.workflow_mode == "planned"
    assert res_proposed_only.drift_detected is False
    assert res_proposed_only.is_clean is True

    # (b) `status: applied` SpecDelta with unfulfilled mutation (`export_bundle` missing from CNT-CORE) MUST fail!
    (dlt_dir / "dlt-2026-900-plan.md").write_text(
        delta_header.format(status="applied", target="CNT-CORE", needle="export_bundle"),
        encoding="utf-8",
    )
    res_applied_unfulfilled = detect_drift(repo_root=repo, eidos_dir=repo / "eidos", uncommitted=True)
    assert res_applied_unfulfilled.workflow_mode == "planned"
    assert res_applied_unfulfilled.drift_detected is True
    assert res_applied_unfulfilled.is_clean is False
    assert any("Unfulfilled SpecDelta mutation" in msg for msg in res_applied_unfulfilled.validation_errors)

    # (c) `status: applied` SpecDelta with fulfilled mutation ("Core Service") alongside a new public
    #     function `export_bundle` in `src/core/mod.py` NOT anchored in `core.md` MUST NOT bypass `_spec_coverage_verdict`!
    (dlt_dir / "dlt-2026-900-plan.md").write_text(
        delta_header.format(status="applied", target="CNT-CORE", needle="Core Service"),
        encoding="utf-8",
    )
    (src_dir / "mod.py").write_text(
        "def boot() -> bool:\n    return True\n\ndef export_bundle() -> bytes:\n    return b'ok'\n",
        encoding="utf-8",
    )
    (cnt_dir / "core.md").write_text(
        (cnt_dir / "core.md").read_text(encoding="utf-8") + "\n<!-- comment-only edit -->\n",
        encoding="utf-8",
    )
    res_applied_trivial = detect_drift(repo_root=repo, eidos_dir=repo / "eidos", uncommitted=True)
    assert res_applied_trivial.drift_detected is True
    assert res_applied_trivial.is_clean is False
    assert any(r["file"] == "src/core/mod.py" for r in res_applied_trivial.trivially_covered_files)

    # (d) Fulfill both the SpecDelta mutation AND substantive `export_bundle` anchor in `core.md` -> CLEAN!
    (cnt_dir / "core.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CORE\n"
        "title: Core Service\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src/core\n"
        "---\n"
        "# Core Service\n\nProvides `boot` and `export_bundle`.\n",
        encoding="utf-8",
    )
    res_applied_clean = detect_drift(repo_root=repo, eidos_dir=repo / "eidos", uncommitted=True)
    assert res_applied_clean.workflow_mode == "planned"
    assert res_applied_clean.drift_detected is False
    assert res_applied_clean.is_clean is True

    # (e) Commit-range Planned Mode with path-based target (`architecture/containers/core.md`) resolves cleanly
    (dlt_dir / "dlt-2026-900-plan.md").write_text(
        delta_header.format(status="proposed", target="architecture/containers/core.md", needle="export_bundle"),
        encoding="utf-8",
    )
    sp.run(["git", "add", "."], cwd=repo, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "planned commit range"], cwd=repo, env=git_env, check=True, capture_output=True)
    res_commit_planned = detect_drift(
        repo_root=repo, eidos_dir=repo / "eidos", base_ref="HEAD~1", head_ref="HEAD", uncommitted=False
    )
    assert res_commit_planned.workflow_mode == "planned"
    assert res_commit_planned.drift_detected is False
    assert res_commit_planned.is_clean is True

    # (f) `--strict` body-only edit covered by pre-apply SpecDelta vs uncovered trivial edit without delta,
    #     plus pre-existing `status: applied` delta prose edit & non-governed onboarding file no-op
    (dlt_dir / "dlt-2026-900-plan.md").write_text(
        delta_header.format(status="proposed", target="CNT-CORE", needle="export_bundle") + "\nStrict note.\n",
        encoding="utf-8",
    )
    (src_dir / "mod.py").write_text(
        "def boot() -> bool:\n    return bool(1)\n\ndef export_bundle() -> bytes:\n    return b'ok'\n",
        encoding="utf-8",
    )
    res_strict_covered = detect_drift(repo_root=repo, eidos_dir=repo / "eidos", uncommitted=True, strict=True)
    assert res_strict_covered.drift_detected is False

    (dlt_dir / "dlt-2026-900-plan.md").write_text(
        delta_header.format(status="applied", target="CNT-CORE", needle="export_bundle"),
        encoding="utf-8",
    )
    sp.run(["git", "add", "."], cwd=repo, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "apply delta"], cwd=repo, env=git_env, check=True, capture_output=True)

    # Editing prose on an already-applied delta + non-governed AGENTS.md/CLAUDE.md/SKILL.md + strict body-only trivial spec edit
    (dlt_dir / "dlt-2026-900-plan.md").write_text(
        (dlt_dir / "dlt-2026-900-plan.md").read_text(encoding="utf-8") + "\nArchived note.\n",
        encoding="utf-8",
    )
    (repo / "AGENTS.md").write_text("# Unmanaged notes\n", encoding="utf-8")
    (repo / "CLAUDE.md").write_text("# Unmanaged claude\n", encoding="utf-8")
    (repo / ".agents" / "skills" / "custom").mkdir(parents=True, exist_ok=True)
    # Remove .agents/skills right after checking non-governedrepo via _has_eidos_onboarding
    from eidos.vcs.drift import _has_eidos_onboarding, _materialize_head_snapshot

    empty_probe = tmp_path / "empty_probe"
    empty_probe.mkdir()
    assert _has_eidos_onboarding(empty_probe) is False
    (empty_probe / "skills-lock.json").write_text(
        '{"version": 1, "skills": {"eidos": {"source": "mchawa/eidos"}}}\n', encoding="utf-8"
    )
    assert _has_eidos_onboarding(empty_probe) is True
    assert _materialize_head_snapshot(repo, tmp_path, repo / "eidos", "eidos", "HEAD") is None
    assert _materialize_head_snapshot(repo, repo, repo / "eidos", "eidos", "INVALID_REF_DOES_NOT_EXIST") is None

    import shutil

    shutil.rmtree(repo / ".agents")
    (src_dir / "mod.py").write_text(
        "def boot() -> bool:\n    return bool(2)\n\ndef export_bundle() -> bytes:\n    return b'ok'\n",
        encoding="utf-8",
    )
    (cnt_dir / "core.md").write_text(
        (cnt_dir / "core.md").read_text(encoding="utf-8") + "\n<!-- strict trivial comment -->\n",
        encoding="utf-8",
    )
    res_strict_trivial = detect_drift(repo_root=repo, eidos_dir=repo / "eidos", uncommitted=True, strict=True)
    assert res_strict_trivial.drift_detected is True
    assert any(r["file"] == "src/core/mod.py" for r in res_strict_trivial.trivially_covered_files)
    assert "AGENTS.md" not in res_strict_trivial.validation_report.schema_errors
    assert "CLAUDE.md" not in res_strict_trivial.validation_report.schema_errors

    # 3. Overload-disambiguated keys in `_structural_addition_for` & `_SpecChangeInspector` edge branches
    smap = _SymbolMapCache(
        {
            "src/core/mod.ts": (
                "export function fmt(x: number): string { return ''; }",
                "export function fmt(x: string): string { return x; }",
            )
        }
    )
    smap._maps[("src/core/mod.ts", 0)] = {
        ("function", "fmt#1"): "1",
        ("function", "fmt#2"): "2",
    }
    smap._maps[("src/core/mod.ts", 1)] = {
        ("function", "fmt#1"): "1",
        ("function", "parse(raw:string)"): "3",
        ("function", "parse(raw:bytes)"): "4",
    }
    fake_diff = SimpleNamespace(
        added=[("function", "parse(raw:string)"), ("function", "parse(raw:bytes)")],
        boundary_added=[("function", "parse(raw:string)"), ("function", "parse(raw:bytes)")],
        removed=[("function", "fmt#2")],
    )
    add_info = _structural_addition_for("src/core/mod.ts", smap, symbol_diff=fake_diff)
    assert add_info is not None
    assert add_info.symbol_names == ["parse"]
    assert add_info.boundary_symbol_names == ["parse"]
    assert add_info.removed_symbol_names == []

    spec_vers = {
        "bad.json": ("{bad", "{bad2"),
        "bad.yaml": (":\n  - [unclosed", ":\n  - [changed"),
    }
    insp = _SpecDiffInspector(repo, None, "HEAD", True, versions_fn=lambda s: spec_vers.get(s, (None, None)))
    assert insp.is_substantive("bad.json") is True
    assert insp.is_substantive("bad.yaml") is True
    assert insp.head_content("architecture/containers/core.md") is not None
    assert insp.has_stale_removed_symbols("architecture/containers/core.md", ["export_bundle"]) is True

    # 4. Commit-range detect_drift rejects newly-applied SpecDelta with unfulfilled 'modify' lacking expect:
    #    and evicts temporary eidos_head_* snapshot instances from gi._INDEX_INSTANCES
    import subprocess

    import eidos.core.index.graph.graph_index as gi

    cr_repo = tmp_path / "commit_range_delta_repo"
    cr_repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=cr_repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@eidos.dev"], cwd=cr_repo, check=True)
    subprocess.run(["git", "config", "user.name", "Eidos Test"], cwd=cr_repo, check=True)
    (cr_repo / "src").mkdir()
    (cr_repo / "src" / "app.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
    cr_eidos = cr_repo / "eidos"
    (cr_eidos / "architecture" / "containers").mkdir(parents=True)
    (cr_eidos / "deltas").mkdir(parents=True)
    (cr_eidos / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-CR-001\ntitle: CR Sys\nstatus: active\narchetypes:\n  - cli\n---\n# CR Sys\n",
        encoding="utf-8",
    )
    (cr_eidos / "architecture" / "containers" / "app.md").write_text(
        "---\ntype: tech/container\nid: CNT-CR-APP\ntitle: CR App\nstatus: active\ncontainer_type: library\nruntime: Python 3.12\nsource_path: src\n---\n# CR App\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=cr_repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "initial"], cwd=cr_repo, check=True)
    base_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=cr_repo, text=True).strip()

    # Commit an applied SpecDelta claiming 'modify CNT-CR-APP' without actually modifying app.md
    (cr_eidos / "deltas" / "dlt-2026-999-unmodified.md").write_text(
        f"---\ntype: delta/mutation\nid: DLT-2026-999\ntitle: Unfulfilled Modify\nstatus: applied\nvcs:\n  branch: main\n  base_commit: {base_sha}\nintent:\n  kind: enabler\n  motivation: Test commit-range baseline check\nmutations:\n  - operation: modify\n    target: CNT-CR-APP\n    details: Should fail when CNT-CR-APP was never touched\n---\n# SpecDelta\n\n## Problem Statement\nTest.\n\n## Proposed Specification Changes\nTest.\n\n## Implementation Plan\n1. Test.\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=cr_repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "apply unfulfilled delta"], cwd=cr_repo, check=True)

    res_cr = detect_drift(repo_root=cr_repo, base_ref="HEAD~1", head_ref="HEAD", uncommitted=False)
    assert res_cr.is_clean is False
    assert res_cr.drift_detected is True
    dlt_errs = res_cr.validation_report.schema_errors.get("eidos/deltas/dlt-2026-999-unmodified.md", [])
    assert any("digest matches pre-delta baseline" in msg for msg in dlt_errs)
    assert not any("eidos_head_" in str(k) for k in gi._INDEX_INSTANCES)


def test_agent_memory_classification_drift_and_stop_hook_isolation(tmp_path):
    """Verify INV-DRIFT-MEMORY-FILE-ISOLATION: eidos/memory/** isolates into memory_files without
    misclassifying domains/memory/, remains clean on memory-only edits, and never masks code drift."""
    import subprocess

    from eidos.vcs.diff import classify_changed_files
    from eidos.vcs.drift import detect_drift

    repo = tmp_path / "repo"
    (repo / "src" / "app").mkdir(parents=True)
    (repo / "src" / "app" / "core.py").write_text("def run():\n    return 1\n", encoding="utf-8")
    (repo / "eidos" / "architecture" / "containers").mkdir(parents=True)
    (repo / "eidos" / "domains" / "core").mkdir(parents=True)
    (repo / "eidos" / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-MEM-DRIFT\ntitle: Mem Drift Demo\nstatus: active\narchetypes: [library]\n---\n# System\n",
        encoding="utf-8",
    )
    (repo / "eidos" / "domains" / "core" / "domain.md").write_text(
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core\nstatus: active\nclassification: core\n---\n# Domain\n",
        encoding="utf-8",
    )
    (repo / "eidos" / "architecture" / "containers" / "app.md").write_text(
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\ncontainer_type: library\nruntime: Python\nsource_path: src/app\ndomain: DOM-CORE\n---\n# App\n\n## Public Surface\n* `run`\n",
        encoding="utf-8",
    )

    for args in (
        ["init", "-q", "-b", "main"],
        ["config", "user.email", "dev@eidos.dev"],
        ["config", "user.name", "Dev"],
        ["add", "-A"],
        ["commit", "-qm", "init"],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)

    # 1. Path classification: top-level eidos/memory/** -> memory_files; eidos/domains/memory/ -> spec_files
    cls = classify_changed_files(
        [
            "eidos/memory/mem-real-sqlite-a3f9.md",
            "eidos/memory/archive/mem-old-1122.md",
            "eidos/domains/memory/domain.md",
        ],
        repo_root=repo,
        eidos_dir=repo / "eidos",
    )
    assert cls.memory_files == [
        "eidos/memory/mem-real-sqlite-a3f9.md",
        "eidos/memory/archive/mem-old-1122.md",
    ]
    assert cls.spec_files == ["eidos/domains/memory/domain.md"]
    assert cls.delta_files == []

    # 2. Memory-only edit produces clean drift
    (repo / "eidos" / "memory").mkdir(parents=True)
    (repo / "eidos" / "memory" / "mem-real-sqlite-a3f9.md").write_text(
        "---\n"
        "type: agent/memory\n"
        "id: MEM-REAL-SQLITE-A3F9\n"
        "title: Never mock SQLite\n"
        "category: feedback\n"
        "status: active\n"
        "summary: Use tmp_path SQLite DBs in integration tests.\n"
        "targets:\n"
        "  entities: [CMP-REMOVED]\n"
        "  paths: [eidos/architecture/components/removed.md]\n"
        "verified_at: '2026-11-24'\n"
        "---\n# Memory: Never mock SQLite\n\n## Guidance\nUse tmp_path.\n",
        encoding="utf-8",
    )

    drift_mem_only = detect_drift(repo, repo / "eidos", uncommitted=True)
    assert drift_mem_only.is_clean is True
    assert drift_mem_only.drift_detected is False
    assert drift_mem_only.validation_warnings == []

    # 3. Structural code addition + memory edit (no CNT-APP update) must still detect drift (no false-clean masking)
    (repo / "src" / "app" / "core.py").write_text(
        "def run():\n    return 1\n\ndef new_public_api():\n    return 2\n",
        encoding="utf-8",
    )
    drift_code_plus_mem = detect_drift(repo, repo / "eidos", uncommitted=True)
    assert drift_code_plus_mem.drift_detected is True
    assert drift_code_plus_mem.is_clean is False


def test_drift_ready_to_apply_deltas_and_fail_on_warnings(tmp_path: Path):
    """Verify INV-DRIFT-READY-TO-APPLY-DELTAS: diff-touched and spec-overlapping verified open SpecDeltas surface as ready_to_apply_deltas in eidos drift (JSON and Rich terminal) and escalate under --fail-on-warnings."""
    import subprocess

    from eidos.core.lifecycle.delta_engine import apply_delta, create_delta, set_delta_status
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec

    def _run_git(cwd: Path, *args: str) -> None:
        subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)

    repo = tmp_path / "ready_delta_drift"
    repo.mkdir()
    _run_git(repo, "init", "-b", "main")
    _run_git(repo, "config", "user.email", "test@example.com")
    _run_git(repo, "config", "user.name", "Test")

    init_repository(repo, title="Ready Delta Test")
    eidos_dir = repo / "eidos"
    spec_a = create_spec(eidos_dir, "persona", "PER-ALPHA", title="Alpha Persona")
    spec_b = create_spec(eidos_dir, "persona", "PER-BETA", title="Beta Persona")
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-m", "init")

    # Pre-existing unrelated verified open delta (must NOT be blamed when only PER-ALPHA changes)
    unrelated_dlt = create_delta(eidos_dir, "DLT-2026-001", title="Unrelated Beta Update", kind="enabler")
    unrelated_dlt.write_text(
        unrelated_dlt.read_text(encoding="utf-8").replace(
            "mutations: []",
            'mutations:\n  - operation: modify\n    target: PER-BETA\n    details: Update beta.\n    expect:\n      body:\n        contains:\n          - "BETA_DONE"',
        ),
        encoding="utf-8",
    )
    spec_b.write_text(spec_b.read_text(encoding="utf-8") + "\nBETA_DONE\n", encoding="utf-8")
    # Empty-mutation open delta (must NEVER be flagged as ready_to_apply)
    create_delta(eidos_dir, "DLT-2026-002", title="Empty Draft Delta", kind="enabler")
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-m", "preexisting open deltas")

    # 1. Diff-touched open delta with UNFULFILLED mutation -> ready_to_apply_deltas == [] and --fail-on-warnings passes
    dlt_alpha = create_delta(eidos_dir, "DLT-2026-010", title="Update Alpha Persona", kind="enabler")
    dlt_alpha_id = dlt_alpha.stem.upper()
    dlt_alpha.write_text(
        dlt_alpha.read_text(encoding="utf-8").replace(
            "mutations: []",
            'mutations:\n  - operation: modify\n    target: PER-ALPHA\n    details: Update alpha.\n    expect:\n      body:\n        contains:\n          - "ALPHA_READY"',
        ),
        encoding="utf-8",
    )
    res_unfulfilled = runner.invoke(
        app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--fail-on-warnings", "--json"]
    )
    assert res_unfulfilled.exit_code == 0, res_unfulfilled.output
    data_unfulfilled = orjson.loads(res_unfulfilled.output)
    assert data_unfulfilled["is_clean"] is True
    assert data_unfulfilled["ready_to_apply_deltas"] == []

    # 1b. Single-turn diff-touched case: open delta + target spec BOTH uncommitted together -> detected immediately
    orig_spec_a = spec_a.read_text(encoding="utf-8")
    spec_a.write_text(orig_spec_a + "\nALPHA_READY\n", encoding="utf-8")
    res_single_turn = runner.invoke(
        app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--fail-on-warnings", "--json"]
    )
    assert res_single_turn.exit_code == 1
    assert [d["id"] for d in orjson.loads(res_single_turn.output)["ready_to_apply_deltas"]] == [dlt_alpha_id]

    # 1c. Schema-invalid open delta with satisfied mutations must NOT be reported as ready_to_apply
    orig_dlt_alpha = dlt_alpha.read_text(encoding="utf-8")
    dlt_alpha.write_text(orig_dlt_alpha.replace("kind: enabler", "kind: invalid_kind"), encoding="utf-8")
    res_invalid_dlt = runner.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--json"])
    assert res_invalid_dlt.exit_code == 1
    inv_dlt_data = orjson.loads(res_invalid_dlt.output)
    assert inv_dlt_data["is_clean"] is False
    assert inv_dlt_data["ready_to_apply_deltas"] == []
    dlt_alpha.write_text(orig_dlt_alpha, encoding="utf-8")
    spec_a.write_text(orig_spec_a, encoding="utf-8")

    # 2. Commit the unfulfilled delta, then fulfill ONLY PER-ALPHA in working tree (spec-overlapping multi-commit case)
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-m", "propose DLT-2026-010")
    spec_a.write_text(spec_a.read_text(encoding="utf-8") + "\nALPHA_READY\n", encoding="utf-8")

    res_default_json = runner.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--json"])
    assert res_default_json.exit_code == 0
    data_ready = orjson.loads(res_default_json.output)
    assert data_ready["is_clean"] is True
    assert data_ready["drift_detected"] is False
    assert [d["id"] for d in data_ready["ready_to_apply_deltas"]] == [dlt_alpha_id]
    assert data_ready["ready_to_apply_deltas"][0]["verified_mutations"] == 1
    assert data_ready["ready_to_apply_deltas"][0]["total_mutations"] == 1

    # 3. Escalate under --fail-on-warnings (both proposed and in_review escalate; --warn-only suppresses exit 1)
    res_fail_rich = runner.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--fail-on-warnings"])
    assert res_fail_rich.exit_code == 1
    assert "Open SpecDeltas Ready to Apply (Advisory)" in res_fail_rich.output
    assert "1 ready-to-apply open SpecDelta(s)" in res_fail_rich.output

    res_warn_only = runner.invoke(
        app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--fail-on-warnings", "--warn-only"]
    )
    assert res_warn_only.exit_code == 0

    # 3b. Combined --fail-on-warnings banner when BOTH validation_warnings and ready_to_apply_deltas are non-empty
    import re

    (repo / "src" / "svc").mkdir(parents=True, exist_ok=True)
    dep_cnt = create_spec(eidos_dir, "container", "CNT-OLD-SVC", title="Old Service")
    act_cmp = create_spec(eidos_dir, "component", "CMP-NEW-SVC", title="New Service")
    dep_cnt.write_text(
        "---\ntype: tech/container\nid: CNT-OLD-SVC\ntitle: Old Service\nstatus: deprecated\n"
        "container_type: service\nruntime: Python\nsource_path: src/svc\n---\n# Old Service\n",
        encoding="utf-8",
    )
    act_cmp.write_text(
        "---\ntype: tech/component\nid: CMP-NEW-SVC\ntitle: New Service\nstatus: active\n"
        "container: CNT-OLD-SVC\nsource_path: src/svc\n---\n# New Service\n",
        encoding="utf-8",
    )
    res_combined = runner.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--fail-on-warnings"])
    assert res_combined.exit_code == 1
    combined_flat = re.sub(r"\s+", " ", res_combined.output)
    assert "advisory validation warning(s) and 1 ready-to-apply open SpecDelta(s)" in combined_flat, combined_flat
    dep_cnt.unlink()
    act_cmp.unlink()

    ok_st, msg_st, _, _ = set_delta_status(eidos_dir, dlt_alpha_id, "in_review")
    assert ok_st, msg_st
    res_in_review_fail = runner.invoke(
        app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--fail-on-warnings", "--json"]
    )
    assert res_in_review_fail.exit_code == 1
    in_review_data = orjson.loads(res_in_review_fail.output)
    assert in_review_data["ready_to_apply_deltas"][0]["status"] == "in_review"

    # 4. Commit on a branch and verify --base main --head HEAD detects ready_to_apply_deltas in commit-range mode
    _run_git(repo, "checkout", "-b", "feat/alpha")
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-m", "fulfill alpha without apply")
    res_branch_fail = runner.invoke(
        app, ["drift", "--base", "main", "--head", "HEAD", "--path", str(eidos_dir), "--fail-on-warnings", "--json"]
    )
    assert res_branch_fail.exit_code == 1
    assert [d["id"] for d in orjson.loads(res_branch_fail.output)["ready_to_apply_deltas"]] == [dlt_alpha_id]

    # 5. Apply delta -> ready_to_apply_deltas clears and --fail-on-warnings exits 0
    ok_app, msg_app, _ = apply_delta(eidos_dir, dlt_alpha_id)
    assert ok_app, msg_app
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-m", "apply DLT-2026-010")
    res_applied = runner.invoke(
        app, ["drift", "--base", "main", "--head", "HEAD", "--path", str(eidos_dir), "--fail-on-warnings", "--json"]
    )
    assert res_applied.exit_code == 0, res_applied.output
    assert orjson.loads(res_applied.output)["ready_to_apply_deltas"] == []


def test_drift_affected_memories_advisory_isolation(tmp_path: Path) -> None:
    """Verify INV-DRIFT-AFFECTED-MEMORIES-ADVISORY: diff-scoped affected_memories matching, --head snapshot isolation, and strict non-blocking semantics even under --fail-on-warnings."""
    import subprocess

    import orjson
    from typer.testing import CliRunner

    from eidos.cli.main import app
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.memory import add_memory, archive_memory

    def _run_git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)

    repo = tmp_path / "drift_mem_repo"
    repo.mkdir()
    _run_git(repo, "init", "-b", "main")
    _run_git(repo, "config", "user.email", "dev@example.com")
    _run_git(repo, "config", "user.name", "Dev")

    init_repository(repo, title="Drift Memory Repo")
    eidos_dir = repo / "eidos"
    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "api.py").write_text("def handle_request() -> int:\n    return 200\n", encoding="utf-8")
    (repo / "src" / "worker.py").write_text("def run_job() -> int:\n    return 1\n", encoding="utf-8")

    (eidos_dir / "architecture" / "containers" / "cnt-app.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-APP\n"
        "title: App Service\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src\n"
        "---\n# App Service\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "cmp-api.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-API\n"
        "title: ApiHandler\n"
        "container: CNT-APP\n"
        "status: active\n"
        "source_path: src/api.py\n"
        "---\n# ApiHandler\n\n## Public Surface\n* `handle_request()`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "cmp-worker.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-WORKER\n"
        "title: WorkerRunner\n"
        "container: CNT-APP\n"
        "status: active\n"
        "source_path: src/worker.py\n"
        "---\n# WorkerRunner\n\n## Public Surface\n* `run_job()`\n",
        encoding="utf-8",
    )

    _run_git(repo, "add", "-A")
    _run_git(repo, "commit", "-m", "initial")

    # Seed active fresh, stale, expired, unrelated, global, and archived memories
    m_fresh = add_memory(
        eidos_dir,
        title="Keep API response headers lowercase",
        guidance="Normalize response headers in src/api.py.",
        paths=["src/api.py"],
        use_semantic=False,
    )
    m_stale = add_memory(
        eidos_dir,
        title="Legacy API middleware cleanup",
        summary="Legacy middleware file was removed.",
        paths=["src/api.py", "src/removed_middleware.py"],
        use_semantic=False,
    )
    m_expired = add_memory(
        eidos_dir,
        title="Temporary API rate limit cap",
        category="project",
        summary="Temporary rate cap during migration.",
        entities=["CMP-API"],
        expires_at="2020-01-01",
        use_semantic=False,
    )
    m_unrelated = add_memory(
        eidos_dir,
        title="Worker batch size limit",
        summary="Keep worker batches under 500.",
        paths=["src/worker.py"],
        use_semantic=False,
    )
    m_global = add_memory(
        eidos_dir,
        title="Global formatting convention",
        summary="Run ruff format before pushing.",
        use_semantic=False,
    )
    m_archived = add_memory(
        eidos_dir,
        title="Archived API note",
        summary="Retired API tip.",
        paths=["src/api.py"],
        use_semantic=False,
    )
    archive_memory(eidos_dir, m_archived["id"], reason="Superseded")

    _run_git(repo, "add", "-A")
    _run_git(repo, "commit", "-m", "add team memories")

    # Body-only edit to src/api.py (zero drift, is_clean=True)
    (repo / "src" / "api.py").write_text("def handle_request() -> int:\n    return 201\n", encoding="utf-8")

    # 1. Uncommitted drift: diff-scoped affected_memories sorted by severity (expired -> stale -> fresh), strictly non-blocking
    res = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert res.is_clean is True
    assert res.drift_detected is False
    aff_ids = [m["id"] for m in res.affected_memories]
    assert aff_ids == [m_expired["id"], m_stale["id"], m_fresh["id"]]
    assert [m["freshness"] for m in res.affected_memories] == ["expired", "stale", "fresh"]
    assert m_unrelated["id"] not in aff_ids
    assert m_global["id"] not in aff_ids
    assert m_archived["id"] not in aff_ids

    # 2. CLI --json & Rich under --fail-on-warnings MUST stay exit code 0!
    cli = CliRunner()
    cli_json = cli.invoke(app, ["drift", "--uncommitted", "--fail-on-warnings", "--path", str(eidos_dir), "--json"])
    assert cli_json.exit_code == 0, cli_json.stdout
    payload = orjson.loads(cli_json.stdout)
    assert payload["is_clean"] is True
    assert [m["id"] for m in payload["affected_memories"]] == [m_expired["id"], m_stale["id"], m_fresh["id"]]

    cli_rich = cli.invoke(app, ["drift", "--uncommitted", "--fail-on-warnings", "--path", str(eidos_dir)])
    assert cli_rich.exit_code == 0, cli_rich.stdout
    rich_flat = " ".join(cli_rich.stdout.split())
    assert "Team Operational Memories Affected by Diff (Advisory)" in rich_flat
    assert f"eidos memory verify {m_stale['id']}" in rich_flat
    assert f"eidos memory archive {m_expired['id']}" in rich_flat

    # 3. --base/--head commit-range snapshot isolation: uncommitted memory edits MUST NOT leak into commit-range drift
    _run_git(repo, "add", "src/api.py")
    _run_git(repo, "commit", "-m", "body-only api tweak")
    m_wt_only = add_memory(
        eidos_dir,
        title="Working tree only API note",
        summary="Uncommitted note must not leak into commit-range drift.",
        paths=["src/api.py"],
        use_semantic=False,
    )

    range_res = detect_drift(repo_root=repo, eidos_dir=eidos_dir, base_ref="HEAD~1", head_ref="HEAD", uncommitted=False)
    assert range_res.is_clean is True
    range_ids = [m["id"] for m in range_res.affected_memories]
    assert m_wt_only["id"] not in range_ids
    assert range_ids == [m_expired["id"], m_stale["id"], m_fresh["id"]]
    # Committed path-anchored fresh memory stays 'fresh' (not 'unverifiable') in snapshot runs!
    fresh_item = next(m for m in range_res.affected_memories if m["id"] == m_fresh["id"])
    assert fresh_item["freshness"] == "fresh"
    assert str(tmp_path) not in fresh_item["relative_path"]

    # 4. Stacked applied SpecDeltas in the same diff: a later verified SemVer bump cleanly supersedes an earlier one
    (eidos_dir / "deltas").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "contracts").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "contracts" / "ctr-api.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-API\n"
        "title: App API\n"
        "status: active\n"
        'version: "2.1.0"\n'
        "protocol: other\n"
        "custom_protocol: internal_rpc\n"
        "container: CNT-APP\n"
        "---\n# App API\n\nSupports v2.0 and v2.1.\n",
        encoding="utf-8",
    )
    (eidos_dir / "deltas" / "dlt-2026-901-bump-major-aaaa.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-901-BUMP-MAJOR-AAAA\n"
        'title: "Major API bump"\n'
        "status: applied\n"
        "intent:\n  kind: feature\n  motivation: Major bump.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CTR-API\n"
        "    details: Bump CTR-API to 2.0.0.\n"
        "    expect:\n"
        "      frontmatter:\n"
        '        version: "2.0.0"\n'
        "      body:\n"
        "        contains: ['v2.0']\n"
        "---\n# SpecDelta: Major API bump\n",
        encoding="utf-8",
    )
    (eidos_dir / "deltas" / "dlt-2026-902-bump-minor-bbbb.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-902-BUMP-MINOR-BBBB\n"
        'title: "Minor API bump"\n'
        "status: applied\n"
        "intent:\n  kind: feature\n  motivation: Minor bump.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CTR-API\n"
        "    details: Bump CTR-API to 2.1.0.\n"
        "    expect:\n"
        "      frontmatter:\n"
        '        version: "2.1.0"\n'
        "      body:\n"
        "        contains: ['v2.1']\n"
        "---\n# SpecDelta: Minor API bump\n",
        encoding="utf-8",
    )
    stacked_res = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert stacked_res.is_clean is True, stacked_res.validation_errors

    # 4b. Security check: superseded SemVer MUST NOT waive an unfulfilled sibling expect.frontmatter key!
    (eidos_dir / "deltas" / "dlt-2026-901-bump-major-aaaa.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-901-BUMP-MAJOR-AAAA\n"
        'title: "Major API bump"\n'
        "status: applied\n"
        "intent:\n  kind: feature\n  motivation: Major bump.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CTR-API\n"
        "    details: Bump CTR-API to 2.0.0 and record DEC-NEVER-IMPLEMENTED.\n"
        "    expect:\n"
        "      frontmatter:\n"
        '        version: "2.0.0"\n'
        '        decisions.id: ["DEC-NEVER-IMPLEMENTED"]\n'
        "      body:\n"
        "        contains: ['v2.0']\n"
        "---\n# SpecDelta: Major API bump\n",
        encoding="utf-8",
    )
    bypass_res = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert bypass_res.is_clean is False
    assert any("DEC-NEVER-IMPLEMENTED" in e for e in bypass_res.validation_errors)

    # 4c. 3-delta chain (DLT-1 -> DLT-2 -> DLT-3) with path-vs-ID target normalization passes cleanly
    (eidos_dir / "domains" / "app" / "capabilities").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "domains" / "app" / "domain.md").write_text(
        "---\ntype: product/domain\nid: DOM-APP\ntitle: App\nstatus: active\nclassification: core\n---\n# App\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "app" / "capabilities" / "cap-app.md").write_text(
        "---\ntype: product/capability\nid: CAP-APP\ntitle: App Cap\ndomain: DOM-APP\nstatus: active\nversion: '1.2.0'\ntechnical:\n  containers: [CNT-APP]\n---\n# App Cap\n\nv1.1 and v1.2.\n",
        encoding="utf-8",
    )
    (eidos_dir / "deltas" / "dlt-2026-901-bump-major-aaaa.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-901-BUMP-MAJOR-AAAA\n"
        'title: "Major API bump"\n'
        "status: applied\n"
        "intent:\n  kind: feature\n  motivation: Major bump.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: eidos/architecture/contracts/ctr-api.md\n"
        "    details: Bump CTR-API to 2.0.0.\n"
        "    expect:\n"
        "      frontmatter:\n"
        '        version: "2.0.0"\n'
        "      body:\n"
        "        contains: ['v2.0']\n"
        "---\n# SpecDelta: Major API bump\n",
        encoding="utf-8",
    )
    (eidos_dir / "deltas" / "dlt-2026-902-bump-minor-bbbb.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-902-BUMP-MINOR-BBBB\n"
        'title: "Minor API and Cap bump"\n'
        "status: applied\n"
        "intent:\n  kind: feature\n  motivation: Minor bump.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CTR-API\n"
        "    details: Bump CTR-API to 2.1.0.\n"
        "    expect:\n"
        "      frontmatter:\n"
        '        version: "2.1.0"\n'
        "      body:\n"
        "        contains: ['v2.1']\n"
        "  - operation: modify\n"
        "    target: CAP-APP\n"
        "    details: Bump CAP-APP to 1.1.0.\n"
        "    expect:\n"
        "      frontmatter:\n"
        '        version: "1.1.0"\n'
        "      body:\n"
        "        contains: ['v1.1']\n"
        "---\n# SpecDelta: Minor API and Cap bump\n",
        encoding="utf-8",
    )
    (eidos_dir / "deltas" / "dlt-2026-903-bump-cap-cccc.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-903-BUMP-CAP-CCCC\n"
        'title: "Cap 1.2 bump"\n'
        "status: applied\n"
        "intent:\n  kind: feature\n  motivation: Cap bump.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CAP-APP\n"
        "    details: Bump CAP-APP to 1.2.0.\n"
        "    expect:\n"
        "      frontmatter:\n"
        '        version: "1.2.0"\n'
        "      body:\n"
        "        contains: ['v1.2']\n"
        "---\n# SpecDelta: Cap 1.2 bump\n",
        encoding="utf-8",
    )
    chain_res = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert chain_res.is_clean is True, chain_res.validation_errors

    # 5. Doc file edits (classification.doc_files) & parent container (CNT-*) anchors surface in affected_memories,
    #    while non-spec files under eidos/memory/ (e.g. notes.txt) stay excluded.
    (repo / "docs" / "guides").mkdir(parents=True, exist_ok=True)
    (repo / "docs" / "guides" / "cli.md").write_text("# CLI Guide\n", encoding="utf-8")
    m_doc = add_memory(
        eidos_dir,
        title="Docs CLI quote convention",
        summary="Keep quoted CLI examples free of nested flags.",
        paths=["docs/guides/**"],
        use_semantic=False,
    )
    m_parent_cnt = add_memory(
        eidos_dir,
        title="App container env var requirement",
        summary="CNT-APP requires APP_ENV set in tests.",
        entities=["CNT-APP"],
        use_semantic=False,
    )
    (eidos_dir / "memory" / "notes.txt").write_text("scratch\n", encoding="utf-8")
    (repo / "src" / "api.py").write_text("def handle_request() -> int:\n    return 202\n", encoding="utf-8")
    doc_cnt_res = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    doc_cnt_ids = [m["id"] for m in doc_cnt_res.affected_memories]
    assert m_doc["id"] in doc_cnt_ids
    assert m_parent_cnt["id"] in doc_cnt_ids
    assert all("eidos/memory/notes.txt" not in m["matched_paths"] for m in doc_cnt_res.affected_memories)


def test_stacked_applied_deltas_superseded_by_later_delta_verified_at_apply_commit(tmp_path: Path):
    """Stacked applied SpecDeltas in a multi-commit range pass when superseded by a later verified delta AND verified at their apply commit, while failing closed on unfulfilled, unguarded, or retroactively tampered deltas."""
    import os
    import subprocess as sp

    from eidos.vcs.snapshot import _find_delta_apply_commit, _resolve_range_commit_order

    repo = tmp_path / "repo"
    eidos_dir = repo / "eidos"
    cnt_dir = eidos_dir / "architecture" / "containers"
    cmp_dir = eidos_dir / "architecture" / "components"
    cap_dir = eidos_dir / "domains" / "core" / "capabilities"
    dlt_dir = eidos_dir / "deltas"
    src_app = repo / "src" / "app"
    tests_dir = repo / "tests"
    for d in (cnt_dir, cmp_dir, cap_dir, dlt_dir, src_app, tests_dir):
        d.mkdir(parents=True)

    git_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "t@e.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "t@e.com",
    }

    def _git(*args: str) -> str:
        res = sp.run(["git", *args], cwd=repo, env=git_env, check=True, capture_output=True, text=True)
        return res.stdout.strip()

    _git("init", "-b", "main")
    (eidos_dir / "architecture" / "system-architecture.md").write_text(
        "---\ntype: tech/architecture\nid: ARCH-STACK\ntitle: Arch\nstatus: active\nc4_context:\n  actors: []\n  external_systems: []\n---\n# Arch\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "core" / "domain.md").write_text(
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core Domain\nstatus: active\nclassification: core\n---\n# Core Domain\n",
        encoding="utf-8",
    )
    cnt_app = cnt_dir / "app.md"
    cnt_app.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-APP\n"
        "title: App\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: Python 3.12\n"
        "source_path: src/app\n"
        "---\n# App\n",
        encoding="utf-8",
    )
    cmp_mod = cmp_dir / "mod.md"
    cmp_mod.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-MOD\n"
        "title: Mod\n"
        "status: active\n"
        "container: CNT-APP\n"
        "source_path: src/app/old_mod.py\n"
        "---\n# Mod\n\nInitial module.\n",
        encoding="utf-8",
    )
    cap_core = cap_dir / "core.md"
    cap_core.write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-CORE\n"
        "title: Core Capability\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        'version: "1.0.0"\n'
        "technical:\n"
        "  containers: [CNT-APP]\n"
        "  invariants: []\n"
        "---\n# Core Capability\n",
        encoding="utf-8",
    )
    inv_id = f"{'INV'}-MOD-RULE"
    (src_app / "old_mod.py").write_text("def run_mod() -> int:\n    return 1\n", encoding="utf-8")
    (tests_dir / "test_mod.py").write_text(
        f"def test_mod_rule():\n    # {inv_id}\n    assert True\n",
        encoding="utf-8",
    )
    _git("add", ".")
    _git("commit", "-m", "chore: baseline C0")
    c0 = _git("rev-parse", "HEAD")

    # C1: Apply DLT-2026-001 referencing flat old_mod.py on CMP-MOD + adding a new invariant on CAP-CORE
    cmp_mod.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-MOD\n"
        "title: Mod\n"
        "status: active\n"
        "container: CNT-APP\n"
        "source_path: src/app/old_mod.py\n"
        "---\n# Mod\n\nImplements `run_mod` in `old_mod.py`.\n",
        encoding="utf-8",
    )
    cap_core.write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-CORE\n"
        "title: Core Capability\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        'version: "1.1.0"\n'
        "technical:\n"
        "  containers: [CNT-APP]\n"
        "  invariants:\n"
        f"    - id: {inv_id}\n"
        '      rule: "CMP-MOD keeps logic in old_mod.py."\n'
        "      test_binding: tests/test_mod.py::test_mod_rule\n"
        "---\n# Core Capability\n",
        encoding="utf-8",
    )
    dlt1 = dlt_dir / "dlt-2026-001-add-old-mod-aaaa.md"
    dlt1.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-001-ADD-OLD-MOD-AAAA\n"
        'title: "Add old_mod behavior"\n'
        "status: applied\n"
        "intent:\n  kind: feature\n  motivation: Add old_mod rule.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CMP-MOD\n"
        "    details: Document old_mod.py.\n"
        "    expect:\n"
        "      body:\n"
        "        contains: ['old_mod.py']\n"
        "  - operation: modify\n"
        "    target: CAP-CORE\n"
        "    details: Bump CAP-CORE version.\n"
        "    expect:\n"
        "      frontmatter:\n"
        '        version: "1.1.0"\n'
        "  - operation: add\n"
        f"    target: {inv_id}\n"
        "    details: Add test invariant.\n"
        "    expect:\n"
        "      frontmatter:\n"
        '        rule: "old_mod.py"\n'
        "---\n# SpecDelta: Add old_mod behavior\n",
        encoding="utf-8",
    )
    (src_app / "old_mod.py").write_text("def run_mod(scale: int = 1) -> int:\n    return scale\n", encoding="utf-8")
    _git("add", ".")
    _git("commit", "-m", "feat: apply DLT-2026-001")
    c1 = _git("rev-parse", "HEAD")

    # C2: Apply DLT-2026-002 reorganizing old_mod.py -> pkg/mod.py, superseding CMP-MOD and CAP-CORE
    (src_app / "pkg").mkdir()
    _git("mv", "src/app/old_mod.py", "src/app/pkg/mod.py")
    cmp_mod.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-MOD\n"
        "title: Mod\n"
        "status: active\n"
        "container: CNT-APP\n"
        "source_path: src/app/pkg/mod.py\n"
        "---\n# Mod\n\nImplements `run_mod` in `pkg/mod.py`.\n",
        encoding="utf-8",
    )
    cap_core.write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-CORE\n"
        "title: Core Capability\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        'version: "1.1.1"\n'
        "technical:\n"
        "  containers: [CNT-APP]\n"
        "  invariants:\n"
        f"    - id: {inv_id}\n"
        '      rule: "CMP-MOD keeps logic in pkg/mod.py."\n'
        "      test_binding: tests/test_mod.py::test_mod_rule\n"
        "---\n# Core Capability\n",
        encoding="utf-8",
    )
    dlt2 = dlt_dir / "dlt-2026-002-reorg-pkg-bbbb.md"
    dlt2.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-002-REORG-PKG-BBBB\n"
        'title: "Reorganize mod into pkg"\n'
        "status: applied\n"
        "intent:\n  kind: enabler\n  motivation: Move into subpackage.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CMP-MOD\n"
        "    details: Update CMP-MOD to pkg/mod.py.\n"
        "    expect:\n"
        "      body:\n"
        "        contains: ['pkg/mod.py']\n"
        "  - operation: modify\n"
        "    target: CAP-CORE\n"
        "    details: Update CAP-CORE invariant rule to pkg/mod.py.\n"
        "    expect:\n"
        "      frontmatter:\n"
        '        version: "1.1.1"\n'
        "      body:\n"
        "        contains: ['Core Capability']\n"
        "---\n# SpecDelta: Reorganize mod into pkg\n",
        encoding="utf-8",
    )
    _git("add", ".")
    _git("commit", "-m", "refactor: apply DLT-2026-002")
    c2 = _git("rev-parse", "HEAD")

    # 1. Positive: stacked push C0..C2 passes cleanly because DLT-001 verified at C1 and was superseded by DLT-002 at C2
    res_ok = detect_drift(repo_root=repo, eidos_dir=eidos_dir, base_ref=c0, head_ref=c2)
    assert res_ok.is_clean is True, res_ok.validation_errors
    assert res_ok.drift_detected is False
    assert res_ok.validation_errors == []

    # 2. Negative (retroactive tampering): editing DLT-001 at C3 after supersession MUST fail closed
    _git("checkout", "-b", "branch-tamper", c2)
    dlt1.write_text(
        dlt1.read_text(encoding="utf-8").replace("old_mod.py", "retroactive_bogus_token"),
        encoding="utf-8",
    )
    _git("add", ".")
    _git("commit", "-m", "chore: retroactively tamper DLT-001")
    c3_tamper = _git("rev-parse", "HEAD")
    res_tamper = detect_drift(repo_root=repo, eidos_dir=eidos_dir, base_ref=c0, head_ref=c3_tamper)
    assert res_tamper.is_clean is False
    assert res_tamper.drift_detected is True
    assert any("retroactive_bogus_token" in err for err in res_tamper.validation_errors)

    # 3. Negative (unguarded silent revert): mutating CMP-MOD after C1 WITHOUT a superseding delta MUST fail closed
    _git("checkout", "-b", "branch-unguarded", c1)
    cmp_mod.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-MOD\n"
        "title: Mod\n"
        "status: active\n"
        "container: CNT-APP\n"
        "source_path: src/app/old_mod.py\n"
        "---\n# Mod\n\nSilently dropped token.\n",
        encoding="utf-8",
    )
    _git("add", ".")
    _git("commit", "-m", "chore: silently drop CMP-MOD token")
    c2_revert = _git("rev-parse", "HEAD")
    res_revert = detect_drift(repo_root=repo, eidos_dir=eidos_dir, base_ref=c0, head_ref=c2_revert)
    assert res_revert.is_clean is False
    assert res_revert.drift_detected is True
    assert any("old_mod.py" in err for err in res_revert.validation_errors)

    # 4. Negative (unfulfilled at apply commit): DLT-003 unfulfilled at C1_bad MUST still fail even if DLT-004 touches CMP-MOD later
    _git("checkout", "-b", "branch-unfulfilled", c0)
    dlt_dir.mkdir(parents=True, exist_ok=True)
    dlt3 = dlt_dir / "dlt-2026-003-unfulfilled-cccc.md"
    dlt3.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-003-UNFULFILLED-CCCC\n"
        'title: "Never fulfilled delta"\n'
        "status: applied\n"
        "intent:\n  kind: feature\n  motivation: Unfulfilled test.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CMP-MOD\n"
        "    details: Claim never_written_token exists.\n"
        "    expect:\n"
        "      body:\n"
        "        contains: ['never_written_token']\n"
        "---\n# SpecDelta: Never fulfilled delta\n",
        encoding="utf-8",
    )
    _git("add", ".")
    _git("commit", "-m", "feat: commit unfulfilled DLT-003")
    cmp_mod.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-MOD\n"
        "title: Mod\n"
        "status: active\n"
        "container: CNT-APP\n"
        "source_path: src/app/old_mod.py\n"
        "---\n# Mod\n\nUpdated by valid DLT-004.\n",
        encoding="utf-8",
    )
    dlt4 = dlt_dir / "dlt-2026-004-valid-dddd.md"
    dlt4.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-004-VALID-DDDD\n"
        'title: "Valid later delta"\n'
        "status: applied\n"
        "intent:\n  kind: enabler\n  motivation: Valid update.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CMP-MOD\n"
        "    details: Update CMP-MOD.\n"
        "    expect:\n"
        "      body:\n"
        "        contains: ['valid DLT-004']\n"
        "---\n# SpecDelta: Valid later delta\n",
        encoding="utf-8",
    )
    _git("add", ".")
    _git("commit", "-m", "refactor: apply valid DLT-004")
    c2_unfulfilled = _git("rev-parse", "HEAD")
    res_unfulfilled = detect_drift(repo_root=repo, eidos_dir=eidos_dir, base_ref=c0, head_ref=c2_unfulfilled)
    assert res_unfulfilled.is_clean is False
    assert res_unfulfilled.drift_detected is True
    assert any("never_written_token" in err for err in res_unfulfilled.validation_errors)

    # 5. Direct helper boundary guards in snapshot.py
    assert _resolve_range_commit_order(repo, "--bad-ref", c2) == ("", {})
    assert _resolve_range_commit_order(repo, c0, "nonexistent_ref_xyz") == ("", {})
    head_sha, order = _resolve_range_commit_order(repo, c0, c2)
    assert head_sha == c2 and len(order) == 2
    assert _find_delta_apply_commit(repo, c0, head_sha, "", order) is None
    assert _find_delta_apply_commit(repo, c0, head_sha, "eidos/deltas/nonexistent.md", order) is None


def test_stacked_delta_historical_replay_emits_squash_safety_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Option A: applied SpecDeltas passing only via historical commit replay emit a squash-safety warning."""
    import subprocess
    from types import SimpleNamespace

    from eidos.core.spec.models import ValidationReport
    from eidos.vcs.report import _record_historical_replay_delta_warning, _record_unfulfilled_delta_errors

    # 1. Unit coverage for truncation (>3 items), deduplication, path remapping, and fallback error branch
    vr = ValidationReport()
    head_unres = [
        (i, SimpleNamespace(action="modify", target=f"CMP-T{i}"), f"/tmp/snap/eidos/c{i}.md missing token_{i}")
        for i in range(4)
    ]
    remap = lambda s: s.replace("/tmp/snap/", "")  # noqa: E731
    msg1 = _record_historical_replay_delta_warning(
        vr, "/tmp/snap/eidos/deltas/dlt-1.md", "DLT-1", "abcdef1234567890", head_unres, remap_path=remap
    )
    msg2 = _record_historical_replay_delta_warning(
        vr, "/tmp/snap/eidos/deltas/dlt-1.md", "DLT-1", "abcdef1234567890", head_unres, remap_path=remap
    )
    assert msg1 == msg2
    assert len(vr.warnings) == 1
    assert msg1.startswith("eidos/deltas/dlt-1.md: Applied SpecDelta 'DLT-1' passed only via historical commit replay")
    assert "abcdef123456" in msg1
    assert "(+1 more)" in msg1
    assert "/tmp/snap/" not in msg1
    assert "Squash-merging" in msg1

    _record_unfulfilled_delta_errors(
        vr, "eidos/deltas/dlt-2.md", None, None, "/tmp/snap/eidos/missing.md", remap_path=remap
    )
    assert vr.schema_errors["eidos/deltas/dlt-2.md"] == ["eidos/missing.md"]

    # 2. End-to-end Git test: multi-commit stacked deltas where DLT-2 overwrites DLT-1's body.contains text
    repo = tmp_path / "squash_warn_repo"
    repo.mkdir()
    eidos_dir = repo / "eidos"

    def _git(*args: str) -> str:
        proc = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)
        return proc.stdout.strip()

    _git("init", "-b", "main")
    _git("config", "user.email", "dev@eidos.dev")
    _git("config", "user.name", "Dev")

    (eidos_dir / "architecture" / "containers").mkdir(parents=True)
    (eidos_dir / "architecture" / "components").mkdir(parents=True)
    (eidos_dir / "deltas").mkdir(parents=True)
    (repo / "src" / "app").mkdir(parents=True)

    (eidos_dir / "architecture" / "system-architecture.md").write_text(
        "---\ntype: tech/architecture\nid: ARCH-APP\ntitle: App\nstatus: active\n"
        "c4_context:\n  actors: []\n  external_systems: []\n---\n# App\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "app.md").write_text(
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\n"
        "container_type: service\nruntime: Python 3.12\nsource_path: src/app\n---\n# App\n",
        encoding="utf-8",
    )
    cmp_mod = eidos_dir / "architecture" / "components" / "mod.md"
    cmp_mod.write_text(
        "---\ntype: tech/component\nid: CMP-MOD\ntitle: Mod\nstatus: active\nversion: '1.0.0'\n"
        "container: CNT-APP\nsource_path: src/app/mod.py\n---\n# Mod\n\nInitial text.\n",
        encoding="utf-8",
    )
    (repo / "src" / "app" / "mod.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
    _git("add", ".")
    _git("commit", "-m", "chore: baseline")
    c0 = _git("rev-parse", "HEAD")

    # C1: Apply DLT-1 expecting version 1.1.0 and old_phrase
    cmp_mod.write_text(
        "---\ntype: tech/component\nid: CMP-MOD\ntitle: Mod\nstatus: active\nversion: '1.1.0'\n"
        "container: CNT-APP\nsource_path: src/app/mod.py\n---\n# Mod\n\nImplements old_phrase behavior.\n",
        encoding="utf-8",
    )
    (eidos_dir / "deltas" / "dlt-2026-901-first-aaaa.md").write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-901-FIRST-AAAA\ntitle: First change\nstatus: applied\n"
        "intent:\n  kind: feature\n  motivation: Add old_phrase.\n"
        "mutations:\n  - operation: modify\n    target: CMP-MOD\n"
        "    details: Add old_phrase and bump version to 1.1.0.\n"
        "    expect:\n      frontmatter:\n        version: '1.1.0'\n"
        "      body:\n        contains:\n          - old_phrase\n"
        "---\n# First change\n",
        encoding="utf-8",
    )
    _git("add", ".")
    _git("commit", "-m", "feat: apply DLT-901")
    c1 = _git("rev-parse", "HEAD")

    # C2a (SemVer-only supersession): DLT-2 bumps version to 1.2.0 while preserving old_phrase -> ZERO replay warnings
    _git("checkout", "-b", "semver-only", c1)
    cmp_mod.write_text(
        "---\ntype: tech/component\nid: CMP-MOD\ntitle: Mod\nstatus: active\nversion: '1.2.0'\n"
        "container: CNT-APP\nsource_path: src/app/mod.py\n---\n# Mod\n\nImplements old_phrase and new_phrase behavior.\n",
        encoding="utf-8",
    )
    (eidos_dir / "deltas" / "dlt-2026-902-semver-bbbb.md").write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-902-SEMVER-BBBB\ntitle: SemVer bump\nstatus: applied\n"
        "intent:\n  kind: feature\n  motivation: Bump version keeping old_phrase.\n"
        "mutations:\n  - operation: modify\n    target: CMP-MOD\n"
        "    details: Bump version to 1.2.0 and add new_phrase.\n"
        "    expect:\n      frontmatter:\n        version: '1.2.0'\n"
        "      body:\n        contains:\n          - new_phrase\n"
        "---\n# SemVer bump\n",
        encoding="utf-8",
    )
    _git("add", ".")
    _git("commit", "-m", "feat: apply DLT-902 preserving old_phrase")
    c2_semver = _git("rev-parse", "HEAD")

    res_semver = detect_drift(repo_root=repo, eidos_dir=eidos_dir, base_ref=c0, head_ref=c2_semver)
    assert res_semver.is_clean is True, res_semver.validation_errors
    assert res_semver.validation_warnings == []

    # C2b (Prose rewrite requiring historical replay): DLT-3 drops old_phrase -> passes replay WITH squash-safety warning
    _git("checkout", "-b", "rewrite-branch", c1)
    cmp_mod.write_text(
        "---\ntype: tech/component\nid: CMP-MOD\ntitle: Mod\nstatus: active\nversion: '1.2.0'\n"
        "container: CNT-APP\nsource_path: src/app/mod.py\n---\n# Mod\n\nImplements rewritten_phrase behavior.\n",
        encoding="utf-8",
    )
    (eidos_dir / "deltas" / "dlt-2026-903-rewrite-cccc.md").write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-903-REWRITE-CCCC\ntitle: Rewrite wording\nstatus: applied\n"
        "intent:\n  kind: enabler\n  motivation: Reword old_phrase to rewritten_phrase.\n"
        "mutations:\n  - operation: modify\n    target: CMP-MOD\n"
        "    details: Replace old_phrase with rewritten_phrase.\n"
        "    expect:\n      frontmatter:\n        version: '1.2.0'\n"
        "      body:\n        contains:\n          - rewritten_phrase\n"
        "---\n# Rewrite wording\n",
        encoding="utf-8",
    )
    _git("add", ".")
    _git("commit", "-m", "refactor: apply DLT-903 rewriting old_phrase")
    c2_rewrite = _git("rev-parse", "HEAD")

    res_replay = detect_drift(repo_root=repo, eidos_dir=eidos_dir, base_ref=c0, head_ref=c2_rewrite)
    assert res_replay.is_clean is True, res_replay.validation_errors
    assert res_replay.drift_detected is False
    assert res_replay.validation_errors == []
    assert len(res_replay.validation_warnings) == 1
    warn_text = res_replay.validation_warnings[0]
    assert "DLT-2026-901-FIRST-AAAA" in warn_text
    assert c1[:12] in warn_text
    assert "[modify CMP-MOD]" in warn_text
    assert "old_phrase" in warn_text
    assert "Squash-merging" in warn_text
    assert "eidos_drift_snap" not in warn_text

    # CLI without --fail-on-warnings exits 0 (advisory); WITH --fail-on-warnings exits 1 pre-merge!
    monkeypatch.chdir(repo)
    cli_ok = runner.invoke(app, ["drift", "--base", c0, "--head", c2_rewrite, "--json"])
    assert cli_ok.exit_code == 0, cli_ok.stdout
    payload_ok = orjson.loads(cli_ok.stdout)
    assert payload_ok["is_clean"] is True
    assert any("DLT-2026-901-FIRST-AAAA" in w for w in payload_ok["validation_warnings"])

    cli_fail = runner.invoke(app, ["drift", "--base", c0, "--head", c2_rewrite, "--fail-on-warnings", "--json"])
    assert cli_fail.exit_code == 1, cli_fail.stdout
    payload_fail = orjson.loads(cli_fail.stdout)
    assert any("Squash-merging" in w for w in payload_fail["validation_warnings"])

    cli_semver_fail_flag = runner.invoke(
        app, ["drift", "--base", c0, "--head", c2_semver, "--fail-on-warnings", "--json"]
    )
    assert cli_semver_fail_flag.exit_code == 0, cli_semver_fail_flag.stdout
