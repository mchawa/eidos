"""Tests for Public Surface AST extraction/verification, polyglot test_binding validation, and source-path checks."""

from __future__ import annotations

from pathlib import Path

import pytest

from eidos.core.spec.validator import SpecValidator
from tests._helpers import init_git_repo, run_git


@pytest.fixture
def validator() -> SpecValidator:
    return SpecValidator()


def test_custom_spec_root_under_parent_src_and_subdirectory_validation(
    tmp_path: Path, validator: SpecValidator
) -> None:
    """DLT-2026-049: Verify validate_directory resolves (spec_root, repo_root) for custom '--path specs/'
    and subdirectory 'specs/architecture' even when repo is under a parent 'src/' directory."""
    repo_root = tmp_path / "src" / "my_repo"
    specs_dir = repo_root / "specs"
    cnts_dir = specs_dir / "architecture" / "containers"
    comps_dir = specs_dir / "architecture" / "components"
    cnts_dir.mkdir(parents=True)
    comps_dir.mkdir(parents=True)
    (repo_root / "src" / "app").mkdir(parents=True)
    (repo_root / "src" / "app" / "worker.py").write_text("class Worker:\n    pass\n", encoding="utf-8")

    (cnts_dir / "app.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CUSTOM-APP\n"
        "title: Custom App\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src/app\n"
        "---\n"
        "# Custom App\n",
        encoding="utf-8",
    )
    (comps_dir / "worker.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-CUSTOM-WORKER\n"
        "title: Custom Worker\n"
        "container: CNT-CUSTOM-APP\n"
        "status: active\n"
        "source_path: src/app/worker.py\n"
        "---\n"
        "# Custom Worker\n",
        encoding="utf-8",
    )

    # 1. Validate custom spec root 'specs/' directly
    report_root = validator.validate_directory(specs_dir)
    assert report_root.is_clean, (
        f"Custom specs/ root validation failed: {report_root.schema_errors}, {report_root.broken_references}"
    )
    assert "CNT-CUSTOM-APP" in report_root.entity_index
    assert "CMP-CUSTOM-WORKER" in report_root.entity_index

    # 2. Validate subdirectory 'specs/architecture' directly
    report_subdir = validator.validate_directory(specs_dir / "architecture")
    assert report_subdir.is_clean, (
        f"Subdirectory specs/architecture validation failed: {report_subdir.schema_errors}, {report_subdir.broken_references}"
    )


def test_component_source_path_ui_test_bindings_and_invariant_test_binding_validation(
    tmp_path: Path, validator: SpecValidator
) -> None:
    """DLT-2026-059 (# eidos:fixture): Verify SpecValidator checks active CMP-* source_path, UIC-* test_bindings,
    and INV-* test_binding (file::func) file and symbol existence on disk."""
    eidos_dir = tmp_path / "eidos"
    cnts_dir = eidos_dir / "architecture" / "containers"
    uic_dir = eidos_dir / "design" / "systems" / "core" / "components"
    pols_dir = eidos_dir / "policies"
    src_dir = tmp_path / "src" / "app"
    tests_dir = tmp_path / "tests"
    for d in (cnts_dir, uic_dir, pols_dir, src_dir, tests_dir):
        d.mkdir(parents=True)

    (src_dir / "real.py").write_text("def run():\n    return True\n", encoding="utf-8")
    (tests_dir / "test_app.py").write_text("def test_existing_rule():\n    assert True\n", encoding="utf-8")

    # 1. Container with one valid standalone component source_path and one missing standalone component source_path
    comps_dir = eidos_dir / "architecture" / "components"
    comps_dir.mkdir(parents=True, exist_ok=True)
    cnt_file = cnts_dir / "app.md"
    cnt_file.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-APP\n"
        "title: App\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src/app\n"
        "---\n"
        "# App\n",
        encoding="utf-8",
    )
    (comps_dir / "valid.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-VALID\n"
        "title: ValidComp\n"
        "container: CNT-APP\n"
        "status: active\n"
        "source_path: src/app/real.py\n"
        "---\n"
        "# ValidComp\n",
        encoding="utf-8",
    )
    (comps_dir / "broken.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-BROKEN-SRC\n"
        "title: BrokenComp\n"
        "container: CNT-APP\n"
        "status: active\n"
        "source_path: src/app/missing.py\n"
        "---\n"
        "# BrokenComp\n",
        encoding="utf-8",
    )

    # 2. UI Component with broken invariant test_binding file
    uic_file = uic_dir / "btn.md"
    uic_file.write_text(
        "---\n"
        "type: design/ui-component\n"
        "id: UIC-BTN\n"
        "title: Button\n"
        "design_system: DS-CORE\n"
        "status: active\n"
        "category: actions\n"
        "variants:\n"
        "  - name: primary\n"
        "    description: Primary button\n"
        "states:\n"
        "  - default\n"
        "invariants:\n"
        "  - id: INV-UIC-BTN-001\n"
        "    rule: Button must pass unit test.\n"
        "    test_binding: tests/test_missing_ui.py::test_btn\n"
        "---\n"
        "# Button\n",
        encoding="utf-8",
    )

    # 3. Policy with one valid INV-* test_binding, one missing file, and one missing symbol
    pol_file = pols_dir / "pol.md"
    pol_file.write_text(
        "---\n"
        "type: product/policy\n"
        "id: POL-001-TEST\n"
        "title: Test Policy\n"
        "category: architecture\n"
        "severity: blocking\n"
        "status: active\n"
        "invariants:\n"
        "  - id: INV-OK\n"
        "    rule: Valid binding\n"
        "    test_binding: tests/test_app.py::test_existing_rule\n"
        "  - id: INV-MISSING-FILE\n"
        "    rule: Missing file\n"
        "    test_binding: tests/no_such_file.py::test_x\n"
        "  - id: INV-MISSING-SYM\n"
        "    rule: Missing symbol\n"
        "    test_binding: tests/test_app.py::test_nonexistent_symbol\n"
        "---\n"
        "# Policy\n",
        encoding="utf-8",
    )

    report = validator.validate_directory(eidos_dir)
    broken_text = "\n".join(report.broken_references)
    assert "CMP-VALID" not in broken_text
    assert "CMP-BROKEN-SRC" in broken_text and "src/app/missing.py" in broken_text
    assert "INV-UIC-BTN-001" in broken_text and "tests/test_missing_ui.py" in broken_text
    assert "INV-OK" not in broken_text
    assert "INV-MISSING-FILE" in broken_text and "tests/no_such_file.py" in broken_text
    assert "INV-MISSING-SYM" in broken_text and "test_nonexistent_symbol" in broken_text


def test_design_system_w3c_dtcg_manifest_and_acyclic_inheritance(tmp_path: Path, validator: SpecValidator) -> None:
    """DLT-2026-064 (INV-W3C-DTCG-COMPLIANCE): Verify SpecValidator validates W3C DTCG tokens.manifest
    existence and $value/$type structure and detects circular extends chains."""
    eidos_dir = tmp_path / "eidos"
    ds_a_dir = eidos_dir / "design" / "systems" / "brand_a"
    ds_b_dir = eidos_dir / "design" / "systems" / "brand_b"
    ds_a_dir.mkdir(parents=True)
    ds_b_dir.mkdir(parents=True)

    # DS-A has malformed token missing $value and extends DS-B
    (ds_a_dir / "tokens.json").write_text(
        '{"color": {"primary": {"hex": "#ffffff"}}}',
        encoding="utf-8",
    )
    (ds_a_dir / "system.md").write_text(
        "---\n"
        "type: design/system\n"
        "id: DS-BRAND-A\n"
        "title: Brand A\n"
        "status: active\n"
        "extends: DS-BRAND-B\n"
        "tokens:\n"
        "  spec_format: w3c_design_tokens\n"
        "  manifest: tokens.json\n"
        "---\n"
        "# Brand A\n",
        encoding="utf-8",
    )

    # DS-B has missing tokens.json and extends DS-A (cycle!)
    (ds_b_dir / "system.md").write_text(
        "---\n"
        "type: design/system\n"
        "id: DS-BRAND-B\n"
        "title: Brand B\n"
        "status: active\n"
        "extends: DS-BRAND-A\n"
        "tokens:\n"
        "  spec_format: w3c_design_tokens\n"
        "  manifest: missing_tokens.json\n"
        "---\n"
        "# Brand B\n",
        encoding="utf-8",
    )

    report = validator.validate_directory(eidos_dir)
    broken_text = "\n".join(report.broken_references)
    assert "missing required '$value'" in broken_text
    assert "missing_tokens.json" in broken_text
    assert "Circular design system inheritance" in broken_text
    assert (
        "DS-BRAND-A -> DS-BRAND-B -> DS-BRAND-A" in broken_text
        or "DS-BRAND-B -> DS-BRAND-A -> DS-BRAND-B" in broken_text
    )


def test_deep_review_subsystem_1_models_workspace_and_validator_edge_cases(tmp_path):
    """Verify deep-review fixes across models, parser, workspace path matching, and validator."""

    from eidos.core.spec.parser import _parse_spec_content
    from eidos.core.workspace.project import _normalize_rel_path, match_path_pattern

    # 1. Non-string frontmatter scalars normalize cleanly and _DictCompatibleModel resolves field aliases
    doc = _parse_spec_content(
        tmp_path / "num.md",
        "---\n"
        "type: tech/component\n"
        "id: 42\n"
        "title: Numeric Component\n"
        "container: CNT-NUM\n"
        "source_path: src/num\n"
        "status: active\n"
        "domain: DOM-CORE\n"
        "---\n"
        "# Numeric Component\n",
    )
    assert doc.doc_id == "42"
    assert doc.model.type == "tech/component"
    assert doc.model.status == "active"
    assert doc.model.domain == "DOM-CORE"

    # 2. Path normalization preserves dotfiles and specificity favors deeper subpackage over parent dir/**
    assert _normalize_rel_path(".github/workflows/ci.yml") == ".github/workflows/ci.yml"
    assert _normalize_rel_path("./src/app.py") == "src/app.py"
    spec_sub = match_path_pattern("src/pkg/sub/file.py", "src/pkg/sub")
    spec_glob = match_path_pattern("src/pkg/sub/file.py", "src/pkg/**")
    spec_dir = match_path_pattern("src/pkg/sub/file.py", "src/pkg")
    assert spec_sub > spec_glob == spec_dir > 0

    # 3. Subdirectory validate_directory seeds cross-references from spec_root
    eidos_dir = tmp_path / "eidos"
    dom_dir = eidos_dir / "domains"
    cnt_dir = eidos_dir / "architecture" / "containers"
    cmp_dir = eidos_dir / "architecture" / "components"
    dom_dir.mkdir(parents=True)
    cnt_dir.mkdir(parents=True)
    cmp_dir.mkdir(parents=True)
    (cnt_dir / "svc.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-BILLING\n"
        "title: Billing Container\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src/billing\n"
        "domain: DOM-BILLING\n"
        "---\n"
        "# Billing Container\n",
        encoding="utf-8",
    )
    (cmp_dir / "core.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-BILLING-CORE\n"
        "title: BillingCore\n"
        "container: CNT-BILLING\n"
        "source_path: src/billing/core.py\n"
        "status: planned\n"
        "domain: DOM-BILLING\n"
        "---\n"
        "# BillingCore\n",
        encoding="utf-8",
    )
    (dom_dir / "billing.md").write_text(
        "---\n"
        "type: product/domain\n"
        "id: DOM-BILLING\n"
        "title: Billing Domain\n"
        "status: active\n"
        "classification: core\n"
        "---\n"
        "# Billing Domain\n",
        encoding="utf-8",
    )
    validator = SpecValidator()
    sub_report = validator.validate_directory(cnt_dir)
    assert sub_report.is_clean, f"Unexpected errors on subdirectory validation: {sub_report.broken_references}"
    full_report = validator.validate_directory(eidos_dir)
    assert full_report.is_clean, (
        f"Unexpected schema/ref errors: {full_report.schema_errors} {full_report.broken_references}"
    )


