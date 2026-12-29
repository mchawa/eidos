"""Regression tests for Wave B contracts, SQL DDL, GFM Public Surface, OpenAPI/CLI parity, and boundary ratchets (B6, B7, B14, B15, B16)."""

from __future__ import annotations

from pathlib import Path

from eidos.core.index.graph.graph_index import get_architectural_index
from eidos.core.spec.boundary_validator import evaluate_import_boundaries
from eidos.core.spec.contracts.cli import verify_cli_contract_commands
from eidos.core.spec.contracts.dsl_parsers import parse_sql_ddl_declarations
from eidos.core.spec.contracts.parity import ContractParityValidator
from eidos.core.spec.contracts.schema import (
    iter_markdown_section_rows,
    split_markdown_table_cells,
    verify_sql_ddl_contract,
)
from eidos.core.spec.contracts.source_cli import verify_polyglot_cli_contract
from eidos.core.spec.models import SpecDocument, ValidationReport
from eidos.core.spec.validator import SpecValidator


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _make_contract_doc(tmp_path: Path, doc_id: str, protocol: str, spec_rel: str, body: str) -> SpecDocument:
    return SpecDocument(
        file_path=tmp_path / f"{doc_id.lower()}.md",
        doc_type="tech/contract",
        doc_id=doc_id,
        title=doc_id,
        frontmatter={
            "type": "tech/contract",
            "id": doc_id,
            "title": doc_id,
            "status": "active",
            "protocol": protocol,
            "container": "CNT-TEST",
            "specification_file": spec_rel,
        },
        body=body,
    )


def test_b6_sql_ddl_backslash_defaults_begin_context_deferrable_and_virtual_tables(tmp_path: Path) -> None:
    """B6: SQL DDL parser handles DEFAULT '\\' NOT NULL, column/identifier `begin`, BEGIN [NOT] DEFERRABLE, and CREATE VIRTUAL TABLE."""
    # 1. PostgreSQL/SQLite trailing backslash followed by whitespace/operators must not swallow subsequent statements,
    #    while MySQL contraction escapes like `'it\'s CREATE TABLE spoof'` remain suppressed.
    sql_backslash = (
        "CREATE TABLE users (id INT, sep TEXT DEFAULT '\\' NOT NULL, cast_sep TEXT DEFAULT '\\'::text, "
        "concat_sep TEXT DEFAULT '\\'||'a', note VARCHAR(50) DEFAULT 'it\\'s CREATE TABLE spoof_mysql (x INT)');\n"
        "CREATE TABLE orders (id INT);\n"
    )
    bs_names = [name for name, _ in parse_sql_ddl_declarations(sql_backslash)]
    assert bs_names == ["users", "orders"]

    # 2. Identifier/column `begin` (ADD COLUMN begin, ADD begin, t.begin, comma/SET) must never bump begin_depth.
    sql_ident_begin = (
        "CREATE TABLE events (id INT);\n"
        "ALTER TABLE events ADD COLUMN begin TIMESTAMPTZ;\n"
        "ALTER TABLE events ADD begin TIMESTAMPTZ;\n"
        "SELECT t.begin, id, begin FROM events t;\n"
        "UPDATE events SET begin = NOW();\n"
        "CREATE TABLE invoices (id INT);\n"
    )
    assert [name for name, _ in parse_sql_ddl_declarations(sql_ident_begin)] == ["events", "invoices"]

    # 3. PostgreSQL BEGIN DEFERRABLE / BEGIN NOT DEFERRABLE transactions do not enter a compound block.
    sql_deferrable = (
        "BEGIN DEFERRABLE;\n"
        "CREATE TABLE accounts (id INT);\n"
        "COMMIT;\n"
        "BEGIN NOT DEFERRABLE;\n"
        "CREATE TABLE wallets (id INT);\n"
        "COMMIT;\n"
    )
    assert [name for name, _ in parse_sql_ddl_declarations(sql_deferrable)] == ["accounts", "wallets"]

    # 4. Routine/trigger BEGIN...END blocks still suppress internal temp tables even when `begin` appears as a column,
    #    and T-SQL GO resets block/routine state cleanly.
    sql_blocks = (
        "CREATE TRIGGER tr_events AFTER UPDATE OF begin ON events FOR EACH ROW BEGIN "
        "CREATE TABLE tmp_in_trig (id INT); END;\n"
        "CREATE TABLE after_trig (id INT);\n"
        "CREATE PROCEDURE sp_check() BEGIN SELECT t.begin FROM events t; CREATE TABLE tmp_in_proc (id INT); END;\n"
        "CREATE TABLE after_proc (id INT);\n"
        "CREATE PROCEDURE sp_go AS BEGIN CREATE TABLE tmp_in_go (id INT);\n"
        "GO\n"
        "CREATE VIRTUAL TABLE docs_fts USING fts5(title, body);\n"
        "CREATE VIRTUAL TABLE IF NOT EXISTS main.items_fts USING fts5(name);\n"
    )
    block_names = [name for name, _ in parse_sql_ddl_declarations(sql_blocks)]
    assert block_names == ["after_trig", "sp_check", "after_proc", "sp_go", "docs_fts", "main.items_fts"]

    # 5. End-to-end verify_sql_ddl_contract catches drift on tables after DEFAULT '\' NOT NULL and VIRTUAL tables.
    ddl_file = _write(
        tmp_path / "schema.sql",
        "CREATE TABLE users (id INT, sep TEXT DEFAULT '\\' NOT NULL);\n"
        "CREATE TABLE orders (id INT);\n"
        "CREATE VIRTUAL TABLE docs_fts USING fts5(title, body);\n",
    )
    doc = _make_contract_doc(tmp_path, "CTR-SQL-B6", "sql_ddl", "schema.sql", "# DB\n\n## Tables\n* `users`\n")
    rep = ValidationReport()
    verify_sql_ddl_contract(doc, ddl_file, rep)
    joined = "\n".join(rep.broken_references)
    assert "orders" in joined
    assert "docs_fts" in joined
    assert "'users'" not in joined


