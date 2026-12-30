"""Comprehensive PostgreSQL, SQLite, MySQL, T-SQL corpus and linear-time tests for sql_lexer.py (Phase 3.3)."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

from eidos.core.spec.contracts.dsl_parsers import DslToken, parse_sql_ddl_declarations, tokenize_dsl
from eidos.core.spec.contracts.schema import verify_sql_ddl_contract
from eidos.core.spec.contracts.sql_lexer import (
    SqlLexerState,
    SqlToken,
    match_dollar_quote_delim,
    parse_sql_create_declaration,
    skip_block_comment,
    split_sql_tokens_into_statements,
    split_sql_top_level_statements,
    tokenize_sql,
    try_scan_bracket_ident,
)
from eidos.core.spec.models import SpecDocument, ValidationReport


def _make_sql_contract_doc(tmp_path: Path, doc_id: str, spec_rel: str, body: str) -> SpecDocument:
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
            "protocol": "sql_ddl",
            "container": "CNT-TEST",
            "specification_file": spec_rel,
        },
        body=body,
    )


def test_sql_lexer_token_spans_and_explicit_states() -> None:
    """Verify SqlToken spans, line numbers, smart escaping, comments, identifiers, and shared tokenize_dsl delegation."""
    assert SqlLexerState.NORMAL.value == "normal"
    assert SqlLexerState.DOLLAR_QUOTED_STRING.value == "dollar_quoted_string"

    # 1. Standard single-quoted strings, doubled quotes, E'...' escapes, and smart MySQL \' vs PG trailing backslash
    src = (
        "SELECT 'don''t', E'it\\'s\\\n''ok', 'C:\\\\', '\\'quoted\\'', 'a\\''b', 'a\\''', 'C:\\temp\\new', "
        "'\\' NOT NULL, '\\'::text, '\\'||'a', 'it\\'s inside', '\\'\\''"
    )
    toks = tokenize_sql(src)
    strings = [t for t in toks if t.kind == "string"]
    assert [t.text for t in strings] == [
        "don't",
        "it's\n'ok",
        "C:\\",
        "'quoted'",
        "a\\'b",
        "a\\'",
        "C:\\temp\\new",
        "\\",
        "\\",
        "\\",
        "a",
        "it's inside",
        "''",
    ]
    for tok in toks:
        assert 0 <= tok.start < tok.end <= len(src)
    assert src[strings[0].start : strings[0].end] == "'don''t'"
    assert src[strings[1].start : strings[1].end] == "E'it\\'s\\\n''ok'"

    # Unclosed strings, dollar quotes, and nested block comments terminate cleanly at EOF
    assert tokenize_sql("'unclosed")[0] == SqlToken("string", "unclosed", 0, 9, 1)
    assert tokenize_sql("E'unclosed\\")[0] == SqlToken("string", "unclosed\\", 0, 11, 1)
    assert tokenize_sql("$tag$unclosed\nbody")[0] == SqlToken("string", "unclosed\nbody", 0, 18, 1)
    assert tokenize_sql("/* outer /* inner\nstill comment") == []
    assert skip_block_comment("/* a\nb */ tail", 0, nested=False) == (9, 1)
    assert skip_block_comment("/* unclosed\nb", 0, nested=False) == (13, 1)

    # 2. Comments: -- line comments, MySQL # comments outside identifiers, T-SQL #temp / ##global, PG #> / #- operators
    comment_src = (
        "# header mysql comment\n"
        "-- standard comment\n"
        "/* outer /* inner\ncomment */ tail */\n"
        "SELECT col#1, app$v1$users, payload #> '{a}', payload #- '{b}' FROM #tmp_tbl JOIN tempdb..#dot_tmp;\n"
        "SELECT 42 # trailing hash comment\n"
        "END# immediate hash comment\n"
        "#--- banner divider at line start\n"
        "CREATE TABLE ##global_stage (id INT); -- eof comment without newline"
    )
    ctoks = tokenize_sql(comment_src)
    ident_texts = [t.text for t in ctoks if t.kind == "ident"]
    assert "col#1" in ident_texts
    assert "app$v1$users" in ident_texts
    assert "#tmp_tbl" in ident_texts
    assert "#dot_tmp" in ident_texts
    assert "##global_stage" in ident_texts
    assert "END" in ident_texts
    assert "header" not in ident_texts
    assert "trailing" not in ident_texts
    assert "immediate" not in ident_texts
    assert "banner" not in ident_texts
    assert "eof" not in ident_texts
    assert any(t.kind == "punct" and t.text == "#" for t in ctoks)
    assert any(t.kind == "number" and t.text == "42" for t in ctoks)

    # 3. Quoted identifiers ("...", `...`, [...]), JSONB subscript guard, and invalid dollar tags
    qsrc = '"a""b" `c``d` [e]]f] [] [a\nb] [a[b]] [unclosed payload[\'a]b\'] payload[ "x" ] $1 $ $bad!'
    qtoks = tokenize_sql(qsrc)
    quoted = [t.text for t in qtoks if t.kind == "quoted_ident"]
    assert quoted == ['a"b', "c`d", "e]f", "x"]
    assert [t.text for t in qtoks if t.kind == "string"] == ["a]b"]
    assert [t.text for t in qtoks if t.kind == "punct" and t.text == "$"] == ["$", "$", "$"]

    # 4. Shared tokenize_dsl delegation for double_quote_mode="ident" and nested_block_comments=True
    dsl_ident = tokenize_dsl(
        '"a""b" /* /* nested */ */ c', block_comments=True, double_quote_mode="ident", nested_block_comments=True
    )
    assert dsl_ident == [DslToken("quoted_ident", 'a"b', 1), DslToken("ident", "c", 1)]


def test_postgresql_migration_corpus(tmp_path: Path) -> None:
    """Real-world PostgreSQL migration: dollar-quoted PL/pgSQL, BEGIN ATOMIC, E'...', DEFAULT '\\', ENUM, MATERIALIZED VIEW, DO."""
    pg_sql = (
        "BEGIN;\n"
        "BEGIN TRANSACTION;\n"
        "BEGIN WORK;\n"
        "BEGIN ISOLATION LEVEL SERIALIZABLE READ ONLY DEFERRABLE;\n"
        "BEGIN READ WRITE;\n"
        "BEGIN DEFERRABLE;\n"
        "BEGIN NOT DEFERRABLE;\n"
        "CREATE TYPE billing.invoice_status AS ENUM ('draft', 'open', 'paid', 'void');\n"
        "CREATE UNLOGGED TABLE billing.events (\n"
        "  id BIGSERIAL PRIMARY KEY,\n"
        "  sep TEXT DEFAULT '\\' NOT NULL,\n"
        "  cast_sep TEXT DEFAULT '\\'::text,\n"
        "  concat_sep TEXT DEFAULT '\\'||'a',\n"
        "  pg_esc TEXT DEFAULT E'line1\\\nline2''s \\'quoted\\'',\n"
        "  payload JSONB NOT NULL\n"
        ");\n"
        "CREATE MATERIALIZED VIEW billing.mv_monthly_revenue AS\n"
        "  SELECT payload #> '{totals,usd}' AS total, payload #- '{debug}' AS clean\n"
        "  FROM billing.events;\n"
        "CREATE INDEX CONCURRENTLY idx_events_payload ON billing.events USING gin (payload);\n"
        "CREATE OR REPLACE FUNCTION billing.compute_tax(amount NUMERIC)\n"
        "RETURNS NUMERIC LANGUAGE plpgsql AS $fn$\n"
        "DECLARE\n"
        "  v_tax NUMERIC := 0;\n"
        "BEGIN\n"
        "  BEGIN\n"
        "    CREATE TEMP TABLE tmp_nested_plpgsql (id INT);\n"
        "    v_tax := amount * 0.1;\n"
        "  EXCEPTION WHEN OTHERS THEN\n"
        "    v_tax := 0;\n"
        "  END;\n"
        "  RETURN v_tax;\n"
        "END;\n"
        "$fn$;\n"
        "CREATE FUNCTION billing.add_one(x INT) RETURNS INT\n"
        "LANGUAGE SQL\n"
        "BEGIN ATOMIC\n"
        "  CREATE TEMP TABLE tmp_atomic_fn (id INT);\n"
        "  SELECT x + 1;\n"
        "END;\n"
        "DO $$\n"
        "BEGIN\n"
        "  CREATE TEMP TABLE tmp_do_anon (id INT);\n"
        "END\n"
        "$$;\n"
        "DO LANGUAGE plpgsql $mig$\n"
        "BEGIN\n"
        "  CREATE TABLE tmp_do_tagged (id INT);\n"
        "END;\n"
        "$mig$;\n"
        "CREATE CONSTRAINT TRIGGER tr_check_balance AFTER INSERT ON billing.events\n"
        "  FOR EACH ROW EXECUTE FUNCTION billing.compute_tax();\n"
        "CREATE EVENT TRIGGER tr_ddl_audit ON ddl_command_end\n"
        "  EXECUTE FUNCTION billing.compute_tax();\n"
        "CREATE AGGREGATE FUNCTION billing.agg_sum(INT) RETURNS INT AS $$ SELECT 1; $$ LANGUAGE sql;\n"
        "ALTER TABLE billing.events\n"
        "  ADD COLUMN begin TIMESTAMPTZ,\n"
        "  ALTER COLUMN sep SET DEFAULT '/',\n"
        "  DROP COLUMN IF EXISTS legacy_col;\n"
        "ALTER TABLE billing.events RENAME TO events_v2;\n"
        "DROP TABLE IF EXISTS billing.legacy_events;\n"
        "CREATE TABLE public.after_pg_corpus (id INT);\n"
        "COMMIT;\n"
    )

    stmts = split_sql_top_level_statements(pg_sql)
    heads = [s[0].text.upper() for s in stmts]
    assert heads.count("BEGIN") == 7
    assert heads.count("DO") == 2
    assert heads.count("ALTER") == 2
    assert heads.count("DROP") == 1
    assert heads[-1] == "COMMIT"

    decls = [full for full, _parts in parse_sql_ddl_declarations(pg_sql)]
    assert decls == [
        "billing.events",
        "billing.mv_monthly_revenue",
        "billing.compute_tax",
        "billing.add_one",
        "billing.agg_sum",
        "public.after_pg_corpus",
    ]

    # End-to-end verify_sql_ddl_contract integration check
    sql_file = tmp_path / "pg_mig.sql"
    sql_file.write_text(pg_sql, encoding="utf-8")
    doc = _make_sql_contract_doc(
        tmp_path,
        "CTR-PG-CORPUS",
        "pg_mig.sql",
        "# PG Migration\n\n## Objects\n"
        "* `billing.events`\n"
        "* `billing.mv_monthly_revenue`\n"
        "* `billing.compute_tax`\n"
        "* `billing.add_one`\n"
        "* `billing.agg_sum`\n"
        "* `public.after_pg_corpus`\n",
    )
    rep = ValidationReport()
    verify_sql_ddl_contract(doc, sql_file, rep)
    assert rep.broken_references == []


def test_sqlite_migration_corpus() -> None:
    """Real-world SQLite migration: VIRTUAL TABLE fts5, BEGIN IMMEDIATE/DEFERRED/EXCLUSIVE, WITHOUT ROWID, [quoted], triggers."""
    sqlite_sql = (
        "BEGIN IMMEDIATE;\n"
        "CREATE TABLE [kv_store] (\n"
        "  [key] TEXT PRIMARY KEY,\n"
        "  [value] BLOB NOT NULL,\n"
        "  sep TEXT DEFAULT '\\' NOT NULL\n"
        ") WITHOUT ROWID, STRICT;\n"
        "CREATE VIRTUAL TABLE IF NOT EXISTS [main].[docs_fts] USING fts5(title, body, tokenize='unicode61');\n"
        "CREATE TRIGGER [tr_kv_insert] AFTER INSERT ON [kv_store]\n"
        "BEGIN\n"
        "  CREATE TABLE tmp_sqlite_trigger (id INT);\n"
        "  INSERT INTO [docs_fts](title) VALUES (NEW.[key]);\n"
        "END;\n"
        "COMMIT;\n"
        "BEGIN DEFERRED;\n"
        "CREATE TEMP TABLE [scratch_items] (id INTEGER PRIMARY KEY);\n"
        "ALTER TABLE [kv_store] ADD COLUMN begin TEXT;\n"
        "ALTER TABLE [kv_store] RENAME TO [kv_store_v2];\n"
        "COMMIT;\n"
        "BEGIN EXCLUSIVE;\n"
        "CREATE VIEW [v_active_kv] AS\n"
        "  SELECT [key], CASE WHEN begin IS NOT NULL THEN begin ELSE 'none' END AS b FROM [kv_store_v2];\n"
        "DROP TABLE IF EXISTS [obsolete_kv];\n"
        "COMMIT;\n"
    )

    stmts = split_sql_top_level_statements(sqlite_sql)
    assert [s[0].text.upper() for s in stmts] == [
        "BEGIN",
        "CREATE",
        "CREATE",
        "CREATE",
        "COMMIT",
        "BEGIN",
        "CREATE",
        "ALTER",
        "ALTER",
        "COMMIT",
        "BEGIN",
        "CREATE",
        "DROP",
        "COMMIT",
    ]
    decls = [full for full, _parts in parse_sql_ddl_declarations(sqlite_sql)]
    assert decls == ["kv_store", "main.docs_fts", "scratch_items", "v_active_kv"]


def test_mysql_migration_corpus() -> None:
    """Real-world MySQL migration: backticks, # comments, 'it\\'s', DELIMITER // & $$, labeled loops, events, views."""
    mysql_sql = (
        "# MySQL migration header: CREATE TABLE spoof_hash_header (id INT);\n"
        "CREATE TABLE `shop`.`orders` (\n"
        "  id INT PRIMARY KEY,\n"
        "  note VARCHAR(255) DEFAULT 'it\\'s CREATE TABLE spoof_mysql_str (id INT)',\n"
        "  delimiter VARCHAR(8) DEFAULT ',',\n"
        "  escaped_end VARCHAR(32) DEFAULT '\\'done\\''\n"
        ") ENGINE=InnoDB; # trailing inline comment\n"
        "DELIMITER // -- switch delimiter to //\n"
        "CREATE DEFINER = `admin`@`localhost` PROCEDURE `shop`.`sp_reconcile`(IN p_id INT)\n"
        "BEGIN\n"
        "  # comment inside stored procedure\n"
        "  lbl: BEGIN\n"
        "    DECLARE done INT DEFAULT 0;\n"
        "    SELECT t.begin, t.end FROM `shop`.`orders` t;\n"
        "    IF p_id > 0 THEN SET done = 1; END IF;\n"
        "    LOOP LEAVE lbl; END LOOP;\n"
        "    WHILE done = 0 DO SET done = 1; END WHILE;\n"
        "    REPEAT SET done = 1; UNTIL done = 1 END REPEAT;\n"
        "    FOR r IN (SELECT id FROM `shop`.`orders`) DO SET done = 1; END FOR;\n"
        "    CASE p_id WHEN 1 THEN SELECT 1; END CASE;\n"
        "    CREATE TEMPORARY TABLE tmp_mysql_proc (id INT);\n"
        "  END;\n"
        "END//\n"
        "DELIMITER $$\n"
        "CREATE TRIGGER `shop`.`tr_orders_au` AFTER UPDATE ON `shop`.`orders` FOR EACH ROW\n"
        "BEGIN\n"
        "  CREATE TEMPORARY TABLE tmp_mysql_trig (id INT);\n"
        "END$$\n"
        "CREATE EVENT `shop`.`ev_nightly` ON SCHEDULE EVERY 1 DAY DO\n"
        "BEGIN\n"
        "  CREATE TEMPORARY TABLE tmp_mysql_event (id INT);\n"
        "END$$\n"
        "DELIMITER ;\n"
        "CREATE ALGORITHM = MERGE DEFINER = CURRENT_USER() SQL SECURITY DEFINER VIEW `shop`.`v_orders` AS\n"
        "  SELECT id FROM `shop`.`orders`;\n"
        "CREATE TABLE `shop`.`after_mysql` (id INT);\n"
    )

    decls = [full for full, _parts in parse_sql_ddl_declarations(mysql_sql)]
    assert decls == [
        "shop.orders",
        "shop.sp_reconcile",
        "shop.v_orders",
        "shop.after_mysql",
    ]

    # Non-directive lines starting with DELIMITER must remain ordinary tokens
    non_directives = (
        "DELIMITER\nDELIMITER TEXT\nDELIMITER // extra_tokens\nDELIMITER --comment\nDELIMITER 'quote'\nSELECT 1;\n"
    )
    nd_toks = tokenize_sql(non_directives)
    assert sum(1 for t in nd_toks if t.kind == "ident" and t.text.upper() == "DELIMITER") == 5