def test_validator_cache_second_tier_hit_and_parser_dtcg_protocol_edge_cases(tmp_path):
    """Verify SQLite spec_validation_cache second-tier SHA-256 hits, DTCG token edge cases, clean contract protocols, parser BOM/rules, and workspace helpers."""  # eidos:fixture
    import os
    import sqlite3

    from eidos.core.spec.parser import extract_frontmatter
    from eidos.core.workspace.assets import (
        get_assets_path,
        get_onboarding_assets_dir,
        get_schemas_dir,
        get_v1_schemas_dir,
    )
    from eidos.core.workspace.project import find_repo_root, get_tracked_files, is_generated_or_vendored

    # 1. Parser edge cases: UTF-8 BOM, multiple --- horizontal rules in body, unclosed ---, non-dict YAML
    fm_bom, body_bom, err_bom = extract_frontmatter(
        "\ufeff---\ntype: product/policy\nid: POL-BOM\n---\n# Title\n\n---\nHorizontal rule\n"
    )
    assert err_bom is None and fm_bom is not None and fm_bom["id"] == "POL-BOM"
    assert "---\nHorizontal rule" in body_bom

    _, _, err_unclosed = extract_frontmatter("---\ntype: product/policy\nid: POL-UNCLOSED\n")
    assert err_unclosed is not None and "No closing frontmatter delimiter" in err_unclosed

    _, _, err_list = extract_frontmatter("---\n- item1\n- item2\n---\n# Body\n")
    assert err_list is not None and "dictionary" in err_list

    # 2. Workspace helpers: find_repo_root from domains/ or policies/, get_tracked_files, is_generated_or_vendored, assets
    stand_root = tmp_path / "standalone_ws"
    (stand_root / "eidos" / "policies").mkdir(parents=True)
    (stand_root / "src").mkdir(parents=True)
    (stand_root / "src" / "main.py").write_text("x = 1\n", encoding="utf-8")
    (stand_root / "node_modules").mkdir(parents=True)
    (stand_root / "node_modules" / "ignored.js").write_text("x = 1\n", encoding="utf-8")
    assert find_repo_root(stand_root / "eidos" / "policies") == stand_root
    assert get_tracked_files(stand_root) == ["src/main.py"]
    assert is_generated_or_vendored(Path.cwd(), ["src/eidos/core/spec/validator.py"]) == set()
    assert get_schemas_dir().is_dir()
    assert get_v1_schemas_dir().is_dir()
    assert get_onboarding_assets_dir().is_dir()
    with pytest.raises(FileNotFoundError):
        get_assets_path("nonexistent_asset_subpath_999")

    # 3. SQLite spec_validation_cache tier-1 (mtime_ns+size) and tier-2 (mtime bumped, sha256 identical) hits
    eidos_dir = tmp_path / "eidos"
    pol_dir = eidos_dir / "policies"
    ds_dir = eidos_dir / "design" / "systems" / "clean"
    cnt_dir = eidos_dir / "architecture" / "containers"
    ctr_dir = eidos_dir / "architecture" / "contracts"
    src_dir = tmp_path / "src" / "clean"
    for d in (pol_dir, ds_dir, cnt_dir, ctr_dir, src_dir):
        d.mkdir(parents=True, exist_ok=True)

    pol_file = pol_dir / "pol.md"
    pol_file.write_text(
        "---\n"
        "type: product/policy\n"
        "id: POL-CACHE-001\n"
        "title: Cache Policy\n"
        "status: draft\n"
        "category: quality\n"
        "severity: blocking\n"
        "invariants:\n"
        "  - id: INV-" + "POL-CACHE-1\n"
        "    rule: Validate caching\n"
        "    test_binding: TBD\n"
        "---\n"
        "# Cache Policy\n",
        encoding="utf-8",
    )
    validator = SpecValidator()
    r1 = validator.validate_directory(eidos_dir)
    assert r1.is_clean
    cache_db = eidos_dir / ".cache" / "index.db"
    assert cache_db.exists()

    # Bump mtime_ns without changing content -> tier-2 sha256 hit updates mtime_ns in cache
    st = pol_file.stat()
    os.utime(pol_file, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    r2 = validator.validate_directory(eidos_dir)
    assert r2.is_clean
    import contextlib

    with contextlib.closing(sqlite3.connect(cache_db)) as conn:
        row = conn.execute("SELECT mtime_ns FROM spec_validation_cache WHERE file_path LIKE '%pol.md'").fetchone()
        assert row is not None and row[0] == pol_file.stat().st_mtime_ns

    # 4. Positive & negative W3C DTCG token validation (valid manifest, unsupported $type, empty object)
    (ds_dir / "tokens.json").write_text(
        '{"$schema": "https://tr.designtokens.org/format/", "color": {"$type": "color", "primary": {"$value": "#0055ff"}}}',
        encoding="utf-8",
    )
    (ds_dir / "system.md").write_text(
        "---\n"
        "type: design/system\n"
        "id: DS-CLEAN\n"
        "title: Clean DS\n"
        "status: active\n"
        "tokens:\n"
        "  spec_format: w3c_design_tokens\n"
        "  manifest: tokens.json\n"
        "---\n"
        "# Clean DS\n",
        encoding="utf-8",
    )
    assert validator.validate_directory(eidos_dir).is_clean

    (ds_dir / "tokens.json").write_text(
        '{"color": {"bad": {"$value": "#fff", "$type": "not_a_dtcg_type"}, "empty_group": {}}}',
        encoding="utf-8",
    )
    bad_dtcg = "\n".join(validator.validate_directory(eidos_dir).broken_references)
    assert "unsupported $type 'not_a_dtcg_type'" in bad_dtcg
    assert "missing required '$value'" in bad_dtcg

    # Restore valid tokens.json and test clean contract protocol verifiers (ABC, Protocol[T], async def)
    (ds_dir / "tokens.json").write_text(
        '{"color": {"$type": "color", "primary": {"$value": "#0055ff"}}}',
        encoding="utf-8",
    )
    (cnt_dir / "clean.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CLEAN\n"
        "title: Clean Service\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src/clean\n"
        "---\n"
        "# Clean Service\n",
        encoding="utf-8",
    )
    (src_dir / "ports.py").write_text(
        "from abc import ABC\n"
        "from typing import Generic, Protocol, TypeVar\n"
        "T = TypeVar('T')\n"
        "class AsyncRepo(Protocol[T]):\n"
        "    async def fetch_item(self, item_id: str) -> T: ...\n"
        "class BaseService(ABC):\n"
        "    def health_check(self) -> bool: return True\n",
        encoding="utf-8",
    )
    (ctr_dir / "clean_proto.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-CLEAN-PROTO\n"
        "title: Clean Protocol\n"
        "status: active\n"
        "protocol: python_protocol\n"
        "container: CNT-CLEAN\n"
        "specification_file: src/clean/ports.py\n"
        "---\n"
        "# Clean Protocol\n\n"
        "Defines `AsyncRepo` (`fetch_item`) and `BaseService` (`health_check`).\n",
        encoding="utf-8",
    )
    clean_rep = validator.validate_directory(eidos_dir)
    assert clean_rep.is_clean, f"Expected clean protocol report, got: {clean_rep.broken_references}"

    # 5. Architectural boundary invariants: contract owned by CMP-*, component declaring contracts
    (ctr_dir / "bad_owner.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-BAD-OWNER\n"
        "title: Bad Owner Contract\n"
        "protocol: openapi\n"
        "container: CMP-ILLEGAL\n"
        "specification_file: N/A\n"
        "---\n"
        "# Bad Owner\n",
        encoding="utf-8",
    )
    cmp_dir = eidos_dir / "architecture" / "components"
    cmp_dir.mkdir(parents=True, exist_ok=True)
    (cmp_dir / "cmp_with_ctr.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-WITH-CTR\n"
        "title: Component With Contracts\n"
        "container: CNT-CLEAN\n"
        "responsibility: Invalid boundary contracts.\n"
        "source_path: src/clean/ports.py\n"
        "contracts:\n"
        "  provides:\n"
        "    - CTR-CLEAN-PROTO\n"
        "---\n"
        "# Component With Contracts\n",
        encoding="utf-8",
    )
    inv_rep = validator.validate_directory(eidos_dir)
    all_schema_errs = "\n".join(e for errs in inv_rep.schema_errors.values() for e in errs)
    assert "INV-INTERFACE-BOUNDARY-GOVERNANCE" in all_schema_errs
    (ctr_dir / "bad_owner.md").unlink()
    (cmp_dir / "cmp_with_ctr.md").unlink()

    # 6. _test_symbol_exists with class-qualified Python test symbol and non-Python test file
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir(parents=True, exist_ok=True)
    py_cls_test = tests_dir / "test_cls.py"
    py_cls_test.write_text(
        "class TestSuite:\n    def test_method_ok(self):\n        assert True\n",
        encoding="utf-8",
    )
    assert SpecValidator._test_symbol_exists(py_cls_test, ["TestSuite", "test_method_ok"]) is True
    assert SpecValidator._test_symbol_exists(py_cls_test, ["TestSuite", "test_missing"]) is False
    assert SpecValidator._test_symbol_exists(py_cls_test, []) is True
    ts_test_file = tests_dir / "app.test.ts"
    ts_test_file.write_text("function verifyWidgetRender() {}\n", encoding="utf-8")
    assert SpecValidator._test_symbol_exists(ts_test_file, ["verifyWidgetRender"]) is True

    # 7. Design system broken manifest path, malformed JSON, non-dict JSON root, and OpenAPI/JSON Schema parse errors
    (ds_dir / "tokens.json").write_text("[1, 2, 3]", encoding="utf-8")
    rep_arr = validator.validate_directory(eidos_dir)
    assert any("root must be a JSON object" in r for r in rep_arr.broken_references)

    (ds_dir / "tokens.json").write_text("{not valid json", encoding="utf-8")
    rep_bad_json = validator.validate_directory(eidos_dir)
    assert any("is not valid JSON" in r for r in rep_bad_json.broken_references)

    (ds_dir / "tokens.json").unlink()
    rep_missing_manifest = validator.validate_directory(eidos_dir)
    assert any("Broken tokens.manifest" in r for r in rep_missing_manifest.broken_references)

    # OpenAPI & JSON Schema contract non-dict roots
    (src_dir / "bad_openapi.yaml").write_text("- item1\n- item2\n", encoding="utf-8")
    (ctr_dir / "bad_oa.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-BAD-OA\n"
        "title: Bad OpenAPI\n"
        "protocol: openapi\n"
        "container: CNT-CLEAN\n"
        "specification_file: src/clean/bad_openapi.yaml\n"
        "---\n"
        "# Bad OpenAPI\n",
        encoding="utf-8",
    )
    (ctr_dir / "bad_js.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-BAD-JS\n"
        "title: Bad JSON Schema\n"
        "protocol: json_schema\n"
        "container: CNT-CLEAN\n"
        "specification_file: src/clean/bad_openapi.yaml\n"
        "---\n"
        "# Bad JSON Schema\n",
        encoding="utf-8",
    )
    rep_ctrs = validator.validate_directory(eidos_dir)
    joined_broken = "\n".join(rep_ctrs.broken_references)
    assert "Invalid OpenAPI specification_file" in joined_broken
    assert "Invalid JSON Schema specification_file" in joined_broken

    # Malformed test_binding "::" across policy invariants, inline component invariants, and UI component invariants,
    # plus design/system inheritance path and planned status
    from eidos.core.spec.validator import is_entity_id
    from eidos.core.workspace.assets import (
        get_onboarding_assets_dir,
        get_schemas_dir,
        get_v1_schemas_dir,
    )

    assert is_entity_id(123) is False  # type: ignore[arg-type]
    assert get_schemas_dir().is_dir()
    assert get_v1_schemas_dir().is_dir()
    assert get_onboarding_assets_dir().is_dir()

    uic_dir = eidos_dir / "design" / "systems" / "clean" / "components"
    uic_dir.mkdir(parents=True, exist_ok=True)
    (uic_dir / "btn.md").write_text(
        "---\n"
        "type: design/ui-component\n"
        "id: UIC-BTN-BAD\n"
        "title: Bad Button\n"
        "design_system: DS-CLEAN\n"
        "status: active\n"
        "invariants:\n"
        "  - id: INV-UIC-BAD-UNIT\n"
        "    rule: Unit test must exist\n"
        '    test_binding: "::"\n'
        "  - id: INV-UIC-BAD-A11Y\n"
        "    rule: Accessibility test must exist\n"
        "    test_binding: tests/test_cls.py::TestSuite::missing_fn\n"
        "---\n"
        "# Bad Button\n",
        encoding="utf-8",
    )
    (pol_dir / "pol_bad_bind.md").write_text(
        "---\n"
        "type: product/policy\n"
        "id: POL-BAD-BIND\n"
        "title: Bad Bind\n"
        "category: security\n"
        "severity: blocking\n"
        "invariants:\n"
        "  - id: INV-BAD-BIND-1\n"
        "    rule: R\n"
        '    test_binding: "::"\n'
        "---\n"
        "# Bad Bind\n",
        encoding="utf-8",
    )
    ds2_dir = eidos_dir / "design" / "systems" / "sub"
    ds2_dir.mkdir(parents=True, exist_ok=True)
    (ds2_dir / "system.md").write_text(
        "---\n"
        "type: design/system\n"
        "id: DS-SUB\n"
        "title: Sub Tokens\n"
        "status: planned\n"
        "extends: ../clean/system.md\n"
        "tokens:\n"
        "  spec_format: w3c_design_tokens\n"
        "  manifest: missing_planned_tokens.json\n"
        "---\n"
        "# Sub Tokens\n",
        encoding="utf-8",
    )
    rep_more = validator.validate_directory(eidos_dir)
    joined_more = "\n".join(rep_more.broken_references)
    assert "which does not exist in 'tests/test_cls.py'" in joined_more
    assert "has invalid test_binding '::'" in joined_more

    # Also cover component invariants, TBD bindings, and workspace/assets.py CWD fallback (22-26)
    import eidos.core.workspace.assets as ws_assets

    (cmp_dir / "clean-inl.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-CLEAN-INL\n"
        "title: Clean Component\n"
        "container: CNT-CLEAN\n"
        "status: active\n"
        "source_path: src/clean/ports.py\n"
        "invariants:\n"
        "  - id: INV-CMP-INL-1\n"
        "    rule: Must hold\n"
        '    test_binding: "::"\n'
        "  - id: INV-CMP-INL-2\n"
        "    rule: TBD binding\n"
        "    test_binding: TBD\n"
        "---\n"
        "# Clean Component\n",
        encoding="utf-8",
    )
    rep_inl = validator.validate_directory(eidos_dir)
    assert any("INV-CMP-INL-1" in r for r in rep_inl.broken_references)

    orig_file = ws_assets.__file__
    orig_cwd = os.getcwd()
    try:
        deep_fake = tmp_path / "a" / "b" / "c" / "d" / "e" / "f" / "g" / "assets.py"
        deep_fake.parent.mkdir(parents=True, exist_ok=True)
        ws_assets.__file__ = str(deep_fake)
        cwd_with_assets = tmp_path / "cwd_ws"
        (cwd_with_assets / "assets").mkdir(parents=True, exist_ok=True)
        os.chdir(cwd_with_assets)
        assert ws_assets.get_assets_root() == (cwd_with_assets / "assets").resolve()
        os.chdir(deep_fake.parent)
        with pytest.raises(FileNotFoundError):
            ws_assets.get_assets_root()
    finally:
        ws_assets.__file__ = orig_file
        os.chdir(orig_cwd)

    # Also cover resolve_spec_and_repo_roots for custom spec folder inside a .git repo and fallback path (lines 162-177)
    from eidos.core.workspace.project import resolve_spec_and_repo_roots

    repo_m = tmp_path / "repo_m"
    (repo_m / ".git").mkdir(parents=True)
    custom_specs = repo_m / "custom_specs"
    custom_specs.mkdir()
    sr_m, rr_m = resolve_spec_and_repo_roots(custom_specs)
    assert sr_m == custom_specs.resolve() and rr_m == repo_m.resolve()

    fb_specs = tmp_path / "no_git_root" / "specs"
    fb_specs.mkdir(parents=True)
    sr_fb, rr_fb = resolve_spec_and_repo_roots(fb_specs)
    assert sr_fb == fb_specs.resolve() and rr_fb == fb_specs.parent.resolve()


def test_dlt_2026_087_composable_delta_mutation_validation(tmp_path):
    """Verify DLT-2026-087: SpecValidator validates composable mutations (operation + target)."""  # eidos:fixture
    eidos_dir = tmp_path / "eidos"
    cnt_dir = eidos_dir / "architecture" / "containers"
    cmp_dir = eidos_dir / "architecture" / "components"
    dlt_dir = eidos_dir / "deltas"
    cnt_dir.mkdir(parents=True)
    cmp_dir.mkdir(parents=True)
    dlt_dir.mkdir(parents=True)
    src_dir = tmp_path / "src" / "core"
    src_dir.mkdir(parents=True)
    (src_dir / "engine.py").write_text("def run(): pass\n", encoding="utf-8")
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir(parents=True)
    (tests_dir / "test_core.py").write_text(
        "def test_core_runs():\n    # INV-" + "CORE-001\n    assert True\n", encoding="utf-8"
    )

    (cnt_dir / "core.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CORE\n"
        "title: Core\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: Python 3.12\n"
        "source_path: src/core\n"
        "invariants:\n"
        "  - id: INV-" + "CORE-001\n"
        "    rule: Core must run\n"
        "    test_binding: tests/test_core.py::test_core_runs\n"
        "---\n"
        "# Core\n",
        encoding="utf-8",
    )
    (cmp_dir / "engine.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-ENGINE\n"
        "title: Engine\n"
        "container: CNT-CORE\n"
        "status: active\n"
        "source_path: src/core/engine.py\n"
        "---\n"
        "# Engine\n",
        encoding="utf-8",
    )

    # Valid composable SpecDelta
    valid_dlt = dlt_dir / "dlt-2026-001.md"
    valid_dlt.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-001\n"
        "title: Valid Composable Delta\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: enabler\n"
        "  motivation: Test composable schema.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CMP-ENGINE\n"
        "  - operation: modify\n"
        "    target: INV-" + "CORE-001\n"
        "  - operation: add\n"
        "    target: CMP-NEW-WORKER\n"
        "---\n"
        "# Valid Composable Delta\n",
        encoding="utf-8",
    )

    validator = SpecValidator()
    rep_ok = validator.validate_directory(eidos_dir)
    assert rep_ok.is_clean, f"Expected clean report, got schema={rep_ok.schema_errors}, refs={rep_ok.broken_references}"

    # Invalid composable SpecDelta: deprecate on INV-* and missing modify target
    bad_dlt = dlt_dir / "dlt-2026-002.md"
    bad_dlt.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-002\n"
        "title: Invalid Composable Delta\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: enabler\n"
        "  motivation: Test invalid composable rules.\n"
        "mutations:\n"
        "  - operation: deprecate\n"
        "    target: INV-" + "CORE-001\n"
        "  - operation: modify\n"
        "    target: CMP-NONEXISTENT\n"
        "---\n"
        "# Invalid Composable Delta\n",
        encoding="utf-8",
    )
    rep_bad = validator.validate_directory(eidos_dir)
    assert not rep_bad.is_clean
    schema_errs = "\n".join(e for errs in rep_bad.schema_errors.values() for e in errs)
    assert "operation 'deprecate' is not supported for INV-* targets" in schema_errs
    assert any("CMP-NONEXISTENT" in r for r in rep_bad.broken_references)


