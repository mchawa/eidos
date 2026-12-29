"""Wave 2 Group C regression tests for PARSE-1,2,4,5,6,7,8,9,10,11,12,13,14 and Mini-Refactor #4a."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any

from eidos.core.lifecycle.audit import AuditEngine
from eidos.core.lifecycle.delta_expectations import _evaluate_declarative_postcondition
from eidos.core.lifecycle.delta_verifier import verify_delta_mutations
from eidos.core.lifecycle.memory import add_memory
from eidos.core.lifecycle.memory.format import sanitize_memory_markdown_body
from eidos.core.spec.contracts.dsl_parsers import parse_sql_ddl_declarations
from eidos.core.spec.contracts.parity import ContractParityValidator
from eidos.core.spec.contracts.schema import verify_avro_contract, verify_sql_ddl_contract
from eidos.core.spec.contracts.source_cli import (
    _parse_graphql_file_checked,
    _parse_proto_file_checked,
    _validate_sql_ddl_file,
)
from eidos.core.spec.contracts.source_parity import verify_websocket_contract
from eidos.core.spec.contracts.source_rpc import (
    _extract_trpc_file_procedures_ast,
    verify_mcp_contract,
    verify_trpc_contract,
)
from eidos.core.spec.contracts.sql_lexer import tokenize_sql
from eidos.core.spec.markdown_blocks import (
    is_matching_fence_close,
    neutralize_inline_tilde_spans,
)
from eidos.core.spec.mermaid_validator import extract_mermaid_blocks
from eidos.core.spec.models import SpecDocument, ValidationReport
from eidos.core.spec.parser import (
    scan_markdown_h2_sections,
    strip_markdown_comments,
    strip_markdown_fenced_blocks,
)
from eidos.core.spec.surface_validator import PublicSurfaceValidator


def _contract_doc(tmp_path: Path, doc_id: str, protocol: str, spec_file: str, body: str) -> SpecDocument:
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
            "specification_file": spec_file,
        },
        body=body,
    )


# ---------------------------------------------------------------------------
# PARSE-1 & PARSE-2: SQL Lexer MySQL \' lookahead & T-SQL TRY/CATCH
# ---------------------------------------------------------------------------


def test_parse1_mysql_escaped_quotes_and_pg_trailing_backslash(tmp_path: Path) -> None:
    """PARSE-1: MySQL \\' literals never close prematurely while PG/SQLite trailing-backslash literals stay intact."""
    sql_comment = "CREATE TABLE t1 (msg VARCHAR(255) COMMENT 'Use \\'foo\\' here');\nCREATE TABLE t2 (id INT);\n"
    f1 = tmp_path / "s1.sql"
    f1.write_text(sql_comment, encoding="utf-8")
    r1 = ValidationReport()
    _validate_sql_ddl_file(_contract_doc(tmp_path, "CTR-DB1", "sql_ddl", "s1.sql", ""), f1, r1)
    assert r1.broken_references == []
    assert [full for full, _ in parse_sql_ddl_declarations(sql_comment)] == ["t1", "t2"]

    # Paired MySQL literals with space after \' must not swallow intermediate tables (incl. \\ and '' after \')
    sql_paired = (
        "CREATE TABLE t1 (c1 TEXT COMMENT 'a \\' b', c2 TEXT COMMENT 'a \\', b', "
        "c3 TEXT COMMENT 'Use \\' or \\' here', c6 TEXT COMMENT 'a \\' b\\\\n''c');\n"
        "CREATE TABLE mid (id INT);\n"
        "CREATE TABLE t2 (c4 TEXT COMMENT 'c \\' d', c5 TEXT COMMENT 'tail \\' ');\n"
    )
    f2 = tmp_path / "s2.sql"
    f2.write_text(sql_paired, encoding="utf-8")
    r2 = ValidationReport()
    _validate_sql_ddl_file(_contract_doc(tmp_path, "CTR-DB2", "sql_ddl", "s2.sql", ""), f2, r2)
    assert r2.broken_references == []
    assert [full for full, _ in parse_sql_ddl_declarations(sql_paired)] == ["t1", "mid", "t2"]

    # PG/SQLite trailing-backslash literals remain cleanly closed
    pg_cases = (
        "CREATE TABLE pg_t (a TEXT DEFAULT '\\' NOT NULL, b TEXT DEFAULT '\\'::text, c TEXT DEFAULT '\\'||'a');\n"
        "INSERT INTO pg_t VALUES ('C:\\', 'next');\n"
        "SELECT * FROM pg_t WHERE a = '\\' OR b = 'x';\n"
        "SELECT '\\' 'concat', '\\';\n"
        "CREATE TABLE pg_after (id INT);\n"
    )
    assert [full for full, _ in parse_sql_ddl_declarations(pg_cases)] == ["pg_t", "pg_after"]
    pg_strings = [
        t.text for t in tokenize_sql("SELECT '\\' NOT NULL, 'C:\\', 'next', 'Use \\'foo\\' here'") if t.kind == "string"
    ]
    assert pg_strings == ["\\", "C:\\", "next", "Use 'foo' here"]

    # O(N) guard on repeated backslash-quote + space sequences
    is_inst = "coverage" in sys.modules or sys.gettrace() is not None or bool(os.environ.get("PYTEST_XDIST_WORKER"))
    budget_s = 2.5 if is_inst else 0.5
    t0 = time.perf_counter()
    tokenize_sql("'\\' " * 5_000)
    tokenize_sql("'" + "\\' " * 5_000)
    assert time.perf_counter() - t0 < budget_s


