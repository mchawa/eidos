"""Unit, invariant, and Hypothesis property tests for stdlib contract DSL parsers (DLT-2026-219)."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

from eidos.core.spec.contracts import dsl_parsers, schema
from eidos.core.spec.contracts.dsl_parsers import (
    AvdlDeclarations,
    DslToken,
    GraphqlDeclarations,
    ProtoDeclarations,
    parse_avdl_declarations,
    parse_graphql_declarations,
    parse_prisma_declarations,
    parse_proto_declarations,
    parse_sql_ddl_declarations,
    tokenize_dsl,
)
from eidos.core.spec.contracts.parity import ContractParityValidator
from eidos.core.spec.contracts.schema import verify_avro_contract, verify_sql_ddl_contract
from eidos.core.spec.models import SpecDocument, ValidationReport

_REPO_ROOT = Path(__file__).resolve().parents[1]
_MAX_LOC = 1200

_IDENT_ST = st.from_regex(r"[A-Za-z][A-Za-z0-9_]{1,16}", fullmatch=True)
_PASCAL_ST = st.from_regex(r"[A-Z][A-Za-z0-9]{2,14}", fullmatch=True)
_LOWER_IDENT_ST = st.from_regex(r"[a-z][a-z0-9_]{2,14}", fullmatch=True)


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


def test_inv_contract_dsl_tokenizing_parsers(tmp_path: Path) -> None:
    """INV-CONTRACT-DSL-TOKENIZING-PARSERS: stdlib-only acyclic dsl_parsers.py (< 1,200 LOC) replaces all 5 ad-hoc DSL scanners."""
    # 1. Structural guardrails: < 1,200 LOC across dsl_parsers.py, schema.py, and parity.py; < 800 LOC pure-stdlib sql_lexer.py.
    dsl_path = _REPO_ROOT / "src" / "eidos" / "core" / "spec" / "contracts" / "dsl_parsers.py"
    sql_lexer_path = _REPO_ROOT / "src" / "eidos" / "core" / "spec" / "contracts" / "sql_lexer.py"
    schema_path = _REPO_ROOT / "src" / "eidos" / "core" / "spec" / "contracts" / "schema.py"
    parity_path = _REPO_ROOT / "src" / "eidos" / "core" / "spec" / "contracts" / "parity.py"

    for p in (dsl_path, schema_path, parity_path):
        loc = len(p.read_text(encoding="utf-8").splitlines())
        assert loc < _MAX_LOC, f"{p.name} exceeded {_MAX_LOC} LOC: {loc}"

    sql_lexer_loc = len(sql_lexer_path.read_text(encoding="utf-8").splitlines())
    assert sql_lexer_loc < 800, f"sql_lexer.py exceeded 800 LOC: {sql_lexer_loc}"

    sql_lexer_tree = ast.parse(sql_lexer_path.read_text(encoding="utf-8"))
    for node in ast.walk(sql_lexer_tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".", 1)[0]
                assert top in sys.stdlib_module_names, f"Non-stdlib import in sql_lexer.py: {alias.name}"
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "Relative imports disallowed in pure leaf sql_lexer.py"
            top = (node.module or "").split(".", 1)[0]
            assert top in sys.stdlib_module_names, f"Non-stdlib import in sql_lexer.py: {node.module}"

    allowed_dsl_siblings = {"eidos.core.spec.contracts.sql_lexer"}
    dsl_tree = ast.parse(dsl_path.read_text(encoding="utf-8"))
    for node in ast.walk(dsl_tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".", 1)[0]
                assert top in sys.stdlib_module_names or alias.name in allowed_dsl_siblings, (
                    f"Non-stdlib import in dsl_parsers.py: {alias.name}"
                )
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "Relative imports disallowed in pure leaf dsl_parsers.py"
            mod = node.module or ""
            top = mod.split(".", 1)[0]
            assert top in sys.stdlib_module_names or mod in allowed_dsl_siblings, (
                f"Non-stdlib import in dsl_parsers.py: {node.module}"
            )

    # Verify legacy ad-hoc regex / char-blanking helpers were removed from schema.py and parity.py
    for legacy_attr in (
        "_SQL_DDL_RE",
        "_PRISMA_DECL_RE",
        "_AVDL_TYPE_RE",
        "_blank_avdl_strings",
        "_strip_avdl_annotations",
        "_split_avdl_top_level",
        "_extract_avdl_messages",
    ):
        assert not hasattr(schema, legacy_attr), f"Legacy helper still present on schema.py: {legacy_attr}"
    for legacy_method in (
        "_blank_proto_string_literals",
        "_extract_proto_messages_and_enums",
        "_strip_graphql_strings_and_comments",
        "_extract_graphql_block_fields",
    ):
        assert not hasattr(ContractParityValidator, legacy_method), (
            f"Legacy helper still present on ContractParityValidator: {legacy_method}"
        )
    assert hasattr(dsl_parsers, "tokenize_dsl")

    # 2. SQL DDL: '--' and '/*' inside strings + PostgreSQL $$ / $tag$ function bodies + PG arrays & modifiers
    sql_file = _write(
        tmp_path / "schema.sql",
        "CREATE UNLOGGED TABLE notes (\n"
        "  id INT PRIMARY KEY,\n"
        "  sep TEXT DEFAULT '-- not a comment',\n"
        "  pat TEXT DEFAULT '/* also not a comment',\n"
        "  esc TEXT DEFAULT 'don''t break',\n"
        "  pg_esc TEXT DEFAULT E'it\\'s -- fine',\n"
        "  tags TEXT[] DEFAULT arr[foo[1]]\n"
        "); CREATE TABLE orders (id INT);\n"
        "CREATE OR REPLACE FUNCTION billing.calc_tax(x INT) RETURNS INT LANGUAGE plpgsql AS $body$\n"
        "BEGIN\n"
        "  CREATE TABLE phantom_in_fn (id INT);\n"
        "  RETURN x;\n"
        "END;\n"
        "$body$;\n"
        "CREATE GLOBAL TEMPORARY TABLE IF NOT EXISTS [dbo].[Scratch]]Box] (id INT);\n"
        "CREATE PROCEDURE `ops`.`reconcile_ledger`() AS $$ CREATE VIEW phantom_in_proc AS SELECT 1; $$;\n",
    )
    sql_doc = _make_contract_doc(
        tmp_path,
        "CTR-SQL",
        "sql_ddl",
        "schema.sql",
        "# SQL Schema\n\n## Objects\n"
        "* `notes`\n"
        "* `orders`\n"
        "* `billing.calc_tax`\n"
        "* `dbo.Scratch]Box`\n"
        "* `ops.reconcile_ledger`\n",
    )
    sql_rep = ValidationReport()
    verify_sql_ddl_contract(sql_doc, sql_file, sql_rep)
    assert sql_rep.broken_references == [], f"Unexpected SQL drift: {sql_rep.broken_references}"

    # 3. GraphQL SDL: custom schema { query: ... } (declared AFTER root types) + extend schema + directives
    gql_file = _write(
        tmp_path / "custom.graphql",
        '"""Schema doc with type Fake { ghost: Int }"""\n'
        "type RootQuery implements & Node & Auditable {\n"
        "  getAccount(id: ID!): Account,\n"
        "  listAccounts: [Account!]! @cacheControl(maxAge: 30)\n"
        "}\n"
        "type RootMutation {\n"
        "  closeAccount(id: ID!): Boolean!\n"
        "}\n"
        "type LiveEvents {\n"
        "  accountChanged: Account\n"
        "}\n"
        "type Query {\n"
        "  notARootOpBecauseCustomSchema: String\n"
        "}\n"
        "input AccountFilter {\n"
        "  criteria: FilterObj = { active: true, limit: -1 }\n"
        "}\n"
        "directive @custom(query: FakeRoot) on SCHEMA\n"
        "schema @custom(query: FakeRoot) {\n"
        "  @custom(query: FakeRoot)\n"
        "  query: RootQuery\n"
        "  mutation: RootMutation\n"
        "}\n"
        "extend schema {\n"
        "  subscription: LiveEvents\n"
        "}\n",
    )
    gql_doc = _make_contract_doc(
        tmp_path,
        "CTR-GQL",
        "graphql",
        "custom.graphql",
        "# Custom Root GraphQL\n\n## Operations\n"
        "* `getAccount`\n"
        "* `listAccounts`\n"
        "* `closeAccount`\n"
        "* `accountChanged`\n",
    )
    gql_rep = ValidationReport()
    ContractParityValidator()._verify_graphql_contract(gql_doc, gql_file, gql_rep)
    assert gql_rep.broken_references == [], f"Unexpected GraphQL drift: {gql_rep.broken_references}"

    # 4. Protobuf: message fields named service/rpc/message/enum & aggregate option blocks never leak
    proto_file = _write(
        tmp_path / "ledger.proto",
        'syntax = "proto3";\n'
        'option (pkg.meta) = { service: "FakeSvc" rpc: "FakeRpc" message: "FakeMsg" };\n'
        "extend google.protobuf.MessageOptions { optional string tag = 50001; }\n"
        "service LedgerService {\n"
        '  option (google.api.default_host) = "ledger.example.com";\n'
        "  rpc StreamEvents(stream EventReq) returns (stream EventResp) {\n"
        '    option (google.api.http) = { post: "/v1/events" body: "*" };\n'
        "  }\n"
        "}\n"
        "message EventReq {\n"
        "  string service = 1;\n"
        "  string rpc = 2;\n"
        "  string message = 3;\n"
        "  int32 enum = 4;\n"
        "  oneof message { string raw = 5; }\n"
        "  message NestedMeta { string key = 1; }\n"
        "  enum NestedKind { UNSPECIFIED = 0; }\n"
        "}\n"
        "message EventResp { bool ok = 1; }\n",
    )
    proto_doc = _make_contract_doc(
        tmp_path,
        "CTR-PROTO",
        "protobuf",
        "ledger.proto",
        "# Ledger Proto\n\n"
        "* `service LedgerService`\n"
        "* `rpc StreamEvents`\n"
        "* `message EventReq`\n"
        "* `message EventResp`\n"
        "* Nested allowed in reverse: `message NestedMeta`, `enum NestedKind`\n",
    )
    proto_rep = ValidationReport()
    ContractParityValidator()._verify_grpc_proto_contract(proto_doc, proto_file, proto_rep)
    assert proto_rep.broken_references == [], f"Unexpected Protobuf drift: {proto_rep.broken_references}"

    # 5. Prisma: depth-0 model/enum/view with comments immune to string defaults containing 'model Fake {'
    prisma_file = _write(
        tmp_path / "schema.prisma",
        'datasource db { provider = "postgresql" }\n'
        'generator client { provider = "prisma-client-js" }\n'
        "/// Doc comment mentioning model CommentGhost {\n"
        "model Account /* inline comment */ {\n"
        '  id String @id @default("model FakeModel {\\n id Int\\n}")\n'
        '  label String @default("enum FakeEnum { A }")\n'
        '  @@map("view FakeView {")\n'
        "}\n"
        "enum AccountStatus {\n"
        "  ACTIVE\n"
        "  CLOSED\n"
        "}\n"
        "view ActiveAccounts {\n"
        "  id String\n"
        "}\n",
    )
    prisma_doc = _make_contract_doc(
        tmp_path,
        "CTR-PRISMA",
        "sql_ddl",
        "schema.prisma",
        "# Prisma\n\n* `Account`\n* `AccountStatus`\n* `ActiveAccounts`\n",
    )
    prisma_rep = ValidationReport()
    verify_sql_ddl_contract(prisma_doc, prisma_file, prisma_rep)
    assert prisma_rep.broken_references == [], f"Unexpected Prisma drift: {prisma_rep.broken_references}"

    # 6. Avro IDL: annotations, namespace statement, backtick keywords, multi-declarator fields, throws & oneway
    avdl_file = _write(
        tmp_path / "events.avdl",
        "namespace com.acme.events;\n"
        '@doc("@namespace(\\"fake.ns\\") record FakeRec { string x; } void fakeCall();")\n'
        "protocol EventBus {\n"
        '  @java-class("com.acme.Order")\n'
        "  record `order` {\n"
        '    string conn = "host=a;port=5432,mode=rw";\n'
        "    int qty = 1, retries = 3;\n"
        "    string? note = null;\n"
        "  }\n"
        "  enum Priority { LOW, HIGH } = LOW;\n"
        "  error BusFault { string detail; }\n"
        "  void `error`(string msg) throws com.acme.events.BusFault;\n"
        "  void publish(`order` item) oneway;\n"
        "}\n",
    )
    avdl_doc = _make_contract_doc(
        tmp_path,
        "CTR-AVDL",
        "avro",
        "events.avdl",
        "# EventBus\n\n"
        "Defines `com.acme.events.EventBus`, `order`, `Priority`, `BusFault`, `error`, `publish`.\n\n"
        "| Field | Info |\n| --- | --- |\n| `conn` | Conn |\n| `qty` | Qty |\n| `retries` | Retries |\n| `note` | Note |\n| `detail` | Err |\n\n"
        "| Symbol | Info |\n| --- | --- |\n| `LOW` | Low |\n| `HIGH` | High |\n",
    )
    avdl_rep = ValidationReport()
    verify_avro_contract(avdl_doc, avdl_file, avdl_rep)
    assert avdl_rep.broken_references == [], f"Unexpected Avro IDL drift: {avdl_rep.broken_references}"
    parsed_avdl = parse_avdl_declarations(avdl_file.read_text(encoding="utf-8"))
    assert "fake.ns" not in parsed_avdl.namespaces
    assert parsed_avdl.namespaces == frozenset({"com.acme.events"})


def test_tokenize_dsl_edge_cases() -> None:
    """Exercise all lexer edge cases: unclosed constructs, escapes, dollar tags, brackets, and line tracking."""
    # Unclosed block comment, escaped quotes with newlines, unclosed string
    toks_proto = tokenize_dsl(
        "a \"line1\\\nline2\" 'esc\\'s\n' /* unclosed\ncomment",
        line_comments=("//",),
        block_comments=True,
        double_quote_mode="string",
        single_quotes=True,
    )
    assert [t.kind for t in toks_proto] == ["ident", "string", "string"]
    assert toks_proto[0] == DslToken("ident", "a", 1)
    assert toks_proto[1].text == "line1\nline2"
    assert toks_proto[2].text == "esc's\n"

    # Unclosed single/double/block strings & dollar quotes
    assert tokenize_dsl('"unclosed', double_quote_mode="string")[0].text == "unclosed"
    assert tokenize_dsl("'unclosed", single_quotes=True, sql_single_quote_escape=True)[0].text == "unclosed"
    assert tokenize_dsl('"""unclosed\nline', block_strings=True)[0].text == "unclosed\nline"
    assert tokenize_dsl("$tag$unclosed\nbody", dollar_quotes=True)[0].text == "unclosed\nbody"
    # Invalid dollar tags ($1, $eof, $a!) fall through to punct('$')
    toks_dollar = tokenize_dsl("$1 $ $abc!", dollar_quotes=True)
    assert [t.text for t in toks_dollar if t.kind == "punct"] == ["$", "$", "$", "!"]

    # T-SQL bracket identifiers: empty [], multiline [a\nb], unclosed [a, nested [a[b]] fall through to punct('[')
    toks_br = tokenize_dsl("[] [a\nb] [unclosed [a[b]] [ok]]end]", bracket_ident=True)
    quoted_br = [t.text for t in toks_br if t.kind == "quoted_ident"]
    assert "ok]end" in quoted_br
    assert any(t.kind == "punct" and t.text == "[" for t in toks_br)

    # PostgreSQL E'...' with newline escape and doubled single quote
    toks_pg = tokenize_dsl("E'a\\\nb''c' 'x\ny'", single_quotes=True, sql_single_quote_escape=True)
    assert [t.text for t in toks_pg] == ["a\nb'c", "x\ny"]

    # Backtick doubled escape
    toks_bt = tokenize_dsl("`a``b`", backtick_ident=True)
    assert toks_bt == [DslToken("quoted_ident", "a`b", 1)]

    # Unclosed block comment and closed block comment with newlines
    toks_cm = tokenize_dsl("a /* x\ny */ b // tail", line_comments=("//",), block_comments=True)
    assert [(t.text, t.line) for t in toks_cm] == [("a", 1), ("b", 2)]


