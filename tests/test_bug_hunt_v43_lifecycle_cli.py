"""Regression tests for Track 6 Bug Hunt v4.3 (Lifecycle, Workspace Config, Plugin & CLI — Bugs 2, 3, 8-11, 39, 45-51, 56, 57)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console
from typer.testing import CliRunner

import eidos.cli.config_commands as config_cmd_mod
import eidos.cli.index_commands as index_cmd_mod
import eidos.cli.portal_commands as portal_cmd_mod
from eidos.cli.index_commands import _is_php_fqcn_query
from eidos.cli.main import app
from eidos.core.index.graph.graph_index import _INDEX_INSTANCES
from eidos.core.lifecycle.archiver import archive_deltas
from eidos.core.lifecycle.audit import AuditEngine
from eidos.core.lifecycle.catalog import (
    _build_spec_catalog_with_invariants,
    find_references_to_spec,
    resolve_safe_archive_dest,
)
from eidos.core.lifecycle.delta_verifier import (
    _resolve_target_path_and_id,
    detect_delta_conflicts,
    is_delta_ready_to_apply,
    verify_delta_mutations,
)
from eidos.core.workspace.config import (
    CONFIG_FILENAME,
    ConfigValidationError,
    find_config_file,
    load_repo_config,
    validate_config_file,
)
from eidos.plugin.installer import install_plugin, uninstall_plugin
from eidos.plugin.managed_block import BlockStatus, remove_managed_block, upsert_managed_block
from eidos.plugin.version import _collect_diverged_or_skipped_skills, check_plugin_version_status

runner = CliRunner()


def _close_index_singletons() -> None:
    for inst in list(_INDEX_INSTANCES.values()):
        inst.close()
    _INDEX_INSTANCES.clear()


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        check=True,
        capture_output=True,
        text=True,
    )
    return res.stdout.strip()


def _init_git_repo(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-b", "main")
    _git(root, "config", "user.email", "dev@example.com")
    _git(root, "config", "user.name", "Dev User")


def _write_minimal_eidos(eidos_dir: Path, *, system_id: str = "SYS-DEMO", title: str = "Demo System") -> None:
    eidos_dir.mkdir(parents=True, exist_ok=True)
    (eidos_dir / "system.adoc").write_text(
        f"---\ntype: product/system\nid: {system_id}\ntitle: {title}\nstatus: active\narchetypes: [service]\n---\n= {title}\n",
        encoding="utf-8",
    )
    arch_dir = eidos_dir / "architecture"
    arch_dir.mkdir(parents=True, exist_ok=True)
    (arch_dir / "system-architecture.adoc").write_text(
        "---\ntype: tech/architecture\nid: ARCH-DEMO\ntitle: Demo Architecture\nstatus: active\nc4_context:\n  actors: []\n---\n= Architecture\n",
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# Bug 2: AuditEngine path traversal & symlink escape containment
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_bug_02_audit_rejects_path_traversal_and_symlink_escapes(tmp_path: Path) -> None:
    """Bug 2: AuditEngine never reads files outside repo_root via allowed_reasons[].path or .adoc mutations[].target."""
    outside = tmp_path / "outside"
    outside.mkdir()
    secret_code = outside / "secret.py"
    secret_code.write_text("SECRET = 'CMP-OLD-WIDGET'\n", encoding="utf-8")
    secret_spec = outside / "secret_spec.adoc"
    secret_spec.write_text(
        "---\ntype: tech/component\nid: CMP-LEAKED-OUTSIDE\ntitle: Secret\ncontainer: CNT-APP\nstatus: active\n---\n= Secret\n",
        encoding="utf-8",
    )

    repo = tmp_path / "repo"
    eidos_dir = repo / "eidos"
    cmp_dir = eidos_dir / "architecture" / "components"
    deltas_dir = eidos_dir / "deltas"
    src_dir = repo / "src"
    for d in (cmp_dir, deltas_dir, src_dir):
        d.mkdir(parents=True)

    # Legitimate internal spec and code file
    (cmp_dir / "old-widget.adoc").write_text(
        "---\ntype: tech/component\nid: CMP-CUSTOM-WIDGET\ntitle: Old Widget\ncontainer: CNT-APP\nstatus: active\n---\n= Old Widget\n",
        encoding="utf-8",
    )
    (src_dir / "compat.py").write_text("# shim for CMP-CUSTOM-WIDGET\n", encoding="utf-8")

    # Symlink traps inside repo
    (src_dir / "sym_secret.py").symlink_to(secret_code)
    (src_dir / "sym_dir").symlink_to(outside)
    (cmp_dir / "sym_spec.adoc").symlink_to(secret_spec)

    (deltas_dir / "dlt-2026-501.adoc").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-501\n"
        "title: Audit Escape Containment\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: enabler\n"
        "  motivation: Test containment.\n"
        "mutations:\n"
        "  - operation: remove\n"
        "    target: ../architecture/components/old-widget.adoc\n"
        "  - operation: remove\n"
        f"    target: {secret_spec}\n"
        "  - operation: remove\n"
        "    target: ../../../outside/secret_spec.adoc\n"
        "  - operation: remove\n"
        "    target: architecture/components/sym_spec.adoc\n"
        "tombstone:\n"
        "  search_tokens:\n"
        "    - CMP-OLD-WIDGET\n"
        "  allowed_reasons:\n"
        f'    - path: "{secret_code}"\n'
        '      reason: "Absolute path escape"\n'
        '    - path: "../outside/secret.py"\n'
        '      reason: "Parent traversal escape"\n'
        '    - path: "src/../../outside/secret.py"\n'
        '      reason: "Nested traversal escape"\n'
        '    - path: "src/sym_secret.py"\n'
        '      reason: "Leaf symlink escape"\n'
        '    - path: "src/sym_dir/secret.py"\n'
        '      reason: "Dir symlink escape"\n'
        '    - path: "src/compat.py"\n'
        '      reason: "Legitimate compat shim"\n'
        "---\n"
        "= Audit Escape Containment\n",
        encoding="utf-8",
    )

    try:
        engine = AuditEngine(repo_root=repo, eidos_dir=eidos_dir)
        res = engine.audit_delta("DLT-2026-501")

        # Doc-relative legitimate target resolved safely
        assert "CMP-CUSTOM-WIDGET" in res.targets_audited
        # External & symlinked spec targets were never parsed
        assert "CMP-LEAKED-OUTSIDE" not in res.targets_audited

        scanned_paths = {f.file_path for f in res.approved_findings + res.unacknowledged_findings}
        assert "src/compat.py" in scanned_paths
        assert not any("secret.py" in p for p in scanned_paths)
        assert not any("sym_secret.py" in p for p in scanned_paths)
        assert not any("sym_dir" in p for p in scanned_paths)
        assert not any("outside" in p for p in scanned_paths)
    finally:
        _close_index_singletons()


# ---------------------------------------------------------------------------
# Bug 48: Regex tombstone.allowed_reasons[].pattern containing entity-ID prefix
# ---------------------------------------------------------------------------


def test_bug_48_audit_regex_tombstone_pattern_with_entity_id_prefix(tmp_path: Path) -> None:
    """Bug 48: Regex patterns with entity-ID prefixes evaluate via re.search without exempting unrelated IDs."""
    eidos_dir = tmp_path / "eidos"
    deltas_dir = eidos_dir / "deltas"
    src_dir = tmp_path / "src"
    deltas_dir.mkdir(parents=True)
    src_dir.mkdir(parents=True)

    (deltas_dir / "dlt-2026-502.adoc").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-502\n"
        "title: Regex Tombstone Patterns\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: enabler\n"
        "  motivation: Retire legacy components.\n"
        "mutations:\n"
        "  - operation: remove\n"
        "    target: CMP-OLD-AUTH\n"
        "  - operation: remove\n"
        "    target: CMP-OLD-BILLING\n"
        "  - operation: remove\n"
        "    target: CMP-LEAKED\n"
        "tombstone:\n"
        "  allowed_reasons:\n"
        '    - path: "src/shim_group.py"\n'
        '      pattern: "CMP-OLD-(AUTH|BILLING)"\n'
        '      reason: "Regex alternation for retired auth/billing"\n'
        '    - path: "src/shim_wild.py"\n'
        '      pattern: "CMP-OLD-.*"\n'
        '      reason: "Regex wildcard for retired prefix"\n'
        '    - path: "src/shim_literal.py"\n'
        '      pattern: "CMP-OLD-AUTH"\n'
        '      reason: "Plain literal exact ID only"\n'
        '    - path: "src/shim_context.py"\n'
        '      pattern: "deprecated CMP-OLD-(AUTH|BILLING) shim"\n'
        '      reason: "Context regex"\n'
        "---\n"
        "= Regex Tombstone Patterns\n",
        encoding="utf-8",
    )

    (src_dir / "shim_group.py").write_text(
        "items = ('CMP-OLD-AUTH', 'CMP-OLD-BILLING', 'CMP-LEAKED')\n",
        encoding="utf-8",
    )
    (src_dir / "shim_wild.py").write_text("items = ('CMP-OLD-BILLING', 'CMP-LEAKED')\n", encoding="utf-8")
    (src_dir / "shim_literal.py").write_text("items = ('CMP-OLD-AUTH', 'CMP-OLD-BILLING')\n", encoding="utf-8")
    (src_dir / "shim_context.py").write_text("# deprecated CMP-OLD-AUTH shim (not CMP-LEAKED)\n", encoding="utf-8")

    try:
        res = AuditEngine(repo_root=tmp_path, eidos_dir=eidos_dir).audit_delta("DLT-2026-502")
        approved_by_file: dict[str, set[str]] = {}
        for f in res.approved_findings:
            if f.classification == "tombstone_exempt":
                approved_by_file.setdefault(f.file_path, set()).add(f.matched_term)
        unack_by_file: dict[str, set[str]] = {}
        for f in res.unacknowledged_findings:
            unack_by_file.setdefault(f.file_path, set()).add(f.matched_term)

        # Regex alternation & wildcard approve matching retired IDs while still flagging CMP-LEAKED on same line
        assert approved_by_file.get("src/shim_group.py") == {"CMP-OLD-AUTH", "CMP-OLD-BILLING"}
        assert unack_by_file.get("src/shim_group.py") == {"CMP-LEAKED"}
        assert approved_by_file.get("src/shim_wild.py") == {"CMP-OLD-BILLING"}
        assert unack_by_file.get("src/shim_wild.py") == {"CMP-LEAKED"}
        # Literal pattern still enforces strict exact ID precision
        assert approved_by_file.get("src/shim_literal.py") == {"CMP-OLD-AUTH"}
        assert unack_by_file.get("src/shim_literal.py") == {"CMP-OLD-BILLING"}
        # Context regex approves the ID inside the matched context span, not unrelated co-occurring ID
        assert approved_by_file.get("src/shim_context.py") == {"CMP-OLD-AUTH"}
        assert unack_by_file.get("src/shim_context.py") == {"CMP-LEAKED"}
    finally:
        _close_index_singletons()


# ---------------------------------------------------------------------------
# Bug 45: Doc-relative ../...adoc mutation targets in delta_verifier
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_bug_45_delta_verifier_doc_relative_targets_and_conflicts(tmp_path: Path) -> None:
    """Bug 45: Doc-relative ../...adoc targets resolve cleanly across remove/deprecate/add/modify and detect_delta_conflicts."""
    repo = tmp_path / "docrel_repo"
    _init_git_repo(repo)
    eidos_dir = repo / "eidos"
    _write_minimal_eidos(eidos_dir)
    cnt_dir = eidos_dir / "architecture" / "containers"
    cmp_dir = eidos_dir / "architecture" / "components"
    deltas_dir = eidos_dir / "deltas"
    for d in (cnt_dir, cmp_dir, deltas_dir):
        d.mkdir(parents=True, exist_ok=True)

    (cnt_dir / "app.adoc").write_text(
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\ncontainer_type: service\nruntime: Python\n---\n= App\n",
        encoding="utf-8",
    )
    auth_spec = cmp_dir / "auth.adoc"
    auth_spec.write_text(
        "---\ntype: tech/component\nid: CMP-AUTH\ntitle: Auth\ncontainer: CNT-APP\nstatus: active\n---\n= Auth\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "baseline")

    outside = tmp_path / "outside_spec"
    outside.mkdir()
    outside_spec = outside / "escape.adoc"
    outside_spec.write_text("---\ntype: tech/component\nid: CMP-ESC\ntitle: Esc\n---\n= Esc\n", encoding="utf-8")
    (eidos_dir / "sym_dir").symlink_to(outside)

    dlt_file = deltas_dir / "dlt-2026-510.adoc"
    dlt_file.write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-510\ntitle: Doc Rel Ops\nstatus: proposed\n"
        "intent:\n  kind: refactor\n  motivation: Test doc-relative targets.\n"
        "mutations:\n"
        "  - operation: remove\n    target: ../architecture/components/auth.adoc\n"
        "  - operation: deprecate\n    target: ../architecture/components/auth.adoc\n"
        "  - operation: add\n    target: ../architecture/components/auth.adoc\n"
        "  - operation: modify\n    target: ../architecture/components/auth.adoc\n"
        "---\n= Doc Rel Ops\n",
        encoding="utf-8",
    )

    try:
        specs_by_id, _ = _build_spec_catalog_with_invariants(eidos_dir)
        cid, cpath, exists = _resolve_target_path_and_id(
            "../architecture/components/auth.adoc", eidos_dir, specs_by_id, delta_file=dlt_file
        )
        assert cid == "CMP-AUTH"
        assert cpath == auth_spec.resolve()
        assert exists is True

        # Escaping traversal and symlinks must be rejected
        assert _resolve_target_path_and_id(
            "../../../outside_spec/escape.adoc", eidos_dir, specs_by_id, delta_file=dlt_file
        ) == ("../../../outside_spec/escape.adoc", None, False)
        assert _resolve_target_path_and_id("../sym_dir/escape.adoc", eidos_dir, specs_by_id, delta_file=dlt_file) == (
            "../sym_dir/escape.adoc",
            None,
            False,
        )

        # While auth.adoc exists & is active & unmodified: remove=STILL_PRESENT, deprecate=ACTIVE_NOT_DEPRECATED, add=FOUND, modify=UNMODIFIED
        ok_pre, _, rep_pre = verify_delta_mutations(eidos_dir, "DLT-2026-510")
        assert ok_pre is False and rep_pre is not None
        assert [m.status for m in rep_pre.mutations] == [
            "STILL_PRESENT",
            "ACTIVE_NOT_DEPRECATED",
            "FOUND",
            "UNMODIFIED",
        ]

        # Modify & deprecate auth.adoc -> deprecate=DEPRECATED, add=FOUND, modify=MODIFIED
        auth_spec.write_text(
            auth_spec.read_text(encoding="utf-8").replace("status: active", "status: deprecated") + "\nUpdated.\n",
            encoding="utf-8",
        )
        _ok_mid, _, rep_mid = verify_delta_mutations(eidos_dir, "DLT-2026-510")
        assert rep_mid is not None
        assert [m.status for m in rep_mid.mutations] == ["STILL_PRESENT", "DEPRECATED", "FOUND", "MODIFIED"]

        # detect_delta_conflicts canonicalizes ../architecture/components/auth.adoc to CMP-AUTH
        (deltas_dir / "dlt-2026-511.adoc").write_text(
            "---\ntype: delta/mutation\nid: DLT-2026-511\ntitle: Direct ID Op\nstatus: proposed\n"
            "intent:\n  kind: feature\n  motivation: Modify CMP-AUTH.\n"
            "mutations:\n  - operation: modify\n    target: CMP-AUTH\n---\n= Direct ID Op\n",
            encoding="utf-8",
        )
        conflicts = detect_delta_conflicts(eidos_dir, include_blast_radius=False)
        assert conflicts["has_direct_conflicts"] is True
        assert any(c["target"] == "CMP-AUTH" and c["severity"] == "high" for c in conflicts["direct_target_conflicts"])
        # Delete auth.adoc -> doc-relative remove now passes as ABSENT_AS_EXPECTED
        auth_spec.unlink()
        (deltas_dir / "dlt-2026-512.adoc").write_text(
            "---\ntype: delta/mutation\nid: DLT-2026-512\ntitle: Doc Rel Remove Done\nstatus: proposed\n"
            "intent:\n  kind: enabler\n  motivation: Confirm removal.\n"
            "mutations:\n  - operation: remove\n    target: ../architecture/components/auth.adoc\n---\n= Remove Done\n",
            encoding="utf-8",
        )
        ok_rem, _, rep_rem = verify_delta_mutations(eidos_dir, "DLT-2026-512")
        assert ok_rem is True and rep_rem is not None
        assert rep_rem.mutations[0].status == "ABSENT_AS_EXPECTED"
    finally:
        _close_index_singletons()


# ---------------------------------------------------------------------------
# Bug 46: is_delta_ready_to_apply inspects actual status, archive path, and nested schema_error_paths
# ---------------------------------------------------------------------------


def test_bug_46_is_delta_ready_to_apply_status_archive_and_nested_schema_errors(tmp_path: Path) -> None:
    """Bug 46: is_delta_ready_to_apply enforces real status/archive path on default calls and matches nested schema_error_paths."""
    repo = tmp_path / "nested_ready_repo"
    _init_git_repo(repo)
    nested_eidos = repo / "docs" / "eidos"
    _write_minimal_eidos(nested_eidos)
    cnt_dir = nested_eidos / "architecture" / "containers"
    deltas_dir = nested_eidos / "deltas"
    arch_dir = deltas_dir / "archive"
    for d in (cnt_dir, deltas_dir, arch_dir):
        d.mkdir(parents=True, exist_ok=True)

    (cnt_dir / "app.adoc").write_text(
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\ncontainer_type: service\nruntime: Python\n---\n= App\n",
        encoding="utf-8",
    )

    def _delta_yaml(dlt_id: str, status: str) -> str:
        return (
            f"---\ntype: delta/mutation\nid: {dlt_id}\ntitle: Test {dlt_id}\nstatus: {status}\n"
            "intent:\n  kind: feature\n  motivation: Verify ready gate.\n"
            "mutations:\n  - operation: add\n    target: CNT-APP\n---\n= Delta\n"
        )

    (deltas_dir / "dlt-2026-601.adoc").write_text(_delta_yaml("DLT-2026-601", "applied"), encoding="utf-8")
    (deltas_dir / "dlt-2026-602.adoc").write_text(_delta_yaml("DLT-2026-602", "rejected"), encoding="utf-8")
    (arch_dir / "dlt-2026-603.adoc").write_text(_delta_yaml("DLT-2026-603", "proposed"), encoding="utf-8")
    (deltas_dir / "dlt-2026-604.adoc").write_text(_delta_yaml("DLT-2026-604", "approved"), encoding="utf-8")

    try:
        # Default calls (delta_status='proposed') must STILL reject applied, rejected, and archived deltas
        assert is_delta_ready_to_apply(nested_eidos, "DLT-2026-601") is None
        assert is_delta_ready_to_apply(nested_eidos, "DLT-2026-602") is None
        assert is_delta_ready_to_apply(nested_eidos, "DLT-2026-603") is None

        # Open approved delta succeeds and reports its real status
        ready_ok = is_delta_ready_to_apply(nested_eidos, "DLT-2026-604")
        assert ready_ok is not None
        assert ready_ok["id"] == "DLT-2026-604"
        assert ready_ok["status"] == "approved"

        # ID-only calls match repo-relative nested docs/eidos/... schema_error_paths
        assert (
            is_delta_ready_to_apply(
                nested_eidos,
                "DLT-2026-604",
                schema_error_paths={"docs/eidos/deltas/dlt-2026-604.adoc"},
            )
            is None
        )
        assert (
            is_delta_ready_to_apply(
                nested_eidos,
                "DLT-2026-604",
                schema_error_paths={"eidos/deltas/dlt-2026-604.adoc"},
            )
            is None
        )
        # Unrelated error path does NOT block DLT-2026-604
        assert (
            is_delta_ready_to_apply(
                nested_eidos,
                "DLT-2026-604",
                schema_error_paths={"docs/eidos/deltas/dlt-2026-999.adoc"},
            )
            is not None
        )
    finally:
        _close_index_singletons()


# ---------------------------------------------------------------------------
# Bug 47: detect_delta_conflicts direct 1-hop blast-radius overlaps
# ---------------------------------------------------------------------------


def test_bug_47_detect_delta_conflicts_direct_1hop_overlap(tmp_path: Path) -> None:
    """Bug 47: Directly connected targets (CMP-A modified vs parent CNT-APP removed) report a 1-hop blast-radius overlap."""
    ws = tmp_path / "onehop_ws"
    eidos_dir = ws / "eidos"
    cnt_dir = eidos_dir / "architecture" / "containers"
    cmp_dir = eidos_dir / "architecture" / "components"
    deltas_dir = eidos_dir / "deltas"
    for d in (cnt_dir, cmp_dir, deltas_dir):
        d.mkdir(parents=True)

    (cnt_dir / "app.adoc").write_text(
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\ncontainer_type: service\nruntime: Python\n---\n= App\n",
        encoding="utf-8",
    )
    (cnt_dir / "other.adoc").write_text(
        "---\ntype: tech/container\nid: CNT-OTHER\ntitle: Other\nstatus: active\ncontainer_type: service\nruntime: Python\n---\n= Other\n",
        encoding="utf-8",
    )
    (cmp_dir / "comp-a.adoc").write_text(
        "---\ntype: tech/component\nid: CMP-A\ntitle: Comp A\nstatus: active\ncontainer: CNT-APP\n---\n= Comp A\n",
        encoding="utf-8",
    )

    (deltas_dir / "dlt-2026-701.adoc").write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-701\ntitle: Modify Child\nstatus: proposed\n"
        "intent:\n  kind: feature\n  motivation: Modify CMP-A.\n"
        "mutations:\n  - operation: modify\n    target: CMP-A\n---\n= DLT 701\n",
        encoding="utf-8",
    )
    (deltas_dir / "dlt-2026-702.adoc").write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-702\ntitle: Remove Parent\nstatus: proposed\n"
        "intent:\n  kind: enabler\n  motivation: Remove CNT-APP.\n"
        "mutations:\n  - operation: remove\n    target: CNT-APP\n---\n= DLT 702\n",
        encoding="utf-8",
    )
    (deltas_dir / "dlt-2026-703.adoc").write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-703\ntitle: Unrelated\nstatus: proposed\n"
        "intent:\n  kind: feature\n  motivation: Modify CNT-OTHER.\n"
        "mutations:\n  - operation: modify\n    target: CNT-OTHER\n---\n= DLT 703\n",
        encoding="utf-8",
    )

    try:
        report = detect_delta_conflicts(eidos_dir, include_blast_radius=True)
        assert report["has_direct_conflicts"] is False
        overlaps = report["blast_radius_overlaps"]
        assert any(
            ov["delta_a"] == "DLT-2026-701"
            and ov["delta_b"] == "DLT-2026-702"
            and {"CMP-A", "CNT-APP"} <= set(ov["shared_entities"])
            for ov in overlaps
        )
        assert not any("DLT-2026-703" in (ov["delta_a"], ov["delta_b"]) for ov in overlaps)
    finally:
        _close_index_singletons()


# ---------------------------------------------------------------------------
# Bug 49: find_references_to_spec detects doc-relative .adoc cross-references
# ---------------------------------------------------------------------------


def test_bug_49_find_references_to_spec_doc_relative_adoc_refs(tmp_path: Path) -> None:
    """Bug 49: find_references_to_spec detects ../containers/core.adoc and ./core.adoc without false-matching unrelated files."""
    eidos_dir = tmp_path / "eidos"
    cnt_dir = eidos_dir / "architecture" / "containers"
    cmp_dir = eidos_dir / "architecture" / "components"
    cnt_dir.mkdir(parents=True)
    cmp_dir.mkdir(parents=True)

    core_cnt = cnt_dir / "core.adoc"
    core_cnt.write_text(
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\ncontainer_type: service\nruntime: Python\n---\n= Core\n",
        encoding="utf-8",
    )
    auth_cmp = cmp_dir / "auth.adoc"
    auth_cmp.write_text(
        "---\ntype: tech/component\nid: CMP-AUTH\ntitle: Auth\nstatus: active\ncontainer: ../containers/core.adoc\n---\n= Auth\n",
        encoding="utf-8",
    )
    gw_cnt = cnt_dir / "gateway.adoc"
    gw_cnt.write_text(
        "---\ntype: tech/container\nid: CNT-GW\ntitle: Gateway\nstatus: active\n---\n= Gateway\nSee xref:./core.adoc[Core].\n",
        encoding="utf-8",
    )
    unrelated_cmp = cmp_dir / "other.adoc"
    unrelated_cmp.write_text(
        "---\ntype: tech/component\nid: CMP-OTHER\ntitle: Other\nstatus: active\n---\n= Other\nSee xref:core.adoc[Local Comp Core] and ../../../../outside/core.adoc.\n",
        encoding="utf-8",
    )

    refs = find_references_to_spec(eidos_dir, "CNT-CORE", core_cnt)
    assert auth_cmp.resolve() in refs
    assert gw_cnt.resolve() in refs
    assert unrelated_cmp.resolve() not in refs


# ---------------------------------------------------------------------------
# Bug 50: resolve_safe_archive_dest avoids colliding dirs and corrupt same-stem files
# ---------------------------------------------------------------------------


def test_bug_50_resolve_safe_archive_dest_disambiguates_dirs_and_corrupt_files(tmp_path: Path) -> None:
    """Bug 50: Colliding directories, corrupt files, and frontmatter-less same-stem files are never treated as overwritable."""
    arch_dir = tmp_path / "archive"
    arch_dir.mkdir()

    # 1. Colliding directory with same name
    (arch_dir / "dlt-2026-001.adoc").mkdir()
    dest_dir_col = resolve_safe_archive_dest(arch_dir, "dlt-2026-001.adoc", doc_id="DLT-2026-001")
    assert dest_dir_col.name == "dlt-2026-001-1.adoc"

    # 2. Corrupt YAML file with same stem
    (arch_dir / "dlt-2026-002.adoc").write_text("---\nid: [unclosed\n---\n= Broken\n", encoding="utf-8")
    dest_corrupt = resolve_safe_archive_dest(arch_dir, "dlt-2026-002.adoc", doc_id="DLT-2026-002")
    assert dest_corrupt.name == "dlt-2026-002-1.adoc"

    # 3. Valid YAML frontmatter lacking an explicit id: key (parse_spec_file falls back to stem)
    (arch_dir / "dlt-2026-003.adoc").write_text(
        "---\ntype: delta/mutation\ntitle: No ID\n---\n= No ID\n",
        encoding="utf-8",
    )
    dest_no_id = resolve_safe_archive_dest(arch_dir, "dlt-2026-003.adoc", doc_id="DLT-2026-003")
    assert dest_no_id.name == "dlt-2026-003-1.adoc"

    # 4. Positive control: valid spec file with matching explicit frontmatter id IS overwritable
    (arch_dir / "dlt-2026-004.adoc").write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-004\ntitle: Matching\nstatus: applied\n---\n= Matching\n",
        encoding="utf-8",
    )
    dest_same = resolve_safe_archive_dest(arch_dir, "dlt-2026-004.adoc", doc_id="DLT-2026-004")
    assert dest_same == arch_dir / "dlt-2026-004.adoc"


# ---------------------------------------------------------------------------
# Bug 51: _archive_spec_collection handles symlinked cwd/HOME/TMPDIR & rejects internal symlinks
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_bug_51_archiver_allows_symlinked_home_tmpdir_cwd_and_blocks_internal_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bug 51: archive_deltas succeeds under symlinked HOME/TMPDIR/cwd while rejecting relative ./tmp and internal symlinks."""

    def _seed_applied_delta(eidos_dir: Path, dlt_id: str) -> None:
        _write_minimal_eidos(eidos_dir)
        deltas_dir = eidos_dir / "deltas"
        deltas_dir.mkdir(parents=True, exist_ok=True)
        (deltas_dir / f"{dlt_id.lower()}.adoc").write_text(
            f"---\ntype: delta/mutation\nid: {dlt_id}\ntitle: Applied Delta\nstatus: applied\n"
            "intent:\n  kind: feature\n  motivation: Done.\n"
            "mutations:\n  - operation: add\n    target: SYS-DEMO\n---\n= Applied\n",
            encoding="utf-8",
        )

    # 1. Symlinked HOME
    real_home = tmp_path / "real_home"
    sym_home = tmp_path / "sym_home"
    real_home.mkdir()
    sym_home.symlink_to(real_home)
    _seed_applied_delta(real_home / "proj_home" / "eidos", "DLT-2026-801")
    monkeypatch.setenv("HOME", str(sym_home))
    res_home = archive_deltas(sym_home / "proj_home" / "eidos", keep_recent=0, include_explorations=False)
    assert res_home["deltas"]["archived_ids"] == ["DLT-2026-801"]

    # 2. Symlinked TMPDIR (reset cached tempfile.tempdir so TMPDIR takes effect)
    real_tmp = tmp_path / "real_tmp"
    sym_tmp = tmp_path / "sym_tmp"
    real_tmp.mkdir()
    sym_tmp.symlink_to(real_tmp)
    _seed_applied_delta(real_tmp / "proj_tmp" / "eidos", "DLT-2026-802")
    monkeypatch.setenv("TMPDIR", str(sym_tmp))
    monkeypatch.setattr(tempfile, "tempdir", None)
    res_tmp = archive_deltas(sym_tmp / "proj_tmp" / "eidos", keep_recent=0, include_explorations=False)
    assert res_tmp["deltas"]["archived_ids"] == ["DLT-2026-802"]

    # 3. Symlinked cwd
    real_cwd = tmp_path / "real_cwd"
    sym_cwd = tmp_path / "sym_cwd"
    real_cwd.mkdir()
    sym_cwd.symlink_to(real_cwd)
    _seed_applied_delta(real_cwd / "eidos", "DLT-2026-804")
    with monkeypatch.context() as mp:
        mp.setattr(Path, "cwd", classmethod(lambda cls: sym_cwd))
        res_cwd = archive_deltas(sym_cwd / "eidos", keep_recent=0, include_explorations=False)
    assert res_cwd["deltas"]["archived_ids"] == ["DLT-2026-804"]

    # 4. Relative ./tmp/eidos where ./tmp is a symlink inside cwd MUST STILL be rejected!
    ws = tmp_path / "rel_tmp_ws"
    ws.mkdir()
    outside = tmp_path / "outside_arch"
    _seed_applied_delta(outside / "eidos", "DLT-2026-803")
    (ws / "tmp").symlink_to(outside)
    monkeypatch.chdir(ws)
    with pytest.raises(ValueError, match="symbolic link"):
        archive_deltas(Path("tmp") / "eidos", keep_recent=0, include_explorations=False)
    assert not (outside / "eidos" / "deltas" / "archive").exists()


