"""Tests verifying first-class tech/security (SEC-*) schema, singleton enforcement, 9-section template,
init/scaffolding lifecycle, Pydantic models, and SpecDelta mutations (INV-SECURITY-SPEC-SCHEMA-AND-SINGLETON)."""

from __future__ import annotations

from pathlib import Path

import pytest

from eidos.core.lifecycle.delta_baseline import _EIDOS_ROOT_SPEC_FILES, _lexical_eidos_rel_path
from eidos.core.lifecycle.delta_verifier import detect_delta_conflicts, verify_delta_mutations
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.lifecycle.scaffolder import create_spec, get_spec_schema_info
from eidos.core.spec.markdown_dialect import lint_markdown_dialect
from eidos.core.spec.mermaid_validator import extract_mermaid_blocks, validate_mermaid_blocks
from eidos.core.spec.models import (
    DOC_TYPE_TO_PREFIX,
    ENTITY_PREFIX_REGISTRY,
    TYPE_TO_SCHEMA_NAME,
    VALID_SPEC_TYPES,
    FrontmatterModel,
    OperatingEnvelopeModel,
    OutOfScopeThreatModel,
    TrustBoundaryModel,
    TrustedAssumptionModel,
    infer_entity_type_from_path,
    resolve_entity_prefix_meta,
)
from eidos.core.spec.parser import dump_spec_document, parse_spec_file
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.assets import get_spec_template_path, render_spec_template
from tests._helpers import commit_all, init_git_repo


def _write_minimal_catalog(repo: Path) -> Path:
    """Seed a minimal valid repo with CNT-API, CNT-WORKER, POL-AUTH, and INV-API-SAFE."""
    eidos_dir = repo / "eidos"
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "app.py").write_text("def handle():\n    return True\n", encoding="utf-8")
    (repo / "tests").mkdir(parents=True, exist_ok=True)
    (repo / "tests" / "test_app.py").write_text(
        'def test_api_safe():\n    """Verify INV-API-SAFE."""\n    assert True\n',
        encoding="utf-8",
    )

    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "policies").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "deltas").mkdir(parents=True, exist_ok=True)

    (eidos_dir / "system.md").write_text(
        "---\n"
        "type: product/system\n"
        "id: SYS-ACME\n"
        'title: "Acme Platform"\n'
        "status: active\n"
        "archetypes:\n"
        "  - service\n"
        "---\n"
        "# System: Acme Platform\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "api.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-API\n"
        'title: "API Gateway"\n'
        "status: active\n"
        "container_type: service\n"
        'runtime: "Python 3.12"\n'
        'source_path: "src/app.py"\n'
        "---\n"
        "# Container: API Gateway\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "worker.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-WORKER\n"
        'title: "Background Worker"\n'
        "status: active\n"
        "container_type: background_worker\n"
        'runtime: "Python 3.12"\n'
        'source_path: "src/app.py"\n'
        "---\n"
        "# Container: Background Worker\n",
        encoding="utf-8",
    )
    (eidos_dir / "policies" / "auth.md").write_text(
        "---\n"
        "type: product/policy\n"
        "id: POL-AUTH\n"
        'title: "API Auth Policy"\n'
        "status: active\n"
        "category: security\n"
        "severity: blocking\n"
        "invariants:\n"
        "  - id: INV-API-SAFE\n"
        '    rule: "All API routes must validate caller credentials."\n'
        '    test_binding: "tests/test_app.py::test_api_safe"\n'
        "---\n"
        "# Policy: API Auth Policy\n",
        encoding="utf-8",
    )
    return eidos_dir


def _full_security_fm(*, status: str = "active", sec_id: str = "SEC-ACME") -> dict:
    return {
        "type": "tech/security",
        "id": sec_id,
        "title": "Acme Security Scope",
        "status": status,
        "version": "1.0.0",
        "operating_envelope": {
            "deployment_model": ["service", "ci-runner"],
            "privilege_model": "Unprivileged container user reading config.md and serving API requests.",
            "multi_tenant": False,
            "network_exposure": "private-vpc",
        },
        "trusted": [
            {
                "id": "TRUST-VPC-HOST",
                "subject": "Managed Kubernetes node and notes.md operator runbook",
                "precondition": "Single-tenant VPC; invalidated if exposed publicly without mTLS or README.md review.",
                "scope": ["CNT-API"],
            },
            {
                "id": "TRUST-GLOBAL-RUNTIME",
                "subject": "OS kernel and container runtime",
                "precondition": "Standard non-root container isolation holds.",
            },
        ],
        "trust_boundaries": [
            {
                "id": "TB-PUBLIC-HTTP",
                "title": "External HTTP API Ingress",
                "untrusted_inputs": ["HTTP request bodies", "eidos/**/*.md"],
                "targets": ["CNT-API", "eidos/architecture/containers/worker.md"],
                "controls": "Strict schema validation and auth middleware (see SECURITY.md).",
                "policies": ["POL-AUTH"],
                "invariants": ["INV-API-SAFE"],
            }
        ],
        "out_of_scope": [
            {
                "id": "OOS-HOST-ROOT",
                "threat": "Compromised host kernel or local notes.md tampering",
                "reason": "Same-host root compromise bypasses all userland controls.",
                "delegated_to": "SECURITY.md",
            }
        ],
        "decisions": [
            {
                "id": "DEC-SEC-PROPORTIONAL-BOUNDARY",
                "title": "Focus Application Controls on External Ingress",
                "decision": "Enforce strict validation at TB-PUBLIC-HTTP while delegating host isolation.",
                "rationale": "Keeps defensive controls proportional to actual trust boundaries.",
            }
        ],
    }


