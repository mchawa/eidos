"""Tests for multi-protocol contract parity, CLI contract alignment, and architectural boundary validation."""

from __future__ import annotations

from pathlib import Path

import pytest

from eidos.core.spec.validator import SpecValidator
from tests._helpers import init_git_repo


@pytest.fixture
def validator() -> SpecValidator:
    return SpecValidator()


def test_component_semantic_references_broken(tmp_path, validator):
    """Verify Initiative A: Container and Component interfaces and contracts are checked via x-eidos-ref."""
    eidos_dir = tmp_path / "eidos"
    cnts_dir = eidos_dir / "architecture" / "containers"
    comps_dir = eidos_dir / "architecture" / "components"
    cnts_dir.mkdir(parents=True)
    comps_dir.mkdir(parents=True)

    (cnts_dir / "cli.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-TEST-CLI\n"
        "title: CLI\n"
        "container_type: cli_app\n"
        "runtime: python\n"
        "source_path: src/cli\n"
        "domain: DOM-NONEXISTENT\n"
        "contracts:\n"
        "  provides:\n"
        "    - CTR-MISSING-PROV\n"
        "  consumes:\n"
        "    - CTR-MISSING-REQ\n"
        "---\n"
        "# CLI\n"
    )

    (comps_dir / "comp.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-TEST-PARSER\n"
        "title: Parser\n"
        "container: CNT-MISSING-CONTAINER\n"
        "status: planned\n"
        "domain: DOM-MISSING-PEER\n"
        "---\n"
        "# Parser\n"
    )

    report = validator.validate_directory(eidos_dir)
    assert not report.is_clean
    broken_str = "\n".join(report.broken_references)
    assert "DOM-NONEXISTENT" in broken_str
    assert "CTR-MISSING-PROV" in broken_str
    assert "CTR-MISSING-REQ" in broken_str
    assert "CNT-MISSING-CONTAINER" in broken_str
    assert "DOM-MISSING-PEER" in broken_str


def test_contract_and_domain_semantic_references(tmp_path, validator):
    """Verify Initiative A: Contract container and Domain decisions.graduated_from are validated."""
    eidos_dir = tmp_path / "eidos"
    contracts_dir = eidos_dir / "architecture" / "contracts"
    domains_dir = eidos_dir / "domains" / "sub"
    explorations_dir = eidos_dir / "explorations"
    contracts_dir.mkdir(parents=True)
    domains_dir.mkdir(parents=True)
    explorations_dir.mkdir(parents=True)

    # 1. Contract with non-existent owning container
    (contracts_dir / "broken_contract.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-TEST-API\n"
        "title: Test API\n"
        "protocol: openapi\n"
        "container: CNT-NONEXISTENT-OWNER\n"
        "specification_file: contracts/api.yaml\n"
        "---\n"
        "# Contract\n"
    )

    # 2. Domain with non-existent exploration in decisions.graduated_from
    (domains_dir / "domain.md").write_text(
        "---\n"
        "type: product/domain\n"
        "id: DOM-SUB-001\n"
        "title: Sub Domain\n"
        "classification: core\n"
        "decisions:\n"
        "  - id: DEC-DOM-001\n"
        "    title: Domain Decision\n"
        "    decision: Split domain\n"
        "    rationale: Clear boundary\n"
        "    graduated_from: EXP-GHOST-SPIKE\n"
        "---\n"
        "# Domain\n"
    )

    # 3. Exploration with non-existent resulting delta
    (explorations_dir / "exp.md").write_text(
        "---\n"
        "type: product/exploration\n"
        "id: EXP-2026-TEST\n"
        "title: Spike\n"
        "status: adopted\n"
        "decision:\n"
        "  outcome: adopted\n"
        "  resulting_deltas:\n"
        "    - DLT-NONEXISTENT-DELTA\n"
        "---\n"
        "# Spike\n"
    )

    report = validator.validate_directory(eidos_dir)
    assert not report.is_clean
    broken_str = "\n".join(report.broken_references)
    assert "CNT-NONEXISTENT-OWNER" in broken_str
    assert "EXP-GHOST-SPIKE" in broken_str
    assert "DLT-NONEXISTENT-DELTA" in broken_str


def test_validator_checks_package_path_specification_file_and_cli_contract_parity(tmp_path, validator):
    """Verify SpecValidator detects missing source_path, missing specification_file, and undocumented CLI commands."""
    eidos_dir = tmp_path / "eidos"
    cnts_dir = eidos_dir / "architecture" / "containers"
    ctrs_dir = eidos_dir / "architecture" / "contracts"
    cnts_dir.mkdir(parents=True)
    ctrs_dir.mkdir(parents=True)

    src_cli = tmp_path / "src" / "cli"
    src_cli.mkdir(parents=True)
    (src_cli / "main.py").write_text(
        "import typer\napp = typer.Typer()\n\n"
        "@app.command()\ndef documented_cmd():\n    pass\n\n"
        "@app.command()\ndef undocumented_secret_cmd():\n    pass\n",
        encoding="utf-8",
    )

    (cnts_dir / "cli.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CLI\n"
        "title: CLI Container\n"
        "container_type: cli\n"
        "runtime: Python 3.12\n"
        "source_path:\n"
        "  - src/cli\n"
        "  - src/missing_pkg\n"
        "---\n"
        "# CLI Container\n",
        encoding="utf-8",
    )

    (ctrs_dir / "cli.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-CLI\n"
        "title: CLI Contract\n"
        "protocol: cli_args\n"
        "container: CNT-CLI\n"
        "specification_file: src/cli/main.py\n"
        "---\n"
        "# CLI Contract\n\n"
        "### `documented-cmd`\nDocumented command.\n",
        encoding="utf-8",
    )

    (ctrs_dir / "missing.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-MISSING\n"
        "title: Missing Contract File\n"
        "protocol: openapi\n"
        "container: CNT-CLI\n"
        "specification_file: src/cli/nonexistent_openapi.yaml\n"
        "---\n"
        "# Missing Contract\n",
        encoding="utf-8",
    )

    report = validator.validate_directory(eidos_dir)
    broken_text = "\n".join(report.broken_references)
    assert "src/missing_pkg" in broken_text
    assert "src/cli/nonexistent_openapi.yaml" in broken_text
    assert "undocumented-secret-cmd" in broken_text
    assert "documented-cmd" not in broken_text


def test_strict_container_vs_component_target_separation(tmp_path: Path, validator: SpecValidator) -> None:
    """DLT-2026-042 (INV-SPEC-VALIDATION & INV-SPEC-GRAPH-INTEGRITY): Verify strict separation between
    C4 Level 2 Container (CNT-*, tech/container) and Level 3 Component (CMP-*, tech/component) targets
    across capability, delta, container, and client schemas and runtime x-eidos-ref checks."""
    from eidos.core.spec.parser import parse_spec_file

    eidos_dir = tmp_path / "eidos"
    cnts_dir = eidos_dir / "architecture" / "containers"
    comps_dir = eidos_dir / "architecture" / "components"
    caps_dir = eidos_dir / "domains" / "core" / "capabilities"
    deltas_dir = eidos_dir / "deltas"
    clients_dir = eidos_dir / "design" / "clients" / "web"
    for d in (cnts_dir, comps_dir, caps_dir, deltas_dir, clients_dir):
        d.mkdir(parents=True)

    # Catalog entities: CNT-CORE (tech/container) and CMP-PARSER (tech/component)
    (cnts_dir / "core.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CORE\n"
        "title: Core\n"
        "container_type: library\n"
        "runtime: Python\n"
        "source_path: src/core\n"
        "---\n"
        "# Core\n",
        encoding="utf-8",
    )
    (comps_dir / "parser.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-PARSER\n"
        "title: Parser\n"
        "container: CNT-CORE\n"
        "status: planned\n"
        "---\n"
        "# Parser\n",
        encoding="utf-8",
    )

    # 1. Capability placing existing CNT-CORE inside technical.components and CMP-PARSER inside technical.containers
    cap_file = caps_dir / "cap.md"
    cap_file.write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-CORE-001\n"
        "title: Core Capability\n"
        "domain: DOM-CORE\n"
        "status: planned\n"
        "business:\n"
        "  personas: []\n"
        "technical:\n"
        "  containers:\n"
        "    - CMP-PARSER\n"
        "  components:\n"
        "    - CNT-CORE\n"
        "---\n"
        "# Cap\n",
        encoding="utf-8",
    )

    # 2. Delta misusing legacy action/target_component/target_container rejected by composable schema
    bad_delta = deltas_dir / "dlt-bad.md"
    bad_delta.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-BAD\n"
        "title: Bad Delta\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: enabler\n"
        "  motivation: Test\n"
        "mutations:\n"
        "  - action: modify_component\n"
        "    target_component: CNT-CORE\n"
        "  - operation: modify\n"
        "    target: ARCH-CORE-001\n"
        "---\n"
        "# Bad Delta\n",
        encoding="utf-8",
    )
    delta_errs = "\n".join(validator.validate_document(parse_spec_file(bad_delta)))
    assert "target_component" in delta_errs or "action" in delta_errs
    assert "ARCH-CORE-001" not in delta_errs

    # 3. Client pointing container to CMP-PARSER
    (clients_dir / "client.md").write_text(
        "---\n"
        "type: design/client\n"
        "id: CLT-WEB\n"
        "title: Web\n"
        "status: planned\n"
        "platform: web\n"
        "design_system: DS-CORE\n"
        "container: CMP-PARSER\n"
        "---\n"
        "# Web\n",
        encoding="utf-8",
    )

    report = validator.validate_directory(eidos_dir)
    assert not report.is_clean
    broken_text = "\n".join(report.broken_references)
    # CNT-CORE exists in catalog_ids, yet placing it in technical.components must fail x-eidos-ref prefix/type check!
    assert "component 'CNT-CORE'" in broken_text and "technical.components" in broken_text
    assert "container 'CMP-PARSER'" in broken_text and "technical.containers" in broken_text
    assert "container 'CMP-PARSER'" in broken_text and "container" in broken_text


