"""Tests verifying core Eidos specification schema validation, frontmatter parsing, x-eidos-ref, and repo dogfooding."""

from __future__ import annotations

from pathlib import Path

import pytest

from eidos.core.spec.validator import SpecValidator
from tests._helpers import commit_all, init_git_repo


@pytest.fixture
def validator() -> SpecValidator:
    return SpecValidator()


def test_bundled_schemas_loaded(validator):
    """Verify that all 18 core v1 schemas are preloaded under path-qualified keys."""
    expected_schemas = [
        "product/system.schema.yaml",
        "product/domain.schema.yaml",
        "product/capability.schema.yaml",
        "product/policy.schema.yaml",
        "product/persona.schema.yaml",
        "product/exploration.schema.yaml",
        "delta/delta.schema.yaml",
        "tech/architecture.schema.yaml",
        "tech/security.schema.yaml",
        "tech/container.schema.yaml",
        "tech/component.schema.yaml",
        "tech/contract.schema.yaml",
        "design/system.schema.yaml",
        "design/ui-component.schema.yaml",
        "design/screen.schema.yaml",
        "design/client.schema.yaml",
        "design/flow.schema.yaml",
        "agent/memory.schema.yaml",
    ]
    for schema_name in expected_schemas:
        assert schema_name in validator._schema_cache, f"Missing schema: {schema_name}"


def test_validate_eidos_specifications(validator, tmp_path):
    """Verify INV-SPEC-VALIDATION, INV-SPEC-GRAPH-INTEGRITY, INV-W3C-DTCG-COMPLIANCE, INV-CLIENT-DESIGN-BINDING, INV-POL-GIT-SOURCE-OF-TRUTH, and INV-POL-INVARIANT-TEST-ENFORCEMENT: all living specifications pass schema validation and entity ID graph integrity."""
    from eidos.core.spec.validator import evaluate_import_boundaries

    eidos_dir = Path("eidos")
    assert eidos_dir.exists(), "eidos/ specification directory does not exist"

    report = validator.validate_directory(eidos_dir)
    assert report.total_docs > 0, "No specification documents found"
    assert report.is_clean, (
        f"Validation failed with {report.invalid_docs} invalid docs.\n"
        f"Errors: {report.schema_errors}\n"
        f"Broken references: {report.broken_references}"
    )
    assert len(report.entity_index) == report.total_docs
    assert "CNT-EIDOS-CLI" in report.entity_index
    assert "DOM-SPEC-ENGINE" in report.entity_index
    assert "DOM-EXPERIENCE-PORTAL" in report.entity_index
    assert "DOM-AGENT-INTELLIGENCE" in report.entity_index
    assert "DOM-VCS-LIFECYCLE" in report.entity_index
    assert "PER-SOFTWARE-ARCHITECT" in report.entity_index
    assert "PER-SOFTWARE-ENGINEER" in report.entity_index
    assert "PER-DESIGN-ENGINEER" in report.entity_index
    assert "POL-GIT-SOURCE-OF-TRUTH" in report.entity_index

    # Self-hosted ARCH-EIDOS import_boundaries compliance (zero violations, zero ratchet debt)
    arch_doc = report.entity_index["ARCH-EIDOS"]
    assert arch_doc.model.import_boundaries is not None
    assert arch_doc.model.import_boundaries.tier_rules["core"].deny == ["presentation"]
    assert evaluate_import_boundaries(eidos_dir) == ([], [])

    # Verify import_boundaries / import_boundary schema, x-eidos-ref, disjoint allow/deny, tier resolution, and cold-cache sync
    ib_repo = tmp_path / "ib_val_repo"
    ib_eidos = ib_repo / "eidos"
    (ib_eidos / "architecture" / "containers").mkdir(parents=True)
    (ib_eidos / "architecture" / "components").mkdir(parents=True)
    (ib_eidos / "personas").mkdir(parents=True)
    (ib_repo / "src" / "core").mkdir(parents=True)
    (ib_repo / "src" / "ui").mkdir(parents=True)
    (ib_repo / "src" / "core" / "svc.py").write_text("from ui.view import render\n", encoding="utf-8")
    (ib_repo / "src" / "ui" / "view.py").write_text("def render():\n    return 'ok'\n", encoding="utf-8")
    (ib_eidos / "personas" / "dev.md").write_text(
        "---\ntype: product/persona\nid: PER-DEV\ntitle: Dev\nstatus: active\nrole_type: human_engineer\n---\n# Dev\n",
        encoding="utf-8",
    )
    (ib_eidos / "architecture" / "containers" / "core.md").write_text(
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\ncontainer_type: library\n"
        "runtime: Python 3.12\nsource_path: src/core\ntier: core\n"
        "import_boundary:\n  allow: [CNT-UI]\n  deny: [CNT-UI, CMP-CORE-MOD]\n---\n# Core\n",
        encoding="utf-8",
    )
    (ib_eidos / "architecture" / "containers" / "ui.md").write_text(
        "---\ntype: tech/container\nid: CNT-UI\ntitle: UI\nstatus: active\ncontainer_type: web_app\n"
        "runtime: Python 3.12\nsource_path: src/ui\ntier: presentation\n---\n# UI\n",
        encoding="utf-8",
    )
    (ib_eidos / "architecture" / "components" / "core-mod.md").write_text(
        "---\ntype: tech/component\nid: CMP-CORE-MOD\ntitle: Core Mod\ncontainer: CNT-CORE\nstatus: active\n"
        "source_path: src/core/svc.py\nimport_boundary:\n  allow: [CNT-UI]\n  deny: [CNT-UI]\n---\n# Core Mod\n",
        encoding="utf-8",
    )
    (ib_eidos / "architecture" / "system-architecture.md").write_text(
        "---\ntype: tech/architecture\nid: ARCH-IB-001\ntitle: IB Arch\nstatus: active\n"
        "c4_context:\n  actors: [PER-DEV]\n  external_systems: []\n"
        "import_boundaries:\n  tier_rules:\n    core:\n      allow: [presentation]\n      deny: [presentation, ghost_tier]\n"
        "    unassigned_tier:\n      deny: [presentation]\n---\n# IB Arch\n",
        encoding="utf-8",
    )
    ib_rep = validator.validate_directory(ib_eidos)
    assert not ib_rep.is_clean
    flat_errs = "\n".join(msg for msgs in ib_rep.schema_errors.values() for msg in msgs)
    broken_refs = "\n".join(ib_rep.broken_references)
    # CNT-*.import_boundary rejects CMP-* references via container_ref x-eidos-ref
    assert "CMP-CORE-MOD" in broken_refs and "CNT-" in broken_refs
    # Overlapping allow/deny and unresolved tier_rules caught
    assert "overlapping allow and deny" in flat_errs
    assert "unresolved tier 'ghost_tier'" in flat_errs
    assert "unresolved tier 'unassigned_tier'" in flat_errs

    # Fix declaration errors -> cold-cache validate_directory still catches forbidden core -> presentation import!
    (ib_eidos / "architecture" / "containers" / "core.md").write_text(
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\ncontainer_type: library\n"
        "runtime: Python 3.12\nsource_path: src/core\ntier: core\n---\n# Core\n",
        encoding="utf-8",
    )
    (ib_eidos / "architecture" / "components" / "core-mod.md").write_text(
        "---\ntype: tech/component\nid: CMP-CORE-MOD\ntitle: Core Mod\ncontainer: CNT-CORE\nstatus: active\n"
        "source_path: src/core/svc.py\n---\n# Core Mod\n",
        encoding="utf-8",
    )
    (ib_eidos / "architecture" / "system-architecture.md").write_text(
        "---\ntype: tech/architecture\nid: ARCH-IB-001\ntitle: IB Arch\nstatus: active\n"
        "c4_context:\n  actors: [PER-DEV]\n  external_systems: []\n"
        "import_boundaries:\n  tier_rules:\n    core:\n      deny: [presentation]\n---\n# IB Arch\n",
        encoding="utf-8",
    )
    ib_rep2 = validator.validate_directory(ib_eidos)
    assert not ib_rep2.is_clean
    assert ib_rep2.invalid_docs == 1
    assert ib_rep2.valid_docs == ib_rep2.total_docs - 1
    assert ib_rep2.entity_index["ARCH-IB-001"].is_valid is False
    flat_errs2 = "\n".join(msg for msgs in ib_rep2.schema_errors.values() for msg in msgs)
    assert "Import boundary violation [ARCH-IB-001.tier_rules.core.deny(presentation)]" in flat_errs2
    assert "src/core/svc.py:1 -> src/ui/view.py" in flat_errs2
    import eidos.core.index.graph.graph_index as gi

    gi._INDEX_INSTANCES.pop(ib_eidos.resolve(), None)


def test_delta_affects_validation_broken_references(tmp_path, validator):
    """Verify SpecDelta mutations[].target entity ID references are validated and report broken references."""
    eidos_dir = tmp_path / "eidos"
    deltas_dir = eidos_dir / "deltas"
    comps_dir = eidos_dir / "architecture" / "components"
    deltas_dir.mkdir(parents=True)
    comps_dir.mkdir(parents=True)

    # Valid component
    (comps_dir / "core.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-TEST-CORE\n"
        "title: Core\n"
        "container: CNT-CORE\n"
        "source_path: src/core\n"
        "---\n"
        "# Core\n"
    )

    # Delta with 1 valid existing component, 1 newly added component, and 3 broken references on modify
    (deltas_dir / "dlt-test.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-TEST\n"
        "title: Test Delta\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: feature\n"
        "  motivation: Testing\n"
        "mutations:\n"
        "  - operation: add\n"
        "    target: CMP-NEW-ADDED\n"
        "  - operation: modify\n"
        "    target: CMP-TEST-CORE\n"
        "  - operation: modify\n"
        "    target: CMP-NONEXISTENT\n"
        "  - operation: modify\n"
        "    target: CTR-NONEXISTENT\n"
        "  - operation: modify\n"
        "    target: POL-NONEXISTENT\n"
        "---\n"
        "# Delta\n"
    )

    report = validator.validate_directory(eidos_dir)
    assert not report.is_clean
    broken_str = "\n".join(report.broken_references)
    assert "CMP-NONEXISTENT" in broken_str
    assert "CTR-NONEXISTENT" in broken_str
    assert "POL-NONEXISTENT" in broken_str
    assert "target 'CMP-TEST-CORE'" not in broken_str
    assert "CMP-NEW-ADDED" not in broken_str


def test_capability_semantic_references_broken(tmp_path, validator):
    """Verify Initiative A: Capability domain and technical references are checked."""
    eidos_dir = tmp_path / "eidos"
    caps_dir = eidos_dir / "domains" / "sub"
    comps_dir = eidos_dir / "architecture" / "components"
    caps_dir.mkdir(parents=True)
    comps_dir.mkdir(parents=True)

    # Valid component
    (comps_dir / "core.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-TEST-CORE\n"
        "title: Core\n"
        "container: CNT-CORE\n"
        "source_path: src/core\n"
        "---\n"
        "# Core\n"
    )

    (caps_dir / "cap-test.md").write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-TEST-001\n"
        "title: Cap Test\n"
        "domain: DOM-NONEXISTENT\n"
        "status: active\n"
        "business:\n"
        "  personas: []\n"
        "  jtbd: Test\n"
        "technical:\n"
        "  containers:\n"
        "    - CNT-GHOST\n"
        "  components:\n"
        "    - CMP-TEST-CORE\n"
        "    - CMP-GHOST\n"
        "  contracts:\n"
        "    - CTR-GHOST-1\n"
        "    - CTR-GHOST-2\n"
        "---\n"
        "# Cap\n"
    )

    report = validator.validate_directory(eidos_dir)
    assert not report.is_clean
    broken_str = "\n".join(report.broken_references)
    assert "DOM-NONEXISTENT" in broken_str
    assert "CNT-GHOST" in broken_str
    assert "CMP-GHOST" in broken_str
    assert "CTR-GHOST-1" in broken_str
    assert "CTR-GHOST-2" in broken_str
    assert "component 'CMP-TEST-CORE'" not in broken_str