def test_dsl_parsers_structural_edge_cases() -> None:
    """Exercise parser branches across all 5 DSLs: stubs, top-level avdl messages, malformed tails, federation schema."""
    # GraphQL: Apollo Federation empty `schema @link(...)` preserves default roots; `extend schema` overrides one root
    fed_gql = parse_graphql_declarations(
        'schema @link(url: "https://specs.apollo.dev/federation/v2.0")\n'
        "extend schema { mutation: CustomMut }\n"
        "type Query { ping: Boolean }\n"
        "type CustomMut { save(x: Int = 1): Boolean }\n"
        "type Subscription { tick: Int }\n"
        'type Helper { helperField(a: Int): String @dep(reason: "old") }\n'
        "enum Color { RED GREEN }\n"
        'scalar URL @specifiedBy(url: "https://example.com")\n'
        "type EmptyStub\n"
    )
    assert fed_gql.operations == ("ping", "save", "tick")
    assert fed_gql.non_root_fields == frozenset({"helperField"})
    assert fed_gql.root_type_names == frozenset({"Query", "CustomMut", "Subscription"})

    # GraphQL: malformed tokens inside type body (stray parens/braces/brackets)
    noisy_gql = parse_graphql_declarations(
        "type Query { (noise) [noise] {noise} @dir ok(a: [String!] = [1, 2]): [Int!]! }\n"
    )
    assert noisy_gql.operations == ("ok",)

    # Protobuf: unclosed blocks, option with [] and (), stray {} inside service/message/top-level
    noisy_proto = parse_proto_declarations(
        "option (a) = [1, 2];\n"
        "{ top_stray }\n"
        "service S { { inner_stray } rpc Ping(Req) returns (Resp); rpc Bare(Req); }\n"
        "message M { option (x) = (1); { stray_block } message Inner { enum E { A = 0; } } }\n"
        "enum TopE { Z = 0; }\n"
    )
    assert noisy_proto == ProtoDeclarations(
        services=("S",),
        rpcs=("Ping", "Bare"),
        top_level_types=("M", "TopE"),
        all_types=frozenset({"M", "Inner", "E", "TopE"}),
    )

    # SQL: paren_depth prevents nested CREATE, non-target CREATE INDEX skipped, empty quoted ident skipped
    sql_decls = parse_sql_ddl_declarations(
        "CREATE INDEX idx_u ON users(id);\n"
        "SELECT (CREATE TABLE inside_parens (id INT));\n"
        'CREATE TABLE "" (id INT);\n'
        'CREATE TABLE "a"."b" (id INT);\n'
    )
    assert sql_decls == [("a.b", ["a", "b"])]

    # Prisma: stray top-level braces skipped cleanly
    assert parse_prisma_declarations("{ model InsideBraces { id Int } }\nmodel Real { id Int }\n") == ["Real"]

    # Avro IDL: top-level messages (no protocol wrapper), stray semicolons, invalid throws tails, non-message statements
    avdl = parse_avdl_declarations(
        ";\n"
        'schema "com.acme.Main";\n'
        'import idl "dep.avdl";\n'
        "fixed Raw8(8);\n"
        "record Bare;\n"
        "enum EmptyEnum;\n"
        "protocol StubProto;\n"
        "string topMsg(int a) throws ErrA, com.acme.ErrB;\n"
        "string badThrows1() throws;\n"
        "string badThrows2() throws 123;\n"
        "string badThrows3() throws ErrA,;\n"
        "string badThrows4() throws ErrA ErrB;\n"
        "void onlyCall();\n"
        "singleToken();\n"
        "foo.bar();\n"
        "void oneway();\n"
        "int plainStatementWithoutParens;\n"
        "unterminated statement\n"
    )
    assert isinstance(avdl, AvdlDeclarations)
    assert "Raw8" in avdl.types
    assert "Bare" in avdl.types
    assert "EmptyEnum" in avdl.types
    assert "StubProto" in avdl.types
    assert "onlyCall" in avdl.messages
    assert "topMsg" in avdl.messages
    assert "badThrows1" not in avdl.messages
    assert "badThrows2" not in avdl.messages
    assert "badThrows3" not in avdl.messages
    assert "badThrows4" not in avdl.messages
    assert "bar" not in avdl.messages
    assert "oneway" not in avdl.messages

    # Avro IDL: top-level messages without any protocol statement at all
    avdl_no_proto = parse_avdl_declarations("record Item { string name; };\nstring fetchItem(string id);\n")
    assert avdl_no_proto.types == ("Item",)
    assert avdl_no_proto.messages == ("fetchItem",)
    assert "name" in avdl_no_proto.allowed_members