def test_parse2_tsql_try_catch_without_outer_begin_and_case_operator_sanity(tmp_path: Path) -> None:
    """PARSE-2: T-SQL END TRY followed by BEGIN CATCH stays scoped to the procedure; CASE -1 stays valid."""
    tsql = (
        "CREATE PROCEDURE dbo.sync_data AS\n"
        "BEGIN TRY\n"
        "  SELECT 1;\n"
        "END TRY\n"
        "BEGIN CATCH\n"
        "  CREATE TABLE #err_log (msg NVARCHAR(MAX));\n"
        "  CREATE TABLE dbo.temp_scratch (id INT);\n"
        "END CATCH;\n"
        "CREATE PROCEDURE dbo.sync_semi AS\n"
        "BEGIN TRY\n"
        "  SELECT 2;\n"
        "END TRY;\n"
        "BEGIN CATCH\n"
        "  CREATE TABLE #err_semi (id INT);\n"
        "END CATCH;\n"
        "BEGIN TRY\n"
        "  SELECT 3;\n"
        "END TRY\n"
        "BEGIN CATCH\n"
        "  CREATE TABLE #standalone_catch (id INT);\n"
        "END CATCH;\n"
        "CREATE TABLE dbo.real_orders (id INT);\n"
    )
    assert [full for full, _ in parse_sql_ddl_declarations(tsql)] == [
        "dbo.sync_data",
        "dbo.sync_semi",
        "dbo.real_orders",
    ]

    sql_file = tmp_path / "sync.sql"
    sql_file.write_text(
        "CREATE PROCEDURE dbo.sync_data AS\n"
        "BEGIN TRY\nSELECT 1;\nEND TRY\n"
        "BEGIN CATCH\nCREATE TABLE #err_log (msg NVARCHAR(MAX));\nCREATE TABLE dbo.temp_scratch (id INT);\nEND CATCH;\n",
        encoding="utf-8",
    )
    doc = _contract_doc(tmp_path, "CTR-TSQL", "sql_ddl", "sync.sql", "# DB\n\n## Objects\n* `dbo.sync_data`\n")
    rep = ValidationReport()
    verify_sql_ddl_contract(doc, sql_file, rep)
    assert rep.broken_references == []

    # PARSE-3 was rejected: valid CASE -1 WHEN -1 THEN 'a' END must keep balancing END cleanly
    case_sql = "CREATE PROCEDURE p() BEGIN SELECT CASE -1 WHEN -1 THEN 'a' END; END; CREATE TABLE orders (id INT);"
    assert [full for full, _ in parse_sql_ddl_declarations(case_sql)] == ["p", "orders"]


# ---------------------------------------------------------------------------
# PARSE-4 & PARSE-5: Python MCP and 6-language REST HTTP fail-closed syntax
# ---------------------------------------------------------------------------


def test_parse4_python_mcp_syntax_error_fails_closed(tmp_path: Path) -> None:
    """PARSE-4: Syntax-broken Python MCP server fails closed instead of silently returning zero errors."""
    broken_py = tmp_path / "server.py"
    broken_py.write_text("def broken(:\n    pass\n", encoding="utf-8")
    doc = _contract_doc(tmp_path, "CTR-MCP", "mcp", "server.py", "# MCP\n")
    rep = ValidationReport()
    verify_mcp_contract(doc, broken_py, rep)
    assert any("Invalid MCP specification_file" in e and "server.py" in e for e in rep.broken_references)

    valid_empty_py = tmp_path / "empty_server.py"
    valid_empty_py.write_text("def helper():\n    return 1\n", encoding="utf-8")
    rep_ok = ValidationReport()
    verify_mcp_contract(doc, valid_empty_py, rep_ok)
    assert rep_ok.broken_references == []