def test_duplicate_entity_id_detection(tmp_path, validator):
    """Verify Initiative A: Duplicate entity IDs across catalog documents are detected and reported."""
    eidos_dir = tmp_path / "eidos"
    comps_dir = eidos_dir / "architecture" / "components"
    comps_dir.mkdir(parents=True)

    (comps_dir / "comp1.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-DUPLICATE-ID\n"
        "title: First\n"
        "container: CNT-A\n"
        "source_path: src/first\n"
        "---\n"
        "# First\n"
    )

    (comps_dir / "comp2.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-DUPLICATE-ID\n"
        "title: Second\n"
        "container: CNT-A\n"
        "source_path: src/second\n"
        "---\n"
        "# Second\n"
    )

    report = validator.validate_directory(eidos_dir)
    assert not report.is_clean
    broken_str = "\n".join(report.broken_references)
    assert "Duplicate entity ID 'CMP-DUPLICATE-ID'" in broken_str


def test_client_and_flow_semantic_validation(tmp_path, validator):
    """Verify Client (CLT-*) and Flow (FLOW-*) references to design systems, containers, and step clients."""
    eidos_dir = tmp_path / "eidos"
    clients_dir = eidos_dir / "design" / "clients" / "test-web"
    flows_dir = clients_dir / "flows"
    screens_dir = clients_dir / "screens"
    flows_dir.mkdir(parents=True)
    screens_dir.mkdir(parents=True)

    # Broken client referencing non-existent design system and container
    (clients_dir / "client.md").write_text(
        "---\n"
        "type: design/client\n"
        "id: CLT-TEST-WEB\n"
        "title: Web Client\n"
        "status: active\n"
        "platform: web\n"
        "design_system: DS-NONEXISTENT\n"
        "container: CMP-NONEXISTENT\n"
        "---\n"
        "# Client\n"
    )

    # Broken flow referencing non-existent client in steps
    (flows_dir / "flow.md").write_text(
        "---\n"
        "type: design/flow\n"
        "id: FLOW-TEST-EXP\n"
        "title: Test Flow\n"
        "status: active\n"
        "flow_type: client_internal\n"
        "steps:\n"
        "  - step: 1\n"
        "    title: Step 1\n"
        "    client: CLT-GHOST-CLIENT\n"
        "    action: Action\n"
        "---\n"
        "# Flow\n"
    )

    report = validator.validate_directory(eidos_dir)
    assert not report.is_clean
    broken_str = "\n".join(report.broken_references)
    assert "DS-NONEXISTENT" in broken_str
    assert "CMP-NONEXISTENT" in broken_str
    assert "CLT-GHOST-CLIENT" in broken_str


def test_strict_schemas_reject_unknown_fields_and_enforce_enums_and_patterns(tmp_path, validator):
    """Verify A5: Strict schemas enforce closed properties, status enums, and ID regex patterns."""
    # 1. Verify all 16 bundled schemas enforce closed root properties (additionalProperties: false or unevaluatedProperties: false)
    for schema_key, schema_data in validator._schema_cache.items():
        if schema_key.endswith(".schema.yaml"):
            is_closed = (
                schema_data.get("additionalProperties") is False or schema_data.get("unevaluatedProperties") is False
            )
            assert is_closed, f"Schema {schema_key} missing root additionalProperties/unevaluatedProperties: false"
            props = schema_data.get("properties", {})
            if "status" in props:
                status_prop = props["status"]
                if "$ref" in status_prop:
                    ref_name = status_prop["$ref"].split("/")[-1]
                    status_enum = schema_data.get("$defs", {}).get(ref_name, {}).get("enum", [])
                else:
                    status_enum = status_prop.get("enum", [])
                assert len(status_enum) >= 4, f"Schema {schema_key} status enum missing values: {status_enum}"

    # 2. Verify 'status: planned' is accepted on capability, component, design, exploration, and delta
    cap_file = tmp_path / "cap_planned.md"
    cap_file.write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-TEST-PLANNED\n"
        "title: Planned Capability\n"
        "domain: DOM-CORE\n"
        "status: planned\n"
        "business:\n"
        "  personas:\n"
        "    - PER-DEV\n"
        "technical:\n"
        "  containers:\n"
        "    - CNT-CORE\n"
        "  invariants:\n"
        "    - id: INV-SPEC-VALIDATION\n"
        "      rule: Must validate\n"
        "      test_binding: tests/test_validator.py::test_strict_schemas\n"
        "---\n"
        "# Planned Capability\n",
        encoding="utf-8",
    )
    from eidos.core.spec.parser import parse_spec_file

    doc_valid = parse_spec_file(cap_file)
    assert validator.validate_document(doc_valid) == []

    # 3. Verify unknown property, invalid status, and invalid invariant ID pattern are rejected
    bad_file = tmp_path / "cap_bad.md"
    bad_file.write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-TEST-BAD\n"
        "title: Bad Capability\n"
        "domain: DOM-CORE\n"
        "status: bogus_status\n"
        "unrecognized_root_field: true\n"
        "business:\n"
        "  personas: []\n"
        "  unrecognized_nested_field: 123\n"
        "technical:\n"
        "  containers:\n"
        "    - CNT-CORE\n"
        "  invariants:\n"
        "    - id: BAD_RULE_001\n"
        "      rule: Must fail pattern\n"
        "      test_binding: tests/test_validator.py::test_strict\n"
        "---\n"
        "# Bad Capability\n",
        encoding="utf-8",
    )
    doc_bad = parse_spec_file(bad_file)
    errs = validator.validate_document(doc_bad)
    err_text = "\n".join(errs)
    assert "unrecognized_root_field" in err_text
    assert "unrecognized_nested_field" in err_text
    assert "bogus_status" in err_text
    assert "BAD_RULE_001" in err_text


def test_schema_driven_x_eidos_ref_annotations_present(validator):
    """Verify A4: Reference fields across v1 schemas declare x-eidos-ref metadata."""

    def count_refs(node) -> int:
        if isinstance(node, dict):
            c = 1 if "x-eidos-ref" in node else 0
            return c + sum(count_refs(v) for v in node.values())
        if isinstance(node, list):
            return sum(count_refs(i) for i in node)
        return 0

    total_annotations = sum(
        count_refs(schema) for key, schema in validator._schema_cache.items() if key.endswith(".schema.yaml")
    )
    assert total_annotations >= 35, (
        f"Expected >= 35 x-eidos-ref annotations across v1 schemas, found {total_annotations}"
    )


def test_decisions_schema_and_cross_reference_validation(tmp_path, validator):
    """Verify INV-SPEC-VALIDATION and INV-SPEC-GRAPH-INTEGRITY: embedded decisions validate against schemas, enforce DEC-* uniqueness, and check graduated_from references."""
    eidos_dir = tmp_path / "eidos"
    cnts_dir = eidos_dir / "architecture" / "containers"
    comps_dir = eidos_dir / "architecture" / "components"
    exps_dir = eidos_dir / "explorations"
    cnts_dir.mkdir(parents=True)
    comps_dir.mkdir(parents=True)
    exps_dir.mkdir(parents=True)

    (exps_dir / "exp.md").write_text(
        "---\ntype: product/exploration\nid: EXP-2026-001\ntitle: Valid Spike\nstatus: adopted\n---\n# Spike\n",
        encoding="utf-8",
    )

    (eidos_dir / "system.md").write_text(
        "---\n"
        "type: product/system\n"
        "id: SYS-TEST-001\n"
        "title: Test System\n"
        "status: active\n"
        "archetypes:\n"
        "  - cli_tool\n"
        "decisions:\n"
        "  - id: DEC-SHARED-ID\n"
        "    title: System Decision\n"
        "    decision: Use Python\n"
        "    rationale: Standard runtime\n"
        "    rejected_alternatives:\n"
        "      - option: Perl\n"
        "        reason_rejected: Legacy\n"
        "    graduated_from: EXP-2026-001\n"
        "---\n"
        "# System\n",
        encoding="utf-8",
    )

    (cnts_dir / "core.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-TEST-CORE\n"
        "title: Core\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: Python\n"
        "source_path: src/core\n"
        "decisions:\n"
        "  - id: DEC-SHARED-ID\n"
        "    title: Duplicate Decision\n"
        "    decision: Collides with system.md\n"
        "    rationale: Testing duplicate detection\n"
        "  - id: DEC-BROKEN-GRAD\n"
        "    title: Broken Graduated Ref\n"
        "    decision: Test broken ref\n"
        "    rationale: Testing x-eidos-ref\n"
        "    graduated_from: EXP-9999-999\n"
        "---\n"
        "# Core\n",
        encoding="utf-8",
    )

    (comps_dir / "dedicated.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-DEDICATED-ONE\n"
        "title: DedicatedOne\n"
        "container: CNT-TEST-CORE\n"
        "status: planned\n"
        "decisions:\n"
        "  - id: DEC-DEDICATED-VALID\n"
        "    title: Dedicated Component Decision\n"
        "    decision: Keep stateless\n"
        "    rationale: Simplifies testing\n"
        "---\n"
        "# Dedicated\n",
        encoding="utf-8",
    )

    (eidos_dir / "architecture" / "system-architecture.md").write_text(
        "---\n"
        "type: tech/architecture\n"
        "id: ARCH-TEST-001\n"
        "title: Test Architecture\n"
        "status: active\n"
        "c4_context:\n"
        "  actors: []\n"
        "decisions:\n"
        "  - id: DEC-ARCH-VALID\n"
        "    title: Architecture Decision\n"
        "    decision: Use modular monolith\n"
        "    rationale: Low operational overhead\n"
        "    graduated_from: EXP-2026-001\n"
        "---\n"
        "# Architecture\n",
        encoding="utf-8",
    )

    report = validator.validate_directory(eidos_dir)
    assert report.schema_errors == {}
    broken_text = "\n".join(report.broken_references)
    assert "Duplicate entity ID 'DEC-SHARED-ID'" in broken_text
    assert "EXP-9999-999" in broken_text
    assert "EXP-2026-001" not in broken_text