def test_scoped_typer_cli_contract_parity_non_typer_and_positional_add_typer(
    tmp_path: Path, validator: SpecValidator
) -> None:
    """DLT-2026-049: Verify _verify_cli_contract_commands ignores non-Typer Click/argparse CLIs and supports positional add_typer."""
    eidos_dir = tmp_path / "eidos"
    cnts_dir = eidos_dir / "architecture" / "containers"
    ctrs_dir = eidos_dir / "architecture" / "contracts"
    cnts_dir.mkdir(parents=True)
    ctrs_dir.mkdir(parents=True)

    src_cli = tmp_path / "src" / "cli"
    src_cli.mkdir(parents=True)

    # (a) Non-Typer Click CLI file (even with 'app' group and @app.command) -> must pass with zero false positives
    (src_cli / "click_cli.py").write_text(
        "import click\n\n@click.group()\ndef app():\n    pass\n\n@app.command()\ndef click_only_cmd():\n    pass\n",
        encoding="utf-8",
    )

    # (b) Typer CLI file using custom variable name 'cli = Typer()' and positional add_typer(sub, 'subgrp')
    (src_cli / "typer_cli.py").write_text(
        "from typer import Typer\n\n"
        "cli = Typer()\n"
        "sub = Typer()\n"
        "cli.add_typer(sub, 'subgrp')\n\n"
        "@cli.command()\ndef run_job():\n    pass\n\n"
        "@sub.command()\ndef nested_sub_leaf():\n    pass\n",
        encoding="utf-8",
    )

    (cnts_dir / "cli.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CLI\n"
        "title: CLI\n"
        "status: active\n"
        "container_type: cli\n"
        "runtime: Python 3.12\n"
        "source_path: src/cli\n"
        "---\n"
        "# CLI\n",
        encoding="utf-8",
    )

    (ctrs_dir / "click_ctr.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-CLICK-CLI\n"
        "title: Click CLI Contract\n"
        "status: active\n"
        "protocol: cli_args\n"
        "container: CNT-CLI\n"
        "specification_file: src/cli/click_cli.py\n"
        "---\n"
        "# Click CLI Contract\n",
        encoding="utf-8",
    )

    typer_ctr = ctrs_dir / "typer_ctr.md"
    typer_ctr.write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-TYPER-CLI\n"
        "title: Typer CLI Contract\n"
        "status: active\n"
        "protocol: cli_args\n"
        "container: CNT-CLI\n"
        "specification_file: src/cli/typer_cli.py\n"
        "---\n"
        "# Typer CLI Contract\n\n"
        "### `run-job`\nRuns job.\n",
        encoding="utf-8",
    )

    report = validator.validate_directory(eidos_dir)
    broken_text = "\n".join(report.broken_references)
    # Click CLI is ignored (no false positive on click-only-cmd)
    assert "click-only-cmd" not in broken_text
    # Positional add_typer 'subgrp' is detected as undocumented, while nested_sub_leaf is not treated as root command
    assert "subgrp" in broken_text
    assert "nested-sub-leaf" not in broken_text

    # Documenting 'subgrp' makes the report completely clean
    typer_ctr.write_text(
        typer_ctr.read_text(encoding="utf-8") + "\n### `subgrp`\nSubcommand group.\n",
        encoding="utf-8",
    )
    clean_report = validator.validate_directory(eidos_dir)
    assert clean_report.is_clean, f"Expected clean report, got broken refs: {clean_report.broken_references}"


def test_v1_schema_parity_invariants_decisions_contracts_and_delta_refs(
    tmp_path: Path, validator: SpecValidator
) -> None:
    """DLT-2026-073 (# eidos:fixture): Verify container/policy invariants, domain/capability/policy/contract decisions,
    domain owners, contract version, and delta mutations x-eidos-ref."""
    eidos_dir = tmp_path / "eidos"
    cnts_dir = eidos_dir / "architecture" / "containers"
    ctrs_dir = eidos_dir / "architecture" / "contracts"
    pols_dir = eidos_dir / "policies"
    dom_dir = eidos_dir / "domains" / "billing"
    caps_dir = dom_dir / "capabilities"
    deltas_dir = eidos_dir / "deltas"
    for d in (cnts_dir, ctrs_dir, pols_dir, caps_dir, deltas_dir):
        d.mkdir(parents=True)
    (tmp_path / "src" / "billing").mkdir(parents=True)
    (tmp_path / "src" / "billing" / "api.yaml").write_text("openapi: 3.0.0\n", encoding="utf-8")

    # 1. Container with top-level invariants + standalone component invariants
    comps_dir = eidos_dir / "architecture" / "components"
    comps_dir.mkdir(parents=True, exist_ok=True)
    (cnts_dir / "billing.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-BILLING\n"
        "title: Billing Service\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src/billing\n"
        "invariants:\n"
        "  - id: INV-CNT-BILLING-001\n"
        "    rule: Container must remain stateless.\n"
        "    test_binding: tests/test_billing.py::test_stateless\n"
        "---\n"
        "# Billing\n",
        encoding="utf-8",
    )
    (comps_dir / "billing-ledger.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-BILLING-LEDGER\n"
        "title: BillingLedger\n"
        "container: CNT-BILLING\n"
        "status: active\n"
        "source_path: src/billing\n"
        "invariants:\n"
        "  - id: INV-CMP-LEDGER-001\n"
        "    rule: Debits must equal credits.\n"
        "    test_binding: tests/test_billing.py::test_ledger\n"
        "---\n"
        "# BillingLedger\n",
        encoding="utf-8",
    )

    # 2. Policy with invariants + decisions
    (pols_dir / "pol.md").write_text(
        "---\n"
        "type: product/policy\n"
        "id: POL-001-AUDIT\n"
        "title: Audit Policy\n"
        "category: compliance\n"
        "severity: blocking\n"
        "status: active\n"
        "invariants:\n"
        "  - id: INV-POL-AUDIT-001\n"
        "    rule: Audit events are append-only.\n"
        "    test_binding: tests/test_billing.py::test_audit\n"
        "decisions:\n"
        "  - id: DEC-POL-001\n"
        "    title: Immutable Audit Log\n"
        "    decision: Store audit log in append-only table.\n"
        "    rationale: Regulatory compliance.\n"
        "---\n"
        "# Policy\n",
        encoding="utf-8",
    )

    # 3. Domain with ubiquitous_language, owners, and decisions
    (dom_dir / "domain.md").write_text(
        "---\n"
        "type: product/domain\n"
        "id: DOM-BILLING\n"
        "title: Billing Domain\n"
        "status: active\n"
        "classification: core\n"
        "owners:\n"
        "  - FinOps Team\n"
        "decisions:\n"
        "  - id: DEC-DOM-001\n"
        "    title: Exact Decimal Arithmetic\n"
        "    decision: Use fixed-point decimal representation.\n"
        "    rationale: Prevent floating-point rounding drift.\n"
        "---\n"
        "# Domain\n",
        encoding="utf-8",
    )

    # 4. Capability with decisions
    (caps_dir / "invoicing.md").write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-BILLING-001\n"
        "title: Invoicing\n"
        "domain: DOM-BILLING\n"
        "status: active\n"
        "business:\n"
        "  personas: []\n"
        "technical:\n"
        "  containers:\n"
        "    - CNT-BILLING\n"
        "  components:\n"
        "    - CMP-BILLING-LEDGER\n"
        "decisions:\n"
        "  - id: DEC-CAP-001\n"
        "    title: Async Invoice Generation\n"
        "    decision: Generate PDFs asynchronously.\n"
        "    rationale: Keep API latency low.\n"
        "---\n"
        "# Capability\n",
        encoding="utf-8",
    )

    # 5. Contract with version and decisions
    (ctrs_dir / "api.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-BILLING-API\n"
        "title: Billing REST API\n"
        "status: active\n"
        "version: 1.2.0\n"
        "protocol: openapi\n"
        "container: CNT-BILLING\n"
        "specification_file: src/billing/api.yaml\n"
        "decisions:\n"
        "  - id: DEC-CTR-001\n"
        "    title: Cursor Pagination\n"
        "    decision: Use opaque cursor pagination.\n"
        "    rationale: Stable pagination under concurrent inserts.\n"
        "---\n"
        "# Contract\n",
        encoding="utf-8",
    )

    # 6. Proposed SpecDelta with vcs.base_commit and a missing target reference on modify
    (deltas_dir / "dlt-test.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-001\n"
        "title: Billing Update\n"
        "status: proposed\n"
        "vcs:\n"
        "  branch: feat/billing\n"
        "  base_commit: abc1234\n"
        "intent:\n"
        "  kind: feature\n"
        "  motivation: Extend billing\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CMP-BILLING-LEDGER\n"
        "  - operation: modify\n"
        "    target: CMP-MISSING-GHOST\n"
        "---\n"
        "# Delta\n",
        encoding="utf-8",
    )

    report = validator.validate_directory(eidos_dir)
    assert report.schema_errors == {}, f"Unexpected schema errors: {report.schema_errors}"
    broken_text = "\n".join(report.broken_references)
    assert "CMP-MISSING-GHOST" in broken_text

    # 7. Verify strict #/$defs/semver validation rejects non-SemVer strings while accepting pre-release/build metadata
    from eidos.core.spec.parser import _parse_spec_content

    valid_semver_doc = _parse_spec_content(
        ctrs_dir / "semver_ok.md",
        "---\n"
        "type: product/domain\n"
        "id: DOM-SEMVER\n"
        "title: SemVer Domain\n"
        "status: active\n"
        "version: 2.1.0-alpha.1+build.42\n"
        "classification: core\n"
        "---\n"
        "# SemVer Domain\n",
    )
    assert validator.validate_document(valid_semver_doc) == []

    invalid_semver_doc = _parse_spec_content(
        ctrs_dir / "semver_bad.md",
        "---\n"
        "type: product/domain\n"
        "id: DOM-SEMVER-BAD\n"
        "title: Bad SemVer Domain\n"
        "status: active\n"
        "version: v1.2\n"
        "classification: core\n"
        "---\n"
        "# Bad SemVer Domain\n",
    )
    semver_errs = "\n".join(validator.validate_document(invalid_semver_doc))
    assert "v1.2" in semver_errs and "does not match" in semver_errs