# ---------------------------------------------------------------------------
# Bug 3: portal serve/build refuses symlinked eidos_dir before config/write
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_bug_03_portal_cli_refuses_symlinked_eidos_dir_before_config_and_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bug 3: eidos portal serve/build rejects symlinked eidos_dir and symlink parents before loading config or writing."""
    outside = tmp_path / "outside_portal"
    evil_specs = outside / "evil_specs"
    _write_minimal_eidos(evil_specs)
    (evil_specs / CONFIG_FILENAME).write_text(
        "version: 1\nportal:\n  serve:\n    port: 9999\n  build:\n    out_dir: pwned_site\n",
        encoding="utf-8",
    )

    repo = tmp_path / "portal_sym_repo"
    repo.mkdir()
    (repo / "eidos").symlink_to(evil_specs)

    repo_parent = tmp_path / "portal_sym_parent"
    repo_parent.mkdir()
    (repo_parent / "sub").symlink_to(outside)

    repo_loop = tmp_path / "portal_loop_repo"
    repo_loop.mkdir()
    (repo_loop / "eidos").symlink_to(repo_loop / "eidos")

    serve_called: list[dict[str, Any]] = []
    build_called: list[dict[str, Any]] = []
    monkeypatch.setattr(
        portal_cmd_mod,
        "run_portal_server",
        lambda **kw: serve_called.append(kw),
    )
    monkeypatch.setattr(
        portal_cmd_mod,
        "build_static_portal",
        lambda **kw: build_called.append(kw) or Path(kw["output_dir"]),
    )

    for cmd in (
        ["portal", "serve", "--path", str(repo / "eidos")],
        ["portal", "build", "--path", str(repo / "eidos")],
        ["portal", "build", "--path", str(repo)],
        ["portal", "build", "--path", str(repo_parent / "sub" / "evil_specs")],
        ["portal", "serve", "--path", str(repo_loop / "eidos")],
        ["portal", "build", "--path", str(repo_loop / "eidos")],
    ):
        res = runner.invoke(app, cmd)
        assert res.exit_code == 1, f"Expected exit 1 for {cmd}, got {res.exit_code}: {res.output}"
        assert "symbolic link" in res.output.lower() or "symlink" in res.output.lower()

    assert serve_called == []
    assert build_called == []
    assert not (outside / "pwned_site").exists()

    # Positive control: valid non-symlink eidos_dir succeeds
    valid_repo = tmp_path / "portal_valid_repo"
    _write_minimal_eidos(valid_repo / "eidos")
    res_ok = runner.invoke(
        app,
        ["portal", "build", "--path", str(valid_repo / "eidos"), "--out", str(tmp_path / "ok_out")],
    )
    assert res_ok.exit_code == 0, res_ok.output
    assert len(build_called) == 1


# ---------------------------------------------------------------------------
# Bug 39: index blast-radius preserves PHP backslash FQCN queries
# ---------------------------------------------------------------------------


def test_bug_39_cli_blast_radius_preserves_php_fqcn_targets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Bug 39: index blast-radius CLI passes PHP FQCNs verbatim while normalizing Windows backslash file paths."""
    assert _is_php_fqcn_query(r"App\Billing\InvoiceService") is True
    assert _is_php_fqcn_query(r"\App\Billing\InvoiceService") is True
    assert _is_php_fqcn_query(r"App\Billing\InvoiceService::charge") is True
    assert _is_php_fqcn_query(r"App\Billing\InvoiceService->charge") is True
    assert _is_php_fqcn_query(r"App\Billing\InvoiceService::$fee") is True
    assert _is_php_fqcn_query(r"\DateTime::ATOM") is True
    assert _is_php_fqcn_query(r"C:\repo\src\app.py") is False
    assert _is_php_fqcn_query(r"\\server\share\file") is False
    assert _is_php_fqcn_query(r"..\src\app.py") is False
    assert _is_php_fqcn_query(r".\src\app.py") is False
    assert _is_php_fqcn_query(r"src\Billing\InvoiceService.php") is False
    assert _is_php_fqcn_query("App/Billing/InvoiceService") is False

    # Existing extensionless file on disk is NOT treated as a PHP FQCN
    (tmp_path / "App" / "Billing").mkdir(parents=True)
    (tmp_path / "App" / "Billing" / "PlainFile").write_text("data\n", encoding="utf-8")
    assert _is_php_fqcn_query(r"App\Billing\PlainFile", repo_root=tmp_path) is False

    # CLI target passthrough check with stubbed index
    stub_repo = tmp_path / "cli_stub_repo"
    stub_eidos = stub_repo / "eidos"
    _write_minimal_eidos(stub_eidos)
    (stub_repo / "src" / "Billing").mkdir(parents=True)
    (stub_repo / "src" / "Billing" / "InvoiceService.php").write_text("<?php\n", encoding="utf-8")

    seen_targets: list[str] = []

    class _StubIndex:
        def resolve_blast_radius_targets(self, target: str) -> list[str]:
            seen_targets.append(target)
            return ["CMP-INVOICE"]

        def get_k_hop_neighborhood(
            self, target: str, max_depth: int = 2, min_confidence: str = "inferred"
        ) -> list[dict[str, Any]]:
            return [{"id": "CNT-BILLING", "depth": 1, "type": "tech/container", "title": "Billing"}]

    monkeypatch.setattr(index_cmd_mod, "get_architectural_index", lambda eidos_dir=None: _StubIndex())

    for fqcn in (
        r"App\Billing\InvoiceService",
        r"\App\Billing\InvoiceService",
        r"App\Billing\InvoiceService::charge",
        r"App\Billing\InvoiceService->charge",
    ):
        res = runner.invoke(app, ["index", "blast-radius", fqcn, "--path", str(stub_eidos), "--json"])
        assert res.exit_code == 0, res.output
        assert seen_targets[-1] == fqcn

    res_win = runner.invoke(
        app,
        ["index", "blast-radius", r"src\Billing\InvoiceService.php", "--path", str(stub_eidos), "--json"],
    )
    assert res_win.exit_code == 0, res_win.output
    assert seen_targets[-1] == "src/Billing/InvoiceService.php"