def test_spec_validation_cache_warm_hit_and_invalidation(tmp_path: Path, monkeypatch) -> None:
    """INV-SPEC-VALIDATION & INV-AGENT-GRAPH-INDEX-FRESHNESS: SpecValidator.validate_directory reuses
    spec_validation_cache on warm runs with zero Draft202012Validator calls, and invalidates on file edit,
    file deletion, or schema_hash mutation."""
    import os
    import sqlite3

    eidos_dir = tmp_path / "eidos"
    cnt_dir = eidos_dir / "architecture" / "containers"
    comp_dir = eidos_dir / "architecture" / "components"
    cnt_dir.mkdir(parents=True)
    comp_dir.mkdir(parents=True)
    (tmp_path / "src" / "core").mkdir(parents=True)
    cnt_file = cnt_dir / "core.md"
    comp_file = comp_dir / "worker.md"

    cnt_file.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CACHE-CORE\n"
        "title: Cache Core\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: Python\n"
        "source_path: src/core\n"
        "---\n"
        "# Core\n",
        encoding="utf-8",
    )
    comp_file.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-CACHE-WORKER\n"
        "title: CacheWorker\n"
        "container: eidos/architecture/containers/core.md\n"
        "status: planned\n"
        "---\n"
        "# Worker\n",
        encoding="utf-8",
    )

    validator = SpecValidator()
    cold_report = validator.validate_directory(eidos_dir)
    assert cold_report.is_clean
    db_path = eidos_dir / ".cache" / "index.db"
    assert db_path.exists()

    # 1. Warm run: zero validate_document / Draft202012Validator executions
    validated_docs: list[str] = []
    orig_validate_doc = SpecValidator.validate_document

    def _spy_validate_doc(self, doc, *args, **kwargs):
        validated_docs.append(doc.file_path.name)
        return orig_validate_doc(self, doc, *args, **kwargs)

    monkeypatch.setattr(SpecValidator, "validate_document", _spy_validate_doc)
    warm_report = validator.validate_directory(eidos_dir)
    assert warm_report.is_clean
    assert len(warm_report.documents) == 2
    assert validated_docs == []

    # 2. Modify one .md file (introduce schema error): only the edited file is re-validated
    bad_comp_text = comp_file.read_text(encoding="utf-8").replace("status: planned\n", "status: invalid_status\n")
    comp_file.write_text(bad_comp_text, encoding="utf-8")
    st = comp_file.stat()
    os.utime(comp_file, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))

    edited_report = validator.validate_directory(eidos_dir)
    assert validated_docs == ["worker.md"]
    assert not edited_report.is_clean
    assert "eidos/architecture/components/worker.md" in edited_report.schema_errors

    # Warm run on invalid document still preserves cached schema_errors without re-running validator
    validated_docs.clear()
    warm_invalid_report = validator.validate_directory(eidos_dir)
    assert validated_docs == []
    assert not warm_invalid_report.is_clean
    assert warm_invalid_report.schema_errors == edited_report.schema_errors

    # 3. Delete core.md: cache row is pruned and broken container ref is detected in memory
    cnt_file.unlink()
    after_delete_report = validator.validate_directory(eidos_dir)
    assert validated_docs == []
    assert any("core.md" in br for br in after_delete_report.broken_references)
    import contextlib

    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        cached_paths = {r[0] for r in conn.execute("SELECT file_path FROM spec_validation_cache;")}
    assert not any(p.endswith("core.md") for p in cached_paths)

    # 4. Bundled schema hash change invalidates spec_validation_cache
    validator.schema_hash = "mutated_bundled_schema_hash"
    validator.validate_directory(eidos_dir)
    assert validated_docs == ["worker.md"]


def test_delta_schema_enum_taxonomies(tmp_path, validator):
    """DLT-2026-043 / INV-SPEC-VALIDATION: Verify delta.schema.yaml enforces strict enums on intent.kind, bug_classification, severity, and mutations[].operation."""
    from eidos.core.spec.parser import parse_spec_file

    delta_file = tmp_path / "dlt-enum.md"

    # 1. Valid enum values pass
    delta_file.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-ENUM\n"
        "title: Valid Enum Delta\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: bug\n"
        "  motivation: Fix edge case\n"
        "  bug_classification: spec_gap\n"
        "  severity: high\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CMP-DELTA-ENGINE\n"
        "---\n"
        "# Enum Delta\n",
        encoding="utf-8",
    )
    assert validator.validate_document(parse_spec_file(delta_file)) == []

    # 2. Invalid enum values on all four categorical fields are rejected
    delta_file.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-ENUM\n"
        "title: Invalid Enum Delta\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: feature_addition\n"
        "  motivation: Legacy kind\n"
        "  bug_classification: unknown_bug_type\n"
        "  severity: blocker\n"
        "mutations:\n"
        "  - operation: custom_unknown_operation\n"
        "    target: CMP-DELTA-ENGINE\n"
        "---\n"
        "# Invalid Enum Delta\n",
        encoding="utf-8",
    )
    errs = "\n".join(validator.validate_document(parse_spec_file(delta_file)))
    assert "feature_addition" in errs
    assert "unknown_bug_type" in errs
    assert "blocker" in errs
    assert "custom_unknown_operation" in errs


def test_typed_pydantic_frontmatter_models(tmp_path):
    """Verify typed Pydantic frontmatter domain models in CMP-DOMAIN-MODELS (DLT-2026-050)."""
    from eidos.core.spec.models import FrontmatterModel, SpecDocument

    raw_fm = {
        "id": "CNT-TEST",
        "type": "tech/container",
        "title": "Test Container",
        "status": "active",
        "source_path": "src/test",
        "decisions": [
            {
                "id": "DEC-TEST-001",
                "title": "Use SQLite",
                "decision": "Store in SQLite",
                "rationale": "Embedded and fast",
                "rejected_alternatives": [{"option": "PostgreSQL", "reason_rejected": "Heavy external service"}],
            }
        ],
        "custom_key": "custom_value",
    }
    doc = SpecDocument(
        file_path=tmp_path / "test.md",
        frontmatter=raw_fm,
        body="# Test",
        doc_type="tech/container",
        doc_id="CNT-TEST",
    )
    model = doc.as_model()
    assert isinstance(model, FrontmatterModel)
    assert model.id == "CNT-TEST"
    assert model.type == "tech/container"
    assert model.title == "Test Container"
    assert len(model.decisions) == 1
    assert model.decisions[0].id == "DEC-TEST-001"
    assert model.decisions[0].rejected_alternatives[0].option == "PostgreSQL"
    from typing import Any, cast

    assert model.model_extra is not None
    assert model.model_extra["custom_key"] == "custom_value"
    assert cast(Any, model).custom_key == "custom_value"


def test_dynamic_schema_entity_id_prefix_extraction(validator: SpecValidator) -> None:
    """DLT-2026-049: Verify SpecValidator and is_entity_id dynamically extract prefixes from v1 schemas and x-eidos-ref."""
    from eidos.core.spec.validator import (
        _DYNAMIC_ENTITY_ID_PREFIXES,
        _extract_prefixes_from_schema,
        is_entity_id,
    )

    for expected in (
        "CNT-",
        "CMP-",
        "CTR-",
        "CAP-",
        "DOM-",
        "POL-",
        "PER-",
        "DLT-",
        "DS-",
        "UIC-",
        "SCR-",
        "CLT-",
        "FLOW-",
        "EXP-",
        "SYS-",
        "ARCH-",
        "DEC-",
    ):
        assert expected in validator.entity_id_prefixes
        assert is_entity_id(f"{expected}TEST-001")

    custom_schema = {
        "properties": {
            "id": {"type": "string", "pattern": "^MOD-[A-Z0-9_-]+$"},
            "ref_target": {
                "type": "string",
                "x-eidos-ref": {"prefixes": ["WIDGET-"]},
            },
        }
    }
    extracted = _extract_prefixes_from_schema(custom_schema)
    assert extracted == {"MOD-", "WIDGET-"}

    _DYNAMIC_ENTITY_ID_PREFIXES.update(extracted)
    try:
        assert is_entity_id("MOD-CORE-01")
        assert is_entity_id("WIDGET-BTN")
    finally:
        _DYNAMIC_ENTITY_ID_PREFIXES.difference_update(extracted)


def test_unified_block_scalar_safe_frontmatter_parser_and_extended_models(tmp_path: Path) -> None:
    """DLT-2026-060 (# eidos:fixture): Verify split_frontmatter_and_body ignores indented '---' inside YAML block scalars
    across parser, catalog, and structural helpers, and verify extended FrontmatterModel accessors."""
    from eidos.core.lifecycle.catalog import _set_frontmatter_scalar, _split_raw_frontmatter
    from eidos.core.spec.parser import dump_spec_document, extract_frontmatter, split_frontmatter_and_body
    from eidos.vcs.structural import _spec_frontmatter, _split_spec

    spec_text = (
        "---\n"
        "type: product/policy\n"
        "id: POL-001\n"
        "status: draft\n"
        "rule: |\n"
        "  First paragraph.\n"
        "  ---\n"
        "  Second paragraph after horizontal rule.\n"
        "---\n"
        "# Policy Title\n\n"
        "Body paragraph.\n"
    )
    raw_yaml, body = split_frontmatter_and_body(spec_text)
    assert raw_yaml is not None
    assert "Second paragraph after horizontal rule." in raw_yaml
    assert body.startswith("# Policy Title")

    fm, parsed_body, err = extract_frontmatter(spec_text)
    assert err is None
    assert fm is not None
    assert "---\nSecond paragraph" in fm["rule"]
    assert parsed_body.startswith("# Policy Title")

    # catalog.py and structural.py share the exact same splitter
    assert _split_raw_frontmatter(spec_text) == (raw_yaml, body)
    assert _split_spec(spec_text) == (raw_yaml, body)
    assert _spec_frontmatter(spec_text)["id"] == "POL-001"

    updated = _set_frontmatter_scalar(spec_text, "status", "active")
    assert _spec_frontmatter(updated)["status"] == "active"
    assert "Second paragraph after horizontal rule." in _spec_frontmatter(updated)["rule"]

    # File without opening delimiter at line 0 must NOT match '---' in the body
    body_only = "\n# Document Without Frontmatter\n---\nSection\n---\n"
    assert split_frontmatter_and_body(body_only) == (None, body_only)
    fm_none, _, err_none = extract_frontmatter(body_only)
    assert fm_none is None
    assert err_none is not None

    # Extended FrontmatterModel accessors
    dumped = dump_spec_document(
        {
            "id": "CNT-TEST",
            "type": "tech/container",
            "source_path": ["src/a", "src/b"],
            "invariants": [{"id": "INV-CNT-1", "rule": "Top rule", "test_binding": "tests/t.py::test_1"}],
            "decisions": [{"id": "DEC-CNT-1", "title": "T1", "decision": "D1", "rationale": "R1"}],
        },
        "# Container\n",
    )
    spec_file = tmp_path / "cnt.md"
    spec_file.write_text(dumped, encoding="utf-8")
    from eidos.core.spec.parser import parse_spec_file

    doc = parse_spec_file(spec_file)
    model = doc.as_model()
    assert model.source_paths() == ["src/a", "src/b"]
    assert [i.id for i in model.all_invariants()] == ["INV-CNT-1"]
    assert [d.id for d in model.all_decisions()] == ["DEC-CNT-1"]


def test_scoped_empty_system_adoc_exemption_and_non_system_empty_failure(
    tmp_path: Path, validator: SpecValidator
) -> None:
    """DLT-2026-066: Verify 0-byte root system.md is permitted as SYS-UNINITIALIZED while any other
    0-byte or whitespace-only .md file fails parse_spec_file and validate_directory."""
    from eidos.core.spec.parser import parse_spec_file

    eidos_dir = tmp_path / "eidos"
    caps_dir = eidos_dir / "domains" / "core" / "capabilities"
    caps_dir.mkdir(parents=True)

    sys_file = eidos_dir / "system.md"
    sys_file.write_text("", encoding="utf-8")
    sys_doc = parse_spec_file(sys_file)
    assert sys_doc.is_valid
    assert sys_doc.doc_id == "SYS-UNINITIALIZED"
    assert validator.validate_directory(eidos_dir).is_clean

    # Empty non-system .md file must fail both parse_spec_file and validate_directory
    empty_cap = caps_dir / "empty_cap.md"
    empty_cap.write_text("   \n", encoding="utf-8")
    empty_doc = parse_spec_file(empty_cap)
    assert not empty_doc.is_valid
    assert any("Missing YAML frontmatter" in e for e in empty_doc.errors)

    report = validator.validate_directory(eidos_dir)
    assert not report.is_clean
    assert "eidos/domains/core/capabilities/empty_cap.md" in report.schema_errors


