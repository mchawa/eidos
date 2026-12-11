"""Regression tests for Track 4 (v44) Spec Validation, Public Surface & Contract Parity bugs (Bug 1 validator slice + Bugs 22-30)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

import eidos.core.index.graph.storage as storage_mod
from eidos.core.spec.contracts.cli import (
    _extract_python_cli_model,
    verify_cli_contract_commands,
    verify_cli_contract_commands_multi,
)
from eidos.core.spec.contracts.parity import ContractParityValidator
from eidos.core.spec.contracts.schema import (
    _match_triple_or_raw_quote_end,
    iter_asciidoc_section_rows,
    strip_c_comments,
    verify_avro_contract,
    verify_sql_ddl_contract,
)
from eidos.core.spec.contracts.source_parity import (
    _extract_brace_body,
    _extract_signalr_hub_methods_ast,
    _extract_trpc_procedures_with_paths,
    _strip_brace_blocks,
    verify_code_interface_contract,
    verify_trpc_contract,
    verify_websocket_contract,
)
from eidos.core.spec.models import SpecDocument, ValidationReport
from eidos.core.spec.surface_validator import (
    PUBLIC_SURFACE_EXTRACTOR_VERSION,
    PublicSurfaceValidator,
)
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.config import EidosConfig


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _make_contract_doc(
    tmp_path: Path,
    doc_id: str,
    protocol: str,
    spec_file: str,
    body: str,
) -> SpecDocument:
    return SpecDocument(
        file_path=tmp_path / f"{doc_id.lower()}.adoc",
        doc_id=doc_id,
        doc_type="tech/contract",
        frontmatter={
            "type": "tech/contract",
            "id": doc_id,
            "title": doc_id,
            "status": "active",
            "protocol": protocol,
            "specification_file": spec_file,
        },
        body=body,
    )


# ---------------------------------------------------------------------------
# Bug 1 (validator.py slice): symlinked eidos/ & ancestor symlink containment
# ---------------------------------------------------------------------------


def test_bug_01_validator_rejects_symlinked_eidos_and_ancestor_dirs_with_config(tmp_path: Path) -> None:
    """Bug 1: SpecValidator.validate_directory preserves unresolved paths so symlinked eidos/ fails closed on eidos.yaml."""
    # 1. External symlink: repo/eidos -> outside/eidos (with valid eidos.yaml)
    outside_eidos = tmp_path / "outside" / "eidos"
    _write(
        outside_eidos / "system.adoc",
        "---\ntype: product/system\nid: SYS-EXT\ntitle: External\nstatus: active\narchetypes: [service]\n---\n= External\n",
    )
    _write(outside_eidos / "eidos.yaml", "version: 1\n")

    repo_ext = tmp_path / "repo_ext"
    repo_ext.mkdir()
    (repo_ext / ".git").mkdir()
    (repo_ext / "eidos").symlink_to(outside_eidos, target_is_directory=True)

    validator = SpecValidator()
    rep_ext = validator.validate_directory(repo_ext / "eidos")
    assert not rep_ext.is_clean
    assert "eidos/eidos.yaml" in rep_ext.schema_errors
    assert any("symbolic link" in msg.lower() for msg in rep_ext.schema_errors["eidos/eidos.yaml"])

    # Also fails closed when explicit repo_config is passed
    rep_ext_explicit = validator.validate_directory(repo_ext / "eidos", repo_config=EidosConfig())
    assert not rep_ext_explicit.is_clean
    assert "eidos/eidos.yaml" in rep_ext_explicit.schema_errors
    assert any("symbolic link" in msg.lower() for msg in rep_ext_explicit.schema_errors["eidos/eidos.yaml"])

    # Also fails closed when caller passes repo root directly
    rep_ext_root = validator.validate_directory(repo_ext)
    assert not rep_ext_root.is_clean
    assert "eidos/eidos.yaml" in rep_ext_root.schema_errors

    # 2. In-repo symlink: repo/eidos -> repo/real_eidos (with valid eidos.yaml)
    repo_in = tmp_path / "repo_in"
    (repo_in / ".git").mkdir(parents=True)
    real_eidos = repo_in / "real_eidos"
    _write(
        real_eidos / "system.adoc",
        "---\ntype: product/system\nid: SYS-IN\ntitle: Internal\nstatus: active\narchetypes: [service]\n---\n= Internal\n",
    )
    _write(real_eidos / "eidos.yaml", "version: 1\n")
    (repo_in / "eidos").symlink_to(real_eidos, target_is_directory=True)

    rep_in = validator.validate_directory(repo_in / "eidos")
    assert not rep_in.is_clean
    assert "eidos/eidos.yaml" in rep_in.schema_errors
    assert any("symbolic link" in msg.lower() for msg in rep_in.schema_errors["eidos/eidos.yaml"])

    # 3. Symlinked ancestor inside repo: repo/link_sub -> repo/real_sub
    repo_anc = tmp_path / "repo_anc"
    (repo_anc / ".git").mkdir(parents=True)
    real_sub_eidos = repo_anc / "real_sub" / "eidos"
    _write(
        real_sub_eidos / "system.adoc",
        "---\ntype: product/system\nid: SYS-ANC\ntitle: Ancestor\nstatus: active\narchetypes: [service]\n---\n= Ancestor\n",
    )
    _write(real_sub_eidos / "eidos.yaml", "version: 1\n")
    (repo_anc / "link_sub").symlink_to(repo_anc / "real_sub", target_is_directory=True)

    rep_anc = validator.validate_directory(repo_anc / "link_sub" / "eidos")
    assert not rep_anc.is_clean
    assert any("symbolic link" in msg.lower() for msgs in rep_anc.schema_errors.values() for msg in msgs)

    # 4. Normal non-symlink repo (including under an ambient symlinked parent above .git) passes cleanly
    real_ambient = tmp_path / "real_ambient"
    norm_repo_real = real_ambient / "repo_norm"
    (norm_repo_real / ".git").mkdir(parents=True)
    _write(
        norm_repo_real / "eidos" / "system.adoc",
        "---\ntype: product/system\nid: SYS-NORM\ntitle: Normal\nstatus: active\narchetypes: [service]\n---\n= Normal\n",
    )
    _write(norm_repo_real / "eidos" / "eidos.yaml", "version: 1\n")
    sym_ambient = tmp_path / "sym_ambient"
    sym_ambient.symlink_to(real_ambient, target_is_directory=True)

    rep_norm = validator.validate_directory(sym_ambient / "repo_norm" / "eidos")
    assert rep_norm.schema_errors == {}
    assert rep_norm.is_clean

    # 5. Normal non-symlink repo without .git directly under tmp_path passes cleanly
    plain_repo = tmp_path / "plain_repo"
    _write(
        plain_repo / "eidos" / "system.adoc",
        "---\ntype: product/system\nid: SYS-PLAIN\ntitle: Plain\nstatus: active\narchetypes: [service]\n---\n= Plain\n",
    )
    _write(plain_repo / "eidos" / "eidos.yaml", "version: 1\n")
    rep_plain = validator.validate_directory(plain_repo / "eidos")
    assert rep_plain.schema_errors == {}
    assert rep_plain.is_clean


# ---------------------------------------------------------------------------
# Bug 22: Path traversal & out-of-repo .adoc read/cache containment
# ---------------------------------------------------------------------------


def test_bug_22_adoc_references_enforce_repo_root_containment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Bug 22: _check_eidos_ref and _check_dict_references reject escaping paths without reading or caching them."""
    outside_secret = _write(
        tmp_path / "outside" / "secret.adoc",
        "---\ntype: tech/container\nid: CNT-SECRET\ntitle: Secret\nstatus: active\n"
        "container_type: service\nruntime: Python\n---\n= Secret\n",
    )

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    eidos_dir = repo / "eidos"
    _write(
        eidos_dir / "system.adoc",
        "---\ntype: product/system\nid: SYS-APP\ntitle: App\nstatus: active\n---\n= App\n",
    )
    _write(
        eidos_dir / "architecture" / "containers" / "cnt-api.adoc",
        "---\ntype: tech/container\nid: CNT-API\ntitle: API\nstatus: active\n"
        "container_type: service\nruntime: Python\n---\n= API\n",
    )
    # Symlink inside eidos/ pointing outside repo_root
    escape_link = eidos_dir / "architecture" / "containers" / "escape_link.adoc"
    escape_link.symlink_to(outside_secret)

    # Valid relative component reference inside repo_root
    _write(
        eidos_dir / "architecture" / "components" / "cmp-valid.adoc",
        "---\ntype: tech/component\nid: CMP-VALID\ntitle: Valid\nstatus: active\n"
        "container: ../containers/cnt-api.adoc\n---\n= Valid\n",
    )
    # Attack 1: Absolute path outside repo_root
    _write(
        eidos_dir / "architecture" / "components" / "cmp-abs.adoc",
        f"---\ntype: tech/component\nid: CMP-ABS\ntitle: Abs\nstatus: active\n"
        f"container: {outside_secret}\n---\n= Abs\n",
    )
    # Attack 2: Relative traversal escaping repo_root
    rel_escape = os.path.relpath(outside_secret, eidos_dir / "architecture" / "components").replace("\\", "/")
    _write(
        eidos_dir / "architecture" / "components" / "cmp-trav.adoc",
        f"---\ntype: tech/component\nid: CMP-TRAV\ntitle: Trav\nstatus: active\ncontainer: {rel_escape}\n---\n= Trav\n",
    )
    # Attack 3: Symlink inside repo escaping outside repo_root
    _write(
        eidos_dir / "architecture" / "components" / "cmp-sym.adoc",
        "---\ntype: tech/component\nid: CMP-SYM\ntitle: Sym\nstatus: active\n"
        "container: ../containers/escape_link.adoc\n---\n= Sym\n",
    )
    # Missing in-repo relative reference should report normal 'cannot locate'
    _write(
        eidos_dir / "architecture" / "components" / "cmp-miss.adoc",
        "---\ntype: tech/component\nid: CMP-MISS\ntitle: Miss\nstatus: active\n"
        "container: ../containers/does-not-exist.adoc\n---\n= Miss\n",
    )

    real_get_cached = storage_mod.get_cached_spec_document
    read_targets: list[Path] = []

    def _spy_get_cached(path: Path, *args, **kwargs):
        read_targets.append(Path(path).resolve())
        return real_get_cached(path, *args, **kwargs)

    monkeypatch.setattr(storage_mod, "get_cached_spec_document", _spy_get_cached)

    validator = SpecValidator()
    report = validator.validate_directory(eidos_dir, check_import_boundaries=False)

    assert outside_secret.resolve() not in read_targets
    assert any("cmp-abs.adoc" in e and "outside repository root" in e for e in report.broken_references)
    assert any("cmp-trav.adoc" in e and "outside repository root" in e for e in report.broken_references)
    assert any("cmp-sym.adoc" in e and "outside repository root" in e for e in report.broken_references)
    assert any("cmp-miss.adoc" in e and "cannot locate" in e for e in report.broken_references)
    assert not any("cmp-valid.adoc" in e for e in report.broken_references)

    # Direct _check_eidos_ref call also rejects escaping path without calling get_cached_spec_document
    direct_report = ValidationReport()
    direct_doc = SpecDocument(
        file_path=eidos_dir / "architecture" / "components" / "cmp-direct.adoc",
        doc_id="CMP-DIRECT",
        doc_type="tech/component",
        frontmatter={"type": "tech/component", "id": "CMP-DIRECT", "container": str(outside_secret)},
        body="",
    )
    validator._check_eidos_ref(
        {"target_types": ["tech/container"], "entity_label": "container"},
        str(outside_secret),
        "container",
        direct_doc,
        set(),
        direct_report,
        root_dir=eidos_dir,
    )
    assert outside_secret.resolve() not in read_targets
    assert any("outside repository root" in e for e in direct_report.broken_references)


# ---------------------------------------------------------------------------
# Bug 23: SQL DDL schema-qualified object names (schema.table)
# ---------------------------------------------------------------------------


