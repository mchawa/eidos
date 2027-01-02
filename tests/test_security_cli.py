"""Comprehensive CLI tests for Wave 3 security scope integration (`eidos context --envelope`, `eidos drift` `security_impact`, `eidos spec` 16/18 security support, and `eidos init` next steps)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import orjson
import pytest
from typer.testing import CliRunner

from eidos.cli.main import app
from eidos.core.index.graph import graph_index as gi_mod
from tests._helpers import commit_all, init_git_repo, write_text

runner = CliRunner()

_INV_API_INPUT = "INV-" + "API-INPUT-STRICT"


def _close_repo_indexes(base_dir: Path) -> None:
    """Close and evict cached ArchitecturalIndex handles under ``base_dir``."""
    resolved = base_dir.resolve()
    to_close = []
    with gi_mod._INDEX_LOCK:
        for key in list(gi_mod._INDEX_INSTANCES):
            if key == resolved or key.is_relative_to(resolved):
                inst = gi_mod._INDEX_INSTANCES.pop(key, None)
                if inst is not None:
                    to_close.append(inst)
        cur = gi_mod._INDEX_INSTANCE
        if cur is not None and (cur.root == resolved or cur.root.is_relative_to(resolved)):
            to_close.append(cur)
            gi_mod._INDEX_INSTANCE = None
    for inst in to_close:
        inst.close()


def _parse_json(result: Any) -> dict[str, Any]:
    raw = (result.stdout or result.output or "").strip()
    return orjson.loads(raw)


def _seed_project(
    project_root: Path,
    *,
    slug: str,
    prefix: str,
    include_security: bool = True,
    with_git: bool = False,
) -> Path:
    """Seed a valid schema-clean Eidos project with API + internal components, policy, invariant, and optional SEC-*."""
    if with_git:
        init_git_repo(project_root)

    eidos_dir = project_root / "eidos"
    slug_l = slug.lower()
    slug_u = slug.upper()

    write_text(
        project_root / "src" / slug_l / "ingest.py",
        f'def handle_{slug_l}(payload: str) -> str:\n    """Handle incoming {slug_l} payload."""\n    return payload.strip()\n',
    )
    write_text(
        project_root / "src" / "internal" / f"{slug_l}_worker.py",
        f'def run_{slug_l}_worker(value: int) -> int:\n    """Run internal {slug_l} worker."""\n    return value + 1\n',
    )
    write_text(
        project_root / "tests" / f"test_{slug_l}_security.py",
        f'def test_{slug_l}_input_strict() -> None:\n    """Verify {_INV_API_INPUT}-{slug_u}."""\n    assert True\n',
    )
    write_text(eidos_dir / ".gitignore", ".cache/\n")

    write_text(
        eidos_dir / "system.md",
        (
            "---\n"
            "type: product/system\n"
            f"id: SYS-{slug_u}\n"
            f'title: "{slug} Platform"\n'
            "status: active\n"
            "archetypes:\n"
            "  - backend-service\n"
            "---\n"
            f"# System: {slug} Platform\n"
        ),
    )
    write_text(
        eidos_dir / "domains" / slug_l / "domain.md",
        (
            "---\n"
            "type: product/domain\n"
            f"id: DOM-{slug_u}\n"
            f'title: "{slug} Domain"\n'
            "status: active\n"
            "classification: core\n"
            "---\n"
            f"# Domain: {slug} Domain\n"
        ),
    )
    write_text(
        eidos_dir / "policies" / f"{slug_l}-input.md",
        (
            "---\n"
            "type: product/policy\n"
            f"id: POL-{slug_u}-INPUT\n"
            f'title: "{slug} Strict Input Policy"\n'
            "status: active\n"
            "category: security\n"
            "severity: blocking\n"
            "invariants:\n"
            f"  - id: {_INV_API_INPUT}-{slug_u}\n"
            '    rule: "All untrusted payloads must be schema-validated before dispatch."\n'
            f'    test_binding: "tests/test_{slug_l}_security.py::test_{slug_l}_input_strict"\n'
            "---\n"
            f"# Policy: {slug} Strict Input Policy\n"
        ),
    )
    write_text(
        eidos_dir / "architecture" / "containers" / f"{slug_l}.md",
        (
            "---\n"
            "type: tech/container\n"
            f"id: CNT-{slug_u}\n"
            f'title: "{slug} Service Container"\n'
            "status: active\n"
            "container_type: service\n"
            'runtime: "Python 3.12 / FastAPI"\n'
            f"source_path: src/{slug_l}\n"
            f"domain: DOM-{slug_u}\n"
            "decisions:\n"
            f"  - id: DEC-{slug_u}-INTERNAL-ARCH\n"
            f'    title: "{slug} Internal Architecture Note"\n'
            '    decision: "Use secret internal FastAPI middleware design prose."\n'
            '    rationale: "Design rationale that must never leak into --envelope."\n'
            "---\n"
            f"# Container: {slug} Service Container\n\n"
            "## Public Surface\n"
            f"- `handle_{slug_l}`\n"
        ),
    )
    write_text(
        eidos_dir / "architecture" / "components" / f"{slug_l}-ingest.md",
        (
            "---\n"
            "type: tech/component\n"
            f"id: CMP-{slug_u}-INGEST\n"
            f'title: "{slug} Webhook Ingest Controller"\n'
            f"container: CNT-{slug_u}\n"
            "status: active\n"
            f"source_path: src/{slug_l}/ingest.py\n"
            f"domain: DOM-{slug_u}\n"
            "---\n"
            f"# Component: {slug} Webhook Ingest Controller\n\n"
            "## Responsibility\n"
            f"Processes incoming {slug} webhook payloads.\n\n"
            "## Public Surface\n"
            f"- `handle_{slug_l}`\n"
        ),
    )
    write_text(
        eidos_dir / "architecture" / "containers" / f"{slug_l}-internal.md",
        (
            "---\n"
            "type: tech/container\n"
            f"id: CNT-{slug_u}-INTERNAL\n"
            f'title: "{slug} Internal Worker"\n'
            "status: active\n"
            "container_type: background_worker\n"
            'runtime: "Python 3.12"\n'
            "source_path: src/internal\n"
            f"domain: DOM-{slug_u}\n"
            "---\n"
            f"# Container: {slug} Internal Worker\n\n"
            "## Public Surface\n"
            f"- `run_{slug_l}_worker`\n"
        ),
    )

    if include_security:
        write_text(
            eidos_dir / "security.md",
            (
                "---\n"
                "type: tech/security\n"
                f"id: SEC-{prefix}\n"
                f'title: "{slug} Security Scope"\n'
                "status: active\n"
                'version: "1.0.0"\n'
                "operating_envelope:\n"
                "  deployment_model:\n"
                "    - backend-service\n"
                '  privilege_model: "Single unprivileged service account with repo read/write access."\n'
                "  multi_tenant: false\n"
                "  network_exposure: internal-vpc\n"
                "trusted:\n"
                f"  - id: TRUST-{prefix}-GLOBAL\n"
                '    subject: "Host OS and container runtime"\n'
                '    precondition: "Container runtime isolates the process namespace."\n'
                f"  - id: TRUST-{prefix}-SCOPED\n"
                '    subject: "API gateway TLS termination"\n'
                '    precondition: "Upstream gateway terminates external TLS."\n'
                "    scope:\n"
                f"      - CNT-{slug_u}\n"
                "trust_boundaries:\n"
                f"  - id: TB-{prefix}-INGEST\n"
                f'    title: "{slug} Webhook Ingress Boundary"\n'
                "    untrusted_inputs:\n"
                '      - "http-webhook-body"\n'
                "    targets:\n"
                f"      - CNT-{slug_u}\n"
                '    controls: "Validate JSON schema and HMAC signature at ingress."\n'
                "    policies:\n"
                f"      - POL-{slug_u}-INPUT\n"
                "    invariants:\n"
                f"      - {_INV_API_INPUT}-{slug_u}\n"
                "out_of_scope:\n"
                f"  - id: OOS-{prefix}-HOST-ROOT\n"
                '    threat: "Compromised host root account"\n'
                '    reason: "Host OS compromise is outside application threat scope."\n'
                '    delegated_to: "Infrastructure IAM"\n'
                "---\n"
                f"# Security Scope: {slug}\n\n"
                "Security posture baseline.\n"
            ),
        )

    if with_git:
        commit_all(project_root, f"Initial {slug} commit")
    return eidos_dir


def test_context_envelope_cli_bare_scoped_diff_and_absent_security(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify `eidos context --envelope` across bare, -f/-c/-t/-u/-b/--head, clean diff, ignored tier flags, and absent security.md."""
    repo = tmp_path / "single_repo"
    _seed_project(repo, slug="Api", prefix="API", include_security=True, with_git=True)
    monkeypatch.chdir(repo)

    try:
        # 1. Bare --envelope (JSON & Markdown) returns full repo envelope without design prose or TieredContextSlice keys
        res_bare_json = runner.invoke(app, ["context", "--envelope", "--json"])
        assert res_bare_json.exit_code == 0, res_bare_json.output
        bare = _parse_json(res_bare_json)
        assert bare["query"] == {"files": None, "component": None, "task": None}
        assert bare["security_spec"]["id"] == "SEC-API"
        assert bare["security_spec_path"] == "eidos/security.md"
        assert bare["operating_envelope"]["multi_tenant"] is False
        assert bare["touched_entities"] == []
        assert [b["id"] for b in bare["crossed_boundaries"]] == ["TB-API-INGEST"]
        assert bare["crossed_boundaries"][0]["matched_targets"] == []
        assert [t["id"] for t in bare["trusted"]] == ["TRUST-API-GLOBAL", "TRUST-API-SCOPED"]
        assert [o["id"] for o in bare["out_of_scope"]] == ["OOS-API-HOST-ROOT"]
        assert [p["id"] for p in bare["policies"]] == ["POL-API-INPUT"]
        assert [i["id"] for i in bare["invariants"]] == [f"{_INV_API_INPUT}-API"]
        for forbidden_key in (
            "tier",
            "components",
            "decisions",
            "capabilities",
            "contracts",
            "memories",
            "co_changed_files",
        ):
            assert forbidden_key not in bare

        res_bare_md = runner.invoke(app, ["context", "--envelope"])
        assert res_bare_md.exit_code == 0, res_bare_md.output
        for expected_section in (
            "# Security Envelope: SEC-API (active)",
            "## Operating Envelope",
            "## Touched Entities",
            "## Crossed Trust Boundaries (TB-*)",
            "## Explicit Trust Assumptions (TRUST-*)",
            "## Out-of-Scope Threats (OOS-*)",
            "## Bound Security Policies & Invariants",
            "> Source: eidos/security.md",
        ):
            assert expected_section in res_bare_md.stdout
        assert "DEC-API-INTERNAL-ARCH" not in res_bare_md.stdout
        assert "FastAPI" not in res_bare_md.stdout

        # 2. Scoped -f, -c, -t and ignored --tier/--no-semantic/--no-cochange
        res_file = runner.invoke(
            app,
            [
                "context",
                "--envelope",
                "-f",
                "src/api/ingest.py",
                "--tier",
                "anchor",
                "--no-semantic",
                "--no-cochange",
                "--json",
            ],
        )
        assert res_file.exit_code == 0, res_file.output
        file_data = _parse_json(res_file)
        assert [e["id"] for e in file_data["touched_entities"]] == ["CMP-API-INGEST", "CNT-API"]
        assert [b["id"] for b in file_data["crossed_boundaries"]] == ["TB-API-INGEST"]
        assert file_data["crossed_boundaries"][0]["matched_targets"] == ["CNT-API"]
        assert [o["id"] for o in file_data["out_of_scope"]] == ["OOS-API-HOST-ROOT"]

        res_internal = runner.invoke(app, ["context", "--envelope", "-f", "src/internal/api_worker.py", "--json"])
        assert res_internal.exit_code == 0, res_internal.output
        internal_data = _parse_json(res_internal)
        assert internal_data["crossed_boundaries"] == []
        assert [t["id"] for t in internal_data["trusted"]] == ["TRUST-API-GLOBAL"]
        assert [o["id"] for o in internal_data["out_of_scope"]] == ["OOS-API-HOST-ROOT"]

        res_comp = runner.invoke(app, ["context", "--envelope", "-c", "CMP-API-INGEST", "--json"])
        assert res_comp.exit_code == 0, res_comp.output
        assert [b["id"] for b in _parse_json(res_comp)["crossed_boundaries"]] == ["TB-API-INGEST"]

        res_task = runner.invoke(app, ["context", "--envelope", "-t", "Webhook Ingest Controller", "--json"])
        assert res_task.exit_code == 0, res_task.output
        assert [b["id"] for b in _parse_json(res_task)["crossed_boundaries"]] == ["TB-API-INGEST"]

        # 3. Clean single-repo --uncommitted returns SecurityEnvelopeSlice (never TieredContextSlice)
        res_clean_u = runner.invoke(app, ["context", "--envelope", "--uncommitted", "--json"])
        assert res_clean_u.exit_code == 0, res_clean_u.output
        clean_u = _parse_json(res_clean_u)
        assert clean_u["query"] == {"files": [], "component": None, "task": None, "diff": "--uncommitted"}
        assert "tier" not in clean_u
        assert clean_u["security_spec"]["id"] == "SEC-API"
        assert clean_u["touched_entities"] == []
        assert clean_u["crossed_boundaries"] == []
        assert [t["id"] for t in clean_u["trusted"]] == ["TRUST-API-GLOBAL"]
        assert [o["id"] for o in clean_u["out_of_scope"]] == ["OOS-API-HOST-ROOT"]

        res_clean_u_md = runner.invoke(app, ["context", "--envelope", "--uncommitted"])
        assert res_clean_u_md.exit_code == 0, res_clean_u_md.output
        assert "# Security Envelope: SEC-API (active)" in res_clean_u_md.stdout
        assert "**Diff:** `--uncommitted`" in res_clean_u_md.stdout
        assert "No changed files detected" not in res_clean_u_md.stdout

        # Standard non-envelope clean diff still returns TieredContextSlice / no-changes message
        res_std_clean_json = runner.invoke(app, ["context", "--uncommitted", "--json"])
        assert res_std_clean_json.exit_code == 0, res_std_clean_json.output
        assert _parse_json(res_std_clean_json)["tier"] == "guardrails"
        res_std_clean_md = runner.invoke(app, ["context", "--uncommitted"])
        assert res_std_clean_md.exit_code == 0, res_std_clean_md.output
        assert "No changed files detected (--uncommitted)." in res_std_clean_md.stdout

        # 4. Dirty --uncommitted and --base/--head diffs
        write_text(
            repo / "src" / "api" / "ingest.py",
            'def handle_api(payload: str) -> str:\n    """Handle incoming api payload."""\n    return payload.strip().upper()\n',
        )
        res_dirty_u = runner.invoke(app, ["context", "--envelope", "-u", "--json"])
        assert res_dirty_u.exit_code == 0, res_dirty_u.output
        dirty_u = _parse_json(res_dirty_u)
        assert dirty_u["query"]["diff"] == "--uncommitted"
        assert "src/api/ingest.py" in (dirty_u["query"]["files"] or [])
        assert [b["id"] for b in dirty_u["crossed_boundaries"]] == ["TB-API-INGEST"]

        commit_all(repo, "Update api ingest handler")
        res_base = runner.invoke(app, ["context", "--envelope", "-b", "HEAD~1", "--head", "HEAD", "--json"])
        assert res_base.exit_code == 0, res_base.output
        base_data = _parse_json(res_base)
        assert base_data["query"]["diff"] == "HEAD~1...HEAD"
        assert [b["id"] for b in base_data["crossed_boundaries"]] == ["TB-API-INGEST"]

        # Invalid --tier, conflicting diff flags, and invalid --base ref fail closed
        res_bad_tier = runner.invoke(app, ["context", "--envelope", "--tier", "bogus", "--json"])
        assert res_bad_tier.exit_code == 1
        assert "Invalid --tier 'bogus'" in _parse_json(res_bad_tier)["error"]
        res_bad_diff = runner.invoke(app, ["context", "--envelope", "-u", "-b", "HEAD~1", "--json"])
        assert res_bad_diff.exit_code == 1
        assert "Cannot combine --uncommitted with --base" in _parse_json(res_bad_diff)["error"]
        res_bad_base = runner.invoke(app, ["context", "--envelope", "-b", "nonexistent-ref-xyz", "--json"])
        assert res_bad_base.exit_code == 1
        assert "error" in _parse_json(res_bad_base)

        # 5. Absent eidos/security.md exits 0 with null security_spec and empty lists
        no_sec_repo = tmp_path / "no_sec_repo"
        no_sec_eidos = _seed_project(no_sec_repo, slug="Core", prefix="CORE", include_security=False, with_git=True)
        res_absent_json = runner.invoke(app, ["context", "--envelope", "-p", str(no_sec_eidos), "--json"])
        assert res_absent_json.exit_code == 0, res_absent_json.output
        absent = _parse_json(res_absent_json)
        assert absent["security_spec"] is None
        assert absent["security_spec_path"] is None
        assert absent["operating_envelope"] is None
        assert absent["touched_entities"] == []
        assert absent["crossed_boundaries"] == []
        assert absent["trusted"] == []
        assert absent["out_of_scope"] == []
        assert absent["policies"] == []
        assert absent["invariants"] == []

        res_absent_md = runner.invoke(app, ["context", "--envelope", "-p", str(no_sec_eidos)])
        assert res_absent_md.exit_code == 0, res_absent_md.output
        assert "No security specification (eidos/security.md) found." in res_absent_md.stdout
    finally:
        _close_repo_indexes(tmp_path)