def test_delta_expect_closed_schema_rejects_unknown_keys(tmp_path):
    """Verify DLT-2026-079: delta.schema.yaml enforces additionalProperties: false on mutations[].expect,
    expect.body, and expect.frontmatter, permitting only structured body/frontmatter blocks."""
    from eidos.core.spec.parser import parse_spec_file

    validator = SpecValidator()
    dlt_bad_top = tmp_path / "dlt-bad-top.md"
    dlt_bad_top.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-991\n"
        "title: Typo or flat key in expect\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: bug\n"
        "  motivation: Test top-level unknown/flat key rejection.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CMP-CORE\n"
        "    expect:\n"
        "      responsibility: flat_not_allowed\n"
        "---\n"
        "# Bad Delta\n",
        encoding="utf-8",
    )
    errs_top = validator.validate_document(parse_spec_file(dlt_bad_top))
    assert any("responsibility" in e and "Additional properties are not allowed" in e for e in errs_top)

    dlt_bad_nested = tmp_path / "dlt-bad-nested.md"
    dlt_bad_nested.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-992\n"
        "title: Typo in nested expect.body\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: bug\n"
        "  motivation: Test nested typo rejection.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CMP-CORE\n"
        "    expect:\n"
        "      body:\n"
        "        contain: misspelled\n"
        "---\n"
        "# Bad Nested Delta\n",
        encoding="utf-8",
    )
    errs_nested = validator.validate_document(parse_spec_file(dlt_bad_nested))
    assert any("contain" in e and "Additional properties are not allowed" in e for e in errs_nested)


def test_dlt_2026_085_mutations_target_ref_validation_and_schema_rejection(
    tmp_path: Path, validator: SpecValidator
) -> None:
    """DLT-2026-085 (# eidos:fixture): Verify hand-authored affects/blast_radius are rejected by schema
    and mutations[].target enforces prefix/type and operation-aware catalog existence."""
    from eidos.core.spec.parser import parse_spec_file

    eidos_dir = tmp_path / "eidos"

    cnts_dir = eidos_dir / "architecture" / "containers"
    comps_dir = eidos_dir / "architecture" / "components"
    deltas_dir = eidos_dir / "deltas"
    cnts_dir.mkdir(parents=True)
    comps_dir.mkdir(parents=True)
    deltas_dir.mkdir(parents=True)
    (tmp_path / "src" / "core").mkdir(parents=True)

    (cnts_dir / "core.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CORE\n"
        "title: Core\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: Python 3.12\n"
        "source_path: src/core\n"
        "---\n"
        "# Core\n",
        encoding="utf-8",
    )
    (comps_dir / "existing.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-EXISTING\n"
        "title: Existing\n"
        "container: CNT-CORE\n"
        "status: active\n"
        "source_path: src/core\n"
        "---\n"
        "# Existing\n",
        encoding="utf-8",
    )

    # 1. Legacy affects / blast_radius rejected by JSON Schema
    legacy_delta = deltas_dir / "dlt-legacy.md"
    legacy_delta.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-098\n"
        "title: Legacy Delta\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: refactor\n"
        "  motivation: Test legacy fields\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CMP-EXISTING\n"
        "affects:\n"
        "  components:\n"
        "    - CMP-EXISTING\n"
        "blast_radius:\n"
        "  impacted_containers:\n"
        "    - CNT-CORE\n"
        "---\n"
        "# Legacy\n",
        encoding="utf-8",
    )
    legacy_errs = "\n".join(validator.validate_document(parse_spec_file(legacy_delta)))
    assert "affects" in legacy_errs and "blast_radius" in legacy_errs
    legacy_delta.unlink()

    # 2. Operation-aware catalog existence on mutations[].target
    (deltas_dir / "dlt-targets.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-099\n"
        "title: Target Validation Delta\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: feature\n"
        "  motivation: Test operation-aware target validation\n"
        "mutations:\n"
        "  - operation: add\n"
        "    target: CMP-NEW-ADDED\n"
        "  - operation: add\n"
        "    target: CAP-NEW-001\n"
        "  - operation: add\n"
        "    target: INV-NEW-001\n"
        "  - operation: modify\n"
        "    target: CMP-MISSING-MODIFIED\n"
        "---\n"
        "# Target Validation\n",
        encoding="utf-8",
    )

    report = validator.validate_directory(eidos_dir)
    assert report.schema_errors == {}
    broken = "\n".join(report.broken_references)
    assert "CMP-NEW-ADDED" not in broken
    assert "CAP-NEW-001" not in broken
    assert "INV-NEW-001" not in broken
    assert "CMP-MISSING-MODIFIED" in broken


def test_dlt_2026_086_fault_tolerant_frontmatter_model_and_cache_isolation(
    tmp_path: Path, validator: SpecValidator
) -> None:
    """DLT-2026-086 (# eidos:fixture): FrontmatterModel gracefully coerces incomplete/malformed nested fields
    (null technical block, shorthand invariant strings, inline components, non-dict decisions)
    without raising pydantic.ValidationError, and get_cached_spec_document isolates post-parse errors."""
    from eidos.core.index.graph.storage import get_cached_spec_document
    from eidos.core.spec.models import FrontmatterModel

    # 1. Fault-tolerant FrontmatterModel coercion on malformed/partial dicts
    fm = FrontmatterModel.model_validate(
        {
            "type": "tech/container",
            "id": ["CNT-LIST-ID"],
            "title": 123,
            "source_path": ["src/a", "src/b"],
            "technical": None,
            "invariants": [
                "INV-SHORTHAND-001",
                {"id": "INV-DICT-001", "rule": None, "test_binding": "tests/test_a.py::test_ok"},
            ],
            "decisions": [
                {"id": "DEC-PARTIAL-001", "rejected_alternatives": ["plain-string-alt", {"option": "OptB"}]},
                "non-dict-decision-ignored",
            ],
        }
    )
    assert fm.id is None
    assert fm.title == "123"
    assert fm.source_paths() == ["src/a", "src/b"]
    inv_ids = [inv.id for inv in fm.all_invariants()]
    assert inv_ids == ["INV-SHORTHAND-001", "INV-DICT-001"]
    assert fm.invariants[1].test_binding == "tests/test_a.py::test_ok"
    assert len(fm.all_decisions()) == 1
    assert fm.all_decisions()[0].rejected_alternatives[0].option == "plain-string-alt"

    # 2. Cached SpecDocument defensive copy prevents cross-reference errors from mutating cached parse errors
    spec_file = tmp_path / "sample.md"
    spec_file.write_text(
        "---\ntype: product/domain\nid: DOM-ISOLATION\ntitle: Isolation Domain\n---\n# Isolation Domain\n",
        encoding="utf-8",
    )
    doc1, _, _ = get_cached_spec_document(spec_file)
    assert doc1 is not None
    assert doc1.errors == []
    doc1.errors.append("Cross-ref error appended by caller")

    doc2, _, _ = get_cached_spec_document(spec_file)
    assert doc2 is not None
    assert doc2.errors == []


def test_adoc_path_reference_target_types_validation(tmp_path: Path, validator: SpecValidator) -> None:
    """Verify Group 1 (#5): .md path references in x-eidos-ref fields enforce target_types."""
    eidos_dir = tmp_path / "eidos"
    (eidos_dir / "domains" / "core" / "capabilities").mkdir(parents=True)
    (eidos_dir / "architecture" / "containers").mkdir(parents=True)
    (eidos_dir / "personas").mkdir(parents=True)
    (tmp_path / "src").mkdir(parents=True)

    # Create a product/domain spec and reference its .md path inside business.personas (which requires product/persona)
    dom_path = eidos_dir / "domains" / "core" / "domain.md"
    dom_path.write_text(
        "---\n"
        "type: product/domain\n"
        "id: DOM-CORE\n"
        "title: Core\n"
        "classification: core\n"
        "boundaries:\n"
        "  responsibilities:\n"
        "    - Core logic\n"
        "---\n# Core\n",
        encoding="utf-8",
    )
    cnt_path = eidos_dir / "architecture" / "containers" / "core.md"
    cnt_path.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CORE\n"
        "title: Core\n"
        "container_type: library\n"
        "runtime: Python\n"
        "source_path: src\n"
        "---\n# Core\n",
        encoding="utf-8",
    )
    cap_path = eidos_dir / "domains" / "core" / "capabilities" / "cap.md"
    cap_path.write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-CORE-001\n"
        "title: Cap\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "version: '1.0.0'\n"
        "business:\n"
        "  personas:\n"
        "    - eidos/domains/core/domain.md\n"
        "  jtbd: Test wrong .md target type\n"
        "technical:\n"
        "  containers:\n"
        "    - CNT-CORE\n"
        "---\n# Cap\n",
        encoding="utf-8",
    )

    rep = validator.validate_directory(eidos_dir)
    broken_str = "\n".join(rep.broken_references)
    assert "Invalid entity reference type in cap.md" in broken_str
    assert "eidos/domains/core/domain.md" in broken_str
    assert "product/persona" in broken_str


def _verify_pol_coverage_json(coverage_json_path: Path, src_dir: Path, repo_root: Path) -> None:
    """Enforce POL-STATEMENT-TEST-COVERAGE strictly >90.0% statement coverage on every individual Python module under src/eidos/."""
    import orjson

    cov_data = orjson.loads(coverage_json_path.read_bytes())
    files = cov_data.get("files", {})
    offenders: list[tuple[str, float]] = []
    for py_file in sorted(src_dir.rglob("*.py")):
        rel = py_file.relative_to(repo_root).as_posix()
        if rel == "src/eidos/_version.py" or rel.startswith("src/eidos/portal/frontend/"):
            continue
        entry = files.get(rel) or files.get(rel.replace("/", "\\"))
        pct = float(entry.get("summary", {}).get("percent_covered", 0.0)) if isinstance(entry, dict) else 0.0
        if pct <= 90.0:
            offenders.append((rel, pct))
    if offenders:
        rows = "\n".join(f"  | {rel} | {pct:.2f}% |" for rel, pct in offenders)
        raise AssertionError(
            "POL-STATEMENT-TEST-COVERAGE per-file statement coverage violation (every module must be strictly > 90.0%):\n"
            "  | Module | Coverage |\n"
            f"{rows}"
        )