def test_bug_23_sql_ddl_supports_schema_qualified_and_base_object_names(tmp_path: Path) -> None:
    """Bug 23: SQL DDL forward/reverse parity accepts schema-qualified and base names while catching drift."""
    sql_file = _write(
        tmp_path / "schema.sql",
        "CREATE TABLE billing.invoice_ledger (id INT PRIMARY KEY);\n"
        "CREATE OR REPLACE VIEW analytics.revenue_summary AS SELECT 1;\n"
        'CREATE TABLE "public"."audit_log" (id INT);\n'
        "CREATE TABLE [dbo].[OrderItems] (id INT);\n"
        "CREATE TABLE prod.billing.payments (id INT);\n",
    )

    # 1. Qualified names documented -> zero drift
    doc_qual = _make_contract_doc(
        tmp_path,
        "CTR-SQL-QUAL",
        "sql_ddl",
        "schema.sql",
        "= Billing Schema\n\n== Tables\n"
        "|===\n"
        "| Table | Description\n"
        "| `billing.invoice_ledger` | Invoice ledger\n"
        "| `analytics.revenue_summary` | Revenue view\n"
        "| `public.audit_log` | Audit log\n"
        "| `dbo.OrderItems` | Order items\n"
        "| `prod.billing.payments` | Payments\n"
        "|===\n",
    )
    rep_qual = ValidationReport()
    verify_sql_ddl_contract(doc_qual, sql_file, rep_qual)
    assert rep_qual.broken_references == []

    # 2. Unqualified base names documented -> zero drift
    doc_base = _make_contract_doc(
        tmp_path,
        "CTR-SQL-BASE",
        "sql_ddl",
        "schema.sql",
        "= Billing Schema\n\n== Tables\n"
        "|===\n"
        "| Table | Description\n"
        "| `invoice_ledger` | Invoice ledger\n"
        "| `revenue_summary` | Revenue view\n"
        "| `audit_log` | Audit log\n"
        "| `OrderItems` | Order items\n"
        "| `payments` | Payments\n"
        "|===\n",
    )
    rep_base = ValidationReport()
    verify_sql_ddl_contract(doc_base, sql_file, rep_base)
    assert rep_base.broken_references == []

    # 3. Missing table AND wrong-schema table caught cleanly
    doc_drift = _make_contract_doc(
        tmp_path,
        "CTR-SQL-DRIFT",
        "sql_ddl",
        "schema.sql",
        "= Billing Schema\n\n== Tables\n"
        "|===\n"
        "| Table | Description\n"
        "| `other.invoice_ledger` | Wrong schema\n"
        "| `analytics.revenue_summary` | Revenue view\n"
        "| `public.audit_log` | Audit log\n"
        "| `dbo.OrderItems` | Order items\n"
        "|===\n",
    )
    rep_drift = ValidationReport()
    verify_sql_ddl_contract(doc_drift, sql_file, rep_drift)
    assert any("billing.invoice_ledger" in e and "not documented" in e for e in rep_drift.broken_references)
    assert any("prod.billing.payments" in e and "not documented" in e for e in rep_drift.broken_references)
    assert any("other.invoice_ledger" in e and "does not exist" in e for e in rep_drift.broken_references)

    # 4. Same base name in two schemas: documenting only one catches the other
    dual_sql = _write(
        tmp_path / "dual.sql",
        "CREATE TABLE billing.event_ledger (id INT);\nCREATE TABLE audit.event_ledger (id INT);\n",
    )
    doc_dual = _make_contract_doc(
        tmp_path,
        "CTR-SQL-DUAL",
        "sql_ddl",
        "dual.sql",
        "= Ledger\n\n== Tables\n|===\n| Table | Purpose\n| `billing.event_ledger` | Billing rows\n|===\n",
    )
    rep_dual = ValidationReport()
    verify_sql_ddl_contract(doc_dual, dual_sql, rep_dual)
    assert any("audit.event_ledger" in e and "not documented" in e for e in rep_dual.broken_references)
    assert not any("billing.event_ledger" in e for e in rep_dual.broken_references)


# ---------------------------------------------------------------------------
# Bug 24: Avro .avsc enum symbols, .avdl record/error fields & enum symbols, .avdl oneway
# ---------------------------------------------------------------------------


def test_bug_24_avro_avsc_enum_symbols_and_avdl_fields_enums_oneway(tmp_path: Path) -> None:
    """Bug 24: Avro parity allows .avsc enum symbols & .avdl fields/enum values, and enforces .avdl oneway messages."""
    # 1. .avsc with namespace + inline enum symbols
    avsc_file = _write(
        tmp_path / "invoice.avsc",
        "{\n"
        '  "type": "record",\n'
        '  "name": "InvoiceEvent",\n'
        '  "namespace": "com.acme.billing",\n'
        '  "fields": [\n'
        '    {"name": "invoiceId", "type": "string"},\n'
        '    {"name": "status", "type": {"type": "enum", "name": "InvoiceStatus", "symbols": ["DRAFT", "PAID", "VOID"]}}\n'
        "  ]\n"
        "}\n",
    )
    # 1a. Documenting only type + fields (not listing every enum value) passes
    doc_avsc_min = _make_contract_doc(
        tmp_path,
        "CTR-AVSC-MIN",
        "avro",
        "invoice.avsc",
        "= Invoice Event\n\n== Schema\n"
        "Record `com.acme.billing.InvoiceEvent` has `invoiceId` and `status` (`InvoiceStatus`).\n",
    )
    rep_avsc_min = ValidationReport()
    verify_avro_contract(doc_avsc_min, avsc_file, rep_avsc_min)
    assert rep_avsc_min.broken_references == []

    # 1b. Documenting valid enum values in | Symbol | table passes, while phantom value fails
    doc_avsc_syms = _make_contract_doc(
        tmp_path,
        "CTR-AVSC-SYMS",
        "avro",
        "invoice.avsc",
        "= Invoice Event\n\n== Schema\n"
        "Record `InvoiceEvent` has `invoiceId` and `status` (`InvoiceStatus`).\n\n"
        "|===\n| Symbol | Meaning\n| `DRAFT` | Initial\n| `PAID` | Settled\n|===\n",
    )
    rep_avsc_syms = ValidationReport()
    verify_avro_contract(doc_avsc_syms, avsc_file, rep_avsc_syms)
    assert rep_avsc_syms.broken_references == []

    doc_avsc_phantom = _make_contract_doc(
        tmp_path,
        "CTR-AVSC-PHANTOM",
        "avro",
        "invoice.avsc",
        "= Invoice Event\n\n== Schema\n"
        "Record `InvoiceEvent` has `invoiceId` and `status` (`InvoiceStatus`).\n\n"
        "|===\n| Symbol | Meaning\n| `DRAFT` | Initial\n| `GHOST_STATE` | Removed\n|===\n",
    )
    rep_avsc_phantom = ValidationReport()
    verify_avro_contract(doc_avsc_phantom, avsc_file, rep_avsc_phantom)
    assert any("GHOST_STATE" in e and "does not exist" in e for e in rep_avsc_phantom.broken_references)

    # 2. .avdl with enum, record (union + decimal + defaults), error, throws message, and oneway message
    avdl_file = _write(
        tmp_path / "billing.avdl",
        '@namespace("com.acme.billing")\n'
        "protocol BillingProtocol {\n"
        "  enum LedgerState {\n"
        "    OPEN,\n"
        "    CLOSED\n"
        "  }\n\n"
        "  record InvoiceRecord {\n"
        "    string invoiceId;\n"
        "    union { null, string } memo = null;\n"
        "    decimal(10, 2) totalAmount;\n"
        '    @order("descending")\n'
        "    array<string> tags = [];\n"
        "  }\n\n"
        "  error BillingFault {\n"
        "    string errorCode;\n"
        "  }\n\n"
        "  LedgerState getState(string invoiceId) throws BillingFault;\n"
        "  void emitAuditEvent(InvoiceRecord rec) oneway;\n"
        "}\n",
    )

    doc_avdl_ok = _make_contract_doc(
        tmp_path,
        "CTR-AVDL-OK",
        "avro",
        "billing.avdl",
        "= Billing IDL\n\n== Protocol\n"
        "Defines `BillingProtocol`, `LedgerState`, `InvoiceRecord`, `BillingFault`, `getState`, and `emitAuditEvent`.\n\n"
        "|===\n"
        "| Field | Description\n"
        "| `invoiceId` | Primary ID\n"
        "| `memo` | Optional note\n"
        "| `totalAmount` | Decimal total\n"
        "| `tags` | Labels\n"
        "| `errorCode` | Fault code\n"
        "|===\n\n"
        "|===\n"
        "| Symbol | Description\n"
        "| `OPEN` | Open ledger\n"
        "| `CLOSED` | Closed ledger\n"
        "|===\n",
    )
    rep_avdl_ok = ValidationReport()
    verify_avro_contract(doc_avdl_ok, avdl_file, rep_avdl_ok)
    assert rep_avdl_ok.broken_references == []

    # 2b. Omitting oneway message emitAuditEvent triggers forward drift; documenting phantom message triggers reverse drift
    doc_avdl_drift = _make_contract_doc(
        tmp_path,
        "CTR-AVDL-DRIFT",
        "avro",
        "billing.avdl",
        "= Billing IDL\n\n== Protocol\n"
        "Defines `BillingProtocol`, `LedgerState`, `InvoiceRecord`, `BillingFault`, and `message getState`.\n"
        "Also calls `message ghostNotify`.\n",
    )
    rep_avdl_drift = ValidationReport()
    verify_avro_contract(doc_avdl_drift, avdl_file, rep_avdl_drift)
    assert any("emitAuditEvent" in e and "not documented" in e for e in rep_avdl_drift.broken_references)
    assert any("ghostNotify" in e and "does not exist" in e for e in rep_avdl_drift.broken_references)


# ---------------------------------------------------------------------------
# Bug 25: TypeScript default generic type parameters (<T = ...>)
# ---------------------------------------------------------------------------


def test_bug_25_ts_interfaces_and_types_with_default_generic_params(tmp_path: Path) -> None:
    """Bug 25: TS interfaces/types with <T = ...> extract all methods while non-object aliases stay ignored."""
    ts_file = _write(
        tmp_path / "repository.ts",
        "export interface Repository<T = unknown> {\n"
        "  find(id: string): Promise<T | null>;\n"
        "  save(entity: T): Promise<void>;\n"
        "}\n\n"
        "export type Wrapper<T = string, O = { strict?: boolean }> = {\n"
        "  wrap(value: T): O;\n"
        "  unwrap(): T;\n"
        "};\n\n"
        "export interface Extended<T extends { id: string } = { id: string }> extends Base<T> {\n"
        "  execute(item: T): void;\n"
        "}\n\n"
        "export type UnionAlias<T = string> = string | { ignoredField: number };\n"
        "export type SimpleAlias<T = string> = T;\n"
        "const notAnInterface = { shouldNotExtract(): void {} };\n",
    )

    # Missing methods must be caught (proving extraction worked, not silently dropped!)
    doc_missing = _make_contract_doc(
        tmp_path,
        "CTR-TS-MISS",
        "code_interface",
        "repository.ts",
        "= Repo\n\n== Interface\nExposes `Repository`, `Wrapper`, `Extended`, `UnionAlias`, `SimpleAlias`.\n",
    )
    rep_missing = ValidationReport()
    verify_code_interface_contract(doc_missing, ts_file, rep_missing)
    for expected_meth in ("find", "save", "wrap", "unwrap", "execute"):
        assert any(f"'{expected_meth}'" in e and "not documented" in e for e in rep_missing.broken_references)
    assert not any("shouldNotExtract" in e for e in rep_missing.broken_references)
    assert not any("ignoredField" in e for e in rep_missing.broken_references)

    # Full documentation passes cleanly
    doc_ok = _make_contract_doc(
        tmp_path,
        "CTR-TS-OK",
        "code_interface",
        "repository.ts",
        "= Repo\n\n== Interface\n"
        "Types: `Repository`, `Wrapper`, `Extended`, `UnionAlias`, `SimpleAlias`.\n"
        "Methods: `find`, `save`, `wrap`, `unwrap`, `execute`.\n",
    )
    rep_ok = ValidationReport()
    verify_code_interface_contract(doc_ok, ts_file, rep_ok)
    assert rep_ok.broken_references == []


