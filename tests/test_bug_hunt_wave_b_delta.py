"""Regression tests for Wave B SpecDelta audit, verification, changelog, and conflict fixes (B3, B4, B5, B8)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import orjson
from typer.testing import CliRunner

from eidos.cli.main import app
from eidos.core.index.graph.graph_index import _INDEX_INSTANCES
from eidos.core.lifecycle.audit import AuditEngine
from eidos.core.lifecycle.changelog import ChangelogGenerator
from eidos.core.lifecycle.delta_engine import apply_delta
from eidos.core.lifecycle.delta_expectations import (
    _evaluate_declarative_postcondition,
    _list_contains_value,
    _values_equal,
)
from eidos.core.lifecycle.delta_verifier import detect_delta_conflicts, verify_delta_mutations
from eidos.core.spec.parser import parse_spec_file
from eidos.core.spec.validator import SpecValidator

runner = CliRunner()


def _git(repo: Path, *args: str, env: dict[str, str] | None = None) -> str:
    run_env = os.environ.copy()
    if env:
        run_env.update(env)
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        env=run_env,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_git_repo(repo: Path) -> None:
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "wave-b@example.com")
    _git(repo, "config", "user.name", "Wave B Tester")


def _close_index_instances() -> None:
    for inst in list(_INDEX_INSTANCES.values()):
        inst.close()
    _INDEX_INSTANCES.clear()


def _write_delta(
    deltas_dir: Path,
    delta_id: str,
    title: str,
    *,
    status: str = "applied",
    filename: str | None = None,
    extra_body: str = "",
) -> Path:
    deltas_dir.mkdir(parents=True, exist_ok=True)
    path = deltas_dir / (filename or f"{delta_id.lower()}.md")
    path.write_text(
        "---\n"
        "type: delta/mutation\n"
        f"id: {delta_id}\n"
        f'title: "{title}"\n'
        f"status: {status}\n"
        "intent:\n"
        "  kind: feature\n"
        f'  motivation: "Deliver {title}."\n'
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CNT-CORE\n"
        "---\n"
        f"# {title}\n"
        f"{extra_body}",
        encoding="utf-8",
    )
    return path


# ---------------------------------------------------------------------------
# B3: Active living-spec leaks must never bypass audit --strict via Rule 7
# ---------------------------------------------------------------------------


def test_b3_living_spec_rationale_words_flagged_as_active_spec_leak(tmp_path: Path) -> None:
    """B3: Active living specs referencing deleted entities with rationale words are flagged as active_spec_leak."""
    eidos_dir = tmp_path / "eidos"
    cmp_dir = eidos_dir / "architecture" / "components"
    cnt_dir = eidos_dir / "architecture" / "containers"
    deltas_dir = eidos_dir / "deltas"
    docs_dir = tmp_path / "docs"
    for d in (cmp_dir, cnt_dir, deltas_dir, docs_dir):
        d.mkdir(parents=True)

    # Container governing docs/ so docs/*.md files are included in the audit scan scope
    (cnt_dir / "cnt-docs.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-DOCS\n"
        "title: Docs Container\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: Markdown\n"
        "source_path:\n"
        "  - docs\n"
        "---\n"
        "# Docs Container\n",
        encoding="utf-8",
    )

    # Active living spec mentioning deleted CNT-LEGACY on lines with Rule 7 rationale words
    (cmp_dir / "auth.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-AUTH\n"
        "title: Auth Component\n"
        "status: active\n"
        "container: CNT-DOCS\n"
        "---\n"
        "# Auth Component\n\n"
        "Optional fallback calls CNT-LEGACY when cache misses.\n"
        "Previously integrated with CNT-LEGACY before migration.\n",
        encoding="utf-8",
    )

    # Active living spec with an explicit tombstone exemption still gets approved
    (cmp_dir / "exempt.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-EXEMPT\n"
        "title: Exempt Component\n"
        "status: active\n"
        "container: CNT-DOCS\n"
        "---\n"
        "# Exempt Component\n\n"
        "Optional compatibility note for CNT-LEGACY.\n",
        encoding="utf-8",
    )

    # Non-spec governed Markdown docs: rationale stays approved; bare reference stays unacknowledged
    (docs_dir / "migration.md").write_text(
        "Previously used CNT-LEGACY; replaced by CNT-DOCS.\n",
        encoding="utf-8",
    )
    (docs_dir / "guide.md").write_text(
        "Direct runtime call to CNT-LEGACY endpoint.\n",
        encoding="utf-8",
    )

    (deltas_dir / "dlt-2026-001-rm-aaaa.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-001-RM-AAAA\n"
        "title: Remove Legacy Container\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: enabler\n"
        "  motivation: Retire CNT-LEGACY completely.\n"
        "mutations:\n"
        "  - operation: remove\n"
        "    target: CNT-LEGACY\n"
        "tombstone:\n"
        "  allowed_reasons:\n"
        "    - path: eidos/architecture/components/exempt.md\n"
        "      reason: Explicit temporary migration note\n"
        "---\n"
        "# Remove Legacy Container\n",
        encoding="utf-8",
    )

    try:
        engine = AuditEngine(repo_root=tmp_path, eidos_dir=eidos_dir)
        res = engine.audit_delta("DLT-2026-001-RM-AAAA")
        assert res.is_clean is False
        assert res.status == "LEAKS_DETECTED"

        auth_unack = [f for f in res.unacknowledged_findings if f.file_path == "eidos/architecture/components/auth.md"]
        assert len(auth_unack) == 2
        assert all(f.classification == "active_spec_leak" for f in auth_unack)

        guide_unack = [f for f in res.unacknowledged_findings if f.file_path == "docs/guide.md"]
        assert len(guide_unack) == 1
        assert guide_unack[0].classification == "active_code_leak"

        approved_map = {f.file_path: f.classification for f in res.approved_findings}
        assert approved_map.get("docs/migration.md") == "documentation_rationale"
        assert approved_map.get("eidos/architecture/components/exempt.md") == "tombstone_exempt"
        assert "eidos/architecture/components/auth.md" not in approved_map

        cli_res = runner.invoke(
            app,
            ["delta", "audit", "DLT-2026-001-RM-AAAA", "--strict", "--json", "-p", str(eidos_dir)],
        )
        assert cli_res.exit_code == 1
        payload = orjson.loads(cli_res.stdout)
        assert payload["status"] == "LEAKS_DETECTED"
        assert payload["is_clean"] is False
        assert any(
            f["file_path"] == "eidos/architecture/components/auth.md" and f["classification"] == "active_spec_leak"
            for f in payload["unacknowledged_findings"]
        )
    finally:
        _close_index_instances()


# ---------------------------------------------------------------------------
# B4: verify_delta_mutations & apply_delta false-positive verification fixes
# ---------------------------------------------------------------------------


def test_b4_verify_rejects_nonexistent_sys_and_arch_targets(tmp_path: Path) -> None:
    """B4(a): Nonexistent SYS-* and ARCH-* modify targets fail verification instead of falling back to existing specs."""
    _init_git_repo(tmp_path)
    eidos_dir = tmp_path / "eidos"
    (eidos_dir / "architecture").mkdir(parents=True)
    (eidos_dir / "deltas").mkdir(parents=True)

    sys_file = eidos_dir / "system.md"
    sys_file.write_text(
        "---\n"
        "type: product/system\n"
        "id: SYS-REAL\n"
        "title: Real System\n"
        "status: active\n"
        "archetypes: [service]\n"
        "---\n"
        "# Real System\n",
        encoding="utf-8",
    )
    arch_file = eidos_dir / "architecture" / "c4-context.md"
    arch_file.write_text(
        "---\n"
        "type: tech/architecture\n"
        "id: ARCH-REAL\n"
        "title: Real Architecture\n"
        "status: active\n"
        "---\n"
        "# Real Architecture\n",
        encoding="utf-8",
    )
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "chore: baseline specs")

    # Modify both real specs so any fallback to them would look MODIFIED
    sys_file.write_text(sys_file.read_text(encoding="utf-8") + "\nUpdated system.\n", encoding="utf-8")
    arch_file.write_text(arch_file.read_text(encoding="utf-8") + "\nUpdated arch.\n", encoding="utf-8")

    bad_delta = eidos_dir / "deltas" / "dlt-2026-010-bad-sys-arch.md"
    bad_delta.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-010-BAD-SYS-ARCH\n"
        "title: Wrong SYS and ARCH Targets\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: enabler\n"
        "  motivation: Ensure wrong SYS/ARCH IDs are rejected.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: SYS-TOTALLY-WRONG-ID\n"
        "  - operation: modify\n"
        "    target: ARCH-NONEXISTENT-999\n"
        "---\n"
        "# Wrong Targets\n",
        encoding="utf-8",
    )

    good_delta = eidos_dir / "deltas" / "dlt-2026-011-real-sys-arch.md"
    good_delta.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-011-REAL-SYS-ARCH\n"
        "title: Exact SYS and ARCH Targets\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: enabler\n"
        "  motivation: Ensure exact SYS/ARCH IDs still verify.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: SYS-REAL\n"
        "  - operation: modify\n"
        "    target: ARCH-REAL\n"
        "---\n"
        "# Exact Targets\n",
        encoding="utf-8",
    )

    try:
        ok_bad, _, rep_bad = verify_delta_mutations(eidos_dir, "DLT-2026-010-BAD-SYS-ARCH")
        assert ok_bad is False and rep_bad is not None
        assert [m.status for m in rep_bad.mutations] == ["MISSING", "MISSING"]
        assert all(not m.verified for m in rep_bad.mutations)

        ok_apply_bad, _msg_bad, _ = apply_delta(eidos_dir, "DLT-2026-010-BAD-SYS-ARCH", verify=True)
        assert ok_apply_bad is False

        ok_good, _, rep_good = verify_delta_mutations(eidos_dir, "DLT-2026-011-REAL-SYS-ARCH")
        assert ok_good is True and rep_good is not None
        assert [m.status for m in rep_good.mutations] == ["MODIFIED", "MODIFIED"]
    finally:
        _close_index_instances()


def test_b4_correlated_list_of_dicts_frontmatter_expect(tmp_path: Path) -> None:
    """B4(b): Multi-key expect.frontmatter under a shared list-of-dicts prefix requires a single matching element."""
    _init_git_repo(tmp_path)
    eidos_dir = tmp_path / "eidos"
    cnt_dir = eidos_dir / "architecture" / "containers"
    cap_dir = eidos_dir / "domains" / "core" / "capabilities"
    deltas_dir = eidos_dir / "deltas"
    for d in (cnt_dir, cap_dir, deltas_dir):
        d.mkdir(parents=True)

    cnt_file = cnt_dir / "core.md"
    cnt_file.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CORE\n"
        "title: Core Container\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: Python\n"
        "source_path: src/core\n"
        "invariants:\n"
        "  - id: INV-CORE-1\n"  # eidos:fixture
        "    rule: Enforce rule one.\n"
        "    test_binding: tests/test_core.py::test_one\n"
        "  - id: INV-CORE-2\n"  # eidos:fixture
        "    rule: Enforce rule two.\n"
        "    test_binding: tests/test_core.py::test_two\n"
        "decisions:\n"
        "  - id: DEC-1\n"
        "    title: First Decision\n"
        "    tags: [alpha, beta]\n"
        "    rejected_alternatives:\n"
        "      - option: Option A\n"
        "        reason_rejected: Too slow\n"
        "      - option: Option B\n"
        "        reason_rejected: Too risky\n"
        "  - id: DEC-2\n"
        "    title: Second Decision\n"
        "    tags: [gamma]\n"
        "---\n"
        "# Core Container\n",
        encoding="utf-8",
    )
    cap_file = cap_dir / "cap-core.md"
    cap_file.write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-CORE\n"
        "title: Core Capability\n"
        "status: active\n"
        "technical:\n"
        "  invariants:\n"
        "    - id: INV-CAP-1\n"  # eidos:fixture
        "      rule: Cap rule one.\n"
        "      test_binding: tests/test_cap.py::test_one\n"
        "    - id: INV-CAP-2\n"  # eidos:fixture
        "      rule: Cap rule two.\n"
        "      test_binding: tests/test_cap.py::test_two\n"
        "---\n"
        "# Core Capability\n",
        encoding="utf-8",
    )
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "chore: baseline")

    # Unrelated prose edit so digest differs from baseline
    cnt_file.write_text(cnt_file.read_text(encoding="utf-8") + "\nUnrelated prose edit.\n", encoding="utf-8")
    cap_file.write_text(cap_file.read_text(encoding="utf-8") + "\nUnrelated prose edit.\n", encoding="utf-8")

    # Cross-element mismatch: INV-CORE-1 paired with INV-CORE-2's test_binding  # eidos:fixture
    dlt_mismatch = deltas_dir / "dlt-2026-020-cross-elem.md"
    dlt_mismatch.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-020-CROSS-ELEM\n"
        "title: Cross Element Mismatch\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: enabler\n"
        "  motivation: Ensure cross-element expect fails.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CNT-CORE\n"
        "    expect:\n"
        "      frontmatter:\n"
        "        invariants.id: INV-CORE-1\n"  # eidos:fixture
        "        invariants.test_binding: tests/test_core.py::test_two\n"
        "  - operation: modify\n"
        "    target: CAP-CORE\n"
        "    expect:\n"
        "      frontmatter:\n"
        "        technical.invariants.id: INV-CAP-1\n"  # eidos:fixture
        "        technical.invariants.test_binding: tests/test_cap.py::test_two\n"
        "---\n"
        "# Cross Element Mismatch\n",
        encoding="utf-8",
    )

    # Correlated single-element match + single-key multi-ID projection
    dlt_correlated = deltas_dir / "dlt-2026-021-correlated.md"
    dlt_correlated.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-021-CORRELATED\n"
        "title: Correlated Element Match\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: enabler\n"
        "  motivation: Ensure correlated element expect passes.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CNT-CORE\n"
        "    expect:\n"
        "      frontmatter:\n"
        "        invariants.id: INV-CORE-1\n"  # eidos:fixture
        "        invariants.test_binding: tests/test_core.py::test_one\n"
        "        decisions.id:\n"
        "          - DEC-1\n"
        "          - DEC-2\n"
        "  - operation: modify\n"
        "    target: CAP-CORE\n"
        "    expect:\n"
        "      frontmatter:\n"
        "        technical.invariants.id: INV-CAP-2\n"  # eidos:fixture
        "        technical.invariants.test_binding: tests/test_cap.py::test_two\n"
        "---\n"
        "# Correlated Element Match\n",
        encoding="utf-8",
    )

    try:
        ok_bad, _, rep_bad = verify_delta_mutations(eidos_dir, "DLT-2026-020-CROSS-ELEM")
        assert ok_bad is False and rep_bad is not None
        assert [m.status for m in rep_bad.mutations] == ["UNMODIFIED", "UNMODIFIED"]
        assert "frontmatter.invariants" in (rep_bad.mutations[0].failure_reason or "")
        assert "frontmatter.technical.invariants" in (rep_bad.mutations[1].failure_reason or "")

        ok_apply_bad, _, _ = apply_delta(eidos_dir, "DLT-2026-020-CROSS-ELEM", verify=True)
        assert ok_apply_bad is False

        ok_good, msg_good, rep_good = verify_delta_mutations(eidos_dir, "DLT-2026-021-CORRELATED")
        assert ok_good is True, msg_good
        assert rep_good is not None and [m.status for m in rep_good.mutations] == ["MODIFIED", "MODIFIED"]

        # Deeply nested list-of-dicts + cross-element list field + empty/non-dict list edge cases
        cnt_fm = parse_spec_file(cnt_file).frontmatter
        specs_lookup: dict[str, tuple[Path, str, dict[str, Any]]] = {"CNT-CORE": (cnt_file, "tech/container", cnt_fm)}

        # Nested rejected_alternatives cross-element mismatch must fail; correlated pair must pass
        diag_nested: list[str] = []
        assert (
            _evaluate_declarative_postcondition(
                {
                    "expect": {
                        "frontmatter": {
                            "decisions.id": "DEC-1",
                            "decisions.rejected_alternatives.option": "Option A",
                            "decisions.rejected_alternatives.reason_rejected": "Too risky",
                        }
                    }
                },
                "CNT-CORE",
                specs_lookup,
                {},
                diagnostics=diag_nested,
            )
            is False
        )
        assert any("frontmatter.decisions" in d for d in diag_nested)

        assert (
            _evaluate_declarative_postcondition(
                {
                    "expect": {
                        "frontmatter": {
                            "decisions.id": "DEC-1",
                            "decisions.rejected_alternatives.option": "Option A",
                            "decisions.rejected_alternatives.reason_rejected": "Too slow",
                        }
                    }
                },
                "CNT-CORE",
                specs_lookup,
                {},
            )
            is True
        )

        # Cross-element list field: alpha is on DEC-1, gamma is on DEC-2 -> must fail
        assert (
            _evaluate_declarative_postcondition(
                {
                    "expect": {
                        "frontmatter": {
                            "decisions.id": "DEC-1",
                            "decisions.tags": ["alpha", "gamma"],
                        }
                    }
                },
                "CNT-CORE",
                specs_lookup,
                {},
            )
            is False
        )
        assert (
            _evaluate_declarative_postcondition(
                {
                    "expect": {
                        "frontmatter": {
                            "decisions.id": "DEC-1",
                            "decisions.tags": ["alpha", "beta"],
                        }
                    }
                },
                "CNT-CORE",
                specs_lookup,
                {},
            )
            is True
        )

        # Empty list, non-dict list, prose list match, single-key failure, and str-vs-list edge cases
        edge_fm = {
            "empty_items": [],
            "nonempty_items": ["z"],
            "scalar_list": ["x", "y"],
            "rule": "Must enforce strict containment.",
        }
        edge_lookup = {"CNT-EDGE": (cnt_file, "tech/container", edge_fm)}
        assert (
            _evaluate_declarative_postcondition(
                {"expect": {"frontmatter": {"empty_items.id": "A", "empty_items.name": "B"}}},
                "CNT-EDGE",
                edge_lookup,
                {},
            )
            is False
        )
        assert (
            _evaluate_declarative_postcondition(
                {"expect": {"frontmatter": {"empty_items.id": [], "empty_items.name": []}}},
                "CNT-EDGE",
                edge_lookup,
                {},
            )
            is True
        )
        assert (
            _evaluate_declarative_postcondition(
                {"expect": {"frontmatter": {"scalar_list.a": "x", "scalar_list.b": "y"}}},
                "CNT-EDGE",
                edge_lookup,
                {},
            )
            is False
        )
        assert (
            _evaluate_declarative_postcondition(
                {"expect": {"frontmatter": {"empty_items": []}}},
                "CNT-EDGE",
                edge_lookup,
                {},
            )
            is True
        )
        diag_nonempty: list[str] = []
        assert (
            _evaluate_declarative_postcondition(
                {"expect": {"frontmatter": {"nonempty_items": []}}},
                "CNT-EDGE",
                edge_lookup,
                {},
                diagnostics=diag_nonempty,
            )
            is False
        )
        assert any("expected empty list" in d for d in diag_nonempty)
        assert (
            _evaluate_declarative_postcondition(
                {"expect": {"frontmatter": {"rule": ["enforce", "containment"]}}},
                "CNT-EDGE",
                edge_lookup,
                {},
            )
            is True
        )
        diag_str_list: list[str] = []
        assert (
            _evaluate_declarative_postcondition(
                {"expect": {"frontmatter": {"rule": ["enforce", "missing-phrase"]}}},
                "CNT-EDGE",
                edge_lookup,
                {},
                diagnostics=diag_str_list,
            )
            is False
        )
        assert any("missing expected list items" in d for d in diag_str_list)
        assert (
            _evaluate_declarative_postcondition(
                {"expect": {"frontmatter": {"decisions.title": "First"}}},
                "CNT-CORE",
                specs_lookup,
                {},
            )
            is True
        )
        diag_single_list: list[str] = []
        assert (
            _evaluate_declarative_postcondition(
                {"expect": {"frontmatter": {"decisions.id": ["DEC-1", "DEC-MISSING"]}}},
                "CNT-CORE",
                specs_lookup,
                {},
                diagnostics=diag_single_list,
            )
            is False
        )
        assert any("frontmatter.decisions.id" in d for d in diag_single_list)
    finally:
        _close_index_instances()


def test_b4_bool_vs_int_strict_equality_and_empty_expect_schema(tmp_path: Path) -> None:
    """INV-DELTA-NON-EMPTY-EXPECT-AND-CORRELATED-MATCH (B4): bool never matches int/float in expect.frontmatter, and empty expect blocks fail delta.schema.yaml."""
    # Direct helper checks
    assert _values_equal(True, 1) is False
    assert _values_equal(1, True) is False
    assert _values_equal(False, 0) is False
    assert _values_equal(0, False) is False
    assert _values_equal(True, 1.0) is False
    assert _values_equal(False, 0.0) is False
    assert _values_equal(True, True) is True
    assert _values_equal(1, 1) is True
    assert _values_equal([True], [1]) is False
    assert _values_equal({"flag": True}, {"flag": 1}) is False
    assert _values_equal({"flag": True, "n": [1, 2]}, {"flag": True, "n": [1, 2]}) is True
    assert _list_contains_value([1], True) is False
    assert _list_contains_value([True], 1) is False
    assert _list_contains_value([0], False) is False
    assert _list_contains_value([False], 0) is False
    assert _list_contains_value([True, 2], True) is True

    dummy_file = tmp_path / "dummy.md"
    dummy_file.write_text("# Dummy\n", encoding="utf-8")
    fm = {
        "enabled": True,
        "disabled": False,
        "count": 1,
        "zero": 0,
        "nums": [1, 0],
        "flags": [True, False],
        "nested": {"flag": True, "vals": [1]},
    }
    specs_lookup = {"CNT-BOOL": (dummy_file, "tech/container", fm)}

    for bad_fm in (
        {"enabled": 1},
        {"count": True},
        {"disabled": 0},
        {"zero": False},
        {"nums": [True]},
        {"nums": True},
        {"nums": [False]},
        {"flags": [1]},
        {"flags": 0},
        {"nested": {"flag": 1, "vals": [1]}},
        {"nested": {"flag": True, "vals": [True]}},
    ):
        diag: list[str] = []
        res = _evaluate_declarative_postcondition(
            {"expect": {"frontmatter": bad_fm}},
            "CNT-BOOL",
            specs_lookup,
            {},
            diagnostics=diag,
        )
        assert res is False, f"Expected bool/int mismatch to fail for {bad_fm!r}"
        assert diag

    assert (
        _evaluate_declarative_postcondition(
            {
                "expect": {
                    "frontmatter": {
                        "enabled": True,
                        "disabled": False,
                        "count": 1,
                        "zero": 0,
                        "nums": [1, 0],
                        "flags": [True],
                        "nested": {"flag": True, "vals": [1]},
                    }
                }
            },
            "CNT-BOOL",
            specs_lookup,
            {},
        )
        is True
    )

    # Runtime evaluator fails closed on empty expect, body, frontmatter, and frontmatter.custom
    for bad_expect_mut in (
        {"expect": {}},
        {"expect": {"body": {}}},
        {"expect": {"frontmatter": {}}},
        {"expect": {"frontmatter": {"custom": {}}}},
        {"expect": {"frontmatter": {"custom": None}}},
        {"expect": {"body": {"contains": []}}},
    ):
        diag_empty: list[str] = []
        assert (
            _evaluate_declarative_postcondition(bad_expect_mut, "CNT-BOOL", specs_lookup, {}, diagnostics=diag_empty)
            is False
        ), f"Expected empty expect to fail closed for {bad_expect_mut!r}"
        assert diag_empty

    # Schema validation rejects empty expect / expect.body / expect.frontmatter / expect.frontmatter.custom
    validator = SpecValidator()
    for label, expect_yaml in (
        ("empty_expect", "    expect: {}\n"),
        ("empty_body", "    expect:\n      body: {}\n"),
        ("empty_frontmatter", "    expect:\n      frontmatter: {}\n"),
        ("empty_custom", "    expect:\n      frontmatter:\n        custom: {}\n"),
    ):
        df = tmp_path / f"dlt-2026-099-{label}.md"
        df.write_text(
            "---\n"
            "type: delta/mutation\n"
            f"id: DLT-2026-099-{label.upper()}\n"
            "title: Empty Expect Test\n"
            "status: proposed\n"
            "intent:\n"
            "  kind: enabler\n"
            "  motivation: Ensure empty expect fails schema.\n"
            "mutations:\n"
            "  - operation: modify\n"
            "    target: CNT-CORE\n"
            f"{expect_yaml}"
            "---\n"
            "# Empty Expect\n",
            encoding="utf-8",
        )
        errs = validator.validate_document(parse_spec_file(df), check_mermaid=False)
        assert errs, f"Expected schema validation failure for {label}"

    # Non-empty expect passes schema validation cleanly
    ok_df = tmp_path / "dlt-2026-099-valid.md"
    ok_df.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-099-VALID\n"
        "title: Valid Expect Test\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: enabler\n"
        "  motivation: Ensure populated expect passes schema.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CNT-CORE\n"
        "    expect:\n"
        "      body:\n"
        "        contains: 'Core'\n"
        "      frontmatter:\n"
        "        status: active\n"
        "---\n"
        "# Valid Expect\n",
        encoding="utf-8",
    )
    assert validator.validate_document(parse_spec_file(ok_df), check_mermaid=False) == []


# ---------------------------------------------------------------------------
# B5: ChangelogGenerator branch/tag collisions, side-branch merges, co-tags
# ---------------------------------------------------------------------------


def test_b5_changelog_branch_tag_collision(tmp_path: Path) -> None:
    """B5(a): Branch and tag sharing the exact same name (v1.0.0) never emit tags/v1.0.0 or lose tag ancestors."""
    _init_git_repo(tmp_path)
    deltas_dir = tmp_path / "eidos" / "deltas"

    _write_delta(deltas_dir, "DLT-2026-001", "Initial Engine Feature")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "feat: Initial Engine Feature (DLT-2026-001)")
    _git(tmp_path, "tag", "v1.0.0")
    # Create a branch with the exact same name as tag v1.0.0
    _git(tmp_path, "branch", "v1.0.0")

    _write_delta(deltas_dir, "DLT-2026-002", "Second Release Feature")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "feat: Second Release Feature (DLT-2026-002)")
    _git(tmp_path, "tag", "v2.0.0")
    # Advance the colliding branch v1.0.0 to HEAD so bare ref resolution would disagree with refs/tags/v1.0.0
    _git(tmp_path, "branch", "-f", "v1.0.0", "HEAD")

    gen = ChangelogGenerator(repo_root=tmp_path, eidos_dir=tmp_path / "eidos")
    tags = gen.get_git_tags()
    assert [t["name"] for t in tags] == ["v1.0.0", "v2.0.0"]

    md = gen.generate_changelog(include_unreleased=True)
    assert "## [tags/v1.0.0]" not in md
    assert "## [1.0.0]" in md
    assert "## [2.0.0]" in md
    assert "## [Unreleased]" not in md

    v2_section, v1_section = md.split("## [2.0.0]", 1)[1].split("## [1.0.0]", 1)
    assert "DLT-2026-002" in v2_section
    assert "DLT-2026-001" not in v2_section
    assert "DLT-2026-001" in v1_section
    assert v1_section.count("DLT-2026-001") == 1
    assert len([ln for ln in v1_section.splitlines() if ln.startswith("- ")]) == 1


def test_b5_changelog_side_branch_merge_preserves_released_delta(tmp_path: Path) -> None:
    """B5(b): Merging an older side branch editing a still-proposed delta never moves an already-released delta to Unreleased."""
    _init_git_repo(tmp_path)
    deltas_dir = tmp_path / "eidos" / "deltas"

    t1 = {"GIT_AUTHOR_DATE": "2026-01-01T12:00:00Z", "GIT_COMMITTER_DATE": "2026-01-01T12:00:00Z"}
    t2 = {"GIT_AUTHOR_DATE": "2026-01-02T12:00:00Z", "GIT_COMMITTER_DATE": "2026-01-02T12:00:00Z"}
    t3 = {"GIT_AUTHOR_DATE": "2026-01-03T12:00:00Z", "GIT_COMMITTER_DATE": "2026-01-03T12:00:00Z"}
    t4 = {"GIT_AUTHOR_DATE": "2026-01-04T12:00:00Z", "GIT_COMMITTER_DATE": "2026-01-04T12:00:00Z"}

    # Jan 1: propose DLT-2026-001 on main, branch off 'side'
    d1 = _write_delta(deltas_dir, "DLT-2026-001", "Released Core Feature", status="proposed", extra_body="\nLine 1.\n")
    _git(tmp_path, "add", ".", env=t1)
    _git(tmp_path, "commit", "-m", "chore: propose DLT-2026-001", env=t1)
    _git(tmp_path, "branch", "side")

    # Jan 2: apply DLT-2026-001 on main and tag v1.0.0
    d1.write_text(d1.read_text(encoding="utf-8").replace("status: proposed", "status: applied", 1), encoding="utf-8")
    _git(tmp_path, "add", ".", env=t2)
    _git(tmp_path, "commit", "-m", "feat: apply DLT-2026-001", env=t2)
    _git(tmp_path, "tag", "v1.0.0", env=t2)

    # Jan 3: side branch edits still-proposed copy of DLT-2026-001
    _git(tmp_path, "checkout", "side")
    d1.write_text(d1.read_text(encoding="utf-8") + "\nSide branch proposed note.\n", encoding="utf-8")
    _git(tmp_path, "add", ".", env=t3)
    _git(tmp_path, "commit", "-m", "chore: side branch edit on proposed delta", env=t3)

    # Jan 4: merge side into main keeping applied (-s ours)
    _git(tmp_path, "checkout", "main")
    _git(tmp_path, "merge", "-s", "ours", "--no-edit", "side", env=t4)

    gen = ChangelogGenerator(repo_root=tmp_path, eidos_dir=tmp_path / "eidos")
    md = gen.generate_changelog(include_unreleased=True)
    assert "## [1.0.0]" in md
    assert "DLT-2026-001" in md.split("## [1.0.0]", 1)[1]
    assert "## [Unreleased]" not in md

    # Also verify a genuine mainline revert + re-apply moves attribution to the re-apply release
    t5 = {"GIT_AUTHOR_DATE": "2026-01-05T12:00:00Z", "GIT_COMMITTER_DATE": "2026-01-05T12:00:00Z"}
    t6 = {"GIT_AUTHOR_DATE": "2026-01-06T12:00:00Z", "GIT_COMMITTER_DATE": "2026-01-06T12:00:00Z"}
    d1.write_text(d1.read_text(encoding="utf-8").replace("status: applied", "status: proposed", 1), encoding="utf-8")
    _git(tmp_path, "add", ".", env=t5)
    _git(tmp_path, "commit", "-m", "chore: revert DLT-2026-001 to proposed", env=t5)
    d1.write_text(d1.read_text(encoding="utf-8").replace("status: proposed", "status: applied", 1), encoding="utf-8")
    _git(tmp_path, "add", ".", env=t6)
    _git(tmp_path, "commit", "-m", "feat: re-apply DLT-2026-001", env=t6)

    gen_reapplied = ChangelogGenerator(repo_root=tmp_path, eidos_dir=tmp_path / "eidos")
    md_reapplied = gen_reapplied.generate_changelog(include_unreleased=True)
    assert "## [Unreleased]" in md_reapplied
    unrel_part = md_reapplied.split("## [1.0.0]", 1)[0] if "## [1.0.0]" in md_reapplied else md_reapplied
    assert "DLT-2026-001" in unrel_part


def test_b5_changelog_cotagged_commits_prefer_canonical_semver(tmp_path: Path) -> None:
    """B5(c): Co-tagged commits prefer final SemVer tags over non-SemVer aliases and prerelease tags."""
    _init_git_repo(tmp_path)
    deltas_dir = tmp_path / "eidos" / "deltas"

    t1 = {"GIT_AUTHOR_DATE": "2026-01-01T12:00:00Z", "GIT_COMMITTER_DATE": "2026-01-01T12:00:00Z"}
    t2 = {"GIT_AUTHOR_DATE": "2026-01-02T12:00:00Z", "GIT_COMMITTER_DATE": "2026-01-02T12:00:00Z"}
    t3 = {"GIT_AUTHOR_DATE": "2026-01-03T12:00:00Z", "GIT_COMMITTER_DATE": "2026-01-03T12:00:00Z"}
    t4 = {"GIT_AUTHOR_DATE": "2026-01-04T12:00:00Z", "GIT_COMMITTER_DATE": "2026-01-04T12:00:00Z"}

    # Commit 1: lightweight 'latest' (earlier timestamp) + annotated 'v1.0.0' (later timestamp) + '1.0.0' + 'v1.0.0-rc.1'
    _write_delta(deltas_dir, "DLT-2026-001", "Stable v1 Feature")
    _git(tmp_path, "add", ".", env=t1)
    _git(tmp_path, "commit", "-m", "feat: Stable v1 Feature (DLT-2026-001)", env=t1)
    c1 = _git(tmp_path, "rev-parse", "HEAD")
    _git(tmp_path, "tag", "latest", env=t1)
    _git(tmp_path, "tag", "v1.0.0-rc.1", env=t1)
    _git(tmp_path, "tag", "1.0.0", env=t2)
    _git(tmp_path, "tag", "-a", "v1.0.0", "-m", "Release v1.0.0", env=t2)

    # Single-commit co-tag check before adding later releases
    gen_single = ChangelogGenerator(repo_root=tmp_path, eidos_dir=tmp_path / "eidos")
    single_tags = gen_single.get_git_tags()
    assert single_tags[0]["name"] == "v1.0.0"
    md_single = gen_single.generate_changelog(include_unreleased=True)
    assert "## [1.0.0]" in md_single
    assert "## [latest]" not in md_single
    assert "## [1.0.0-rc.1]" not in md_single
    assert "DLT-2026-001" in md_single

    # Commit 2: co-tagged prereleases on same commit (v2.0.0-rc.2 + v2.0.0-rc.10 + non-SemVer aliases)
    _write_delta(deltas_dir, "DLT-2026-002", "RC Only Feature")
    _git(tmp_path, "add", ".", env=t3)
    _git(tmp_path, "commit", "-m", "feat: RC Only Feature (DLT-2026-002)", env=t3)
    _git(tmp_path, "tag", "v2.0.0-rc.2", env=t3)
    _git(tmp_path, "tag", "v2.0.0-rc.10", env=t3)
    _git(tmp_path, "tag", "rc-alias-b", env=t3)
    _git(tmp_path, "tag", "rc-alias-a", env=t3)

    # Commit 3: co-tagged v2.0.0-rc.11 + v2.0.0 + floating 'stable'
    _write_delta(deltas_dir, "DLT-2026-003", "Stable v2 Feature")
    _git(tmp_path, "add", ".", env=t4)
    _git(tmp_path, "commit", "-m", "feat: Stable v2 Feature (DLT-2026-003)", env=t4)
    _git(tmp_path, "tag", "stable", env=t4)
    _git(tmp_path, "tag", "v2.0.0-rc.11", env=t4)
    _git(tmp_path, "tag", "-a", "v2.0.0", "-m", "Release v2.0.0", env=t4)

    gen = ChangelogGenerator(repo_root=tmp_path, eidos_dir=tmp_path / "eidos")
    tags = gen.get_git_tags()
    tag_names = [t["name"] for t in tags]
    assert (
        tag_names.index("v1.0.0")
        < tag_names.index("1.0.0")
        < tag_names.index("v1.0.0-rc.1")
        < tag_names.index("latest")
    )
    assert (
        tag_names.index("v2.0.0-rc.10")
        < tag_names.index("v2.0.0-rc.2")
        < tag_names.index("rc-alias-a")
        < tag_names.index("rc-alias-b")
    )
    assert tag_names.index("v2.0.0") < tag_names.index("v2.0.0-rc.11") < tag_names.index("stable")
    assert tag_names.index("v1.0.0") < tag_names.index("v2.0.0-rc.10") < tag_names.index("v2.0.0")

    # Even if caller passes non-canonical tag order to _resolve_delta_release, canonical SemVer wins
    manual_reversed = [
        {"name": "latest", "commit": c1},
        {"name": "v1.0.0-rc.1", "commit": c1},
        {"name": "v1.0.0", "commit": c1},
    ]
    assert gen._resolve_delta_release(c1, manual_reversed) == "v1.0.0"

    md = gen.generate_changelog(include_unreleased=True)
    assert "## [2.0.0]" in md
    assert "## [2.0.0-rc.10]" in md
    assert "## [1.0.0]" in md
    assert "## [latest]" not in md
    assert "## [stable]" not in md
    assert "## [1.0.0-rc.1]" not in md
    assert "## [2.0.0-rc.2]" not in md
    assert "## [2.0.0-rc.11]" not in md
    assert "## [rc-alias-a]" not in md
    assert md.index("## [2.0.0]") < md.index("## [2.0.0-rc.10]") < md.index("## [1.0.0]")
    assert "DLT-2026-003" in md.split("## [2.0.0]", 1)[1].split("## [2.0.0-rc.10]", 1)[0]
    assert "DLT-2026-002" in md.split("## [2.0.0-rc.10]", 1)[1].split("## [1.0.0]", 1)[0]
    assert "DLT-2026-001" in md.split("## [1.0.0]", 1)[1]


# ---------------------------------------------------------------------------
# B8: detect_delta_conflicts parent spec vs child INV-* direct conflicts
# ---------------------------------------------------------------------------


def test_b8_delta_conflicts_parent_vs_child_invariant(tmp_path: Path) -> None:
    """B8: Removing or modifying a parent spec while another delta mutates its child INV-* is a direct conflict."""
    eidos_dir = tmp_path / "eidos"
    cnt_dir = eidos_dir / "architecture" / "containers"
    cap_dir = eidos_dir / "domains" / "auth" / "capabilities"
    deltas_dir = eidos_dir / "deltas"
    for d in (cnt_dir, cap_dir, deltas_dir):
        d.mkdir(parents=True)

    (cnt_dir / "core.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CORE\n"
        "title: Core Container\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: Python\n"
        "source_path: src/core\n"
        "invariants:\n"
        "  - id: INV-CORE-RULE\n"  # eidos:fixture
        "    rule: Core invariant rule.\n"
        "    test_binding: TBD\n"
        "---\n"
        "# Core Container\n",
        encoding="utf-8",
    )
    (cap_dir / "auth.md").write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-AUTH\n"
        "title: Auth Capability\n"
        "status: active\n"
        "technical:\n"
        "  invariants:\n"
        "    - id: INV-AUTH-TOKEN\n"  # eidos:fixture
        "      rule: Token invariant rule.\n"
        "      test_binding: TBD\n"
        "---\n"
        "# Auth Capability\n",
        encoding="utf-8",
    )

    # Delta A removes CNT-CORE; Delta B modifies child INV-CORE-RULE -> HIGH direct conflict  # eidos:fixture
    (deltas_dir / "dlt-2026-301-rm-core.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-301-RM-CORE\n"
        "title: Remove Core Container\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: enabler\n"
        "  motivation: Remove CNT-CORE.\n"
        "mutations:\n"
        "  - operation: remove\n"
        "    target: CNT-CORE\n"
        "---\n"
        "# Remove Core\n",
        encoding="utf-8",
    )
    (deltas_dir / "dlt-2026-302-mod-inv.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-302-MOD-INV\n"
        "title: Modify Core Invariant\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: enabler\n"
        "  motivation: Update INV-CORE-RULE.\n"  # eidos:fixture
        "mutations:\n"
        "  - operation: modify\n"
        "    target: INV-CORE-RULE\n"  # eidos:fixture
        "---\n"
        "# Modify Core Inv\n",
        encoding="utf-8",
    )

    # Delta C modifies CAP-AUTH; Delta D modifies child INV-AUTH-TOKEN -> MEDIUM direct conflict  # eidos:fixture
    (deltas_dir / "dlt-2026-303-mod-cap.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-303-MOD-CAP\n"
        "title: Modify Auth Capability\n"
        "status: approved\n"
        "intent:\n"
        "  kind: feature\n"
        "  motivation: Update CAP-AUTH.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CAP-AUTH\n"
        "---\n"
        "# Modify Cap\n",
        encoding="utf-8",
    )
    (deltas_dir / "dlt-2026-304-mod-auth-inv.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-304-MOD-AUTH-INV\n"
        "title: Modify Auth Invariant\n"
        "status: in_review\n"
        "intent:\n"
        "  kind: feature\n"
        "  motivation: Update INV-AUTH-TOKEN.\n"  # eidos:fixture
        "mutations:\n"
        "  - operation: modify\n"
        "    target: INV-AUTH-TOKEN\n"  # eidos:fixture
        "---\n"
        "# Modify Auth Inv\n",
        encoding="utf-8",
    )

    try:
        rep_no_br = detect_delta_conflicts(eidos_dir, include_blast_radius=False)
        assert rep_no_br["has_direct_conflicts"] is True
        assert rep_no_br["summary"]["high"] == 1
        assert rep_no_br["summary"]["medium"] == 1
        assert any(
            c["delta_a"] == "DLT-2026-301-RM-CORE"
            and c["delta_b"] == "DLT-2026-302-MOD-INV"
            and c["target"] == "CNT-CORE"
            and c["severity"] == "high"
            for c in rep_no_br["direct_target_conflicts"]
        )
        assert any(
            c["delta_a"] == "DLT-2026-303-MOD-CAP"
            and c["delta_b"] == "DLT-2026-304-MOD-AUTH-INV"
            and c["target"] == "CAP-AUTH"
            and c["severity"] == "medium"
            for c in rep_no_br["direct_target_conflicts"]
        )

        # With blast radius enabled, parent-vs-INV-* stays a HIGH direct conflict (never downgraded to info overlap)
        rep_with_br = detect_delta_conflicts(eidos_dir, include_blast_radius=True)
        assert rep_with_br["summary"]["high"] == 1
        assert any(
            c["target"] == "CNT-CORE" and c["severity"] == "high" for c in rep_with_br["direct_target_conflicts"]
        )

        # CLI --no-blast-radius --strict --json exits 1 with the direct conflict
        cli_res = runner.invoke(
            app,
            ["delta", "conflicts", "--path", str(eidos_dir), "--no-blast-radius", "--strict", "--json"],
        )
        assert cli_res.exit_code == 1
        payload = orjson.loads(cli_res.stdout)
        assert payload["has_direct_conflicts"] is True
        assert payload["summary"]["high"] == 1
    finally:
        _close_index_instances()
