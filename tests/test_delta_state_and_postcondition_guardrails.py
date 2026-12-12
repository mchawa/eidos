"""Guardrail tests for INV-DELTA-EMPTY-LIST-AND-STATE-GUARD (DLT-2026-228)."""

from __future__ import annotations

import ast
import subprocess
from pathlib import Path

from eidos.core.lifecycle import delta_engine, delta_verifier
from eidos.core.lifecycle.delta_engine import apply_delta, resolve_delta_target_path, set_delta_status
from eidos.core.lifecycle.delta_verifier import _evaluate_declarative_postcondition


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )


def test_inv_delta_empty_list_and_state_guard(tmp_path: Path) -> None:
    """INV-DELTA-EMPTY-LIST-AND-STATE-GUARD: non-vacuous empty-list expect, rejected->applied guard, and target resolver."""
    # 1. Exact facade identity & CNT-EIDOS-CORE import boundary (zero eidos.vcs.* imports)
    assert delta_engine.resolve_delta_target_path is delta_verifier.resolve_delta_target_path
    dv_tree = ast.parse(Path(delta_verifier.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(dv_tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("eidos.vcs"), alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("eidos.vcs"), node.module

    # 2. Canonical resolve_delta_target_path coverage
    assert (
        resolve_delta_target_path("../architecture/components/foo.adoc", "eidos/deltas/dlt-1.adoc")
        == "eidos/architecture/components/foo.adoc"
    )
    assert (
        resolve_delta_target_path("../../architecture/components/foo.adoc", "eidos/deltas/archive/dlt-1.adoc")
        == "eidos/architecture/components/foo.adoc"
    )
    assert (
        resolve_delta_target_path("eidos/architecture/containers/../components/foo.adoc", "eidos/deltas/dlt-1.adoc")
        == "eidos/architecture/components/foo.adoc"
    )
    assert (
        resolve_delta_target_path("architecture/containers/../components/foo.adoc", "eidos/deltas/dlt-1.adoc")
        == "eidos/architecture/components/foo.adoc"
    )
    assert resolve_delta_target_path("CMP-FOO", "eidos/deltas/dlt-1.adoc") is None
    assert resolve_delta_target_path("../../src/foo.py", "eidos/deltas/dlt-1.adoc") is None
    assert resolve_delta_target_path("eidos/deltas/../../src/foo.py", "eidos/deltas/dlt-1.adoc") is None
    assert (
        resolve_delta_target_path("../architecture/components/foo.adoc", "deltas/dlt-1.adoc", eidos_rel_prefix="")
        == "architecture/components/foo.adoc"
    )
    assert (
        resolve_delta_target_path(
            "../architecture/components/foo.adoc",
            "docs/specs/deltas/dlt-1.adoc",
            eidos_rel_prefix="docs/specs",
        )
        == "docs/specs/architecture/components/foo.adoc"
    )

    # 3. Non-vacuous empty-list expect.frontmatter post-condition
    diags: list[str] = []
    ok_non_empty = _evaluate_declarative_postcondition(
        {"expect": {"frontmatter": {"depends_on": []}}},
        "CNT-APP",
        {"CNT-APP": (tmp_path / "app.adoc", "", {"depends_on": ["CNT-LEGACY"]})},
        {},
        diagnostics=diags,
    )
    assert ok_non_empty is False
    assert any("expected empty list []" in d for d in diags), diags

    diags_ok: list[str] = []
    ok_empty = _evaluate_declarative_postcondition(
        {"expect": {"frontmatter": {"depends_on": []}}},
        "CNT-APP",
        {"CNT-APP": (tmp_path / "app.adoc", "", {"depends_on": []})},
        {},
        diagnostics=diags_ok,
    )
    assert ok_empty is True
    assert not diags_ok

    # 4. Shared apply preconditions: rejected -> applied blocked on BOTH apply_delta and set_delta_status
    repo = tmp_path / "delta_repo"
    ed = repo / "eidos"
    (ed / "architecture" / "containers").mkdir(parents=True)
    (ed / "deltas").mkdir(parents=True)
    (ed / "system.adoc").write_text(
        "---\ntype: tech/system\nid: SYS-DEMO\ntitle: Demo\nstatus: active\n---\n= System: Demo\n",
        encoding="utf-8",
    )
    cnt_path = ed / "architecture" / "containers" / "app.adoc"
    cnt_path.write_text(
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\ncontainer_type: service\n"
        "status: active\ndepends_on:\n  - CNT-LEGACY\n---\n= Container: App\n",
        encoding="utf-8",
    )
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "initial")

    # Modify container so delta mutations would verify if not rejected
    cnt_path.write_text(
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\ncontainer_type: service\n"
        "status: active\ndepends_on: []\n---\n= Container: App\n\nUpdated body.\n",
        encoding="utf-8",
    )

    rejected_delta = ed / "deltas" / "dlt-2026-001-rej-aaaa.adoc"
    rejected_delta.write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-001-REJ-AAAA\ntitle: Rejected Delta\n"
        "status: rejected\nintent:\n  kind: enabler\n  motivation: Test rejected guard\n"
        "mutations:\n  - operation: modify\n    target: CNT-APP\n    details: Drop legacy dep\n"
        "    expect:\n      frontmatter:\n        depends_on: []\n---\n= Delta\n",
        encoding="utf-8",
    )

    ok_status, msg_status, _, old_st = set_delta_status(ed, "DLT-2026-001-REJ-AAAA", "applied")
    assert ok_status is False
    assert old_st == "rejected"
    assert "rejected" in msg_status.lower()

    ok_apply, msg_apply, _ = apply_delta(ed, "DLT-2026-001-REJ-AAAA")
    assert ok_apply is False
    assert "rejected" in msg_apply.lower()

    # Empty mutations: [] also rejected by set_delta_status(..., 'applied')
    empty_delta = ed / "deltas" / "dlt-2026-002-empty-bbbb.adoc"
    empty_delta.write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-002-EMPTY-BBBB\ntitle: Empty Delta\n"
        "status: proposed\nintent:\n  kind: enabler\n  motivation: Empty mutations\n"
        "mutations: []\n---\n= Delta\n",
        encoding="utf-8",
    )
    ok_empty_st, msg_empty_st, _, _ = set_delta_status(ed, "DLT-2026-002-EMPTY-BBBB", "applied")
    assert ok_empty_st is False
    assert "zero mutations" in msg_empty_st.lower()

    # Re-opening rejected -> proposed then transitioning to applied succeeds cleanly
    ok_reopen, _, _, _ = set_delta_status(ed, "DLT-2026-001-REJ-AAAA", "proposed")
    assert ok_reopen is True
    ok_promote, msg_promote, _, _ = set_delta_status(ed, "DLT-2026-001-REJ-AAAA", "applied")
    assert ok_promote is True, msg_promote