# ---------------------------------------------------------------------------
# Bug 26: Go generic/unexported interfaces & private Java/C#/Kotlin helpers
# ---------------------------------------------------------------------------


def test_bug_26_go_generic_exported_and_private_jvm_cs_interface_helpers(tmp_path: Path) -> None:
    """Bug 26: Go generic exported interfaces extracted, unexported Go skipped, private Java/C#/Kotlin helpers excluded."""
    # 1. Go
    go_file = _write(
        tmp_path / "store.go",
        "package store\n\n"
        "type Store[T any] interface {\n"
        "    Get(id string) (T, error)\n"
        "    Save(item T) error\n"
        "    internalFlush()\n"
        "}\n\n"
        "type Codec[T []byte | string] interface {\n"
        "    Encode(v T) []byte\n"
        "}\n\n"
        "type internalStore[T any] interface {\n"
        "    Fetch(id string) T\n"
        "}\n",
    )
    doc_go = _make_contract_doc(
        tmp_path,
        "CTR-GO-OK",
        "code_interface",
        "store.go",
        "= Store\n\n== Interface\n`Store`: `Get`, `Save`. `Codec`: `Encode`.\n",
    )
    rep_go = ValidationReport()
    verify_code_interface_contract(doc_go, go_file, rep_go)
    assert rep_go.broken_references == []

    doc_go_miss = _make_contract_doc(
        tmp_path,
        "CTR-GO-MISS",
        "code_interface",
        "store.go",
        "= Store\n\n== Interface\n`Store` only.\n",
    )
    rep_go_miss = ValidationReport()
    verify_code_interface_contract(doc_go_miss, go_file, rep_go_miss)
    assert any("'Get'" in e for e in rep_go_miss.broken_references)
    assert any("'Save'" in e for e in rep_go_miss.broken_references)
    assert any("'Codec'" in e for e in rep_go_miss.broken_references)
    assert any("'Encode'" in e for e in rep_go_miss.broken_references)
    assert not any("internalStore" in e or "Fetch" in e or "internalFlush" in e for e in rep_go_miss.broken_references)

    # 2. Java 9+ interface with public/default/static AND private helpers
    java_file = _write(
        tmp_path / "BillingService.java",
        "public interface BillingService {\n"
        "    Invoice createInvoice(String id);\n"
        "    default Invoice createDraft(String id) { return buildInternal(id); }\n"
        "    static BillingService createDefault() { return null; }\n"
        "    private Invoice buildInternal(String id) { return null; }\n"
        "    private static String normalizeId(String raw) { return raw.trim(); }\n"
        "    private <T> T unwrapHelper(T val) { return val; }\n"
        "}\n",
    )
    doc_java = _make_contract_doc(
        tmp_path,
        "CTR-JAVA-OK",
        "code_interface",
        "BillingService.java",
        "= Billing\n\n== Interface\n`BillingService`: `createInvoice`, `createDraft`, `createDefault`.\n",
    )
    rep_java = ValidationReport()
    verify_code_interface_contract(doc_java, java_file, rep_java)
    assert rep_java.broken_references == []

    # 3. C# 8+ interface with public/static AND private helpers
    cs_file = _write(
        tmp_path / "IBillingGateway.cs",
        "public interface IBillingGateway {\n"
        "    Task<Invoice> CreateAsync(string id);\n"
        "    public Task<Invoice> GetAsync(string id);\n"
        "    static IBillingGateway CreateDefault() => null!;\n"
        "    private string FormatKey(string raw) => raw.Trim();\n"
        "    private static void ValidateInput(string id) { }\n"
        "}\n",
    )
    doc_cs = _make_contract_doc(
        tmp_path,
        "CTR-CS-OK",
        "code_interface",
        "IBillingGateway.cs",
        "= Gateway\n\n== Interface\n`IBillingGateway`: `CreateAsync`, `GetAsync`, `CreateDefault`.\n",
    )
    rep_cs = ValidationReport()
    verify_code_interface_contract(doc_cs, cs_file, rep_cs)
    assert rep_cs.broken_references == []

    # 4. Kotlin interface with private helpers, private val, and public methods immediately following
    kt_file = _write(
        tmp_path / "PaymentGateway.kt",
        "interface PaymentGateway {\n"
        "    private val secret: Int\n"
        "    fun charge(amount: Long): Receipt\n"
        "    private fun computeRetry(): Int = 3\n"
        "    fun publicAfterExprPrivate(): Boolean\n"
        "    private\n"
        "    suspend fun <T> executeInternal(x: T): T {\n"
        "        return x\n"
        "    }\n"
        "    suspend fun refund(id: String): Boolean\n"
        "}\n",
    )
    doc_kt = _make_contract_doc(
        tmp_path,
        "CTR-KT-OK",
        "code_interface",
        "PaymentGateway.kt",
        "= Payment\n\n== Interface\n`PaymentGateway`: `charge`, `publicAfterExprPrivate`, `refund`.\n",
    )
    rep_kt = ValidationReport()
    verify_code_interface_contract(doc_kt, kt_file, rep_kt)
    assert rep_kt.broken_references == []

    # Ensure publicAfterExprPrivate was NOT accidentally excluded!
    doc_kt_miss = _make_contract_doc(
        tmp_path,
        "CTR-KT-MISS",
        "code_interface",
        "PaymentGateway.kt",
        "= Payment\n\n== Interface\n`PaymentGateway`: `charge`, `refund`.\n",
    )
    rep_kt_miss = ValidationReport()
    verify_code_interface_contract(doc_kt_miss, kt_file, rep_kt_miss)
    assert any("publicAfterExprPrivate" in e for e in rep_kt_miss.broken_references)
    assert not any("computeRetry" in e or "executeInternal" in e for e in rep_kt_miss.broken_references)


# ---------------------------------------------------------------------------
# Bug 27: Rust pub(crate) use and pub(self) use visibility on == Public Surface
# ---------------------------------------------------------------------------


def test_bug_27_rust_use_visibility_distinguishes_pub_crate_and_self(tmp_path: Path) -> None:
    """Bug 27: pub use -> CNT+CMP, pub(crate)/pub(super)/pub(in ...) -> CMP only, pub(self)/pub(in self) -> neither."""
    assert int(PUBLIC_SURFACE_EXTRACTOR_VERSION) >= 6
    assert PublicSurfaceValidator._PUBLIC_SURFACE_EXTRACTOR_VERSION == PUBLIC_SURFACE_EXTRACTOR_VERSION

    rs_file = _write(
        tmp_path / "src" / "lib.rs",
        "pub use crate::inner::PublicExport;\n"
        "pub(crate) use crate::inner::CrateInternalExport;\n"
        "pub(super) use crate::inner::SuperInternalExport;\n"
        "pub(in crate::core) use crate::inner::InPathExport;\n"
        "pub(self) use crate::inner::SelfPrivateExport;\n"
        "pub(in self) use crate::inner::InSelfPrivateExport;\n"
        "pub ( in self ) use crate::inner::SpacedInSelfExport;\n"
        "use crate::inner::PlainPrivateImport;\n",
    )

    pub_syms, _, _, _, _ = PublicSurfaceValidator._extract_cached_public_surface_symbols(
        rs_file, include_component_internal=False
    )
    cmp_syms, _, _, _, _ = PublicSurfaceValidator._extract_cached_public_surface_symbols(
        rs_file, include_component_internal=True
    )

    # Container-public surface (CNT-*): ONLY plain `pub use`
    assert "PublicExport" in pub_syms
    assert "CrateInternalExport" not in pub_syms
    assert "SuperInternalExport" not in pub_syms
    assert "InPathExport" not in pub_syms
    assert "SelfPrivateExport" not in pub_syms
    assert "InSelfPrivateExport" not in pub_syms
    assert "SpacedInSelfExport" not in pub_syms
    assert "PlainPrivateImport" not in pub_syms

    # Component surface (CMP-*): plain `pub use` + crate/super/in-path, NEVER `pub(self)` / `pub(in self)` / plain `use`
    assert "PublicExport" in cmp_syms
    assert "CrateInternalExport" in cmp_syms
    assert "SuperInternalExport" in cmp_syms
    assert "InPathExport" in cmp_syms
    assert "SelfPrivateExport" not in cmp_syms
    assert "InSelfPrivateExport" not in cmp_syms
    assert "SpacedInSelfExport" not in cmp_syms
    assert "PlainPrivateImport" not in cmp_syms


# ---------------------------------------------------------------------------
# Bug 28: Multi-file Click add_command(...) resolved across sibling modules
# ---------------------------------------------------------------------------


def test_bug_28_multi_file_click_add_command_resolves_sibling_modules(tmp_path: Path) -> None:
    """Bug 28: Click <group>.add_command(...) resolves imported commands/groups and marks sibling files consumed."""
    repo = tmp_path / "click_repo"
    (repo / ".git").mkdir(parents=True)
    cli_dir = repo / "src" / "app" / "cli"

    deploy_py = _write(
        cli_dir / "deploy.py",
        'import click\n\n@click.command(name="deploy-cmd")\ndef deploy_cmd():\n    pass\n',
    )
    status_py = _write(
        cli_dir / "status.py",
        'import click\n\n@click.command(name="health-check")\ndef status_cmd():\n    pass\n',
    )
    extra_py = _write(
        cli_dir / "extra.py",
        'import click\n\n@click.command(name="ping")\ndef ping_cmd():\n    pass\n',
    )
    admin_py = _write(
        cli_dir / "admin.py",
        "import click\n\n"
        "@click.group()\n"
        "def admin():\n"
        "    pass\n\n"
        '@admin.command(name="reset-db")\n'
        "def reset_db():\n"
        "    pass\n\n"
        "@admin.group()\n"
        "def users():\n"
        "    pass\n\n"
        "@users.command()\n"
        "def promote():\n"
        "    pass\n",
    )
    main_py = _write(
        cli_dir / "main.py",
        "import click\n"
        "from .deploy import deploy_cmd\n"
        "from .status import status_cmd\n"
        "from .admin import admin\n"
        "from . import extra\n\n"
        "@click.group()\n"
        "def cli():\n"
        "    pass\n\n"
        'cli.add_command(deploy_cmd, name="ship")\n'
        "cli.add_command(status_cmd)\n"
        "cli.add_command(extra.ping_cmd)\n"
        'cli.add_command(admin, name="admin")\n',
    )

    all_files = [admin_py, deploy_py, extra_py, main_py, status_py]

    # 1. Accurate contract documenting mounted alias `ship`, `health-check`, `ping`, `admin`, and `admin reset-db` -> zero drift
    ok_body = (
        "= App CLI\n\n== Commands\n\n"
        "=== `app ship`\nDeploy release.\n\n"
        "=== `app health-check`\nCheck health.\n\n"
        "=== `app ping`\nPing server.\n\n"
        "=== `app admin`\nAdmin group.\n\n"
        "* **Sub-commands**:\n"
        "  - `app admin reset-db` — Reset database\n"
        "  - `app admin users promote` — Promote user\n"
    )
    cmds, subs, nested, _c_pos, _s_pos, consumed, _roots = _extract_python_cli_model(main_py, ok_body)
    assert cmds == {"ship", "health-check", "ping", "admin"}
    assert "reset-db" in subs["admin"]
    assert "users" in subs["admin"]
    assert nested[("admin", "users")] == {"promote"}
    assert {deploy_py.resolve(), status_py.resolve(), extra_py.resolve(), admin_py.resolve()}.issubset(consumed)

    doc_ok = _make_contract_doc(
        repo / "eidos",
        "CTR-CLICK-OK",
        "cli_args",
        "src/app/cli",
        ok_body,
    )
    rep_ok = ValidationReport()
    verify_cli_contract_commands_multi(doc_ok, all_files, rep_ok)
    assert rep_ok.broken_references == []

    # Single-file entrypoint invocation also resolves all sibling commands/groups
    rep_single = ValidationReport()
    verify_cli_contract_commands(doc_ok, main_py, rep_single)
    assert rep_single.broken_references == []

    # 2. Omitting `ship` / `reset-db` and documenting stale unmounted `deploy-cmd` & phantom subcommand triggers drift
    doc_drift = _make_contract_doc(
        repo / "eidos",
        "CTR-CLICK-DRIFT",
        "cli_args",
        "src/app/cli",
        "= App CLI\n\n== Commands\n\n"
        "=== `app deploy-cmd`\nOld unaliased name.\n\n"
        "=== `app health-check`\nCheck health.\n\n"
        "=== `app ping`\nPing server.\n\n"
        "=== `app admin`\nAdmin group.\n\n"
        "* **Sub-commands**:\n"
        "  - `app admin users promote` — Promote user\n"
        "  - `app admin ghost-sub` — Phantom subcommand\n",
    )
    rep_drift = ValidationReport()
    verify_cli_contract_commands_multi(doc_drift, all_files, rep_drift)
    assert any("ship" in e and "not documented" in e for e in rep_drift.broken_references)
    assert any("reset-db" in e and "not documented" in e for e in rep_drift.broken_references)
    assert any("deploy-cmd" in e and "does not exist" in e for e in rep_drift.broken_references)
    assert any("ghost-sub" in e and "does not exist" in e for e in rep_drift.broken_references)