def test_ast_backed_polyglot_test_symbol_exists_rejects_comments_and_strings(tmp_path: Path) -> None:
    """Verify DLT-2026-089: SpecValidator._test_symbol_exists uses AST test/symbol extraction instead of raw regex."""
    ts_file = tmp_path / "widget.test.ts"
    ts_file.write_text(
        "// function ghostCommentTest() {}\n"
        "/* it('ghostBlockCommentTest', () => {}) */\n"
        "const note = 'ghostStringLiteralTest should not match';\n"
        "test.each([[1, 2]])('validates matrix %i', (a, b) => {});\n"
        "Deno.test({ name: 'deno runtime check', fn() {} });\n"
        "export function verifyRealHelper() {}\n",
        encoding="utf-8",
    )
    assert SpecValidator._test_symbol_exists(ts_file, ["ghostCommentTest"]) is False
    assert SpecValidator._test_symbol_exists(ts_file, ["ghostBlockCommentTest"]) is False
    assert SpecValidator._test_symbol_exists(ts_file, ["ghostStringLiteralTest"]) is False
    assert SpecValidator._test_symbol_exists(ts_file, ["validates matrix %i"]) is True
    assert SpecValidator._test_symbol_exists(ts_file, ["deno runtime check"]) is True
    assert SpecValidator._test_symbol_exists(ts_file, ["verifyRealHelper"]) is True

    go_file = tmp_path / "store_test.go"
    go_file.write_text(
        "package store\n"
        'import "testing"\n'
        "// func TestDeletedInComment(t *testing.T) {}\n"
        "func TestStore(t *testing.T) {\n"
        '    msg := "TestDeletedInString"\n'
        "    _ = msg\n"
        '    t.Run("subtest_atomic_write", func(t *testing.T) {})\n'
        "}\n",
        encoding="utf-8",
    )
    assert SpecValidator._test_symbol_exists(go_file, ["TestDeletedInComment"]) is False
    assert SpecValidator._test_symbol_exists(go_file, ["TestDeletedInString"]) is False
    assert SpecValidator._test_symbol_exists(go_file, ["TestStore"]) is True
    assert SpecValidator._test_symbol_exists(go_file, ["TestStore/subtest_atomic_write"]) is True
    assert SpecValidator._test_symbol_exists(go_file, ["TestStore", "subtest_atomic_write"]) is True
    assert SpecValidator._test_symbol_exists(go_file, ["WrongParent", "subtest_atomic_write"]) is False

    rs_file = tmp_path / "engine_test.rs"
    rs_file.write_text(
        "// fn fake_commented_rust_test() {}\n"
        "#[tokio::test]\n"
        "async fn real_tokio_async_test() {\n"
        '    let _s = "fake_string_rust_test";\n'
        "}\n",
        encoding="utf-8",
    )
    assert SpecValidator._test_symbol_exists(rs_file, ["fake_commented_rust_test"]) is False
    assert SpecValidator._test_symbol_exists(rs_file, ["fake_string_rust_test"]) is False
    assert SpecValidator._test_symbol_exists(rs_file, ["real_tokio_async_test"]) is True


def test_warm_cache_idempotence_duplicate_ids_and_non_src_repo_validation(
    tmp_path: Path, validator: SpecValidator
) -> None:
    """Verify Bugs 1, 8, 9 & status enums: warm-cache idempotence, duplicate CMP/INV IDs, and non-src Go repo path validation."""  # eidos:fixture
    # 1. Bug 1 & Bug 8: Warm-cache idempotence for architectural invariants, applied deltas, and duplicate CMP-*/INV-* IDs
    ws1 = tmp_path / "ws_cache_and_dups"
    eidos1 = ws1 / "eidos"
    (eidos1 / "architecture" / "containers").mkdir(parents=True)
    (eidos1 / "architecture" / "components").mkdir(parents=True)
    (eidos1 / "architecture" / "contracts").mkdir(parents=True)
    (eidos1 / "domains" / "core" / "capabilities").mkdir(parents=True)
    (eidos1 / "policies").mkdir(parents=True)
    (eidos1 / "deltas").mkdir(parents=True)

    # Valid domain, capability (status: deprecated), policy (status: retired), and promoted component (status: active)
    (eidos1 / "domains" / "core" / "domain.md").write_text(
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core\nstatus: active\n---\n# Core\n",
        encoding="utf-8",
    )
    (eidos1 / "domains" / "core" / "capabilities" / "cap.md").write_text(
        "---\ntype: product/capability\nid: CAP-SUNSET-001\ntitle: Sunset Cap\ndomain: DOM-CORE\nstatus: deprecated\nbusiness:\n  personas: []\ntechnical:\n  containers:\n    - CNT-A\n  invariants: []\n---\n# Sunset Cap\n",
        encoding="utf-8",
    )
    (eidos1 / "policies" / "pol.md").write_text(
        "---\ntype: product/policy\nid: POL-REMOVED-001\ntitle: Removed Pol\ncategory: security\nstatus: retired\nseverity: blocking\ninvariants:\n  - id: INV-"
        + "POL-RET-1\n    rule: Old rule.\n    test_binding: N/A\n---\n# Removed Pol\n",
        encoding="utf-8",
    )
    (eidos1 / "architecture" / "components" / "accepted-comp.md").write_text(
        "---\ntype: tech/component\nid: CMP-ACCEPTED-001\ntitle: Accepted Comp\ncontainer: CNT-A\nstatus: active\nsource_path: src/a\n---\n# Accepted Comp\n",
        encoding="utf-8",
    )
    (eidos1 / "architecture" / "components" / "dup-1.md").write_text(
        "---\ntype: tech/component\nid: CMP-DUP-001\ntitle: Dup One\ncontainer: CNT-A\n---\n# Dup One\n",
        encoding="utf-8",
    )
    (eidos1 / "architecture" / "components" / "dup-2.md").write_text(
        "---\ntype: tech/component\nid: CMP-DUP-001\ntitle: Dup Two\ncontainer: CNT-B\n---\n# Dup Two\n",
        encoding="utf-8",
    )

    # Two containers declaring duplicate INV-DUP-001
    (eidos1 / "architecture" / "containers" / "cnt-a.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-A\n"
        "title: Container A\n"
        "container_type: service\n"
        "runtime: Python\n"
        "invariants:\n"
        "  - id: INV-DUP-001\n"
        "    rule: First duplicate invariant.\n"
        "    test_binding: tests/test_a.py::test_one\n"
        "---\n# Container A\n",
        encoding="utf-8",
    )
    (eidos1 / "architecture" / "containers" / "cnt-b.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-B\n"
        "title: Container B\n"
        "container_type: service\n"
        "runtime: Python\n"
        "invariants:\n"
        "  - id: INV-DUP-001\n"
        "    rule: Second duplicate invariant.\n"
        "    test_binding: tests/test_b.py::test_two\n"
        "---\n# Container B\n",
        encoding="utf-8",
    )

    # Contract with forbidden CMP-* container
    (eidos1 / "architecture" / "contracts" / "bad-ctr.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-BAD-OWNER\n"
        "title: Bad Owner Contract\n"
        "container: CMP-DUP-001\n"
        "protocol: rest_http\n"
        "specification_file: src/api.py\n"
        "---\n# Bad Owner Contract\n",
        encoding="utf-8",
    )

    # Applied delta with architectural invariant error (deprecate on INV-DUP-001) and broken reference (CMP-MISSING-999)
    (eidos1 / "deltas" / "dlt-2026-901.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-901\n"
        "title: Broken Applied Delta\n"
        "status: applied\n"
        "intent:\n"
        "  kind: enabler\n"
        "  motivation: Test warm cache idempotence.\n"
        "mutations:\n"
        "  - operation: deprecate\n"
        "    target: INV-DUP-001\n"
        "  - operation: modify\n"
        "    target: CMP-MISSING-999\n"
        "---\n# Broken Applied Delta\n",
        encoding="utf-8",
    )

    rep_cold = validator.validate_directory(eidos1)
    rep_warm = validator.validate_directory(eidos1)
    assert not rep_cold.is_clean
    assert not rep_warm.is_clean
    assert rep_cold.schema_errors == rep_warm.schema_errors
    assert set(rep_cold.broken_references) == set(rep_warm.broken_references)

    # Verify status enum alignment produced zero schema errors on capability, policy, and component
    for clean_key in ("cap.md", "pol.md", "accepted-comp.md"):
        assert not any(k.endswith(clean_key) for k in rep_cold.schema_errors), rep_cold.schema_errors

    # Verify architectural invariant errors persisted across warm cache
    all_schema_errs = "\n".join(e for errs in rep_warm.schema_errors.values() for e in errs)
    assert "Boundary Protocol Contracts (CTR-*) must be owned by a Container (CNT-*)" in all_schema_errs
    assert "operation 'deprecate' is not supported for INV-* targets" in all_schema_errs

    # Verify duplicate CMP-* and INV-* IDs and invalid contract owner are flagged on warm cache
    broken_joined = "\n".join(rep_warm.broken_references)
    assert "Duplicate entity ID 'CMP-DUP-001'" in broken_joined
    assert "Duplicate entity ID 'INV-DUP-001'" in broken_joined
    assert "in container must start with CNT-" in broken_joined

    # 2. Bug 9: Non-src/ non-tests/ Go repository where declared source_path and test_binding are broken
    go_ws = tmp_path / "go_flat_repo"
    go_eidos = go_ws / "eidos"
    (go_eidos / "architecture" / "containers").mkdir(parents=True)
    (go_ws / "pkg" / "server").mkdir(parents=True)
    (go_ws / "go.mod").write_text("module example.com/app\n\ngo 1.22\n", encoding="utf-8")
    (go_ws / "pkg" / "server" / "server.go").write_text("package server\n\nfunc Run() {}\n", encoding="utf-8")
    (go_ws / "pkg" / "server" / "server_test.go").write_text(
        'package server\n\nimport "testing"\n\nfunc TestExisting(t *testing.T) {}\n',
        encoding="utf-8",
    )
    (go_eidos / "architecture" / "containers" / "go-svc.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-GO-SVC\n"
        "title: Go Server\n"
        "container_type: service\n"
        "runtime: Go 1.22\n"
        "source_path: pkg/nonexistent_dir\n"
        "invariants:\n"
        "  - id: INV-GO-BROKEN-BINDING\n"
        "    rule: Must bind to an existing Go test.\n"
        "    test_binding: pkg/server/server_test.go::TestDoesNotExist\n"
        "---\n# Go Server\n",
        encoding="utf-8",
    )

    rep_go = validator.validate_directory(go_eidos)
    go_broken = "\n".join(rep_go.broken_references)
    assert "pkg/nonexistent_dir" in go_broken
    assert "TestDoesNotExist" in go_broken