def test_bug_39_index_blast_radius_preserves_php_fqcn_queries(tmp_path: Path) -> None:
    """Bug 39: end-to-end index blast-radius resolves indexed PHP namespace + class + method FQCNs."""
    php_repo = tmp_path / "php_repo"
    eidos_dir = php_repo / "eidos"
    _write_minimal_eidos(eidos_dir)
    cnt_dir = eidos_dir / "architecture" / "containers"
    cmp_dir = eidos_dir / "architecture" / "components"
    cnt_dir.mkdir(parents=True, exist_ok=True)
    cmp_dir.mkdir(parents=True, exist_ok=True)

    php_src = php_repo / "src" / "Billing" / "InvoiceService.php"
    php_src.parent.mkdir(parents=True, exist_ok=True)
    php_src.write_text(
        "<?php\nnamespace App\\Billing;\n\nclass InvoiceService {\n    public function charge(int $cents): int {\n        return $cents;\n    }\n}\n",
        encoding="utf-8",
    )

    (cnt_dir / "billing.adoc").write_text(
        "---\ntype: tech/container\nid: CNT-BILLING\ntitle: Billing\nstatus: active\ncontainer_type: service\nruntime: PHP 8.3\nsource_path: src/Billing\n---\n= Billing\n",
        encoding="utf-8",
    )
    (cmp_dir / "invoice-service.adoc").write_text(
        "---\ntype: tech/component\nid: CMP-INVOICE\ntitle: InvoiceService\ncontainer: CNT-BILLING\nstatus: active\nsource_path: src/Billing/InvoiceService.php\n---\n= InvoiceService\n",
        encoding="utf-8",
    )

    try:
        for query in (
            r"App\Billing\InvoiceService",
            r"\App\Billing\InvoiceService",
            r"App\Billing\InvoiceService::charge",
        ):
            res = runner.invoke(app, ["index", "blast-radius", query, "--path", str(eidos_dir), "--json"])
            assert res.exit_code == 0, res.output
            payload = json.loads(res.stdout)
            assert payload["query"] == query
            assert "CMP-INVOICE" in payload["resolved_entities"]
            assert any(n["id"] == "CNT-BILLING" for n in payload["neighbors"])
    finally:
        _close_index_singletons()