def test_tsql_migration_corpus() -> None:
    """Real-world T-SQL migration: GO / GO <n> batches, [dbo].[Orders], TRY/CATCH, ALTER PROC, semicolon-less DDL & privileges."""
    tsql = (
        "BEGIN DISTRIBUTED TRANSACTION\n"
        "CREATE TABLE [dbo].[Orders] (\n"
        "  [Id] INT PRIMARY KEY,\n"
        "  [Label] NVARCHAR(100) DEFAULT 'ok'\n"
        ")\n"
        "CREATE TABLE [dbo].[Order]]Items] ([Id] INT PRIMARY KEY)\n"
        "COMMIT\n"
        "GO\n"
        "CREATE OR ALTER PROCEDURE [dbo].[usp_SyncOrders]\n"
        "AS\n"
        "BEGIN\n"
        "  BEGIN TRY\n"
        "    CREATE TABLE #tmp_try (id INT);\n"
        "    SELECT t.begin, t.end FROM [dbo].[Orders] t;\n"
        "  END TRY\n"
        "  BEGIN CATCH\n"
        "    CREATE TABLE ##tmp_catch (id INT);\n"
        "  END CATCH\n"
        "END\n"
        "GO\n"
        "ALTER PROCEDURE [dbo].[usp_SyncOrders]\n"
        "AS\n"
        "BEGIN\n"
        "  CREATE TABLE #tmp_alter_proc (id INT);\n"
        "END\n"
        "GO 2\n"
        "CREATE PROCEDURE [dbo].[usp_NoBegin]\n"
        "AS\n"
        "CREATE TABLE #tmp_nobegin (id INT)\n"
        "SELECT * FROM #tmp_nobegin\n"
        "GO\n"
        "GRANT\n"
        "  CREATE TABLE\n"
        "TO [app_role];\n"
        "GRANT SELECT ON [dbo].[Orders] TO [app_role]\n"
        "CREATE OR ALTER VIEW [dbo].[v_Orders] AS SELECT [Id] FROM [dbo].[Orders]\n"
        "ALTER TABLE [dbo].[Orders] ADD [begin] DATETIME2\n"
        "DROP TABLE [dbo].[LegacyOrders]\n"
        "CREATE TABLE [dbo].[Invoices] ([Id] INT PRIMARY KEY)\n"
        "GO\n"
    )

    decls = [full for full, _parts in parse_sql_ddl_declarations(tsql)]
    assert decls == [
        "dbo.Orders",
        "dbo.Order]Items",
        "dbo.usp_SyncOrders",
        "dbo.usp_NoBegin",
        "dbo.v_Orders",
        "dbo.Invoices",
    ]