def test_security_spec_schema_singleton_init_scaffolding_and_delta_mutations(tmp_path: Path) -> None:
    """Verify INV-SECURITY-SPEC-SCHEMA-AND-SINGLETON: v1 schema, 9-section template + QuickJS Mermaid,
    singleton eidos/security.md placement & ID uniqueness, x-eidos-ref, prose-key exemption,
    create_spec/init_repository matrix, and composable SpecDelta add/modify vs remove/deprecate rules."""
    validator = SpecValidator()

    # 1. Registry and schema counts (20 prefixes, 18 schemas)
    assert len(ENTITY_PREFIX_REGISTRY) == 20
    assert len(TYPE_TO_SCHEMA_NAME) == 18
    assert ENTITY_PREFIX_REGISTRY["SEC-"] == ("security", "tech/security", "tech/security.schema.yaml")
    assert DOC_TYPE_TO_PREFIX["tech/security"] == "SEC-"
    assert VALID_SPEC_TYPES["security"] == "tech/security"
    assert resolve_entity_prefix_meta("SEC-ACME") == ("SEC-", "security", "tech/security")
    assert "tech/security.schema.yaml" in validator._schema_cache
    assert "security.md" in _EIDOS_ROOT_SPEC_FILES

    # 2. Elaborate 9-section template passes strict Markdown dialect & QuickJS Mermaid validation
    rendered = render_spec_template("tech/security", heading="Acme Security Scope")
    assert "# Security Scope: Acme Security Scope" in rendered
    for idx in range(1, 10):
        assert f"## {idx}. " in rendered
    assert "ENVELOPE-CHALLENGE" in rendered
    assert "TB-*" in rendered and "TRUST-*" in rendered and "OOS-*" in rendered
    assert lint_markdown_dialect(rendered) == []
    m_blocks = extract_mermaid_blocks(rendered)
    assert len(m_blocks) == 1
    m_results, _ = validate_mermaid_blocks(m_blocks)
    assert m_results and m_results[0].is_valid, m_results[0].error_message

    # 3. Full populated tech/security passes validation including x-eidos-ref & prose .md exemption
    repo = tmp_path / "acme_repo"
    eidos_dir = _write_minimal_catalog(repo)
    sec_path = eidos_dir / "security.md"
    sec_path.write_text(dump_spec_document(_full_security_fm(), rendered), encoding="utf-8")

    report = validator.validate_directory(eidos_dir)
    assert report.is_clean, f"schema_errors={report.schema_errors}, broken_refs={report.broken_references}"
    # TRUST-*/TB-*/OOS-* must not pollute report.entity_index cardinality
    assert len(report.entity_index) == report.total_docs
    assert "SEC-ACME" in report.entity_index
    assert "TB-PUBLIC-HTTP" not in report.entity_index
    assert "TRUST-VPC-HOST" not in report.entity_index
    assert "OOS-HOST-ROOT" not in report.entity_index

    # 4. Empty trusted / trust_boundaries / out_of_scope permitted across ALL lifecycle statuses
    for st in ("draft", "planned", "active", "deprecated", "retired"):
        empty_fm = {
            "type": "tech/security",
            "id": "SEC-ACME",
            "title": "Acme Security Scope",
            "status": st,
            "operating_envelope": {
                "deployment_model": ["library"],
                "privilege_model": "In-process library executing with caller privileges.",
            },
            "trusted": [],
            "trust_boundaries": [],
            "out_of_scope": [],
        }
        sec_path.write_text(dump_spec_document(empty_fm, rendered), encoding="utf-8")
        rep_st = validator.validate_directory(eidos_dir)
        assert rep_st.is_clean, f"status={st} failed: {rep_st.schema_errors} {rep_st.broken_references}"

    # 5. Strict additionalProperties: false enforcement + broken x-eidos-ref detection
    bad_extra = _full_security_fm()
    bad_extra["unexpected_top_key"] = True
    bad_extra["operating_envelope"]["extra_env_key"] = "nope"
    sec_path.write_text(dump_spec_document(bad_extra, rendered), encoding="utf-8")
    rep_extra = validator.validate_directory(eidos_dir)
    assert not rep_extra.is_clean
    assert any(
        "unexpected_top_key" in e or "Additional properties" in e
        for e in rep_extra.schema_errors.get("eidos/security.md", [])
    )

    missing_inv = "INV-" + "MISSING"
    bad_refs = _full_security_fm()
    bad_refs["trust_boundaries"][0]["targets"] = ["CNT-MISSING"]
    bad_refs["trust_boundaries"][0]["policies"] = ["POL-MISSING"]
    bad_refs["trust_boundaries"][0]["invariants"] = [missing_inv]
    sec_path.write_text(dump_spec_document(bad_refs, rendered), encoding="utf-8")
    rep_refs = validator.validate_directory(eidos_dir)
    assert not rep_refs.is_clean
    assert any("CNT-MISSING" in b for b in rep_refs.broken_references)
    assert any("POL-MISSING" in b for b in rep_refs.broken_references)
    assert any(missing_inv in b for b in rep_refs.broken_references)

    # 6. Document-local duplicate TRUST-*/TB-*/OOS-* IDs fail closed
    dup_local = _full_security_fm()
    dup_local["trust_boundaries"].append(dict(dup_local["trust_boundaries"][0]))
    sec_path.write_text(dump_spec_document(dup_local, rendered), encoding="utf-8")
    rep_dup = validator.validate_directory(eidos_dir)
    assert not rep_dup.is_clean
    assert any(
        "Duplicate security scope identifier 'TB-PUBLIC-HTTP'" in e
        for e in rep_dup.schema_errors.get("eidos/security.md", [])
    )
    assert any("Duplicate entity ID 'TB-PUBLIC-HTTP'" in b for b in rep_dup.broken_references)

    # 7. Singleton placement & at-most-one tech/security document enforcement (full + subdirectory scan)
    sec_path.write_text(dump_spec_document(_full_security_fm(), rendered), encoding="utf-8")
    extra_sec = eidos_dir / "architecture" / "security.md"
    extra_sec.write_text(dump_spec_document(_full_security_fm(sec_id="SEC-DUP"), rendered), encoding="utf-8")
    rep_multi = validator.validate_directory(eidos_dir)
    assert not rep_multi.is_clean
    assert any(
        "INV-SECURITY-SPEC-SCHEMA-AND-SINGLETON" in e
        for e in rep_multi.schema_errors.get("eidos/architecture/security.md", [])
    )
    assert any("Multiple tech/security specifications" in b for b in rep_multi.broken_references)

    # Subdirectory validation also flags duplicate against sibling eidos/security.md
    rep_sub = validator.validate_directory(eidos_dir / "architecture")
    assert not rep_sub.is_clean
    assert any("Multiple tech/security specifications" in b for b in rep_sub.broken_references)
    extra_sec.unlink()

    # Misplaced single tech/security document (even when eidos/security.md is absent) fails placement check
    sec_path.unlink()
    misplaced = eidos_dir / "other-security.md"
    misplaced.write_text(dump_spec_document(_full_security_fm(), rendered), encoding="utf-8")
    rep_mis = validator.validate_directory(eidos_dir)
    assert not rep_mis.is_clean
    assert any(
        "singleton root 'eidos/security.md'" in e for e in rep_mis.schema_errors.get("eidos/other-security.md", [])
    )
    misplaced.unlink()

    # 8. create_spec("security", ...) creates singleton eidos/security.md and rejects duplicates
    created_sec = create_spec(eidos_dir, "security", "SEC-ACME", "Acme Security Scope")
    assert created_sec == eidos_dir / "security.md"
    assert validator.validate_directory(eidos_dir).is_clean
    with pytest.raises(FileExistsError, match=r"Singleton tech/security|already exists"):
        create_spec(eidos_dir, "tech/security", "SEC-SECOND", "Duplicate Security")

    # 9. init_repository matrix (--title / without --title / --force preservation & overwrite)
    repo_titled = tmp_path / "titled_repo"
    ok_t, msg_t, created_t = init_repository(repo_titled, title="SYS-BILLING")
    assert ok_t, msg_t
    assert (repo_titled / "eidos" / "security.md") in created_t
    doc_t = parse_spec_file(repo_titled / "eidos" / "security.md")
    assert doc_t.doc_type == "tech/security"
    assert doc_t.doc_id == "SEC-BILLING"
    assert doc_t.title == "SYS-BILLING Security Scope"
    assert doc_t.model.status == "draft"
    assert validator.validate_directory(repo_titled / "eidos").is_clean

    repo_bare = tmp_path / "sys-payments-cli"
    ok_b, msg_b, _ = init_repository(repo_bare)
    assert ok_b, msg_b
    assert (repo_bare / "eidos" / "system.md").stat().st_size == 0
    doc_b = parse_spec_file(repo_bare / "eidos" / "security.md")
    assert doc_b.doc_id == "SEC-PAYMENTS-CLI"
    assert doc_b.title == "sys-payments-cli Security Scope"
    assert validator.validate_directory(repo_bare / "eidos").is_clean

    # Existing repo without --force fails closed
    ok_noforce, msg_noforce, _ = init_repository(repo_bare, force=False)
    assert not ok_noforce and "already exist" in msg_noforce

    # Existing repo with --force without --title preserves authored security.md and system.md
    custom_sec = dump_spec_document(
        {
            "type": "tech/security",
            "id": "SEC-CUSTOM",
            "title": "Custom Preserved Security Scope",
            "status": "draft",
            "operating_envelope": {
                "deployment_model": ["local-cli"],
                "privilege_model": "Single local developer user.",
            },
            "trusted": [],
            "trust_boundaries": [],
            "out_of_scope": [],
        },
        rendered,
    )
    (repo_bare / "eidos" / "security.md").write_text(custom_sec, encoding="utf-8")
    ok_f_notitle, msg_f_notitle, _ = init_repository(repo_bare, force=True)
    assert ok_f_notitle, msg_f_notitle
    assert parse_spec_file(repo_bare / "eidos" / "security.md").doc_id == "SEC-CUSTOM"

    # Existing repo with --force without --title scaffolds missing security.md
    (repo_bare / "eidos" / "security.md").unlink()
    ok_f_fill, msg_f_fill, _ = init_repository(repo_bare, force=True)
    assert ok_f_fill, msg_f_fill
    assert (repo_bare / "eidos" / "security.md").is_file()
    assert parse_spec_file(repo_bare / "eidos" / "security.md").doc_id == "SEC-PAYMENTS-CLI"

    # Existing repo with --force WITH --title overwrites both system.md and security.md
    ok_f_title, msg_f_title, _ = init_repository(repo_bare, title="SEC-FRESH", force=True)
    assert ok_f_title, msg_f_title
    assert parse_spec_file(repo_bare / "eidos" / "system.md").doc_id == "SYS-SEC-FRESH"
    assert parse_spec_file(repo_bare / "eidos" / "security.md").doc_id == "SEC-FRESH"

    # 10. SpecDelta add/modify with nested expect.frontmatter, remove/deprecate UNSUPPORTED_ACTION, and conflict exclusion
    git_repo = tmp_path / "delta_sec_repo"
    init_git_repo(git_repo)
    g_eidos = _write_minimal_catalog(git_repo)
    base_sha = commit_all(git_repo, "baseline without security")

    # 10a. Delta adding eidos/security.md + nested expect.frontmatter
    delta_add = g_eidos / "deltas" / "dlt-2027-010-add-sec.md"
    delta_add.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2027-010-ADD-SEC\n"
        'title: "Add Security Scope"\n'
        "status: proposed\n"
        "vcs:\n"
        "  branch: main\n"
        f"  base_commit: {base_sha}\n"
        "intent:\n"
        "  kind: feature\n"
        '  motivation: "Add security scope."\n'
        "mutations:\n"
        "  - operation: add\n"
        "    target: SEC-ACME\n"
        "    expect:\n"
        "      frontmatter:\n"
        '        type: "tech/security"\n'
        '        id: "SEC-ACME"\n'
        "        operating_envelope.multi_tenant: false\n"
        "        operating_envelope.deployment_model:\n"
        '          - "service"\n'
        "        trusted.id:\n"
        '          - "TRUST-VPC-HOST"\n'
        "        trust_boundaries.id:\n"
        '          - "TB-PUBLIC-HTTP"\n'
        "        out_of_scope.id:\n"
        '          - "OOS-HOST-ROOT"\n'
        "        decisions.id:\n"
        '          - "DEC-SEC-PROPORTIONAL-BOUNDARY"\n'
        "      body:\n"
        "        contains:\n"
        '          - "ENVELOPE-CHALLENGE"\n'
        "---\n"
        "# SpecDelta: Add Security Scope\n",
        encoding="utf-8",
    )
    assert validator.validate_directory(g_eidos).is_clean
    ok_pre, _, rep_pre = verify_delta_mutations(g_eidos, "DLT-2027-010-ADD-SEC")
    assert not ok_pre and rep_pre is not None and rep_pre.mutations[0].status == "MISSING"

    g_sec = g_eidos / "security.md"
    g_sec.write_text(dump_spec_document(_full_security_fm(), rendered), encoding="utf-8")
    assert validator.validate_directory(g_eidos).is_clean
    ok_add, msg_add, rep_add = verify_delta_mutations(g_eidos, "DLT-2027-010-ADD-SEC")
    assert ok_add, f"{msg_add}: {rep_add}"
    assert rep_add is not None and rep_add.mutations[0].status == "FOUND"

    # 10b. Delta modifying eidos/security.md against Git baseline
    delta_add.unlink()
    sec_base_sha = commit_all(git_repo, "add security.md")
    delta_mod = g_eidos / "deltas" / "dlt-2027-011-mod-sec.md"
    delta_mod.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2027-011-MOD-SEC\n"
        'title: "Modify Security Scope"\n'
        "status: proposed\n"
        "vcs:\n"
        "  branch: main\n"
        f"  base_commit: {sec_base_sha}\n"
        "intent:\n"
        "  kind: enabler\n"
        '  motivation: "Bump security scope version."\n'
        "mutations:\n"
        "  - operation: modify\n"
        "    target: eidos/security.md\n"
        "    expect:\n"
        "      frontmatter:\n"
        '        version: "1.1.0"\n'
        "---\n"
        "# SpecDelta: Modify Security Scope\n",
        encoding="utf-8",
    )
    assert _lexical_eidos_rel_path("security.md", g_eidos, delta_file=delta_mod) == "security.md"
    ok_mod_pre, _, _ = verify_delta_mutations(g_eidos, "DLT-2027-011-MOD-SEC")
    assert not ok_mod_pre
    fm_v11 = _full_security_fm()
    fm_v11["version"] = "1.1.0"
    g_sec.write_text(dump_spec_document(fm_v11, rendered), encoding="utf-8")
    ok_mod, msg_mod, _ = verify_delta_mutations(g_eidos, "DLT-2027-011-MOD-SEC")
    assert ok_mod, msg_mod
    delta_mod.unlink()

    # 10c. Delta rejecting remove and deprecate on SEC-*, eidos/security.md, security.md, and ../security.md
    for op in ("remove", "deprecate"):
        for tgt in ("SEC-ACME", "eidos/security.md", "security.md", "../security.md"):
            bad_dlt = g_eidos / "deltas" / f"dlt-2027-099-bad-{op}.md"
            bad_dlt.write_text(
                "---\n"
                "type: delta/mutation\n"
                f"id: DLT-2027-099-BAD-{op.upper()}\n"
                'title: "Forbidden Security Op"\n'
                "status: proposed\n"
                "intent:\n"
                "  kind: enabler\n"
                '  motivation: "Test rejection."\n'
                "mutations:\n"
                f"  - operation: {op}\n"
                f'    target: "{tgt}"\n'
                "---\n"
                "# SpecDelta: Forbidden\n",
                encoding="utf-8",
            )
            doc_errs = validator.validate_document(parse_spec_file(bad_dlt), root_dir=g_eidos)
            assert any("singleton tech/security" in e for e in doc_errs), f"op={op} tgt={tgt}: {doc_errs}"
            ok_bad, _, rep_bad = verify_delta_mutations(g_eidos, bad_dlt.as_posix())
            assert not ok_bad and rep_bad is not None
            assert rep_bad.mutations[0].status == "UNSUPPORTED_ACTION", f"op={op} tgt={tgt}: {rep_bad.mutations[0]}"
            bad_dlt.unlink()

    # Even if eidos/security.md is absent on disk, remove on eidos/security.md and ../security.md still returns UNSUPPORTED_ACTION
    g_sec.unlink()
    for tgt in ("eidos/security.md", "../security.md"):
        bad_rm = g_eidos / "deltas" / "dlt-2027-098-rm-absent.md"
        bad_rm.write_text(
            "---\n"
            "type: delta/mutation\n"
            "id: DLT-2027-098-RM-ABSENT\n"
            'title: "Remove Absent Security"\n'
            "status: proposed\n"
            "intent:\n"
            "  kind: enabler\n"
            '  motivation: "Test absent path guard."\n'
            "mutations:\n"
            "  - operation: remove\n"
            f'    target: "{tgt}"\n'
            "---\n"
            "# SpecDelta: Remove Absent Security\n",
            encoding="utf-8",
        )
        ok_rm, _, rep_rm = verify_delta_mutations(g_eidos, "DLT-2027-098-RM-ABSENT")
        assert not ok_rm and rep_rm is not None and rep_rm.mutations[0].status == "UNSUPPORTED_ACTION"
        bad_rm.unlink()

    # 10d. detect_delta_conflicts excludes tech/security from 1-hop neighbors
    g_sec.write_text(dump_spec_document(_full_security_fm(), rendered), encoding="utf-8")
    (g_eidos / "deltas" / "dlt-2027-020-api.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2027-020-API\n"
        'title: "Update API"\n'
        "status: proposed\n"
        "intent:\n"
        "  kind: enabler\n"
        '  motivation: "Update API."\n'
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CNT-API\n"
        "---\n"
        "# SpecDelta: API\n",
        encoding="utf-8",
    )
    (g_eidos / "deltas" / "dlt-2027-021-worker.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2027-021-WORKER\n"
        'title: "Update Worker"\n'
        "status: proposed\n"
        "intent:\n"
        "  kind: enabler\n"
        '  motivation: "Update Worker."\n'
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CNT-WORKER\n"
        "---\n"
        "# SpecDelta: Worker\n",
        encoding="utf-8",
    )
    conflicts = detect_delta_conflicts(g_eidos, include_blast_radius=True)
    assert conflicts["direct_target_conflicts"] == []
    assert not any("SEC-ACME" in ov.get("shared_entities", []) for ov in conflicts["blast_radius_overlaps"])

    # Non-vacuous proof: even when the graph returns a 1-hop tech/security neighbor for both deltas,
    # detect_delta_conflicts MUST exclude tech/security and emit zero SEC-ACME blast_radius_overlaps.
    from eidos.core.index.graph.graph_index import ArchitecturalIndex

    orig_k_hop = ArchitecturalIndex.get_k_hop_neighborhood
    ArchitecturalIndex.get_k_hop_neighborhood = lambda self, seed_ids, max_depth=1, min_confidence="derived": [  # type: ignore[assignment]
        {"id": "SEC-ACME", "type": "tech/security"}
    ]
    try:
        conflicts_mock = detect_delta_conflicts(g_eidos, include_blast_radius=True)
    finally:
        ArchitecturalIndex.get_k_hop_neighborhood = orig_k_hop  # type: ignore[assignment]
    assert conflicts_mock["direct_target_conflicts"] == []
    assert conflicts_mock["blast_radius_overlaps"] == []


