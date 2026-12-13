"""Regression tests for DLT-2026-235 (INV-CATALOG-SCAFFOLDER-AND-MERMAID-VALIDATOR-PARITY).

Covers Findings A1-A11 from the v0.45.0 Wave 2 deep audit:
- A1: find_spec_by_id_or_path prioritizes exact doc_id over filename stem and ignores .adoc directories.
- A2: find_references_to_spec handles non-UTF-8 files, checks spec-relative deltas/, and skips archive/.
- A3: _format_yaml_scalar_value / _set_frontmatter_scalar prevent '#' comment truncation and verify value fidelity.
- A4: discover_repository_blueprint prunes nested monorepo subprojects owning their own eidos/.
- A5: check_dict_references and check_eidos_ref share unified SpecDelta .adoc exemption and deduplication.
- A6: validate_architectural_invariants enforces INV-DESIGN-SCREEN-CLIENT-OWNERSHIP without prefix slicing bypass
      and avoids false positives on INV-COMPONENT-CENTRALIZATION-MANDATE when a subdirectory is named 'src'.
- A7: extract_mermaid_blocks aligns with spec/parser.py (inline tilde spans, [[anchor]], [mermaid#id], [,mermaid],
      unclosed //// comments, and rejecting unattached [mermaid] before [source,python]).
- A8: _validate_mermaid_structural aligns with bundled Mermaid 12.1.0 & shared mermaid_syntax.py (BOM, multiline
      quoted labels, trailing \\" labels, ';'-separated subgraph/end, unclosed %%{ directives, zenuml rejection).
- A9: validate_document resolves spec_root for Mermaid bytecode .cache and _QuickJSMermaidWorker uses safe_fs.
- A10: validate_mermaid_blocks reports from_cache=False for duplicate uncached blocks within the same batch.
- A11: _scan_live_specs_by_id skips escaped symlinks, create_spec honors ambient stops and cmp- numeric slugs.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from eidos.core.lifecycle.catalog import (
    _format_yaml_scalar_value,
    _set_frontmatter_scalar,
    find_references_to_spec,
    find_spec_by_id_or_path,
)
from eidos.core.lifecycle.scaffolder import (
    _scan_live_specs_by_id,
    create_spec,
    delete_spec,
    discover_repository_blueprint,
)
from eidos.core.spec.mermaid_syntax import (
    split_mermaid_statements,
    strip_mermaid_inline_comment,
    strip_mermaid_leading_bom_and_frontmatter,
)
from eidos.core.spec.mermaid_validator import (
    _validate_mermaid_structural,
    extract_mermaid_blocks,
    validate_mermaid_blocks,
)
from eidos.core.spec.parser import extract_frontmatter, parse_spec_file
from eidos.core.spec.validator import SpecValidator


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_catalog_exact_doc_id_beats_stem_and_reference_scan_hardening(tmp_path: Path) -> None:
    """A1 & A2: exact doc_id beats earlier filename stem; reference scan handles bad UTF-8, ancestor 'deltas', and archive/."""
    # Place repo inside an ancestor literally named 'deltas' to verify spec-relative delta detection
    repo = tmp_path / "deltas" / "app"
    eidos_dir = repo / "eidos"
    comp = _write(
        eidos_dir / "architecture" / "components" / "cap-billing.adoc",
        "---\ntype: tech/component\nid: CMP-CAP-BILLING\ntitle: Billing Comp\ncontainer: CNT-CORE\nstatus: active\nsource_path: src/b.py\n---\n= Comp\n",
    )
    cap = _write(
        eidos_dir / "domains" / "billing" / "capabilities" / "billing.adoc",
        "---\ntype: product/capability\nid: CAP-BILLING\ntitle: Billing\ndomain: DOM-BILLING\nstatus: active\n---\n= Billing\n",
    )
    # Directory literally ending in .adoc must be ignored
    (eidos_dir / "architecture" / "components" / "CAP-DIR.adoc").mkdir(parents=True)

    assert find_spec_by_id_or_path(eidos_dir, "CAP-BILLING") == cap.resolve()
    assert find_spec_by_id_or_path(eidos_dir, "CMP-CAP-BILLING") == comp.resolve()
    assert find_spec_by_id_or_path(eidos_dir, "CAP-DIR") is None

    # Non-UTF-8 file under eidos_dir must not crash find_references_to_spec / delete_spec
    bad_utf8 = eidos_dir / "domains" / "billing" / "corrupt.adoc"
    bad_utf8.write_bytes(b"\xff\xfe\x00\x01")
    # Archived exploration referencing CAP-BILLING must not block deletion
    _write(
        eidos_dir / "explorations" / "archive" / "exp-2026-001.adoc",
        "---\ntype: product/exploration\nid: EXP-2026-001\ntitle: Old\nstatus: discarded\n---\nMentions CAP-BILLING.\n",
    )
    # Active spec in repo under ancestor 'deltas/' referencing CAP-BILLING MUST still be detected
    active_ref = _write(
        eidos_dir / "domains" / "billing" / "domain.adoc",
        "---\ntype: product/domain\nid: DOM-BILLING\ntitle: Billing\nstatus: applied\n---\nReferences CAP-BILLING.\n",
    )

    refs = find_references_to_spec(eidos_dir, "CAP-BILLING", cap)
    assert refs == [active_ref.resolve()]

    # Once active_ref is removed, deleting CAP-BILLING deletes cap (not comp!) without crashing on corrupt.adoc
    active_ref.unlink()
    ok, _msg, blocking = delete_spec(eidos_dir, "CAP-BILLING")
    assert ok is True
    assert blocking == []
    assert not cap.exists()
    assert comp.exists()


def test_catalog_yaml_scalar_value_fidelity_and_tagged_block_scalars() -> None:
    """A3: _format_yaml_scalar_value and _set_frontmatter_scalar prevent '#' truncation and handle tagged block scalars."""
    # Single quoted token with '#' inside remains cleanly quoted
    assert _format_yaml_scalar_value('"Updated #channel"') == '"Updated #channel"'
    # Multi-token quoted strings with '#' comment tail must be escaped so YAML cannot truncate them
    for tricky in ('"foo" # comment"', "'foo' # comment'"):
        out = _set_frontmatter_scalar("---\ntitle: old\nstatus: draft\n---\n= Body\n", "title", tricky)
        fm, _, err = extract_frontmatter(out)
        assert err is None
        assert fm is not None and fm["title"] == tricky

    # Tagged/anchored block scalar containing an unclosed quote must not desync line state
    tagged_raw = (
        "---\n"
        "id: CMP-DEMO\n"
        "notes: !!str |\n"
        '  unclosed "quote inside tagged block scalar\n'
        "status: draft  # keep inline comment\n"
        "---\n"
        "= Demo\n"
    )
    updated = _set_frontmatter_scalar(tagged_raw, "status", "active")
    fm2, _, err2 = extract_frontmatter(updated)
    assert err2 is None
    assert fm2 is not None and fm2["status"] == "active"
    assert "# keep inline comment" in updated


def test_scaffolder_monorepo_pruning_and_create_spec_hardening(tmp_path: Path) -> None:
    """A4 & A11: discover_repository_blueprint prunes nested eidos subprojects; create_spec uses cmp- numeric slugs."""
    repo = tmp_path / "monorepo"
    root_eidos = repo / "eidos"
    _write(root_eidos / "system.adoc", "---\ntype: product/system\nid: SYS-ROOT\ntitle: Root\n---\n= Root\n")
    _write(repo / "pyproject.toml", '[project]\nname = "root-app"\n')
    _write(repo / "src" / "root_app" / "main.py", "def main(): pass\n")

    # Nested monorepo subproject with its own eidos/
    sub = repo / "services" / "billing"
    _write(
        sub / "eidos" / "system.adoc", "---\ntype: product/system\nid: SYS-BILLING\ntitle: Billing\n---\n= Billing\n"
    )
    _write(sub / "pyproject.toml", '[project]\nname = "billing-svc"\n')
    _write(sub / "src" / "billing" / "routes.py", "def charge(): pass\n")

    blueprint = discover_repository_blueprint(repo, root_eidos)
    container_paths = [c["source_path"] for c in blueprint["containers"]]
    assert not any("services/billing" in p for p in container_paths)
    assert not any("services/billing" in p for p in blueprint["unmapped_code_roots"])

    # Numeric component ID preserves cmp- prefix (cmp-001.adoc) consistent with capability/policy/contract/container
    cmp_path = create_spec(root_eidos, "component", "001", "First Component")
    assert cmp_path.name == "cmp-001.adoc"
    assert cmp_path.is_file()

    # _scan_live_specs_by_id skips files inside a symlinked subdir pointing outside eidos_dir
    outside_dir = tmp_path / "outside_specs"
    _write(
        outside_dir / "escaped.adoc",
        "---\ntype: tech/component\nid: CMP-ESCAPED\ntitle: Escaped\ncontainer: CNT-ROOT\nstatus: active\nsource_path: src\n---\n= Escaped\n",
    )
    (root_eidos / "linked_outside").symlink_to(outside_dir, target_is_directory=True)
    specs = _scan_live_specs_by_id(root_eidos)
    assert "CMP-001" in specs
    assert "CMP-ESCAPED" not in specs


def test_spec_references_delta_exemptions_and_placement_invariants(tmp_path: Path) -> None:
    """A5 & A6: unified SpecDelta .adoc exemptions, escaped_repo containment, deduplication, and strict placement invariants."""
    repo = tmp_path / "repo"
    eidos_dir = repo / "eidos"
    _write(eidos_dir / "system.adoc", "---\ntype: product/system\nid: SYS-DEMO\ntitle: Demo\n---\n= Demo\n")
    _write(
        eidos_dir / "architecture" / "containers" / "core.adoc",
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\ncontainer_type: service\nruntime: Python\nsource_path: src\n---\n= Core\n",
    )
    (repo / "src").mkdir(parents=True, exist_ok=True)
    # Applied delta referencing an archived/removed graduated_from exploration must pass BOTH check_eidos_ref and check_dict_references
    applied_dlt = _write(
        eidos_dir / "deltas" / "dlt-2026-001.adoc",
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-001\n"
        "title: Applied Delta\n"
        "status: applied\n"
        "graduated_from: explorations/exp-2026-001.adoc\n"
        "intent:\n"
        "  kind: enabler\n"
        "  motivation: Test exemption parity.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CNT-CORE\n"
        "    details: Update core.\n"
        "---\n= Delta\n",
    )
    # Applied delta with an escaping ../.. outside-repo path MUST still be flagged for repo escape
    _write(
        eidos_dir / "deltas" / "dlt-2026-002.adoc",
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-002\n"
        "title: Escaping Delta\n"
        "status: applied\n"
        "graduated_from: ../../../../outside.adoc\n"
        "intent:\n"
        "  kind: enabler\n"
        "  motivation: Test containment.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CNT-CORE\n"
        "    details: Update core.\n"
        "---\n= Delta\n",
    )
    # Proposed delta with missing graduated_from emits exactly ONE deduplicated broken_reference (not two)
    _write(
        eidos_dir / "deltas" / "dlt-2026-003.adoc",
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-003\n"
        "title: Missing Exploration Delta\n"
        "status: proposed\n"
        "graduated_from: explorations/missing.adoc\n"
        "intent:\n"
        "  kind: enabler\n"
        "  motivation: Test deduplication.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CNT-CORE\n"
        "    details: Update core.\n"
        "---\n= Delta\n",
    )
    # Valid component placed under eidos/architecture/components/src/ must NOT trigger INV-COMPONENT-CENTRALIZATION-MANDATE
    _write(
        eidos_dir / "architecture" / "components" / "src" / "worker.adoc",
        "---\ntype: tech/component\nid: CMP-WORKER\ntitle: Worker\ncontainer: CNT-CORE\nstatus: active\nsource_path: src\n---\n= Worker\n",
    )
    # Misplaced screen under eidos/domains/design/clients/web/screens/home.adoc MUST trigger INV-DESIGN-SCREEN-CLIENT-OWNERSHIP
    bad_screen = _write(
        eidos_dir / "domains" / "design" / "clients" / "web" / "screens" / "home.adoc",
        "---\ntype: design/screen\nid: SCR-HOME\ntitle: Home\nclient: CLT-WEB\nstatus: active\n---\n= Home\n",
    )
    _write(
        eidos_dir / "design" / "clients" / "web" / "client.adoc",
        "---\ntype: design/client\nid: CLT-WEB\ntitle: Web\nplatform: web\nstatus: active\n---\n= Web\n",
    )

    report = SpecValidator().validate_directory(eidos_dir)
    assert applied_dlt.name not in " ".join(report.schema_errors.keys())
    assert not any("exp-2026-001.adoc" in ref for ref in report.broken_references)
    assert any("outside.adoc" in ref and "outside repository root" in ref for ref in report.broken_references)
    missing_refs = [ref for ref in report.broken_references if "explorations/missing.adoc" in ref]
    assert len(missing_refs) == 1
    all_schema_errs = [msg for errs in report.schema_errors.values() for msg in errs]
    assert not any("INV-COMPONENT-CENTRALIZATION-MANDATE" in e for e in all_schema_errs)
    assert any("INV-DESIGN-SCREEN-CLIENT-OWNERSHIP" in e for e in all_schema_errs)

    # Standalone validate_document also rejects misplaced screen
    bad_doc = parse_spec_file(bad_screen)
    errs = SpecValidator().validate_document(bad_doc, root_dir=eidos_dir)
    assert any("INV-DESIGN-SCREEN-CLIENT-OWNERSHIP" in e for e in errs)


def test_mermaid_extractor_structural_fallback_cache_dir_and_batch_dedup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A7, A8, A9 & A10: extract_mermaid_blocks parity, _validate_mermaid_structural parity, spec_root cache, batch from_cache."""
    # A7: inline tilde span followed later by a real ~~~ block, [[anchor]], [mermaid#id], [,mermaid], unclosed ////, and [source,python]
    adoc = "\n".join(
        [
            "~~~deprecated~~~",
            "",
            "[mermaid]",
            "[[arch-diagram]]",
            "----",
            "flowchart TD",
            "  A --> B",
            "----",
            "",
            "~~~",
            "[mermaid]",
            "----",
            "flowchart TD",
            "  IGNORED --> FENCE",
            "----",
            "~~~",
            "",
            "[mermaid#custom-id.center]",
            "----",
            "flowchart LR",
            "  C --> D",
            "----",
            "",
            "[,mermaid]",
            "----",
            "sequenceDiagram",
            "  Alice->>Bob: Hi",
            "----",
            "",
            "[mermaid]",
            "[source,python]",
            "----",
            "def not_mermaid():",
            "    return 1",
            "----",
            "",
            "////",
            "[mermaid]",
            "----",
            "flowchart TD",
            "  E --> F",
            "----",
        ]
    )
    blocks = extract_mermaid_blocks(adoc)
    assert len(blocks) == 4
    assert blocks[0].code.startswith("flowchart TD")
    assert blocks[1].code.startswith("flowchart LR")
    assert blocks[2].code.startswith("sequenceDiagram")
    assert blocks[3].code.startswith("flowchart TD")
    assert all("def not_mermaid" not in b.code and "IGNORED" not in b.code for b in blocks)

    # A8: shared mermaid_syntax helpers & _validate_mermaid_structural parity with Mermaid 12.1.0
    assert strip_mermaid_leading_bom_and_frontmatter("\ufeff---\ntitle: X\n---\nflowchart TD\n  A --> B").startswith(
        "flowchart TD"
    )
    assert strip_mermaid_inline_comment('A["100%% ok"] %% comment').strip() == 'A["100%% ok"]'
    assert len(split_mermaid_statements("subgraph G; A --> B; end")) == 3
    assert split_mermaid_statements("A -->|a &amp; click| B") == ["A -->|a &amp; click| B"]
    assert split_mermaid_statements("A[a &amp; click] --> B") == ["A[a &amp; click] --> B"]
    assert len(split_mermaid_statements('A["quoted;semi"] --> B; C --> D')) == 2

    for valid_diagram in (
        "\ufeffflowchart TD\n  A --> B",
        'flowchart TD\n  A["Line 1\n  Line 2"] --> B',
        'flowchart TD\n  A["Line 1\n  end\n  subgraph inside\n  Line 4"] --> B %% trailing " quote',
        'flowchart TD\n  A["C:\\dir\\"] --> B',
        "flowchart TD\n  subgraph G; A --> B; end",
        "flowchart TD\n  subgraph G\n    A --> B\n  end;",
        'flowchart TD\n  A["ok"] %% trailing " quote in comment',
    ):
        ok, err = _validate_mermaid_structural(valid_diagram)
        assert ok, f"Expected valid: {valid_diagram!r} (got {err!r})"

    for invalid_diagram in (
        "%%{init: {broken\nflowchart TD\n  A --> B",
        "zenuml\n  A->B: hi",
        'flowchart TD\n  A["unclosed label --> B',
    ):
        ok, _err = _validate_mermaid_structural(invalid_diagram)
        assert not ok, f"Expected invalid: {invalid_diagram!r}"

    # A9: validate_document passes spec_root/.cache (not subdir/.cache) to validate_mermaid_blocks
    eidos_dir = tmp_path / "proj" / "eidos"
    _write(eidos_dir / "system.adoc", "---\ntype: product/system\nid: SYS-P\ntitle: P\n---\n= P\n")
    doc_path = _write(
        eidos_dir / "domains" / "billing" / "capabilities" / "cap.adoc",
        "---\ntype: product/capability\nid: CAP-P\ntitle: Cap\ndomain: DOM-B\nstatus: active\n"
        "technical:\n  containers:\n    - CNT-P\n---\n"
        "= Cap\n\n[mermaid]\n----\nflowchart TD\n  A --> B\n----\n",
    )
    doc = parse_spec_file(doc_path)
    seen_cache_dirs: list[Path | None] = []
    real_validate_blocks = validate_mermaid_blocks

    def _spy_validate_blocks(blks, **kwargs):
        seen_cache_dirs.append(kwargs.get("cache_dir"))
        return real_validate_blocks(blks, **kwargs)

    import eidos.core.spec.mermaid_validator as mv_mod

    monkeypatch.setattr(mv_mod, "validate_mermaid_blocks", _spy_validate_blocks)
    assert SpecValidator().validate_document(doc, root_dir=eidos_dir / "domains") == []
    assert seen_cache_dirs == [eidos_dir.resolve() / ".cache"]
    assert not (eidos_dir / "domains" / ".cache").exists()

    # A10: duplicate uncached blocks in one batch both report from_cache=False
    dup_blocks = extract_mermaid_blocks(
        "[mermaid]\n----\nflowchart TD\n  A --> B\n----\n\n[mermaid]\n----\nflowchart TD\n  A --> B\n----\n"
    )
    assert len(dup_blocks) == 2
    results, new_rows = real_validate_blocks(dup_blocks, preloaded_cache={})
    assert len(results) == 2
    assert results[0].from_cache is False
    assert results[1].from_cache is False
    assert len(new_rows) == 1


@pytest.mark.invariant("INV-CATALOG-SCAFFOLDER-AND-MERMAID-VALIDATOR-PARITY")
def test_inv_catalog_scaffolder_and_mermaid_validator_parity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """INV-CATALOG-SCAFFOLDER-AND-MERMAID-VALIDATOR-PARITY: verify catalog, scaffolder, reference, and Mermaid parity."""
    test_catalog_exact_doc_id_beats_stem_and_reference_scan_hardening(tmp_path / "catalog")
    test_catalog_yaml_scalar_value_fidelity_and_tagged_block_scalars()
    test_scaffolder_monorepo_pruning_and_create_spec_hardening(tmp_path / "scaffolder")
    test_spec_references_delta_exemptions_and_placement_invariants(tmp_path / "refs")
    test_mermaid_extractor_structural_fallback_cache_dir_and_batch_dedup(tmp_path / "mermaid", monkeypatch)