def test_b7_gfm_table_escaped_pipe_with_backticks_public_surface_drift(tmp_path: Path) -> None:
    """B7: iter_markdown_section_rows escapes pipes only outside backtick spans so Public Surface drift cannot hide behind `\\|`."""
    table_md = (
        "| Symbol | Description |\n"
        "| --- | --- |\n"
        "| `real_foo` \\| `phantom_bar` | Two symbols |\n"
        "| ``a ` b \\| c`` \\| `phantom_baz` | Multi-backtick |\n"
        "| `left \\| right` | Pipe inside code span |\n"
        "| unclosed`tick \\| tail | Unclosed backtick |\n"
        "| plain \\| pipe | No backticks |\n"
    )
    parsed_rows = [(raw_row, clean) for raw_row, clean, in_gfm, _ in iter_markdown_section_rows(table_md) if in_gfm]
    assert len(parsed_rows) == 6
    for raw_row, clean in parsed_rows:
        resplit = split_markdown_table_cells(raw_row)
        assert len(resplit) == 2, f"Row split into wrong column count: {raw_row!r} -> {resplit!r}"
        assert len(clean or []) == 2
    assert "`real_foo`" in split_markdown_table_cells(parsed_rows[1][0])[0]
    assert "`phantom_bar`" in split_markdown_table_cells(parsed_rows[1][0])[0]
    assert "``a ` b | c``" in split_markdown_table_cells(parsed_rows[2][0])[0]
    assert "`phantom_baz`" in split_markdown_table_cells(parsed_rows[2][0])[0]
    assert split_markdown_table_cells(parsed_rows[3][0])[0] == "`left | right`"

    # End-to-end PublicSurfaceValidator check on the exact #40 #6 repro.
    repo = tmp_path / "b7_repo"
    eidos_dir = repo / "eidos"
    _write(repo / "src" / "mod.py", "def real_foo() -> int:\n    return 1\n")
    _write(
        eidos_dir / "architecture" / "containers" / "core.md",
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\nsource_path: src/\n---\n# Core\n",
    )
    _write(
        eidos_dir / "architecture" / "components" / "mod.md",
        "---\ntype: tech/component\nid: CMP-MOD\ntitle: Mod\nstatus: active\n"
        "container: CNT-CORE\nsource_path: src/mod.py\n---\n# Mod\n\n## Public Surface\n\n"
        "| Symbol | Description |\n"
        "| --- | --- |\n"
        "| `real_foo` \\| `phantom_bar` | Two symbols |\n",
    )
    rep = SpecValidator().validate_directory(eidos_dir, check_import_boundaries=False)
    joined = "\n".join(rep.broken_references)
    assert "phantom_bar" in joined, f"Expected phantom_bar drift, got: {rep.broken_references}"
    assert "real_foo" not in joined