# ---------------------------------------------------------------------------
# Hypothesis Property-Based Tests
# ---------------------------------------------------------------------------


@settings(max_examples=80, deadline=None)
@given(text=st.text(max_size=250))
def test_prop_all_five_dsl_parsers_never_crash_on_arbitrary_text(text: str) -> None:
    """Every DSL parser and tokenizer terminates cleanly without unhandled exceptions on arbitrary Unicode input."""
    proto = parse_proto_declarations(text)
    gql = parse_graphql_declarations(text)
    sql = parse_sql_ddl_declarations(text)
    prisma = parse_prisma_declarations(text)
    avdl = parse_avdl_declarations(text)

    assert isinstance(proto, ProtoDeclarations)
    assert isinstance(gql, GraphqlDeclarations)
    assert isinstance(sql, list)
    assert isinstance(prisma, list)
    assert isinstance(avdl, AvdlDeclarations)


@settings(max_examples=60, deadline=None)
@given(
    real_tbl=_LOWER_IDENT_ST,
    fake_tbl=_LOWER_IDENT_ST,
    tag=st.sampled_from(["", "body", "fn_tag"]),
)
def test_prop_sql_string_and_dollar_quote_isolation(real_tbl: str, fake_tbl: str, tag: str) -> None:
    """CREATE TABLE statements inside SQL single-quoted strings, dollar-quoted bodies, or comments never leak."""
    if real_tbl == fake_tbl:
        fake_tbl = f"{fake_tbl}_fake"
    delim = f"${tag}$"
    sql_text = (
        f"-- CREATE TABLE {fake_tbl}_line (id INT);\n"
        f"/* CREATE TABLE {fake_tbl}_blk (id INT); */\n"
        f"CREATE TABLE {real_tbl} (\n"
        f"  id INT,\n"
        f"  note TEXT DEFAULT '-- CREATE TABLE {fake_tbl}_str (id INT);'\n"
        f");\n"
        f"CREATE FUNCTION fn_{real_tbl}() RETURNS VOID AS {delim}\n"
        f"  CREATE TABLE {fake_tbl}_dq (id INT);\n"
        f"{delim} LANGUAGE sql;\n"
    )
    names = {full for full, _parts in parse_sql_ddl_declarations(sql_text)}
    assert real_tbl in names
    assert f"fn_{real_tbl}" in names
    assert f"{fake_tbl}_line" not in names
    assert f"{fake_tbl}_blk" not in names
    assert f"{fake_tbl}_str" not in names
    assert f"{fake_tbl}_dq" not in names