def test_context_envelope_cli_monorepo_routing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify `eidos context --envelope` rootless monorepo clean diffs, single-subproject routing, explicit -p, and multi-subproject fail-closed guards."""
    mono = tmp_path / "monorepo"
    init_git_repo(mono)
    api_eidos = _seed_project(mono / "packages" / "api", slug="Api", prefix="API", include_security=True)
    billing_eidos = _seed_project(mono / "packages" / "billing", slug="Billing", prefix="BILL", include_security=True)
    commit_all(mono, "Initial monorepo")
    monkeypatch.chdir(mono)

    try:
        # 1. Clean rootless monorepo --envelope --uncommitted returns empty SecurityEnvelopeSlice (never TieredContextSlice)
        res_clean_json = runner.invoke(app, ["context", "--envelope", "--uncommitted", "--json"])
        assert res_clean_json.exit_code == 0, res_clean_json.output
        clean_data = _parse_json(res_clean_json)
        assert "tier" not in clean_data
        assert clean_data["query"] == {"files": [], "component": None, "task": None, "diff": "--uncommitted"}
        assert clean_data["security_spec"] is None
        assert clean_data["security_spec_path"] is None
        assert clean_data["operating_envelope"] is None
        assert clean_data["crossed_boundaries"] == []

        res_clean_md = runner.invoke(app, ["context", "--envelope", "--uncommitted"])
        assert res_clean_md.exit_code == 0, res_clean_md.output
        assert "No security specification (eidos/security.md) found." in res_clean_md.stdout

        # 2. Single-subproject -f auto-routing and explicit -p
        res_f_api = runner.invoke(app, ["context", "--envelope", "-f", "packages/api/src/api/ingest.py", "--json"])
        assert res_f_api.exit_code == 0, res_f_api.output
        f_api = _parse_json(res_f_api)
        assert f_api["security_spec"]["id"] == "SEC-API"
        assert [b["id"] for b in f_api["crossed_boundaries"]] == ["TB-API-INGEST"]

        res_p_bill = runner.invoke(app, ["context", "--envelope", "-p", str(billing_eidos), "--json"])
        assert res_p_bill.exit_code == 0, res_p_bill.output
        assert _parse_json(res_p_bill)["security_spec"]["id"] == "SEC-BILL"

        # 3. Multi-subproject -f fails closed with discovered_subprojects
        res_multi_f = runner.invoke(
            app,
            [
                "context",
                "--envelope",
                "-f",
                "packages/api/src/api/ingest.py",
                "-f",
                "packages/billing/src/billing/ingest.py",
                "--json",
            ],
        )
        assert res_multi_f.exit_code == 1
        multi_f_err = _parse_json(res_multi_f)
        assert "discovered_subprojects" in multi_f_err
        assert len(multi_f_err["discovered_subprojects"]) == 2

        # 4. Single dirty subproject auto-routes --uncommitted
        write_text(
            mono / "packages" / "api" / "src" / "api" / "ingest.py",
            'def handle_api(payload: str) -> str:\n    """Handle incoming api payload."""\n    return payload.strip().lower()\n',
        )
        res_one_dirty = runner.invoke(app, ["context", "--envelope", "-u", "--json"])
        assert res_one_dirty.exit_code == 0, res_one_dirty.output
        one_dirty = _parse_json(res_one_dirty)
        assert one_dirty["security_spec"]["id"] == "SEC-API"
        assert one_dirty["query"]["diff"] == "--uncommitted"
        assert [b["id"] for b in one_dirty["crossed_boundaries"]] == ["TB-API-INGEST"]

        # 5. Multiple dirty subprojects fail closed with discovered_subprojects (and explicit -p still works)
        write_text(
            mono / "packages" / "billing" / "src" / "billing" / "ingest.py",
            'def handle_billing(payload: str) -> str:\n    """Handle incoming billing payload."""\n    return payload.strip().lower()\n',
        )
        res_two_dirty = runner.invoke(app, ["context", "--envelope", "-u", "--json"])
        assert res_two_dirty.exit_code == 1
        two_dirty_err = _parse_json(res_two_dirty)
        assert "discovered_subprojects" in two_dirty_err
        assert len(two_dirty_err["discovered_subprojects"]) == 2

        res_explicit_after_multi = runner.invoke(app, ["context", "--envelope", "-u", "-p", str(api_eidos), "--json"])
        assert res_explicit_after_multi.exit_code == 0, res_explicit_after_multi.output
        assert _parse_json(res_explicit_after_multi)["security_spec"]["id"] == "SEC-API"
    finally:
        _close_repo_indexes(tmp_path)


def test_drift_cli_security_impact_json_rich_and_monorepo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify `eidos drift` JSON `security_impact`, quiet vs active Rich output, deletion handling, non-blocking semantics, and monorepo aggregation."""
    import eidos.cli._shared as cli_shared

    monkeypatch.setattr(cli_shared.console, "_width", None)
    repo = tmp_path / "drift_repo"
    _seed_project(repo, slug="Api", prefix="API", include_security=True, with_git=True)
    monkeypatch.chdir(repo)

    try:
        # 1. Clean repo: JSON carries security_impact with 0 crossed boundaries; Rich stays quiet
        res_clean_json = runner.invoke(app, ["drift", "--uncommitted", "--json"])
        assert res_clean_json.exit_code == 0, res_clean_json.output
        clean_payload = _parse_json(res_clean_json)
        assert clean_payload["security_impact"] == {
            "security_spec": "SEC-API",
            "security_spec_path": "eidos/security.md",
            "security_spec_modified": False,
            "crossed_boundaries": [],
        }

        res_clean_rich = runner.invoke(app, ["drift", "--uncommitted"])
        assert res_clean_rich.exit_code == 0, res_clean_rich.output
        assert "Security Scope Impact" not in res_clean_rich.stdout

        # 2. Body-only edit crossing TB-API-INGEST: strictly non-blocking even under --fail-on-warnings
        write_text(
            repo / "src" / "api" / "ingest.py",
            'def handle_api(payload: str) -> str:\n    """Handle incoming api payload."""\n    return payload.strip().upper()\n',
        )
        res_cross_json = runner.invoke(app, ["drift", "--uncommitted", "--fail-on-warnings", "--json"])
        assert res_cross_json.exit_code == 0, res_cross_json.output
        cross_payload = _parse_json(res_cross_json)
        assert cross_payload["is_clean"] is True
        assert cross_payload["drift_detected"] is False
        assert cross_payload["security_impact"]["security_spec"] == "SEC-API"
        assert cross_payload["security_impact"]["security_spec_modified"] is False
        assert [b["id"] for b in cross_payload["security_impact"]["crossed_boundaries"]] == ["TB-API-INGEST"]

        res_cross_rich = runner.invoke(app, ["drift", "--uncommitted", "--fail-on-warnings"], env={"COLUMNS": "140"})
        assert res_cross_rich.exit_code == 0, res_cross_rich.output
        assert "Security Scope Impact (SEC-API, Advisory)" in res_cross_rich.stdout
        assert "TB-API-INGEST" in res_cross_rich.stdout
        assert "eidos context --envelope --uncommitted" in res_cross_rich.stdout

        # 3. Modifying eidos/security.md flags security_spec_modified in JSON & Rich
        sec_file = repo / "eidos" / "security.md"
        sec_file.write_text(sec_file.read_text(encoding="utf-8") + "\nUpdated note.\n", encoding="utf-8")
        res_mod_rich = runner.invoke(app, ["drift", "--uncommitted"], env={"COLUMNS": "140"})
        assert res_mod_rich.exit_code == 0, res_mod_rich.output
        assert "Security scope specification modified:" in res_mod_rich.stdout

        # 4. Deleting eidos/security.md emits security_spec=None, security_spec_modified=True in JSON & Rich
        sec_file.unlink()
        res_del_json = runner.invoke(app, ["drift", "--uncommitted", "--json"])
        assert res_del_json.exit_code == 0, res_del_json.output
        del_si = _parse_json(res_del_json)["security_impact"]
        assert del_si == {
            "security_spec": None,
            "security_spec_path": "eidos/security.md",
            "security_spec_modified": True,
            "crossed_boundaries": [],
        }
        res_del_rich = runner.invoke(app, ["drift", "--uncommitted"], env={"COLUMNS": "140"})
        assert res_del_rich.exit_code == 0, res_del_rich.output
        assert "Security scope specification deleted:" in res_del_rich.stdout

        # 5. Repo without eidos/security.md emits security_impact: null
        no_sec_repo = tmp_path / "drift_no_sec"
        _seed_project(no_sec_repo, slug="Core", prefix="CORE", include_security=False, with_git=True)
        monkeypatch.chdir(no_sec_repo)
        res_none_json = runner.invoke(app, ["drift", "--uncommitted", "--json"])
        assert res_none_json.exit_code == 0, res_none_json.output
        assert _parse_json(res_none_json)["security_impact"] is None

        # 6. Monorepo aggregation (both subprojects dirty with security.md)
        mono = tmp_path / "drift_mono"
        init_git_repo(mono)
        _seed_project(mono / "packages" / "api", slug="Api", prefix="API", include_security=True)
        _seed_project(mono / "packages" / "billing", slug="Billing", prefix="BILL", include_security=True)
        commit_all(mono, "Initial monorepo drift")
        monkeypatch.chdir(mono)

        write_text(
            mono / "packages" / "api" / "src" / "api" / "ingest.py",
            'def handle_api(payload: str) -> str:\n    """Handle incoming api payload."""\n    return payload.strip().upper()\n',
        )
        write_text(
            mono / "packages" / "billing" / "src" / "billing" / "ingest.py",
            'def handle_billing(payload: str) -> str:\n    """Handle incoming billing payload."""\n    return payload.strip().upper()\n',
        )
        res_mono_json = runner.invoke(app, ["drift", "--uncommitted", "--json"])
        assert res_mono_json.exit_code == 0, res_mono_json.output
        mono_payload = _parse_json(res_mono_json)
        assert len(mono_payload["monorepo_projects"]) == 2
        assert mono_payload["monorepo_projects"][0]["security_impact"]["security_spec"] == "SEC-API"
        assert mono_payload["monorepo_projects"][1]["security_impact"]["security_spec"] == "SEC-BILL"
        agg_si = mono_payload["security_impact"]
        assert agg_si is not None
        assert agg_si["security_spec_modified"] is False
        assert [(b["project_root"], b["id"], b["security_spec_path"]) for b in agg_si["crossed_boundaries"]] == [
            ("packages/api", "TB-API-INGEST", "packages/api/eidos/security.md"),
            ("packages/billing", "TB-BILL-INGEST", "packages/billing/eidos/security.md"),
        ]

        res_mono_rich = runner.invoke(app, ["drift", "--uncommitted"], env={"COLUMNS": "140"})
        assert res_mono_rich.exit_code == 0, res_mono_rich.output
        assert "TB-API-INGEST" in res_mono_rich.stdout
        assert "TB-BILL-INGEST" in res_mono_rich.stdout

        # 7. Monorepo where neither subproject has security.md -> top-level security_impact is None
        mono_no_sec = tmp_path / "drift_mono_no_sec"
        init_git_repo(mono_no_sec)
        _seed_project(mono_no_sec / "packages" / "api", slug="Api", prefix="API", include_security=False)
        _seed_project(mono_no_sec / "packages" / "billing", slug="Billing", prefix="BILL", include_security=False)
        commit_all(mono_no_sec, "Initial no-sec monorepo")
        monkeypatch.chdir(mono_no_sec)
        res_mono_none = runner.invoke(app, ["drift", "--uncommitted", "--json"])
        assert res_mono_none.exit_code == 0, res_mono_none.output
        assert _parse_json(res_mono_none)["security_impact"] is None
    finally:
        _close_repo_indexes(tmp_path)