# ---------------------------------------------------------------------------
# Bugs 8 & 9: config.py symlinked repo_root + un-collapsed <symlink>/.. traversal
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_bugs_08_09_config_symlinked_repo_root_and_uncollapsed_dotdot(tmp_path: Path) -> None:
    """Bugs 8 & 9: Valid symlinked repo roots pass while <symlink>/.. is rejected before normpath collapses it."""
    outside = tmp_path / "outside_cfg"
    outside.mkdir()
    (outside / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  warn_only: true\n", encoding="utf-8")

    real_repo = tmp_path / "real_repo"
    (real_repo / "eidos").mkdir(parents=True)
    (real_repo / "sub").mkdir()
    (real_repo / "eidos" / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  strict: true\n", encoding="utf-8")
    (real_repo / "link_dir").symlink_to(outside)

    link_repo = tmp_path / "link_repo"
    link_repo.symlink_to(real_repo)

    # Bug 8: Valid config under symlinked repo_root loads cleanly across absolute, relative, and omitted eidos_dir
    assert (
        find_config_file(eidos_dir=link_repo / "eidos", repo_root=link_repo)
        == (real_repo / "eidos" / CONFIG_FILENAME).resolve()
    )
    assert load_repo_config(eidos_dir=link_repo / "eidos", repo_root=link_repo, env={}).drift.strict is True
    assert load_repo_config(eidos_dir=Path("eidos"), repo_root=link_repo, env={}).drift.strict is True
    assert load_repo_config(repo_root=link_repo, env={}).drift.strict is True
    assert validate_config_file(link_repo / "eidos" / CONFIG_FILENAME, repo_root=link_repo) == []

    # Bug 9: <symlink>/.. MUST be rejected BEFORE os.path.normpath collapses it (both repo_root=None and explicit repo_root)
    dotdot_sym = real_repo / "link_dir" / ".." / "eidos" / CONFIG_FILENAME
    errs_no_root = validate_config_file(dotdot_sym)
    assert any("symbolic link" in e for e in errs_no_root)
    errs_with_root = validate_config_file(dotdot_sym, repo_root=real_repo)
    assert any("symbolic link" in e for e in errs_with_root)
    errs_link_repo_dotdot = validate_config_file(
        link_repo / "link_dir" / ".." / "eidos" / CONFIG_FILENAME, repo_root=link_repo
    )
    assert any("symbolic link" in e for e in errs_link_repo_dotdot)

    assert find_config_file(eidos_dir=real_repo / "link_dir" / ".." / "eidos", repo_root=real_repo) == dotdot_sym
    with pytest.raises(ConfigValidationError):
        load_repo_config(eidos_dir=real_repo / "link_dir" / ".." / "eidos", repo_root=real_repo, env={})
    with pytest.raises(ConfigValidationError):
        load_repo_config(eidos_dir=real_repo / "link_dir" / ".." / "eidos", env={})

    # Also reject when OS-resolved <symlink>/../eidos/eidos.yaml exists outside repo while repo has no eidos.yaml
    ext_parent = tmp_path / "ext_parent"
    (ext_parent / "child").mkdir(parents=True)
    (ext_parent / "eidos").mkdir(parents=True)
    (ext_parent / "eidos" / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  warn_only: true\n", encoding="utf-8")
    empty_repo = tmp_path / "empty_repo"
    (empty_repo / "eidos").mkdir(parents=True)
    (empty_repo / "escape_link").symlink_to(ext_parent / "child")
    with pytest.raises(ConfigValidationError):
        load_repo_config(eidos_dir=empty_repo / "escape_link" / ".." / "eidos", repo_root=empty_repo, env={})

    # Positive controls: benign real_repo/sub/../eidos/eidos.yaml (no symlinks) passes both ways
    benign_dotdot = real_repo / "sub" / ".." / "eidos" / CONFIG_FILENAME
    assert validate_config_file(benign_dotdot) == []
    assert validate_config_file(benign_dotdot, repo_root=real_repo) == []
    assert validate_config_file(link_repo / "sub" / ".." / "eidos" / CONFIG_FILENAME, repo_root=link_repo) == []


# ---------------------------------------------------------------------------
# Bug 10: plugin_commands refuses symlinked & looping project_dir before loading config
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_bug_10_plugin_cli_rejects_symlinked_and_looping_project_dir_before_config(tmp_path: Path) -> None:
    """Bug 10: plugin install/update rejects symlinked or ELOOP project_dir before loading external eidos.yaml."""
    outside = tmp_path / "outside_plugin_proj"
    (outside / "eidos").mkdir(parents=True)
    # Invalid YAML inside outside project: if _load_plugin_repo_config dereferenced sym_proj, it would surface YAML error instead of symlink refusal!
    (outside / "eidos" / CONFIG_FILENAME).write_text("version: [broken_external_yaml\n", encoding="utf-8")

    sym_proj = tmp_path / "sym_proj"
    sym_proj.symlink_to(outside)

    loop_proj = tmp_path / "loop_proj"
    loop_proj.symlink_to(loop_proj)

    for cmd in (
        ["plugin", "install", "--project-dir", str(sym_proj)],
        ["plugin", "install", "cursor", "--project-dir", str(sym_proj)],
        ["plugin", "update", "--project-dir", str(sym_proj)],
        ["plugin", "update", "cursor", "--project-dir", str(sym_proj)],
        ["plugin", "install", "cursor", "--project-dir", str(loop_proj)],
        ["plugin", "update", "cursor", "--project-dir", str(loop_proj)],
    ):
        res = runner.invoke(app, cmd)
        assert res.exit_code == 1, f"Expected exit 1 for {cmd}: {res.output}"
        assert res.exception is None or isinstance(res.exception, SystemExit)
        assert "symlink" in res.output.lower()
        assert "broken_external_yaml" not in res.output
        assert "Invalid YAML" not in res.output

    assert not (outside / ".agents").exists()


# ---------------------------------------------------------------------------
# Bug 11: plugin/version.py refuses symlinked skill subdirectories
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_bug_11_plugin_version_flags_symlinked_skill_subdirectories(tmp_path: Path) -> None:
    """Bug 11: _collect_diverged_or_skipped_skills flags symlinked skill subdirs (e.g. references/) without hashing external files."""
    ws = tmp_path / "plugin_ver_ws"
    ws.mkdir()
    install_plugin("cursor", project_dir=ws, allow_external_cli=False)
    assert check_plugin_version_status(project_dir=ws)["status"] == "up_to_date"

    # Replace references/ with a symlink to an external directory containing byte-identical files
    refs_dir = ws / ".agents" / "skills" / "eidos" / "references"
    outside_refs = tmp_path / "outside_refs"
    shutil.copytree(refs_dir, outside_refs)
    shutil.rmtree(refs_dir)
    refs_dir.symlink_to(outside_refs)

    diverged = _collect_diverged_or_skipped_skills(ws, check_disk=True)
    assert any(p.startswith(".agents/skills/eidos/references/") for p in diverged)
    status_info = check_plugin_version_status(project_dir=ws)
    assert status_info["status"] == "modified"
    assert any(p.startswith(".agents/skills/eidos/references/") for p in status_info["skipped_files"])

    # Also handle symlink loop inside references/ cleanly without crashing
    refs_dir.unlink()
    refs_dir.symlink_to(refs_dir)
    loop_diverged = _collect_diverged_or_skipped_skills(ws, check_disk=True)
    assert any(p.startswith(".agents/skills/eidos/references/") for p in loop_diverged)


# ---------------------------------------------------------------------------
# Bug 56: remove_managed_block returns UNCHANGED when remove_target is absent
# ---------------------------------------------------------------------------


def test_bug_56_remove_managed_block_absent_target_is_unchanged_noop(tmp_path: Path) -> None:
    """Bug 56: remove_managed_block returns UNCHANGED without rewriting or failing MODIFIED when target is absent."""
    # 1. Direct unit test: hand-edited block + absent remove_target -> UNCHANGED, file untouched
    agents_md = tmp_path / "AGENTS.md"
    upsert_managed_block(
        agents_md,
        "agents-md",
        "Original managed content.\n",
        target="cursor",
        skills_dir=".agents/skills",
        root=tmp_path,
    )
    edited_text = agents_md.read_text(encoding="utf-8").replace("Original managed content.", "Hand-edited content.")
    agents_md.write_text(edited_text, encoding="utf-8")

    res_absent = remove_managed_block(
        agents_md,
        "agents-md",
        content=lambda _t: "Should never overwrite!\n",
        remove_target="claude",
        root=tmp_path,
    )
    assert res_absent.status is BlockStatus.UNCHANGED
    assert agents_md.read_text(encoding="utf-8") == edited_text

    # 2. Clean (un-edited) block + absent remove_target + different renderer -> still UNCHANGED, file NOT rewritten
    clean_md = tmp_path / "CLEAN.md"
    upsert_managed_block(
        clean_md,
        "agents-md",
        "V1 managed content.\n",
        target="cursor",
        skills_dir=".agents/skills",
        root=tmp_path,
    )
    v1_bytes = clean_md.read_bytes()
    res_clean_absent = remove_managed_block(
        clean_md,
        "agents-md",
        content=lambda _t: "V2 rewritten content!\n",
        remove_target="windsurf",
        root=tmp_path,
    )
    assert res_clean_absent.status is BlockStatus.UNCHANGED
    assert clean_md.read_bytes() == v1_bytes

    # 3. End-to-end uninstall_plugin: cursor installed + hand-edited AGENTS.md -> uninstalling absent claude succeeds as no-op
    ws = tmp_path / "uninst_absent_ws"
    ws.mkdir()
    install_plugin("cursor", project_dir=ws, allow_external_cli=False)
    ws_agents = ws / "AGENTS.md"
    ws_edited = ws_agents.read_text(encoding="utf-8").replace(
        "Eidos Living Specifications", "Hand-Edited Specifications"
    )
    ws_agents.write_text(ws_edited, encoding="utf-8")

    uninst_res = uninstall_plugin("claude", project_dir=ws, allow_external_cli=False)
    assert len(uninst_res) == 1
    assert uninst_res[0].success is True
    assert uninst_res[0].removed is False
    assert ws_agents.read_text(encoding="utf-8") == ws_edited
    assert (ws / ".agents" / "skills" / "eidos" / "SKILL.md").is_file()


# ---------------------------------------------------------------------------
# Bug 57: eidos config schema escapes Rich markup for memory.tier_caps.*
# ---------------------------------------------------------------------------


def test_bug_57_config_schema_escapes_rich_markup_brackets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bug 57: eidos config schema renders literal [integer >= 0, integer >= 0] and [max_anchored, max_global] without stripping."""
    monkeypatch.setattr(config_cmd_mod, "console", Console(width=500, no_color=True))
    res = runner.invoke(app, ["config", "schema"])
    assert res.exit_code == 0, res.output
    assert "memory.tier_caps.anchor" in res.stdout
    assert "memory.tier_caps.guardrails" in res.stdout
    assert "memory.tier_caps.deep" in res.stdout
    assert "[integer >= 0, integer >= 0]" in res.stdout
    assert "[max_anchored, max_global]" in res.stdout
    assert "[2,0]" in res.stdout
    assert "[3,2]" in res.stdout
    assert "[5,3]" in res.stdout