def test_pol_statement_test_coverage(tmp_path, monkeypatch, validator):
    """Verify POL-STATEMENT-TEST-COVERAGE and INV-POL-STATEMENT-TEST-COVERAGE: policy spec, pyproject.toml coverage settings, CI per-file coverage.json enforcement, and edge-case branches across core/cli/vcs/plugin modules."""
    import importlib
    import importlib.metadata
    import subprocess
    import sys
    import tomllib

    from typer.testing import CliRunner

    from eidos.cli.main import app
    from eidos.core.index.ast.indexer import get_ast_indexer
    from eidos.core.index.graph.graph_index import get_architectural_index
    from eidos.core.index.sync import index_test_bindings
    from eidos.core.lifecycle.audit import AuditEngine
    from eidos.core.lifecycle.catalog import (
        _format_yaml_scalar_value,
        _set_frontmatter_scalar,
        _split_yaml_inline_comment,
        find_references_to_spec,
        find_spec_by_id_or_path,
    )
    from eidos.core.lifecycle.delta_engine import _resolve_git_baseline_sha, verify_delta_mutations
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import (
        _resolve_schema_node,
        _synthesize_example_value,
        create_spec,
        list_specs,
    )
    from eidos.core.spec.parser import (
        YamlError,
        _parse_spec_content,
        parse_spec_file,
        safe_dump_yaml,
        safe_load_yaml,
        split_frontmatter_and_body,
    )
    from eidos.core.spec.validator import ValidationReport
    from eidos.vcs.diff import (
        GitResolutionError,
        _resolve_base_and_merge_base,
        _scope_git_paths_to_subproject,
    )
    from eidos.vcs.drift import (
        ChangedFilesClassification,
        DriftCheckResult,
        detect_drift,
    )
    from eidos.vcs.invariants import InvariantTrace

    repo_root = Path(__file__).parent.parent

    # 1. Verify POL-STATEMENT-TEST-COVERAGE specification and pyproject.toml [tool.coverage]
    policy_path = repo_root / "eidos/policies/statement-test-coverage.md"
    assert policy_path.is_file()
    pol_doc = parse_spec_file(policy_path)
    assert pol_doc.doc_id == "POL-STATEMENT-TEST-COVERAGE"
    assert pol_doc.doc_type == "product/policy"
    assert pol_doc.frontmatter.get("status") == "active"
    assert pol_doc.frontmatter.get("category") == "testing"
    assert pol_doc.frontmatter.get("severity") == "blocking"
    assert not validator.validate_document(pol_doc)

    with open(repo_root / "pyproject.toml", "rb") as f:
        pyproj = tomllib.load(f)
    cov_cfg = pyproj.get("tool", {}).get("coverage", {})
    assert cov_cfg.get("run", {}).get("source") == ["src/eidos"]
    assert "src/eidos/_version.py" in cov_cfg.get("run", {}).get("omit", [])
    assert cov_cfg.get("report", {}).get("fail_under", 0) >= 90

    ci_workflow = (repo_root / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "--cov-report=json:coverage.json" in ci_workflow
    assert "pct <= 90.0" in ci_workflow

    import orjson

    src_eidos_dir = repo_root / "src/eidos"
    real_modules = [
        p.relative_to(repo_root).as_posix()
        for p in sorted(src_eidos_dir.rglob("*.py"))
        if p.relative_to(repo_root).as_posix() != "src/eidos/_version.py"
        and not p.relative_to(repo_root).as_posix().startswith("src/eidos/portal/frontend/")
    ]
    assert len(real_modules) >= 30

    cov_pass_json = tmp_path / "cov_pass.json"
    cov_pass_files = {rel: {"summary": {"percent_covered": 90.1}} for rel in real_modules}
    cov_pass_files["src/eidos/_version.py"] = {"summary": {"percent_covered": 0.0}}
    cov_pass_json.write_bytes(orjson.dumps({"files": cov_pass_files}))
    _verify_pol_coverage_json(cov_pass_json, src_eidos_dir, repo_root)

    # Strict > 90.0% check: exact 90.0% boundary or subsidized 85.0% module or missing entry must fail!
    cov_boundary_files = dict(cov_pass_files)
    cov_boundary_files[real_modules[0]] = {"summary": {"percent_covered": 90.0}}
    cov_boundary_json = tmp_path / "cov_boundary.json"
    cov_boundary_json.write_bytes(orjson.dumps({"files": cov_boundary_files}))
    with pytest.raises(AssertionError, match=r"strictly > 90\.0%"):
        _verify_pol_coverage_json(cov_boundary_json, src_eidos_dir, repo_root)

    cov_missing_files = {rel: {"summary": {"percent_covered": 99.5}} for rel in real_modules[1:]}
    cov_missing_json = tmp_path / "cov_missing.json"
    cov_missing_json.write_bytes(orjson.dumps({"files": cov_missing_files}))
    with pytest.raises(AssertionError, match=real_modules[0]):
        _verify_pol_coverage_json(cov_missing_json, src_eidos_dir, repo_root)

    cov_mod = sys.modules.get("coverage")
    cov_active = bool(
        (
            cov_mod is not None
            and getattr(cov_mod, "Coverage", None) is not None
            and cov_mod.Coverage.current() is not None
        )
        or any(arg == "--cov" or arg.startswith("--cov=") for arg in sys.argv)
    )
    live_cov_json = repo_root / "coverage.json"
    if live_cov_json.is_file() and not cov_active:
        _verify_pol_coverage_json(live_cov_json, src_eidos_dir, repo_root)

    # 2. src/eidos/__init__.py version fallback branches
    import eidos

    assert eidos.resolve_runtime_version(use_cache=False)
    orig_ver_mod = sys.modules.get("eidos._version")
    try:
        monkeypatch.setattr(
            subprocess,
            "run",
            lambda *_a, **_kw: (_ for _ in ()).throw(OSError("git unavailable")),
        )
        monkeypatch.setitem(sys.modules, "eidos._version", None)
        monkeypatch.setattr(importlib.metadata, "version", lambda _pkg: "9.9.9")
        importlib.reload(eidos)
        assert eidos.__version__ == "9.9.9"

        def _raise_pkg_not_found(_pkg: str) -> str:
            raise importlib.metadata.PackageNotFoundError(_pkg)

        monkeypatch.setattr(importlib.metadata, "version", _raise_pkg_not_found)
        importlib.reload(eidos)
        assert eidos.__version__ == "0.1.0"
    finally:
        monkeypatch.undo()
        if orig_ver_mod is not None:
            sys.modules["eidos._version"] = orig_ver_mod
        importlib.reload(eidos)

    # 3. src/eidos/core/spec/parser.py edge cases
    assert safe_load_yaml(None) is None
    assert safe_load_yaml(b"key: 42\n") == {"key": 42}
    assert safe_load_yaml("   \n  ") is None
    assert safe_load_yaml("\n---") is None
    with pytest.raises(YamlError):
        safe_load_yaml(12345)
    with pytest.raises(YamlError, match="multiple documents"):
        safe_load_yaml("a: 1\n---\nb: 2\n")

    import fast_yaml

    monkeypatch.setattr(fast_yaml, "safe_dump", lambda *_a, **_kw: (_ for _ in ()).throw(ValueError("emit err")))
    with pytest.raises(YamlError, match="emit err"):
        safe_dump_yaml({"a": 1})
    monkeypatch.undo()

    assert split_frontmatter_and_body("") == (None, "")
    fm_multi, _body_multi = split_frontmatter_and_body("---\n: invalid: [\n---\nvalid: true\n---\n# Title\n")
    assert fm_multi == ": invalid: ["

    empty_fm_doc = _parse_spec_content(tmp_path / "empty_fm.md", "---\n{}\n---\n# Heading\n")
    assert any("Missing YAML frontmatter" in e for e in empty_fm_doc.errors)

    # 4. src/eidos/core/lifecycle/initializer.py edge cases
    init_ws = tmp_path / "init_edge_ws"
    extra_leaf = init_ws / "eidos" / "architecture" / "custom_leaf"
    extra_leaf.mkdir(parents=True)
    ok_init, _, created_init = init_repository(init_ws, title="Edge Init", force=True)
    assert ok_init
    assert (extra_leaf / ".gitkeep") in created_init

    bad_adoc = init_ws / "eidos" / "domains" / "bad.md"
    bad_adoc.write_text(
        "---\ntype: product/capability\nid: CAP-BAD-1\ntitle: Bad\nstatus: active\ndomain: DOM-MISSING\nversion: '1.0.0'\n---\n# Bad\n",
        encoding="utf-8",
    )
    ok_bad, msg_bad, _ = init_repository(init_ws, title="Edge Init", force=True)
    assert not ok_bad
    assert "failed validation" in msg_bad

    # 5. src/eidos/core/lifecycle/catalog.py edge cases
    assert _format_yaml_scalar_value("\"unclosed'")
    assert _format_yaml_scalar_value("12345") == '"12345"'
    assert _split_yaml_inline_comment("'quoted # hash' # comment") == ("'quoted # hash'", " # comment")
    updated_raw = _set_frontmatter_scalar(
        "---\ntype: product/domain\ntitle: Old\n\n  nested_cont: 1\nstatus: active\n---\n# Body\n",
        "title",
        "New",
    )
    assert "title: New" in updated_raw
    assert find_spec_by_id_or_path(init_ws / "eidos", "   ") is None
    assert find_spec_by_id_or_path(init_ws / "eidos", "eidos/system.md") == (init_ws / "eidos" / "system.md").resolve()

    dlt_dir = init_ws / "eidos" / "deltas"
    arch_dir = dlt_dir / "archive"
    arch_dir.mkdir(parents=True, exist_ok=True)
    dlt_active = dlt_dir / "dlt-2026-777-active-1111.md"
    dlt_archived = arch_dir / "dlt-2026-777-old-2222.md"
    dlt_active.write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-777-ACTIVE-1111\ntitle: A\nstatus: proposed\nintent:\n  kind: feature\n  motivation: m\nmutations: []\n---\n# A\n",
        encoding="utf-8",
    )
    dlt_archived.write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-777-OLD-2222\ntitle: O\nstatus: applied\nintent:\n  kind: feature\n  motivation: m\nmutations: []\n---\n# O\n",
        encoding="utf-8",
    )
    assert find_spec_by_id_or_path(init_ws / "eidos", "DLT-2026-777") == dlt_active.resolve()

    malformed_applied_dlt = dlt_dir / "dlt-2026-778-malformed.md"
    malformed_applied_dlt.write_text(
        "---\nstatus: applied\n: bad_yaml: [\n---\nReferences SYS-EDGE-INIT\n", encoding="utf-8"
    )
    refs = find_references_to_spec(init_ws / "eidos", "SYS-EDGE-INIT", init_ws / "eidos" / "system.md")
    assert malformed_applied_dlt.resolve() not in refs

    # 6. src/eidos/core/lifecycle/scaffolder.py edge cases
    scaf_dir = tmp_path / "scaf_edge" / "eidos"
    init_repository(scaf_dir.parent, title="Scaf Edge")
    create_spec(scaf_dir, "exploration", "EXP-DUP-001", "First Spike")
    with pytest.raises(FileExistsError):
        create_spec(scaf_dir, "exploration", "EXP-DUP-001", "Duplicate Spike Having Different Slug")

    assert list_specs(tmp_path / "nonexistent_eidos_dir") == []
    assert list_specs(scaf_dir, type_filter="exp")

    assert _resolve_schema_node("not-a-dict", {}) == {}  # type: ignore[arg-type]
    assert _resolve_schema_node(
        {"$ref": "#/$defs/semver", "description": "override"}, {"semver": {"type": "string"}}
    ) == {
        "type": "string",
        "description": "override",
    }
    assert (
        _resolve_schema_node(
            {"$ref": "#/$defs/a"},
            {"a": {"$ref": "#/$defs/b"}, "b": {"$ref": "#/$defs/a", "type": "string"}},
        )["type"]
        == "string"
    )
    assert _synthesize_example_value("x", {"default": "dval"}, {}) == "dval"
    assert _synthesize_example_value("test_binding", {"type": "string"}, {}) == "tests/test_example.py::test_invariant"
    assert _synthesize_example_value("version", {"type": "string"}, {}) == "1.0.0"
    assert _synthesize_example_value("base_commit", {"type": "string"}, {}) == "a1b2c3d"
    assert _synthesize_example_value("flag", {"type": "boolean"}, {}) is True
    assert _synthesize_example_value("arr", {"type": "array"}, {}) == []
    assert _synthesize_example_value("obj", {"type": "object"}, {}) == {"example": "https://example.com"}
    assert _synthesize_example_value("unk", {}, {}) == "example_unk"

    # 7. src/eidos/cli/drift_commands.py & src/eidos/cli/index_commands.py CLI branches
    cli_runner = CliRunner()
    fake_drift = DriftCheckResult(
        is_clean=False,
        drift_detected=True,
        workflow_mode="direct",
        classification=ChangedFilesClassification(
            spec_files=["eidos/system.md"],
        ),
        validation_report=validator.validate_directory(init_ws / "eidos"),
        touched_components=["CMP-TEST"],
        unmapped_code_files=[],
        invariants=[
            InvariantTrace(
                invariant_id="INV-" + "X",
                rule="rule",
                spec_path="eidos/system.md",
                spec_id="SYS-TEST",
                test_binding="tests/test_x.py::test_x",
                has_test_coverage=False,
            )
        ],
        orphan_invariants=[("INV-" + "ORPHAN", "tests/test_x.py")],
        remediation_suggestions=["Fix drift"],
    )
    monkeypatch.setattr("eidos.cli.drift_commands.detect_drift", lambda **_kw: fake_drift)
    res_drift_rich = cli_runner.invoke(app, ["drift", "--path", str(tmp_path / "missing_eidos_dir"), "--warn-only"])
    assert res_drift_rich.exit_code == 0
    assert "NON-CODE SPECIFICATION DRIFT DETECTED" in res_drift_rich.stdout
    assert "Broken Cross-References" in res_drift_rich.stdout

    fake_inv_only = DriftCheckResult(
        is_clean=False,
        drift_detected=False,
        workflow_mode="direct",
        classification=ChangedFilesClassification(),
        validation_report=validator.validate_directory(scaf_dir),
        touched_components=[],
        unmapped_code_files=[],
        invariants=fake_drift.invariants,
        orphan_invariants=[],
        remediation_suggestions=["Fix invariant"],
    )
    monkeypatch.setattr("eidos.cli.drift_commands.detect_drift", lambda **_kw: fake_inv_only)
    res_inv_rich = cli_runner.invoke(app, ["drift", "--path", str(scaf_dir.parent), "--warn-only"])
    assert res_inv_rich.exit_code == 0
    assert "INVARIANT TRACEABILITY DRIFT DETECTED" in res_inv_rich.stdout
    monkeypatch.undo()

    # CLI index commands branches (search/find-symbol empty, semantic setup/sync/unknown)
    res_no_search = cli_runner.invoke(
        app, ["index", "search", "zzzznonexistentqxk999", "--no-semantic", "--path", str(scaf_dir)]
    )
    assert res_no_search.exit_code == 0
    assert "No architectural specifications matched" in res_no_search.stdout

    res_no_sym = cli_runner.invoke(app, ["index", "find-symbol", "ZzzzNonexistentSymbol999", "--path", str(scaf_dir)])
    assert res_no_sym.exit_code == 0
    assert "No symbols found" in res_no_sym.stdout

    res_bad_sem = cli_runner.invoke(app, ["index", "semantic", "invalid_action", "--path", str(scaf_dir)])
    assert res_bad_sem.exit_code == 1
    assert "Unknown semantic action" in res_bad_sem.stdout

    scaf_idx = get_architectural_index(eidos_dir=scaf_dir)
    monkeypatch.setattr(
        scaf_idx,
        "setup_semantic",
        lambda variant="quantized", force=False, progress_cb=None: {
            "variant": variant,
            "model_dir": str(scaf_dir),
            "downloaded": ["a"],
            "skipped": [],
        },
    )
    monkeypatch.setattr(
        scaf_idx,
        "sync_semantic",
        lambda force=False, progress_cb=None: {
            "duration_ms": 1.2,
            "encoded_entities": 2,
            "reused_entities": 1,
            "pruned_orphans": 0,
        },
    )
    monkeypatch.setattr("eidos.cli.index_commands.get_architectural_index", lambda eidos_dir=None: scaf_idx)
    assert cli_runner.invoke(app, ["index", "semantic", "setup"]).exit_code == 0
    assert cli_runner.invoke(app, ["index", "semantic", "setup", "--json"]).exit_code == 0
    assert cli_runner.invoke(app, ["index", "semantic", "sync"]).exit_code == 0
    assert cli_runner.invoke(app, ["index", "semantic", "sync", "--json"]).exit_code == 0

    def _fail_sem(**_kw):
        raise RuntimeError("sem failure")

    monkeypatch.setattr(scaf_idx, "setup_semantic", _fail_sem)
    monkeypatch.setattr(scaf_idx, "sync_semantic", _fail_sem)
    assert cli_runner.invoke(app, ["index", "semantic", "setup"]).exit_code == 1
    assert cli_runner.invoke(app, ["index", "semantic", "setup", "--json"]).exit_code == 1
    assert cli_runner.invoke(app, ["index", "semantic", "sync"]).exit_code == 1
    assert cli_runner.invoke(app, ["index", "semantic", "sync", "--json"]).exit_code == 1
    scaf_idx.close()
    monkeypatch.undo()

    # 8. src/eidos/core/index/sync/__init__.py & src/eidos/core/lifecycle/audit.py & delta_engine.py & vcs/diff.py & vcs/drift.py & plugin/installer.py
    git_ws = tmp_path / "cov_git_ws"
    git_ws.mkdir()
    init_git_repo(git_ws, user_name="t", user_email="t@eidos.ai")
    init_repository(git_ws, title="Cov Git")
    pkg_dir = git_ws / "src" / "pkg"
    pkg_dir.mkdir(parents=True)
    (pkg_dir / "__init__.py").write_text("from .helper import helper_fn\n", encoding="utf-8")
    (pkg_dir / "helper.py").write_text("def helper_fn() -> int:\n    return 1\n", encoding="utf-8")
    tests_dir = git_ws / "tests"
    tests_dir.mkdir()
    t_file = tests_dir / "test_pkg.py"
    t_file.write_text('def test_pkg():\n    """Verifies ' + "INV-" + 'COV-1."""\n    assert True\n', encoding="utf-8")

    cnt_f = create_spec(git_ws / "eidos", "container", "CNT-PKG", "Pkg Container")
    cnt_f.write_text(
        "---\ntype: tech/container\nid: CNT-PKG\ntitle: Pkg\nstatus: active\ncontainer_type: library\nruntime: Python\nsource_path: src/pkg\n---\n# Pkg\n\n## Public Surface\n* `helper_fn() -> int`\n",
        encoding="utf-8",
    )
    cmp_a = create_spec(git_ws / "eidos", "component", "CMP-PKG-INIT", "Pkg Init")
    cmp_a.write_text(
        "---\ntype: tech/component\nid: CMP-PKG-INIT\ntitle: PkgInit\nstatus: active\ncontainer: CNT-PKG\nsource_path: src/pkg/__init__.py\n---\n# PkgInit\n",
        encoding="utf-8",
    )
    cmp_b = create_spec(git_ws / "eidos", "component", "CMP-PKG-HELPER", "Pkg Helper")
    cmp_b.write_text(
        "---\ntype: tech/component\nid: CMP-PKG-HELPER\ntitle: PkgHelper\nstatus: active\ncontainer: CNT-PKG\nsource_path: src/pkg/*.py\n---\n# PkgHelper\n\n## Public Surface\n* `helper_fn() -> int`\n",
        encoding="utf-8",
    )
    assert validator.validate_directory(git_ws / "eidos").is_clean

    g_idx = get_architectural_index(repo_root=git_ws, eidos_dir=git_ws / "eidos")
    g_idx.sync(force=True)
    index_test_bindings(g_idx._get_connection(), get_ast_indexer(), t_file, "tests/test_pkg.py")
    g_idx.close()

    commit_all(git_ws, "initial")

    # Modify CMP-PKG-HELPER and commit a delta without base_commit so _resolve_git_baseline_sha uses git log fallback
    dlt_f = git_ws / "eidos" / "deltas" / "dlt-2026-901-cov-0001.md"
    dlt_f.write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-901-COV-0001\ntitle: Cov Delta\nstatus: proposed\nintent:\n  kind: feature\n  motivation: m\nmutations:\n  - operation: modify\n    target: eidos/architecture/components/pkg-helper.md\n    details: Replaced by CMP-PKG-INIT while updating CMP-PKG-HELPER.\n  - operation: modify\n    target: eidos/system.md\n    details: Touch system spec.\n  - operation: modify\n    target: SYS-DIFFERENT-99\n    details: Touch system by alias.\n  - operation: modify\n    target: ARCH-DIFFERENT-99\n    details: Touch architecture by alias.\n  - operation: modify\n    target: nonexistent/spec_target.md\n    details: Missing path target.\n  - operation: remove\n    target: eidos/architecture/components/pkg-init.md\n    details: Remove CMP-PKG-INIT replaced by CMP-PKG-HELPER.\ntombstone:\n  search_tokens:\n    - xy\n  allowed_reasons:\n    - path: src/pkg/helper.py\n      reason: allowed\n---\n# Delta\n",
        encoding="utf-8",
    )
    commit_all(git_ws, "add delta")

    digest = _resolve_git_baseline_sha(
        git_ws / "eidos",
        dlt_f,
        "CMP-PKG-HELPER",
        cmp_b,
        rev_cache={},
        blob_cache={},
    )
    assert digest is not None

    # Fallback rev scan in _resolve_git_baseline_sha when rev_cache was pre-populated without fallback
    _resolve_git_baseline_sha(
        git_ws / "eidos",
        dlt_f,
        "CMP-NONEXISTENT-99",
        cmp_b,
        rev_cache={dlt_f: ["HEAD"]},
        blob_cache={},
    )
    verify_delta_mutations(git_ws / "eidos", "DLT-2026-901-COV-0001")

    auditor = AuditEngine(repo_root=git_ws, eidos_dir=git_ws / "eidos")
    audit_rep = auditor.audit_delta("DLT-2026-901-COV-0001")
    assert audit_rep.delta_id == "DLT-2026-901-COV-0001"
    assert auditor._scan_and_classify_references(set(), set(), dlt_f, {}) == ([], [])
    auditor._check_graph_integrity({"CMP-PKG-INIT"}, "DLT-2026-901-COV-0001", index=None)
    assert auditor._is_delta_applied(Path("eidos/deltas/dlt-2026-901-cov-0001.md")) is False
    assert auditor._is_delta_applied(Path("eidos/deltas/nonexistent.md")) is False

    # Branch drift evaluation with path target in delta (non-uncommitted)
    drift_branch_res = detect_drift(
        git_ws, base_ref="HEAD~1", head_ref="HEAD", eidos_dir=git_ws / "eidos", uncommitted=False
    )
    assert drift_branch_res.workflow_mode == "planned"

    # Fallback candidate scan and shallow clone error in _resolve_base_and_merge_base
    monkeypatch.setattr("eidos.vcs.diff._resolve_base_ref", lambda repo, base_ref=None: "origin/main")
    monkeypatch.setattr(
        "eidos.vcs.diff._resolve_merge_base",
        lambda repo, base, head="HEAD", fail_loudly=False: "deadbeef" if base == "HEAD~1" else None,
    )
    assert _resolve_base_and_merge_base(git_ws, None, "HEAD") == ("HEAD~1", "deadbeef", False)
    monkeypatch.setattr("eidos.vcs.diff._resolve_merge_base", lambda repo, base, head="HEAD", fail_loudly=False: None)
    assert _resolve_base_and_merge_base(git_ws, None, "HEAD") == (None, None, True)
    (git_ws / ".git" / "shallow").write_text("deadbeef\n", encoding="utf-8")
    with pytest.raises(GitResolutionError, match="shallow"):
        _resolve_base_and_merge_base(git_ws, None, "HEAD")
    (git_ws / ".git" / "shallow").unlink()
    monkeypatch.undo()

    # SpecValidator schema reference & contract verification edge cases
    rep_v = ValidationReport()
    validator._validate_schema_references(
        {
            "x-eidos-ref": {"target_types": ["product/domain"], "entity_label": "domain"},
            "oneOf": [{"properties": {"sub": {"x-eidos-ref": {"target_types": ["product/domain"]}}}}],
        },
        ["CMP-PKG-INIT"],
        "domains",
        pol_doc,
        {"CMP-PKG-INIT"},
        rep_v,
        {"CMP-PKG-INIT": "tech/component"},
    )
    validator._validate_schema_references(
        {
            "oneOf": [{"properties": {"sub": {"x-eidos-ref": {"target_types": ["product/domain"]}}}}],
        },
        {"sub": "CMP-PKG-INIT"},
        "domains",
        pol_doc,
        {"CMP-PKG-INIT"},
        rep_v,
        {"CMP-PKG-INIT": "tech/component"},
    )
    validator._check_eidos_ref(
        {"entity_label": "target"},
        "CMP-PKG-INIT",
        "mutations.target",
        pol_doc,
        {"CMP-PKG-INIT"},
        rep_v,
        {"CMP-PKG-INIT": "product/domain"},
    )
    bad_yaml_spec = tmp_path / "bad_contract_spec.yaml"
    bad_yaml_spec.write_text(": invalid_yaml: [\n", encoding="utf-8")
    validator._verify_rest_openapi_contract(pol_doc, bad_yaml_spec, rep_v)
    validator._verify_json_schema_contract(pol_doc, bad_yaml_spec, rep_v)
    non_dict_spec = tmp_path / "list_contract_spec.yaml"
    non_dict_spec.write_text("- item1\n- item2\n", encoding="utf-8")
    validator._verify_rest_openapi_contract(pol_doc, non_dict_spec, rep_v)
    validator._verify_json_schema_contract(pol_doc, non_dict_spec, rep_v)
    validator._verify_grpc_proto_contract(pol_doc, tmp_path / "missing_proto.proto", rep_v)
    assert len(rep_v.broken_references) >= 6

    scoped = _scope_git_paths_to_subproject(
        ["", "packages/api/src/a.py", "packages/api/nested/b.py", "other/c.py"],
        git_ws / "packages" / "api",
        git_ws,
        ("nested/",),
    )
    assert scoped == ["src/a.py"]