def test_standalone_blocks_casts_malformed_and_declaration_edge_cases() -> None:
    """Exercise standalone BEGIN ATOMIC, PG casts, transaction inside proc, rules, malformed CASE, and edge declarations."""
    sql = (
        "BEGIN ATOMIC\n"
        "  CREATE TABLE tmp_standalone_atomic (id INT);\n"
        "  SELECT 1;\n"
        "END;\n"
        "CREATE TABLE after_standalone (id INT);\n"
        "SELECT x::begin, begin::text, CASE WHEN x = 1 THEN begin ELSE end END FROM after_standalone;\n"
        "CREATE TABLE after_cast_and_case (id INT);\n"
        "CREATE PROCEDURE sp_with_tx()\n"
        "BEGIN\n"
        "  BEGIN TRANSACTION;\n"
        "  INSERT INTO after_standalone VALUES (1);\n"
        "  COMMIT;\n"
        "  BEGIN;\n"
        "  INSERT INTO after_standalone VALUES (2);\n"
        "  COMMIT;\n"
        "  CREATE TABLE tmp_inside_tx_proc (id INT);\n"
        "END;\n"
        "CREATE TABLE after_tx_proc (id INT);\n"
        "CREATE PROCEDURE sp_comma_case()\n"
        "BEGIN\n"
        "  SELECT id, CASE WHEN x = 1 THEN 1 ELSE 0 END, t.case, case FROM after_standalone t;\n"
        "  ALTER TABLE after_standalone ADD COLUMN case INT;\n"
        "  CREATE TEMPORARY TABLE tmp_after_comma_case (id INT);\n"
        "END;\n"
        "CREATE TABLE after_comma_case (id INT);\n"
        "CREATE RULE r_ins AS ON INSERT TO after_standalone DO ALSO\n"
        "  CREATE TABLE inside_rule_not_split (id INT);\n"
        "SELECT CASE WHEN 1;\n"
        "CREATE TABLE after_malformed_case (id INT);\n"
        "SELECT 1 + \n"
        "CREATE TABLE after_cont_punct_not_split (id INT);\n"
        'CREATE TABLE "a".""."b" (id INT);\n'
        "CREATE TABLE (id INT);\n"
        "CREATE TABLE ;\n"
        'CREATE TABLE "" (id INT);\n'
        "CREATE INDEX idx_skip ON after_standalone (id);\n"
        "SELECT 1\n"
        "DROP TABLE legacy_no_semi\n"
        "CREATE TABLE final_tbl (id INT)\n"
    )
    decls = parse_sql_ddl_declarations(sql)
    names = [full for full, _parts in decls]
    assert names == [
        "after_standalone",
        "after_cast_and_case",
        "sp_with_tx",
        "after_tx_proc",
        "sp_comma_case",
        "after_comma_case",
        "after_malformed_case",
        "a.b",
        "final_tbl",
    ]
    assert ("a.b", ["a", "b"]) in decls

    # Direct boundary inputs: trailing `$`, unclosed `[`, empty `DELIMITER   \n`, leading `#word` comment without prior tokens
    assert match_dollar_quote_delim("$", 0) is None
    assert try_scan_bracket_ident("[unclosed", 0) is None
    assert tokenize_sql("$") == [SqlToken("punct", "$", 0, 1, 1)]
    assert tokenize_sql("DELIMITER   \nSELECT 1;")[0].text == "DELIMITER"
    assert [t.text for t in tokenize_sql("#comment_at_bof\nSELECT 1")] == ["SELECT", "1"]

    # Direct parse_sql_create_declaration boundary inputs
    assert parse_sql_create_declaration([]) is None
    assert parse_sql_create_declaration([SqlToken("ident", "SELECT", 0, 6, 1)]) is None
    assert parse_sql_create_declaration(tokenize_sql("CREATE TABLE")) is None
    assert parse_sql_create_declaration(tokenize_sql("CREATE TABLE (id INT)")) is None
    assert parse_sql_create_declaration(tokenize_sql('CREATE TABLE "" (id INT)')) is None