def test_parse5_rest_http_polyglot_syntax_errors_fail_closed(tmp_path: Path) -> None:
    """PARSE-5: Syntax-broken .go, .rs, .java, .kt, .kts, and .cs REST controllers fail closed."""
    validator = ContractParityValidator()
    broken_samples = {
        "ctrl.go": "package main\nfunc broken( {",
        "ctrl.rs": "fn broken( {",
        "ctrl.java": "class Broken { void m() {",
        "ctrl.kt": "fun broken( {",
        "ctrl.kts": "fun broken( {",
        "ctrl.cs": "class Broken { void M( {",
    }
    for fname, src in broken_samples.items():
        p = tmp_path / fname
        p.write_text(src, encoding="utf-8")
        doc = _contract_doc(tmp_path, f"CTR-{fname}", "rest_http", fname, "# API\n")
        rep = ValidationReport()
        validator._verify_rest_http_contract(doc, p, rep)
        assert any("Invalid REST HTTP specification_file" in e and fname in e for e in rep.broken_references), (
            f"Expected fail-closed syntax error for {fname}, got: {rep.broken_references}"
        )

    valid_samples = {
        "ok.go": "package main\nfunc ok() {}\n",
        "ok.rs": "fn ok() {}\n",
        "ok.java": "class Ok { void m() {} }\n",
        "ok.kt": "fun ok() {}\n",
        "ok.kts": "fun ok() {}\n",
        "ok.cs": "class Ok { void M() {} }\n",
    }
    for fname, src in valid_samples.items():
        p = tmp_path / fname
        p.write_text(src, encoding="utf-8")
        doc = _contract_doc(tmp_path, f"CTR-{fname}", "rest_http", fname, "# API\n")
        rep = ValidationReport()
        validator._verify_rest_http_contract(doc, p, rep)
        assert rep.broken_references == [], f"Unexpected error on valid {fname}: {rep.broken_references}"


# ---------------------------------------------------------------------------
# PARSE-6: Fail-closed .avdl, .graphql, .proto, .prisma lexical/balance checks
# ---------------------------------------------------------------------------


def test_parse6_dsl_lexical_and_delimiter_fail_closed(tmp_path: Path) -> None:
    """PARSE-6: Malformed .avdl, .graphql, .proto, and .prisma fail closed on unclosed strings/comments/delimiters."""
    # 1. Avro .avdl
    for name, content, expect_sub in (
        ("garbage.avdl", "{{{ not valid avdl", "unclosed '{'"),
        ("unclosed.avdl", "protocol Broken {\n  record R {\n", "unclosed '{'"),
        ("unmatched.avdl", "protocol P { } }", "unmatched '}'"),
        ("cmt.avdl", "protocol P { /* unclosed", "unclosed block comment"),
        ("str.avdl", 'protocol P { @namespace("unterminated\n}', "unterminated string literal"),
        ("str_bs_eof.avdl", 'protocol P { @namespace("eof\\', "unterminated string literal"),
        ("bt.avdl", "protocol P { record `unterminated {} }", "unterminated quoted identifier"),
        ("bt_nl.avdl", "protocol P { record `unterminated\n{} }", "unterminated quoted identifier"),
    ):
        f = tmp_path / name
        f.write_text(content, encoding="utf-8")
        doc = _contract_doc(tmp_path, "CTR-AVDL", "avro", name, "# Avro\n* `Broken`\n* `R`\n* `P`\n")
        rep = ValidationReport()
        verify_avro_contract(doc, f, rep)
        assert any("Invalid Avro specification_file" in e and expect_sub in e for e in rep.broken_references), (
            f"{name}: expected {expect_sub!r}, got {rep.broken_references}"
        )

    good_avdl = tmp_path / "good.avdl"
    good_avdl.write_text(
        '// header\n/* block */\n@namespace("com.acme\\"v1")\nprotocol Demo {\n  record `Item` { string `n``ame`; }\n}\n',
        encoding="utf-8",
    )
    rep_avdl_ok = ValidationReport()
    verify_avro_contract(
        _contract_doc(tmp_path, "CTR-AVDL-OK", "avro", "good.avdl", "# Avro\n* `Demo`\n* `Item`\n"),
        good_avdl,
        rep_avdl_ok,
    )
    assert rep_avdl_ok.broken_references == []

    # 2. GraphQL .graphql
    for name, content, expect_sub in (
        ("blk.graphql", '"""unterminated\ntype Query { hello: String }', "unterminated block string"),
        ("str.graphql", '"unterminated\ntype Query { hello: String }', "unterminated string literal"),
    ):
        f = tmp_path / name
        f.write_text(content, encoding="utf-8")
        rep = ValidationReport()
        res = _parse_graphql_file_checked(_contract_doc(tmp_path, "CTR-GQL", "graphql", name, ""), f, rep)
        assert res is None
        assert any("Invalid GraphQL specification_file" in e and expect_sub in e for e in rep.broken_references)

    good_gql = tmp_path / "good.graphql"
    good_gql.write_text('# comment\n"""doc with \\""" escaped"""\ntype Query { hello: String }\n', encoding="utf-8")
    rep_gql_ok = ValidationReport()
    assert (
        _parse_graphql_file_checked(
            _contract_doc(tmp_path, "CTR-GQL-OK", "graphql", "good.graphql", ""), good_gql, rep_gql_ok
        )
        is not None
    )
    assert rep_gql_ok.broken_references == []

    # 3. Protobuf .proto
    for name, content, expect_sub in (
        ("cmt.proto", 'syntax = "proto3";\n/* unclosed', "unclosed block comment"),
        ("dstr.proto", 'syntax = "proto3;\nmessage Foo {}', "unterminated string literal"),
        ("sstr.proto", "syntax = 'proto3;\nmessage Foo {}", "unterminated string literal"),
    ):
        f = tmp_path / name
        f.write_text(content, encoding="utf-8")
        rep = ValidationReport()
        res = _parse_proto_file_checked(_contract_doc(tmp_path, "CTR-PROTO", "grpc", name, ""), f, rep)
        assert res is None
        assert any("Invalid Protobuf specification_file" in e and expect_sub in e for e in rep.broken_references)

    # 4. Prisma .prisma
    for name, content, expect_sub in (
        ("cmt.prisma", "model User { id Int }\n/* unclosed", "unclosed block comment"),
        ("str.prisma", 'model User { name String @default("unterminated) }', "unterminated string literal"),
        ("paren.prisma", "model User { id Int @default(autoincrement( }", "unclosed '('"),
    ):
        f = tmp_path / name
        f.write_text(content, encoding="utf-8")
        rep = ValidationReport()
        _validate_sql_ddl_file(_contract_doc(tmp_path, "CTR-PRISMA", "sql_ddl", name, ""), f, rep)
        assert any("Invalid SQL/DDL specification_file" in e and expect_sub in e for e in rep.broken_references)