def test_safe_dump_yaml_fast_yaml_08_compatibility():
    """Verify INV-SPEC-VALIDATION: safe_dump_yaml and spec schema introspection run natively on fastyaml-rs >= 0.8.0."""
    import importlib.metadata

    import orjson
    from typer.testing import CliRunner

    from eidos.cli.main import app
    from eidos.core.lifecycle.scaffolder import get_spec_schema_info
    from eidos.core.spec.parser import YamlError, safe_dump_yaml

    ver_parts = tuple(int(p) for p in importlib.metadata.version("fastyaml-rs").split(".")[:2])
    assert ver_parts >= (0, 8)

    dumped_unicode = safe_dump_yaml({"title": "Café — Δ", "items": ["a", "b"]})
    assert "Café — Δ" in dumped_unicode
    assert "- a" in dumped_unicode and "- b" in dumped_unicode

    dumped_opts = safe_dump_yaml({"b": 1, "a": 2}, sort_keys=True, indent=4, explicit_start=True)
    assert dumped_opts.startswith("---\n")
    assert dumped_opts.index("a:") < dumped_opts.index("b:")

    with pytest.raises(YamlError):
        safe_dump_yaml({"a": 1}, allow_unicode=True)

    schemas = get_spec_schema_info()
    assert isinstance(schemas, list) and len(schemas) == 18

    runner = CliRunner()
    res_list = runner.invoke(app, ["spec", "schema"])
    assert res_list.exit_code == 0, res_list.output
    assert "18 types" in res_list.output

    res_comp = runner.invoke(app, ["spec", "schema", "component", "--json"])
    assert res_comp.exit_code == 0, res_comp.output
    assert orjson.loads(res_comp.stdout)["type"] == "tech/component"