def test_validator_class_qualified_test_binding_and_nested_scope(tmp_path: Path) -> None:
    """Verify B2: SpecValidator._test_symbol_exists scopes class methods to their immediate class body
    while still allowing unqualified test_binding (file.py::test_foo) to match a class method."""
    py_file = tmp_path / "test_scoped.py"
    py_file.write_text(
        "class OuterSuite:\n"
        "    def test_outer_only(self):\n"
        "        pass\n"
        "    class InnerHelper:\n"
        "        def test_inner_only(self):\n"
        "            pass\n",
        encoding="utf-8",
    )

    assert SpecValidator._test_symbol_exists(py_file, ["OuterSuite", "test_outer_only"]) is True
    assert SpecValidator._test_symbol_exists(py_file, ["WrongSuite", "test_outer_only"]) is False
    assert SpecValidator._test_symbol_exists(py_file, ["test_outer_only"]) is True
    # InnerHelper's method must not be attributed directly to OuterSuite
    assert SpecValidator._test_symbol_exists(py_file, ["OuterSuite", "test_inner_only"]) is False
    assert SpecValidator._test_symbol_exists(py_file, ["InnerHelper", "test_inner_only"]) is True


def test_dlt_2026_113_component_public_surface_symbol_validation(tmp_path: Path, validator: SpecValidator) -> None:
    """Verify DLT-2026-113-HARDEN-SPEC-B4EE: SpecValidator._validate_source_and_contract_paths
    flags nonexistent backticked symbols under '== Public Surface' in active CMP-*/CNT-* specs."""
    repo_root = tmp_path / "pub_surface_repo"
    eidos_dir = repo_root / "eidos"
    cnts_dir = eidos_dir / "architecture" / "containers"
    comps_dir = eidos_dir / "architecture" / "components"
    cnts_dir.mkdir(parents=True)
    comps_dir.mkdir(parents=True)
    (repo_root / "src" / "pkg").mkdir(parents=True)
    (repo_root / "src" / "pkg" / "engine.py").write_text(
        "DEFAULT_LIMIT = 10\n\n"
        "class BaseEngine:\n"
        "    def shared_run(self) -> bool:\n"
        "        return True\n\n"
        "class SubEngine(BaseEngine):\n"
        "    def execute(self) -> int:\n"
        "        return DEFAULT_LIMIT\n",
        encoding="utf-8",
    )

    (cnts_dir / "pkg.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-PKG\n"
        "title: Package Container\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: Python 3.12\n"
        "source_path: src/pkg\n"
        "---\n"
        "# Container: Package\n",
        encoding="utf-8",
    )
    cmp_path = comps_dir / "engine.md"
    cmp_path.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-ENGINE\n"
        "title: Engine Component\n"
        "container: CNT-PKG\n"
        "status: active\n"
        "source_path: src/pkg/engine.py\n"
        "---\n"
        "# Component: Engine\n\n"
        "## Public Surface\n"
        "* `DEFAULT_LIMIT`\n"
        "* `SubEngine.execute() -> int`\n"
        "* `SubEngine.shared_run() -> bool`\n"
        "* `ghost_removed_func(x: int) -> None`\n",
        encoding="utf-8",
    )

    rep_bad = validator.validate_directory(eidos_dir)
    assert not rep_bad.is_clean
    broken_str = "\n".join(rep_bad.broken_references)
    assert "ghost_removed_func" in broken_str
    assert "SubEngine.shared_run" not in broken_str
    assert "DEFAULT_LIMIT" not in broken_str

    # Removing the nonexistent symbol makes the report clean
    cmp_path.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-ENGINE\n"
        "title: Engine Component\n"
        "container: CNT-PKG\n"
        "status: active\n"
        "source_path: src/pkg/engine.py\n"
        "---\n"
        "# Component: Engine\n\n"
        "## Public Surface\n"
        "* `DEFAULT_LIMIT`\n"
        "* `SubEngine.execute() -> int`\n"
        "* `SubEngine.shared_run() -> bool`\n",
        encoding="utf-8",
    )
    rep_clean = validator.validate_directory(eidos_dir)
    assert rep_clean.is_clean, f"Unexpected errors: {rep_clean.broken_references}"


def test_dlt_132_134_136_tokens_containment_active_bindings_and_strict_schemas(tmp_path, validator):
    """Verify DLT-2026-132, DLT-2026-134, and DLT-2026-136: tokens.manifest containment, repo-relative schema_errors, strict active test_binding (including UIC-*), non-empty schema strings/arrays, and cli client platform (INV-W3C-DTCG-COMPLIANCE, INV-POL-INVARIANT-TEST-ENFORCEMENT, INV-SPEC-VALIDATION, INV-CLIENT-DESIGN-BINDING)."""
    from eidos.core.spec.parser import parse_spec_file

    repo = tmp_path / "repo"
    eidos_dir = repo / "eidos"
    ds_dir = eidos_dir / "design" / "systems" / "brand"
    uic_dir = ds_dir / "components"
    clt_dir = eidos_dir / "design" / "clients" / "cli-app"
    pol_dir = eidos_dir / "policies"
    dlt_dir = eidos_dir / "deltas"
    tests_dir = repo / "tests"
    for d in (ds_dir, uic_dir, clt_dir, pol_dir, dlt_dir, tests_dir):
        d.mkdir(parents=True, exist_ok=True)

    outside_tokens = tmp_path / "outside_tokens.json"
    outside_tokens.write_text('{"color": {"$value": "#000000", "$type": "color"}}\n', encoding="utf-8")
    (ds_dir / "tokens.json").write_text('{"color": {"$value": "#112233", "$type": "color"}}\n', encoding="utf-8")

    # 1. Symlinked tokens.manifest escaping repo_root must fail containment check
    escape_link = ds_dir / "escape_tokens.json"
    escape_link.symlink_to(outside_tokens)
    ds_spec = ds_dir / "system.md"
    ds_spec.write_text(
        "---\n"
        "type: design/system\n"
        "id: DS-BRAND\n"
        "title: Brand Design System\n"
        "status: active\n"
        "tokens:\n"
        "  spec_format: w3c_design_tokens\n"
        "  manifest: escape_tokens.json\n"
        "---\n# Brand\n",
        encoding="utf-8",
    )
    rep_escape = validator.validate_directory(eidos_dir)
    assert any("outside repository root" in r for r in rep_escape.broken_references)

    # Schema also rejects ../ traversal and absolute paths in tokens.manifest
    ds_traversal = ds_dir / "traversal.md"
    ds_traversal.write_text(
        "---\n"
        "type: design/system\n"
        "id: DS-TRAVERSAL\n"
        "title: Traversal DS\n"
        "status: draft\n"
        "tokens:\n"
        "  spec_format: w3c_design_tokens\n"
        "  manifest: ../../outside_tokens.json\n"
        "---\n# Traversal\n",
        encoding="utf-8",
    )
    trav_errs = validator.validate_document(parse_spec_file(ds_traversal))
    assert any("manifest" in e for e in trav_errs)
    ds_traversal.unlink()

    # Fix DS-BRAND to valid repo-contained tokens.json and add CLI client (platform: cli)
    ds_spec.write_text(
        ds_spec.read_text(encoding="utf-8").replace("escape_tokens.json", "tokens.json"),
        encoding="utf-8",
    )
    (clt_dir / "client.md").write_text(
        "---\n"
        "type: design/client\n"
        "id: CLT-CLI-APP\n"
        "title: CLI Client Surface\n"
        "platform: cli\n"
        "design_system: DS-BRAND\n"
        "status: active\n"
        "---\n# CLI Client\n",
        encoding="utf-8",
    )

    # 2. Active UIC-* and POL-* invariants reject N/A, TBD, NONE, and bare file paths lacking ::
    uic_spec = uic_dir / "button.md"
    uic_spec.write_text(
        "---\n"
        "type: design/ui-component\n"
        "id: UIC-BRAND-BTN\n"
        "title: Brand Button\n"
        "design_system: DS-BRAND\n"
        "status: active\n"
        "invariants:\n"
        "  - id: INV-" + "UIC-BTN-1\n"
        "    rule: Button must expose accessible label.\n"
        "    test_binding: TBD\n"
        "---\n# Button\n",
        encoding="utf-8",
    )
    pol_spec = pol_dir / "pol-strict.md"
    pol_spec.write_text(
        "---\n"
        "type: product/policy\n"
        "id: POL-STRICT-001\n"
        "title: Strict Policy\n"
        "status: active\n"
        "category: quality\n"
        "invariants:\n"
        "  - id: INV-" + "POL-NA\n"
        "    rule: N/A binding rejected.\n"
        "    test_binding: N/A\n"
        "  - id: INV-" + "POL-BARE\n"
        "    rule: Bare path rejected.\n"
        "    test_binding: tests/test_ui.py\n"
        "---\n# Policy\n",
        encoding="utf-8",
    )
    (tests_dir / "test_ui.py").write_text(
        "def test_btn():\n    # INV-" + "UIC-BTN-1\n    # INV-" + "POL-NA\n    # INV-" + "POL-BARE\n    assert True\n",
        encoding="utf-8",
    )
    rep_bindings = validator.validate_directory(eidos_dir)
    assert any(
        ("INV-" + "UIC-BTN-1") in r and "invalid test_binding 'TBD'" in r for r in rep_bindings.broken_references
    )
    assert any(("INV-" + "POL-NA") in r and "invalid test_binding 'N/A'" in r for r in rep_bindings.broken_references)
    assert any(("INV-" + "POL-BARE") in r and "missing '::symbol'" in r for r in rep_bindings.broken_references)

    # Draft spec with TBD passes, and active specs with file::symbol pass
    uic_spec.write_text(
        uic_spec.read_text(encoding="utf-8").replace("status: active", "status: draft"), encoding="utf-8"
    )
    pol_spec.write_text(
        pol_spec.read_text(encoding="utf-8")
        .replace("test_binding: N/A\n", "test_binding: tests/test_ui.py::test_btn\n")
        .replace("test_binding: tests/test_ui.py\n", "test_binding: tests/test_ui.py::test_btn\n"),
        encoding="utf-8",
    )
    rep_clean = validator.validate_directory(eidos_dir)
    assert rep_clean.is_clean, f"Unexpected errors: {rep_clean.schema_errors} / {rep_clean.broken_references}"

    # 3. Non-empty strings, minItems: 1 code_paths, delta expect test_binding N/A removal, and tombstone pattern
    bad_blank = pol_dir / "blank.md"
    bad_blank.write_text(
        "---\ntype: product/policy\nid: POL-BLANK\ntitle: '   '\nstatus: draft\ncategory: quality\n---\n# Blank\n",
        encoding="utf-8",
    )
    rep_blank = validator.validate_directory(eidos_dir)
    assert "eidos/policies/blank.md" in rep_blank.schema_errors
    assert rep_blank.schema_errors.get(str(bad_blank))
    bad_blank.unlink()

    bad_cnt = eidos_dir / "architecture" / "containers" / "empty-paths.md"
    bad_cnt.parent.mkdir(parents=True, exist_ok=True)
    bad_cnt.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-EMPTY-PATHS\n"
        "title: Empty Paths\n"
        "container_type: service\n"
        "runtime: Python\n"
        "source_path: []\n"
        "---\n# Empty\n",
        encoding="utf-8",
    )
    assert validator.validate_document(parse_spec_file(bad_cnt))
    bad_cnt.unlink()

    dlt_na = dlt_dir / "dlt-na.md"
    dlt_na.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-001\n"
        "title: Reject NA Expect\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: bug\n"
        "  motivation: Forbid N/A in expect.frontmatter.test_binding.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: INV-" + "POL-NA\n"
        "    expect:\n"
        "      frontmatter:\n"
        "        test_binding: N/A\n"
        "---\n# Delta\n",
        encoding="utf-8",
    )
    assert any("N/A" in e or "test_binding" in e for e in validator.validate_document(parse_spec_file(dlt_na)))
    dlt_na.unlink()

    # Verify $defs.non_empty_string is reused everywhere (zero inline minLength / \S redefinitions or bare string types)
    from eidos.core.spec.parser import safe_load_yaml
    from eidos.core.workspace.assets import get_v1_schemas_dir

    inline_redefs: list[tuple[str, str]] = []
    bare_strings: list[tuple[str, str]] = []

    def _audit_schema_strings(node: object, fname: str, path: str = "") -> None:
        if isinstance(node, dict):
            if node.get("type") == "string" and path != "$defs.non_empty_string":
                if "minLength" in node or node.get("pattern") == "\\S":
                    inline_redefs.append((fname, path))
                if not any(k in node for k in ("const", "enum", "pattern")):
                    bare_strings.append((fname, path))
            for k, v in node.items():
                _audit_schema_strings(v, fname, f"{path}.{k}" if path else k)
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                _audit_schema_strings(item, fname, f"{path}[{idx}]")

    for yaml_path in sorted(get_v1_schemas_dir().rglob("*.yaml")):
        _audit_schema_strings(safe_load_yaml(yaml_path.read_text(encoding="utf-8")), yaml_path.name)

    assert inline_redefs == [], f"Inline non_empty_string redefinitions found: {inline_redefs}"
    assert bare_strings == [], f"Bare unconstrained string fields found: {bare_strings}"

    # Verify $ref: "#/$defs/non_empty_string" + sibling x-eidos-ref both enforce on flow.schema.yaml steps[].screen
    flow_dir = eidos_dir / "design" / "flows"
    flow_dir.mkdir(parents=True, exist_ok=True)
    flow_ws = flow_dir / "flow-blank-screen.md"
    flow_ws.write_text(
        "---\ntype: design/flow\nid: FLOW-CHECK\ntitle: Flow Check\nstatus: draft\nsteps:\n  - step: 1\n    title: Open\n    screen: '   '\n---\n# Flow\n",
        encoding="utf-8",
    )
    assert validator.validate_document(parse_spec_file(flow_ws))
    flow_ws.write_text(
        "---\ntype: design/flow\nid: FLOW-CHECK\ntitle: Flow Check\nstatus: draft\nsteps:\n  - step: 1\n    title: Open\n    screen: SCR-MISSING\n---\n# Flow\n",
        encoding="utf-8",
    )
    rep_flow = validator.validate_directory(eidos_dir)
    assert any("SCR-MISSING" in b for b in rep_flow.broken_references)
    flow_ws.unlink()


