"""Verify machine-readable CLI --json output for AI agents."""

import orjson
from typer.testing import CliRunner

from eidos.cli.main import app

runner = CliRunner()


def test_cli_validate_json_output(tmp_path):
    """Verify 'eidos validate --json' outputs compact JSON (omitting passing documents and listing only failing ones)."""
    result = runner.invoke(app, ["validate", "eidos", "--json"])
    assert result.exit_code == 0
    data = orjson.loads(result.stdout)
    assert data["is_clean"] is True
    assert data["total_docs"] >= 60
    assert data["valid_docs"] == data["total_docs"]
    assert len(data["broken_references"]) == 0
    assert data["documents"] == []

    # Invalid spec is surfaced in data["documents"]
    bad_dir = tmp_path / "eidos"
    bad_dir.mkdir()
    (bad_dir / "system.adoc").write_text(
        "---\ntype: product/system\nid: INVALID_ID\ntitle: Bad\nstatus: active\nversion: 1.0.0\n---\n= Bad\n",
        encoding="utf-8",
    )
    bad_res = runner.invoke(app, ["validate", str(bad_dir), "--json"])
    assert bad_res.exit_code == 1
    bad_data = orjson.loads(bad_res.output)
    assert bad_data["is_clean"] is False
    assert len(bad_data["documents"]) == 1
    assert bad_data["documents"][0]["id"] == "INVALID_ID"
    assert bad_data["documents"][0]["is_valid"] is False


def test_cli_drift_json_output():
    """Verify 'eidos drift --uncommitted --json' outputs structured JSON."""
    result = runner.invoke(app, ["drift", "--uncommitted", "--json"])
    assert result.exit_code == 0
    data = orjson.loads(result.stdout)
    assert "drift_detected" in data
    assert "workflow_mode" in data
    assert "valid_specs" in data
    assert "total_specs" in data
    assert isinstance(data["ready_to_apply_deltas"], list)
    assert isinstance(data["untouched_consumers"], list)
    assert isinstance(data["affected_memories"], list)
    assert isinstance(data["code_files"], list)


def test_drift_remediation_includes_schema_and_broken_reference_bullets():
    """Verify build_drift_remediation surfaces itemized schema_errors and broken_references bullets."""
    from eidos.core.spec.validator import ValidationReport
    from eidos.vcs.diff import ChangedFilesClassification
    from eidos.vcs.report import build_drift_remediation

    val_report = ValidationReport(
        schema_errors={"eidos/system.adoc": ["'title' is a required property"]},
        broken_references=["eidos/domains/d/domain.adoc references missing 'PER-MISSING'"],
        documents=[],
    )
    rem = build_drift_remediation(
        base_direct_drift=False,
        unmapped_drift=False,
        design_drift=False,
        uncovered_delta_drift=False,
        classification=ChangedFilesClassification(),
        structural_code_files=[],
        comp_mappings=[],
        uncovered_direct_components=[],
        uncovered_components=[],
        uncovered_unmapped_code=[],
        uncovered_design=[],
        trivial_records=[],
        validation_report=val_report,
        uncovered_invariants=[],
        orphan_invariants=[],
    )
    assert any("eidos/system.adoc: 'title' is a required property" in r for r in rem)
    assert any("Broken reference: eidos/domains/d/domain.adoc references missing 'PER-MISSING'" in r for r in rem)


def test_cli_context_json_output():
    """Verify 'eidos context -f src/eidos/cli/main.py --json' outputs valid JSON."""
    result = runner.invoke(app, ["context", "-f", "src/eidos/cli/main.py", "--json"])
    assert result.exit_code == 0
    data = orjson.loads(result.output)
    assert "components" in data
    assert "contracts" in data
    assert any(c["id"] == "CNT-EIDOS-CLI" for c in data["components"])