# ---------------------------------------------------------------------------
# Bug 29: C# SignalR nested public record / primary-constructor DTOs
# ---------------------------------------------------------------------------


def test_bug_29_csharp_signalr_hub_ignores_nested_record_and_dto_declarations(tmp_path: Path) -> None:
    """Bug 29: Nested C# record/class/struct/delegate declarations in SignalR hubs are not misclassified as methods."""
    cs_hub = _write(
        tmp_path / "ChatHub.cs",
        "using Microsoft.AspNetCore.Authorization;\n"
        "using Microsoft.AspNetCore.SignalR;\n\n"
        "public class ChatHub : Hub\n"
        "{\n"
        "    public record ChatMessage(string User, string Text);\n"
        "    public sealed record struct Ping(int Id);\n"
        "    public readonly record struct EventKey(Guid Id);\n"
        "    public class NestedDto(string Name);\n"
        "    public record RichPayload(string Id)\n"
        "    {\n"
        "        public string Format() => Id;\n"
        "    }\n"
        "    public delegate void HubCallback(string msg);\n\n"
        '    [Authorize(Policy = "CanSend")]\n'
        "    public async Task SendMessage(ChatMessage msg)\n"
        "    {\n"
        '        await Clients.All.SendAsync("Receive", msg);\n'
        "    }\n\n"
        "    public Task<RecordDto> GetRecordAsync(int id) => Task.FromResult(new RecordDto());\n"
        "}\n",
    )

    # Tree-sitter SignalR extractor must never misclassify nested type declarations as hub methods
    nested_types_hub = (
        "public class TypesOnlyHub : Hub {\n"
        "    public record ChatMessage(string User, string Text);\n"
        "    public sealed record struct Ping(int Id);\n"
        "    public class NestedDto(string Name);\n"
        "    public delegate void HubCallback(string msg);\n"
        "}\n"
    )
    assert _extract_signalr_hub_methods_ast(nested_types_hub) == []

    # Documenting only real hub methods passes cleanly
    doc_ok = _make_contract_doc(
        tmp_path,
        "CTR-WS-OK",
        "websocket",
        "ChatHub.cs",
        "= Chat Hub\n\n== Hub Methods\n"
        "|===\n"
        "| Event | Auth | Description\n"
        '| `SendMessage` | `[Authorize(Policy = "CanSend")]` | Broadcast message\n'
        "| `GetRecordAsync` | — | Fetch record DTO\n"
        "|===\n",
    )
    rep_ok = ValidationReport()
    verify_websocket_contract(
        doc_ok,
        cs_hub,
        rep_ok,
        parse_doc_auth=ContractParityValidator._parse_doc_auth_expectation,
    )
    assert rep_ok.broken_references == []

    # Auth mismatch on real method still detected
    doc_bad_auth = _make_contract_doc(
        tmp_path,
        "CTR-WS-AUTH",
        "websocket",
        "ChatHub.cs",
        "= Chat Hub\n\n== Hub Methods\n"
        "|===\n"
        "| Event | Auth | Description\n"
        "| `SendMessage` | `[AllowAnonymous]` | Broadcast message\n"
        "| `GetRecordAsync` | — | Fetch record DTO\n"
        "|===\n",
    )
    rep_bad_auth = ValidationReport()
    verify_websocket_contract(
        doc_bad_auth,
        cs_hub,
        rep_bad_auth,
        parse_doc_auth=ContractParityValidator._parse_doc_auth_expectation,
    )
    assert any("SendMessage" in e and "Authorize" in e for e in rep_bad_auth.broken_references)


# ---------------------------------------------------------------------------
# Bug 30: Protobuf & Python Protocol reverse scan scoping + AsyncAPI x-* extensions
# ---------------------------------------------------------------------------


def test_bug_30_proto_python_protocol_reverse_scoping_and_asyncapi_extensions(tmp_path: Path) -> None:
    """Bug 30: Protobuf & Python Protocol skip Non-Goals/Changelog/fences/contrast cues; AsyncAPI skips x-* keys."""
    parity = ContractParityValidator()

    # 1. Python Protocol
    py_proto = _write(
        tmp_path / "store_proto.py",
        "from typing import Protocol\n\nclass StoreProtocol(Protocol):\n    def fetch(self, key: str) -> str: ...\n",
    )
    doc_py_ok = _make_contract_doc(
        tmp_path,
        "CTR-PY-OK",
        "python_protocol",
        "store_proto.py",
        "= Store Protocol\n\n"
        "== Interface\n"
        "`StoreProtocol` exposes `def fetch(self, key: str)`. "
        "Unlike `def legacy_pull(self)`, this protocol is read-only.\n\n"
        "[source,python]\n"
        "----\n"
        "def example_wrapper(self, key: str): return self.fetch(key)\n"
        "----\n\n"
        "== Non-Goals\n"
        "Does not provide `def bulk_delete(self)`.\n\n"
        "== Changelog\n"
        "Removed `def deprecated_v1(self)` in v2.\n",
    )
    rep_py_ok = ValidationReport()
    parity._verify_python_protocol_contract(doc_py_ok, py_proto, rep_py_ok)
    assert rep_py_ok.broken_references == []

    # Real phantom in == Interface is still caught
    doc_py_phantom = _make_contract_doc(
        tmp_path,
        "CTR-PY-PHANTOM",
        "python_protocol",
        "store_proto.py",
        "= Store Protocol\n\n== Interface\n"
        "`StoreProtocol` provides `def fetch(self, key: str)` and `def ghost_write(self, key: str)`.\n",
    )
    rep_py_phantom = ValidationReport()
    parity._verify_python_protocol_contract(doc_py_phantom, py_proto, rep_py_phantom)
    assert any("ghost_write" in e and "does not exist" in e for e in rep_py_phantom.broken_references)

    # 2. gRPC / Protobuf
    proto_file = _write(
        tmp_path / "billing.proto",
        'syntax = "proto3";\n'
        "service BillingService {\n"
        "  rpc GetInvoice (GetInvoiceRequest) returns (InvoiceReply);\n"
        "}\n"
        "message GetInvoiceRequest { string id = 1; }\n"
        "message InvoiceReply { InvoiceStatus status = 1; }\n"
        "enum InvoiceStatus { UNKNOWN = 0; PAID = 1; }\n",
    )
    doc_proto_ok = _make_contract_doc(
        tmp_path,
        "CTR-PROTO-OK",
        "grpc_proto",
        "billing.proto",
        "= Billing gRPC\n\n"
        "== Interface\n"
        "`service BillingService` exposes `rpc GetInvoice` using `message GetInvoiceRequest`, "
        "`message InvoiceReply`, and `enum InvoiceStatus`. "
        "Unlike `rpc LegacyCharge` and `message LegacyPayload`, this RPC is idempotent.\n\n"
        "```protobuf\n"
        "// Example: `rpc ExampleRpc` and `message ExampleMsg`\n"
        "```\n\n"
        "== Non-Goals\n"
        "Excludes `service AdminService` and `enum AdminRole`.\n\n"
        "== Changelog\n"
        "Removed `rpc DeprecatedRefund` and `message OldReceipt`.\n",
    )
    rep_proto_ok = ValidationReport()
    parity._verify_grpc_proto_contract(doc_proto_ok, proto_file, rep_proto_ok)
    assert rep_proto_ok.broken_references == []

    # Real gRPC + Protobuf phantoms in == Interface are still caught
    doc_proto_phantom = _make_contract_doc(
        tmp_path,
        "CTR-PROTO-PHANTOM",
        "grpc_proto",
        "billing.proto",
        "= Billing gRPC\n\n== Interface\n"
        "`service BillingService` exposes `rpc GetInvoice` and `rpc PhantomRpc` "
        "with `message GetInvoiceRequest`, `message InvoiceReply`, `enum InvoiceStatus`, and `message PhantomMsg`.\n",
    )
    rep_proto_phantom = ValidationReport()
    parity._verify_grpc_proto_contract(doc_proto_phantom, proto_file, rep_proto_phantom)
    assert any("PhantomRpc" in e and "does not exist" in e for e in rep_proto_phantom.broken_references)
    assert any("PhantomMsg" in e and "does not exist" in e for e in rep_proto_phantom.broken_references)

    # 3. AsyncAPI 3.x with x-* specification extensions in channels and operations
    asyncapi_file = _write(
        tmp_path / "events.asyncapi.yaml",
        "asyncapi: 3.0.0\n"
        "info:\n"
        "  title: Billing Events\n"
        "  version: 1.0.0\n"
        "channels:\n"
        "  x-channel-owner: billing-team\n"
        "  invoicePaid:\n"
        "    address: billing.invoice.paid\n"
        "operations:\n"
        "  x-ops-tier: critical\n"
        "  publishInvoicePaid:\n"
        "    action: send\n",
    )
    doc_async_ok = _make_contract_doc(
        tmp_path,
        "CTR-ASYNC-OK",
        "asyncapi",
        "events.asyncapi.yaml",
        "= Billing Events\n\n== Channels & Operations\n"
        "Publishes to `channel billing.invoice.paid` via `operation publishInvoicePaid`.\n",
    )
    rep_async_ok = ValidationReport()
    parity._verify_asyncapi_contract(doc_async_ok, asyncapi_file, rep_async_ok)
    assert rep_async_ok.broken_references == []

    # Missing real channel/operation still caught (never masked by x-* skip)
    doc_async_miss = _make_contract_doc(
        tmp_path,
        "CTR-ASYNC-MISS",
        "asyncapi",
        "events.asyncapi.yaml",
        "= Billing Events\n\n== Channels & Operations\nPublishes to `channel billing.invoice.paid`.\n",
    )
    rep_async_miss = ValidationReport()
    parity._verify_asyncapi_contract(doc_async_miss, asyncapi_file, rep_async_miss)
    assert any("publishInvoicePaid" in e and "not documented" in e for e in rep_async_miss.broken_references)
    assert not any("x-channel-owner" in e or "x-ops-tier" in e for e in rep_async_miss.broken_references)


# ---------------------------------------------------------------------------
# F15: tRPC mergeRouters(...), quoted keys, and spread/wrapped sub-routers
# ---------------------------------------------------------------------------