def test_b14_openapi_column_binding_path_only_tables_subdelims_and_forward_ops(tmp_path: Path) -> None:
    """B14: OpenAPI parity binds verbs to Method column, validates path-only tables, supports @/$/+ routes, and checks forward methods."""
    validator = ContractParityValidator()

    # 1. Description cells containing verb-like English words ("Options", "Delete", "Head", "Get", even "OPTIONS")
    #    must not trigger false-positive operations when a Method column is declared (or when title-cased without one).
    oa_verbs = _write(
        tmp_path / "verbs.openapi.yaml",
        "openapi: '3.1.0'\ninfo:\n  title: Users\n  version: '1.0.0'\n"
        "paths:\n"
        "  /users/{id}:\n"
        "    get:\n"
        "      summary: Fetch user\n"
        "  /items/{id}:\n"
        "    get:\n"
        "      summary: Fetch item\n",
    )
    doc_verbs = _make_contract_doc(
        tmp_path,
        "CTR-OAS-VERBS",
        "openapi",
        "verbs.openapi.yaml",
        "# Users API\n\n## Endpoints\n"
        "| Method | Path | Description |\n"
        "| --- | --- | --- |\n"
        "| `GET` | `/users/{id}` | Options |\n"
        "| `get` | `/users/{id}` | OPTIONS |\n\n"
        "| Action | Endpoint | Notes |\n"
        "| --- | --- | --- |\n"
        "| `GET` | `/items/{id}` | Delete |\n\n"
        "| File | Purpose |\n"
        "| --- | --- |\n"
        "| `/etc/app/config.yaml` | Config file |\n",
    )
    rep_verbs = ValidationReport()
    validator._verify_rest_openapi_contract(doc_verbs, oa_verbs, rep_verbs)
    assert rep_verbs.broken_references == [], rep_verbs.broken_references

    # 2. Path-only tables (`| Endpoint | Description |`) validate valid paths without spurious missing-method errors
    #    and catch phantom paths even when no HTTP verb column exists.
    doc_path_only = _make_contract_doc(
        tmp_path,
        "CTR-OAS-PATH-ONLY",
        "openapi",
        "verbs.openapi.yaml",
        "# Users API\n\n## Endpoints\n"
        "| Endpoint | Description |\n"
        "| --- | --- |\n"
        "| `/users/{id}` | Options |\n"
        "| `/items/{id}` | Head |\n"
        "| `/ghost/deleted/endpoint` | Stale route |\n",
    )
    rep_path_only = ValidationReport()
    validator._verify_rest_openapi_contract(doc_path_only, oa_verbs, rep_path_only)
    joined_po = "\n".join(rep_path_only.broken_references)
    assert "/ghost/deleted/endpoint" in joined_po
    assert "OPTIONS" not in joined_po
    assert "HEAD" not in joined_po
    assert "OpenAPI operation" not in joined_po

    # 3. RFC-3986 sub-delims (@, $, +) in OpenAPI paths and reverse drift + lookbehind guard on `/@/users`.
    oa_subdelims = _write(
        tmp_path / "subdelims.openapi.yaml",
        "openapi: '3.1.0'\ninfo:\n  title: Subdelims\n  version: '1.0.0'\n"
        "paths:\n"
        "  /users/@me:\n"
        "    get: {}\n"
        "  /api/$batch:\n"
        "    post: {}\n"
        "  /tags/a+b:\n"
        "    get: {}\n"
        "  /users:\n"
        "    get: {}\n",
    )
    doc_subdelims = _make_contract_doc(
        tmp_path,
        "CTR-OAS-SUBDELIMS",
        "openapi",
        "subdelims.openapi.yaml",
        "# Subdelims API\n\n## Endpoints\n"
        "* `GET /users/@me`\n"
        "* `DELETE /users/@me`\n"
        "* `POST /api/$batch`\n"
        "* `GET /tags/a+b`\n"
        "* `GET /ghost/@deleted`\n"
        "* `POST /ghost/$batch`\n"
        "* `GET /ghost/a+b`\n"
        "Note: `/@/users` does not document root users.\n",
    )
    rep_sub = ValidationReport()
    validator._verify_rest_openapi_contract(doc_subdelims, oa_subdelims, rep_sub)
    joined_sub = "\n".join(rep_sub.broken_references)
    assert "DELETE /users/@me" in joined_sub
    assert "/ghost/@deleted" in joined_sub
    assert "/ghost/$batch" in joined_sub
    assert "/ghost/a+b" in joined_sub
    assert "OpenAPI path '/users'" in joined_sub
    assert "OpenAPI path '/users/@me'" not in joined_sub
    assert "OpenAPI path '/api/$batch'" not in joined_sub
    assert "OpenAPI path '/tags/a+b'" not in joined_sub

    # 4. Forward (method, path) checks catch omitted DELETE when GET is documented, while honoring servers base prefix
    #    and non-backtick headings / bold verbs.
    oa_fwd = _write(
        tmp_path / "fwd.openapi.yaml",
        "openapi: '3.1.0'\ninfo:\n  title: Fwd\n  version: '1.0.0'\n"
        "servers:\n  - url: https://api.example.com/v1\n"
        "paths:\n"
        "  /:\n"
        "    get: {}\n"
        "    post: {}\n"
        "  /users/{id}:\n"
        "    get: {}\n"
        "    delete: {}\n",
    )
    doc_fwd_missing = _make_contract_doc(
        tmp_path,
        "CTR-OAS-FWD-MISS",
        "openapi",
        "fwd.openapi.yaml",
        "# Fwd API\n\n## Endpoints\n"
        "| Method | Path |\n"
        "| --- | --- |\n"
        "| `GET` | `/v1/` |\n"
        "| `GET` | `/v1/users/{id}` |\n",
    )
    rep_fwd_miss = ValidationReport()
    validator._verify_rest_openapi_contract(doc_fwd_missing, oa_fwd, rep_fwd_miss)
    joined_fwd = "\n".join(rep_fwd_miss.broken_references)
    assert "OpenAPI operation 'DELETE /users/{id}'" in joined_fwd
    assert "OpenAPI operation 'POST /'" in joined_fwd
    assert "GET /users/{id}" not in joined_fwd

    doc_fwd_ok = _make_contract_doc(
        tmp_path,
        "CTR-OAS-FWD-OK",
        "openapi",
        "fwd.openapi.yaml",
        "# Fwd API\n\n## Endpoints\n"
        "### GET /v1/\n"
        "**POST** `/v1/`\n"
        "### GET /v1/users/{id}\n"
        "**DELETE** `/v1/users/{id}`\n",
    )
    rep_fwd_ok = ValidationReport()
    validator._verify_rest_openapi_contract(doc_fwd_ok, oa_fwd, rep_fwd_ok)
    assert rep_fwd_ok.broken_references == [], rep_fwd_ok.broken_references

    # Un-delimited pipe row fallback resets table column bindings cleanly.
    doc_undelim = _make_contract_doc(
        tmp_path,
        "CTR-OAS-UNDELIM",
        "openapi",
        "verbs.openapi.yaml",
        "# Users API\n\n| GET | `/users/{id}` | Options |\n| GET | `/items/{id}` | Head |\n",
    )
    rep_undelim = ValidationReport()
    validator._verify_rest_openapi_contract(doc_undelim, oa_verbs, rep_undelim)
    assert rep_undelim.broken_references == [], rep_undelim.broken_references