# ---------------------------------------------------------------------------
# PARSE-7: tRPC var-bound mergeRouters resolution
# ---------------------------------------------------------------------------


def test_parse7_trpc_var_bound_merge_routers_namespace(tmp_path: Path) -> None:
    """PARSE-7: Variable identifiers bound to mergeRouters(...) resolve cleanly under parent router namespaces."""
    ts_nested = (
        "const aRouter = router({ getA: publicProcedure.query(() => 'a') });\n"
        "const bRouter = router({ getB: publicProcedure.query(() => 'b') });\n"
        "const combined = mergeRouters(aRouter, bRouter);\n"
        "export const appRouter = router({ v1: combined });\n"
    )
    assert _extract_trpc_file_procedures_ast(ts_nested, ".ts") == [("getA", "v1.getA"), ("getB", "v1.getB")]

    router_file = tmp_path / "router.ts"
    router_file.write_text(ts_nested, encoding="utf-8")
    doc = _contract_doc(
        tmp_path,
        "CTR-TRPC",
        "trpc",
        "router.ts",
        "# tRPC\n\n## Procedures\n| Procedure | Kind |\n| --- | --- |\n| `v1.getA` | query |\n| `v1.getB` | query |\n",
    )
    rep = ValidationReport()
    verify_trpc_contract(doc, router_file, rep)
    assert rep.broken_references == []

    # Chained mergeRouters + spread + shorthand + top-level mergeRouters
    ts_chained = (
        "const a = router({ pA: publicProcedure.query(() => 1) });\n"
        "const b = router({ pB: publicProcedure.query(() => 2) });\n"
        "const c = router({ pC: publicProcedure.query(() => 3) });\n"
        "const m1 = mergeRouters(a, b);\n"
        "const m2 = mergeRouters(m1, c);\n"
        "export const appRouter = router({ api: m2 });\n"
    )
    assert _extract_trpc_file_procedures_ast(ts_chained, ".ts") == [
        ("pA", "api.pA"),
        ("pB", "api.pB"),
        ("pC", "api.pC"),
    ]

    ts_spread = (
        "const a = router({ pA: publicProcedure.query(() => 1) });\n"
        "const b = router({ pB: publicProcedure.query(() => 2) });\n"
        "const combined = mergeRouters(a, b);\n"
        "export const appRouter = router({ ...combined });\n"
    )
    assert _extract_trpc_file_procedures_ast(ts_spread, ".ts") == [("pA", "pA"), ("pB", "pB")]

    ts_shorthand = (
        "const a = router({ pA: publicProcedure.query(() => 1) });\n"
        "const combined = mergeRouters(a);\n"
        "export const appRouter = router({ combined });\n"
    )
    assert _extract_trpc_file_procedures_ast(ts_shorthand, ".ts") == [("pA", "combined.pA")]


# ---------------------------------------------------------------------------
# PARSE-8, PARSE-9, PARSE-10: SpecDelta audit, add verification, expectations
# ---------------------------------------------------------------------------