def test_spec_commands_security_and_init_next_steps(tmp_path: Path) -> None:
    """Verify `eidos spec create/list/schema` security support (16 creatable / 18 schemas) and `eidos init` next steps mentioning `eidos/security.md`."""
    try:
        # 1. Help text checks for spec list, create, and schema
        res_list_help = runner.invoke(app, ["spec", "list", "--help"])
        assert res_list_help.exit_code == 0, res_list_help.output
        assert "security" in res_list_help.stdout

        res_create_help = runner.invoke(app, ["spec", "create", "--help"])
        assert res_create_help.exit_code == 0, res_create_help.output
        assert "security" in res_create_help.stdout

        res_schema_help = runner.invoke(app, ["spec", "schema", "--help"])
        assert res_schema_help.exit_code == 0, res_schema_help.output
        assert "security" in res_schema_help.stdout
        assert "all 18 schemas" in res_schema_help.stdout
        assert "all 17 schemas" not in res_schema_help.stdout

        # 2. `eidos spec schema` JSON & Rich for all 18 schemas and specific `security` schema
        res_all_schemas = runner.invoke(app, ["spec", "schema", "--json"])
        assert res_all_schemas.exit_code == 0, res_all_schemas.output
        all_schemas = _parse_json(res_all_schemas)
        assert all_schemas["count"] == 18
        assert any(s["type"] == "tech/security" and s["short_type"] == "security" for s in all_schemas["schemas"])

        res_sec_schema_json = runner.invoke(app, ["spec", "schema", "security", "--json"])
        assert res_sec_schema_json.exit_code == 0, res_sec_schema_json.output
        sec_schema = _parse_json(res_sec_schema_json)
        assert sec_schema["type"] == "tech/security"
        assert sec_schema["short_type"] == "security"
        assert "SEC-EXAMPLE" in sec_schema["example_frontmatter"]

        res_sec_schema_rich = runner.invoke(app, ["spec", "schema", "security"], env={"COLUMNS": "140"})
        assert res_sec_schema_rich.exit_code == 0, res_sec_schema_rich.output
        assert "tech/security" in res_sec_schema_rich.stdout

        # 3. `eidos spec create security` singleton creation, duplicate rejection, and `spec list --type security`
        spec_ws = tmp_path / "spec_ws"
        eidos_dir = spec_ws / "eidos"
        eidos_dir.mkdir(parents=True)
        res_create = runner.invoke(
            app,
            ["spec", "create", "security", "SEC-DEMO", "--title", "Demo Security Scope", "--path", str(eidos_dir)],
        )
        assert res_create.exit_code == 0, res_create.output
        assert (eidos_dir / "security.md").is_file()

        res_dup = runner.invoke(
            app,
            ["spec", "create", "security", "SEC-DUP", "--title", "Duplicate Security", "--path", str(eidos_dir)],
        )
        assert res_dup.exit_code == 1
        assert "Singleton tech/security specification 'SEC-DEMO' already exists" in res_dup.output

        res_list = runner.invoke(app, ["spec", "list", "--type", "security", "--path", str(eidos_dir), "--json"])
        assert res_list.exit_code == 0, res_list.output
        list_data = _parse_json(res_list)
        assert list_data["count"] == 1
        assert list_data["specs"][0]["id"] == "SEC-DEMO"
        assert list_data["specs"][0]["type"] == "tech/security"

        # 4. `eidos init` scaffolds eidos/security.md and mentions it in Next steps
        fresh_repo = tmp_path / "fresh_init_repo"
        fresh_repo.mkdir()
        res_init = runner.invoke(app, ["init", str(fresh_repo), "--title", "Fresh App", "--no-agents-md"])
        assert res_init.exit_code == 0, res_init.output
        assert (fresh_repo / "eidos" / "security.md").is_file()
        assert "security.md" in res_init.stdout
        assert "eidos/security.md" in res_init.stdout
        assert "eidos/system.md" in res_init.stdout
    finally:
        _close_repo_indexes(tmp_path)