def test_schema_cache_collision_free_and_functional_cli_parity(tmp_path: Path, validator: SpecValidator) -> None:
    """DLT-2026-072: Verify product/system.schema.yaml and design/system.schema.yaml do not collide,
    eidos info lists all 16 bundled schemas, and _verify_cli_contract_commands discovers functional
    app.command(...)(fn) and *_commands.register(app) root commands."""
    from typer.testing import CliRunner

    from eidos.cli.main import app
    from eidos.core.spec.models import SpecDocument

    # 1. Both product/system and design/system schemas resolve distinctly even with bare schema_ref
    assert validator._schema_cache["product/system.schema.yaml"]["title"] == "SystemSchema"
    assert validator._schema_cache["design/system.schema.yaml"]["title"] == "DesignSystemSchema"
    prod_doc = SpecDocument(
        file_path=tmp_path / "sys.md",
        frontmatter={},
        body="",
        doc_type="product/system",
        doc_id="SYS-1",
        schema_ref="system.schema.yaml",
    )
    ds_doc = SpecDocument(
        file_path=tmp_path / "ds.md",
        frontmatter={},
        body="",
        doc_type="design/system",
        doc_id="DS-1",
        schema_ref="system.schema.yaml",
    )
    prod_schema = validator.resolve_schema(prod_doc)
    ds_schema = validator.resolve_schema(ds_doc)
    assert prod_schema is not None and prod_schema["title"] == "SystemSchema"
    assert ds_schema is not None and ds_schema["title"] == "DesignSystemSchema"

    # 2. eidos info reports 18 loaded schemas
    res = CliRunner().invoke(app, ["info"])
    assert res.exit_code == 0
    assert "18 loaded" in res.stdout
    assert "product/system.schema.yaml" in res.stdout
    assert "design/system.schema.yaml" in res.stdout

    # 3. Functional app.command(...)(fn) and sibling register(app) commands are discovered
    eidos_dir = tmp_path / "eidos"
    cnts_dir = eidos_dir / "architecture" / "containers"
    ctrs_dir = eidos_dir / "architecture" / "contracts"
    src_cli = tmp_path / "src" / "cli"
    for d in (cnts_dir, ctrs_dir, src_cli):
        d.mkdir(parents=True)

    (src_cli / "extra_command.py").write_text(
        "import typer\n"
        "def extra_cmd():\n    pass\n"
        "def register(app: typer.Typer) -> None:\n"
        "    app.command('delegated-cmd')(extra_cmd)\n",
        encoding="utf-8",
    )
    (src_cli / "main.py").write_text(
        "import typer\n"
        "from . import extra_command\n"
        "app = typer.Typer()\n"
        "def info():\n    pass\n"
        "app.command()(info)\n"
        "extra_command.register(app)\n",
        encoding="utf-8",
    )

    (cnts_dir / "cli.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CLI\n"
        "title: CLI\n"
        "status: active\n"
        "container_type: cli\n"
        "runtime: Python 3.12\n"
        "source_path: src/cli\n"
        "---\n"
        "# CLI\n",
        encoding="utf-8",
    )
    ctr_file = ctrs_dir / "cli.md"
    ctr_file.write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-CLI\n"
        "title: CLI Contract\n"
        "status: active\n"
        "protocol: cli_args\n"
        "container: CNT-CLI\n"
        "specification_file: src/cli/main.py\n"
        "---\n"
        "# CLI Contract\n\n"
        "### `info`\n",
        encoding="utf-8",
    )

    rep = validator.validate_directory(eidos_dir)
    broken_text = "\n".join(rep.broken_references)
    assert "info" not in broken_text
    assert "delegated-cmd" in broken_text

    ctr_file.write_text(ctr_file.read_text(encoding="utf-8") + "\n### `delegated-cmd`\n", encoding="utf-8")
    assert validator.validate_directory(eidos_dir).is_clean


def test_pluggable_contract_protocol_verifier_registry(tmp_path: Path, validator: SpecValidator) -> None:
    """DLT-2026-056: Verify _CONTRACT_PROTOCOL_VERIFIERS checks python_protocol, rest_openapi,
    json_schema, grpc_proto, and graphql contracts against their specification_file."""
    eidos_dir = tmp_path / "eidos"
    cnts_dir = eidos_dir / "architecture" / "containers"
    ctrs_dir = eidos_dir / "architecture" / "contracts"
    src_dir = tmp_path / "src" / "api"
    for d in (cnts_dir, ctrs_dir, src_dir):
        d.mkdir(parents=True)

    (cnts_dir / "api.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-API\n"
        "title: API\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src/api\n"
        "---\n"
        "# API\n",
        encoding="utf-8",
    )

    # 1. python_protocol
    (src_dir / "ports.py").write_text(
        "from typing import Protocol\n"
        "class PaymentGateway(Protocol):\n"
        "    def charge_card(self, amount: int) -> bool: ...\n",
        encoding="utf-8",
    )
    (ctrs_dir / "py_proto.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-PY-PROTO\n"
        "title: Payment Gateway Protocol\n"
        "protocol: python_protocol\n"
        "container: CNT-API\n"
        "specification_file: src/api/ports.py\n"
        "---\n"
        "# PaymentGateway\n",
        encoding="utf-8",
    )

    # 2. rest_openapi
    (src_dir / "openapi.yaml").write_text(
        "openapi: 3.0.0\npaths:\n  /v1/charges:\n    post: {}\n",
        encoding="utf-8",
    )
    (ctrs_dir / "openapi.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-OPENAPI\n"
        "title: Charges REST API\n"
        "protocol: openapi\n"
        "container: CNT-API\n"
        "specification_file: src/api/openapi.yaml\n"
        "---\n"
        "# Charges REST API\n",
        encoding="utf-8",
    )

    # 3. json_schema
    (src_dir / "event.schema.json").write_text(
        '{"type": "object", "required": ["invoice_id"], "properties": {"invoice_id": {"type": "string"}}}',
        encoding="utf-8",
    )
    (ctrs_dir / "json_schema.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-JSON-SCHEMA\n"
        "title: Invoice Event Schema\n"
        "protocol: json_schema\n"
        "container: CNT-API\n"
        "specification_file: src/api/event.schema.json\n"
        "---\n"
        "# Invoice Event Schema\n",
        encoding="utf-8",
    )

    # 4. grpc_proto
    (src_dir / "ledger.proto").write_text(
        'syntax = "proto3";\nservice LedgerService {\n  rpc RecordEntry (EntryReq) returns (EntryResp);\n}\n',
        encoding="utf-8",
    )
    (ctrs_dir / "grpc.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-GRPC\n"
        "title: Ledger gRPC\n"
        "protocol: protobuf\n"
        "container: CNT-API\n"
        "specification_file: src/api/ledger.proto\n"
        "---\n"
        "# LedgerService\n",
        encoding="utf-8",
    )

    # 5. graphql
    (src_dir / "schema.graphql").write_text(
        "type Query {\n  fetchInvoice(id: ID!): Invoice\n}\n",
        encoding="utf-8",
    )
    (ctrs_dir / "graphql.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-GRAPHQL\n"
        "title: GraphQL Schema\n"
        "protocol: graphql\n"
        "container: CNT-API\n"
        "specification_file: src/api/schema.graphql\n"
        "---\n"
        "# GraphQL Schema\n",
        encoding="utf-8",
    )

    report = validator.validate_directory(eidos_dir)
    broken_text = "\n".join(report.broken_references)
    assert "charge_card" in broken_text
    assert "/v1/charges" in broken_text
    assert "invoice_id" in broken_text
    assert "RecordEntry" in broken_text
    assert "fetchInvoice" in broken_text


def test_dlt_2026_082_bidirectional_contract_parity_and_multi_framework_cli(tmp_path):
    """Verify DLT-2026-082: bidirectional contract parity detects phantom/deleted operations in CTR-* specs and extracts Click/argparse/sub-Typer CLI commands."""
    validator = SpecValidator()
    eidos_dir = tmp_path / "eidos"
    cnts_dir = eidos_dir / "architecture" / "containers"
    ctrs_dir = eidos_dir / "architecture" / "contracts"
    cnts_dir.mkdir(parents=True)
    ctrs_dir.mkdir(parents=True)
    src_dir = tmp_path / "src" / "svc"
    src_dir.mkdir(parents=True)

    (cnts_dir / "svc.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-SVC\n"
        "title: Service\n"
        "container_type: backend_service\n"
        "runtime: Python 3.12\n"
        "source_path: src/svc\n"
        "---\n"
        "# Service\n",
        encoding="utf-8",
    )

    # 1. Typer CLI with sub-app and phantom documented command + phantom subcommand
    (src_dir / "cli.py").write_text(
        "import typer\n"
        "app = typer.Typer()\n"
        "db_app = typer.Typer()\n"
        "app.add_typer(db_app, name='db')\n\n"
        "@app.command()\n"
        "def serve():\n"
        "    pass\n\n"
        "@db_app.command()\n"
        "def migrate():\n"
        "    pass\n",
        encoding="utf-8",
    )
    (ctrs_dir / "cli.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-CLI\n"
        "title: CLI Contract\n"
        "protocol: cli_args\n"
        "container: CNT-SVC\n"
        "specification_file: src/svc/cli.py\n"
        "---\n"
        "# CLI Contract\n\n"
        "### `mybin serve`\nServes app.\n\n"
        "### `mybin removed-legacy-cmd`\nDeleted command still in spec.\n\n"
        "### `mybin db`\n"
        "* **Sub-commands**:\n"
        "  - `migrate`: Runs migrations.\n"
        "  - `phantom-rollback`: Deleted subcommand.\n",
        encoding="utf-8",
    )

    # 2. Click CLI and argparse CLI extraction
    (src_dir / "click_app.py").write_text(
        "import click\n\n@click.group()\ndef cli():\n    pass\n\n@cli.command()\ndef sync_users():\n    pass\n",
        encoding="utf-8",
    )
    (ctrs_dir / "click_ctr.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-CLICK\n"
        "title: Click Contract\n"
        "protocol: cli_args\n"
        "container: CNT-SVC\n"
        "specification_file: src/svc/click_app.py\n"
        "---\n"
        "# Click Contract\n\n"
        "### `phantom-click-cmd`\n",
        encoding="utf-8",
    )

    (src_dir / "arg_app.py").write_text(
        "import argparse\n"
        "parser = argparse.ArgumentParser()\n"
        "sub = parser.add_subparsers()\n"
        "sub.add_parser('export-report')\n",
        encoding="utf-8",
    )
    (ctrs_dir / "arg_ctr.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-ARG\n"
        "title: Argparse Contract\n"
        "protocol: cli_args\n"
        "container: CNT-SVC\n"
        "specification_file: src/svc/arg_app.py\n"
        "---\n"
        "# Argparse Contract\n\n"
        "### `old-arg-cmd`\n",
        encoding="utf-8",
    )

    # 3. Bidirectional OpenAPI, gRPC, GraphQL, and Python Protocol phantom operations
    (src_dir / "openapi.yaml").write_text(
        "openapi: 3.0.0\npaths:\n  /v1/users:\n    get: {}\n",
        encoding="utf-8",
    )
    (ctrs_dir / "openapi.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-OA\n"
        "title: OpenAPI Contract\n"
        "protocol: openapi\n"
        "container: CNT-SVC\n"
        "specification_file: src/svc/openapi.yaml\n"
        "---\n"
        "# OpenAPI\n\n"
        "Exposes `GET /v1/users` and `DELETE /v1/legacy-orders`.\n",
        encoding="utf-8",
    )

    (src_dir / "svc.proto").write_text(
        'syntax = "proto3";\nservice Billing {\n  rpc Charge (Req) returns (Resp);\n}\n',
        encoding="utf-8",
    )
    (ctrs_dir / "grpc.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-GRPC\n"
        "title: gRPC Contract\n"
        "protocol: protobuf\n"
        "container: CNT-SVC\n"
        "specification_file: src/svc/svc.proto\n"
        "---\n"
        "# Billing\n\n"
        "Defines `service Billing`, `rpc Charge`, and `rpc RefundDeleted`.\n",
        encoding="utf-8",
    )

    (src_dir / "schema.graphql").write_text(
        "type Query {\n  activeUser(id: ID!): User\n}\n",
        encoding="utf-8",
    )
    (ctrs_dir / "graphql.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-GQL\n"
        "title: GraphQL Contract\n"
        "protocol: graphql\n"
        "container: CNT-SVC\n"
        "specification_file: src/svc/schema.graphql\n"
        "---\n"
        "# GraphQL\n\n"
        "Operations: `activeUser(id: ID!)` and `deletedMutation(id: ID!)`.\n",
        encoding="utf-8",
    )

    (src_dir / "ports.py").write_text(
        "from typing import Protocol\n\nclass StoragePort(Protocol):\n    def save_blob(self, key: str) -> bool: ...\n",
        encoding="utf-8",
    )
    (ctrs_dir / "proto.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-PROTO\n"
        "title: Storage Protocol\n"
        "protocol: python_protocol\n"
        "container: CNT-SVC\n"
        "specification_file: src/svc/ports.py\n"
        "---\n"
        "# StoragePort\n\n"
        "Methods: `save_blob(key: str)` and `purge_deleted_blob(key: str)`.\n",
        encoding="utf-8",
    )

    report = validator.validate_directory(eidos_dir)
    broken = "\n".join(report.broken_references)
    assert "removed-legacy-cmd" in broken
    assert "db phantom-rollback" in broken
    assert "sync-users" in broken
    assert "phantom-click-cmd" in broken
    assert "export-report" in broken
    assert "old-arg-cmd" in broken
    assert "/v1/legacy-orders" in broken
    assert "RefundDeleted" in broken
    assert "deletedMutation" in broken
    assert "purge_deleted_blob" in broken