def test_parse8_audit_delta_malformed_mutations_fail_closed(tmp_path: Path) -> None:
    """PARSE-8: AuditEngine.audit_delta fails closed (status='ERROR', is_clean=False) on malformed mutations."""
    eidos_dir = tmp_path / "eidos"
    deltas_dir = eidos_dir / "deltas"
    deltas_dir.mkdir(parents=True)
    engine = AuditEngine(repo_root=tmp_path, eidos_dir=eidos_dir)

    for idx, mut_yaml in enumerate(
        ("mutations: null", "mutations: 42", 'mutations: "remove CMP-OLD"', 'mutations:\n  - "remove CMP-OLD"')
    ):
        dfile = deltas_dir / f"dlt-2026-90{idx}-bad.md"
        dfile.write_text(
            f"---\ntype: delta/mutation\nid: DLT-2026-90{idx}-BAD\ntitle: Bad\nstatus: proposed\n"
            f"intent:\n  kind: bug\n  motivation: Test.\n{mut_yaml}\n---\n# Bad\n",
            encoding="utf-8",
        )
        res = engine.audit_delta(str(dfile))
        assert res.status == "ERROR"
        assert res.is_clean is False
        assert res.error_message and "mutations" in res.error_message


def test_parse9_delta_verifier_add_validates_utf8_and_frontmatter(tmp_path: Path) -> None:
    """PARSE-9: op=='add' on path targets verifies UTF-8 and valid YAML frontmatter even without expect:."""
    eidos_dir = tmp_path / "eidos"
    cmp_dir = eidos_dir / "architecture" / "components"
    deltas_dir = eidos_dir / "deltas"
    cmp_dir.mkdir(parents=True)
    deltas_dir.mkdir(parents=True)

    # 1. Binary non-UTF-8 .md target
    bin_md = cmp_dir / "broken_bin.md"
    bin_md.write_bytes(b"\xff\xfe\x00\x01binary garbage")
    dlt_bin = deltas_dir / "dlt-2026-910-bin.md"
    dlt_bin.write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-910-BIN\ntitle: Add Bin\nstatus: proposed\n"
        "intent:\n  kind: feature\n  motivation: Add spec.\n"
        "mutations:\n  - operation: add\n    target: architecture/components/broken_bin.md\n---\n# Add\n",
        encoding="utf-8",
    )
    ok_bin, _msg, rep_bin = verify_delta_mutations(eidos_dir, "DLT-2026-910-BIN")
    assert ok_bin is False and rep_bin is not None
    assert rep_bin.mutations[0].verified is False and rep_bin.mutations[0].status == "UNMODIFIED"

    # 2. Invalid YAML frontmatter .md target
    yaml_md = cmp_dir / "broken_yaml.md"
    yaml_md.write_text("---\ntype: tech/component\nid: [unclosed yaml\n---\n# Broken\n", encoding="utf-8")
    dlt_yaml = deltas_dir / "dlt-2026-911-yaml.md"
    dlt_yaml.write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-911-YAML\ntitle: Add Bad YAML\nstatus: proposed\n"
        "intent:\n  kind: feature\n  motivation: Add spec.\n"
        "mutations:\n  - operation: add\n    target: architecture/components/broken_yaml.md\n---\n# Add\n",
        encoding="utf-8",
    )
    ok_yaml, _msg, rep_yaml = verify_delta_mutations(eidos_dir, "DLT-2026-911-YAML")
    assert ok_yaml is False and rep_yaml is not None
    assert rep_yaml.mutations[0].verified is False and rep_yaml.mutations[0].status == "UNMODIFIED"

    # 3. Non-.md binary target
    bin_yaml = cmp_dir / "raw.yaml"
    bin_yaml.write_bytes(b"\xff\xfe\x00\x01")
    dlt_nonmd = deltas_dir / "dlt-2026-912-nonmd.md"
    dlt_nonmd.write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-912-NONMD\ntitle: Add Raw\nstatus: proposed\n"
        "intent:\n  kind: feature\n  motivation: Add raw.\n"
        "mutations:\n  - operation: add\n    target: architecture/components/raw.yaml\n---\n# Add\n",
        encoding="utf-8",
    )
    ok_nonmd, _msg, rep_nonmd = verify_delta_mutations(eidos_dir, "DLT-2026-912-NONMD")
    assert ok_nonmd is False and rep_nonmd is not None

    # 4. Valid UTF-8 spec with valid YAML frontmatter passes
    good_md = cmp_dir / "good.md"
    good_md.write_text(
        "---\ntype: tech/component\nid: CMP-GOOD\ntitle: Good\nstatus: active\ncontainer: CNT-X\n---\n# Good\n",
        encoding="utf-8",
    )
    dlt_good = deltas_dir / "dlt-2026-913-good.md"
    dlt_good.write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-913-GOOD\ntitle: Add Good\nstatus: proposed\n"
        "intent:\n  kind: feature\n  motivation: Add good.\n"
        "mutations:\n  - operation: add\n    target: architecture/components/good.md\n---\n# Add\n",
        encoding="utf-8",
    )
    ok_good, msg_good, rep_good = verify_delta_mutations(eidos_dir, "DLT-2026-913-GOOD")
    assert ok_good is True, msg_good
    assert rep_good is not None and rep_good.mutations[0].status == "FOUND"