def test_f15_trpc_merge_routers_quoted_keys_and_wrapped_sub_routers(tmp_path: Path) -> None:
    """F15: tRPC extraction supports mergeRouters, quoted keys, spreads, and exact visited brace tracking for wrapped routers."""
    router_src = (
        "export const appRouter = t.router({\n"
        '  health: publicProcedure.query(() => "ok"),\n'
        "  users: t.mergeRouters(\n"
        "    t.router({ list: publicProcedure.query(() => []) }),\n"
        '    t.router({ create: publicProcedure.mutation(() => ({ id: "1" })) }),\n'
        "    t.mergeRouters(\n"
        "      createTRPCRouter({ archive: protectedProcedure.mutation(() => true) }),\n"
        "    ),\n"
        "  ),\n"
        '  "v1": t.router({\n'
        "    list: publicProcedure.query(() => []),\n"
        "    'get-item': publicProcedure.query(() => ({})),\n"
        "  }),\n"
        "  nested: t.router({\n"
        "    ...t.router({\n"
        "      innerSpread: publicProcedure.query(() => 1),\n"
        "    }),\n"
        "  }),\n"
        "  ...t.router({\n"
        '    spreadDirect: publicProcedure.query(() => "spread"),\n'
        "  }),\n"
        "  wrapped: wrapWithAudit(\n"
        "    t.router({\n"
        "      auditPing: protectedProcedure.query(() => true),\n"
        "    }),\n"
        "  ),\n"
        "});\n"
    )
    outer_pos = router_src.find("{")
    outer_body = _extract_brace_body(router_src, outer_pos)
    visited: set[int] = {outer_pos}
    extracted = _extract_trpc_procedures_with_paths(
        outer_body,
        base_offset=outer_pos + 1,
        visited_router_braces=visited,
    )
    assert extracted == [
        ("health", "health"),
        ("list", "users.list"),
        ("create", "users.create"),
        ("archive", "users.archive"),
        ("list", "v1.list"),
        ("get-item", "v1.get-item"),
        ("innerSpread", "nested.innerSpread"),
        ("spreadDirect", "spreadDirect"),
    ]
    # Exact brace tracking: merged/quoted/spread routers were visited; wrapped router was NOT visited
    wrapped_brace = router_src.index("{\n      auditPing")
    v1_brace = router_src.index("{\n    list: publicProcedure.query(() => []),\n    'get-item'")
    users_list_brace = router_src.index("{ list: publicProcedure.query(() => []) }")
    assert users_list_brace in visited
    assert v1_brace in visited
    assert wrapped_brace not in visited

    router_ts = _write(tmp_path / "appRouter.ts", router_src)

    # Full documentation -> zero drift (and NO duplicate unprefixed `list` expected!)
    doc_ok = _make_contract_doc(
        tmp_path,
        "CTR-TRPC-F15-OK",
        "trpc",
        "appRouter.ts",
        "= App tRPC\n\n== Procedures\n"
        "* `query health`\n"
        "* `query users.list`\n"
        "* `mutation users.create`\n"
        "* `mutation users.archive`\n"
        "* `query v1.list`\n"
        "* `query v1.get-item`\n"
        "* `query nested.innerSpread`\n"
        "* `query spreadDirect`\n"
        "* `query auditPing`\n",
    )
    rep_ok = ValidationReport()
    verify_trpc_contract(doc_ok, router_ts, rep_ok)
    assert rep_ok.broken_references == []

    # Partial documentation must catch missing procedures across mergeRouters, quoted keys, spreads, and wrapped routers
    doc_partial = _make_contract_doc(
        tmp_path,
        "CTR-TRPC-F15-PARTIAL",
        "trpc",
        "appRouter.ts",
        "= App tRPC\n\n== Procedures\n* `query health`\n* `query users.list`\n",
    )
    rep_partial = ValidationReport()
    verify_trpc_contract(doc_partial, router_ts, rep_partial)
    joined = "\n".join(rep_partial.broken_references)
    for missing_sym in ("create", "archive", "v1.list", "get-item", "innerSpread", "spreadDirect", "auditPing"):
        assert missing_sym in joined
    assert "users.list" not in joined
    assert "'health'" not in joined


# ---------------------------------------------------------------------------
# F16: Single-line C# 11 6-quote raw strings (`""""""...""""""`)
# ---------------------------------------------------------------------------


def test_f16_csharp_six_quote_single_line_raw_string_not_misparsed_as_empty(tmp_path: Path) -> None:
    """F16: Single-line C# 11 6-quote raw strings are parsed to their matching closer while empty `\"\"\"\"\"\"` still works."""
    six_line = 'var s = """"""has """"" and } // not a comment""""""; // real_comment\nvar ok = 1;\n'
    open_idx = six_line.index('""""""')
    expected_end = six_line.index('"""""";') + 6
    assert _match_triple_or_raw_quote_end(six_line, open_idx, is_raw_triple=True, allow_multi_quote_raw=True) == (
        expected_end
    )

    for res in (
        strip_c_comments(six_line),
        strip_c_comments(six_line, is_raw_triple=True, allow_multi_quote_raw=True),
    ):
        assert '""""""has """"" and } // not a comment""""""' in res
        assert "real_comment" not in res
        assert "var ok = 1;" in res

    # Brace scanners must not terminate early on `}` inside single-line 6-quote raw string
    brace_src = '{ var s = """"""has """"" and } // not a comment""""""; } tail'
    assert _extract_brace_body(brace_src, 0) == ' var s = """"""has """"" and } // not a comment""""""; '
    stripped_blocks = _strip_brace_blocks(
        'void A() { var s = """"""has """"" and } // not a comment""""""; } void B();'
    )
    assert "void A()" in stripped_blocks and "void B();" in stripped_blocks

    # Actual empty triple-quoted string with NO closing 6-quote run later on the same line still returns idx + 6
    empty_single = 'var e = """"""; // strip_empty\nvar next = 2;\n'
    e_idx = empty_single.index('""""""')
    assert _match_triple_or_raw_quote_end(empty_single, e_idx, is_raw_triple=True, allow_multi_quote_raw=True) == (
        e_idx + 6
    )
    res_empty = strip_c_comments(empty_single, is_raw_triple=True, allow_multi_quote_raw=True)
    assert '""""""' in res_empty
    assert "strip_empty" not in res_empty
    assert "var next = 2;" in res_empty

    # Non-C# (allow_multi_quote_raw=False) preserves two empty `""""""` literals separated by a block comment
    kt_two_empty = 'val a = """"""; /* strip_mid */ val b = """""";\n'
    res_kt = strip_c_comments(kt_two_empty, is_raw_triple=True, allow_multi_quote_raw=False)
    assert "strip_mid" not in res_kt
    assert res_kt.count('""""""') == 2

    # Multiline 6-quote raw string still matches closing delimiter
    cs_ml6 = 'var m = """"""\n  """"" } // keep_ml6\n  """"""; // strip_ml6\n'
    res_ml6 = strip_c_comments(cs_ml6, is_raw_triple=True, allow_multi_quote_raw=True)
    assert "keep_ml6" in res_ml6
    assert "strip_ml6" not in res_ml6

    # End-to-end C# code_interface: `}` inside single-line 6-quote raw string must not truncate following interface methods
    cs_iface = _write(
        tmp_path / "ISixQuoteStore.cs",
        "public interface ISixQuoteStore\n"
        "{\n"
        "    string Render()\n"
        "    {\n"
        '        return """"""has """"" and } // not a comment"""""";\n'
        "    }\n"
        "    void Persist(string key);\n"
        "}\n",
    )
    doc_miss = _make_contract_doc(
        tmp_path,
        "CTR-CS-F16",
        "code_interface",
        "ISixQuoteStore.cs",
        "= Store\n\n* `interface ISixQuoteStore`\n* `method Render`\n",
    )
    rep_miss = ValidationReport()
    verify_code_interface_contract(doc_miss, cs_iface, rep_miss)
    assert any("Persist" in e and "not documented" in e for e in rep_miss.broken_references)


# ---------------------------------------------------------------------------
# F17: REST HTTP prose route auth does not leak across multiple routes on one line
# ---------------------------------------------------------------------------


def test_f17_rest_http_prose_route_auth_does_not_leak_across_same_line_routes(tmp_path: Path) -> None:
    """F17: Prose routes on the same line bound their auth snippets and truncate before contrast cues."""
    parity = ContractParityValidator()
    body = (
        "== Endpoints\n"
        '* `GET /health` (public) and `POST /orders` (`[Authorize(Roles = "Admin")]`)\n'
        "* `POST /pay` (`[Authorize]`) and `GET /ping` (`[AllowAnonymous]`)\n"
        '* `GET /status` is open, unlike admin routes requiring `[Authorize(Roles = "Admin")]` such as `POST /admin`.\n'
        '* `POST /checkout` (`[Authorize(Policy = "CanPay")]`), unlike legacy `[AllowAnonymous]` endpoints.\n'
    )
    routes = parity._extract_documented_rest_http_routes(body)
    assert routes[("GET", "/health")] is None
    assert routes[("POST", "/orders")] == ("authorize", (), ("Admin",))
    assert routes[("POST", "/pay")] == ("authorize", (), ())
    assert routes[("GET", "/ping")] == ("allow_anonymous", (), ())
    assert routes[("GET", "/status")] is None
    assert ("POST", "/admin") not in routes
    assert routes[("POST", "/checkout")] == ("authorize", ("CanPay",), ())

    # End-to-end ASP.NET Core verification: multi-route prose bullets produce zero false auth drift
    cs_ctrl = _write(
        tmp_path / "OrdersController.cs",
        "using Microsoft.AspNetCore.Authorization;\n"
        "using Microsoft.AspNetCore.Mvc;\n\n"
        "[ApiController]\n"
        "public class OrdersController : ControllerBase\n"
        "{\n"
        "    [AllowAnonymous]\n"
        '    [HttpGet("/health")]\n'
        "    public IActionResult Health() => Ok();\n\n"
        '    [Authorize(Roles = "Admin")]\n'
        '    [HttpPost("/orders")]\n'
        "    public IActionResult CreateOrder() => Ok();\n\n"
        "    [Authorize]\n"
        '    [HttpPost("/pay")]\n'
        "    public IActionResult Pay() => Ok();\n\n"
        "    [AllowAnonymous]\n"
        '    [HttpGet("/ping")]\n'
        "    public IActionResult Ping() => Ok();\n"
        "}\n",
    )
    doc_ok = _make_contract_doc(
        tmp_path,
        "CTR-REST-F17",
        "rest_http",
        "OrdersController.cs",
        "= Orders API\n\n== Endpoints\n"
        '* `GET /health` (public) and `POST /orders` (`[Authorize(Roles = "Admin")]`)\n'
        "* `POST /pay` (`[Authorize]`) and `GET /ping` (`[AllowAnonymous]`)\n",
    )
    rep_ok = ValidationReport()
    parity._verify_rest_http_contract(doc_ok, cs_ctrl, rep_ok)
    assert rep_ok.broken_references == []


# ---------------------------------------------------------------------------
# F18: _parse_asciidoc_table_block preserves [Authorize]/[AllowAnonymous] on cell continuations
# ---------------------------------------------------------------------------