# eidos:fixture
def test_group_b_regressions_b1_through_b8(tmp_path: Path, validator: SpecValidator) -> None:
    """Regression suite for Group B bugs (B1 through B8)."""  # eidos:fixture

    from eidos.core.index.graph.storage import clone_spec_document, get_cached_spec_document
    from eidos.core.spec.parser import _parse_spec_content, parse_spec_file
    from eidos.core.workspace.project import (
        extract_entity_paths,
        get_tracked_files,
        match_path_pattern,
    )

    # --- B1: clone_spec_document _model isolation ---
    doc_omitted = _parse_spec_content(
        tmp_path / "omitted.md",
        "---\ntype: product/domain\nid: DOM-B1\ntitle: Domain B1\n---\n# Domain B1\n",
    )
    assert doc_omitted.model.status is None

    cloned_doc = clone_spec_document(doc_omitted)
    assert cloned_doc._model is None
    cloned_doc.frontmatter["status"] = "deprecated"
    assert cloned_doc.model.status == "deprecated"
    assert doc_omitted.model.status is None

    # --- B4: is_root_system parent directory check ---
    # 1) Repo cloned under a path containing 'design' -> eidos/system.md is still root system
    design_clone_sys = tmp_path / "design" / "my_repo" / "eidos" / "system.md"
    design_clone_sys.parent.mkdir(parents=True, exist_ok=True)
    design_clone_sys.write_text("", encoding="utf-8")
    parsed_root_sys = parse_spec_file(design_clone_sys)
    assert parsed_root_sys.doc_id == "SYS-UNINITIALIZED"
    assert parsed_root_sys.errors == []
    cached_root_sys, _, _ = get_cached_spec_document(design_clone_sys)
    assert cached_root_sys is not None and cached_root_sys.doc_id == "SYS-UNINITIALIZED"

    # 2) Empty system.md inside eidos/domains/ is NOT root system
    dom_sys = tmp_path / "design" / "my_repo" / "eidos" / "domains" / "system.md"
    dom_sys.parent.mkdir(parents=True, exist_ok=True)
    dom_sys.write_text("", encoding="utf-8")
    parsed_dom_sys = parse_spec_file(dom_sys)
    assert parsed_dom_sys.doc_type == "unknown"
    assert parsed_dom_sys.errors != []
    cached_dom_sys, _, _ = get_cached_spec_document(dom_sys)
    assert cached_dom_sys is not None and cached_dom_sys.doc_type == "unknown" and cached_dom_sys.errors != []

    # --- B6: resolve_schema disambiguates schemas/v1/system.schema.yaml for design/system & deduplicates validate_document ---
    ds_ambig = _parse_spec_content(
        tmp_path / "ds_ambig.md",
        "---\n"
        "type: design/system\n"
        "id: DS-AMBIG\n"
        "title: Ambiguous Schema Design System\n"
        "status: active\n"
        "tokens:\n"
        "  spec_format: w3c_design_tokens\n"
        "  manifest: tokens.json\n"
        "---\n# DS\n",
    )
    resolved_ds_schema = validator.resolve_schema(ds_ambig)
    assert resolved_ds_schema is not None
    assert resolved_ds_schema.get("properties", {}).get("type", {}).get("const") == "design/system"
    assert validator.validate_document(ds_ambig) == []

    # Calling validate_document twice on an invalid doc does not duplicate errors
    bad_doc = _parse_spec_content(
        tmp_path / "bad_dup.md",
        "---\ntype: product/domain\nid: INVALID-ID\n---\n# Bad\n",
    )
    errs_first = list(validator.validate_document(bad_doc))
    errs_second = list(validator.validate_document(bad_doc))
    assert errs_first == errs_second

    # --- B2, B3, B5, B7: End-to-end directory validation ---
    ws = tmp_path / "ws_group_b"
    eidos_dir = ws / "eidos"
    cnts_dir = eidos_dir / "architecture" / "containers"
    ctrs_dir = eidos_dir / "architecture" / "contracts"
    pols_dir = eidos_dir / "policies"
    deltas_dir = eidos_dir / "deltas"
    uic_dir = eidos_dir / "design" / "systems" / "main" / "components"
    src_dir = ws / "src" / "app"
    tests_dir = ws / "tests"
    for d in (cnts_dir, ctrs_dir, pols_dir, deltas_dir, uic_dir, src_dir, tests_dir):
        d.mkdir(parents=True, exist_ok=True)

    (tests_dir / "test_app.py").write_text("def test_valid():\n    assert True\n", encoding="utf-8")
    (src_dir / "__init__.py").write_text("", encoding="utf-8")

    (cnts_dir / "app.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-APP\n"
        "title: App\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src/app\n"
        "---\n# App\n",
        encoding="utf-8",
    )

    # B2: JSON Schema with required: true (boolean instead of list)
    (src_dir / "bool_req.schema.json").write_text(
        '{"type": "object", "required": true, "properties": {"order_id": {"type": "string"}}}',
        encoding="utf-8",
    )
    (ctrs_dir / "js_bool.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-JS-BOOL\n"
        "title: JSON Schema Bool Required\n"
        "protocol: json_schema\n"
        "container: CNT-APP\n"
        "specification_file: src/app/bool_req.schema.json\n"
        "---\n# JSON Schema\n\nDocuments `order_id`.\n",
        encoding="utf-8",
    )

    # B3: test_binding with missing symbol + trailing '::' with empty symbol
    (pols_dir / "pol_b3.md").write_text(
        "---\n"
        "type: product/policy\n"
        "id: POL-B3\n"
        "title: Policy B3\n"
        "category: quality\n"
        "severity: blocking\n"
        "invariants:\n"
        "  - id: INV-B3-TRAILING\n"  # eidos:fixture
        "    rule: Trailing colons.\n"
        '    test_binding: "tests/test_app.py::"\n'
        "  - id: INV-B3-VERIF\n"  # eidos:fixture
        "    rule: Missing symbol in test_binding.\n"
        '    test_binding: "tests/test_app.py::test_nonexistent_verif"\n'
        "---\n# Policy B3\n",
        encoding="utf-8",
    )

    # B5: Delta with non-existent .md paths in tombstone, expect, and remove/add mutations
    (deltas_dir / "dlt_b5.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-888\n"
        "title: Delta B5\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: refactor\n"
        "  motivation: Test B5 dict reference exemptions.\n"
        "tombstone:\n"
        "  removed_files:\n"
        "    - eidos/domains/deleted_legacy.md\n"
        "mutations:\n"
        "  - operation: remove\n"
        "    target: CMP-OLD\n"
        "    details: Removes eidos/architecture/components/removed_comp.md\n"
        "    expect:\n"
        "      frontmatter:\n"
        "        ref: eidos/architecture/components/removed_comp.md\n"
        "---\n# Delta B5\n",
        encoding="utf-8",
    )

    # B7: Python Protocol with duplicate method across classes, prose backticks `O(1)` / `len(x)`, and // comments
    (src_dir / "proto_b7.py").write_text(
        "from typing import Protocol\n\n"
        "class ReaderA(Protocol):\n"
        "    def read_chunk(self, size: int) -> bytes: ...\n"
        "    def missing_once(self) -> None: ...\n\n"
        "class ReaderB(Protocol):\n"
        "    def read_chunk(self, size: int) -> bytes: ...\n"
        "    def missing_once(self) -> None: ...\n",
        encoding="utf-8",
    )
    (ctrs_dir / "proto_b7.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-PROTO-B7\n"
        "title: Protocol B7\n"
        "protocol: python_protocol\n"
        "container: CNT-APP\n"
        "specification_file: src/app/proto_b7.py\n"
        "---\n# Protocol B7\n\n"
        "Provides `ReaderA` and `ReaderB` with `read_chunk(size: int)` in `O(1)` time for `len(x)` bytes.\n"
        "<!-- `def commented_out_phantom(self)` -->\n"
        "Also documents `def undocumented_proto_fn(self)`.\n",
        encoding="utf-8",
    )

    # B7: GraphQL with prose backticks `O(1)` and `helper(x)` vs real operation
    (src_dir / "schema_b7.graphql").write_text(
        "type Query {\n  getItem(id: ID!): Item\n}\ntype Mutation {\n  getItem(id: ID!): Item\n}\n",
        encoding="utf-8",
    )
    (ctrs_dir / "gql_b7.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-GQL-B7\n"
        "title: GraphQL B7\n"
        "protocol: graphql\n"
        "container: CNT-APP\n"
        "specification_file: src/app/schema_b7.graphql\n"
        "---\n# GraphQL B7\n\n"
        "Runs `getItem(id: ID!)` in `O(1)` complexity using `helper(x)`.\n",
        encoding="utf-8",
    )

    # B7: Typer CLI with constructor name=..., unnamed mounted sub-app, and async def command
    (src_dir / "typer_b7.py").write_text(
        "import typer\n"
        "app = typer.Typer()\n"
        "users_app = typer.Typer(name='users')\n"
        "flat_app = typer.Typer()\n"
        "app.add_typer(users_app)\n"
        "app.add_typer(flat_app)\n\n"
        "@users_app.command()\n"
        "async def list_users():\n"
        "    pass\n\n"
        "@flat_app.command()\n"
        "async def ping():\n"
        "    pass\n",
        encoding="utf-8",
    )
    (ctrs_dir / "typer_b7.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-TYPER-B7\n"
        "title: Typer B7\n"
        "protocol: cli_args\n"
        "container: CNT-APP\n"
        "specification_file: src/app/typer_b7.py\n"
        "---\n# Typer B7\n\n"
        "### `ping`\nPings server.\n\n"
        "### `users`\n"
        "* **Sub-commands**:\n"
        "  - `list-users`: Lists users.\n",
        encoding="utf-8",
    )

    # B7: Click CLI with @<group>.group() and <group>.add_command(...)
    (src_dir / "click_b7.py").write_text(
        "import click\n\n"
        "@click.group()\n"
        "def cli():\n"
        "    pass\n\n"
        "@cli.group()\n"
        "def cache():\n"
        "    pass\n\n"
        "@cache.command()\n"
        "def clear_cache():\n"
        "    pass\n\n"
        "@click.command()\n"
        "def doctor_check():\n"
        "    pass\n\n"
        "cli.add_command(doctor_check, name='doctor')\n",
        encoding="utf-8",
    )
    (ctrs_dir / "click_b7.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-CLICK-B7\n"
        "title: Click B7\n"
        "protocol: cli_args\n"
        "container: CNT-APP\n"
        "specification_file: src/app/click_b7.py\n"
        "---\n# Click B7\n\n"
        "### `cache`\n"
        "* **Sub-commands**:\n"
        "  - `clear-cache`: Clears cache.\n\n"
        "### `doctor`\nRuns doctor.\n",
        encoding="utf-8",
    )

    rep_b = validator.validate_directory(eidos_dir)
    broken_b = rep_b.broken_references
    broken_b_text = "\n".join(broken_b)

    # B2: no crash, and order_id is documented
    assert "bool_req.schema.json" not in broken_b_text
    # B3: trailing '::' and missing symbol caught
    assert "Malformed test_binding 'tests/test_app.py::' (empty symbol after '::')" in broken_b_text
    assert "test_nonexistent_verif" in broken_b_text
    # B5: deleted_legacy.md and removed_comp.md are NOT flagged
    assert "deleted_legacy.md" not in broken_b_text
    assert "removed_comp.md" not in broken_b_text
    # B7: Python protocol deduplicated missing_once (exactly 1 error), caught undocumented_proto_fn, ignored O(1)/len(x)/commented_out_phantom
    assert sum(1 for r in broken_b if "missing_once" in r) == 1
    assert "undocumented_proto_fn" in broken_b_text
    assert "commented_out_phantom" not in broken_b_text
    assert "'O'" not in broken_b_text and "'len'" not in broken_b_text and "'helper'" not in broken_b_text
    # B7: GraphQL, Typer, and Click contracts are completely clean
    assert "CTR-GQL-B7" not in broken_b_text
    assert "CTR-TYPER-B7" not in broken_b_text
    assert "CTR-CLICK-B7" not in broken_b_text

    # --- B8: match_path_pattern, get_tracked_files, and extract_entity_paths ---
    target_file = "src/eidos/core/spec/validator.py"
    score_specific_dir = match_path_pattern(target_file, "src/eidos/core/spec")
    score_broad_glob_all = match_path_pattern(target_file, "src/**/*")
    score_broad_glob_py = match_path_pattern(target_file, "src/**/*.py")
    assert score_specific_dir > score_broad_glob_py > score_broad_glob_all > 0
    assert 0 < match_path_pattern("setup.py", "*.py") < 500
    assert 0 < match_path_pattern("app.py", "a*.py") < 500

    extracted_paths = extract_entity_paths(
        {
            "source_path": ["src/core", "N/A", "src/owned", "NONE", "TBD"],
            "specification_file": "N/A",
        }
    )
    assert extracted_paths == [
        "src/core",
        "src/owned",
    ]

    git_b8 = tmp_path / "git_b8"
    (git_b8 / "src").mkdir(parents=True)
    (git_b8 / "eidos" / ".cache").mkdir(parents=True)
    (git_b8 / "src" / "main.py").write_text("x = 1\n", encoding="utf-8")
    (git_b8 / "eidos" / ".cache" / "index.db").write_text("sqlite", encoding="utf-8")
    init_git_repo(git_b8)
    tracked_b8 = get_tracked_files(git_b8, include_untracked=True)
    assert tracked_b8 == ["src/main.py"]