def test_sql_lexer_linear_time_adversarial_inputs() -> None:
    """20k+ char adversarial unclosed quotes, dollar tags, nested comments, brackets, and BEGIN blocks run in < 500ms."""
    payloads = [
        "'" + "a" * 20_000,
        "'" + "\\'" * 10_000,
        "E'" + "\\'" * 10_000,
        "$tag$" + "$other$" * 3_000,
        "$abc " * 4_000,
        "$" + "a" * 20_000,
        "/* " * 7_000,
        "/*" * 5_000 + "*/" * 5_000,
        "[" + "a" * 20_000,
        "[a " * 7_000,
        "[a " * 7_000 + "]",
        "[" * 20_000,
        "BEGIN " * 4_000,
        "BEGIN " * 2_000 + "END; " * 2_000,
        "-- " + "x" * 25_000,
        "# " + "x" * 25_000,
        "CREATE TABLE t (id INT); " + "BEGIN " * 3_500 + "CREATE TABLE spoof (id INT);",
    ]
    is_instrumented = (
        "coverage" in sys.modules or sys.gettrace() is not None or bool(os.environ.get("PYTEST_XDIST_WORKER"))
    )
    max_ms = 2500.0 if is_instrumented else 500.0
    for payload in payloads:
        t0 = time.perf_counter()
        decls = parse_sql_ddl_declarations(payload)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert isinstance(decls, list)
        assert elapsed_ms < max_ms, (
            f"Adversarial SQL input took {elapsed_ms:.1f}ms (>= {max_ms:.0f}ms): {payload[:40]!r}"
        )