def test_f18_asciidoc_table_continuation_preserves_auth_attributes_skips_directives(tmp_path: Path) -> None:
    """F18: AsciiDoc table cell continuations preserve C# attribute annotations while skipping AsciiDoc directives."""
    parity = ContractParityValidator()
    tbl_body = (
        "== Endpoints\n"
        '[cols="1,2,2", options="header"]\n'
        "|===\n"
        "| Method | Path | Auth\n\n"
        "| `GET`\n"
        "| `/orders`\n"
        "a|\n"
        "[NOTE]\n"
        "Requires admin policy.\n\n"
        "[source,csharp]\n"
        "----\n"
        '[Authorize(Policy = "FakeInFence")]\n'
        "----\n\n"
        "[.lead]\n"
        "[#auth-attr]\n"
        "[%collapsible]\n"
        '[cols="1,1"]\n'
        '[options="header"]\n'
        '[Authorize(Policy = "Admin")]\n\n'
        "| `POST` | `/deploy` |\n"
        '[Authorize(Roles = "Ops")]\n'
        "| `GET`\n"
        "| `/health`\n"
        "a|\n"
        "[WARNING]\n"
        "[AllowAnonymous]\n"
        "|===\n"
    )
    rows = [cells for _, cells, _, _ in iter_asciidoc_section_rows(tbl_body) if cells]
    assert rows == [
        ["Method", "Path", "Auth"],
        ["GET", "/orders", 'Requires admin policy. [Authorize(Policy = "Admin")]'],
        ["POST", "/deploy", '[Authorize(Roles = "Ops")]'],
        ["GET", "/health", "[AllowAnonymous]"],
    ]

    # Also verify non-auth C# attributes like [HttpGet("/orders")] are preserved on continuations
    http_attr_tbl = '|===\n| Endpoint | Attribute\n| Orders |\n[HttpGet("/orders")]\n|===\n'
    http_rows = [cells for _, cells, _, _ in iter_asciidoc_section_rows(http_attr_tbl) if cells]
    assert http_rows == [["Endpoint", "Attribute"], ["Orders", '[HttpGet("/orders")]']]

    routes = parity._extract_documented_rest_http_routes(tbl_body)
    assert routes[("GET", "/orders")] == ("authorize", ("Admin",), ())
    assert routes[("POST", "/deploy")] == ("authorize", (), ("Ops",))
    assert routes[("GET", "/health")] == ("allow_anonymous", (), ())

    # End-to-end ASP.NET Core auth drift check: contradictions on continuation-line attributes MUST be caught
    cs_ctrl = _write(
        tmp_path / "ContinuationAuthController.cs",
        "using Microsoft.AspNetCore.Authorization;\n"
        "using Microsoft.AspNetCore.Mvc;\n\n"
        "[ApiController]\n"
        "public class ContinuationAuthController : ControllerBase\n"
        "{\n"
        "    [AllowAnonymous]\n"
        '    [HttpGet("/orders")]\n'
        "    public IActionResult ListOrders() => Ok();\n\n"
        '    [Authorize(Roles = "Ops")]\n'
        '    [HttpPost("/deploy")]\n'
        "    public IActionResult Deploy() => Ok();\n\n"
        "    [Authorize]\n"
        '    [HttpGet("/health")]\n'
        "    public IActionResult Health() => Ok();\n"
        "}\n",
    )
    doc_drift = _make_contract_doc(
        tmp_path,
        "CTR-REST-F18",
        "rest_http",
        "ContinuationAuthController.cs",
        tbl_body,
    )
    rep_drift = ValidationReport()
    parity._verify_rest_http_contract(doc_drift, cs_ctrl, rep_drift)
    assert any("GET /orders" in e and "[Authorize]" in e for e in rep_drift.broken_references)
    assert any("GET /health" in e and "[AllowAnonymous]" in e for e in rep_drift.broken_references)
    assert not any("POST /deploy" in e for e in rep_drift.broken_references)


# ---------------------------------------------------------------------------
# Finding 2 (surface_validator.py): Rust #[cfg(test)] & private mod pub use
# ---------------------------------------------------------------------------


def test_finding_02_rust_cfg_test_and_private_mod_pub_use_excluded_from_public_surface(tmp_path: Path) -> None:
    """Finding 2: #[cfg(test)] and private/pub(self) mod `pub use` re-exports do not leak into == Public Surface."""
    assert int(PUBLIC_SURFACE_EXTRACTOR_VERSION) >= 7
    assert PublicSurfaceValidator._PUBLIC_SURFACE_EXTRACTOR_VERSION == PUBLIC_SURFACE_EXTRACTOR_VERSION

    rs_file = _write(
        tmp_path / "src" / "lib.rs",
        "pub use crate::inner::TopLevelPub;\n"
        "pub mod api {\n"
        "    pub use crate::inner::PubInPubMod;\n"
        "}\n"
        "pub(crate) mod crate_internal {\n"
        "    pub use crate::inner::PubInCrateMod;\n"
        "}\n"
        "#[cfg(test)]\n"
        "pub use crate::inner::CfgTestDirectReexport;\n"
        "#[cfg(test)]\n"
        "mod tests {\n"
        "    pub use crate::inner::PubUseInCfgTestMod;\n"
        "}\n"
        "#[cfg(test)]\n"
        "pub mod pub_tests {\n"
        "    pub use crate::inner::PubUseInCfgTestPubMod;\n"
        "}\n"
        "pub mod inner_attr_tests {\n"
        "    #![cfg(test)]\n"
        "    pub use crate::inner::PubUseInInnerCfgTestMod;\n"
        "}\n"
        "mod private_mod {\n"
        "    pub use crate::inner::PubUseInPrivateMod;\n"
        "}\n"
        "pub(self) mod self_mod {\n"
        "    pub use crate::inner::PubUseInSelfMod;\n"
        "}\n"
        "pub(in self) mod in_self_mod {\n"
        "    pub use crate::inner::PubUseInInSelfMod;\n"
        "}\n",
    )

    pub_syms, _, _, _, _ = PublicSurfaceValidator._extract_cached_public_surface_symbols(
        rs_file, include_component_internal=False
    )
    cmp_syms, _, _, _, _ = PublicSurfaceValidator._extract_cached_public_surface_symbols(
        rs_file, include_component_internal=True
    )

    # Container-public surface: top-level `pub use` + `pub mod { pub use }` ONLY
    assert "TopLevelPub" in pub_syms
    assert "PubInPubMod" in pub_syms
    assert "PubInCrateMod" not in pub_syms

    # Component surface includes `pub(crate) mod { pub use }` too
    assert "TopLevelPub" in cmp_syms
    assert "PubInPubMod" in cmp_syms
    assert "PubInCrateMod" in cmp_syms

    # Test-gated and private/pub(self) module re-exports must be excluded from BOTH scopes
    excluded = (
        "CfgTestDirectReexport",
        "PubUseInCfgTestMod",
        "PubUseInCfgTestPubMod",
        "PubUseInInnerCfgTestMod",
        "PubUseInPrivateMod",
        "PubUseInSelfMod",
        "PubUseInInSelfMod",
    )
    for leaked in excluded:
        assert leaked not in pub_syms, f"{leaked} leaked into pub_syms"
        assert leaked not in cmp_syms, f"{leaked} leaked into cmp_syms"

    # File-level `#![cfg(test)]` suppresses all `pub use` in the file
    rs_test_file = _write(
        tmp_path / "src" / "test_only.rs",
        "#![cfg(test)]\npub use crate::inner::FileCfgTestReexport;\n",
    )
    pub_t, _, _, _, _ = PublicSurfaceValidator._extract_cached_public_surface_symbols(
        rs_test_file, include_component_internal=False
    )
    cmp_t, _, _, _, _ = PublicSurfaceValidator._extract_cached_public_surface_symbols(
        rs_test_file, include_component_internal=True
    )
    assert "FileCfgTestReexport" not in pub_t
    assert "FileCfgTestReexport" not in cmp_t


# ---------------------------------------------------------------------------
# Finding 4 + Zero-Config Symlink Check (validator.py)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_finding_04_validator_symlink_mount_git_root_and_zero_config_symlinks(tmp_path: Path) -> None:
    """Finding 4: Valid symlinked mount parents & git roots pass; symlinked eidos/ fails closed even without eidos.yaml."""
    validator = SpecValidator()
    sys_adoc = (
        "---\ntype: product/system\nid: SYS-TEST\ntitle: Test System\nstatus: active\narchetypes: [service]\n---\n"
        "= Test System\n"
    )

    # 1. Valid non-git repo under symlinked mount parent (BOTH with and without eidos.yaml)
    real_amb = tmp_path / "real_amb"
    plain_with_cfg = real_amb / "plain_with_cfg"
    _write(plain_with_cfg / "eidos" / "system.adoc", sys_adoc)
    _write(plain_with_cfg / "eidos" / "eidos.yaml", "version: 1\n")
    plain_no_cfg = real_amb / "plain_no_cfg"
    _write(plain_no_cfg / "eidos" / "system.adoc", sys_adoc)
    sym_amb = tmp_path / "sym_amb"
    sym_amb.symlink_to(real_amb, target_is_directory=True)

    for target in (
        sym_amb / "plain_with_cfg" / "eidos",
        sym_amb / "plain_with_cfg",
        sym_amb / "plain_no_cfg" / "eidos",
        sym_amb / "plain_no_cfg",
    ):
        rep = validator.validate_directory(target)
        assert rep.schema_errors == {}, f"Unexpected errors for {target}: {rep.schema_errors}"
        assert rep.is_clean

    # 2. Valid symlinked git repo root (BOTH with and without eidos.yaml, passing root or eidos/)
    real_git_cfg = tmp_path / "real_git_cfg"
    (real_git_cfg / ".git").mkdir(parents=True)
    _write(real_git_cfg / "eidos" / "system.adoc", sys_adoc)
    _write(real_git_cfg / "eidos" / "eidos.yaml", "version: 1\n")
    sym_git_cfg = tmp_path / "sym_git_cfg"
    sym_git_cfg.symlink_to(real_git_cfg, target_is_directory=True)

    real_git_nocfg = tmp_path / "real_git_nocfg"
    (real_git_nocfg / ".git").mkdir(parents=True)
    _write(real_git_nocfg / "eidos" / "system.adoc", sys_adoc)
    sym_git_nocfg = tmp_path / "sym_git_nocfg"
    sym_git_nocfg.symlink_to(real_git_nocfg, target_is_directory=True)

    for target in (sym_git_cfg, sym_git_cfg / "eidos", sym_git_nocfg, sym_git_nocfg / "eidos"):
        rep = validator.validate_directory(target)
        assert rep.schema_errors == {}, f"Unexpected errors for {target}: {rep.schema_errors}"
        assert rep.is_clean

    # 3. External symlink: repo/eidos -> outside/eidos (WITH and WITHOUT eidos.yaml)
    outside_nocfg = tmp_path / "outside_nocfg" / "eidos"
    _write(outside_nocfg / "system.adoc", sys_adoc)
    repo_ext_nocfg = tmp_path / "repo_ext_nocfg"
    (repo_ext_nocfg / ".git").mkdir(parents=True)
    (repo_ext_nocfg / "eidos").symlink_to(outside_nocfg, target_is_directory=True)

    for target in (repo_ext_nocfg / "eidos", repo_ext_nocfg):
        rep = validator.validate_directory(target)
        assert not rep.is_clean
        assert any("symbolic link" in msg.lower() for msgs in rep.schema_errors.values() for msg in msgs)
        rep_explicit = validator.validate_directory(target, repo_config=EidosConfig())
        assert not rep_explicit.is_clean
        assert any("symbolic link" in msg.lower() for msgs in rep_explicit.schema_errors.values() for msg in msgs)

    # Also non-git repo under symlinked mount parent with an internal symlink escaping outside
    bad_plain = real_amb / "bad_plain"
    bad_plain.mkdir(parents=True)
    (bad_plain / "eidos").symlink_to(outside_nocfg, target_is_directory=True)
    rep_bad_plain = validator.validate_directory(sym_amb / "bad_plain" / "eidos")
    assert not rep_bad_plain.is_clean
    assert any("symbolic link" in msg.lower() for msgs in rep_bad_plain.schema_errors.values() for msg in msgs)

    # 4. In-repo eidos symlink: repo/eidos -> repo/real_eidos (WITHOUT eidos.yaml)
    repo_in_nocfg = tmp_path / "repo_in_nocfg"
    (repo_in_nocfg / ".git").mkdir(parents=True)
    _write(repo_in_nocfg / "real_eidos" / "system.adoc", sys_adoc)
    (repo_in_nocfg / "eidos").symlink_to(repo_in_nocfg / "real_eidos", target_is_directory=True)

    for target in (repo_in_nocfg / "eidos", repo_in_nocfg):
        rep = validator.validate_directory(target)
        assert not rep.is_clean
        assert any("symbolic link" in msg.lower() for msgs in rep.schema_errors.values() for msg in msgs)

    # 5. In-repo ancestor symlink: repo/link_sub -> repo/real_sub (WITHOUT eidos.yaml)
    repo_anc_nocfg = tmp_path / "repo_anc_nocfg"
    (repo_anc_nocfg / ".git").mkdir(parents=True)
    _write(repo_anc_nocfg / "real_sub" / "eidos" / "system.adoc", sys_adoc)
    (repo_anc_nocfg / "link_sub").symlink_to(repo_anc_nocfg / "real_sub", target_is_directory=True)

    rep_anc = validator.validate_directory(repo_anc_nocfg / "link_sub" / "eidos")
    assert not rep_anc.is_clean
    assert any("symbolic link" in msg.lower() for msgs in rep_anc.schema_errors.values() for msg in msgs)

    # 6. Self-loop: repo/eidos -> repo/eidos (both repo/eidos and repo root, with & without repo_config)
    repo_loop = tmp_path / "repo_loop"
    (repo_loop / ".git").mkdir(parents=True)
    (repo_loop / "eidos").symlink_to(repo_loop / "eidos")

    for target in (repo_loop / "eidos", repo_loop):
        rep_loop = validator.validate_directory(target)
        assert not rep_loop.is_clean
        assert any("symbolic link" in msg.lower() for msgs in rep_loop.schema_errors.values() for msg in msgs)
        rep_loop_explicit = validator.validate_directory(target, repo_config=EidosConfig())
        assert not rep_loop_explicit.is_clean
        assert any("symbolic link" in msg.lower() for msgs in rep_loop_explicit.schema_errors.values() for msg in msgs)

    # 7. Broken symlink at repo/eidos -> nonexistent (both repo/eidos and repo root) fails closed
    repo_broken = tmp_path / "repo_broken"
    (repo_broken / ".git").mkdir(parents=True)
    (repo_broken / "eidos").symlink_to(tmp_path / "does_not_exist")
    for target in (repo_broken / "eidos", repo_broken):
        rep_brk = validator.validate_directory(target)
        assert not rep_brk.is_clean
        assert any("symbolic link" in msg.lower() for msgs in rep_brk.schema_errors.values() for msg in msgs)

    # 8. External symlink in non-git repo pointing to directory where spec_root == resolved_repo_root fails closed
    outside_flat = tmp_path / "outside_flat"
    (outside_flat / "src").mkdir(parents=True)
    _write(outside_flat / "system.adoc", sys_adoc)
    repo_nogit_ext = tmp_path / "repo_nogit_ext"
    repo_nogit_ext.mkdir()
    (repo_nogit_ext / "eidos").symlink_to(outside_flat, target_is_directory=True)
    rep_flat_ext = validator.validate_directory(repo_nogit_ext / "eidos")
    assert not rep_flat_ext.is_clean
    assert any("symbolic link" in msg.lower() for msgs in rep_flat_ext.schema_errors.values() for msg in msgs)

    # 9. Valid symlinked git repo root nested inside an outer .git directory still passes cleanly
    outer_git = tmp_path / "outer_git"
    (outer_git / ".git").mkdir(parents=True)
    nested_real_git = outer_git / "nested_real_git"
    (nested_real_git / ".git").mkdir(parents=True)
    _write(nested_real_git / "eidos" / "system.adoc", sys_adoc)
    _write(nested_real_git / "eidos" / "eidos.yaml", "version: 1\n")
    nested_sym_git = outer_git / "nested_sym_git"
    nested_sym_git.symlink_to(nested_real_git, target_is_directory=True)
    for target in (nested_sym_git, nested_sym_git / "eidos"):
        rep_nested = validator.validate_directory(target)
        assert rep_nested.schema_errors == {}, f"Unexpected errors for {target}: {rep_nested.schema_errors}"
        assert rep_nested.is_clean