def test_security_pydantic_models_and_root_only_path_inference() -> None:
    """Verify OperatingEnvelopeModel, TrustedAssumptionModel, TrustBoundaryModel, OutOfScopeThreatModel,
    FrontmatterModel coercion, and root-only infer_entity_type_from_path('security.md') behavior."""
    # Valid coercion
    sample_inv = "INV-" + "A"
    fm = FrontmatterModel.model_validate(
        {
            "type": "tech/security",
            "id": "SEC-APP",
            "title": "App Security",
            "status": "active",
            "operating_envelope": {
                "deployment_model": ["local-cli", " "],
                "privilege_model": " Single user ",
                "multi_tenant": False,
                "network_exposure": "loopback-only",
            },
            "trusted": [
                {"id": "TRUST-LOCAL", "subject": "Dev host", "precondition": "Single user", "scope": ["SYS-APP"]},
                "ignored-non-dict",
            ],
            "trust_boundaries": [
                {
                    "id": "TB-INGRESS",
                    "title": "Ingress",
                    "untrusted_inputs": ["PR diff"],
                    "targets": ["CNT-CORE"],
                    "controls": "Strict validation",
                    "policies": ["POL-A"],
                    "invariants": [sample_inv],
                },
                123,
            ],
            "out_of_scope": [
                {"id": "OOS-KERNEL", "threat": "Kernel bug", "reason": "OS boundary", "delegated_to": "Linux"},
                None,
            ],
        }
    )
    assert isinstance(fm.operating_envelope, OperatingEnvelopeModel)
    assert fm.operating_envelope.deployment_model == ["local-cli"]
    assert fm.operating_envelope.privilege_model == "Single user"
    assert fm.operating_envelope.multi_tenant is False
    assert fm.operating_envelope.network_exposure == "loopback-only"
    assert len(fm.trusted) == 1 and fm.trusted[0].id == "TRUST-LOCAL" and fm.trusted[0].scope == ["SYS-APP"]
    assert len(fm.trust_boundaries) == 1 and fm.trust_boundaries[0].invariants == [sample_inv]
    assert len(fm.out_of_scope) == 1 and fm.out_of_scope[0].delegated_to == "Linux"

    # Fault-tolerant non-dict & non-bool coercion
    assert OperatingEnvelopeModel.model_validate("bad").deployment_model == []
    assert OperatingEnvelopeModel.model_validate({"multi_tenant": "yes"}).multi_tenant is None
    assert TrustedAssumptionModel.model_validate("bad").id == ""
    assert TrustBoundaryModel.model_validate("bad").id == ""
    assert OutOfScopeThreatModel.model_validate("bad").id == ""
    fm_bad = FrontmatterModel.model_validate(
        {
            "operating_envelope": "invalid",
            "trusted": "invalid",
            "trust_boundaries": "invalid",
            "out_of_scope": "invalid",
        }
    )
    assert fm_bad.operating_envelope is None
    assert fm_bad.trusted == [] and fm_bad.trust_boundaries == [] and fm_bad.out_of_scope == []

    # Malformed non-list / non-dict / empty-id security sections must not crash validate_document
    from eidos.core.spec.models import SpecDocument

    malformed_doc = SpecDocument(
        file_path=Path("eidos/security.md"),
        frontmatter={
            "type": "tech/security",
            "id": "SEC-BAD",
            "title": "Bad",
            "status": "draft",
            "operating_envelope": {"deployment_model": ["service"], "privilege_model": "single"},
            "trusted": "not-a-list",
            "trust_boundaries": ["not-a-dict", {"id": ""}],
            "out_of_scope": [],
        },
        body="# Security\n",
        doc_type="tech/security",
        doc_id="SEC-BAD",
    )
    assert SpecValidator().validate_document(malformed_doc)

    # Root-only security.md path inference (never misclassifying nested security.md)
    assert infer_entity_type_from_path("eidos/security.md") == ("SEC-", "tech/security", "SEC-SECURITY")
    assert infer_entity_type_from_path("security.md") == ("SEC-", "tech/security", "SEC-SECURITY")
    assert infer_entity_type_from_path("packages/api/eidos/security.md") == ("SEC-", "tech/security", "SEC-SECURITY")
    assert infer_entity_type_from_path("eidos/design/security.md") is None
    assert infer_entity_type_from_path("eidos/nested/security.md") is None
    assert infer_entity_type_from_path("eidos/policies/security.md") == ("POL-", "product/policy", "POL-SECURITY")
    assert infer_entity_type_from_path("eidos/architecture/components/security.md") == (
        "CMP-",
        "tech/component",
        "CMP-SECURITY",
    )