def test_group_e_parser_models_project_and_spec_cli_branches(tmp_path, validator):
    """Exercise edge-case branches across parser.py, models.py, project.py, validator.py, and spec_commands.py."""
    import io

    import orjson
    from typer.testing import CliRunner

    from eidos.cli.main import app
    from eidos.core.spec.models import (
        CapabilityTechnicalModel,
        DecisionModel,
        DeltaIntentModel,
        DeltaMutationModel,
        FrontmatterModel,
        InvariantModel,
        RejectedAlternativeModel,
        _SchemaErrorsMap,
        infer_entity_type_from_path,
    )
    from eidos.core.spec.parser import (
        YamlError,
        _parse_spec_content,
        parse_spec_file,
        safe_dump_yaml,
        safe_load_yaml,
        split_frontmatter_and_body,
    )
    from eidos.core.workspace.project import (
        _glob_to_anchored_regex,
        _is_inside_plugin_or_assets,
        discover_nested_subproject_roots,
        find_repo_root,
        get_tracked_files,
        is_generated_or_vendored,
        is_polyglot_test_file,
        load_project,
        match_path_pattern,
        matches_owned_paths,
        resolve_spec_and_repo_roots,
    )

    # 1. Parser edge cases
    assert safe_load_yaml(None) is None
    assert safe_load_yaml("   \n  ") is None
    assert safe_load_yaml("---\n...\n") is None
    assert safe_load_yaml(b"key: 42\n") == {"key": 42}
    with pytest.raises(YamlError):
        safe_load_yaml(12345)
    buf = io.StringIO()
    dumped = safe_dump_yaml({"alpha": "beta"}, stream=buf)
    assert "alpha: beta" in dumped and buf.getvalue() == dumped
    assert split_frontmatter_and_body("") == (None, "")
    raw_fm, body_txt = split_frontmatter_and_body("---\nnote: 'a\n---\nb'\n---\n# Title\n")
    assert raw_fm is not None and "note:" in raw_fm and "# Title" in body_txt
    missing_doc = parse_spec_file(tmp_path / "does_not_exist.md")
    assert not missing_doc.is_valid and any("Failed to read" in e for e in missing_doc.parse_errors)
    empty_sys = _parse_spec_content(tmp_path / "eidos" / "system.md", "")
    assert empty_sys.doc_id == "SYS-UNINITIALIZED"
    no_fm_doc = _parse_spec_content(tmp_path / "plain.md", "---\n---\n# Plain\n")
    assert not no_fm_doc.is_valid

    # 2. Models & path inference edge cases
    assert infer_entity_type_from_path("") is None
    assert infer_entity_type_from_path("eidos/design/systems/brand/system.md") == ("DS-", "design/system", "DS-BRAND")
    assert infer_entity_type_from_path("eidos/screens/login.md") == ("SCR-", "design/screen", "SCR-LOGIN")
    assert infer_entity_type_from_path("eidos/flows/signup.md") == ("FLOW-", "design/flow", "FLOW-SIGNUP")
    assert infer_entity_type_from_path("eidos/design/clients/mobile/client.md") == (
        "CLT-",
        "design/client",
        "CLT-MOBILE",
    )
    assert infer_entity_type_from_path("eidos/architecture/system-architecture.md") == (
        "ARCH-",
        "tech/architecture",
        "ARCH-SYSTEM-ARCHITECTURE",
    )
    assert infer_entity_type_from_path("eidos/capabilities/billing.md") == (
        "CAP-",
        "product/capability",
        "CAP-BILLING",
    )
    assert infer_entity_type_from_path("eidos/policies/pol-sec.md") == ("POL-", "product/policy", "POL-SEC")
    assert infer_entity_type_from_path("eidos/personas/admin.md") == ("PER-", "product/persona", "PER-ADMIN")
    assert infer_entity_type_from_path("eidos/explorations/exp-01.md") == ("EXP-", "product/exploration", "EXP-01")
    assert infer_entity_type_from_path("eidos/deltas/dlt-01.md") == ("DLT-", "delta/mutation", "DLT-01")
    assert infer_entity_type_from_path("eidos/domains/payments/domain.md") == (
        "DOM-",
        "product/domain",
        "DOM-PAYMENTS",
    )
    assert infer_entity_type_from_path("eidos/system.md") == ("SYS-", "product/system", "SYS-SYSTEM")
    assert infer_entity_type_from_path("cap-solo.md") == ("CAP-", "product/capability", "CAP-SOLO")
    assert infer_entity_type_from_path("dlt-solo.md") == ("DLT-", "delta/mutation", "DLT-SOLO")
    assert infer_entity_type_from_path("unrecognized.md") is None

    assert RejectedAlternativeModel.model_validate("Manual SQL").option == "Manual SQL"
    assert RejectedAlternativeModel.model_validate(99).option == ""
    assert DecisionModel.model_validate(99).id == ""
    assert InvariantModel.model_validate("INV-" + "RAW").id == "INV-" + "RAW"
    assert InvariantModel.model_validate(99).id == ""
    assert CapabilityTechnicalModel.model_validate(99).containers == []
    assert DeltaIntentModel.model_validate(99).kind is None
    assert DeltaMutationModel.model_validate(99).operation == ""
    assert FrontmatterModel.model_validate(99).source_paths() == []
    assert FrontmatterModel.model_validate({"source_path": None}).source_paths() == []
    err_map = _SchemaErrorsMap({"eidos/policies/a.md": ["bad"]})
    assert err_map.get("/workspace/repo/eidos/policies/a.md") == ["bad"]
    assert err_map.get("/workspace/repo/other.md") is None

    # 3. Workspace project.py branches: nested subprojects, gitattributes, globs, polyglot tests, root resolution
    g_repo = tmp_path / "git_ws"
    (g_repo / "eidos").mkdir(parents=True)
    (g_repo / "eidos" / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-GIT-WS\ntitle: Git WS\nstatus: active\narchetypes:\n  - cli_tool\n---\n# Git WS\n",
        encoding="utf-8",
    )
    (g_repo / "src").mkdir(parents=True)
    (g_repo / "src" / "main.py").write_text(
        "class Widget:\n"
        "    count: int = 0\n"
        "    plain = 1\n"
        "    def __init__(self):\n"
        "        self.ready = True\n"
        "def clone_widget[T](w: T) -> T:\n"
        "    return w\n"
        "__all__ = ['Widget']\n"
        "type WidgetId = str\n"
        "type GenericWidgetId[T] = list[T]\n",
        encoding="utf-8",
    )
    (g_repo / "src" / "gen.py").write_text("# generated\nx = 1\n", encoding="utf-8")
    (g_repo / ".gitattributes").write_text("src/gen.py linguist-generated=true\n", encoding="utf-8")
    (g_repo / ".gitignore").write_text("ignored_dir/\n", encoding="utf-8")
    (g_repo / "ignored_dir" / "eidos").mkdir(parents=True)
    (g_repo / "ignored_dir" / "eidos" / "system.md").write_text("---\nid: SYS-IGN\n---\n", encoding="utf-8")
    sub_proj = g_repo / "packages" / "sub"
    (sub_proj / "eidos").mkdir(parents=True)
    (sub_proj / "eidos" / "system.md").write_text("---\nid: SYS-SUB\n---\n", encoding="utf-8")
    (sub_proj / "sub_code.py").write_text("y = 2\n", encoding="utf-8")
    init_git_repo(g_repo, user_name="Test", user_email="t@example.com")
    run_git(g_repo, "add", ".gitattributes", ".gitignore", "eidos", "src")
    run_git(g_repo, "commit", "-m", "init")
    (g_repo / "src" / "untracked.py").write_text("z = 3\n", encoding="utf-8")

    nested = discover_nested_subproject_roots(g_repo)
    assert nested == [sub_proj.resolve()]
    assert discover_nested_subproject_roots(g_repo) == [sub_proj.resolve()]
    assert discover_nested_subproject_roots(tmp_path / "no_such_dir") == []
    assert "src/gen.py" in is_generated_or_vendored(g_repo, ["src/gen.py", "src/main.py"])
    tracked = get_tracked_files(g_repo, include_untracked=True)
    assert "src/main.py" in tracked and "src/untracked.py" in tracked
    assert "src/gen.py" not in tracked
    assert not any(f.startswith("packages/sub/") for f in tracked)
    assert get_tracked_files(tmp_path / "missing_repo") == []

    # Non-git fallback walk in get_tracked_files
    nongit = tmp_path / "nongit_ws"
    (nongit / "src").mkdir(parents=True)
    (nongit / "src" / "a.py").write_text("a = 1\n", encoding="utf-8")
    (nongit / "nested" / "eidos").mkdir(parents=True)
    (nongit / "nested" / "eidos" / "system.md").write_text("---\nid: SYS-N\n---\n", encoding="utf-8")
    (nongit / "nested" / "skip.py").write_text("b = 2\n", encoding="utf-8")
    assert get_tracked_files(nongit) == ["src/a.py"]

    assert _is_inside_plugin_or_assets(g_repo / ".agents" / "skills" / "eidos", repo_root=g_repo)
    assert _is_inside_plugin_or_assets(g_repo / ".claude" / "plugins" / "x", repo_root=g_repo)
    assert _is_inside_plugin_or_assets(g_repo / "assets" / "schemas" / "v1", repo_root=g_repo)
    assert _is_inside_plugin_or_assets(Path("/nonexistent_root/.agents/skills/eidos"))
    assert _is_inside_plugin_or_assets(Path("/nonexistent_root/.claude/plugins/p"))
    assert _is_inside_plugin_or_assets(Path("/nonexistent_root/assets/schemas/s"))
    assert not _is_inside_plugin_or_assets(tmp_path / "outside", repo_root=g_repo)
    assert resolve_spec_and_repo_roots(None, None)[1].exists()
    assert find_repo_root(g_repo / "src" / "main.py") == g_repo.resolve()
    sr, rr = resolve_spec_and_repo_roots(g_repo / "src")
    assert sr == (g_repo / "eidos").resolve() and rr == g_repo.resolve()
    cfg1 = load_project(repo_root=g_repo)
    cfg2 = load_project(eidos_dir=g_repo / "eidos")
    assert cfg1.system_id == "SYS-GIT-WS" and cfg2.system_title == "Git WS"

    assert is_polyglot_test_file(
        "packages/web/src/__tests__/btn.ts", repo_root=g_repo, package_paths=["packages/web/src"]
    )
    assert is_polyglot_test_file("ui/card.test.tsx")
    assert is_polyglot_test_file("pkg/svc_test.go")
    assert is_polyglot_test_file("crates/core_test.rs")
    assert is_polyglot_test_file("src/test/OrderTest.java")
    assert is_polyglot_test_file(Path("/tmp/tests/test_ext.py"))

    rx = _glob_to_anchored_regex("**/src/**/mod_?/[!0-9]*[]a][abc/**")
    assert rx.startswith("^") and rx.endswith("$")
    assert _glob_to_anchored_regex("**").startswith("^")
    assert match_path_pattern("", "src/*.py") == 0
    assert match_path_pattern("src/a/b.py", "src/**") > 500
    assert match_path_pattern("other/a.py", "src/**") == 0
    assert match_path_pattern("src/mod_1/x.py", "src/**/mod_?/[!0-9]*.py") > 500
    matched_ok, best_sc = matches_owned_paths("src/main.py", ["src/**", "src/main.py"])
    assert matched_ok and best_sc > 2000

    # Public surface class attributes / __all__ / TypeAlias + JSON Schema contract in validator
    (g_repo / "eidos" / "architecture" / "containers").mkdir(parents=True)
    (g_repo / "eidos" / "architecture" / "components").mkdir(parents=True)
    (g_repo / "eidos" / "architecture" / "contracts").mkdir(parents=True)
    (g_repo / "schema.json").write_text(
        '{"type": "object", "required": ["order_id"], "properties": {"order_id": {"type": "string"}}}\n',
        encoding="utf-8",
    )
    (g_repo / "eidos" / "architecture" / "containers" / "app.md").write_text(
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\ncontainer_type: service\nruntime: Python\nsource_path: src/main.py\n---\n# App\n",
        encoding="utf-8",
    )
    (g_repo / "eidos" / "architecture" / "components" / "widget.md").write_text(
        "---\ntype: tech/component\nid: CMP-WIDGET\ntitle: Widget\ncontainer: CNT-APP\nstatus: active\nsource_path: src/main.py\n---\n"
        "# Widget\n\n## Public Surface\n* `Widget.count`\n* `Widget.plain`\n* `Widget.ready`\n* `WidgetId`\n* `GenericWidgetId[T]`\n* `clone_widget[T](w: T)`\n",
        encoding="utf-8",
    )
    (g_repo / "eidos" / "architecture" / "contracts" / "schema.md").write_text(
        "---\ntype: tech/contract\nid: CTR-SCHEMA\ntitle: Schema\nstatus: active\nprotocol: json_schema\ncontainer: CNT-APP\nspecification_file: schema.json\n---\n# Schema\nRequires `order_id`.\n",
        encoding="utf-8",
    )

    # 4. Exercise spec_commands.py CLI (validate, spec list, spec show, spec create, spec delete, spec schema)
    runner = CliRunner()
    assert runner.invoke(app, ["validate", str(tmp_path / "missing_eidos")]).exit_code == 1
    assert runner.invoke(app, ["validate", str(tmp_path / "missing_eidos"), "--json"]).exit_code == 1
    res_val_ok = runner.invoke(app, ["validate", str(g_repo / "eidos")])
    assert res_val_ok.exit_code == 0, res_val_ok.output
    res_val_json = runner.invoke(app, ["validate", str(g_repo / "eidos"), "--json"])
    assert res_val_json.exit_code == 0 and orjson.loads(res_val_json.stdout)["is_clean"] is True

    # Introduce temporary broken spec to cover failure paths in `eidos validate` (Rich + --json)
    bad_spec = g_repo / "eidos" / "policies" / "bad.md"
    bad_spec.parent.mkdir(parents=True, exist_ok=True)
    bad_spec.write_text("---\ntype: product/policy\nid: bad\ntitle: Bad\n---\n# Bad\n", encoding="utf-8")
    assert runner.invoke(app, ["validate", str(g_repo / "eidos")]).exit_code == 1
    assert runner.invoke(app, ["validate", str(g_repo / "eidos"), "--json"]).exit_code == 1
    bad_spec.unlink()

    assert runner.invoke(app, ["spec", "list", "--path", str(g_repo / "eidos")]).exit_code == 0
    res_list_json = runner.invoke(app, ["spec", "list", "--path", str(g_repo / "eidos"), "--json"])
    assert res_list_json.exit_code == 0 and orjson.loads(res_list_json.stdout)["count"] >= 3
    empty_specs = tmp_path / "empty_specs"
    empty_specs.mkdir()
    assert runner.invoke(app, ["spec", "list", "--path", str(empty_specs)]).exit_code == 0
    assert runner.invoke(app, ["spec", "list", "--path", str(tmp_path / "missing_specs")]).exit_code == 1
    assert runner.invoke(app, ["spec", "list", "--type", "delta", "--path", str(g_repo / "eidos")]).exit_code == 1
    assert (
        runner.invoke(app, ["spec", "list", "--type", "delta", "--json", "--path", str(g_repo / "eidos")]).exit_code
        == 1
    )
    assert runner.invoke(app, ["spec", "show", "CNT-APP", "--path", str(g_repo / "eidos")]).exit_code == 0
    assert runner.invoke(app, ["spec", "show", "NO-SUCH-SPEC", "--path", str(g_repo / "eidos")]).exit_code == 1
    assert (
        runner.invoke(
            app, ["spec", "create", "policy", "POL-TEMP-01", "-t", "Temp Pol", "--path", str(g_repo / "eidos")]
        ).exit_code
        == 0
    )
    assert runner.invoke(app, ["spec", "delete", "POL-TEMP-01", "--path", str(g_repo / "eidos")]).exit_code == 0
    assert runner.invoke(app, ["spec", "schema"]).exit_code == 0
    assert runner.invoke(app, ["spec", "schema", "bogus-type"]).exit_code == 1

    # 5. Additional validator protocol & reference edge cases (GraphQL, Python Protocol, malformed OpenAPI/JSON Schema)
    (g_repo / "api.graphql").write_text("type Query {\n  user(id: ID!): String\n}\n", encoding="utf-8")
    (g_repo / "proto_iface.py").write_text(
        "from typing import Protocol\nclass StoragePort[T](Protocol):\n    def load(self, key: str) -> T: ...\n",
        encoding="utf-8",
    )
    (g_repo / "bad_openapi.yaml").write_text("paths: [unclosed\n", encoding="utf-8")
    (g_repo / "bad_schema.json").write_text("{unclosed\n", encoding="utf-8")
    (g_repo / "eidos" / "architecture" / "contracts" / "gql.md").write_text(
        "---\ntype: tech/contract\nid: CTR-GQL\ntitle: GraphQL\nstatus: active\nprotocol: graphql\ncontainer: CNT-APP\nspecification_file: api.graphql\n---\n# GQL\nExposes `query ghostOp`.\n",
        encoding="utf-8",
    )
    (g_repo / "eidos" / "architecture" / "contracts" / "pyproto.md").write_text(
        "---\ntype: tech/contract\nid: CTR-PYPROTO\ntitle: PyProto\nstatus: active\nprotocol: python_protocol\ncontainer: CNT-APP\nspecification_file: proto_iface.py\n---\n# PyProto\nExposes `def missing_fn(self)`.\n",
        encoding="utf-8",
    )
    (g_repo / "eidos" / "architecture" / "contracts" / "badoas.md").write_text(
        "---\ntype: tech/contract\nid: CTR-BADOAS\ntitle: Bad OAS\nstatus: active\nprotocol: openapi\ncontainer: CNT-APP\nspecification_file: bad_openapi.yaml\n---\n# Bad OAS\n",
        encoding="utf-8",
    )
    (g_repo / "eidos" / "architecture" / "contracts" / "badjs.md").write_text(
        "---\ntype: tech/contract\nid: CTR-BADJS\ntitle: Bad JS\nstatus: active\nprotocol: json_schema\ncontainer: CNT-APP\nspecification_file: bad_schema.json\n---\n# Bad JS\n",
        encoding="utf-8",
    )
    rep_more = validator.validate_directory(g_repo / "eidos")
    more_refs = "\n".join(rep_more.broken_references)
    assert "GraphQL operation 'user'" in more_refs and "ghostOp" in more_refs
    assert "StoragePort" in more_refs and "missing_fn" in more_refs
    assert "failed to parse" in more_refs

    # Circular DS extends + argparse + Click nested group/add_command + Typer positional arg parity + nested generics + entity ref type mismatch
    ds_a = g_repo / "eidos" / "design" / "systems" / "dsa" / "system.md"
    ds_b = g_repo / "eidos" / "design" / "systems" / "dsb" / "system.md"
    ds_a.parent.mkdir(parents=True, exist_ok=True)
    ds_b.parent.mkdir(parents=True, exist_ok=True)
    ds_a.write_text(
        "---\ntype: design/system\nid: DS-A\ntitle: A\nstatus: active\nextends: DS-B\n---\n# A\n", encoding="utf-8"
    )
    ds_b.write_text(
        "---\ntype: design/system\nid: DS-B\ntitle: B\nstatus: active\nextends: DS-A\n"
        "tokens:\n  manifest: /abs/escape/tokens.json\n---\n# B\n",
        encoding="utf-8",
    )
    (g_repo / "arg_cli.py").write_text(
        "import argparse\np = argparse.ArgumentParser()\ns = p.add_subparsers()\ns.add_parser('deploy')\n",
        encoding="utf-8",
    )
    (g_repo / "click_adv.py").write_text(
        "import click\n@click.group()\ndef root(): pass\n@root.group('db')\ndef db_grp(): pass\n"
        "@db_grp.command('migrate')\ndef mig(): pass\n"
        "@click.group()\ndef sub_g(): pass\n@sub_g.command('leaf')\ndef leaf_c(): pass\n"
        "@click.command()\ndef ping(): pass\n@click.command()\ndef solo(): pass\n"
        "root.add_command(sub_g, 'subg')\nsub_g.add_command(ping, 'subping')\n"
        "root.add_command(lambda: None, 'anon')\nsub_g.add_command(lambda: None, 'subanon')\n",
        encoding="utf-8",
    )
    (g_repo / "typer_sub_reg.py").write_text(
        "import typer\nchild_app = typer.Typer(name='child')\nauto_app = typer.Typer(name='autoname')\n"
        "@child_app.command('run')\ndef run_c(item: str = typer.Argument(...)): pass\n"
        "@auto_app.command('go')\ndef go_c(): pass\n"
        "def register(app):\n    sub_app.add_typer(child_app, name='child')\n",
        encoding="utf-8",
    )
    (g_repo / "typer_auto2.py").write_text(
        "import typer\nimp_auto = typer.Typer(name='impname')\n@imp_auto.command('hi')\ndef hi_c(): pass\n",
        encoding="utf-8",
    )
    (g_repo / "typer_pos.py").write_text(
        "import typer\nimport typer_sub_reg\nfrom typer_auto2 import imp_auto\n"
        "app = typer.Typer()\nsub_app = typer.Typer(name='sub')\napp.add_typer(sub_app, name='sub')\n"
        "app.add_typer(typer_sub_reg.auto_app)\napp.add_typer(imp_auto)\n"
        "typer_sub_reg.register(app)\n"
        "@app.command('build')\n"
        "def build_cmd(project_id: str = typer.Argument(...), tag: str = typer.Argument('latest')):\n    pass\n",
        encoding="utf-8",
    )
    (g_repo / "eidos" / "architecture" / "components" / "widget.md").write_text(
        "---\ntype: tech/component\nid: CMP-WIDGET\ntitle: Widget\ncontainer: CNT-APP\nstatus: active\nsource_path: src/main.py\n---\n"
        "# Widget\n\n## Public Surface\n* `Widget<Map<K, V>>.count[T]`\n* `Widget.plain`\n* `Widget.ready`\n* `WidgetId`\n",
        encoding="utf-8",
    )
    # Wrong entity type for .md path ref + policies dir recreated after spec delete
    (g_repo / "eidos" / "policies").mkdir(parents=True, exist_ok=True)
    (g_repo / "eidos" / "policies" / "wrong.md").write_text(
        "---\ntype: product/policy\nid: POL-WRONG-01\ntitle: Wrong\nstatus: draft\ncategory: quality\n---\n# Wrong\n",
        encoding="utf-8",
    )
    (g_repo / "eidos" / "deltas").mkdir(parents=True, exist_ok=True)
    (g_repo / "eidos" / "deltas" / "dlt-2026-099-ref.md").write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-099\ntitle: Bad Grad\nstatus: proposed\n"
        "graduated_from: eidos/policies/wrong.md\n"
        "intent:\n  kind: bug\n  motivation: Test .md ref type check.\n"
        "mutations:\n  - operation: modify\n    target: CNT-APP\n---\n# Bad Grad\n",
        encoding="utf-8",
    )
    (g_repo / "eidos" / "architecture" / "components" / "badref.md").write_text(
        "---\ntype: tech/component\nid: CMP-BADREF\ntitle: BadRef\ncontainer: POL-WRONG-01\nstatus: draft\nsource_path: src/main.py\n---\n# BadRef\n",
        encoding="utf-8",
    )
    (g_repo / "eidos" / "architecture" / "contracts" / "arg.md").write_text(
        "---\ntype: tech/contract\nid: CTR-ARG\ntitle: Arg\nstatus: active\nprotocol: cli_args\ncontainer: CNT-APP\nspecification_file: arg_cli.py\n---\n# Arg\n### `myarg other`\n",
        encoding="utf-8",
    )
    (g_repo / "eidos" / "architecture" / "contracts" / "clickadv.md").write_text(
        "---\ntype: tech/contract\nid: CTR-CLICKADV\ntitle: ClickAdv\nstatus: active\nprotocol: cli_args\ncontainer: CNT-APP\nspecification_file: click_adv.py\n---\n"
        "# ClickAdv\n### `root db`\n* **Sub-commands**:\n  - `root db wrong`: Wrong.\n"
        "### `root subg`\n* **Sub-commands**:\n  - `root subg leaf`: Leaf.\n",
        encoding="utf-8",
    )
    (g_repo / "eidos" / "architecture" / "contracts" / "typerpos.md").write_text(
        "---\ntype: tech/contract\nid: CTR-TYPERPOS\ntitle: TyperPos\nstatus: active\nprotocol: cli_args\ncontainer: CNT-APP\nspecification_file: typer_pos.py\n---\n"
        "# TyperPos\n### `tool build --flag <VAL> --verbose <wrong_name> [extra_opt]`\n### `tool build <only_one>`\n",
        encoding="utf-8",
    )
    rep_adv = validator.validate_directory(g_repo / "eidos")
    adv_refs = "\n".join(rep_adv.broken_references)
    assert "Circular design system inheritance" in adv_refs
    assert "outside repository root" in adv_refs
    assert "has type 'product/policy', expected product/exploration" in adv_refs
    assert "deploy" in adv_refs
    assert "solo" in adv_refs and "db migrate" in adv_refs
    assert "autoname" in adv_refs and "impname" in adv_refs
    assert "positional" in adv_refs