def test_parse10_delta_expectations_scalar_list_correlation_and_null_projection(tmp_path: Path) -> None:
    """PARSE-10: Scalar-list correlated selectors and single-key None projections on list-of-dicts work cleanly."""
    dummy = tmp_path / "cnt.md"
    fm_ok: dict[str, Any] = {
        "decisions": [
            {"id": "DEC-001", "status": "accepted", "superseded_by": None, "tags": ["alpha", "beta"]},
            {"id": "DEC-002", "status": "accepted", "superseded_by": None, "tags": ["gamma"]},
        ],
        "empty_list": [],
    }
    specs_ok = {"CNT-X": (dummy, "tech/container", fm_ok)}

    # 1. Multi-key correlated scalar-list expectation passes when every required ID satisfies sibling constraints
    assert (
        _evaluate_declarative_postcondition(
            {"expect": {"frontmatter": {"decisions.id": ["DEC-001", "DEC-002"], "decisions.status": "accepted"}}},
            "CNT-X",
            specs_ok,
            {},
        )
        is True
    )

    # Fails if one required ID fails the sibling constraint
    fm_mismatch: dict[str, Any] = {
        "decisions": [
            {"id": "DEC-001", "status": "accepted", "superseded_by": None},
            {"id": "DEC-002", "status": "proposed", "superseded_by": "DEC-003"},
        ]
    }
    specs_mm = {"CNT-X": (dummy, "tech/container", fm_mismatch)}
    assert (
        _evaluate_declarative_postcondition(
            {"expect": {"frontmatter": {"decisions.id": ["DEC-001", "DEC-002"], "decisions.status": "accepted"}}},
            "CNT-X",
            specs_mm,
            {},
        )
        is False
    )

    # List-valued field (tags) still enforces strict single-element correlation
    assert (
        _evaluate_declarative_postcondition(
            {"expect": {"frontmatter": {"decisions.id": "DEC-001", "decisions.tags": ["alpha", "gamma"]}}},
            "CNT-X",
            specs_ok,
            {},
        )
        is False
    )

    # 2. Single-key null expectation passes when all projected list-of-dicts elements are None/absent
    assert (
        _evaluate_declarative_postcondition(
            {"expect": {"frontmatter": {"decisions.superseded_by": None}}},
            "CNT-X",
            specs_ok,
            {},
        )
        is True
    )

    # Single-key null fails when any element has a non-None value, reporting frontmatter.decisions.superseded_by
    diag: list[str] = []
    assert (
        _evaluate_declarative_postcondition(
            {"expect": {"frontmatter": {"decisions.superseded_by": None}}},
            "CNT-X",
            specs_mm,
            {},
            diagnostics=diag,
        )
        is False
    )
    assert any("frontmatter.decisions.superseded_by" in d for d in diag)

    # Direct empty list is NOT None
    assert (
        _evaluate_declarative_postcondition(
            {"expect": {"frontmatter": {"empty_list": None}}},
            "CNT-X",
            specs_ok,
            {},
        )
        is False
    )


# ---------------------------------------------------------------------------
# PARSE-11, PARSE-12, PARSE-14: Unified CommonMark scanning & Memory format
# ---------------------------------------------------------------------------