def test_b15_polyglot_single_command_cli_flags_and_click_argparse_plain_prose(tmp_path: Path) -> None:
    """B15: Single-command polyglot CLIs verify flags even with 0 subcommands; Click/argparse enforce parity on plain-prose bodies."""
    # 1. Single-command Rust Clap (`#[derive(Parser)]`) with flags and 0 subcommands
    rs_file = _write(
        tmp_path / "rust_single" / "main.rs",
        "use clap::Parser;\n"
        "#[derive(Parser)]\n"
        "struct Cli {\n"
        "    #[arg(long)]\n"
        "    output_format: String,\n"
        "    #[arg(long)]\n"
        "    strict: bool,\n"
        "}\n",
    )
    rs_bad_doc = _make_contract_doc(
        tmp_path,
        "CTR-RS-SINGLE",
        "cli_args",
        "rust_single/main.rs",
        "# Lint CLI\n\nSupports `--nonexistent-flag`.\n",
    )
    rs_bad_rep = ValidationReport()
    verify_polyglot_cli_contract(rs_bad_doc, rs_file, rs_bad_rep)
    joined_rs = "\n".join(rs_bad_rep.broken_references)
    assert "--output-format" in joined_rs
    assert "--strict" in joined_rs
    assert "--nonexistent-flag" in joined_rs

    rs_ok_doc = _make_contract_doc(
        tmp_path,
        "CTR-RS-SINGLE-OK",
        "cli_args",
        "rust_single/main.rs",
        "# Lint CLI\n\nOptions: `--output-format`, `--strict`, `--help`.\nUnlike `--old-flag`, strict mode fails fast.\n",
    )
    rs_ok_rep = ValidationReport()
    verify_polyglot_cli_contract(rs_ok_doc, rs_file, rs_ok_rep)
    assert rs_ok_rep.broken_references == []

    # 2. Single-command Go, TS, and C# CLIs with flags only (0 subcommands)
    go_file = _write(
        tmp_path / "go_single" / "flags.go",
        'package main\nfunc init() { rootCmd.Flags().String("config-path", "", "cfg") }\n',
    )
    ts_file = _write(
        tmp_path / "ts_single" / "cli.ts",
        'program.option("--dry-run", "Dry run");\n',
    )
    cs_file = _write(
        tmp_path / "cs_single" / "Program.cs",
        'var opt = new Option<string>("--output-dir");\n',
    )
    for doc_id, src_file, expected_flag in (
        ("CTR-GO-SINGLE", go_file, "--config-path"),
        ("CTR-TS-SINGLE", ts_file, "--dry-run"),
        ("CTR-CS-SINGLE", cs_file, "--output-dir"),
    ):
        bad_rep = ValidationReport()
        verify_polyglot_cli_contract(
            _make_contract_doc(tmp_path, doc_id, "cli_args", src_file.name, "# CLI\nUses `--phantom-opt`.\n"),
            src_file,
            bad_rep,
        )
        joined = "\n".join(bad_rep.broken_references)
        assert expected_flag in joined
        assert "--phantom-opt" in joined

    # 3. Click and argparse contracts with plain-prose bodies (no ##, |, -, *, `) must still run forward checks
    click_file = _write(
        tmp_path / "click_app.py",
        "import click\n\n@click.group()\ndef cli():\n    pass\n\n@cli.command()\ndef deploy():\n    pass\n",
    )
    click_prose_missing = _make_contract_doc(
        tmp_path,
        "CTR-CLICK-PROSE",
        "cli_args",
        "click_app.py",
        "# Deploy CLI\n\nManages production releases without listing commands.\n",
    )
    click_rep = ValidationReport()
    verify_cli_contract_commands(click_prose_missing, click_file, click_rep)
    assert any("deploy" in err for err in click_rep.broken_references)

    click_prose_ok = _make_contract_doc(
        tmp_path,
        "CTR-CLICK-PROSE-OK",
        "cli_args",
        "click_app.py",
        "# Deploy CLI\n\nRuns deploy for production releases.\n",
    )
    click_ok_rep = ValidationReport()
    verify_cli_contract_commands(click_prose_ok, click_file, click_ok_rep)
    assert click_ok_rep.broken_references == []

    # H1-only stub body still skips Click forward checks (preserving DLT-2026-049 compatibility)
    click_stub = _make_contract_doc(tmp_path, "CTR-CLICK-STUB", "cli_args", "click_app.py", "# Click Stub\n")
    click_stub_rep = ValidationReport()
    verify_cli_contract_commands(click_stub, click_file, click_stub_rep)
    assert click_stub_rep.broken_references == []

    # argparse with plain-prose body
    arg_file = _write(
        tmp_path / "arg_app.py",
        "import argparse\np = argparse.ArgumentParser()\ns = p.add_subparsers()\ns.add_parser('migrate')\n",
    )
    arg_prose_missing = _make_contract_doc(
        tmp_path,
        "CTR-ARG-PROSE",
        "cli_args",
        "arg_app.py",
        "# Migration Tool\n\nUpdates database schemas.\n",
    )
    arg_rep = ValidationReport()
    verify_cli_contract_commands(arg_prose_missing, arg_file, arg_rep)
    assert any("migrate" in err for err in arg_rep.broken_references)