def test_track2_delta_target_and_postcondition_edge_cases() -> None:
    """Verify resolve_delta_target_path ('.', '', '../', 'eidos/', unprefixed '..') and dotted [] / empty-string prose postconditions."""
    from eidos.core.lifecycle.delta_verifier import _evaluate_declarative_postcondition, resolve_delta_target_path

    # 1. resolve_delta_target_path edge cases
    assert (
        resolve_delta_target_path("../architecture/components/foo.adoc", "deltas/dlt-1.adoc", eidos_rel_prefix=".")
        == "architecture/components/foo.adoc"
    )
    assert (
        resolve_delta_target_path("architecture/components/foo.adoc", "deltas/dlt-1.adoc", eidos_rel_prefix=".")
        == "architecture/components/foo.adoc"
    )
    assert (
        resolve_delta_target_path("../architecture/components/foo.adoc", "dlt-1.adoc", eidos_rel_prefix="")
        == "architecture/components/foo.adoc"
    )
    assert resolve_delta_target_path("../", "eidos/deltas/dlt-1.adoc", eidos_rel_prefix="eidos") is None
    assert resolve_delta_target_path("eidos/", "eidos/deltas/dlt-1.adoc", eidos_rel_prefix="eidos") is None
    assert (
        resolve_delta_target_path(
            "architecture/components/../../eidos/architecture/foo.adoc",
            "eidos/deltas/dlt-1.adoc",
            eidos_rel_prefix="eidos",
        )
        == "eidos/eidos/architecture/foo.adoc"
    )

    # 2. Dotted list-projection with [] and null on empty list vs non-dotted / nested empty lists
    empty_fm = {"type": "tech/component", "id": "CMP-A", "title": "A", "decisions": [], "description": "Real prose"}
    specs_empty = {"CMP-A": (Path("cmp-a.adoc"), "tech/component", empty_fm)}
    assert (
        _evaluate_declarative_postcondition({"expect": {"frontmatter": {"decisions.id": []}}}, "CMP-A", specs_empty, {})
        is True
    )
    assert (
        _evaluate_declarative_postcondition(
            {"expect": {"frontmatter": {"decisions.deprecated_field": None}}}, "CMP-A", specs_empty, {}
        )
        is True
    )
    assert (
        _evaluate_declarative_postcondition({"expect": {"frontmatter": {"decisions": None}}}, "CMP-A", specs_empty, {})
        is False
    )
    assert (
        _evaluate_declarative_postcondition(
            {"expect": {"frontmatter": {"decisions.id": ["DEC-1"]}}}, "CMP-A", specs_empty, {}
        )
        is False
    )

    # 3. Vacuous empty-string prose expectations fail against non-empty prose
    assert (
        _evaluate_declarative_postcondition({"expect": {"frontmatter": {"description": ""}}}, "CMP-A", specs_empty, {})
        is False
    )
    assert (
        _evaluate_declarative_postcondition(
            {"expect": {"frontmatter": {"description": [""]}}}, "CMP-A", specs_empty, {}
        )
        is False
    )
    nonempty_fm = {
        "type": "tech/component",
        "id": "CMP-A",
        "title": "A",
        "decisions": [{"id": "DEC-1", "decision": "Use X", "rationale": "Real rationale", "tags": []}],
    }
    specs_nonempty = {"CMP-A": (Path("cmp-a.adoc"), "tech/component", nonempty_fm)}
    assert (
        _evaluate_declarative_postcondition(
            {"expect": {"frontmatter": {"decisions.tags": None}}}, "CMP-A", specs_nonempty, {}
        )
        is False
    )
    assert (
        _evaluate_declarative_postcondition(
            {"expect": {"frontmatter": {"decisions.rationale": [""]}}}, "CMP-A", specs_nonempty, {}
        )
        is False
    )
    assert (
        _evaluate_declarative_postcondition(
            {"expect": {"frontmatter": {"decisions.rationale": ""}}}, "CMP-A", specs_nonempty, {}
        )
        is False
    )