def test_ts_and_js_exported_variable_public_surface(tmp_path: Path, validator: SpecValidator) -> None:
    repo = tmp_path / "ts_js_surface"
    src = repo / "src"
    src.mkdir(parents=True)
    components = repo / "eidos/architecture/components"
    containers = repo / "eidos/architecture/containers"
    components.mkdir(parents=True)
    containers.mkdir(parents=True)
    (containers / "app.md").write_text(
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\n"
        "container_type: library\nruntime: TypeScript / JavaScript\nsource_path: src\n---\n"
        "# App\n\n## Public Surface\n* `DATA`\n* `JS_DATA`\n* `CJS_DATA`\n",
        encoding="utf-8",
    )
    specs = []
    for suffix, name in (("ts", "DATA"), ("tsx", "VIEW"), ("js", "JS_DATA"), ("jsx", "JSX_VIEW"), ("mjs", "MJS_DATA")):
        (src / f"app.{suffix}").write_text(
            f'export const {name} = "ready", {name}_OPTIONS = {{enabled: true}};\n'
            f"const {name}_LOCAL = 3, {name}_PRIVATE = 4;\nexport {{ {name}_LOCAL }};\n",
            encoding="utf-8",
        )
        spec = components / f"app-{suffix}.md"
        spec.write_text(
            f"---\ntype: tech/component\nid: CMP-{suffix.upper()}\ntitle: App {suffix}\n"
            f"container: CNT-APP\nstatus: active\nsource_path: src/app.{suffix}\n---\n"
            f"# App\n\n## Public Surface\n* `{name}`\n* `{name}_OPTIONS`\n* `{name}_LOCAL`\n",
            encoding="utf-8",
        )
        specs.append(spec)
    (src / "legacy.cjs").write_text(
        'const CJS_DATA = "ready";\nmodule.exports = { CJS_DATA };\nexports.CJS_DIRECT = 1;\n',
        encoding="utf-8",
    )
    cjs_spec = components / "app-cjs.md"
    cjs_spec.write_text(
        "---\ntype: tech/component\nid: CMP-CJS\ntitle: App CJS\n"
        "container: CNT-APP\nstatus: active\nsource_path: src/legacy.cjs\n---\n"
        "# App CJS\n\n## Public Surface\n* `CJS_DATA`\n* `CJS_DIRECT`\n",
        encoding="utf-8",
    )
    report = validator.validate_directory(repo / "eidos")
    assert report.is_clean, report.broken_references

    # Private non-exported JS/TS binding must still be rejected on container Public Surface
    (containers / "app.md").write_text(
        (containers / "app.md").read_text(encoding="utf-8") + "* `DATA_PRIVATE`\n",
        encoding="utf-8",
    )
    report_priv = validator.validate_directory(repo / "eidos")
    assert not report_priv.is_clean
    assert any("DATA_PRIVATE" in error for error in report_priv.broken_references)

    # Absent symbol must still be flagged on component Public Surface
    specs[0].write_text(specs[0].read_text(encoding="utf-8") + "* `MISSING_DATA`\n", encoding="utf-8")
    report_missing = validator.validate_directory(repo / "eidos")
    assert not report_missing.is_clean
    assert any("MISSING_DATA" in error for error in report_missing.broken_references)