def test_deep_audit_group_b_b1_through_b10(tmp_path):
    """Verify deep audit Group B fixes (B1 through B10)."""  # eidos:fixture
    import orjson

    from eidos.core.spec.models import FrontmatterModel
    from eidos.core.spec.parser import parse_spec_file
    from eidos.core.spec.validator import SpecValidator
    from eidos.core.workspace.project import resolve_spec_and_repo_roots

    validator = SpecValidator()

    # --- B10: FrontmatterModel attribute defaults ---
    fm_min = FrontmatterModel.model_validate({"id": "POL-MIN", "type": "product/policy", "schema": None})
    assert fm_min.model_extra is not None and fm_min.model_extra["schema"] is None
    assert fm_min.id == "POL-MIN"
    assert fm_min.title is None
    assert fm_min.invariants == []
    assert fm_min.mutations == []
    assert fm_min.decisions == []

    # --- B1: Nested design system.md is not classified as root product/system ---
    repo = tmp_path / "repo_b"
    eidos_dir = repo / "eidos"
    ds_brand_dir = eidos_dir / "design" / "systems" / "brand"
    ds_brand_dir.mkdir(parents=True)
    (eidos_dir / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-B\ntitle: System B\narchetypes: [service]\n---\n# System B\n",
        encoding="utf-8",
    )
    empty_ds_sys = ds_brand_dir / "system.md"
    empty_ds_sys.write_text("", encoding="utf-8")
    parsed_empty_ds = parse_spec_file(empty_ds_sys)
    assert parsed_empty_ds.doc_type == "unknown"
    spec_root, _ = resolve_spec_and_repo_roots(ds_brand_dir, empty_ds_sys)
    assert spec_root == eidos_dir.resolve()
    empty_ds_sys.unlink()

    # --- B5: _strip_markdown_comments strips multi-line and empty HTML comments ---
    commented_body = "<!--   \n### `ghost-cmd`\n-->  \n<!---->\n### `real-cmd`\n"
    stripped_body = SpecValidator._strip_markdown_comments(commented_body)
    assert "ghost-cmd" not in stripped_body
    assert "real-cmd" in stripped_body

    # --- B2, B3, B4: Cyclic Typer add_typer, Click sub-group add_command, and CLI section bounds / multi-token subcommands ---
    src_dir = repo / "src" / "app"
    tests_dir = repo / "tests"
    cnt_dir = eidos_dir / "architecture" / "containers"
    ctrs_dir = eidos_dir / "architecture" / "contracts"
    dom_dir = eidos_dir / "domains" / "core"
    cap_dir = dom_dir / "capabilities"
    pol_dir = eidos_dir / "policies"
    deltas_dir = eidos_dir / "deltas"
    for d in (src_dir, tests_dir, cnt_dir, ctrs_dir, dom_dir, cap_dir, pol_dir, deltas_dir):
        d.mkdir(parents=True, exist_ok=True)

    (tests_dir / "test_app.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    cmp_dir = eidos_dir / "architecture" / "components"
    cmp_dir.mkdir(parents=True, exist_ok=True)
    (cnt_dir / "app.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-APP\n"
        "title: App Container\n"
        "container_type: service\n"
        "runtime: Python\n"
        "source_path: src/app\n"
        "---\n# App Container\n",
        encoding="utf-8",
    )
    (cmp_dir / "planned.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-PLANNED\n"
        "title: Planned Comp\n"
        "container: CNT-APP\n"
        "status: planned\n"
        "invariants:\n"
        "  - id: INV-PLANNED-SKIP\n"
        "    rule: Planned component invariant\n"
        "    test_binding: tests/test_app.py::test_not_written_yet\n"
        "---\n# Planned Comp\n",
        encoding="utf-8",
    )

    # B2 & B4: Cyclic Typer app with multi-token subcommands (`portal serve`) and subsequent `== Notes` heading
    (src_dir / "typer_cycle.py").write_text(
        "import typer\n"
        "app = typer.Typer()\n"
        "portal_app = typer.Typer(name='portal')\n"
        "app.add_typer(portal_app, name='portal')\n"
        "portal_app.add_typer(app)\n\n"
        "@portal_app.command()\n"
        "def serve():\n"
        "    pass\n",
        encoding="utf-8",
    )
    (ctrs_dir / "typer_cycle.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-TYPER-CYCLE\n"
        "title: Typer Cycle\n"
        "protocol: cli_args\n"
        "container: CNT-APP\n"
        "specification_file: src/app/typer_cycle.py\n"
        "---\n# Typer Cycle\n\n"
        "### `portal`\n"
        "* **Sub-commands**:\n"
        "  - `portal serve`: Starts portal.\n"
        "  - `portal ghost-sub`: Nonexistent subcommand.\n\n"
        "## Implementation Notes\n"
        "- `unrelated-note-token`: Not a subcommand.\n",
        encoding="utf-8",
    )

    # B3: Click sub-group mounted via cli.add_command(sub_grp) with subcommand
    (src_dir / "click_sub.py").write_text(
        "import click\n\n"
        "@click.group()\n"
        "def cli():\n"
        "    pass\n\n"
        "@click.group(name='db')\n"
        "def db_grp():\n"
        "    pass\n\n"
        "cli.add_command(db_grp)\n\n"
        "@db_grp.command()\n"
        "def migrate():\n"
        "    pass\n",
        encoding="utf-8",
    )
    (ctrs_dir / "click_sub.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-CLICK-SUB\n"
        "title: Click Sub\n"
        "protocol: cli_args\n"
        "container: CNT-APP\n"
        "specification_file: src/app/click_sub.py\n"
        "---\n# Click Sub\n\n"
        "### `db`\n"
        "* **Sub-commands**:\n"
        "  - `migrate`: Runs migrations.\n",
        encoding="utf-8",
    )

    # B9: Capability with domain is schema-valid, and contract with component path owner is rejected
    (dom_dir / "domain.md").write_text(
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core\n---\n# Core\n",
        encoding="utf-8",
    )
    cap_pdom = cap_dir / "cap_pdom.md"
    cap_pdom.write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-PDOM\n"
        "title: Parent Domain Capability\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "business:\n"
        "  personas: [PER-DEV]\n"
        "technical:\n"
        "  containers:\n"
        "    - CNT-APP\n"
        "---\n# Parent Domain Capability\n",
        encoding="utf-8",
    )
    cap_doc = parse_spec_file(cap_pdom)
    assert cap_doc.model.domain == "DOM-CORE"
    assert validator.validate_document(cap_doc, root_dir=eidos_dir) == []

    bad_ctr_cmp = ctrs_dir / "bad_cmp_owner.md"
    bad_ctr_cmp.write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-BAD-OWNER\n"
        "title: Bad Owner\n"
        "protocol: openapi\n"
        "container: eidos/architecture/components/cmp-auth.md\n"
        "---\n# Bad Owner\n",
        encoding="utf-8",
    )

    # B6: Delta with .md targets for deprecate (INV) and modify on missing .md
    (deltas_dir / "dlt_b6.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-960\n"
        "title: Delta B6\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: enabler\n"
        "  motivation: Test B6 path invariants\n"
        "mutations:\n"
        "  - operation: deprecate\n"
        "    target: INV-DEPRECATED.md\n"
        "  - operation: modify\n"
        "    target: eidos/architecture/containers/missing_parent.md\n"
        "---\n# Delta B6\n",
        encoding="utf-8",
    )

    # B7: Double colons in test_binding
    (pol_dir / "pol_b7.md").write_text(
        "---\n"
        "type: product/policy\n"
        "id: POL-B7\n"
        "title: Policy B7\n"
        "category: quality\n"
        "severity: blocking\n"
        "invariants:\n"
        "  - id: INV-B7-DBL\n"
        "    rule: Double colons\n"
        "    test_binding: tests/test_app.py::::test_ok\n"
        "---\n# Policy B7\n",
        encoding="utf-8",
    )

    # B8: Root-level scalar in W3C DTCG tokens.json and cyclic DS-* inheritance deduplication
    ds_a_dir = eidos_dir / "design" / "systems" / "dsa"
    ds_b_dir = eidos_dir / "design" / "systems" / "dsb"
    ds_a_dir.mkdir(parents=True, exist_ok=True)
    ds_b_dir.mkdir(parents=True, exist_ok=True)
    (ds_a_dir / "tokens.json").write_bytes(
        orjson.dumps(
            {
                "root_scalar_bad": "#123456",
                "color": {"primary": {"$value": "#000000", "$type": "color"}},
            }
        )
    )
    (ds_a_dir / "system.md").write_text(
        "---\n"
        "type: design/system\n"
        "id: DS-A\n"
        "title: Design A\n"
        "status: active\n"
        "extends: DS-B\n"
        "tokens:\n"
        "  manifest: tokens.json\n"
        "  spec_format: w3c_design_tokens\n"
        "---\n# Design A\n",
        encoding="utf-8",
    )
    (ds_b_dir / "system.md").write_text(
        "---\ntype: design/system\nid: DS-B\ntitle: Design B\nstatus: draft\nextends: DS-A\n---\n# Design B\n",
        encoding="utf-8",
    )

    rep = validator.validate_directory(eidos_dir)
    broken_text = "\n".join(rep.broken_references)
    schema_err_text = "\n".join(msg for msgs in rep.schema_errors.values() for msg in msgs)

    # B2 & B4: portal serve accepted, portal ghost-sub flagged, unrelated-note-token after == Heading ignored
    assert "portal serve" not in broken_text
    assert "portal ghost-sub" in broken_text
    assert "unrelated-note-token" not in broken_text
    # B3: Click subcommand migrate under db accepted cleanly
    assert "CTR-CLICK-SUB" not in broken_text
    # B6: .md path invariants and broken target reference caught
    assert "operation 'deprecate' is not supported for INV-* targets" in schema_err_text
    assert "cannot locate 'eidos/architecture/containers/missing_parent.md'" in broken_text
    # B7: Double colons caught, and planned inline component invariant skipped
    assert "Malformed test_binding 'tests/test_app.py::::test_ok'" in broken_text
    assert "INV-PLANNED-SKIP" not in broken_text
    # B8: Root scalar token caught, and circular DS-A <-> DS-B reported once
    assert "token 'root_scalar_bad' is missing required '$value' property" in broken_text
    assert sum(1 for r in rep.broken_references if "Circular design system inheritance" in r) == 1
    # B9: Contract with component path owner flagged by INV-INTERFACE-BOUNDARY-GOVERNANCE
    assert "Contract 'CTR-BAD-OWNER' specifies in-process component" in schema_err_text