def test_b16_boundary_valid_tiers_retired_filter_and_stale_ratchet_removal(tmp_path: Path) -> None:
    """B16: Retired/deprecated containers are excluded from valid_tiers, and stale ratchets emit remove_entry with observed_imports=0."""
    # 1. Retired and deprecated container tiers must NOT pollute valid_tiers in validate_import_boundary_declarations.
    tier_repo = tmp_path / "tier_repo"
    tier_eidos = tier_repo / "eidos"
    _write(tier_repo / "src" / "core" / "app.py", "def run() -> int:\n    return 1\n")
    _write(tier_repo / "src" / "legacy" / "old.py", "def old() -> int:\n    return 0\n")
    _write(tier_repo / "src" / "dep" / "dep.py", "def dep() -> int:\n    return 0\n")
    _write(
        tier_eidos / "architecture" / "containers" / "core.md",
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\ntier: custom_active\nsource_path: src/core/\n---\n# Core\n",
    )
    _write(
        tier_eidos / "architecture" / "containers" / "retired.md",
        "---\ntype: tech/container\nid: CNT-RETIRED\ntitle: Retired\nstatus: retired\n"
        "container_type: library\nruntime: Python 3.12\ntier: ghost_tier\nsource_path: src/legacy/\n---\n# Retired\n",
    )
    _write(
        tier_eidos / "architecture" / "containers" / "deprecated.md",
        "---\ntype: tech/container\nid: CNT-DEP\ntitle: Deprecated\nstatus: deprecated\n"
        "container_type: library\nruntime: Python 3.12\ntier: dep_tier\nsource_path: src/dep/\n---\n# Deprecated\n",
    )
    _write(
        tier_eidos / "architecture" / "arch.md",
        "---\ntype: tech/architecture\nid: ARCH-MAIN\ntitle: Main\nstatus: active\n"
        "c4_context:\n  actors: []\n  external_systems: []\n"
        "import_boundaries:\n"
        "  tier_rules:\n"
        "    custom_active:\n"
        "      deny: [ghost_tier, dep_tier]\n"
        "    ghost_tier:\n"
        "      deny: [custom_active]\n"
        "---\n# Main\n",
    )
    rep = SpecValidator().validate_directory(tier_eidos, check_import_boundaries=False)
    flat_errs = "\n".join(msg for msgs in rep.schema_errors.values() for msg in msgs)
    assert "unresolved tier 'ghost_tier'" in flat_errs
    assert "unresolved tier 'dep_tier'" in flat_errs
    assert "unresolved tier 'custom_active'" not in flat_errs

    # 2. Stale ratchets for retired/missing entities and explicitly allowed container/tier pairs emit remove_entry (observed_imports=0)
    #    even when non-violating couplings exist and exceed max_imports.
    ratchet_repo = tmp_path / "ratchet_repo"
    ratchet_eidos = ratchet_repo / "eidos"
    _write(ratchet_repo / "src" / "ui" / "__init__.py", "")
    _write(
        ratchet_repo / "src" / "ui" / "view.py",
        "from legacy.old import legacy_fn\n\ndef render() -> str:\n    return str(legacy_fn())\n",
    )
    _write(ratchet_repo / "src" / "core" / "__init__.py", "")
    _write(
        ratchet_repo / "src" / "core" / "svc.py",
        "from ui.view import render\n\ndef run() -> str:\n    return render()\n",
    )
    _write(ratchet_repo / "src" / "legacy" / "__init__.py", "")
    _write(ratchet_repo / "src" / "legacy" / "old.py", "def legacy_fn() -> int:\n    return 1\n")
    _write(ratchet_repo / "src" / "gw" / "__init__.py", "")
    _write(
        ratchet_repo / "src" / "gw" / "handler.py",
        "from core.svc import run\n\ndef handle() -> str:\n    return run()\n",
    )

    _write(
        ratchet_eidos / "architecture" / "containers" / "core.md",
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\ntier: core\nsource_path: src/core/\n"
        "import_boundary:\n  allow:\n    - CNT-UI\n---\n# Core\n",
    )
    _write(
        ratchet_eidos / "architecture" / "containers" / "ui.md",
        "---\ntype: tech/container\nid: CNT-UI\ntitle: UI\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\ntier: presentation\nsource_path: src/ui/\n---\n# UI\n",
    )
    _write(
        ratchet_eidos / "architecture" / "containers" / "gw.md",
        "---\ntype: tech/container\nid: CNT-GW\ntitle: GW\nstatus: active\n"
        "container_type: service\nruntime: Python 3.12\ntier: service\nsource_path: src/gw/\n---\n# GW\n",
    )
    _write(
        ratchet_eidos / "architecture" / "containers" / "legacy.md",
        "---\ntype: tech/container\nid: CNT-LEGACY\ntitle: Legacy\nstatus: retired\n"
        "container_type: library\nruntime: Python 3.12\nsource_path: src/legacy/\n---\n# Legacy\n",
    )
    _write(
        ratchet_eidos / "architecture" / "arch.md",
        "---\ntype: tech/architecture\nid: ARCH-MAIN\ntitle: Main\nstatus: active\n"
        "c4_context:\n  actors: []\n  external_systems: []\n"
        "import_boundaries:\n"
        "  tier_rules:\n"
        "    service:\n"
        "      allow: [core]\n"
        "  ratchet_baseline:\n"
        "    - source: CNT-CORE\n"
        "      target: CNT-UI\n"
        "      max_imports: 1\n"
        "      reason: Old CNT allow migration\n"
        "    - source: CNT-GW\n"
        "      target: CNT-CORE\n"
        "      max_imports: 1\n"
        "      reason: Old tier allow migration\n"
        "    - source: CNT-UI\n"
        "      target: CNT-LEGACY\n"
        "      max_imports: 1\n"
        "      reason: Retired target\n"
        "    - source: CNT-MISSING\n"
        "      target: CNT-UI\n"
        "      max_imports: 2\n"
        "      reason: Deleted source\n"
        "---\n# Main\n",
    )
    idx = get_architectural_index(repo_root=ratchet_repo, eidos_dir=ratchet_eidos, force_new=True)
    try:
        idx.sync(force=True)
        violations, shrinks = evaluate_import_boundaries(ratchet_eidos, repo_root=ratchet_repo)
        assert violations == []
        by_pair = {(s["source"], s["target"]): s for s in shrinks}
        assert set(by_pair) == {
            ("CNT-CORE", "CNT-UI"),
            ("CNT-GW", "CNT-CORE"),
            ("CNT-UI", "CNT-LEGACY"),
            ("CNT-MISSING", "CNT-UI"),
        }
        for pair, entry in by_pair.items():
            assert entry["observed_imports"] == 0, f"Expected 0 for {pair}, got {entry}"
            assert entry["suggested_max_imports"] == 0, f"Expected 0 for {pair}, got {entry}"
            assert entry["action"] == "remove_entry", f"Expected remove_entry for {pair}, got {entry}"
    finally:
        idx.close()
