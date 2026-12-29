"""Executable invariant INV-CONTRACTS-AND-DELTAS-FAIL-CLOSED and Phase 5 fail-closed regression suite."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from eidos.core.lifecycle.delta_expectations import _evaluate_declarative_postcondition
from eidos.core.lifecycle.delta_verifier import is_delta_ready_to_apply, verify_delta_mutations
from eidos.core.spec.contracts.cli_python import _extract_python_cli_model
from eidos.core.spec.contracts.parity import ContractParityValidator
from eidos.core.spec.contracts.source_cli import _sg_cli_lang_for_suffix, verify_polyglot_cli_contract
from eidos.core.spec.contracts.source_parity import (
    verify_code_interface_contract,
    verify_websocket_contract,
)
from eidos.core.spec.contracts.source_rpc import verify_mcp_contract, verify_trpc_contract
from eidos.core.spec.models import SpecDocument, ValidationReport


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _write_bytes(path: Path, payload: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return path


def _make_contract_doc(
    tmp_path: Path, doc_id: str, protocol: str, spec_rel: str, body: str = "# Contract\n"
) -> SpecDocument:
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


@contextmanager
def _unreadable_file(path: Path) -> Iterator[Path]:
    """Temporarily chmod 000 a file and restore 0644 on exit (POSIX non-root)."""
    os.chmod(path, 0o000)
    try:
        yield path
    finally:
        os.chmod(path, 0o644)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "phase5@example.com")
    _git(repo, "config", "user.name", "Phase 5 Tester")


def _assert_fails_closed(report: ValidationReport, *expected_substrings: str) -> None:
    assert report.broken_references, (
        f"Expected fail-closed broken_references, got clean report for {expected_substrings}"
    )
    joined = "\n".join(report.broken_references)
    for sub in expected_substrings:
        assert sub in joined, f"Expected {sub!r} in diagnostics:\n{joined}"


def test_inv_contracts_and_deltas_fail_closed(tmp_path: Path) -> None:
    """Verify INV-CONTRACTS-AND-DELTAS-FAIL-CLOSED across all contract protocols and SpecDelta verification.

    Every explicitly declared unreadable, invalid-UTF-8, corrupt-YAML/JSON, structurally malformed, or
    syntax-broken contract specification file and every malformed SpecDelta mutation or expect payload
    MUST fail closed with an explicit diagnostic (never silently returning clean [] or True).
    """
    validator = ContractParityValidator()
    is_posix_non_root = os.name != "nt" and os.geteuid() != 0

    # ------------------------------------------------------------------
    # 1. OpenAPI: corrupt YAML/JSON, non-UTF-8, unreadable, malformed fields, valid components-only skip
    # ------------------------------------------------------------------
    oa_bad_yaml = _write(tmp_path / "bad.openapi.yaml", "openapi: [unclosed\n")
    r = ValidationReport()
    validator._verify_contract_protocol(
        "openapi", _make_contract_doc(tmp_path, "CTR-OA-1", "openapi", oa_bad_yaml.name), oa_bad_yaml, r
    )
    _assert_fails_closed(r, "bad.openapi.yaml", "failed to parse")

    oa_bad_json = _write(tmp_path / "bad.openapi.json", '{"openapi": "3.1.0", "paths": {')
    r = ValidationReport()
    validator._verify_contract_protocol(
        "openapi", _make_contract_doc(tmp_path, "CTR-OA-2", "openapi", oa_bad_json.name), oa_bad_json, r
    )
    _assert_fails_closed(r, "bad.openapi.json", "failed to parse")

    oa_bin = _write_bytes(tmp_path / "bin.openapi.yaml", b"\xff\xfe\x00\x01")
    r = ValidationReport()
    validator._verify_contract_protocol(
        "openapi", _make_contract_doc(tmp_path, "CTR-OA-3", "openapi", oa_bin.name), oa_bin, r
    )
    _assert_fails_closed(r, "bin.openapi.yaml")

    oa_bad_fields = _write(
        tmp_path / "fields.openapi.yaml", "openapi: '3.1.0'\npaths: ['not-a-dict']\nwebhooks: 'bad'\n"
    )
    r = ValidationReport()
    validator._verify_contract_protocol(
        "openapi", _make_contract_doc(tmp_path, "CTR-OA-4", "openapi", oa_bad_fields.name), oa_bad_fields, r
    )
    _assert_fails_closed(
        r, "fields.openapi.yaml", "field 'paths' must be a mapping", "field 'webhooks' must be a mapping"
    )

    # Intentional skip preserved: valid components-only OpenAPI spec without paths/webhooks
    oa_comp_only = _write(tmp_path / "components.openapi.yaml", "openapi: '3.1.0'\ncomponents:\n  schemas: {}\n")
    r = ValidationReport()
    validator._verify_contract_protocol(
        "openapi", _make_contract_doc(tmp_path, "CTR-OA-OK", "openapi", oa_comp_only.name), oa_comp_only, r
    )
    assert r.broken_references == []

    # ------------------------------------------------------------------
    # 2. JSON Schema & AsyncAPI: corrupt JSON, malformed mapping/list fields, valid primitive skip
    # ------------------------------------------------------------------
    js_bad_json = _write(tmp_path / "bad.schema.json", "{corrupt")
    r = ValidationReport()
    validator._verify_contract_protocol(
        "json_schema", _make_contract_doc(tmp_path, "CTR-JS-1", "json_schema", js_bad_json.name), js_bad_json, r
    )
    _assert_fails_closed(r, "bad.schema.json", "failed to parse")

    js_bad_fields = _write(
        tmp_path / "bad_fields.schema.json",
        '{"type": "object", "properties": ["a"], "$defs": "bad", "definitions": 7}\n',
    )
    r = ValidationReport()
    validator._verify_contract_protocol(
        "json_schema", _make_contract_doc(tmp_path, "CTR-JS-2", "json_schema", js_bad_fields.name), js_bad_fields, r
    )
    _assert_fails_closed(
        r,
        "bad_fields.schema.json",
        "field 'properties' must be a mapping",
        "field '$defs' must be a mapping",
        "field 'definitions' must be a mapping",
    )

    js_primitive = _write(tmp_path / "primitive.schema.json", '{"type": "string"}\n')
    r = ValidationReport()
    validator._verify_contract_protocol(
        "json_schema", _make_contract_doc(tmp_path, "CTR-JS-OK", "json_schema", js_primitive.name), js_primitive, r
    )
    assert r.broken_references == []

    aa_bad_fields = _write(tmp_path / "bad.asyncapi.yaml", "asyncapi: '3.0.0'\nchannels: 'bad'\noperations: []\n")
    r = ValidationReport()
    validator._verify_contract_protocol(
        "asyncapi", _make_contract_doc(tmp_path, "CTR-AA-1", "asyncapi", aa_bad_fields.name), aa_bad_fields, r
    )
    _assert_fails_closed(
        r, "bad.asyncapi.yaml", "field 'channels' must be a mapping", "field 'operations' must be a mapping"
    )

    # ------------------------------------------------------------------
    # 3. Protobuf & GraphQL: unreadable, binary/corrupt non-UTF-8, unbalanced delimiters, latin-1 recovery
    # ------------------------------------------------------------------
    proto_bin = _write_bytes(tmp_path / "bin.proto", b"\xff\xfe\x00\x01")
    r = ValidationReport()
    validator._verify_contract_protocol(
        "protobuf", _make_contract_doc(tmp_path, "CTR-PB-1", "protobuf", proto_bin.name), proto_bin, r
    )
    _assert_fails_closed(r, "bin.proto", "not valid UTF-8")

    proto_corrupt_utf8 = _write_bytes(tmp_path / "corrupt.proto", b"\xff\xfe garbage without decls\n")
    r = ValidationReport()
    validator._verify_contract_protocol(
        "protobuf", _make_contract_doc(tmp_path, "CTR-PB-2", "protobuf", proto_corrupt_utf8.name), proto_corrupt_utf8, r
    )
    _assert_fails_closed(r, "corrupt.proto", "not valid UTF-8")

    proto_unclosed = _write(
        tmp_path / "unclosed.proto", 'syntax = "proto3";\nservice Broken {\n  rpc Ping(Req) returns (Resp);\n'
    )
    r = ValidationReport()
    validator._verify_contract_protocol(
        "protobuf", _make_contract_doc(tmp_path, "CTR-PB-3", "protobuf", proto_unclosed.name), proto_unclosed, r
    )
    _assert_fails_closed(r, "unclosed.proto", "unclosed '{'")

    proto_extra_close = _write(tmp_path / "extra_close.proto", "message M {}\n}\n")
    r = ValidationReport()
    validator._verify_contract_protocol(
        "protobuf", _make_contract_doc(tmp_path, "CTR-PB-4", "protobuf", proto_extra_close.name), proto_extra_close, r
    )
    _assert_fails_closed(r, "extra_close.proto", "unmatched '}'")

    gql_bin = _write_bytes(tmp_path / "bin.graphql", b"\xff\xfe\x00\x01")
    r = ValidationReport()
    validator._verify_contract_protocol(
        "graphql", _make_contract_doc(tmp_path, "CTR-GQL-1", "graphql", gql_bin.name), gql_bin, r
    )
    _assert_fails_closed(r, "bin.graphql", "not valid UTF-8")

    gql_corrupt_utf8 = _write_bytes(tmp_path / "corrupt.graphql", b"\xff\xfe not graphql\n")
    r = ValidationReport()
    validator._verify_contract_protocol(
        "graphql", _make_contract_doc(tmp_path, "CTR-GQL-2", "graphql", gql_corrupt_utf8.name), gql_corrupt_utf8, r
    )
    _assert_fails_closed(r, "corrupt.graphql", "not valid UTF-8")

    gql_unclosed = _write(tmp_path / "unclosed.graphql", "type Query {\n  ping(id: ID!: String\n}\n")
    r = ValidationReport()
    validator._verify_contract_protocol(
        "graphql", _make_contract_doc(tmp_path, "CTR-GQL-3", "graphql", gql_unclosed.name), gql_unclosed, r
    )
    _assert_fails_closed(r, "unclosed.graphql", "unclosed '('")

    # ------------------------------------------------------------------
    # 4. SQL DDL & Prisma: missing, binary/corrupt non-UTF-8, unbalanced parens/braces, unterminated literals & comments
    # ------------------------------------------------------------------
    r = ValidationReport()
    validator._verify_contract_protocol(
        "sql_ddl", _make_contract_doc(tmp_path, "CTR-SQL-MISS", "sql_ddl", "missing.sql"), tmp_path / "missing.sql", r
    )
    _assert_fails_closed(r, "missing.sql", "does not exist")

    sql_bin = _write_bytes(tmp_path / "bin.sql", b"\xff\xfe\x00\x01")
    r = ValidationReport()
    validator._verify_contract_protocol(
        "sql_ddl", _make_contract_doc(tmp_path, "CTR-SQL-1", "sql_ddl", sql_bin.name), sql_bin, r
    )
    _assert_fails_closed(r, "bin.sql", "not valid UTF-8")

    sql_corrupt_utf8 = _write_bytes(tmp_path / "corrupt.sql", b"\xff\xfe SELECT 1;\n")
    r = ValidationReport()
    validator._verify_contract_protocol(
        "sql_ddl", _make_contract_doc(tmp_path, "CTR-SQL-2", "sql_ddl", sql_corrupt_utf8.name), sql_corrupt_utf8, r
    )
    _assert_fails_closed(r, "corrupt.sql", "not valid UTF-8")

    for name, sql_src, expected_err in (
        ("unbal.sql", "CREATE TABLE users (id INT;\n", "unclosed '('"),
        ("str.sql", "CREATE TABLE users (id INT); SELECT 'unterminated", "unterminated string literal"),
        ("estr.sql", "SELECT E'unterminated", "unterminated escape string literal"),
        ("estr_bs.sql", r"SELECT E'foo\'", "unterminated escape string literal"),
        ("str_dbl_eof.sql", "SELECT 'a''", "unterminated string literal"),
        ("dollar.sql", "CREATE FUNCTION f() RETURNS void AS $$ BEGIN", "unterminated dollar-quoted string"),
        ("qident.sql", 'SELECT "unterminated', "unterminated quoted identifier"),
        ("bcomment.sql", "CREATE TABLE users (id INT); /* unclosed comment", "unclosed block comment"),
        ("bcomment_only.sql", "/* unclosed /* nested */ still open", "unclosed block comment"),
    ):
        sf = _write(tmp_path / name, sql_src)
        r = ValidationReport()
        validator._verify_contract_protocol("sql_ddl", _make_contract_doc(tmp_path, "CTR-SQL", "sql_ddl", name), sf, r)
        _assert_fails_closed(r, name, expected_err)

    sql_line_comment_ok = _write(
        tmp_path / "line_comment_ok.sql",
        "CREATE TABLE users (id INT); -- /* not an unclosed block comment\n# /* also fine\nSELECT E'foo\\\\'",
    )
    r = ValidationReport()
    validator._verify_contract_protocol(
        "sql_ddl",
        _make_contract_doc(tmp_path, "CTR-SQL-OK", "sql_ddl", sql_line_comment_ok.name, "# DB\n* `table users`\n"),
        sql_line_comment_ok,
        r,
    )
    assert r.broken_references == []

    prisma_bad = _write(tmp_path / "bad.prisma", "model User {\n  id Int @id\n")
    r = ValidationReport()
    validator._verify_contract_protocol(
        "sql_ddl", _make_contract_doc(tmp_path, "CTR-PRI-1", "sql_ddl", prisma_bad.name), prisma_bad, r
    )
    _assert_fails_closed(r, "bad.prisma", "unclosed '{'")

    prisma_utf8 = _write_bytes(tmp_path / "bad_utf8.prisma", b"\xff\xfe // garbage\n")
    r = ValidationReport()
    validator._verify_contract_protocol(
        "sql_ddl", _make_contract_doc(tmp_path, "CTR-PRI-2", "sql_ddl", prisma_utf8.name), prisma_utf8, r
    )
    _assert_fails_closed(r, "bad_utf8.prisma", "not valid UTF-8")

    # ------------------------------------------------------------------
    # 5. Python Protocol & Python CLI (single file, multi-file, broken sibling, valid custom skip)
    # ------------------------------------------------------------------
    py_proto_broken = _write(tmp_path / "broken_proto.py", "from typing import Protocol\nclass Bad(Protocol:\n")
    r = ValidationReport()
    validator._verify_contract_protocol(
        "python_protocol",
        _make_contract_doc(tmp_path, "CTR-PYP-1", "python_protocol", py_proto_broken.name),
        py_proto_broken,
        r,
    )
    _assert_fails_closed(r, "broken_proto.py", "failed to read/parse")

    py_proto_bin = _write_bytes(tmp_path / "bin_proto.py", b"\xff\xfe\x00")
    r = ValidationReport()
    validator._verify_contract_protocol(
        "python_protocol",
        _make_contract_doc(tmp_path, "CTR-PYP-2", "python_protocol", py_proto_bin.name),
        py_proto_bin,
        r,
    )
    _assert_fails_closed(r, "bin_proto.py", "failed to read/parse")

    py_cli_broken = _write(tmp_path / "broken_cli.py", "import typer\napp = typer.Typer()\ndef broken(:\n")
    r = ValidationReport()
    validator._verify_contract_protocol(
        "cli_args", _make_contract_doc(tmp_path, "CTR-CLI-1", "cli_args", py_cli_broken.name), py_cli_broken, r
    )
    _assert_fails_closed(r, "broken_cli.py", "failed to read/parse")

    py_cli_bin = _write_bytes(tmp_path / "bin_cli.py", b"\xff\xfe\x00")
    r = ValidationReport()
    validator._verify_contract_protocol(
        "cli_args", _make_contract_doc(tmp_path, "CTR-CLI-2", "cli_args", py_cli_bin.name), py_cli_bin, r
    )
    _assert_fails_closed(r, "bin_cli.py", "failed to read/parse")

    # Python CLI importing a syntax-broken in-repo sibling module fails closed via _PythonCliExtractor.parse_errors
    sib_pkg = tmp_path / "cli_sib_pkg"
    main_cli = _write(
        sib_pkg / "main.py",
        "import typer\nfrom . import sub\napp = typer.Typer()\napp.add_typer(sub.sub_app, name='sub')\n",
    )
    _write(sib_pkg / "sub.py", "import typer\ndef syntax_broken(:\n")
    r = ValidationReport()
    validator._verify_contract_protocol(
        "cli_args",
        _make_contract_doc(tmp_path, "CTR-CLI-SIB", "cli_args", "cli_sib_pkg/main.py", "# CLI\n\n### `sub`\n"),
        main_cli,
        r,
    )
    _assert_fails_closed(r, "sibling 'sub.py' failed to read/parse")

    # Direct _extract_python_cli_model with errors list also surfaces errors without breaking 7-tuple unpack
    direct_errs: list[str] = []
    cmds, *_ = _extract_python_cli_model(py_cli_broken, "# CLI\n", errors=direct_errs)
    assert cmds == set() and direct_errs and "broken_cli.py" in direct_errs[0]

    # Intentional skip preserved: valid custom Python CLI without Typer/Click/argparse
    custom_py_cli = _write(tmp_path / "custom_cli.py", "import sys\ndef main():\n    return len(sys.argv)\n")
    r = ValidationReport()
    validator._verify_contract_protocol(
        "cli_args", _make_contract_doc(tmp_path, "CTR-CLI-CUSTOM", "cli_args", custom_py_cli.name), custom_py_cli, r
    )
    assert r.broken_references == []

    # ------------------------------------------------------------------
    # 6. Polyglot CLI (Go, Rust, TS, JS, TSX, C#): missing, non-UTF-8, syntax-broken, and valid empty skip
    # ------------------------------------------------------------------
    assert _sg_cli_lang_for_suffix(".go") == "go"
    assert _sg_cli_lang_for_suffix(".rs") == "rust"
    assert _sg_cli_lang_for_suffix(".cs") == "csharp"
    assert _sg_cli_lang_for_suffix(".tsx") == "tsx"
    assert _sg_cli_lang_for_suffix(".ts") == "typescript"
    assert _sg_cli_lang_for_suffix(".js") == "javascript"
    assert _sg_cli_lang_for_suffix(".unknown") is None

    r = ValidationReport()
    verify_polyglot_cli_contract(
        _make_contract_doc(tmp_path, "CTR-PCLI-MISS", "cli_args", "missing.rs"), tmp_path / "missing.rs", r
    )
    _assert_fails_closed(r, "missing.rs", "does not exist")

    for fname, content in (
        ("bad_cli.go", "package main\nfunc broken((( {{{\n"),
        ("bad_cli.rs", "pub enum Broken {{{ fn (\n"),
        ("bad_cli.ts", "program.command((( {{{\n"),
        ("bad_cli.tsx", "const x = <div(((;\n"),
        ("bad_cli.js", "function broken((( {\n"),
        ("bad_cli.cs", "public class Broken {{{ (\n"),
    ):
        pf = _write(tmp_path / fname, content)
        r = ValidationReport()
        verify_polyglot_cli_contract(_make_contract_doc(tmp_path, "CTR-PCLI-SYN", "cli_args", fname), pf, r)
        _assert_fails_closed(r, fname, "syntax errors")

    rs_bin = _write_bytes(tmp_path / "bin_cli.rs", b"\xff\xfe\x00")
    r = ValidationReport()
    verify_polyglot_cli_contract(_make_contract_doc(tmp_path, "CTR-PCLI-BIN", "cli_args", rs_bin.name), rs_bin, r)
    _assert_fails_closed(r, "bin_cli.rs", "failed to read")

    # Multi-file Python directory with one broken .py file via verify_polyglot_cli_contract
    py_cli_dir = tmp_path / "py_cli_dir"
    _write(py_cli_dir / "good.py", "import typer\napp = typer.Typer()\n@app.command()\ndef ok(): pass\n")
    _write(py_cli_dir / "broken.py", "import typer\ndef bad(:\n")
    r = ValidationReport()
    verify_polyglot_cli_contract(
        _make_contract_doc(tmp_path, "CTR-PCLI-PYDIR", "cli_args", "py_cli_dir", "# CLI\n\n### `ok`\n"),
        py_cli_dir,
        r,
    )
    _assert_fails_closed(r, "broken.py", "failed to read/parse")

    # ------------------------------------------------------------------
    # 7. RPC & Source-Backed Protocols: tRPC, MCP, JSON-RPC, code_interface, WebSocket, REST HTTP
    # ------------------------------------------------------------------
    # tRPC
    trpc_bad = _write(tmp_path / "bad_trpc.ts", "export const appRouter = router({{{ (\n")
    r = ValidationReport()
    verify_trpc_contract(_make_contract_doc(tmp_path, "CTR-TRPC-1", "trpc", trpc_bad.name), trpc_bad, r)
    _assert_fails_closed(r, "bad_trpc.ts", "syntax errors")

    trpc_bin = _write_bytes(tmp_path / "bin_trpc.ts", b"\xff\xfe\x00")
    r = ValidationReport()
    verify_trpc_contract(_make_contract_doc(tmp_path, "CTR-TRPC-2", "trpc", trpc_bin.name), trpc_bin, r)
    _assert_fails_closed(r, "bin_trpc.ts", "failed to read")

    r = ValidationReport()
    verify_trpc_contract(
        _make_contract_doc(tmp_path, "CTR-TRPC-3", "trpc", "missing_trpc.ts"), tmp_path / "missing_trpc.ts", r
    )
    _assert_fails_closed(r, "missing_trpc.ts", "does not exist")

    # MCP: bad section type, non-UTF-8 source, broken .py/.ts source, all-corrupt multi-target manifests
    mcp_bad_sec = _write(tmp_path / "bad_sec.mcp.yaml", "tools: 'not-a-list'\nresources: 123\nprompts: {}\n")
    r = ValidationReport()
    verify_mcp_contract(_make_contract_doc(tmp_path, "CTR-MCP-1", "mcp", mcp_bad_sec.name), mcp_bad_sec, r)
    _assert_fails_closed(
        r,
        "bad_sec.mcp.yaml",
        "field 'tools' must be a list",
        "field 'resources' must be a list",
        "field 'prompts' must be a list",
    )

    mcp_bad_ts = _write(tmp_path / "bad_mcp.ts", "server.tool((( {{{\n")
    r = ValidationReport()
    verify_mcp_contract(_make_contract_doc(tmp_path, "CTR-MCP-2", "mcp", mcp_bad_ts.name), mcp_bad_ts, r)
    _assert_fails_closed(r, "bad_mcp.ts", "syntax errors")

    mcp_bin_py = _write_bytes(tmp_path / "bin_mcp.py", b"\xff\xfe\x00")
    r = ValidationReport()
    verify_mcp_contract(_make_contract_doc(tmp_path, "CTR-MCP-2B", "mcp", mcp_bin_py.name), mcp_bin_py, r)
    _assert_fails_closed(r, "bin_mcp.py", "failed to read")

    mcp_corrupt_dir = tmp_path / "mcp_all_corrupt"
    _write(mcp_corrupt_dir / "a.yaml", "tools: [unclosed\n")
    _write(mcp_corrupt_dir / "b.json", "{broken")
    r = ValidationReport()
    verify_mcp_contract(_make_contract_doc(tmp_path, "CTR-MCP-3", "mcp", "mcp_all_corrupt"), mcp_corrupt_dir, r)
    _assert_fails_closed(r, "a.yaml", "b.json", "failed to parse")

    mcp_bin_yaml = _write_bytes(tmp_path / "mcp_bin_dir" / "bin.yaml", b"\xff\xfe\x00")
    _write(tmp_path / "mcp_bin_dir" / "srv.ts", 'server.tool("live", () => {});\n')
    r = ValidationReport()
    verify_mcp_contract(
        _make_contract_doc(tmp_path, "CTR-MCP-4", "mcp", "mcp_bin_dir", "# MCP\n* `tool live`\n"),
        [mcp_bin_yaml, tmp_path / "mcp_bin_dir" / "srv.ts"],
        r,
    )
    _assert_fails_closed(r, "bin.yaml", "failed to read")

    # JSON-RPC stdio
    jrpc_bad_manifest = _write(tmp_path / "bad.openrpc.json", '{"methods": 42, "tools": "bad"}\n')
    r = ValidationReport()
    validator._verify_contract_protocol(
        "json_rpc_stdio",
        _make_contract_doc(tmp_path, "CTR-JRPC-1", "json_rpc_stdio", jrpc_bad_manifest.name),
        jrpc_bad_manifest,
        r,
    )
    _assert_fails_closed(
        r, "bad.openrpc.json", "field 'methods' must be a list or mapping", "field 'tools' must be a list"
    )

    jrpc_bin_py = _write_bytes(tmp_path / "bin_jrpc.py", b"\xff\xfe\x00")
    r = ValidationReport()
    validator._verify_contract_protocol(
        "json_rpc_stdio", _make_contract_doc(tmp_path, "CTR-JRPC-2", "json_rpc_stdio", jrpc_bin_py.name), jrpc_bin_py, r
    )
    _assert_fails_closed(r, "bin_jrpc.py", "failed to read")

    jrpc_bad_py = _write(tmp_path / "bad_jrpc.py", "def broken(:\n")
    r = ValidationReport()
    validator._verify_contract_protocol(
        "json_rpc_stdio", _make_contract_doc(tmp_path, "CTR-JRPC-3", "json_rpc_stdio", jrpc_bad_py.name), jrpc_bad_py, r
    )
    _assert_fails_closed(r, "bad_jrpc.py", "failed to parse")

    # code_interface across all supported extensions (syntax errors yielding 0 interfaces & non-UTF-8 & missing)
    for fname, bad_src in (
        ("bad_ci.ts", "export {{{ (((\n"),
        ("bad_ci.tsx", "export {{{ <div(\n"),
        ("bad_ci.cs", "namespace {{{ (((\n"),
        ("bad_ci.go", "package p\nfunc {{{ (((\n"),
        ("bad_ci.rs", "pub {{{ (((\n"),
        ("bad_ci.kt", "package {{{ (((\n"),
        ("bad_ci.java", "package {{{ (((\n"),
    ):
        cf = _write(tmp_path / fname, bad_src)
        r = ValidationReport()
        verify_code_interface_contract(_make_contract_doc(tmp_path, "CTR-CI", "code_interface", fname), cf, r)
        _assert_fails_closed(r, fname, "syntax errors")

    ci_bin = _write_bytes(tmp_path / "bin_ci.ts", b"\xff\xfe\x00")
    r = ValidationReport()
    verify_code_interface_contract(_make_contract_doc(tmp_path, "CTR-CI-BIN", "code_interface", ci_bin.name), ci_bin, r)
    _assert_fails_closed(r, "bin_ci.ts", "failed to read")

    # WebSocket: broken C#, Python, TS, non-UTF-8
    for fname, bad_src, expected in (
        ("bad_ws.cs", "namespace {{{ (((\n", "syntax errors"),
        ("bad_ws.py", "def broken_ws(:\n", "failed to parse"),
        ("bad_ws.ts", "socket.on((( {{{\n", "syntax errors"),
    ):
        wf = _write(tmp_path / fname, bad_src)
        r = ValidationReport()
        verify_websocket_contract(_make_contract_doc(tmp_path, "CTR-WS", "websocket", fname), wf, r)
        _assert_fails_closed(r, fname, expected)

    ws_bin = _write_bytes(tmp_path / "bin_ws.ts", b"\xff\xfe\x00")
    r = ValidationReport()
    verify_websocket_contract(_make_contract_doc(tmp_path, "CTR-WS-BIN", "websocket", ws_bin.name), ws_bin, r)
    _assert_fails_closed(r, "bin_ws.ts", "failed to read")

    # REST HTTP: missing, non-UTF-8, syntax-broken Python & TS
    http_bad_py = _write(tmp_path / "bad_http.py", "def broken_route(:\n")
    r = ValidationReport()
    validator._verify_contract_protocol(
        "rest_http", _make_contract_doc(tmp_path, "CTR-HTTP-1", "rest_http", http_bad_py.name), http_bad_py, r
    )
    _assert_fails_closed(r, "bad_http.py", "failed to parse")

    http_bad_ts = _write(tmp_path / "bad_http.ts", "app.get((( {{{\n")
    r = ValidationReport()
    validator._verify_contract_protocol(
        "rest_http", _make_contract_doc(tmp_path, "CTR-HTTP-2", "rest_http", http_bad_ts.name), http_bad_ts, r
    )
    _assert_fails_closed(r, "bad_http.ts", "syntax errors")

    http_bin = _write_bytes(tmp_path / "bin_http.py", b"\xff\xfe\x00")
    r = ValidationReport()
    validator._verify_contract_protocol(
        "rest_http", _make_contract_doc(tmp_path, "CTR-HTTP-3", "rest_http", http_bin.name), http_bin, r
    )
    _assert_fails_closed(r, "bin_http.py", "failed to read")

    # Unreadable files (chmod 000) across WSDL, Avro, SQL, Protobuf, GraphQL, Python CLI, Polyglot CLI, RPC
    if is_posix_non_root:
        unreadable_cases = [
            ("wsdl", _write(tmp_path / "ro.wsdl", "<definitions/>")),
            ("avro", _write(tmp_path / "ro.avsc", '{"type":"record","name":"A","fields":[]}')),
            ("sql_ddl", _write(tmp_path / "ro.sql", "CREATE TABLE t (id INT);\n")),
            ("protobuf", _write(tmp_path / "ro.proto", 'syntax = "proto3";\nmessage M {}\n')),
            ("graphql", _write(tmp_path / "ro.graphql", "type Query { ok: Boolean }\n")),
            ("cli_args", _write(tmp_path / "ro_cli.py", "import typer\napp = typer.Typer()\n")),
            ("cli_args", _write(tmp_path / "ro_cli.rs", "pub enum C { Run }\n")),
            ("trpc", _write(tmp_path / "ro_trpc.ts", "export const r = router({});\n")),
            ("mcp", _write(tmp_path / "ro_mcp.py", "@mcp.tool\ndef t(): pass\n")),
            ("json_rpc_stdio", _write(tmp_path / "ro_jrpc.py", "@rpc.method\ndef m(): pass\n")),
            (
                "python_protocol",
                _write(tmp_path / "ro_proto.py", "from typing import Protocol\nclass P(Protocol): ...\n"),
            ),
            ("code_interface", _write(tmp_path / "ro_ci.ts", "export interface I { f(): void; }\n")),
            ("websocket", _write(tmp_path / "ro_ws.ts", 'socket.on("ev", () => {});\n')),
            ("rest_http", _write(tmp_path / "ro_http.py", "@app.get('/ok')\ndef ok(): pass\n")),
        ]
        for proto, fpath in unreadable_cases:
            with _unreadable_file(fpath):
                r = ValidationReport()
                validator._verify_contract_protocol(
                    proto, _make_contract_doc(tmp_path, f"CTR-RO-{proto}", proto, fpath.name), fpath, r
                )
                _assert_fails_closed(r, fpath.name, "failed to read")

    # ------------------------------------------------------------------
    # 8. SpecDelta Verification & expect: Fail-Closed Checks
    # ------------------------------------------------------------------
    repo = tmp_path / "delta_repo"
    eidos_dir = repo / "eidos"
    _init_git_repo(repo)

    cnt_core = _write(
        eidos_dir / "architecture" / "containers" / "core.md",
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\ncontainer_type: library\nruntime: Python\nsource_path: src\n---\n# Core\n\nBaseline prose.\n",
    )
    cap_old = _write(
        eidos_dir / "domains" / "core" / "capabilities" / "old.md",
        "---\ntype: product/capability\nid: CAP-OLD\ntitle: Old\nstatus: active\n---\n# Old\n",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: baseline")

    # Modify CNT-CORE so digest differs from baseline
    cnt_core.write_text(cnt_core.read_text(encoding="utf-8") + "\nUpdated prose.\n", encoding="utf-8")

    # 8a. Corrupt YAML / non-UTF-8 SpecDelta file fails closed with parse error
    corrupt_dlt = _write(
        eidos_dir / "deltas" / "dlt-2026-501-corrupt.md", "---\ntype: delta/mutation\nmutations: [unclosed\n---\n"
    )
    ok, msg, rep = verify_delta_mutations(eidos_dir, str(corrupt_dlt))
    assert ok is False and rep is None and "Failed to parse SpecDelta" in msg

    # 8b. Non-list mutations field fails closed with explicit malformed message
    bad_muts_list = _write(
        eidos_dir / "deltas" / "dlt-2026-502-bad-list.md",
        "---\ntype: delta/mutation\nid: DLT-2026-502-BAD-LIST\ntitle: Bad List\nstatus: proposed\nintent:\n  kind: bug\n  motivation: Test.\nmutations: 'not-a-list'\n---\n# Bad\n",
    )
    ok, msg, rep = verify_delta_mutations(eidos_dir, str(bad_muts_list))
    assert ok is False and rep is not None and not rep.is_verified and "malformed 'mutations'" in msg

    # 8c. Malformed mutation items: non-dict, non-string op, missing/empty/non-string target on remove, path traversal on remove
    malformed_dlt = _write(
        eidos_dir / "deltas" / "dlt-2026-503-malformed-items.md",
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-503-MALFORMED\n"
        "title: Malformed Mutation Items\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: bug\n"
        "  motivation: Ensure malformed mutations never false-pass.\n"
        "mutations:\n"
        "  - 'just-a-string'\n"
        "  - operation: 123\n"
        "    target: CNT-CORE\n"
        "  - operation: remove\n"
        "  - operation: remove\n"
        "    target: ''\n"
        "  - operation: remove\n"
        "    target: 999\n"
        "  - operation: remove\n"
        "    target: '../../../outside.md'\n"
        "  - operation: remove\n"
        "    target: '/etc/passwd'\n"
        "---\n# Malformed\n",
    )
    ok, _, rep = verify_delta_mutations(eidos_dir, str(malformed_dlt))
    assert ok is False and rep is not None and rep.verified_count == 0
    assert [m.status for m in rep.mutations] == [
        "MALFORMED_MUTATION",
        "UNSUPPORTED_ACTION",
        "INVALID_TARGET",
        "INVALID_TARGET",
        "INVALID_TARGET",
        "INVALID_TARGET",
        "INVALID_TARGET",
    ]
    assert all(m.failure_reason for m in rep.mutations)

    # 8d. Corrupt YAML target on deprecate & remove fails closed with clear diagnostics
    corrupt_cap = _write(
        eidos_dir / "domains" / "core" / "capabilities" / "corrupt_cap.md",
        "---\ntype: product/capability\nid: CAP-CORRUPT\nstatus: [unclosed\n---\n# Corrupt\n",
    )
    corrupt_dep_dlt = _write(
        eidos_dir / "deltas" / "dlt-2026-504-corrupt-cap.md",
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-504-CORRUPT-CAP\n"
        "title: Corrupt Target Deprecate & Remove\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: bug\n"
        "  motivation: Fail closed on corrupt targets.\n"
        "mutations:\n"
        "  - operation: deprecate\n"
        "    target: eidos/domains/core/capabilities/corrupt_cap.md\n"
        "  - operation: remove\n"
        "    target: eidos/domains/core/capabilities/corrupt_cap.md\n"
        "---\n# Corrupt\n",
    )
    ok, _, rep = verify_delta_mutations(eidos_dir, str(corrupt_dep_dlt))
    assert ok is False and rep is not None
    assert rep.mutations[0].status == "UNMODIFIED"
    assert "could not be parsed" in (rep.mutations[0].failure_reason or "")
    assert rep.mutations[1].status == "STILL_PRESENT"
    assert rep.mutations[1].verified is False
    corrupt_cap.unlink()

    # 8e. Non-UTF-8 and unreadable modify targets fail closed cleanly (no crash, no false MODIFIED pass)
    bin_target = _write_bytes(eidos_dir / "architecture" / "containers" / "bin_cnt.md", b"\xff\xfe\x00\x01")
    bin_mod_dlt = _write(
        eidos_dir / "deltas" / "dlt-2026-505-bin-target.md",
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-505-BIN-TARGET\n"
        "title: Binary Target Modify\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: bug\n"
        "  motivation: Fail closed on non-UTF-8 modify targets.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: eidos/architecture/containers/bin_cnt.md\n"
        "---\n# Binary\n",
    )
    ok, _, rep = verify_delta_mutations(eidos_dir, str(bin_mod_dlt))
    assert ok is False and rep is not None
    assert rep.mutations[0].status == "UNMODIFIED"
    assert "could not be read" in (rep.mutations[0].failure_reason or "")
    bin_target.unlink()

    if is_posix_non_root:
        ro_mod_dlt = _write(
            eidos_dir / "deltas" / "dlt-2026-506-ro-target.md",
            "---\n"
            "type: delta/mutation\n"
            "id: DLT-2026-506-RO-TARGET\n"
            "title: Unreadable Target Modify\n"
            "status: proposed\n"
            "intent:\n"
            "  kind: bug\n"
            "  motivation: Fail closed on unreadable modify targets.\n"
            "mutations:\n"
            "  - operation: modify\n"
            "    target: eidos/domains/core/capabilities/old.md\n"
            "---\n# RO\n",
        )
        with _unreadable_file(cap_old):
            ok, _, rep = verify_delta_mutations(eidos_dir, str(ro_mod_dlt))
            assert ok is False and rep is not None
            assert rep.mutations[0].status == "UNMODIFIED"
            assert "could not be read" in (rep.mutations[0].failure_reason or "")

    # 8f. Malformed expect: payloads in _evaluate_declarative_postcondition & verify_delta_mutations
    specs_lookup: dict[str, tuple[Path, str, dict[str, Any]]] = {
        "CNT-CORE": (cnt_core, "tech/container", {"status": "active", "runtime": "Python"})
    }
    # Omitted expect key -> None (intentional optional skip)
    assert _evaluate_declarative_postcondition({"operation": "modify"}, "CNT-CORE", specs_lookup, {}) is None

    malformed_expects: list[tuple[dict[str, Any], str]] = [
        ({"expect": None}, "non-empty mapping"),
        ({"expect": {"body": None, "frontmatter": {"status": "active"}}}, "expect.body must be a mapping"),
        ({"expect": {"frontmatter": None, "body": {"contains": "Updated"}}}, "expect.frontmatter must be a mapping"),
        ({"expect": {"body": {"contains": ""}}}, "non-empty string"),
        ({"expect": {"body": {"contains": "   "}}}, "non-empty string"),
        ({"expect": {"body": {"contains": ["Updated", ""]}}}, "non-empty list of non-empty strings"),
        ({"expect": {"body": {"contains": ["Updated", None]}}}, "non-empty list of non-empty strings"),
        ({"expect": {"body": {"contains": 123}}}, "non-empty string or non-empty list"),
        ({"expect": {"body": {"not_contains": []}}}, "non-empty list of non-empty strings"),
        ({"expect": {"body": {"not_contains": {"bad": 1}}}}, "non-empty string or non-empty list"),
        ({"expect": {"frontmatter": {"": "active"}}}, "expect.frontmatter keys must be non-empty strings"),
        ({"expect": {"frontmatter": {123: "active"}}}, "expect.frontmatter keys must be non-empty strings"),
        (
            {"expect": {"frontmatter": {"custom": {"   ": "x"}}}},
            "expect.frontmatter.custom keys must be non-empty strings",
        ),
    ]
    for bad_mut, expected_diag in malformed_expects:
        diag: list[str] = []
        res = _evaluate_declarative_postcondition(bad_mut, "CNT-CORE", specs_lookup, {}, diagnostics=diag)
        assert res is False, f"Expected False for malformed expect {bad_mut!r}, got {res!r}"
        assert any(expected_diag in d for d in diag), f"Expected {expected_diag!r} in {diag!r} for {bad_mut!r}"

    # End-to-end verify_delta_mutations with explicit expect: null fails closed (UNMODIFIED, never MODIFIED)
    null_expect_dlt = _write(
        eidos_dir / "deltas" / "dlt-2026-507-null-expect.md",
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-507-NULL-EXPECT\n"
        "title: Null Expect Fail Closed\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: bug\n"
        '  motivation: "Ensure expect: null fails closed."\n'
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CNT-CORE\n"
        "    expect: null\n"
        "---\n# Null Expect\n",
    )
    ok, _, rep = verify_delta_mutations(eidos_dir, str(null_expect_dlt))
    assert ok is False and rep is not None
    assert rep.mutations[0].status == "UNMODIFIED"
    assert "non-empty mapping" in (rep.mutations[0].failure_reason or "")

    # Target with corrupt YAML frontmatter fails closed even when expect checks for absent key (None)
    corrupt_fm_file = _write(tmp_path / "corrupt_fm.md", "---\nstatus: [unclosed\n---\nBody text.\n")
    diag_fm: list[str] = []
    assert (
        _evaluate_declarative_postcondition(
            {"expect": {"frontmatter": {"absent_key": None}}},
            "CNT-CORRUPT-FM",
            {},
            {},
            target_file=corrupt_fm_file,
            diagnostics=diag_fm,
        )
        is False
    )
    assert any("malformed frontmatter" in d for d in diag_fm)

    # Target with non-UTF-8 bytes fails closed in _evaluate_declarative_postcondition (never crashes)
    bin_expect_file = _write_bytes(tmp_path / "bin_expect.md", b"\xff\xfe\x00\x01")
    diag_bin: list[str] = []
    assert (
        _evaluate_declarative_postcondition(
            {"expect": {"body": {"not_contains": "forbidden"}}},
            "CNT-BIN",
            {},
            {},
            target_file=bin_expect_file,
            diagnostics=diag_bin,
        )
        is False
    )
    assert any("could not be read" in d for d in diag_bin)

    # is_delta_ready_to_apply returns None on corrupt/unverified deltas
    assert is_delta_ready_to_apply(eidos_dir, str(corrupt_dlt)) is None
    assert is_delta_ready_to_apply(eidos_dir, str(null_expect_dlt)) is None


def test_is_delta_ready_to_apply_fails_closed_when_reparse_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify is_delta_ready_to_apply returns None if the delta file disappears or cannot be re-parsed after verification."""
    repo = tmp_path / "ready_repo"
    eidos_dir = repo / "eidos"
    _init_git_repo(repo)
    cnt_file = _write(
        eidos_dir / "architecture" / "containers" / "core.md",
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\ncontainer_type: library\nruntime: Python\nsource_path: src\n---\n# Core\n",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: baseline")
    cnt_file.write_text(cnt_file.read_text(encoding="utf-8") + "\nChanged.\n", encoding="utf-8")

    dlt_file = _write(
        eidos_dir / "deltas" / "dlt-2026-508-ready.md",
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-508-READY\n"
        "title: Ready Check\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: enabler\n"
        "  motivation: Test TOCTOU fail-closed.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CNT-CORE\n"
        "---\n# Ready\n",
    )
    assert is_delta_ready_to_apply(eidos_dir, str(dlt_file)) is not None

    import eidos.core.lifecycle.delta_verifier as dv_mod

    monkeypatch.setattr(dv_mod, "_safe_is_file", lambda _p: False)
    assert is_delta_ready_to_apply(eidos_dir, str(dlt_file)) is None


def test_python_cli_sibling_resolve_oserror_recorded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify _PythonCliExtractor._get_sibling_tree records OSError on candidate resolve() instead of silently dropping it."""
    sib_pkg = tmp_path / "resolve_err_pkg"
    main_cli = _write(
        sib_pkg / "main.py",
        "import typer\nfrom . import sub\napp = typer.Typer()\napp.add_typer(sub.sub_app, name='sub')\n",
    )
    sub_py = _write(sib_pkg / "sub.py", "import typer\nsub_app = typer.Typer()\n")

    orig_resolve = Path.resolve

    def _boom_resolve(self: Path, strict: bool = False) -> Path:
        if self.name == "sub.py":
            raise OSError("simulated ELOOP")
        return orig_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", _boom_resolve)
    errs: list[str] = []
    _extract_python_cli_model(main_cli, "# CLI\n", errors=errs)
    assert sub_py.exists()
    assert any("sibling 'sub.py' could not be resolved" in e for e in errs)