# ---------------------------------------------------------------------------
# Finding 6: Avro .avdl decimal(p, s) and union { ... } messages
# ---------------------------------------------------------------------------


def test_finding_06_avro_avdl_decimal_and_union_messages(tmp_path: Path) -> None:
    """Finding 6: .avdl message extraction handles decimal(p, s) and union { ... } in return types and parameters."""
    avdl_file = _write(
        tmp_path / "ledger.avdl",
        '@namespace("com.acme.ledger")\n'
        "protocol LedgerProtocol {\n"
        '  import idl "common.avdl";\n'
        "  enum Status { OPEN, CLOSED } = OPEN;\n"
        "  fixed Hash16(16);\n"
        "  record Invoice {\n"
        "    string invoiceId;\n"
        "    decimal(10, 2) balance;\n"
        "  }\n"
        "  error LedgerFault {\n"
        "    string reason;\n"
        "  }\n\n"
        "  decimal(10, 2) getTotal(string invoiceId);\n"
        "  union { null, Invoice } findInvoice(string invoiceId);\n"
        "  void recordCharge(string invoiceId, decimal(10, 2) amount) oneway;\n"
        "  array<decimal(10, 2)> listTotals(map<decimal(10, 2)> weights, union { null, string } tag = null) throws LedgerFault;\n"
        "  union {\n"
        "    null,\n"
        "    decimal(10, 2)\n"
        "  } `getBalance`(string invoiceId);\n"
        "}\n",
    )

    # Full documentation -> zero drift
    doc_ok = _make_contract_doc(
        tmp_path,
        "CTR-AVDL-F6-OK",
        "avro",
        "ledger.avdl",
        "= Ledger IDL\n\n== Protocol\n"
        "Defines `LedgerProtocol`, `Status`, `Hash16`, `Invoice`, `LedgerFault`.\n"
        "Messages: `getTotal`, `findInvoice`, `recordCharge`, `listTotals`, `getBalance`.\n",
    )
    rep_ok = ValidationReport()
    verify_avro_contract(doc_ok, avdl_file, rep_ok)
    assert rep_ok.broken_references == []

    # Omitting the 5 complex messages MUST report all 5 as undocumented (and must NOT report `fixed`/`import`/`OPEN`)
    doc_miss = _make_contract_doc(
        tmp_path,
        "CTR-AVDL-F6-MISS",
        "avro",
        "ledger.avdl",
        "= Ledger IDL\n\n== Protocol\nDefines `LedgerProtocol`, `Status`, `Hash16`, `Invoice`, `LedgerFault`.\n",
    )
    rep_miss = ValidationReport()
    verify_avro_contract(doc_miss, avdl_file, rep_miss)
    for msg in ("getTotal", "findInvoice", "recordCharge", "listTotals", "getBalance"):
        assert any(f"'{msg}'" in e and "not documented" in e for e in rep_miss.broken_references), (
            f"Expected missing Avro message '{msg}', got: {rep_miss.broken_references}"
        )
    assert not any("Hash16" in e or "common" in e or "OPEN" in e for e in rep_miss.broken_references)


# ---------------------------------------------------------------------------
# Finding 7: SQL DDL colliding table names across schemas
# ---------------------------------------------------------------------------


def test_finding_07_sql_ddl_colliding_table_names_across_schemas_not_masked(tmp_path: Path) -> None:
    """Finding 7: SQL DDL omits colliding suffix aliases so prose mentions cannot mask undocumented tables."""
    # 1. Two schemas with identical base name (case-insensitively) + one unique table
    sql_file = _write(
        tmp_path / "multi_schema.sql",
        "CREATE TABLE billing.Event_Ledger (id INT);\n"
        "CREATE TABLE audit.event_ledger (id INT);\n"
        "CREATE TABLE analytics.revenue_summary (id INT);\n"
        "CREATE TABLE prod.billing.payments (id INT);\n"
        "CREATE TABLE staging.billing.payments (id INT);\n",
    )

    # Doc documents billing.Event_Ledger, prod.billing.payments, revenue_summary (unique alias OK!)
    # AND casually mentions unqualified `event_ledger` and `billing.payments` in prose!
    doc_masked = _make_contract_doc(
        tmp_path,
        "CTR-SQL-F7-MASK",
        "sql_ddl",
        "multi_schema.sql",
        "= Multi Schema\n\n== Tables\n"
        "Each `event_ledger` row is stored in `billing.Event_Ledger`. "
        "All `billing.payments` records land in `prod.billing.payments` and roll up into `revenue_summary`.\n",
    )
    rep_masked = ValidationReport()
    verify_sql_ddl_contract(doc_masked, sql_file, rep_masked)
    assert any("audit.event_ledger" in e and "not documented" in e for e in rep_masked.broken_references)
    assert any("staging.billing.payments" in e and "not documented" in e for e in rep_masked.broken_references)
    assert not any("billing.Event_Ledger" in e for e in rep_masked.broken_references)
    assert not any("prod.billing.payments" in e for e in rep_masked.broken_references)
    assert not any("revenue_summary" in e for e in rep_masked.broken_references)

    # 2. Unqualified table colliding with schema-qualified table of the same name
    sql_unqual = _write(
        tmp_path / "unqual_collide.sql",
        "CREATE TABLE event_ledger (id INT);\nCREATE TABLE audit.event_ledger (id INT);\n",
    )
    doc_unqual = _make_contract_doc(
        tmp_path,
        "CTR-SQL-F7-UNQUAL",
        "sql_ddl",
        "unqual_collide.sql",
        "= Ledger\n\n== Tables\n|===\n| Table\n| `event_ledger`\n|===\n",
    )
    rep_unqual = ValidationReport()
    verify_sql_ddl_contract(doc_unqual, sql_unqual, rep_unqual)
    assert any("audit.event_ledger" in e and "not documented" in e for e in rep_unqual.broken_references)
    assert not any("'event_ledger'" in e for e in rep_unqual.broken_references)

    # 3. Duplicate CREATE OR REPLACE of the same qualified object across files still allows its unique alias
    mig_dir = tmp_path / "migrations"
    _write(mig_dir / "01_init.sql", "CREATE VIEW analytics.daily_totals AS SELECT 1;\n")
    _write(mig_dir / "02_replace.sql", "CREATE OR REPLACE VIEW ANALYTICS.DAILY_TOTALS AS SELECT 2;\n")
    doc_dup = _make_contract_doc(
        tmp_path,
        "CTR-SQL-F7-DUP",
        "sql_ddl",
        "migrations",
        "= Analytics\n\n== Views\nExposes `daily_totals`.\n",
    )
    rep_dup = ValidationReport()
    verify_sql_ddl_contract(doc_dup, mig_dir, rep_dup)
    assert rep_dup.broken_references == []


# ---------------------------------------------------------------------------
# Finding 10: TS generic `type:`, C# internal/protected, JVM non-public ifaces, Kotlin multiline expr bodies
# ---------------------------------------------------------------------------