def test_dlt_2026_114_cli_contract_positional_placeholder_alignment(tmp_path: Path, validator: SpecValidator) -> None:
    """Verify DLT-2026-114-RESOLVE-SYMBOLS-0327: SpecValidator._verify_cli_contract_commands
    flags positional argument count mismatch and placeholder-to-parameter/metavar misalignment."""
    repo_root = tmp_path / "cli_pos_repo"
    eidos_dir = repo_root / "eidos"
    cnts_dir = eidos_dir / "architecture" / "containers"
    ctrs_dir = eidos_dir / "architecture" / "contracts"
    cnts_dir.mkdir(parents=True)
    ctrs_dir.mkdir(parents=True)
    src_dir = repo_root / "src" / "cli"
    src_dir.mkdir(parents=True)

    (src_dir / "main.py").write_text(
        "import typer\n\n"
        "app = typer.Typer()\n"
        "index_app = typer.Typer(name='index')\n"
        "app.add_typer(index_app, name='index')\n\n"
        "@index_app.command('blast-radius')\n"
        "def blast_radius_cmd(entity_id: str = typer.Argument(...)):\n"
        "    pass\n",
        encoding="utf-8",
    )
    (cnts_dir / "cli.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CLI\n"
        "title: CLI Container\n"
        "status: active\n"
        "container_type: cli\n"
        "runtime: Python 3.12\n"
        "source_path: src/cli\n"
        "---\n# CLI\n",
        encoding="utf-8",
    )
    ctr_path = ctrs_dir / "cli.md"
    ctr_path.write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-CLI\n"
        "title: CLI Contract\n"
        "status: active\n"
        "protocol: cli_args\n"
        "container: CNT-CLI\n"
        "specification_file: src/cli/main.py\n"
        "---\n# CLI Contract\n\n"
        "### `eidos index`\n"
        "* **Sub-commands**:\n"
        "  - `blast-radius <symbol_or_path>`: Computes blast radius.\n",
        encoding="utf-8",
    )

    rep_mismatch = validator.validate_directory(eidos_dir)
    assert not rep_mismatch.is_clean
    assert any("symbol_or_path" in r and "entity_id" in r for r in rep_mismatch.broken_references)

    # Aligning the parameter name in main.py (plus Annotated[..., typer.Argument(...)] and 3-level nested subcommands) resolves drift
    (src_dir / "main.py").write_text(
        "from typing import Annotated\n"
        "import typer\n\n"
        "app = typer.Typer()\n"
        "index_app = typer.Typer(name='index')\n"
        "semantic_app = typer.Typer(name='semantic')\n"
        "index_app.add_typer(semantic_app, name='semantic')\n"
        "app.add_typer(index_app, name='index')\n\n"
        "@index_app.command('blast-radius')\n"
        "def blast_radius_cmd(symbol_or_path: str = typer.Argument(..., metavar='SYMBOL_OR_PATH')):\n"
        "    pass\n\n"
        "@index_app.command('sync')\n"
        "def index_sync_cmd(target: Annotated[str, typer.Argument()] = 'all'):\n"
        "    pass\n\n"
        "@semantic_app.command('sync')\n"
        "def semantic_sync_cmd(force: bool = typer.Option(False, '--force')):\n"
        "    pass\n",
        encoding="utf-8",
    )
    ctr_path.write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-CLI\n"
        "title: CLI Contract\n"
        "status: active\n"
        "protocol: cli_args\n"
        "container: CNT-CLI\n"
        "specification_file: src/cli/main.py\n"
        "---\n# CLI Contract\n\n"
        "### `eidos index`\n"
        "* **Sub-commands**:\n"
        "  - `eidos index blast-radius <symbol_or_path>`: Computes blast radius.\n"
        "  - `eidos index sync [target]`: Syncs index.\n"
        "  - `eidos index semantic sync [--force]`: Syncs semantic embeddings.\n",
        encoding="utf-8",
    )
    rep_ok = validator.validate_directory(eidos_dir)
    assert rep_ok.is_clean, f"Unexpected errors: {rep_ok.broken_references}"