def test_cli_index_status_json_output():
    """Verify 'eidos index status --json' outputs structured JSON with AST telemetry."""
    result = runner.invoke(app, ["index", "status", "--json"])
    assert result.exit_code == 0
    data = orjson.loads(result.output)
    assert "db_path" in data
    assert "schema_version" in data
    assert "total_entities" in data
    assert "total_edges" in data
    assert "total_symbols" in data
    assert "total_indexed_files" in data
    assert "ast" in data
    ast = data["ast"]
    assert "engine" in ast
    assert "engine_class" in ast
    assert "classes" in ast
    assert "functions" in ast
    assert "methods" in ast
    assert "test_bindings" in ast
    assert "symbols_by_kind" in ast
    assert "test_invariant_assertions" in ast
    assert "tested_invariants" in ast


def test_cli_index_blast_radius_json_output():
    """Verify 'eidos index blast-radius <entity> --depth <n> --json' outputs structured JSON."""
    result = runner.invoke(app, ["index", "blast-radius", "CNT-EIDOS-CORE", "--depth", "1", "--json"])
    assert result.exit_code == 0
    data = orjson.loads(result.output)
    assert data["entity_id"] == "CNT-EIDOS-CORE"
    assert data["depth"] == 1
    assert data["count"] > 0
    assert isinstance(data["neighbors"], list)
    assert any(n["id"] == "CNT-EIDOS-CORE" for n in data["neighbors"])


_TYPER_29_TYPE_MAP: dict[str, str] = {
    "bool": "BOOL",
    "int": "INT",
    "str": "STRING",
    "list[str]": "STRING",
    "Path": "<typer.models.TyperPath object>",
}


def _param_type_str(param) -> str:
    """Return canonical parameter type string across Typer <0.29 (Click ParamType) and >=0.29 (bare_type)."""
    if hasattr(param, "type"):
        return str(param.type)
    bare = param.bare_type()
    return _TYPER_29_TYPE_MAP.get(bare, bare)


def _walk_command_tree(cmd, path: list[str]) -> list[dict]:
    """Flatten a click/Typer command tree into JSON-friendly rows, preserving command registration order."""
    import re

    def norm(value):
        if isinstance(value, str):
            return re.sub(r" at 0x[0-9a-f]+", "", value)
        if value is None or isinstance(value, bool | int | float):
            return value
        if isinstance(value, list | tuple):
            return [norm(v) for v in value]
        if type(value).__name__ == "DefaultPlaceholder":
            return norm(value.value)
        return re.sub(r" at 0x[0-9a-f]+", "", str(value))

    params = [
        {
            "name": p.name,
            "opts": list(p.opts),
            "secondary": list(p.secondary_opts),
            "kind": type(p).__name__,
            "required": p.required,
            "default": str(p.default),
            "help": getattr(p, "help", None),
            "panel": getattr(p, "rich_help_panel", None),
            "envvar": str(getattr(p, "envvar", None)),
            "type": _param_type_str(p),
        }
        for p in cmd.params
    ]
    subs = getattr(cmd, "commands", None) or {}
    rows = [
        {
            "order": list(subs),
            "path": path,
            "help": cmd.help,
            "hidden": cmd.hidden,
            "panel": getattr(cmd, "rich_help_panel", None),
            "params": params,
        }
    ]
    for name, sub in subs.items():
        rows += _walk_command_tree(sub, [*path, name])
    return orjson.loads(orjson.dumps(rows, default=norm))


def test_cli_command_tree_unchanged():
    """DLT-2026-038: the recursive Typer command tree (names, order, options, help panels) matches the pre-split snapshot."""
    import re
    from pathlib import Path

    import typer

    snapshot = orjson.loads((Path(__file__).parent / "fixtures" / "cli_command_tree.json").read_text(encoding="utf-8"))
    current = _walk_command_tree(typer.main.get_command(app), [])
    normalized = orjson.loads(re.sub(r" at 0x[0-9a-f]+", "", orjson.dumps(current).decode("utf-8")))
    assert normalized == snapshot