def test_finding_10_source_interface_generics_cs_modifiers_jvm_visibility_kotlin_multiline(tmp_path: Path) -> None:
    """Finding 10: Fixes TS multiline generic constraints, C# internal/protected helpers, JVM non-public ifaces, Kotlin multiline exprs."""
    # 1. TypeScript multiline generic constraint with `type:` and `const:` properties
    ts_file = _write(
        tmp_path / "event_bus.ts",
        "export interface EventBus<\n"
        "  T extends {\n"
        "    type: string;\n"
        "    const: number;\n"
        "  } = {\n"
        "    type: string;\n"
        "    const: number;\n"
        "  }\n"
        "> {\n"
        "  publish(event: T): Promise<void>;\n"
        "  subscribe(handler: (e: T) => void): () => void;\n"
        "}\n\n"
        "export type Dispatcher<\n"
        "  E extends {\n"
        "    type: string;\n"
        "  }\n"
        "> = {\n"
        "  dispatch(evt: E): void;\n"
        "};\n",
    )
    doc_ts_miss = _make_contract_doc(
        tmp_path,
        "CTR-TS-F10-MISS",
        "code_interface",
        "event_bus.ts",
        "= Event Bus\n\n== Interface\n`EventBus` and `Dispatcher`.\n",
    )
    rep_ts_miss = ValidationReport()
    verify_code_interface_contract(doc_ts_miss, ts_file, rep_ts_miss)
    for meth in ("publish", "subscribe", "dispatch"):
        assert any(f"'{meth}'" in e and "not documented" in e for e in rep_ts_miss.broken_references)

    doc_ts_ok = _make_contract_doc(
        tmp_path,
        "CTR-TS-F10-OK",
        "code_interface",
        "event_bus.ts",
        "= Event Bus\n\n== Interface\n`EventBus`: `publish`, `subscribe`. `Dispatcher`: `dispatch`.\n",
    )
    rep_ts_ok = ValidationReport()
    verify_code_interface_contract(doc_ts_ok, ts_file, rep_ts_ok)
    assert rep_ts_ok.broken_references == []

    # 2. C# internal / protected / protected internal / private protected interface helper methods excluded
    cs_file = _write(
        tmp_path / "IOrderGateway.cs",
        "public interface IOrderGateway {\n"
        "    Task SubmitAsync(string id);\n"
        "    internal void LogInternal(string msg) { }\n"
        "    protected void OnValidate(string id) { }\n"
        "    protected internal string BuildTrace(string id) => id.Trim();\n"
        "    private protected bool IsRetryable(int code) => code == 429;\n"
        "    public Task CancelAsync(string id);\n"
        "}\n",
    )
    doc_cs_ok = _make_contract_doc(
        tmp_path,
        "CTR-CS-F10-OK",
        "code_interface",
        "IOrderGateway.cs",
        "= Order Gateway\n\n== Interface\n`IOrderGateway`: `SubmitAsync`, `CancelAsync`.\n",
    )
    rep_cs_ok = ValidationReport()
    verify_code_interface_contract(doc_cs_ok, cs_file, rep_cs_ok)
    assert rep_cs_ok.broken_references == []

    doc_cs_miss = _make_contract_doc(
        tmp_path,
        "CTR-CS-F10-MISS",
        "code_interface",
        "IOrderGateway.cs",
        "= Order Gateway\n\n== Interface\n`IOrderGateway`: `SubmitAsync`.\n",
    )
    rep_cs_miss = ValidationReport()
    verify_code_interface_contract(doc_cs_miss, cs_file, rep_cs_miss)
    assert any("CancelAsync" in e and "not documented" in e for e in rep_cs_miss.broken_references)
    for helper in ("LogInternal", "OnValidate", "BuildTrace", "IsRetryable"):
        assert not any(helper in e for e in rep_cs_miss.broken_references)

    # 3. Java & Kotlin private/internal/protected interfaces excluded; public interfaces kept (even after `import ...internal...`)
    java_file = _write(
        tmp_path / "LedgerApi.java",
        "import com.example.internal.Helper;\n\n"
        "public interface LedgerApi {\n"
        "    void postEntry(String id);\n"
        "}\n"
        "private interface SecretJavaApi {\n"
        "    void hiddenOp();\n"
        "}\n"
        "protected static interface ProtectedJavaApi {\n"
        "    void subOp();\n"
        "}\n"
        "public @interface Audited {\n"
        "    String value();\n"
        "}\n",
    )
    doc_java_ok = _make_contract_doc(
        tmp_path,
        "CTR-JAVA-F10-OK",
        "code_interface",
        "LedgerApi.java",
        "= Ledger API\n\n== Interface\n`LedgerApi`: `postEntry`.\n",
    )
    rep_java_ok = ValidationReport()
    verify_code_interface_contract(doc_java_ok, java_file, rep_java_ok)
    assert rep_java_ok.broken_references == []

    # 4. Kotlin non-public interfaces AND multiline expression-body functions (private & public)
    kt_file = _write(
        tmp_path / "RetryGateway.kt",
        "import com.example.internal.Config\n\n"
        "private interface HiddenKotlinApi {\n"
        "    fun hiddenCall(): Unit\n"
        "}\n\n"
        "internal sealed interface InternalState {\n"
        "    fun internalStep(): Unit\n"
        "}\n\n"
        "interface RetryGateway {\n"
        "    fun charge(amount: Long): Receipt\n"
        "    private fun computeRetry(): Int =\n"
        "        baseRetry()\n"
        "            .coerceAtLeast(1)\n"
        "            .coerceAtMost(5)\n"
        "    fun defaultDelay(): Long =\n"
        "        items.map { it.ms }\n"
        "            .firstOrNull()\n"
        "            ?: fallbackDelay()\n"
        "    private fun pickBranch(flag: Boolean): Int =\n"
        "        if (flag)\n"
        "            firstBranch()\n"
        "        else\n"
        "            secondBranch()\n"
        "    private fun computeSum(): Int =\n"
        "        items.sumOf { it.cost }\n"
        "            + baseFee()\n"
        "    suspend fun refund(id: String): Boolean\n"
        "}\n",
    )
    doc_kt_ok = _make_contract_doc(
        tmp_path,
        "CTR-KT-F10-OK",
        "code_interface",
        "RetryGateway.kt",
        "= Retry Gateway\n\n== Interface\n`RetryGateway`: `charge`, `defaultDelay`, `refund`.\n",
    )
    rep_kt_ok = ValidationReport()
    verify_code_interface_contract(doc_kt_ok, kt_file, rep_kt_ok)
    assert rep_kt_ok.broken_references == []

    doc_kt_miss = _make_contract_doc(
        tmp_path,
        "CTR-KT-F10-MISS",
        "code_interface",
        "RetryGateway.kt",
        "= Retry Gateway\n\n== Interface\n`RetryGateway`: `charge`.\n",
    )
    rep_kt_miss = ValidationReport()
    verify_code_interface_contract(doc_kt_miss, kt_file, rep_kt_miss)
    assert any("defaultDelay" in e and "not documented" in e for e in rep_kt_miss.broken_references)
    assert any("refund" in e and "not documented" in e for e in rep_kt_miss.broken_references)
    for leaked in (
        "HiddenKotlinApi",
        "hiddenCall",
        "InternalState",
        "internalStep",
        "computeRetry",
        "baseRetry",
        "coerceAtLeast",
        "coerceAtMost",
        "firstOrNull",
        "fallbackDelay",
        "pickBranch",
        "firstBranch",
        "secondBranch",
        "computeSum",
        "baseFee",
    ):
        assert not any(leaked in e for e in rep_kt_miss.broken_references), (
            f"Unexpected leaked Kotlin symbol '{leaked}' in {rep_kt_miss.broken_references}"
        )


# ---------------------------------------------------------------------------
# Finding 11: Click sibling click.Group(...) ctors & local hidden=True commands
# ---------------------------------------------------------------------------


def test_finding_11_click_sibling_group_ctor_and_local_hidden_commands(tmp_path: Path) -> None:
    """Finding 11: Sibling click.Group(...) constructors are resolved and local hidden=True Click cmds/groups are skipped."""
    repo = tmp_path / "click_f11_repo"
    (repo / ".git").mkdir(parents=True)
    cli_dir = repo / "src" / "app" / "cli"

    admin_py = _write(
        cli_dir / "admin.py",
        "import click\n\n"
        'admin = click.Group(name="admin-ops")\n\n'
        '@admin.command(name="reset-db")\n'
        "def reset_db():\n"
        "    pass\n\n"
        "@admin.group()\n"
        "def users():\n"
        "    pass\n\n"
        "@users.command()\n"
        "def promote():\n"
        "    pass\n",
    )
    tools_py = _write(
        cli_dir / "tools.py",
        "from click import Group\n\n"
        "class OrderedGroup(Group):\n"
        "    pass\n\n"
        'tools: Group = Group(name="ops-tools")\n\n'
        "@tools.command()\n"
        "def inspect_cache():\n"
        "    pass\n\n"
        'custom_grp = OrderedGroup(name="custom-ops")\n\n'
        "@custom_grp.command()\n"
        "def prune_logs():\n"
        "    pass\n\n"
        'secret_sib = Group(name="secret-sib", hidden=True)\n',
    )
    main_py = _write(
        cli_dir / "main.py",
        "import click\n"
        "from .admin import admin\n"
        "from .tools import tools, custom_grp, secret_sib\n\n"
        "@click.group()\n"
        "def cli():\n"
        "    pass\n\n"
        "@click.command()\n"
        "def deploy():\n"
        "    pass\n\n"
        "@click.command(hidden=True)\n"
        "def secret_cmd():\n"
        "    pass\n\n"
        "@click.group(hidden=True)\n"
        "def secret_grp():\n"
        "    pass\n\n"
        "@secret_grp.command()\n"
        "def secret_sub():\n"
        "    pass\n\n"
        "@click.command()\n"
        "def attached_to_hidden():\n"
        "    pass\n\n"
        "secret_grp.add_command(attached_to_hidden)\n"
        'hidden_ctor_grp = click.Group(name="hidden-ctor-grp", hidden=True)\n'
        'hidden_ctor_cmd = click.Command(name="hidden-ctor-cmd", hidden=True)\n\n'
        "cli.add_command(deploy)\n"
        "cli.add_command(admin)\n"
        "cli.add_command(tools)\n"
        "cli.add_command(custom_grp)\n"
        "cli.add_command(secret_sib)\n"
        "cli.add_command(secret_cmd)\n"
        'cli.add_command(secret_cmd, name="renamed-secret")\n'
        "cli.add_command(secret_grp)\n"
        "cli.add_command(hidden_ctor_grp)\n"
        "cli.add_command(hidden_ctor_cmd)\n",
    )

    ok_body = (
        "= App CLI\n\n== Commands\n\n"
        "=== `app deploy`\nDeploy app.\n\n"
        "=== `app admin-ops`\nAdmin operations.\n\n"
        "* **Sub-commands**:\n"
        "  - `app admin-ops reset-db` — Reset database\n"
        "  - `app admin-ops users promote` — Promote user\n\n"
        "=== `app ops-tools`\nOps tools.\n\n"
        "* **Sub-commands**:\n"
        "  - `app ops-tools inspect-cache` — Inspect cache\n\n"
        "=== `app custom-ops`\nCustom ops.\n\n"
        "* **Sub-commands**:\n"
        "  - `app custom-ops prune-logs` — Prune logs\n"
    )

    cmds, subs, nested, _c_pos, _s_pos, consumed, _roots = _extract_python_cli_model(main_py, ok_body)
    assert cmds == {"deploy", "admin-ops", "ops-tools", "custom-ops"}
    assert "reset-db" in subs["admin-ops"]
    assert "users" in subs["admin-ops"]
    assert nested[("admin-ops", "users")] == {"promote"}
    assert subs["ops-tools"] == {"inspect-cache"}
    assert subs["custom-ops"] == {"prune-logs"}
    assert {admin_py.resolve(), tools_py.resolve()}.issubset(consumed)

    for hidden_name in (
        "secret-sib",
        "secret-cmd",
        "renamed-secret",
        "secret-grp",
        "secret-sub",
        "attached-to-hidden",
        "hidden-ctor-grp",
        "hidden-ctor-cmd",
    ):
        assert hidden_name not in cmds
        assert hidden_name not in subs

    all_files = [admin_py, main_py, tools_py]
    doc_ok = _make_contract_doc(repo / "eidos", "CTR-CLICK-F11-OK", "cli_args", "src/app/cli", ok_body)
    rep_multi = ValidationReport()
    verify_cli_contract_commands_multi(doc_ok, all_files, rep_multi)
    assert rep_multi.broken_references == []

    rep_single = ValidationReport()
    verify_cli_contract_commands(doc_ok, main_py, rep_single)
    assert rep_single.broken_references == []

    # Omitting `reset-db` and `inspect-cache` under Sub-commands MUST trigger forward drift
    doc_miss = _make_contract_doc(
        repo / "eidos",
        "CTR-CLICK-F11-MISS",
        "cli_args",
        "src/app/cli",
        "= App CLI\n\n== Commands\n\n"
        "=== `app deploy`\nDeploy app.\n\n"
        "=== `app admin-ops`\nAdmin ops.\n\n"
        "* **Sub-commands**:\n"
        "  - `app admin-ops users promote` — Promote user\n\n"
        "=== `app ops-tools`\nOps tools.\n\n"
        "* **Sub-commands**:\n"
        "  - `app ops-tools ghost-tool` — Phantom subcommand\n",
    )
    rep_miss = ValidationReport()
    verify_cli_contract_commands_multi(doc_miss, all_files, rep_miss)
    assert any("reset-db" in e and "not documented" in e for e in rep_miss.broken_references)
    assert any("inspect-cache" in e and "not documented" in e for e in rep_miss.broken_references)
    assert any("ghost-tool" in e and "does not exist" in e for e in rep_miss.broken_references)
    assert not any("secret" in e or "hidden" in e or "attached" in e for e in rep_miss.broken_references)