_SQL_IDENT_RESERVED = frozenset(
    {
        "CREATE",
        "TABLE",
        "VIEW",
        "FUNCTION",
        "PROCEDURE",
        "PROC",
        "TRIGGER",
        "EVENT",
        "IF",
        "NOT",
        "EXISTS",
        "OR",
        "REPLACE",
        "ALTER",
        "DROP",
        "TEMP",
        "TEMPORARY",
        "GLOBAL",
        "LOCAL",
        "UNLOGGED",
        "MATERIALIZED",
        "BEGIN",
        "END",
        "CASE",
        "WHEN",
        "THEN",
        "ELSE",
        "SELECT",
        "FROM",
        "COMMIT",
        "GO",
        "DELIMITER",
    }
)
_SQL_IDENT_ST = st.from_regex(r"[a-z][a-z0-9_]{2,10}", fullmatch=True).filter(
    lambda s: s.upper() not in _SQL_IDENT_RESERVED
)
_SQL_NOISE_ST = st.text(alphabet="SELECT 1 + 'a''b' /* c */ -- n\n;()$[]`\"#0123456789_,", max_size=60)


def _assert_sql_token_and_partition_invariants(text: str) -> tuple[list[SqlToken], list[list[SqlToken]]]:
    """Verify determinism, monotonic spans, exact slice fidelity, exact line oracle, and statement partition."""
    tokens = tokenize_sql(text)
    assert tokens == tokenize_sql(text)

    prev_end = 0
    prev_line = 1
    for tok in tokens:
        assert 0 <= tok.start < tok.end <= len(text)
        assert tok.start >= prev_end
        assert tok.line >= prev_line
        assert tok.line == text.count("\n", 0, tok.start) + 1
        raw_slice = text[tok.start : tok.end]
        if tok.kind in ("ident", "number", "punct", "delimiter"):
            assert raw_slice == tok.text
        elif tok.kind == "string":
            assert raw_slice.startswith(("'", "E'", "e'", "$"))
        elif tok.kind == "quoted_ident":
            assert raw_slice.startswith(('"', "`", "["))
        else:
            raise AssertionError(f"Unexpected SqlToken kind: {tok.kind!r}")
        prev_end = tok.end
        prev_line = tok.line

    stmts = split_sql_top_level_statements(text)
    assert stmts == split_sql_tokens_into_statements(tokens)

    # Exact statement-splitter partition: flattened statement tokens form an ordered subsequence of `tokens`,
    # and every omitted token is strictly a top-level ';', custom delimiter, or standalone GO [count] separator.
    flat = [tok for stmt in stmts for tok in stmt]
    for stmt in stmts:
        assert len(stmt) > 0

    flat_idx = 0
    tok_idx = 0
    n_toks = len(tokens)
    while tok_idx < n_toks:
        tok = tokens[tok_idx]
        if flat_idx < len(flat) and flat[flat_idx] == tok:
            flat_idx += 1
            tok_idx += 1
            continue
        if (tok.kind == "punct" and tok.text == ";") or tok.kind == "delimiter":
            tok_idx += 1
            continue
        if tok.kind == "ident" and tok.text.upper() == "GO":
            # Standalone `GO` or `GO <digits>` batch separator on its own line
            tok_idx += 1
            if (
                tok_idx < n_toks
                and tokens[tok_idx].kind == "number"
                and tokens[tok_idx].text.isdigit()
                and tokens[tok_idx].line == tok.line
            ):
                tok_idx += 1
            continue
        raise AssertionError(f"Token {tok!r} unexpectedly dropped by statement splitter")
    assert flat_idx == len(flat)
    return tokens, stmts