def test_security_schema_info_assets_and_init_rollback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify asset locator template paths, 18-schema introspection synthesis, single QuickJS pass, and rollback."""
    assert get_spec_template_path("tech/security").name == "security.template.md"
    assert get_spec_template_path("security") == get_spec_template_path("tech/security")

    all_schemas = get_spec_schema_info()
    assert isinstance(all_schemas, list) and len(all_schemas) == 18
    sec_info = get_spec_schema_info("security")
    assert isinstance(sec_info, dict)
    assert sec_info["type"] == "tech/security"
    assert sec_info["short_type"] == "security"
    assert sec_info["id_prefix"] == "SEC-"
    for token in ("SEC-EXAMPLE", "TRUST-EXAMPLE", "TB-EXAMPLE", "OOS-EXAMPLE", "CNT-EXAMPLE"):
        assert token in sec_info["example_frontmatter"]

    # Verify init_repository pre-validates security.md with check_mermaid=False (single QuickJS pass)
    validate_doc_calls: list[tuple[str, bool]] = []
    orig_validate_doc = SpecValidator.validate_document

    def _spy_validate_document(self, doc, root_dir=None, *, check_mermaid=True, check_markdown_dialect=True):
        validate_doc_calls.append((doc.doc_type, check_mermaid))
        return orig_validate_doc(
            self, doc, root_dir=root_dir, check_mermaid=check_mermaid, check_markdown_dialect=check_markdown_dialect
        )

    monkeypatch.setattr(SpecValidator, "validate_document", _spy_validate_document)
    spy_repo = tmp_path / "spy_repo"
    ok, msg, _ = init_repository(spy_repo, title="Spy App")
    assert ok, msg
    sec_calls = [cm for dt, cm in validate_doc_calls if dt == "tech/security"]
    assert sec_calls and all(cm is False for cm in sec_calls)

    # Verify rollback cleans up newly created security.md if post-write validate_directory fails
    bad_repo = tmp_path / "rollback_repo"
    (bad_repo / "eidos" / "policies").mkdir(parents=True)
    (bad_repo / "eidos" / "policies" / "broken.md").write_text(
        "---\ntype: product/policy\n---\n# Bad\n", encoding="utf-8"
    )
    ok_rb, msg_rb, files_rb = init_repository(bad_repo, force=True)
    assert not ok_rb
    assert "failed validation" in msg_rb
    assert files_rb == []
    assert not (bad_repo / "eidos" / "security.md").exists()

    # Verify pre-validation failure on security.md leaves zero partial writes on fresh repo
    monkeypatch.setattr(
        SpecValidator,
        "validate_document",
        lambda self, doc, root_dir=None, **kw: ["forced security failure"] if doc.doc_type == "tech/security" else [],
    )
    fail_repo = tmp_path / "preval_fail_repo"
    ok_pf, msg_pf, files_pf = init_repository(fail_repo, title="Fail App")
    assert not ok_pf and "forced security failure" in msg_pf and files_pf == []
    assert not (fail_repo / "eidos").exists()


def test_custom_spec_root_delta_security_remove_deprecate_rejection(tmp_path: Path) -> None:
    """Verify validate_architectural_invariants rejects remove/deprecate on ../security.md and <custom>/security.md under custom spec roots consistently with verify_delta_mutations."""
    validator = SpecValidator()
    rendered = render_spec_template("tech/security", heading="Custom Root Security")

    for rel_spec_root, prefix_targets in (
        ("specs", ("../security.md", "specs/security.md", "specs/deltas/../security.md", "security.md")),
        ("packages/api/specs", ("../security.md", "specs/security.md", "security.md")),
    ):
        repo = tmp_path / rel_spec_root.replace("/", "_")
        init_git_repo(repo)
        specs_dir = repo / rel_spec_root
        (specs_dir / "deltas").mkdir(parents=True, exist_ok=True)
        (specs_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
        (specs_dir / "policies").mkdir(parents=True, exist_ok=True)
        (repo / "src").mkdir(parents=True, exist_ok=True)
        (repo / "src" / "app.py").write_text("def handle():\n    return True\n", encoding="utf-8")
        (repo / "tests").mkdir(parents=True, exist_ok=True)
        (repo / "tests" / "test_app.py").write_text("def test_smoke():\n    assert True\n", encoding="utf-8")
        (specs_dir / "system.md").write_text(
            "---\ntype: product/system\nid: SYS-CUSTOM\ntitle: Custom\nstatus: active\narchetypes:\n  - service\n---\n# System\n",
            encoding="utf-8",
        )
        sec_file = specs_dir / "security.md"
        sec_fm = {
            "type": "tech/security",
            "id": "SEC-CUSTOM",
            "title": "Custom Security",
            "status": "active",
            "operating_envelope": {"deployment_model": ["service"], "privilege_model": "Single unprivileged user."},
            "trusted": [],
            "trust_boundaries": [],
            "out_of_scope": [],
        }
        sec_file.write_text(dump_spec_document(sec_fm, rendered), encoding="utf-8")

        for op in ("remove", "deprecate"):
            for tgt in prefix_targets:
                bad_dlt = specs_dir / "deltas" / f"dlt-2027-060-bad-{op}.md"
                bad_dlt.write_text(
                    "---\n"
                    "type: delta/mutation\n"
                    f"id: DLT-2027-060-BAD-{op.upper()}\n"
                    'title: "Forbidden Custom Root Security Op"\n'
                    "status: proposed\n"
                    "intent:\n"
                    "  kind: enabler\n"
                    '  motivation: "Verify custom spec root security removal guard."\n'
                    "mutations:\n"
                    f"  - operation: {op}\n"
                    f'    target: "{tgt}"\n'
                    "---\n"
                    "# SpecDelta: Forbidden\n",
                    encoding="utf-8",
                )
                doc_errs = validator.validate_document(parse_spec_file(bad_dlt), root_dir=specs_dir)
                assert any("singleton tech/security" in e for e in doc_errs), (
                    f"root={rel_spec_root} op={op} tgt={tgt}: {doc_errs}"
                )
                dir_rep = validator.validate_directory(specs_dir)
                assert not dir_rep.is_clean
                assert any("singleton tech/security" in e for errs in dir_rep.schema_errors.values() for e in errs)
                ok_ver, _, rep_ver = verify_delta_mutations(specs_dir, bad_dlt.as_posix())
                assert not ok_ver and rep_ver is not None
                assert rep_ver.mutations[0].status == "UNSUPPORTED_ACTION", (
                    f"root={rel_spec_root} op={op} tgt={tgt}: {rep_ver.mutations[0]}"
                )
                bad_dlt.unlink()

        # Absent security.md on disk still fails closed in validate_document + verify_delta_mutations
        sec_file.unlink()
        absent_dlt = specs_dir / "deltas" / "dlt-2027-062-rm-absent.md"
        absent_dlt.write_text(
            "---\n"
            "type: delta/mutation\n"
            "id: DLT-2027-062-RM-ABSENT\n"
            'title: "Remove Absent Custom Root Security"\n'
            "status: proposed\n"
            "intent:\n"
            "  kind: enabler\n"
            '  motivation: "Verify absent custom root security guard."\n'
            "mutations:\n"
            "  - operation: remove\n"
            '    target: "../security.md"\n'
            "---\n"
            "# SpecDelta: Remove Absent\n",
            encoding="utf-8",
        )
        assert any(
            "singleton tech/security" in e
            for e in validator.validate_document(parse_spec_file(absent_dlt), root_dir=specs_dir)
        )
        ok_abs, _, rep_abs = verify_delta_mutations(specs_dir, absent_dlt.as_posix())
        assert not ok_abs and rep_abs is not None and rep_abs.mutations[0].status == "UNSUPPORTED_ACTION"
        absent_dlt.unlink()

        # Non-root nested security.md and out-of-spec targets MUST NOT be falsely rejected as singleton tech/security.
        for non_root_tgt in (f"{rel_spec_root}/design/security.md", "../../outside/security.md"):
            non_root_dlt = specs_dir / "deltas" / "dlt-2027-061-nonroot.md"
            non_root_dlt.write_text(
                "---\n"
                "type: delta/mutation\n"
                "id: DLT-2027-061-NONROOT\n"
                'title: "Non-root path"\n'
                "status: proposed\n"
                "intent:\n"
                "  kind: enabler\n"
                '  motivation: "Verify non-root paths do not falsely trigger singleton guard."\n'
                "mutations:\n"
                "  - operation: remove\n"
                f'    target: "{non_root_tgt}"\n'
                "---\n"
                "# SpecDelta: Non-root\n",
                encoding="utf-8",
            )
            non_root_errs = validator.validate_document(parse_spec_file(non_root_dlt), root_dir=specs_dir)
            assert not any("singleton tech/security" in e for e in non_root_errs), (
                f"False positive for {non_root_tgt}: {non_root_errs}"
            )
            non_root_dlt.unlink()