def test_advisory_warnings_overscoped_source_path_and_prose_symbols(tmp_path: Path) -> None:
    """Verify INV-VALIDATION-ADVISORY-WARNINGS: non-blocking warnings for over-scoped CMP-*.source_path entries,
    2-tier lazy high-precision prose symbol drift, CLI/drift surfacing, and zero false warnings on Eidos's own catalog."""
    import json

    from typer.testing import CliRunner

    from eidos.cli.main import app as cli_app
    from eidos.vcs.drift import detect_drift

    # 1. Eidos's own catalog must validate cleanly with ZERO false-positive advisory warnings.
    repo_eidos = Path(__file__).parent.parent / "eidos"
    self_report = SpecValidator().validate_directory(repo_eidos, check_import_boundaries=False)
    assert self_report.is_clean, f"Self catalog errors: {self_report.schema_errors} / {self_report.broken_references}"
    assert self_report.warnings == [], f"Unexpected warnings on Eidos catalog: {self_report.warnings}"

    # 2. Synthetic git repo testing:
    #    - Over-scoped directory (src/unrelated) and standalone file (src/stray.py) -> warned
    #    - Imported sibling helper (src/auth/helper.py) -> NOT warned
    #    - C# shared-namespace siblings -> NOT warned
    #    - Prose inherited method + Tier-2 lazy symbol + external types + bare PascalCase + contrastive cues -> NOT warned
    #    - Prose ghost method on real class, deleted Class.Call(), deleted func() -> warned
    #    - eidos validate (--json & terminal) and eidos drift (--json & terminal) surface warnings with exit 0
    ws = tmp_path / "adv_repo"
    eidos_dir = ws / "eidos"
    (eidos_dir / "domains" / "core").mkdir(parents=True)
    (eidos_dir / "architecture" / "containers").mkdir(parents=True)
    (eidos_dir / "architecture" / "components").mkdir(parents=True)
    (ws / "src" / "auth").mkdir(parents=True)
    (ws / "src" / "unrelated").mkdir(parents=True)
    (ws / "src" / "lazy_only").mkdir(parents=True)
    (ws / "src" / "cs_mod").mkdir(parents=True)

    (ws / "src" / "auth" / "helper.py").write_text(
        "class BaseAuth:\n    def base_op(self) -> bool:\n        return True\n\n"
        "def internal_check() -> bool:\n    return True\n",
        encoding="utf-8",
    )
    (ws / "src" / "auth" / "service.py").write_text(
        "from src.auth.helper import BaseAuth, internal_check\n\n"
        "class AuthService(BaseAuth):\n"
        "    def authenticate(self) -> bool:\n"
        "        return internal_check()\n",
        encoding="utf-8",
    )
    (ws / "src" / "unrelated" / "billing.py").write_text(
        "def compute_invoice() -> int:\n    return 42\n",
        encoding="utf-8",
    )
    (ws / "src" / "stray.py").write_text(
        "def stray_fn() -> None:\n    pass\n",
        encoding="utf-8",
    )
    (ws / "src" / "lazy_only" / "worker.py").write_text(
        "def lazy_only_fn() -> str:\n    return 'ok'\n",
        encoding="utf-8",
    )
    (ws / "src" / "cs_mod" / "A.cs").write_text(
        "namespace Demo.Cs;\npublic class Alpha { public void Run() {} }\n",
        encoding="utf-8",
    )
    (ws / "src" / "cs_mod" / "B.cs").write_text(
        "namespace Demo.Cs;\npublic class BetaHelper { public void Assist() {} }\n",
        encoding="utf-8",
    )

    (eidos_dir / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-ADV\ntitle: Advisory Demo\nstatus: active\narchetypes:\n  - api\n---\n# Advisory Demo\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "core" / "domain.md").write_text(
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core\nstatus: active\nclassification: core\n---\n# Core\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "backend.md").write_text(
        "---\ntype: tech/container\nid: CNT-BACKEND\ntitle: Backend\nstatus: active\n"
        "container_type: service\nruntime: Python\ndomain: DOM-CORE\nsource_path: src\n---\n"
        "# Backend\n\nUses `Pydantic`, `PostgreSQL`, and `Path.resolve()` while invoking `lazy_only_fn()`.\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "auth.md").write_text(
        "---\ntype: tech/component\nid: CMP-AUTH\ntitle: Auth\ncontainer: CNT-BACKEND\nstatus: active\n"
        "source_path:\n"
        "  - src/auth/service.py\n"
        "  - src/auth/helper.py\n"
        "  - src/unrelated\n"
        "  - src/stray.py\n"
        "---\n"
        "# Component: Auth\n\n"
        "## Responsibility\n"
        "Validates credentials using `AuthService.base_op()`, `lazy_only_fn()`, and `len(items)`.\n"
        "Replaces `LegacyAuth.Verify()` and `old_removed_fn()`.\n"
        "Also accidentally cites `AuthService.ghost_method`, `DeletedService.Execute()`, and `removed_helper()`.\n\n"
        "## Public Surface\n"
        "* `AuthService.authenticate()`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "cs-comp.md").write_text(
        "---\ntype: tech/component\nid: CMP-CS\ntitle: CsComp\ncontainer: CNT-BACKEND\nstatus: active\n"
        "source_path:\n"
        "  - src/cs_mod/A.cs\n"
        "  - src/cs_mod/B.cs\n"
        "---\n"
        "# Component: CsComp\n\n"
        "## Public Surface\n"
        "* `Alpha.Run()`\n",
        encoding="utf-8",
    )

    rep = SpecValidator().validate_directory(eidos_dir, check_import_boundaries=False)
    assert rep.is_clean, f"Advisory warnings must be non-blocking: {rep.schema_errors} / {rep.broken_references}"
    joined = "\n".join(rep.warnings)
    # Check 1 assertions
    assert "src/unrelated" in joined
    assert "src/stray.py" in joined
    assert "src/auth/helper.py" not in joined
    assert "src/cs_mod/B.cs" not in joined
    # Check 2 assertions
    assert "AuthService.ghost_method" in joined
    assert "DeletedService.Execute()" in joined
    assert "removed_helper()" in joined
    assert "base_op" not in joined
    assert "lazy_only_fn" not in joined
    assert "LegacyAuth" not in joined
    assert "old_removed_fn" not in joined
    assert "Pydantic" not in joined
    assert "PostgreSQL" not in joined
    assert "Path.resolve" not in joined

    # 3. Verify eidos validate CLI (--json & terminal) surfaces warnings with exit code 0
    runner = CliRunner()
    res_json = runner.invoke(cli_app, ["validate", str(eidos_dir), "--json"])
    assert res_json.exit_code == 0, res_json.output
    val_payload = json.loads(res_json.output)
    assert val_payload["is_clean"] is True
    assert len(val_payload["warnings"]) == len(rep.warnings)

    res_term = runner.invoke(cli_app, ["validate", str(eidos_dir)])
    assert res_term.exit_code == 0, res_term.output
    assert "Advisory Validation Warnings" in res_term.output

    # 4. Initialize git repo and verify detect_drift + eidos drift (--json & terminal) surface validation_warnings with exit 0
    init_git_repo(ws, user_name="Test", user_email="test@example.com", commit_msg="init")

    drift_res = detect_drift(repo_root=ws, eidos_dir=eidos_dir, uncommitted=True)
    assert drift_res.is_clean is True
    assert len(drift_res.validation_warnings) == len(rep.warnings)

    drift_json = runner.invoke(cli_app, ["drift", "--path", str(eidos_dir), "--uncommitted", "--json"])
    assert drift_json.exit_code == 0, drift_json.output
    drift_payload = json.loads(drift_json.output)
    assert drift_payload["is_clean"] is True
    assert len(drift_payload["validation_warnings"]) == len(rep.warnings)

    drift_term = runner.invoke(cli_app, ["drift", "--path", str(eidos_dir), "--uncommitted"])
    assert drift_term.exit_code == 0, drift_term.output
    assert "Advisory Validation Warnings" in drift_term.output