def test_design_screen_client_path_and_ownership_enforcement(tmp_path: Path):
    """Verify INV-DESIGN-SCREEN-CLIENT-OWNERSHIP: client-scoped screen paths, required --client scaffolding, and active client ownership."""
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec

    # 0. eidos init must not scaffold a flat top-level eidos/design/screens/ directory
    fresh_repo = tmp_path / "fresh_init_repo"
    init_ok, init_msg, _ = init_repository(fresh_repo, title="Fresh Init")
    assert init_ok, init_msg
    assert not (fresh_repo / "eidos" / "design" / "screens").exists()

    eidos_dir = tmp_path / "eidos"
    (eidos_dir / "design" / "systems" / "core").mkdir(parents=True)
    (eidos_dir / "design" / "systems" / "core" / "tokens.json").write_text(
        '{"color": {"brand": {"$value": "#0052cc", "$type": "color"}}}',
        encoding="utf-8",
    )
    (eidos_dir / "design" / "systems" / "core" / "system.md").write_text(
        "---\ntype: design/system\nid: DS-CORE\ntitle: Core DS\nstatus: active\n"
        "tokens:\n  spec_format: w3c_design_tokens\n  manifest: tokens.json\n---\n# Core DS\n",
        encoding="utf-8",
    )
    (eidos_dir / "design" / "clients" / "web-app").mkdir(parents=True)
    clt_file = eidos_dir / "design" / "clients" / "web-app" / "client.md"
    clt_file.write_text(
        "---\ntype: design/client\nid: CLT-WEB-APP\ntitle: Web App\nstatus: active\n"
        "platform: web\ndesign_system: DS-CORE\nscreens: []\n---\n# Web App\n",
        encoding="utf-8",
    )

    # 1. Scaffolding a screen without --client must raise ValueError (no silent default)
    with pytest.raises(ValueError, match="--client"):
        create_spec(eidos_dir, "screen", "SCR-ORPHAN", "Orphan Screen")
    with pytest.raises(ValueError, match="Invalid --client"):
        create_spec(eidos_dir, "screen", "SCR-BAD-CLT", "Bad Client", client="---")

    # 2. Misplaced screen under flat eidos/design/screens/ fails validation
    bad_dir = eidos_dir / "design" / "screens"
    bad_dir.mkdir(parents=True)
    bad_scr = bad_dir / "flat.md"
    bad_scr.write_text(
        "---\ntype: design/screen\nid: SCR-FLAT\ntitle: Flat Screen\nroute: /flat\nstatus: draft\n---\n# Flat\n",
        encoding="utf-8",
    )
    validator = SpecValidator()
    rep_bad = validator.validate_directory(eidos_dir)
    assert not rep_bad.is_clean
    assert any("INV-DESIGN-SCREEN-CLIENT-OWNERSHIP" in err for errs in rep_bad.schema_errors.values() for err in errs)
    bad_scr.unlink()

    # 3. Client-scoped draft screen passes without being claimed in CLT-*.screens yet
    scr_file = create_spec(eidos_dir, "screen", "SCR-DASHBOARD", "Dashboard", client="CLT-WEB-APP")
    assert scr_file == eidos_dir / "design" / "clients" / "web-app" / "screens" / "dashboard.md"
    rep_draft = validator.validate_directory(eidos_dir)
    assert rep_draft.is_clean, (
        f"Expected draft client-scoped screen to pass, got {rep_draft.schema_errors} / {rep_draft.broken_references}"
    )

    # 4. Promoting screen to status: active without adding it to CLT-*.screens fails as blocking error
    scr_file.write_text(
        scr_file.read_text(encoding="utf-8").replace("status: draft", "status: active"), encoding="utf-8"
    )
    rep_orphan = validator.validate_directory(eidos_dir)
    assert not rep_orphan.is_clean
    assert any("INV-DESIGN-SCREEN-CLIENT-OWNERSHIP" in b and "SCR-DASHBOARD" in b for b in rep_orphan.broken_references)

    # 5. Claiming by SCR-* ID passes validation
    clt_file.write_text(
        clt_file.read_text(encoding="utf-8").replace("screens: []", "screens:\n  - SCR-DASHBOARD"),
        encoding="utf-8",
    )
    assert validator.validate_directory(eidos_dir).is_clean

    # 6. Claiming by relative .md path also passes (including subdirectory validation)
    clt_file.write_text(
        clt_file.read_text(encoding="utf-8").replace(
            "screens:\n  - SCR-DASHBOARD",
            "screens:\n  - eidos/design/clients/web-app/screens/dashboard.md",
        ),
        encoding="utf-8",
    )
    assert validator.validate_directory(eidos_dir).is_clean
    assert validator.validate_directory(eidos_dir / "design" / "clients" / "web-app" / "screens").is_clean