@settings(max_examples=60, deadline=None)
@given(
    root_name=_PASCAL_ST,
    real_op=_LOWER_IDENT_ST,
    fake_op=_LOWER_IDENT_ST,
    schema_first=st.booleans(),
)
def test_prop_graphql_custom_root_and_description_isolation(
    root_name: str, real_op: str, fake_op: str, schema_first: bool
) -> None:
    """Custom schema root type is honored regardless of declaration order, and block-string/comment phantoms never leak."""
    if real_op == fake_op:
        fake_op = f"{fake_op}_fake"
    schema_block = f"schema {{ query: {root_name} }}\n"
    type_block = (
        f'"""\ntype {root_name} {{ {fake_op}: String }}\n"""\n'
        f"# type {root_name} {{ {fake_op}_c: String }}\n"
        f"type {root_name} {{\n"
        f"  {real_op}(id: ID!): String\n"
        f"}}\n"
    )
    sdl = (schema_block + type_block) if schema_first else (type_block + schema_block)
    parsed = parse_graphql_declarations(sdl)
    assert real_op in parsed.operations
    assert fake_op not in parsed.operations
    assert f"{fake_op}_c" not in parsed.operations
    assert root_name in parsed.root_type_names


@settings(max_examples=60, deadline=None)
@given(svc=_PASCAL_ST, rpc=_PASCAL_ST, msg=_PASCAL_ST, fake=_PASCAL_ST)
def test_prop_proto_message_fields_never_leak_as_service_or_rpc(svc: str, rpc: str, msg: str, fake: str) -> None:
    """Fields named service/rpc and string/option payloads inside a message never leak as gRPC services or RPCs."""
    fake_unique = f"Fake{fake}"
    proto_text = (
        'syntax = "proto3";\n'
        f'option (meta) = {{ service: "{fake_unique}" rpc: "{fake_unique}" }};\n'
        f"service {svc} {{ rpc {rpc}({msg}) returns ({msg}); }}\n"
        f"message {msg} {{\n"
        f"  string service = 1;\n"
        f"  string rpc = 2;\n"
        f'  string note = 3 [(doc) = "service {fake_unique} {{ rpc {fake_unique}(A) returns (B); }}"];\n'
        f"}}\n"
    )
    parsed = parse_proto_declarations(proto_text)
    assert parsed.services == (svc,)
    assert parsed.rpcs == (rpc,)
    assert parsed.top_level_types == (msg,)
    assert fake_unique not in parsed.services
    assert fake_unique not in parsed.rpcs