def test_persistent_public_surface_symbol_cache_hit_invalidation_and_nonblocking_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify INV-INDEX-PUBLIC-SURFACE-CACHE: SQLite public_surface_cache hit, invalidation, and non-blocking lock fallback."""
    import os
    import time

    from eidos.core.index.ast.indexer import AstGrepIndexer
    from eidos.core.index.graph.storage import (
        _db_lock_path,
        load_public_surface_cache,
        save_public_surface_cache,
    )
    from eidos.core.spec.surface_validator import PublicSurfaceValidator

    ws = tmp_path / "ps_cache_ws"
    eidos_dir = ws / "eidos"
    (eidos_dir / "architecture" / "containers").mkdir(parents=True)
    (eidos_dir / "architecture" / "components").mkdir(parents=True)
    (ws / "src" / "pkg").mkdir(parents=True)
    src_file = ws / "src" / "pkg" / "engine.py"
    src_file.write_text("class Engine:\n    def run(self) -> int:\n        return 1\n", encoding="utf-8")

    (eidos_dir / "architecture" / "containers" / "core.md").write_text(
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\n"
        "container_type: library\nruntime: Python\nsource_path: src/pkg\n---\n# Core\n\n## Public Surface\n* `Engine`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "eng.md").write_text(
        "---\ntype: tech/component\nid: CMP-ENG\ntitle: Engine\nstatus: active\n"
        "container: CNT-CORE\nsource_path: src/pkg/engine.py\n---\n# Engine\n\n## Public Surface\n* `Engine.run()`\n",
        encoding="utf-8",
    )

    db_path = eidos_dir / ".cache" / "index.db"
    PublicSurfaceValidator._PUBLIC_SURFACE_SYMBOL_CACHE.clear()
    PublicSurfaceValidator._PUBLIC_SURFACE_SHA_CACHE.clear()
    PublicSurfaceValidator._PENDING_PERSIST_ROWS.clear()

    # 1. Cold run parses AST and persists to public_surface_cache (including sha256)
    rep1 = SpecValidator().validate_directory(eidos_dir, check_import_boundaries=False)
    assert rep1.is_clean, f"Cold validate failed: {rep1.schema_errors} / {rep1.broken_references}"
    rows = load_public_surface_cache(db_path)
    assert str(src_file.resolve()) in rows
    assert len(rows[str(src_file.resolve())]) == 5
    assert len(rows[str(src_file.resolve())][4]) == 64

    # 2. Clear in-memory caches; warm run hydrates from SQLite with zero AstGrepIndexer.extract_symbols calls
    PublicSurfaceValidator._PUBLIC_SURFACE_SYMBOL_CACHE.clear()
    PublicSurfaceValidator._PUBLIC_SURFACE_SHA_CACHE.clear()
    PublicSurfaceValidator._PENDING_PERSIST_ROWS.clear()
    orig_extract = AstGrepIndexer.extract_symbols
    extract_calls = 0

    def _spy_extract(self, *args, **kwargs):
        nonlocal extract_calls
        extract_calls += 1
        return orig_extract(self, *args, **kwargs)

    monkeypatch.setattr(AstGrepIndexer, "extract_symbols", _spy_extract)
    rep2 = SpecValidator().validate_directory(eidos_dir, check_import_boundaries=False)
    assert rep2.is_clean
    assert extract_calls == 0, "Expected warm validation to hit public_surface_cache without AST re-parsing"

    # Second hydrate when key is already in memory is a no-op
    assert PublicSurfaceValidator.hydrate_persistent_cache(db_path) == 0

    # 3. Editing source file invalidates cache immediately and catches drift
    src_file.write_text("class Engine:\n    def execute(self) -> int:\n        return 2\n", encoding="utf-8")
    os.utime(src_file, ns=(time.time_ns() + 2_000_000_000, time.time_ns() + 2_000_000_000))
    rep3 = SpecValidator().validate_directory(eidos_dir, check_import_boundaries=False)
    assert not rep3.is_clean
    assert any("Engine.run" in b for b in rep3.broken_references)
    assert extract_calls >= 1

    # Restore valid source file and test corrupt payload + deleted_keys + non-blocking lock contention
    src_file.write_text("class Engine:\n    def run(self) -> int:\n        return 3\n", encoding="utf-8")
    os.utime(src_file, ns=(time.time_ns() + 4_000_000_000, time.time_ns() + 4_000_000_000))
    assert PublicSurfaceValidator._deserialize_public_surface_entry("not-json") is None
    assert PublicSurfaceValidator._deserialize_public_surface_entry("[1]") is None
    save_public_surface_cache(db_path, [(str(src_file.resolve()), 1, 1, "1", "corrupt")])
    PublicSurfaceValidator._PUBLIC_SURFACE_SYMBOL_CACHE.clear()
    PublicSurfaceValidator._PUBLIC_SURFACE_SHA_CACHE.clear()
    assert PublicSurfaceValidator.hydrate_persistent_cache(db_path) == 0
    save_public_surface_cache(db_path, [], deleted_keys=[str(src_file.resolve())])
    assert str(src_file.resolve()) not in load_public_surface_cache(db_path)
    assert PublicSurfaceValidator.flush_persistent_cache(db_path) == 0

    # 4. Contended index.db.lock skips save_public_surface_cache without blocking
    if os.name != "nt":
        import fcntl

        lock_p = _db_lock_path(db_path)
        lock_p.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(lock_p), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            PublicSurfaceValidator._PUBLIC_SURFACE_SYMBOL_CACHE.clear()
            PublicSurfaceValidator._PUBLIC_SURFACE_SHA_CACHE.clear()
            PublicSurfaceValidator._PENDING_PERSIST_ROWS.clear()
            t0 = time.monotonic()
            rep4 = SpecValidator().validate_directory(eidos_dir, check_import_boundaries=False)
            elapsed = time.monotonic() - t0
            assert rep4.is_clean
            assert elapsed < 3.0
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)


def test_public_surface_cache_sha256_cross_clone_warm_start_and_legacy_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify public_surface_cache sha256 warm-start hits across different paths/mtimes and legacy 5-column read fallback."""
    import hashlib
    import os
    import shutil
    import sqlite3
    import time

    from eidos.core.index.ast.indexer import AstGrepIndexer
    from eidos.core.index.graph.storage import (
        ensure_cache_schema,
        load_public_surface_cache,
        open_cache_connection,
        save_public_surface_cache,
    )
    from eidos.core.spec.surface_validator import PUBLIC_SURFACE_EXTRACTOR_VERSION, PublicSurfaceValidator

    # 1. Storage 5-tuple & 6-tuple roundtrip + legacy 5-column schema read fallback (filtered & unfiltered)
    roundtrip_db = tmp_path / "roundtrip.db"
    conn = open_cache_connection(roundtrip_db)
    ensure_cache_schema(conn)
    conn.close()
    save_public_surface_cache(
        roundtrip_db,
        [
            ("/builder/a.py", 100, 50, PUBLIC_SURFACE_EXTRACTOR_VERSION, '{"p":[]}', "abc123"),
            ("/builder/b.py", 200, 60, PUBLIC_SURFACE_EXTRACTOR_VERSION, '{"p":[]}'),
        ],
    )
    loaded = load_public_surface_cache(roundtrip_db)
    assert loaded["/builder/a.py"] == (100, 50, PUBLIC_SURFACE_EXTRACTOR_VERSION, '{"p":[]}', "abc123")
    assert loaded["/builder/b.py"] == (200, 60, PUBLIC_SURFACE_EXTRACTOR_VERSION, '{"p":[]}', "")

    legacy_db = tmp_path / "legacy_5col.db"
    lconn = open_cache_connection(legacy_db)
    ensure_cache_schema(lconn)
    lconn.execute("DROP TABLE public_surface_cache;")
    lconn.execute(
        """
        CREATE TABLE public_surface_cache (
            file_path TEXT PRIMARY KEY,
            mtime_ns INTEGER NOT NULL,
            st_size INTEGER NOT NULL,
            extractor_version TEXT NOT NULL,
            payload_json TEXT NOT NULL
        );
        """
    )
    lconn.execute(
        "INSERT INTO public_surface_cache VALUES ('/old/mod.py', 42, 99, ?, '{\"p\":[]}');",
        (PUBLIC_SURFACE_EXTRACTOR_VERSION,),
    )
    lconn.commit()
    lconn.close()
    assert load_public_surface_cache(legacy_db) == {
        "/old/mod.py": (42, 99, PUBLIC_SURFACE_EXTRACTOR_VERSION, '{"p":[]}', "")
    }
    assert load_public_surface_cache(legacy_db, extractor_version=PUBLIC_SURFACE_EXTRACTOR_VERSION) == {
        "/old/mod.py": (42, 99, PUBLIC_SURFACE_EXTRACTOR_VERSION, '{"p":[]}', "")
    }

    # Non-missing-column OperationalError must NOT retry the 5-col fallback and fails open cleanly to {}
    broken_calls = 0

    class _BrokenConn:
        def execute(self, *_a: object, **_kw: object) -> object:
            nonlocal broken_calls
            broken_calls += 1
            raise sqlite3.OperationalError("database disk image is malformed")

        def close(self) -> None:
            pass

    monkeypatch.setattr("eidos.core.index.graph.storage.open_cache_connection", lambda *_a, **_kw: _BrokenConn())
    assert load_public_surface_cache(legacy_db) == {}
    assert broken_calls == 1
    monkeypatch.undo()

    # 2. Cross-clone warm-start: Clone A builds cache, snapshot copied to Clone B with different path & mtime_ns
    def _build_clone(root: Path) -> tuple[Path, Path]:
        eidos_dir = root / "eidos"
        (eidos_dir / "architecture" / "containers").mkdir(parents=True)
        (eidos_dir / "architecture" / "components").mkdir(parents=True)
        (root / "src" / "pkg").mkdir(parents=True)
        src_file = root / "src" / "pkg" / "greeter.py"
        src_file.write_text(
            "class Greeter:\n    def greet(self, name: str) -> str:\n        return name\n", encoding="utf-8"
        )
        (eidos_dir / "architecture" / "containers" / "core.md").write_text(
            "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\n"
            "container_type: library\nruntime: Python\nsource_path: src/pkg\n---\n# Core\n\n## Public Surface\n* `Greeter`\n",
            encoding="utf-8",
        )
        (eidos_dir / "architecture" / "components" / "greeter.md").write_text(
            "---\ntype: tech/component\nid: CMP-GREETER\ntitle: Greeter\nstatus: active\n"
            "container: CNT-CORE\nsource_path: src/pkg/greeter.py\n---\n# Greeter\n\n## Public Surface\n* `Greeter.greet()`\n",
            encoding="utf-8",
        )
        return eidos_dir, src_file

    eidos_a, src_a = _build_clone(tmp_path / "clone_a")
    eidos_b, src_b = _build_clone(tmp_path / "clone_b")
    os.utime(src_b, ns=(time.time_ns() + 10_000_000_000, time.time_ns() + 10_000_000_000))

    PublicSurfaceValidator._PUBLIC_SURFACE_SYMBOL_CACHE.clear()
    PublicSurfaceValidator._PUBLIC_SURFACE_SHA_CACHE.clear()
    PublicSurfaceValidator._PENDING_PERSIST_ROWS.clear()
    rep_a = SpecValidator().validate_directory(eidos_a, check_import_boundaries=False)
    assert rep_a.is_clean

    # Simulate remote snapshot pulled into Clone B (including cross-OS Windows path normalization)
    db_a = eidos_a / ".cache" / "index.db"
    db_b = eidos_b / ".cache" / "index.db"
    db_b.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(db_a, db_b)
    # Rewrite stored path to a Windows-style builder path so only sha256 fallback can match
    rows_a = load_public_surface_cache(db_b)
    mtime_a, size_a, ver_a, payload_a, sha_a = rows_a[str(src_a.resolve())]
    assert sha_a == hashlib.sha256(src_b.read_bytes()).hexdigest()
    save_public_surface_cache(
        db_b,
        [(r"C:\ci-worker\repo\src\pkg\greeter.py", mtime_a, size_a, ver_a, payload_a, sha_a)],
        deleted_keys=[str(src_a.resolve())],
    )

    PublicSurfaceValidator._PUBLIC_SURFACE_SYMBOL_CACHE.clear()
    PublicSurfaceValidator._PUBLIC_SURFACE_SHA_CACHE.clear()
    PublicSurfaceValidator._PENDING_PERSIST_ROWS.clear()

    extract_calls = 0
    orig_extract = AstGrepIndexer.extract_symbols

    def _spy_extract(self, *args, **kwargs):
        nonlocal extract_calls
        extract_calls += 1
        return orig_extract(self, *args, **kwargs)

    monkeypatch.setattr(AstGrepIndexer, "extract_symbols", _spy_extract)
    rep_b = SpecValidator().validate_directory(eidos_b, check_import_boundaries=False)
    assert rep_b.is_clean
    assert extract_calls == 0, "Expected sha256 fallback warm-start hit across clone paths/mtimes with zero AST parses!"

    # Subsequent run also finds Clone B's local path persisted with matching mtime_ns and sha256
    rows_b = load_public_surface_cache(db_b)
    assert str(src_b.resolve()) in rows_b
    assert rows_b[str(src_b.resolve())][4] == sha_a

    # Editing Clone B file changes content sha256 and catches drift immediately
    src_b.write_text("class Greeter:\n    def wave(self) -> str:\n        return 'hi'\n", encoding="utf-8")
    os.utime(src_b, ns=(time.time_ns() + 20_000_000_000, time.time_ns() + 20_000_000_000))
    rep_b2 = SpecValidator().validate_directory(eidos_b, check_import_boundaries=False)
    assert not rep_b2.is_clean
    assert any("Greeter.greet" in b for b in rep_b2.broken_references)
    assert extract_calls >= 1

    # 3. Verify _lru_cache_put bounds both in-memory caches at _PUBLIC_SURFACE_CACHE_MAX_ENTRIES
    monkeypatch.setattr(PublicSurfaceValidator, "_PUBLIC_SURFACE_CACHE_MAX_ENTRIES", 1)
    tiny_cache: dict[str, int] = {}
    PublicSurfaceValidator._lru_cache_put(tiny_cache, "k1", 1)
    PublicSurfaceValidator._lru_cache_put(tiny_cache, "k2", 2)
    assert tiny_cache == {"k2": 2}