def test_parse11_parse12_unified_commonmark_fences_comments_and_mermaid(tmp_path: Path) -> None:
    """PARSE-11 & PARSE-12: <=3-space close-fence rule, list/blockquote-nested fences, and O(N) comment stripping."""
    # CommonMark <=3-space fence-close rule
    assert is_matching_fence_close("```", "`", 3) is True
    assert is_matching_fence_close("   ```  ", "`", 3) is True
    assert is_matching_fence_close("    ```", "`", 3) is False
    assert is_matching_fence_close("\t```", "`", 3) is False
    assert is_matching_fence_close(" \t```", "`", 3) is False
    assert is_matching_fence_close("```", "", 3) is False
    assert is_matching_fence_close("```", "`", 0) is False

    # Mermaid extraction: list-nested fence and 4-space inner ``` never corrupt ~~~...~~~
    m1 = extract_mermaid_blocks("- ```mermaid\n  flowchart TD\n  ~~~A~~~ --> B\n  ```\n")
    assert len(m1) == 1 and "\\~~~" not in m1[0].code and "~~~A~~~ --> B" in m1[0].code

    m2 = extract_mermaid_blocks('```mermaid\nflowchart TD\n  A["```\n    ```\n~~~test~~~"] --> B\n```\n')
    assert len(m2) == 1 and "\\~~~" not in m2[0].code and "~~~test~~~" in m2[0].code

    # List continuation, ordered list, blockquote+bullet, tab bullet, thematic break, real bullet tilde span
    assert "\\~~~" not in neutralize_inline_tilde_spans("- item\n\n    ```mermaid\n    ~~~A~~~\n    ```\n")
    assert "\\~~~" not in neutralize_inline_tilde_spans("10. ```mermaid\n    ~~~A~~~\n    ```\n")
    assert "\\~~~" not in neutralize_inline_tilde_spans("> - ```mermaid\n>\n>   ~~~A~~~\n>   ```\n")
    assert "\\~~~" not in neutralize_inline_tilde_spans("-\t```mermaid\n \t~~~A~~~\n \t```\n")
    assert neutralize_inline_tilde_spans(">\t~~~strike~~~\n") == ">\t\\~~~strike~~~\n"
    assert neutralize_inline_tilde_spans("10x\n10.x\n-\n  ~~~strike~~~\n") == "10x\n10.x\n-\n  \\~~~strike~~~\n"
    assert neutralize_inline_tilde_spans("-     ~~~indented~~~\n") == "-     ~~~indented~~~\n"
    assert neutralize_inline_tilde_spans("> ```\n> ~~~in~~~\n\n~~~out~~~\n") == "> ```\n> ~~~in~~~\n\n\\~~~out~~~\n"
    assert neutralize_inline_tilde_spans("> ```\n> ~~~in~~~\n~~~out~~~\n") == "> ```\n> ~~~in~~~\n\\~~~out~~~\n"
    assert neutralize_inline_tilde_spans("- ```\n  ~~~in~~~\n~~~out~~~\n") == "- ```\n  ~~~in~~~\n\\~~~out~~~\n"
    assert neutralize_inline_tilde_spans("- ~~~strike~~~\n") == "- \\~~~strike~~~\n"
    assert neutralize_inline_tilde_spans("- - -\n~~~strike~~~\n") == "- - -\n\\~~~strike~~~\n"

    # strip_markdown_comments never swallows doc tail after <!-- inside bullet/blockquote/4-space fences
    bullet_comment_doc = "## Endpoints\n- `GET /users`\n- ```html\n  <!-- unclosed\n  ```\n- `GET /orders`\n"
    stripped_c = strip_markdown_comments(bullet_comment_doc)
    assert "- `GET /orders`" in stripped_c
    assert "<!-- unclosed" in stripped_c

    bq_comment_doc = "> ```html\n> <!-- unclosed\n> ```\nKeep tail\n"
    assert "Keep tail" in strip_markdown_comments(bq_comment_doc)

    # Backtick inside HTML comment and unclosed backtick before comment stay O(N) and accurate
    assert "`<!-- keep -->`" in strip_markdown_comments("A <!-- ` --> B `<!-- keep -->` C\n")
    assert strip_markdown_comments("A ` B <!-- drop --> C\n") == "A ` B  C\n"

    # strip_markdown_fenced_blocks strips bullet-nested, blockquote-nested, and 4-space-inner-``` fences
    nested_fences = (
        "Top\n"
        "> ```markdown\n> `DELETE /also-not-real`\n> ```\n"
        "- ```python\n  `ghost_fn()`\n  ```\n"
        "```markdown\n    ```\n`DELETE /ghost-inside-fence`\n```\n"
        "Bottom\n"
    )
    stripped_f = strip_markdown_fenced_blocks(nested_fences)
    assert "Top" in stripped_f and "Bottom" in stripped_f
    assert "DELETE /also-not-real" not in stripped_f
    assert "ghost_fn" not in stripped_f
    assert "DELETE /ghost-inside-fence" not in stripped_f

    # PublicSurfaceValidator & OpenAPI contract parity see zero phantom drift from nested/4-space fences
    spec_yaml = tmp_path / "openapi.yaml"
    spec_yaml.write_text(
        "openapi: 3.1.0\ninfo:\n  title: Demo\n  version: 1.0.0\npaths:\n  /users:\n    get:\n      responses:\n        '200':\n          description: ok\n",
        encoding="utf-8",
    )
    oa_doc = _contract_doc(
        tmp_path,
        "CTR-OA",
        "rest_openapi",
        "openapi.yaml",
        "# API\n\n## Endpoints\n* `GET /users`\n\n> ```markdown\n> `DELETE /also-not-real`\n> ```\n\n"
        "```markdown\n    ```\n`DELETE /ghost-inside-fence`\n```\n",
    )
    oa_rep = ValidationReport()
    ContractParityValidator()._verify_rest_openapi_contract(oa_doc, spec_yaml, oa_rep)
    assert oa_rep.broken_references == []

    py_src = tmp_path / "mod.py"
    py_src.write_text("def real_fn() -> int:\n    return 1\n", encoding="utf-8")
    comp_doc = SpecDocument(
        file_path=tmp_path / "cmp.md",
        doc_type="tech/component",
        doc_id="CMP-DEMO",
        title="Demo",
        frontmatter={
            "type": "tech/component",
            "id": "CMP-DEMO",
            "title": "Demo",
            "status": "active",
            "container": "CNT-DEMO",
            "source_path": "mod.py",
        },
        body=(
            "# Demo\n\n## Public Surface\n- `real_fn()`\n\n"
            "## Examples\n- ```python\n  `ghost_fn()`\n  ```\n\n"
            "> ```python\n> `ghost_bq()`\n> ```\n\n"
            "```python\n    ```\n`ghost_4sp()`\n```\n"
        ),
    )
    ps_rep = ValidationReport()
    PublicSurfaceValidator()._verify_entity_public_surface(comp_doc, tmp_path, tmp_path, ps_rep)
    assert ps_rep.broken_references == []

    # Strictly O(N) performance check on adversarial parser.py inputs (INV-MARKDOWN-LINEAR-TIME-SCANNING)
    is_inst = "coverage" in sys.modules or sys.gettrace() is not None or bool(os.environ.get("PYTEST_XDIST_WORKER"))
    budget_s = 2.5 if is_inst else 0.35
    t0 = time.perf_counter()
    secs_many, _ = scan_markdown_h2_sections("````a\n" * 6 + "```\n~~~\n## Real\nBody\n")
    assert any(h == "Real" for h, _ in secs_many)
    scan_markdown_h2_sections("```a\n" * 4_000 + "## Real\nBody\n")
    strip_markdown_comments("` " * 6_000 + "<!-- x -->\n")
    neutralize_inline_tilde_spans("- " * 1_500 + "\n" * 1_500 + "~~~x~~~\n")
    assert time.perf_counter() - t0 < budget_s