@st.composite
def _sql_ddl_grammar_with_noise(draw: st.DrawFn) -> tuple[str, list[str], list[str]]:
    """Generate realistic SQL DDL scripts with comments, strings, dollar quotes, BEGIN..END routines, and noise."""
    n_real = draw(st.integers(min_value=1, max_value=3))
    real_names = draw(st.lists(_SQL_IDENT_ST, min_size=n_real, max_size=n_real, unique=True))
    schema_name = draw(_SQL_IDENT_ST)
    decoy_base = f"decoy_{draw(_SQL_IDENT_ST)}"
    dq_tag = draw(st.sampled_from(("", "fn", "body_1")))
    delim = f"${dq_tag}$"

    parts: list[str] = [
        f"-- CREATE TABLE {decoy_base}_line (id INT);",
        f"/* outer /* CREATE TABLE {decoy_base}_nested (id INT); */ still comment */",
        "BEGIN TRANSACTION;",
    ]
    expected_decls: list[str] = []
    decoys = [
        f"{decoy_base}_line",
        f"{decoy_base}_nested",
        f"{decoy_base}_str",
        f"{decoy_base}_esc",
        f"{decoy_base}_dq",
        f"{decoy_base}_begin",
    ]

    for idx, name in enumerate(real_names):
        quote_style = draw(st.sampled_from(("plain", "double", "backtick", "bracket")))
        use_schema = draw(st.booleans())
        if quote_style == "double":
            q_name = f'"{name}"'
        elif quote_style == "backtick":
            q_name = f"`{name}`"
        elif quote_style == "bracket":
            q_name = f"[{name}]"
        else:
            q_name = name

        if use_schema:
            full_ref = f"{schema_name}.{q_name}"
            expected_decls.append(f"{schema_name}.{name}")
        else:
            full_ref = q_name
            expected_decls.append(name)

        kind = draw(st.sampled_from(("table", "view", "function", "procedure")))
        if kind == "table":
            parts.append(
                f"CREATE UNLOGGED TABLE IF NOT EXISTS {full_ref} (\n"
                f"  id INT PRIMARY KEY,\n"
                f"  s1 TEXT DEFAULT 'it''s CREATE TABLE {decoy_base}_str (id INT);',\n"
                f"  s2 TEXT DEFAULT E'it\\'s CREATE TABLE {decoy_base}_esc (id INT);'\n"
                f");"
            )
        elif kind == "view":
            parts.append(f"CREATE OR REPLACE VIEW {full_ref} AS SELECT 1 AS ok;")
        elif kind == "function":
            parts.append(
                f"CREATE OR REPLACE FUNCTION {full_ref}(x INT) RETURNS INT LANGUAGE plpgsql AS {delim}\n"
                f"BEGIN\n"
                f"  CREATE TEMP TABLE {decoy_base}_dq (id INT);\n"
                f"  RETURN x;\n"
                f"END;\n"
                f"{delim};"
            )
        else:
            parts.append(
                f"CREATE PROCEDURE {full_ref}()\n"
                f"BEGIN\n"
                f"  CREATE TEMP TABLE {decoy_base}_begin (id INT);\n"
                f"  SELECT CASE WHEN 1 = 1 THEN 1 ELSE 0 END;\n"
                f"END;"
            )
        if draw(st.booleans()):
            parts.append(f"SELECT {idx};")

    parts.append("COMMIT;")
    return "\n".join(parts) + "\n", expected_decls, decoys