@settings(max_examples=60, deadline=None)
@given(real_model=_PASCAL_ST, fake_model=_PASCAL_ST)
def test_prop_prisma_string_defaults_never_leak_as_models(real_model: str, fake_model: str) -> None:
    """Model/enum/view text embedded in Prisma string defaults or comments never leaks as depth-0 declarations."""
    fake_unique = f"Fake{fake_model}"
    prisma_text = (
        f"// model {fake_unique}Line {{ id Int }}\n"
        f"/* enum {fake_unique}Blk {{ A }} */\n"
        f"model {real_model} {{\n"
        f'  id String @id @default("model {fake_unique}Str {{ id Int }}")\n'
        f"}}\n"
    )
    decls = parse_prisma_declarations(prisma_text)
    assert decls == [real_model]


@settings(max_examples=60, deadline=None)
@given(proto_name=_PASCAL_ST, rec_name=_PASCAL_ST, msg_name=_LOWER_IDENT_ST, fake_name=_PASCAL_ST)
def test_prop_avdl_string_and_comment_isolation(proto_name: str, rec_name: str, msg_name: str, fake_name: str) -> None:
    """Fake types, namespaces, and messages inside Avro IDL strings, annotations, or comments never leak."""
    if proto_name == rec_name:
        rec_name = f"{rec_name}Rec"
    fake_unique = f"Fake{fake_name}"
    avdl_text = (
        f"/* record {fake_unique}Comment {{ string x; }} */\n"
        '@namespace("com.acme.real")\n'
        f'@doc("@namespace(\\"com.fake.ns\\") record {fake_unique}Doc {{}} void fake_{msg_name}();")\n'
        f"protocol {proto_name} {{\n"
        f"  record {rec_name} {{\n"
        f'    string payload = "record {fake_unique}Field {{}}; void fake2_{msg_name}();";\n'
        f"  }}\n"
        f"  void {msg_name}({rec_name} item);\n"
        f"}}\n"
    )
    parsed = parse_avdl_declarations(avdl_text)
    assert parsed.namespaces == frozenset({"com.acme.real"})
    assert set(parsed.types) == {proto_name, rec_name}
    assert parsed.messages == (msg_name,)
    assert "payload" in parsed.allowed_members