def test_parse13_auth_negation_precedence_and_websocket_contrast_clauses(tmp_path: Path) -> None:
    """PARSE-13: Negated AllowAnonymous returns authorize, and WebSocket strips contrast clauses before auth parsing."""
    parse_auth = ContractParityValidator._parse_doc_auth_expectation
    assert parse_auth("| GET | /x | not AllowAnonymous |", "not AllowAnonymous") == ("authorize", (), ())
    assert parse_auth("| GET | /x | No AllowAnonymous |", "No AllowAnonymous") == ("authorize", (), ())
    assert parse_auth("| GET | /x | not [AllowAnonymous] |", "not [AllowAnonymous]") == ("authorize", (), ())
    assert parse_auth(
        '| GET | /x | [Authorize(Roles="Admin")] (not AllowAnonymous) |',
        '[Authorize(Roles="Admin")] (not AllowAnonymous)',
    ) == ("authorize", (), ("Admin",))
    assert parse_auth(
        '| GET | /x | [Authorize(Policy="Ops")] | not AllowAnonymous |',
        "not AllowAnonymous",
    ) == ("authorize", ("Ops",), ())
    assert parse_auth("| GET | /health | [AllowAnonymous] |", "[AllowAnonymous]") == ("allow_anonymous", (), ())

    hub_cs = tmp_path / "ChatHub.cs"
    hub_cs.write_text(
        "[Authorize]\npublic class ChatHub : Hub {\n  public Task SendMessage(string msg) => Task.CompletedTask;\n}\n",
        encoding="utf-8",
    )
    ws_body = (
        "# Chat Hub\n\n## Methods\n"
        "| Method | Notes |\n| --- | --- |\n"
        "| `SendMessage` | Requires `[Authorize]` (not `[AllowAnonymous]`) |\n\n"
        "| Method | Auth |\n| --- | --- |\n"
        "| `SendMessage` | `[Authorize]` (unlike `[AllowAnonymous]`) |\n"
    )
    doc_ws = _contract_doc(tmp_path, "CTR-WS", "websocket", "ChatHub.cs", ws_body)
    rep_ws = ValidationReport()
    verify_websocket_contract(doc_ws, hub_cs, rep_ws, parse_doc_auth=parse_auth)
    assert rep_ws.broken_references == []


def test_parse14_memory_sanitization_setext_space_tab_and_4space_fence(tmp_path: Path) -> None:
    """PARSE-14: sanitize_memory_markdown_body & add_memory handle 1-2 char Setext, space+tab indents, and 4-space fences."""
    eidos_dir = tmp_path / "eidos"
    eidos_dir.mkdir()

    for idx, guidance in enumerate(
        (
            "Summary\n==\nUse uv run pytest.",
            "Summary\n=\nUse uv run pytest.",
            "Summary\n--\nUse uv run pytest.",
            "Summary\n-\nUse uv run pytest.",
            "Step 1.\n\n \tindented via space+tab",
            "Step 1.\n\n  \tindented via two spaces+tab",
            "Step 1.\n\n   \tindented via three spaces+tab",
            "```markdown\n    ```\n<div>raw</div>\n```",
        )
    ):
        res = add_memory(eidos_dir, title=f"Mem {idx}", guidance=guidance, use_semantic=False)
        assert res["id"].startswith("MEM-")

    sanitized_fence = sanitize_memory_markdown_body("```markdown\n    ```\n<div>raw</div>\n```")
    assert sanitized_fence == "````markdown\n    ```\n<div>raw</div>\n````"

    sanitized_indented_fence = sanitize_memory_markdown_body("    ```python\n    x = 1\n    ```")
    assert sanitized_indented_fence == "```python\n    x = 1\n```"