def test_dlt_135_contract_parity_public_surface_parser_models_and_brace_globs(tmp_path, validator):
    """Verify DLT-2026-135: trailing '---' YAML, graceful UnicodeDecodeError, parent-first path inference, {a,b} brace globs, backtick gRPC & protobuf message/enum parity, OpenAPI route boundaries, '::'/generics/per-class Public Surface, and imported Typer/Click CLI parity (INV-SPEC-VALIDATION, INV-SPEC-GRAPH-INTEGRITY)."""
    from typer.testing import CliRunner

    from eidos.cli.main import app
    from eidos.core.spec.models import infer_entity_type_from_path
    from eidos.core.spec.parser import YamlError, parse_spec_file, safe_load_yaml
    from eidos.core.workspace.project import expand_brace_globs, match_path_pattern

    # 1. Parser: trailing --- / ... allowed; genuine multi-doc rejected; invalid UTF-8 captured in parse_errors
    assert safe_load_yaml("id: POL-001\ntitle: Valid\n---\n") == {"id": "POL-001", "title": "Valid"}
    assert safe_load_yaml("id: POL-001\n...\n") == {"id": "POL-001"}
    with pytest.raises(YamlError, match="multiple documents"):
        safe_load_yaml("a: 1\n---\nb: 2\n")

    bad_utf8 = tmp_path / "corrupt.md"
    bad_utf8.write_bytes(b"\xff\xfe---\nid: POL-BAD\n---\n")
    corrupt_doc = parse_spec_file(bad_utf8)
    assert not corrupt_doc.is_valid
    assert any("Invalid UTF-8 encoding" in err for err in corrupt_doc.parse_errors)

    # 2. Models: canonical parent directories take precedence over stem prefixes (e.g. flow-engine.md)
    assert infer_entity_type_from_path(Path("eidos/architecture/components/flow-engine.md")) == (
        "CMP-",
        "tech/component",
        "CMP-FLOW-ENGINE",
    )
    assert infer_entity_type_from_path(Path("eidos/architecture/containers/scr-worker.md")) == (
        "CNT-",
        "tech/container",
        "CNT-SCR-WORKER",
    )
    assert infer_entity_type_from_path(Path("eidos/architecture/contracts/cap-gateway.md")) == (
        "CTR-",
        "tech/contract",
        "CTR-CAP-GATEWAY",
    )
    assert infer_entity_type_from_path(Path("eidos/design/systems/core/components/dom-card.md")) == (
        "UIC-",
        "design/ui-component",
        "UIC-DOM-CARD",
    )

    # 3. Brace globs in project.py and validator._resolve_source_path
    assert expand_brace_globs("src/{core,cli}/*.{py,ts}") == [
        "src/core/*.py",
        "src/core/*.ts",
        "src/cli/*.py",
        "src/cli/*.ts",
    ]
    assert expand_brace_globs("src/{unclosed/*.py") == ["src/{unclosed/*.py"]
    assert match_path_pattern("src/cli/run.py", "src/{core,cli}/*.py")
    assert not match_path_pattern("src/other/run.py", "src/{core,cli}/*.py")

    # 4. Build workspace testing gRPC, Protobuf, OpenAPI, Public Surface, and CLI sub-apps
    ws = tmp_path / "ws"
    eidos_dir = ws / "eidos"
    cnt_dir = eidos_dir / "architecture" / "containers"
    cmp_dir = eidos_dir / "architecture" / "components"
    ctr_dir = eidos_dir / "architecture" / "contracts"
    for d in (
        cnt_dir,
        cmp_dir,
        ctr_dir,
        ws / "src" / "alpha",
        ws / "src" / "beta",
        ws / "proto",
        ws / "api",
        ws / "cli",
    ):
        d.mkdir(parents=True, exist_ok=True)

    (ws / "src" / "alpha" / "mod.py").write_text(
        "class BaseSvc:\n"
        "    def inherited_op(self):\n"
        "        return 1\n\n"
        "class ClassA(BaseSvc):\n"
        "    def method_a(self):\n"
        "        return 2\n\n"
        "class ClassB:\n"
        "    def method_b(self):\n"
        "        return 3\n\n"
        "def first(items):\n"
        "    return items[0]\n",
        encoding="utf-8",
    )
    (ws / "src" / "beta" / "lib.rs").write_text(
        "pub struct RenderGraph {}\n"
        "impl RenderGraph {\n"
        "    pub fn execute(&self) {}\n"
        "}\n"
        "pub async fn parse<T>(input: T) -> T { input }\n",
        encoding="utf-8",
    )
    (ws / "src" / "beta" / "server.go").write_text(
        "package beta\ntype Server struct{}\nfunc (s *Server) Start() {}\n",
        encoding="utf-8",
    )

    (cnt_dir / "core.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CORE\n"
        "title: Core\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Polyglot\n"
        "source_path: 'src/{alpha,beta}/*'\n"
        "---\n# Core\n",
        encoding="utf-8",
    )

    # Public Surface: valid ::, generics, Go receiver, pub async fn, and inherited method pass; ClassA.method_b and RenderGraph::Missing fail
    cmp_surface = cmp_dir / "surface.md"
    cmp_surface.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-SURFACE\n"
        "title: Surface Component\n"
        "container: CNT-CORE\n"
        "status: active\n"
        "source_path: 'src/{alpha,beta}/*'\n"
        "---\n# Surface\n\n"
        "## Public Surface\n"
        "* `crate::beta::parse<T>(input: T)`\n"
        "* `RenderGraph::execute()`\n"
        "* `RenderGraph::DoesNotExist()`\n"
        "* `func (s *Server) Start()`\n"
        "* `def first[T](items: list[T])`\n"
        "* `ClassA.inherited_op()`\n"
        "* `ClassA.method_b()`\n",
        encoding="utf-8",
    )

    # Protobuf pure message/enum contract + gRPC contract with prose 'service layer' and 'rpc retries'
    (ws / "proto" / "events.proto").write_text(
        'syntax = "proto3";\nmessage UserEvent { string id = 1; }\nenum EventKind { UNKNOWN = 0; }\n',
        encoding="utf-8",
    )
    (ws / "proto" / "svc.proto").write_text(
        'syntax = "proto3";\nservice OrderService {\n  rpc CreateOrder (OrderReq) returns (OrderResp);\n}\n',
        encoding="utf-8",
    )
    ctr_proto = ctr_dir / "events.md"
    ctr_proto.write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-EVENTS-PROTO\n"
        "title: Events Protobuf\n"
        "status: active\n"
        "protocol: protobuf\n"
        "container: CNT-CORE\n"
        "specification_file: proto/events.proto\n"
        "---\n# Events\n\n"
        "Defines `message UserEvent`, `enum EventKind`, and `message GhostEvent`.\n",
        encoding="utf-8",
    )
    ctr_grpc = ctr_dir / "grpc.md"
    ctr_grpc.write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-ORDER-GRPC\n"
        "title: Order gRPC\n"
        "status: active\n"
        "protocol: protobuf\n"
        "container: CNT-CORE\n"
        "specification_file: proto/svc.proto\n"
        "---\n# Order gRPC\n\n"
        "The service layer handles rpc retries for `service OrderService` and `rpc CreateOrder`.\n",
        encoding="utf-8",
    )

    # OpenAPI route boundary: /v2/users must NOT satisfy /users, and `/etc/eidos/config.yaml` must NOT false-fail
    (ws / "api" / "openapi.yaml").write_text(
        "openapi: 3.1.0\npaths:\n  /users:\n    get:\n      summary: Users\n  /v2/users:\n    get:\n      summary: V2 Users\n",
        encoding="utf-8",
    )
    ctr_rest = ctr_dir / "rest.md"
    ctr_rest.write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-REST\n"
        "title: REST API\n"
        "status: active\n"
        "protocol: openapi\n"
        "container: CNT-CORE\n"
        "specification_file: api/openapi.yaml\n"
        "---\n# REST\n\n"
        "Reads `/etc/eidos/config.yaml` and exposes `GET /v2/users` and `POST /v1/ghost`.\n",
        encoding="utf-8",
    )

    # CLI contract: Click with helper import from typer + Typer with imported sibling sub_app
    (ws / "cli" / "click_cli.py").write_text(
        "import click\nfrom typer import BadParameter\n\n"
        "@click.group()\ndef cli(): pass\n\n"
        "@cli.command('serve')\ndef serve_cmd(): pass\n",
        encoding="utf-8",
    )
    (ws / "cli" / "sub_commands.py").write_text(
        "import typer\nsub_app = typer.Typer(name='sub')\n\n@sub_app.command('ping')\ndef ping_cmd(): pass\n",
        encoding="utf-8",
    )
    (ws / "cli" / "extra_sub.py").write_text(
        "import typer\nextra_app = typer.Typer(name='extra')\n\n@extra_app.command('pong')\ndef pong_cmd(): pass\n",
        encoding="utf-8",
    )
    (ws / "cli" / "sibling_cmds.py").write_text(
        "def register(app):\n    @app.command('health')\n    def health_cmd(): pass\n",
        encoding="utf-8",
    )
    (ws / "cli" / "typer_main.py").write_text(
        "import typer\nimport sub_commands\nimport sibling_cmds\nfrom extra_sub import extra_app\n"
        "app = typer.Typer()\napp.add_typer(sub_commands.sub_app, name='sub')\n"
        "app.add_typer(extra_app, name='extra')\nsibling_cmds.register(app)\n",
        encoding="utf-8",
    )
    ctr_click = ctr_dir / "click.md"
    ctr_click.write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-CLICK\n"
        "title: Click CLI\n"
        "status: active\n"
        "protocol: cli_args\n"
        "container: CNT-CORE\n"
        "specification_file: cli/click_cli.py\n"
        "---\n# Click CLI\nDocuments `cli` entrypoint.\n",
        encoding="utf-8",
    )
    ctr_typer = ctr_dir / "typer.md"
    ctr_typer.write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-TYPER\n"
        "title: Typer CLI\n"
        "status: active\n"
        "protocol: cli_args\n"
        "container: CNT-CORE\n"
        "specification_file: cli/typer_main.py\n"
        "---\n# Typer CLI\n\n"
        "### `mycli health`\nHealth check.\n\n"
        "### `mycli extra`\n* **Sub-commands**:\n  - `mycli extra pong`: Pong.\n\n"
        "### `mycli sub`\n* **Sub-commands**:\n  - `mycli sub bogus`: Bogus.\n",
        encoding="utf-8",
    )

    rep = validator.validate_directory(eidos_dir)
    refs_joined = "\n".join(rep.broken_references)
    # Surface checks
    assert "DoesNotExist" in refs_joined
    assert "method_b" in refs_joined
    assert "inherited_op" not in refs_joined
    assert "execute" not in refs_joined
    assert "parse" not in refs_joined
    assert "Start" not in refs_joined
    assert "first" not in refs_joined
    # Protobuf & gRPC checks
    assert "GhostEvent" in refs_joined
    assert "layer" not in refs_joined
    assert "retries" not in refs_joined
    # OpenAPI checks
    assert "OpenAPI path '/users' defined in 'openapi.yaml' is not documented" in refs_joined
    assert "/v1/ghost" in refs_joined
    assert "/etc/eidos/config.yaml" not in refs_joined
    # CLI checks
    assert "CLI command 'serve' defined in 'click_cli.py'" in refs_joined
    assert "CLI subcommand 'sub ping' is not documented" in refs_joined
    assert "documented CLI subcommand 'sub bogus'" in refs_joined

    # Fix all intentional drift items and confirm clean validation
    cmp_surface.write_text(
        cmp_surface.read_text(encoding="utf-8")
        .replace("* `RenderGraph::DoesNotExist()`\n", "")
        .replace("* `ClassA.method_b()`\n", "* `ClassA.method_a()`\n"),
        encoding="utf-8",
    )
    ctr_proto.write_text(
        ctr_proto.read_text(encoding="utf-8").replace(", and `message GhostEvent`", ""),
        encoding="utf-8",
    )
    ctr_rest.write_text(
        ctr_rest.read_text(encoding="utf-8").replace(
            "exposes `GET /v2/users` and `POST /v1/ghost`.",
            "exposes `GET /v2/users`.\n\n| Method | Path |\n| --- | --- |\n| GET | `/users` |\n",
        ),
        encoding="utf-8",
    )
    ctr_click.write_text(
        ctr_click.read_text(encoding="utf-8") + "\n### `cli serve`\nServes requests.\n",
        encoding="utf-8",
    )
    ctr_typer.write_text(
        ctr_typer.read_text(encoding="utf-8").replace("mycli sub bogus", "mycli sub ping"),
        encoding="utf-8",
    )

    rep_fixed = validator.validate_directory(eidos_dir)
    assert rep_fixed.is_clean, f"Expected clean workspace, got: {rep_fixed.broken_references}"
    # Exercise SQLite validation cache hit (mtime match + sha256 match after mtime bump)
    rep_cached = validator.validate_directory(eidos_dir)
    assert rep_cached.is_clean
    import os as _os

    st_now = cmp_surface.stat()
    _os.utime(cmp_surface, ns=(st_now.st_atime_ns, st_now.st_mtime_ns + 1_000_000))
    assert validator.validate_directory(eidos_dir).is_clean

    # Verify `eidos spec show DLT-*` directs callers to `eidos delta show`
    dlt_sample = eidos_dir / "deltas" / "dlt-2026-001-sample.md"
    dlt_sample.parent.mkdir(parents=True, exist_ok=True)
    dlt_sample.write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-001\ntitle: Sample\nstatus: proposed\n"
        "intent:\n  kind: bug\n  motivation: Test redirect.\nmutations:\n  - operation: modify\n    target: CNT-CORE\n---\n# Sample\n",
        encoding="utf-8",
    )
    cli_runner = CliRunner()
    res_spec_dlt = cli_runner.invoke(app, ["spec", "show", "DLT-2026-001", "--path", str(eidos_dir)])
    assert res_spec_dlt.exit_code == 1
    assert "eidos delta show DLT-2026-001" in " ".join(res_spec_dlt.output.split())
    res_spec_path = cli_runner.invoke(app, ["spec", "show", str(dlt_sample), "--path", str(eidos_dir)])
    assert res_spec_path.exit_code == 1
    assert "eidos delta show DLT-2026-001" in " ".join(res_spec_path.output.split())