def test_cli_contract_json_and_create_flags(tmp_path):
    """DLT-2026-077, DLT-2026-092 & INV-SPEC-CREATE-DESIGN-SYSTEM-FLAG: verify CTR-EIDOS-CLI JSON output flags and blueprint creation."""
    eidos_dir = tmp_path / "eidos"

    # 1. Create container, client, contract, and delta blueprints
    res_cnt = runner.invoke(
        app,
        ["spec", "create", "container", "CNT-API", "--title", "API Service", "--path", str(eidos_dir)],
    )
    assert res_cnt.exit_code == 0

    res_clt = runner.invoke(
        app,
        [
            "spec",
            "create",
            "client",
            "CLT-MOBILE",
            "--title",
            "Mobile Client",
            "--path",
            str(eidos_dir),
        ],
    )
    assert res_clt.exit_code == 0
    clt_content = (eidos_dir / "design" / "clients" / "mobile" / "client.adoc").read_text(encoding="utf-8")

    # Optional --design-system (-d) targets a specific DS-* for ui-component and client (and rejects blank values)
    ds_eidos = tmp_path / "ds_eidos"
    res_ds_admin = runner.invoke(
        app,
        ["spec", "create", "design-system", "DS-ADMIN", "--title", "Admin Design System", "--path", str(ds_eidos)],
    )
    assert res_ds_admin.exit_code == 0, res_ds_admin.stdout

    res_ds_store = runner.invoke(
        app,
        ["spec", "create", "design-system", "DS-STORE", "--title", "Store Design System", "--path", str(ds_eidos)],
    )
    assert res_ds_store.exit_code == 0, res_ds_store.stdout

    res_uic = runner.invoke(
        app,
        [
            "spec",
            "create",
            "ui-component",
            "UIC-CART-DRAWER",
            "--title",
            "Cart Drawer",
            "--design-system",
            "DS-STORE",
            "--path",
            str(ds_eidos),
        ],
    )
    assert res_uic.exit_code == 0, res_uic.stdout
    uic_file = ds_eidos / "design" / "systems" / "store" / "components" / "cart-drawer.adoc"
    assert uic_file.is_file()
    assert "design_system: DS-STORE" in uic_file.read_text(encoding="utf-8")

    res_clt_ds = runner.invoke(
        app,
        [
            "spec",
            "create",
            "client",
            "CLT-STOREFRONT",
            "--title",
            "Storefront Web",
            "-d",
            "DS-STORE",
            "--path",
            str(ds_eidos),
        ],
    )
    assert res_clt_ds.exit_code == 0, res_clt_ds.stdout
    clt_ds_file = ds_eidos / "design" / "clients" / "storefront" / "client.adoc"
    assert "design_system: DS-STORE" in clt_ds_file.read_text(encoding="utf-8")

    for invalid_ds in ("   ", "DS-", "../..", "../../system.adoc", "DS-FOO BAR"):
        res_bad_ds = runner.invoke(
            app,
            [
                "spec",
                "create",
                "ui-component",
                "UIC-BAD-DS",
                "--title",
                "Bad DS",
                "--design-system",
                invalid_ds,
                "--path",
                str(ds_eidos),
            ],
        )
        assert res_bad_ds.exit_code == 1, (invalid_ds, res_bad_ds.stdout)
    # No traversal or orphan directories created on disk by invalid --design-system values
    assert not (ds_eidos / "design" / "components").exists()
    assert not (ds_eidos / "design" / "systems" / "components").exists()
    assert not (ds_eidos / "design" / "systems" / "foo bar").exists()

    # Blank --design-system is ignored on non-ui-component/non-client design types (consistent with --client)
    res_flow_ign = runner.invoke(
        app,
        [
            "spec",
            "create",
            "flow",
            "FLOW-CHECKOUT",
            "--title",
            "Checkout Flow",
            "--design-system",
            "   ",
            "--path",
            str(ds_eidos),
        ],
    )
    assert res_flow_ign.exit_code == 0, res_flow_ign.stdout
    assert "design_system: DS-API" in clt_content

    res_ctr = runner.invoke(
        app,
        [
            "spec",
            "create",
            "contract",
            "CTR-OPENAPI",
            "--title",
            "OpenAPI Spec",
            "--path",
            str(eidos_dir),
        ],
    )
    assert res_ctr.exit_code == 0
    ctr_content = (eidos_dir / "architecture" / "contracts" / "openapi.adoc").read_text(encoding="utf-8")
    assert "container: CNT-API" in ctr_content

    res_dlt = runner.invoke(
        app,
        [
            "delta",
            "create",
            "DLT-2026-901",
            "--title",
            "Branch Test Delta",
            "--path",
            str(eidos_dir),
        ],
    )
    assert res_dlt.exit_code == 0
    dlt_files = list((eidos_dir / "deltas").glob("dlt-2026-901-branch-test-*.adoc"))
    assert len(dlt_files) == 1
    dlt_content = dlt_files[0].read_text(encoding="utf-8")
    assert "status: proposed" in dlt_content

    # 2. spec list --json (excludes delta/mutation per DLT-2026-092 disjoint boundary)
    res_spec_list = runner.invoke(app, ["spec", "list", "--path", str(eidos_dir), "--json"])
    assert res_spec_list.exit_code == 0
    spec_data = orjson.loads(res_spec_list.stdout)
    assert spec_data["count"] == 3
    assert {s["id"] for s in spec_data["specs"]} == {"CNT-API", "CLT-MOBILE", "CTR-OPENAPI"}

    # 3. delta list --json
    res_delta_list = runner.invoke(app, ["delta", "list", "--path", str(eidos_dir), "--json"])
    assert res_delta_list.exit_code == 0
    delta_list_data = orjson.loads(res_delta_list.stdout)
    assert delta_list_data["count"] == 1
    assert delta_list_data["deltas"][0]["id"].startswith("DLT-2026-901-BRANCH-TEST-")
    assert delta_list_data["deltas"][0]["status"] == "proposed"

    # 4. delta status <ID> <STATUS> --json and dashboard --json
    res_set_status = runner.invoke(
        app,
        ["delta", "status", "DLT-2026-901", "in_review", "--path", str(eidos_dir), "--json"],
    )
    assert res_set_status.exit_code == 0
    set_status_data = orjson.loads(res_set_status.stdout)
    assert set_status_data["success"] is True
    assert set_status_data["status"] == "in_review"

    res_status_dash = runner.invoke(app, ["delta", "status", "--path", str(eidos_dir), "--json"])
    assert res_status_dash.exit_code == 0
    dash_data = orjson.loads(res_status_dash.stdout)
    assert dash_data["active_count"] == 1
    assert len(dash_data["by_status"]["in_review"]) == 1

    # 5. index search --json
    import eidos.core.index.graph.graph_index as gi

    try:
        runner.invoke(app, ["index", "sync", "--path", str(eidos_dir)])
        res_search = runner.invoke(app, ["index", "search", "OpenAPI", "--path", str(eidos_dir), "--json"])
        assert res_search.exit_code == 0
        search_data = orjson.loads(res_search.stdout)
        assert search_data["query"] == "OpenAPI"
        assert search_data["count"] >= 1
        assert any(r["id"] == "CTR-OPENAPI" for r in search_data["results"])

        # 6. 1-arg delta status lookup (--json)
        res_single_status = runner.invoke(app, ["delta", "status", "DLT-2026-901", "--path", str(eidos_dir), "--json"])
        assert res_single_status.exit_code == 0
        single_status_data = orjson.loads(res_single_status.stdout)
        assert single_status_data["id"].startswith("DLT-2026-901-BRANCH-TEST-")
        assert single_status_data["status"] == "in_review"
    finally:
        if gi._INDEX_INSTANCE is not None:
            gi._INDEX_INSTANCE.close()
            gi._INDEX_INSTANCE = None