@settings(max_examples=150, deadline=None, derandomize=True)
@given(sample=_sql_ddl_grammar_with_noise())
def test_prop_sql_lexer_grammar_ddl_spans_partition_and_isolation(
    sample: tuple[str, list[str], list[str]],
) -> None:
    """Grammar-seeded SQL DDL property: exact token-slice fidelity, statement partition, non-zero DDL, and decoy isolation."""
    sql_text, expected_decls, decoys = sample
    tokens, stmts = _assert_sql_token_and_partition_invariants(sql_text)
    assert len(tokens) > 0
    assert len(stmts) >= len(expected_decls)

    decls = parse_sql_ddl_declarations(sql_text)
    assert decls == parse_sql_ddl_declarations(sql_text)
    extracted_names = [full for full, _parts in decls]
    assert len(extracted_names) == len(expected_decls)
    assert extracted_names == expected_decls
    for decoy in decoys:
        assert decoy not in extracted_names


@settings(max_examples=150, deadline=None, derandomize=True)
@given(text=st.one_of(st.text(max_size=300), _SQL_NOISE_ST))
def test_prop_sql_lexer_span_and_statement_invariants(text: str) -> None:
    """Arbitrary Unicode + SQL noise never crashes sql_lexer and preserves exact token-slice, line, and partition invariants."""
    _assert_sql_token_and_partition_invariants(text)
    decls = parse_sql_ddl_declarations(text)
    assert decls == parse_sql_ddl_declarations(text)
    for full, parts in decls:
        assert full and parts
        assert full == ".".join(parts)