def test_agent_memory_schema_defs_and_nonblocking_isolation(tmp_path):
    """Verify INV-AGENT-MEMORY-SCHEMA-ISOLATION: agent/memory schema, defs.yaml graduated_from MEM-*,
    AssetLocator template, create_spec redirect, parent-first path inference, and non-blocking target exemption."""
    from typer.testing import CliRunner

    from eidos.cli.main import app
    from eidos.core.lifecycle.scaffolder import _scan_live_specs_by_id, create_spec
    from eidos.core.spec.models import infer_entity_type_from_path
    from eidos.core.spec.parser import parse_spec_file
    from eidos.core.workspace.assets import get_spec_template_path, render_spec_template

    # 1. Parent-first path inference must map top-level eidos/memory/ to MEM-* without colliding on domains/memory/
    assert infer_entity_type_from_path("eidos/memory/mem-real-sqlite-a3f9.md") == (
        "MEM-",
        "agent/memory",
        "MEM-REAL-SQLITE-A3F9",
    )
    assert infer_entity_type_from_path("eidos/memory/archive/mem-old-1122.md") == (
        "MEM-",
        "agent/memory",
        "MEM-OLD-1122",
    )
    assert infer_entity_type_from_path("packages/api/eidos/memory/note-no-prefix.md") == (
        "MEM-",
        "agent/memory",
        "MEM-NOTE-NO-PREFIX",
    )
    assert infer_entity_type_from_path("eidos/domains/memory/domain.md") == (
        "DOM-",
        "product/domain",
        "DOM-MEMORY",
    )

    # 2. AssetLocator template resolution for agent/memory and memory aliases
    assert get_spec_template_path("agent/memory").name == "memory.template.md"
    assert get_spec_template_path("memory").name == "memory.template.md"
    rendered_tpl = render_spec_template("agent/memory", heading="Real SQLite")
    assert "# Memory: Real SQLite" in rendered_tpl
    assert "## Guidance" in rendered_tpl and "## Why" in rendered_tpl

    # 3. Build a temporary catalog exercising schema positive/negative cases, defs.yaml graduated_from: MEM-*,
    #    broken targets.paths (.md), missing targets.entities, deprecated target entity, and --fail-on-warnings
    eidos_dir = tmp_path / "eidos"
    (eidos_dir / "architecture" / "containers").mkdir(parents=True)
    (eidos_dir / "domains" / "core").mkdir(parents=True)
    (eidos_dir / "memory" / "archive").mkdir(parents=True)
    (tmp_path / "src" / "app").mkdir(parents=True)
    (tmp_path / "src" / "app" / "core.py").write_text("def run():\n    return 1\n", encoding="utf-8")

    (eidos_dir / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-MEM-001\ntitle: Mem Demo\nstatus: active\narchetypes: [library]\n---\n# System: Mem Demo\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "core" / "domain.md").write_text(
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core\nstatus: active\nclassification: core\n---\n# Domain: Core\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "legacy.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-LEGACY\n"
        "title: Legacy Container\n"
        "status: deprecated\n"
        "container_type: library\n"
        "runtime: Python\n"
        "source_path: src/app\n"
        "domain: DOM-CORE\n"
        "---\n# Legacy\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "app.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-APP\n"
        "title: App Container\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: Python\n"
        "source_path: src/app\n"
        "domain: DOM-CORE\n"
        "decisions:\n"
        "  - id: DEC-SQLITE-REAL\n"
        "    title: Use real SQLite in tests\n"
        "    decision: Always use tmp_path SQLite.\n"
        "    rationale: Avoids mock FTS5 drift.\n"
        "    graduated_from: MEM-REAL-SQLITE-A3F9\n"
        "---\n# Container: App\n\n## Public Surface\n* `run`\n",
        encoding="utf-8",
    )
    # Valid active memory with broken deleted .md target, missing entity ID, and deprecated entity ID
    (eidos_dir / "memory" / "mem-real-sqlite-a3f9.md").write_text(
        "---\n"
        "type: agent/memory\n"
        "id: MEM-REAL-SQLITE-A3F9\n"
        "title: Never mock SQLite in index tests\n"
        "category: feedback\n"
        "status: active\n"
        "summary: Use tmp_path SQLite DBs instead of mocking core.md\n"
        "targets:\n"
        "  entities:\n"
        "    - CMP-REMOVED-COMPONENT\n"
        "    - CNT-LEGACY\n"
        "  paths:\n"
        "    - eidos/architecture/components/removed.md\n"
        "    - src/deleted_module.py\n"
        "verified_at: '2026-11-24'\n"
        "verified_commit: null\n"
        "expires_at: null\n"
        "promoted_to: null\n"
        "---\n# Memory: Never mock SQLite\n\n## Guidance\nUse tmp_path.\n\n## Why\nMocking misses triggers.\n",
        encoding="utf-8",
    )
    # Valid promoted archived memory referencing embedded DEC-*
    (eidos_dir / "memory" / "archive" / "mem-promoted-9b12.md").write_text(
        "---\n"
        "type: agent/memory\n"
        "id: MEM-PROMOTED-9B12\n"
        "title: Promoted lesson\n"
        "category: project\n"
        "status: promoted\n"
        "summary: Graduated into DEC-SQLITE-REAL.\n"
        "verified_at: '2026-11-24'\n"
        "expires_at: '2026-12-01'\n"
        "promoted_to: DEC-SQLITE-REAL\n"
        "---\n# Memory: Promoted\n\n## Guidance\nSee DEC-SQLITE-REAL.\n",
        encoding="utf-8",
    )

    # create_spec must reject memory / agent/memory with redirect to eidos memory add
    for bad_type in ("memory", "agent/memory"):
        with pytest.raises(ValueError, match="eidos memory add"):
            create_spec(eidos_dir, bad_type, "MEM-TEST-1111", "Should fail")

    # _scan_live_specs_by_id must exclude top-level eidos/memory/
    live_ids = _scan_live_specs_by_id(eidos_dir)
    assert "MEM-REAL-SQLITE-A3F9" not in live_ids
    assert "CNT-APP" in live_ids

    # Full validation must pass cleanly with zero broken_references and zero ValidationReport.warnings
    sv = SpecValidator()
    report = sv.validate_directory(eidos_dir, check_import_boundaries=False)
    assert report.is_clean, f"Errors: {report.schema_errors}, Broken: {report.broken_references}"
    assert report.broken_references == []
    assert report.warnings == []

    # CLI 'eidos validate --fail-on-warnings' must exit 0 even with broken/deprecated memory targets
    res_cli = CliRunner().invoke(app, ["validate", str(eidos_dir), "--fail-on-warnings", "--json"])
    assert res_cli.exit_code == 0, res_cli.output

    # 4. Negative schema enforcement checks: reject 'user' category, 'promoted' without promoted_to, >220 summary
    bad_cases = [
        (
            "mem-bad-user.md",
            "---\ntype: agent/memory\nid: MEM-BAD-USER-1111\ntitle: Style\ncategory: user\nstatus: active\nsummary: Short.\nverified_at: '2026-11-24'\n---\n# Bad\n",
        ),
        (
            "mem-bad-promoted.md",
            "---\ntype: agent/memory\nid: MEM-BAD-PROM-2222\ntitle: Promoted\ncategory: feedback\nstatus: promoted\nsummary: Missing target.\nverified_at: '2026-11-24'\npromoted_to: null\n---\n# Bad\n",
        ),
        (
            "mem-bad-summary.md",
            f"---\ntype: agent/memory\nid: MEM-BAD-SUM-3333\ntitle: Long\ncategory: reference\nstatus: draft\nsummary: '{'x' * 221}'\nverified_at: '2026-11-24'\n---\n# Bad\n",
        ),
    ]
    for fname, content in bad_cases:
        bad_p = tmp_path / fname
        bad_p.write_text(content, encoding="utf-8")
        doc = parse_spec_file(bad_p)
        errs = sv.validate_document(doc, root_dir=eidos_dir)
        assert not doc.is_valid and errs, f"Expected {fname} to fail agent/memory schema validation"


def test_no_silent_broad_except_or_devnull_worker_subprocesses() -> None:
    """Guardrail preventing silent broad exception swallowing, DEVNULL Popen stderr, and multi-statement python -c strings."""
    import ast

    def _is_devnull_expr(expr: ast.AST | None) -> bool:
        return (isinstance(expr, ast.Attribute) and expr.attr == "DEVNULL") or (
            isinstance(expr, ast.Name) and expr.id == "DEVNULL"
        )

    def _extract_str_fragments(expr: ast.AST | None, bindings: dict[str, ast.AST], depth: int = 0) -> str:
        if expr is None or depth > 6:
            return ""
        if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
            return expr.value
        if isinstance(expr, ast.JoinedStr):
            return "".join(_extract_str_fragments(v, bindings, depth + 1) for v in expr.values)
        if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
            return _extract_str_fragments(expr.left, bindings, depth + 1) + _extract_str_fragments(
                expr.right, bindings, depth + 1
            )
        if isinstance(expr, ast.Name) and expr.id in bindings:
            return _extract_str_fragments(bindings[expr.id], bindings, depth + 1)
        return ""

    def _is_broad_exc_type(exc_type: ast.AST | None) -> bool:
        if exc_type is None:
            return True
        if isinstance(exc_type, ast.Name):
            return exc_type.id in ("Exception", "BaseException")
        if isinstance(exc_type, ast.Tuple):
            return any(_is_broad_exc_type(e) for e in exc_type.elts)
        return False

    src_root = Path(__file__).resolve().parent.parent / "src" / "eidos"
    violations: list[str] = []

    for py_file in sorted(src_root.rglob("*.py")):
        rel = py_file.relative_to(src_root.parent.parent).as_posix()
        if rel.startswith("src/eidos/portal/frontend/"):
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=rel)

        parent_map: dict[ast.AST, ast.AST] = {}
        for parent in ast.walk(tree):
            for child in ast.iter_child_nodes(parent):
                parent_map[child] = parent

        def _enclosing_func(
            node: ast.AST,
            pmap: dict[ast.AST, ast.AST] = parent_map,
        ) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
            cur = pmap.get(node)
            while cur is not None:
                if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    return cur
                cur = pmap.get(cur)
            return None

        def _collect_local_bindings(fn_node: ast.AST | None) -> dict[str, ast.AST]:
            bindings: dict[str, ast.AST] = {}
            if fn_node is None:
                return bindings
            for sub in ast.walk(fn_node):
                if isinstance(sub, ast.Assign) and len(sub.targets) == 1 and isinstance(sub.targets[0], ast.Name):
                    bindings[sub.targets[0].id] = sub.value
                elif isinstance(sub, ast.AnnAssign) and isinstance(sub.target, ast.Name) and sub.value is not None:
                    bindings[sub.target.id] = sub.value
            return bindings

        for node in ast.walk(tree):
            # 1. Ban bare except: and silent `except Exception/BaseException: pass/continue`
            if isinstance(node, ast.ExceptHandler):
                if node.type is None:
                    violations.append(f"{rel}:{node.lineno}: bare 'except:' is forbidden")
                elif (
                    _is_broad_exc_type(node.type)
                    and len(node.body) == 1
                    and isinstance(node.body[0], (ast.Pass, ast.Continue))
                ):
                    violations.append(f"{rel}:{node.lineno}: silent broad 'except ...: pass/continue' is forbidden")

            # 2. Ban contextlib.suppress(Exception/BaseException) outside __del__
            if isinstance(node, ast.Call):
                fn = node.func
                is_suppress = (isinstance(fn, ast.Attribute) and fn.attr == "suppress") or (
                    isinstance(fn, ast.Name) and fn.id == "suppress"
                )
                enclosing = _enclosing_func(node)
                if is_suppress and (enclosing is None or enclosing.name != "__del__"):
                    for arg in node.args:
                        if _is_broad_exc_type(arg):
                            violations.append(
                                f"{rel}:{node.lineno}: contextlib.suppress(Exception/BaseException) outside __del__ is forbidden"
                            )

                # 3. Ban unconditional subprocess.Popen(..., stderr=DEVNULL) — including via **kwargs dicts
                is_popen = (isinstance(fn, ast.Attribute) and fn.attr == "Popen") or (
                    isinstance(fn, ast.Name) and fn.id == "Popen"
                )
                if is_popen:
                    local_bindings = _collect_local_bindings(enclosing)
                    for kw in node.keywords:
                        if kw.arg == "stderr" and _is_devnull_expr(kw.value):
                            violations.append(
                                f"{rel}:{node.lineno}: subprocess.Popen(..., stderr=DEVNULL) hides worker crashes"
                            )
                        elif kw.arg is None:
                            dict_node = local_bindings.get(kw.value.id) if isinstance(kw.value, ast.Name) else kw.value
                            if isinstance(dict_node, ast.Dict):
                                for k_node, v_node in zip(dict_node.keys, dict_node.values, strict=False):
                                    if (
                                        isinstance(k_node, ast.Constant)
                                        and k_node.value == "stderr"
                                        and _is_devnull_expr(v_node)
                                    ):
                                        violations.append(
                                            f"{rel}:{node.lineno}: subprocess.Popen(..., **kwargs) sets stderr=DEVNULL"
                                        )

                    # 4. Ban multi-statement control flow inside `python -c "..."` strings (including local f-string vars)
                    if node.args and isinstance(node.args[0], (ast.List, ast.Tuple)):
                        elts = node.args[0].elts
                        for idx_elt, elt in enumerate(elts[:-1]):
                            if isinstance(elt, ast.Constant) and elt.value == "-c":
                                code_text = _extract_str_fragments(elts[idx_elt + 1], local_bindings)
                                for kw_tok in ("try:", "except ", "for ", "while ", "if ", "def ", "class "):
                                    if kw_tok in code_text:
                                        violations.append(
                                            f"{rel}:{node.lineno}: multi-statement '{kw_tok.strip()}' in python -c string"
                                        )

    assert not violations, "Boundary / silent-failure guardrails violated:\n" + "\n".join(
        f"  - {v}" for v in violations
    )