def test_contract_protocol_schema_and_grpc_proto_parity(tmp_path: Path):
    """Verify INV-CONTRACT-PROTOCOL-SCHEMA-SYNC: strict canonical 17-value protocol enum, conditional custom_protocol, and protobuf parity."""
    from eidos.core.lifecycle.scaffolder import get_spec_schema_info
    from eidos.core.spec.parser import parse_spec_file

    schema_info = get_spec_schema_info("contract")
    assert isinstance(schema_info, dict)
    proto_prop = schema_info["properties"]["protocol"]
    expected_enum = [
        "openapi",
        "rest_http",
        "protobuf",
        "graphql",
        "asyncapi",
        "json_schema",
        "json_rpc_stdio",
        "python_protocol",
        "cli_args",
        "code_interface",
        "wsdl",
        "avro",
        "sql_ddl",
        "trpc",
        "websocket",
        "mcp",
        "other",
    ]
    assert proto_prop["enum"] == expected_enum
    assert "custom_protocol" in schema_info["properties"]
    assert "soap_wcf" not in proto_prop["description"]

    skill_text = (Path(__file__).parent.parent / "skills" / "eidos-spec" / "SKILL.md").read_text(encoding="utf-8")
    glossary_text = (Path(__file__).parent.parent / "docs" / "concepts" / "schema-glossary.md").read_text(
        encoding="utf-8"
    )
    for proto_val in expected_enum:
        assert proto_val in skill_text
        assert proto_val in glossary_text
    assert "custom_protocol" in skill_text
    assert "custom_protocol" in glossary_text
    assert "--client" in skill_text

    # Set up workspace for schema + parity checks
    eidos_dir = tmp_path / "eidos"
    (eidos_dir / "architecture" / "containers").mkdir(parents=True)
    (eidos_dir / "architecture" / "contracts").mkdir(parents=True)
    (tmp_path / "proto").mkdir(parents=True)
    (tmp_path / "proto" / "orders.proto").write_text(
        'syntax = "proto3";\n'
        "service OrderService {\n"
        "  rpc CreateOrder (CreateOrderRequest) returns (CreateOrderResponse);\n"
        "}\n"
        "message CreateOrderRequest { string id = 1; }\n"
        "message CreateOrderResponse { bool ok = 1; }\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "orders.md").write_text(
        "---\ntype: tech/container\nid: CNT-ORDERS\ntitle: Orders\nstatus: active\n"
        "container_type: service\nruntime: Go\nsource_path: proto\n---\n# Orders\n",
        encoding="utf-8",
    )

    validator = SpecValidator()

    # 1. Reject misspelled / legacy alias protocols at schema validation
    for bad_proto in ("grpc", "grpc_proto", "rest_openapi", "http_json", "soap_wcf"):
        bad_file = eidos_dir / "architecture" / "contracts" / "bad.md"
        bad_file.write_text(
            f"---\ntype: tech/contract\nid: CTR-BAD\ntitle: Bad\nstatus: active\n"
            f"protocol: {bad_proto}\ncontainer: CNT-ORDERS\n---\n# Bad\n",
            encoding="utf-8",
        )
        errs = validator.validate_document(parse_spec_file(bad_file))
        assert errs, f"Expected schema error for non-canonical protocol '{bad_proto}'"
    (eidos_dir / "architecture" / "contracts" / "bad.md").unlink()

    # 2. protocol: other requires non-empty custom_protocol; standard protocols forbid custom_protocol
    other_missing = eidos_dir / "architecture" / "contracts" / "other-missing.md"
    other_missing.write_text(
        "---\ntype: tech/contract\nid: CTR-OTHER-MISS\ntitle: Other Missing\nstatus: active\n"
        "protocol: other\ncontainer: CNT-ORDERS\n---\n# Other Missing\n",
        encoding="utf-8",
    )
    assert validator.validate_document(parse_spec_file(other_missing))
    other_missing.unlink()

    std_with_custom = eidos_dir / "architecture" / "contracts" / "std-custom.md"
    std_with_custom.write_text(
        "---\ntype: tech/contract\nid: CTR-STD-CUST\ntitle: Std Custom\nstatus: active\n"
        "protocol: openapi\ncustom_protocol: nats_jetstream\ncontainer: CNT-ORDERS\n---\n# Std Custom\n",
        encoding="utf-8",
    )
    assert validator.validate_document(parse_spec_file(std_with_custom))
    std_with_custom.unlink()

    other_ok = eidos_dir / "architecture" / "contracts" / "other-ok.md"
    other_ok.write_text(
        "---\ntype: tech/contract\nid: CTR-OTHER-OK\ntitle: NATS Bus\nstatus: active\n"
        "protocol: other\ncustom_protocol: nats_jetstream\ncontainer: CNT-ORDERS\n"
        "specification_file: proto/orders.proto\n---\n# NATS Bus\n",
        encoding="utf-8",
    )
    other_doc = parse_spec_file(other_ok)
    assert other_doc.model.custom_protocol == "nats_jetstream"
    assert validator.validate_document(other_doc) == []

    # 3. Verify canonical protobuf enforces service/rpc/message/enum parity on .proto files (and protocol: other is no-op)
    (eidos_dir / "architecture" / "contracts" / "orders-grpc.md").write_text(
        "---\ntype: tech/contract\nid: CTR-ORDERS-GRPC\ntitle: Orders gRPC\nstatus: active\n"
        "protocol: protobuf\ncontainer: CNT-ORDERS\nspecification_file: proto/orders.proto\n---\n"
        "# Orders gRPC\n\nExposes `service OrderService`, `rpc CreateOrder`, and `message GhostPayload`.\n",
        encoding="utf-8",
    )

    rep = validator.validate_directory(eidos_dir)
    assert not rep.is_clean
    assert not rep.schema_errors, f"Unexpected schema errors: {rep.schema_errors}"
    assert any("CreateOrderRequest" in b for b in rep.broken_references)
    assert any("CreateOrderResponse" in b for b in rep.broken_references)
    assert any("GhostPayload" in b for b in rep.broken_references)
    assert not any("CTR-OTHER-OK" in b for b in rep.broken_references)


def test_active_to_deprecated_and_undeclared_tier_warnings(tmp_path: Path) -> None:
    """Verify INV-LIFECYCLE-AND-TIER-GUARDRAIL-WARNINGS: non-blocking warnings for active->deprecated/retired refs and undeclared CNT-*.tier slugs."""
    # 1. Eidos's own catalog must remain clean with zero warnings
    repo_eidos = Path(__file__).parent.parent / "eidos"
    self_rep = SpecValidator().validate_directory(repo_eidos, check_import_boundaries=False)
    assert self_rep.is_clean
    assert self_rep.warnings == []

    # 2. Synthetic workspace testing both lifecycle dependency warnings and undeclared tier warnings
    ws = tmp_path / "lifecycle_tier_ws"
    eidos_dir = ws / "eidos"
    (eidos_dir / "architecture" / "containers").mkdir(parents=True)
    (eidos_dir / "architecture" / "components").mkdir(parents=True)
    (eidos_dir / "architecture" / "contracts").mkdir(parents=True)
    (eidos_dir / "deltas").mkdir(parents=True)
    (eidos_dir / "explorations").mkdir(parents=True)
    (ws / "src" / "legacy").mkdir(parents=True)
    (ws / "src" / "app").mkdir(parents=True)
    (ws / "src" / "legacy" / "mod.py").write_text("def legacy_fn() -> None:\n    pass\n", encoding="utf-8")
    (ws / "src" / "app" / "mod.py").write_text("def app_fn() -> None:\n    pass\n", encoding="utf-8")

    (eidos_dir / "architecture" / "architecture.md").write_text(
        "---\ntype: tech/architecture\nid: ARCH-MAIN\ntitle: Main Arch\nstatus: active\n"
        "c4_context:\n  actors: []\n"
        "import_boundaries:\n"
        "  tier_rules:\n"
        "    presentation:\n"
        "      allow: [core]\n"
        "    core:\n"
        "      deny: [presentation]\n"
        "---\n# Main Arch\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "legacy.md").write_text(
        "---\ntype: tech/container\nid: CNT-LEGACY\ntitle: Legacy Service\nstatus: deprecated\n"
        "container_type: service\nruntime: Python\nsource_path: src/legacy\ntier: core\n---\n# Legacy\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "retired-bus.md").write_text(
        "---\ntype: tech/container\nid: CNT-RETIRED\ntitle: Retired Bus\nstatus: retired\n"
        "container_type: service\nruntime: Python\nsource_path: src/legacy\ntier: cor\n---\n# Retired\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "app.md").write_text(
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App Container\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/app\ntier: cor\n---\n# App\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "active-comp.md").write_text(
        "---\ntype: tech/component\nid: CMP-ACTIVE-COMP\ntitle: Active Comp\nstatus: active\n"
        "container: CNT-LEGACY\nsource_path: src/app/mod.py\n---\n# Active Comp\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "contracts" / "active-ctr.md").write_text(
        "---\ntype: tech/contract\nid: CTR-ACTIVE-PATH\ntitle: Active Contract\nstatus: active\n"
        "protocol: openapi\ncontainer: eidos/architecture/containers/retired-bus.md\n---\n# Active Contract\n",
        encoding="utf-8",
    )
    # Historical SpecDelta and Exploration referencing deprecated entity must NOT warn
    (eidos_dir / "deltas" / "dlt-2026-099-hist.md").write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-099-HIST\ntitle: Historical\nstatus: proposed\n"
        "intent:\n  kind: enabler\n  motivation: Cleanup.\n"
        "mutations:\n  - operation: deprecate\n    target: CNT-LEGACY\n---\n# Historical\n",
        encoding="utf-8",
    )
    (eidos_dir / "explorations" / "exp-2026-099-hist.md").write_text(
        "---\ntype: product/exploration\nid: EXP-2026-099-HIST\ntitle: Historical Exp\nstatus: in_progress\n"
        "decision:\n  outcome: adopted\n  resulting_deltas:\n    - DLT-2026-099-HIST\n---\n# Historical Exp\n",
        encoding="utf-8",
    )
    # Non-active (draft) component referencing deprecated entity must NOT warn
    (eidos_dir / "architecture" / "components" / "draft-comp.md").write_text(
        "---\ntype: tech/component\nid: CMP-DRAFT-COMP\ntitle: Draft Comp\nstatus: draft\n"
        "container: CNT-LEGACY\nsource_path: src/app/mod.py\n---\n# Draft Comp\n",
        encoding="utf-8",
    )

    rep = SpecValidator().validate_directory(eidos_dir, check_import_boundaries=False)
    assert rep.is_clean, f"Guardrail warnings must be non-blocking: {rep.schema_errors} / {rep.broken_references}"
    joined = "\n".join(rep.warnings)
    assert "CMP-ACTIVE-COMP" in joined and "CNT-LEGACY" in joined and "deprecated" in joined
    assert "CTR-ACTIVE-PATH" in joined and "CNT-RETIRED" in joined and "retired" in joined
    assert "CNT-APP" in joined and "'cor'" in joined
    assert "DLT-2026-099-HIST" not in joined
    assert "EXP-2026-099-HIST" not in joined
    # Retired container CNT-RETIRED with tier 'cor' must NOT trigger undeclared tier warning
    assert "active container 'CNT-RETIRED'" not in joined