def test_cli_error_exit_codes_and_negative_json_contracts(tmp_path):
    """Verify non-zero exit codes and valid JSON error payloads across CLI commands."""  # eidos:fixture
    eidos_dir = tmp_path / "eidos"
    (eidos_dir / "domains").mkdir(parents=True)
    # Create an invalid spec (missing required title/owner)
    (eidos_dir / "domains" / "bad.adoc").write_text(
        "---\ntype: product/domain\nid: INVALID-ID\n---\n= Bad Domain\n",
        encoding="utf-8",
    )

    # 1. validate --json on broken directory returns exit_code 1 and valid JSON with is_clean=False
    res_val = runner.invoke(app, ["validate", str(eidos_dir), "--json"])
    assert res_val.exit_code == 1
    val_data = orjson.loads(res_val.stdout)
    assert val_data["is_clean"] is False
    assert val_data["valid_docs"] == 0

    # 2. Removed --markdown / -m option on drift returns exit_code 2 (DLT-2026-181)
    res_removed_md = runner.invoke(app, ["drift", "--markdown", "out.md"])
    assert res_removed_md.exit_code == 2
    res_removed_m = runner.invoke(app, ["drift", "-m", "out.md"])
    assert res_removed_m.exit_code == 2

    # 3. drift --base invalid-ref --json returns exit_code 1 and JSON error payload
    res_drift_err = runner.invoke(app, ["drift", "--base", "nonexistent-git-ref-999999", "--json"])
    assert res_drift_err.exit_code == 1
    drift_err_data = orjson.loads(res_drift_err.stdout)
    assert "Cannot resolve base Git reference" in drift_err_data["error"]

    # 4. delta status / verify / apply on missing delta return exit_code 1 and JSON error payload
    res_dlt_status_err = runner.invoke(
        app, ["delta", "status", "DLT-2026-404", "in_review", "--path", str(eidos_dir), "--json"]
    )
    assert res_dlt_status_err.exit_code == 1
    assert orjson.loads(res_dlt_status_err.stdout)["success"] is False

    res_dlt_ver_err = runner.invoke(app, ["delta", "verify", "DLT-2026-404", "--path", str(eidos_dir), "--json"])
    assert res_dlt_ver_err.exit_code == 1
    assert orjson.loads(res_dlt_ver_err.stdout)["is_verified"] is False

    res_dlt_app_err = runner.invoke(app, ["delta", "apply", "DLT-2026-404", "--path", str(eidos_dir), "--json"])
    assert res_dlt_app_err.exit_code == 1
    assert orjson.loads(res_dlt_app_err.stdout)["success"] is False

    # 5. spec show / delete on missing entity return exit_code 1
    assert runner.invoke(app, ["spec", "show", "CNT-MISSING", "--path", str(eidos_dir)]).exit_code == 1
    assert runner.invoke(app, ["spec", "delete", "CNT-MISSING", "--force", "--path", str(eidos_dir)]).exit_code == 1

    # 6. doctor on broken workspace returns exit_code 1
    empty_ws = tmp_path / "empty_ws"
    empty_ws.mkdir()
    assert runner.invoke(app, ["doctor", "--path", str(empty_ws)]).exit_code == 1

    # 7. validate on missing directory (with and without --json) & non-JSON validation failure output
    missing_dir = tmp_path / "does_not_exist_eidos"
    assert runner.invoke(app, ["validate", str(missing_dir)]).exit_code == 1
    res_missing_json = runner.invoke(app, ["validate", str(missing_dir), "--json"])
    assert res_missing_json.exit_code == 1
    assert orjson.loads(res_missing_json.stdout)["is_clean"] is False
    # Add broken reference to eidos_dir and run non-JSON validate
    (eidos_dir / "domains" / "bad.adoc").write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-BROKEN-001\n"
        "title: Broken Cap\n"
        "domain: DOM-NONEXISTENT\n"
        "status: active\n"
        "---\n"
        "= Broken Cap\n",
        encoding="utf-8",
    )
    assert runner.invoke(app, ["validate", str(eidos_dir)]).exit_code == 1

    # 8. spec list on empty dir, spec create invalid type, spec delete referenced spec (blocked then --force)
    empty_eidos = tmp_path / "empty_eidos"
    empty_eidos.mkdir()
    res_empty_list = runner.invoke(app, ["spec", "list", "--path", str(empty_eidos)])
    assert res_empty_list.exit_code == 0
    assert "No specifications found" in res_empty_list.stdout

    assert (
        runner.invoke(
            app, ["spec", "create", "not_a_valid_type", "FOO-1", "-t", "Bad", "--path", str(empty_eidos)]
        ).exit_code
        == 1
    )

    ref_ws = tmp_path / "ref_ws" / "eidos"
    runner.invoke(app, ["spec", "create", "domain", "DOM-REF", "-t", "Ref Domain", "--path", str(ref_ws)])
    runner.invoke(
        app,
        ["spec", "create", "capability", "CAP-REF-001", "-t", "Ref Cap", "--path", str(ref_ws)],
    )
    # Deleting DOM-REF without --force is blocked because CAP-REF-001 references it
    res_del_blocked = runner.invoke(app, ["spec", "delete", "DOM-REF", "--path", str(ref_ws)])
    assert res_del_blocked.exit_code == 1
    assert "Referencing specifications" in res_del_blocked.stdout
    # Deleting DOM-REF with --force succeeds with warning
    res_del_forced = runner.invoke(app, ["spec", "delete", "DOM-REF", "--force", "--path", str(ref_ws)])
    assert res_del_forced.exit_code == 0
    assert "Warning:" in res_del_forced.stdout

    # 9. delta create invalid kind, non-JSON delta verify/audit/status/apply branches, and portal missing path
    assert (
        runner.invoke(
            app, ["delta", "create", "DLT-2026-990", "-t", "Bad Kind", "-k", "invalid_kind", "--path", str(ref_ws)]
        ).exit_code
        == 1
    )
    assert runner.invoke(app, ["delta", "verify", "DLT-404", "--path", str(ref_ws)]).exit_code == 1
    assert runner.invoke(app, ["delta", "audit", "DLT-404", "--path", str(ref_ws)]).exit_code == 1
    assert runner.invoke(app, ["delta", "status", "DLT-404", "--path", str(ref_ws)]).exit_code == 1
    assert runner.invoke(app, ["delta", "status", "DLT-404", "--path", str(ref_ws), "--json"]).exit_code == 1
    assert runner.invoke(app, ["delta", "status", "DLT-404", "in_review", "--path", str(ref_ws)]).exit_code == 1

    runner.invoke(app, ["delta", "create", "DLT-2026-991", "-t", "No Deletions Delta", "--path", str(ref_ws)])
    assert runner.invoke(app, ["delta", "status", "DLT-2026-991", "--path", str(ref_ws)]).exit_code == 0
    assert runner.invoke(app, ["delta", "show", "DLT-2026-991", "--path", str(ref_ws), "--json"]).exit_code == 0
    res_audit_nodel = runner.invoke(app, ["delta", "audit", "DLT-2026-991", "--path", str(ref_ws)])
    assert res_audit_nodel.exit_code == 0
    assert "No deletion or deprecation mutations found" in res_audit_nodel.stdout
    assert runner.invoke(app, ["delta", "verify", "DLT-2026-991", "--path", str(ref_ws)]).exit_code == 1

    # portal serve & build on missing directory return exit_code 1
    assert runner.invoke(app, ["portal", "serve", "--path", str(missing_dir)]).exit_code == 1
    assert runner.invoke(app, ["portal", "build", "--path", str(missing_dir)]).exit_code == 1

    # drift non-JSON error and --warn-only on invalid git ref
    assert runner.invoke(app, ["drift", "--base", "nonexistent-ref-999"]).exit_code == 1
    assert runner.invoke(app, ["drift", "--base", "nonexistent-ref-999", "--warn-only"]).exit_code == 0
