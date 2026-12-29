"""Zero-dependency stdlib tokenizing recursive-descent parsers for contract DSLs (.proto, .graphql, .sql, .prisma, .avdl)."""

from __future__ import annotations

from dataclasses import dataclass

_SQL_CREATE_MODIFIERS: frozenset[str] = frozenset(
    {"GLOBAL", "LOCAL", "TEMP", "TEMPORARY", "UNLOGGED", "MATERIALIZED", "FOREIGN", "RECURSIVE", "VIRTUAL"}
)
_SQL_TARGET_KINDS: frozenset[str] = frozenset({"TABLE", "VIEW", "FUNCTION", "PROCEDURE", "PROC"})
_GQL_ROOT_OPS: frozenset[str] = frozenset({"query", "mutation", "subscription"})
_GQL_DEFAULT_ROOT_TYPES: dict[str, str] = {
    "query": "Query",
    "mutation": "Mutation",
    "subscription": "Subscription",
}
_PRISMA_BLOCK_KINDS: frozenset[str] = frozenset({"model", "enum", "view"})
_AVDL_NON_MESSAGE_HEADS: frozenset[str] = frozenset(
    {"fixed", "import", "schema", "namespace", "protocol", "record", "enum", "error"}
)
_AVDL_MSG_SKIP_NAMES: frozenset[str] = frozenset(
    {"import", "schema", "protocol", "record", "enum", "fixed", "error", "namespace", "throws", "oneway"}
)


@dataclass(frozen=True, slots=True)
class DslToken:
    """Single lexical token emitted by ``tokenize_dsl``."""

    kind: str  # "ident" | "quoted_ident" | "string" | "number" | "punct"
    text: str
    line: int


@dataclass(frozen=True, slots=True)
class ProtoDeclarations:
    """Extracted top-level and scoped declarations from a ``.proto`` specification."""

    services: tuple[str, ...]
    rpcs: tuple[str, ...]
    top_level_types: tuple[str, ...]
    all_types: frozenset[str]


@dataclass(frozen=True, slots=True)
class GraphqlDeclarations:
    """Extracted root operations and non-root fields from a GraphQL SDL specification."""

    operations: tuple[str, ...]
    non_root_fields: frozenset[str]
    root_type_names: frozenset[str]


@dataclass(frozen=True, slots=True)
class AvdlDeclarations:
    """Extracted namespaces, types, messages, and record/enum members from an Avro ``.avdl`` specification."""

    namespaces: frozenset[str]
    types: tuple[str, ...]
    messages: tuple[str, ...]
    allowed_members: frozenset[str]


def _scan_escaped_quote(text: str, start: int, quote: str) -> tuple[str, int, int]:
    """Scan a backslash-escaped string literal starting right after opening ``quote``."""
    n = len(text)
    i = start
    buf: list[str] = []
    newlines = 0
    while i < n:
        c = text[i]
        if c == "\\" and i + 1 < n:
            nxt = text[i + 1]
            if nxt == "\n":
                newlines += 1
            buf.append(nxt)
            i += 2
            continue
        if c == quote:
            return "".join(buf), i + 1, newlines
        if c == "\n":
            newlines += 1
        buf.append(c)
        i += 1
    return "".join(buf), n, newlines


def _scan_doubled_quote(
    text: str, start: int, quote: str, *, allow_backslash: bool = False, smart_sql_backslash: bool = False
) -> tuple[str, int, int]:
    """Scan a doubled-delimiter string or quoted identifier starting right after opening ``quote``."""
    n = len(text)
    i = start
    buf: list[str] = []
    newlines = 0
    while i < n:
        c = text[i]
        if allow_backslash and c == "\\" and i + 1 < n:
            nxt = text[i + 1]
            if smart_sql_backslash and nxt == quote and (i + 2 >= n or text[i + 2] in " \t\r\n\f\v,);]|+=:<>!/-*"):
                buf.append(c)
                i += 1
                continue
            if nxt == "\n":
                newlines += 1
            buf.append(nxt)
            i += 2
            continue
        if c == quote:
            if i + 1 < n and text[i + 1] == quote:
                buf.append(quote)
                i += 2
                continue
            return "".join(buf), i + 1, newlines
        if c == "\n":
            newlines += 1
        buf.append(c)
        i += 1
    return "".join(buf), n, newlines


def _match_dollar_quote_delim(text: str, idx: int) -> str | None:
    """Return PostgreSQL ``$tag$`` opening delimiter at ``idx``, or ``None`` if not a dollar-quote."""
    n = len(text)
    j = idx + 1
    if j >= n:
        return None
    if text[j] == "$":
        return "$$"
    if not (text[j].isalpha() or text[j] == "_"):
        return None
    j += 1
    while j < n and (text[j].isalnum() or text[j] == "_"):
        j += 1
    if j < n and text[j] == "$":
        return text[idx : j + 1]
    return None


def _try_scan_bracket_ident(text: str, idx: int) -> tuple[str, int] | None:
    """Scan a single-line T-SQL ``[ident]`` (supporting ``]]`` escapes); return ``None`` for empty/quoted/nested/multiline."""
    n = len(text)
    j = idx + 1
    k = j
    while k < n and text[k] in (" ", "\t"):
        k += 1
    if k < n and text[k] in ("'", '"'):
        return None
    buf: list[str] = []
    while j < n:
        c = text[j]
        if c in ("\r", "\n", "["):
            return None
        if c == "]":
            if j + 1 < n and text[j + 1] == "]":
                buf.append("]")
                j += 2
                continue
            ident = "".join(buf)
            return (ident, j + 1) if ident else None
        buf.append(c)
        j += 1
    return None


def tokenize_dsl(
    text: str,
    *,
    line_comments: tuple[str, ...] = (),
    block_comments: bool = False,
    double_quote_mode: str = "string",
    single_quotes: bool = False,
    sql_single_quote_escape: bool = False,
    block_strings: bool = False,
    dollar_quotes: bool = False,
    backtick_ident: bool = False,
    bracket_ident: bool = False,
    nested_block_comments: bool = False,
) -> list[DslToken]:
    """Tokenize DSL text in a single O(n) pass, stripping comments and isolating strings and quoted identifiers."""
    tokens: list[DslToken] = []
    n = len(text)
    i = 0
    line = 1

    while i < n:
        ch = text[i]
        if ch in " \t\r\n\f\v":
            if ch == "\n":
                line += 1
            i += 1
            continue

        # Line comments (e.g. //, --, #)
        matched_line_comment = False
        for prefix in line_comments:
            if text.startswith(prefix, i):
                nl = text.find("\n", i + len(prefix))
                i = n if nl == -1 else nl
                matched_line_comment = True
                break
        if matched_line_comment:
            continue

        # Block comments (/* ... */, with optional PostgreSQL nesting)
        if block_comments and text.startswith("/*", i):
            if nested_block_comments:
                depth, i = 1, i + 2
                while i < n and depth > 0:
                    if text.startswith("/*", i):
                        depth, i = depth + 1, i + 2
                    elif text.startswith("*/", i):
                        depth, i = depth - 1, i + 2
                    else:
                        line += text[i] == "\n"
                        i += 1
            else:
                close = text.find("*/", i + 2)
                if close == -1:
                    line += text.count("\n", i + 2)
                    i = n
                else:
                    line += text.count("\n", i + 2, close)
                    i = close + 2
            continue

        # GraphQL block strings ("""...""")
        if block_strings and text.startswith('"""', i):
            start_line = line
            i += 3
            buf: list[str] = []
            while i < n:
                if text.startswith('\\"""', i):
                    buf.append('"""')
                    i += 4
                    continue
                if text.startswith('"""', i):
                    i += 3
                    break
                if text[i] == "\n":
                    line += 1
                buf.append(text[i])
                i += 1
            tokens.append(DslToken("string", "".join(buf), start_line))
            continue

        # Double-quoted strings or SQL double-quoted identifiers
        if ch == '"' and double_quote_mode != "none":
            start_line = line
            if double_quote_mode == "ident":
                val, i, nl_cnt = _scan_doubled_quote(text, i + 1, '"')
                tokens.append(DslToken("quoted_ident", val, start_line))
            else:
                val, i, nl_cnt = _scan_escaped_quote(text, i + 1, '"')
                tokens.append(DslToken("string", val, start_line))
            line += nl_cnt
            continue

        # PostgreSQL escape strings (E'...' / e'...')
        if single_quotes and sql_single_quote_escape and ch in ("E", "e") and i + 1 < n and text[i + 1] == "'":
            start_line = line
            val, i, nl_cnt = _scan_doubled_quote(text, i + 2, "'", allow_backslash=True)
            line += nl_cnt
            tokens.append(DslToken("string", val, start_line))
            continue

        # Single-quoted strings
        if single_quotes and ch == "'":
            start_line = line
            if sql_single_quote_escape:
                val, i, nl_cnt = _scan_doubled_quote(text, i + 1, "'", allow_backslash=True, smart_sql_backslash=True)
            else:
                val, i, nl_cnt = _scan_escaped_quote(text, i + 1, "'")
            line += nl_cnt
            tokens.append(DslToken("string", val, start_line))
            continue

        # PostgreSQL dollar-quoted strings ($tag$...$tag$)
        if dollar_quotes and ch == "$":
            delim = _match_dollar_quote_delim(text, i)
            if delim is not None:
                start_line = line
                body_start = i + len(delim)
                close = text.find(delim, body_start)
                if close == -1:
                    content = text[body_start:]
                    i = n
                else:
                    content = text[body_start:close]
                    i = close + len(delim)
                line += content.count("\n")
                tokens.append(DslToken("string", content, start_line))
                continue

        # Backtick-quoted identifiers (MySQL, Avro IDL)
        if backtick_ident and ch == "`":
            start_line = line
            val, i, nl_cnt = _scan_doubled_quote(text, i + 1, "`")
            line += nl_cnt
            tokens.append(DslToken("quoted_ident", val, start_line))
            continue

        # T-SQL bracket identifiers ([dbo].[Orders])
        if bracket_ident and ch == "[":
            bracket_match = _try_scan_bracket_ident(text, i)
            if bracket_match is not None:
                val, i = bracket_match
                tokens.append(DslToken("quoted_ident", val, line))
                continue

        # Identifiers (allow SQL continuation `$` such as `app$v1$users` when dollar_quotes is active)
        if ch.isalpha() or ch == "_":
            start = i
            i += 1
            while i < n and (text[i].isalnum() or text[i] == "_" or (dollar_quotes and text[i] == "$")):
                i += 1
            tokens.append(DslToken("ident", text[start:i], line))
            continue

        # Numbers
        if ch.isdigit():
            start = i
            i += 1
            while i < n and (text[i].isalnum() or text[i] == "_"):
                i += 1
            tokens.append(DslToken("number", text[start:i], line))
            continue

        # Punctuation
        tokens.append(DslToken("punct", ch, line))
        i += 1

    return tokens


def _is_punct(tok: DslToken, ch: str) -> bool:
    return tok.kind == "punct" and tok.text == ch


def _is_ident(tok: DslToken, name: str | None = None) -> bool:
    return tok.kind == "ident" and (name is None or tok.text == name)


def _skip_balanced(tokens: list[DslToken], start: int, end: int, open_ch: str, close_ch: str) -> int:
    """Return index immediately after the matching ``close_ch`` for ``tokens[start] == open_ch``."""
    depth = 1
    i = start + 1
    while i < end and depth > 0:
        tok = tokens[i]
        if tok.kind == "punct":
            if tok.text == open_ch:
                depth += 1
            elif tok.text == close_ch:
                depth -= 1
        i += 1
    return i


def _block_inner_end(tokens: list[DslToken], open_idx: int, block_end: int, close_ch: str = "}") -> int:
    """Return exclusive end index of a balanced block's interior (excluding the closing delimiter when present)."""
    if block_end > open_idx + 1 and _is_punct(tokens[block_end - 1], close_ch):
        return block_end - 1
    return block_end


# ---------------------------------------------------------------------------
# 1. Protobuf (.proto)
# ---------------------------------------------------------------------------


def _skip_proto_option(tokens: list[DslToken], start: int, end: int) -> int:
    """Skip a Protobuf ``option ... ;`` statement, including balanced aggregate option blocks."""
    i = start + 1
    while i < end:
        tok = tokens[i]
        if tok.kind == "punct":
            if tok.text == ";":
                return i + 1
            if tok.text == "{":
                i = _skip_balanced(tokens, i, end, "{", "}")
                continue
            if tok.text == "(":
                i = _skip_balanced(tokens, i, end, "(", ")")
                continue
            if tok.text == "[":
                i = _skip_balanced(tokens, i, end, "[", "]")
                continue
        i += 1
    return end


def _parse_proto_service_body(tokens: list[DslToken], start: int, end: int, rpcs: list[str]) -> None:
    """Extract ``rpc`` method names strictly inside a ``service { ... }`` body."""
    i = start
    while i < end:
        tok = tokens[i]
        if _is_ident(tok, "option") and (i == start or _is_punct(tokens[i - 1], ";") or _is_punct(tokens[i - 1], "}")):
            i = _skip_proto_option(tokens, i, end)
            continue
        if _is_ident(tok, "rpc") and i + 2 < end and _is_ident(tokens[i + 1]) and _is_punct(tokens[i + 2], "("):
            rpcs.append(tokens[i + 1].text)
            i = _skip_balanced(tokens, i + 2, end, "(", ")")
            if i < end and _is_ident(tokens[i], "returns"):
                i += 1
                if i < end and _is_punct(tokens[i], "("):
                    i = _skip_balanced(tokens, i, end, "(", ")")
            if i < end and _is_punct(tokens[i], "{"):
                i = _skip_balanced(tokens, i, end, "{", "}")
            elif i < end and _is_punct(tokens[i], ";"):
                i += 1
            continue
        if _is_punct(tok, "{"):
            i = _skip_balanced(tokens, i, end, "{", "}")
            continue
        i += 1


def _parse_proto_message_body(tokens: list[DslToken], start: int, end: int, all_types: set[str]) -> None:
    """Recursively collect nested ``message`` and ``enum`` declarations inside a ``message { ... }`` body."""
    i = start
    while i < end:
        tok = tokens[i]
        if _is_ident(tok, "option") and (i == start or _is_punct(tokens[i - 1], ";") or _is_punct(tokens[i - 1], "}")):
            i = _skip_proto_option(tokens, i, end)
            continue
        if _is_ident(tok, "message") and i + 2 < end and _is_ident(tokens[i + 1]) and _is_punct(tokens[i + 2], "{"):
            all_types.add(tokens[i + 1].text)
            block_end = _skip_balanced(tokens, i + 2, end, "{", "}")
            _parse_proto_message_body(tokens, i + 3, _block_inner_end(tokens, i + 2, block_end), all_types)
            i = block_end
            continue
        if _is_ident(tok, "enum") and i + 2 < end and _is_ident(tokens[i + 1]) and _is_punct(tokens[i + 2], "{"):
            all_types.add(tokens[i + 1].text)
            i = _skip_balanced(tokens, i + 2, end, "{", "}")
            continue
        if _is_punct(tok, "{"):
            i = _skip_balanced(tokens, i, end, "{", "}")
            continue
        i += 1


def parse_proto_declarations(text: str) -> ProtoDeclarations:
    """Parse depth-0 services, messages, enums, nested message/enum types, and service-scoped RPCs from ``.proto``."""
    tokens = tokenize_dsl(
        text,
        line_comments=("//",),
        block_comments=True,
        double_quote_mode="string",
        single_quotes=True,
    )
    services: list[str] = []
    rpcs: list[str] = []
    top_types: list[str] = []
    all_types: set[str] = set()

    n = len(tokens)
    i = 0
    while i < n:
        tok = tokens[i]
        if _is_ident(tok, "option") and (i == 0 or _is_punct(tokens[i - 1], ";") or _is_punct(tokens[i - 1], "}")):
            i = _skip_proto_option(tokens, i, n)
            continue
        if _is_ident(tok, "service") and i + 2 < n and _is_ident(tokens[i + 1]) and _is_punct(tokens[i + 2], "{"):
            services.append(tokens[i + 1].text)
            block_end = _skip_balanced(tokens, i + 2, n, "{", "}")
            _parse_proto_service_body(tokens, i + 3, _block_inner_end(tokens, i + 2, block_end), rpcs)
            i = block_end
            continue
        if _is_ident(tok, "message") and i + 2 < n and _is_ident(tokens[i + 1]) and _is_punct(tokens[i + 2], "{"):
            name = tokens[i + 1].text
            top_types.append(name)
            all_types.add(name)
            block_end = _skip_balanced(tokens, i + 2, n, "{", "}")
            _parse_proto_message_body(tokens, i + 3, _block_inner_end(tokens, i + 2, block_end), all_types)
            i = block_end
            continue
        if _is_ident(tok, "enum") and i + 2 < n and _is_ident(tokens[i + 1]) and _is_punct(tokens[i + 2], "{"):
            name = tokens[i + 1].text
            top_types.append(name)
            all_types.add(name)
            i = _skip_balanced(tokens, i + 2, n, "{", "}")
            continue
        if _is_punct(tok, "{"):
            i = _skip_balanced(tokens, i, n, "{", "}")
            continue
        i += 1

    return ProtoDeclarations(
        services=tuple(dict.fromkeys(services)),
        rpcs=tuple(dict.fromkeys(rpcs)),
        top_level_types=tuple(dict.fromkeys(top_types)),
        all_types=frozenset(all_types),
    )


# ---------------------------------------------------------------------------
# 2. GraphQL SDL (.graphql / .gql)
# ---------------------------------------------------------------------------


def _skip_gql_directives(tokens: list[DslToken], start: int, end: int) -> int:
    """Skip zero or more GraphQL ``@directive`` / ``@directive(...)`` annotations."""
    i = start
    while i < end and _is_punct(tokens[i], "@"):
        i += 1
        if i < end and tokens[i].kind == "ident":
            i += 1
        if i < end and _is_punct(tokens[i], "("):
            i = _skip_balanced(tokens, i, end, "(", ")")
    return i


def _skip_gql_type_and_default(tokens: list[DslToken], start: int, end: int) -> int:
    """Skip a GraphQL field return type, optional ``= default`` value, and trailing directives."""
    i = start
    if i < end:
        if _is_punct(tokens[i], "["):
            i = _skip_balanced(tokens, i, end, "[", "]")
            if i < end and _is_punct(tokens[i], "!"):
                i += 1
        elif tokens[i].kind == "ident":
            i += 1
            if i < end and _is_punct(tokens[i], "!"):
                i += 1
    if i < end and _is_punct(tokens[i], "="):
        i += 1
        if i < end:
            if _is_punct(tokens[i], "{"):
                i = _skip_balanced(tokens, i, end, "{", "}")
            elif _is_punct(tokens[i], "["):
                i = _skip_balanced(tokens, i, end, "[", "]")
            elif _is_punct(tokens[i], "-") and i + 1 < end:
                i += 2
            else:
                i += 1
    return _skip_gql_directives(tokens, i, end)


def _parse_gql_fields(tokens: list[DslToken], start: int, end: int) -> list[str]:
    """Extract depth-0 field names from a GraphQL ``type``, ``interface``, or ``input`` block."""
    fields: list[str] = []
    i = start
    while i < end:
        tok = tokens[i]
        if tok.kind == "string":
            i += 1
            continue
        if _is_punct(tok, "@"):
            i = _skip_gql_directives(tokens, i, end)
            continue
        if tok.kind == "ident" and i + 1 < end:
            nxt = tokens[i + 1]
            if _is_punct(nxt, "("):
                fields.append(tok.text)
                i = _skip_balanced(tokens, i + 1, end, "(", ")")
                if i < end and _is_punct(tokens[i], ":"):
                    i = _skip_gql_type_and_default(tokens, i + 1, end)
                continue
            if _is_punct(nxt, ":"):
                fields.append(tok.text)
                i = _skip_gql_type_and_default(tokens, i + 2, end)
                continue
        if _is_punct(tok, "{"):
            i = _skip_balanced(tokens, i, end, "{", "}")
        elif _is_punct(tok, "("):
            i = _skip_balanced(tokens, i, end, "(", ")")
        elif _is_punct(tok, "["):
            i = _skip_balanced(tokens, i, end, "[", "]")
        else:
            i += 1
    return fields


def _parse_gql_schema_ops(tokens: list[DslToken], start: int, end: int) -> dict[str, str]:
    """Parse ``query: TypeName`` / ``mutation: TypeName`` / ``subscription: TypeName`` inside ``schema { ... }``."""
    ops: dict[str, str] = {}
    i = start
    while i < end:
        if _is_punct(tokens[i], "@"):
            i = _skip_gql_directives(tokens, i, end)
            continue
        if (
            tokens[i].kind == "ident"
            and tokens[i].text in _GQL_ROOT_OPS
            and i + 2 < end
            and _is_punct(tokens[i + 1], ":")
            and tokens[i + 2].kind == "ident"
        ):
            ops[tokens[i].text] = tokens[i + 2].text
            i += 3
            continue
        i += 1
    return ops


def parse_graphql_declarations(text: str) -> GraphqlDeclarations:
    """Parse GraphQL SDL root operations (honoring ``schema`` / ``extend schema``) and non-root fields."""
    raw_tokens = tokenize_dsl(
        text,
        line_comments=("#",),
        block_comments=False,
        double_quote_mode="string",
        block_strings=True,
        single_quotes=False,
    )
    # Commas are insignificant lexical whitespace in the GraphQL specification.
    tokens = [tok for tok in raw_tokens if not _is_punct(tok, ",")]

    has_explicit_schema = False
    schema_ops: dict[str, str] = {}
    blocks: list[tuple[str, str, list[str]]] = []

    n = len(tokens)
    i = 0
    while i < n:
        tok = tokens[i]
        if tok.kind == "string":
            i += 1
            continue
        if _is_punct(tok, "@"):
            i = _skip_gql_directives(tokens, i, n)
            continue

        is_extend = False
        if _is_ident(tok, "extend") and i + 1 < n and tokens[i + 1].kind == "ident":
            is_extend = True
            i += 1
            tok = tokens[i]

        if _is_ident(tok, "schema"):
            i = _skip_gql_directives(tokens, i + 1, n)
            if i < n and _is_punct(tokens[i], "{"):
                block_end = _skip_balanced(tokens, i, n, "{", "}")
                parsed_ops = _parse_gql_schema_ops(tokens, i + 1, _block_inner_end(tokens, i, block_end))
                if parsed_ops:
                    if not is_extend:
                        has_explicit_schema = True
                    schema_ops.update(parsed_ops)
                i = block_end
            continue

        if (
            tok.kind == "ident"
            and tok.text in ("type", "interface", "input")
            and i + 1 < n
            and _is_ident(tokens[i + 1])
        ):
            decl_kind = tok.text
            type_name = tokens[i + 1].text
            i += 2
            if decl_kind in ("type", "interface") and i < n and _is_ident(tokens[i], "implements"):
                i += 1
                while i < n and (_is_ident(tokens[i]) or _is_punct(tokens[i], "&") or _is_punct(tokens[i], ",")):
                    i += 1
            i = _skip_gql_directives(tokens, i, n)
            if i < n and _is_punct(tokens[i], "{"):
                block_end = _skip_balanced(tokens, i, n, "{", "}")
                fields = _parse_gql_fields(tokens, i + 1, _block_inner_end(tokens, i, block_end))
                blocks.append((decl_kind, type_name, fields))
                i = block_end
            continue

        if _is_ident(tok, "directive"):
            i += 1
            if i < n and _is_punct(tokens[i], "@"):
                i += 1
            if i < n and _is_ident(tokens[i]):
                i += 1
            if i < n and _is_punct(tokens[i], "("):
                i = _skip_balanced(tokens, i, n, "(", ")")
            continue

        if _is_punct(tok, "{"):
            i = _skip_balanced(tokens, i, n, "{", "}")
        elif _is_punct(tok, "("):
            i = _skip_balanced(tokens, i, n, "(", ")")
        else:
            i += 1

    if has_explicit_schema:
        resolved_roots = frozenset(schema_ops.values())
    else:
        effective = dict(_GQL_DEFAULT_ROOT_TYPES)
        effective.update(schema_ops)
        resolved_roots = frozenset(effective.values())

    operations: list[str] = []
    non_root_fields: set[str] = set()
    for decl_kind, type_name, fields in blocks:
        if decl_kind == "type" and type_name in resolved_roots:
            operations.extend(fields)
        else:
            non_root_fields.update(fields)

    return GraphqlDeclarations(
        operations=tuple(dict.fromkeys(operations)),
        non_root_fields=frozenset(non_root_fields),
        root_type_names=resolved_roots,
    )


# ---------------------------------------------------------------------------
# 3. SQL DDL (.sql)
# ---------------------------------------------------------------------------


def parse_sql_ddl_declarations(text: str) -> list[tuple[str, list[str]]]:
    """Parse ``CREATE [OR REPLACE|ALTER] [MODIFIERS] (TABLE|VIEW|FUNCTION|PROCEDURE|PROC) [IF NOT EXISTS] <qualified_name>``."""
    tokens = tokenize_dsl(
        text,
        line_comments=("--",),
        block_comments=True,
        double_quote_mode="ident",
        single_quotes=True,
        sql_single_quote_escape=True,
        dollar_quotes=True,
        backtick_ident=True,
        bracket_ident=True,
        nested_block_comments=True,
    )
    results: list[tuple[str, list[str]]] = []
    paren_depth = begin_depth = case_depth = 0
    stmt_start, in_privilege_stmt, priv_saw_clause, in_routine_stmt = True, False, False, False
    n, i = len(tokens), 0

    def _kw(idx: int, *names: str) -> bool:
        return idx < n and tokens[idx].kind == "ident" and tokens[idx].text.upper() in names

    _tx_next = ("TRANSACTION", "TRAN", "WORK", "DISTRIBUTED", "IMMEDIATE", "DEFERRED", "EXCLUSIVE", "ISOLATION", "READ", "NOT", "DEFERRABLE")  # fmt: skip
    _non_block_prev = ("COLUMN", "ADD", "DROP", "ALTER", "RENAME", "MODIFY", "CHANGE", "OF", "SET", "SELECT", "FROM", "WHERE", "ON", "TO", "INTO", "BY", "AND", "OR")  # fmt: skip
    while i < n:
        tok = tokens[i]
        if _is_punct(tok, "(") or _is_punct(tok, ")"):
            paren_depth = paren_depth + 1 if tok.text == "(" else max(0, paren_depth - 1)
            stmt_start, i = False, i + 1
            continue
        if paren_depth == 0 and _is_punct(tok, ";"):
            stmt_start, in_privilege_stmt, priv_saw_clause, in_routine_stmt, i = True, False, False, in_routine_stmt and begin_depth > 0, i + 1  # fmt: skip
            continue
        if (
            paren_depth == 0
            and _kw(i, "GO")
            and (i == 0 or tokens[i - 1].line != tok.line)
            and (i + 1 == n or tokens[i + 1].line != tok.line)
        ):
            stmt_start, begin_depth, case_depth, in_privilege_stmt, priv_saw_clause, in_routine_stmt, i = True, 0, 0, False, False, False, i + 1  # fmt: skip
            continue
        up = tok.text.upper() if tok.kind == "ident" else ""
        if paren_depth == 0 and up == "CASE":
            case_depth, stmt_start, i = case_depth + 1, False, i + 1
            continue
        if paren_depth == 0 and up == "BEGIN":
            prev_is_id = i > 0 and ((tokens[i - 1].kind == "punct" and tokens[i - 1].text in ".,=<>!+-*/|") or _kw(i - 1, *_non_block_prev))  # fmt: skip
            next_stops = i + 1 >= n or (tokens[i + 1].kind == "punct" and tokens[i + 1].text in ";,.=<>!+-*/)]")
            if (stmt_start or begin_depth > 0 or in_routine_stmt or (i > 0 and _is_punct(tokens[i - 1], ":"))) and not prev_is_id and not _kw(i + 1, *_tx_next) and not next_stops:  # fmt: skip
                begin_depth += 1
            stmt_start, i = False, i + 1
            continue
        if paren_depth == 0 and up == "END":
            if _kw(i + 1, "CASE"):
                case_depth, stmt_start, i = max(0, case_depth - 1), False, i + 2
                continue
            if _kw(i + 1, "IF", "LOOP", "WHILE", "REPEAT"):
                stmt_start, i = False, i + 2
                continue
            if case_depth > 0:
                case_depth -= 1
            elif begin_depth > 0:
                begin_depth -= 1
                in_routine_stmt = in_routine_stmt and begin_depth > 0
            stmt_start, i = False, i + 1
            continue
        at_line_start = i == 0 or tokens[i - 1].line != tok.line
        if (
            paren_depth == 0
            and begin_depth == 0
            and (stmt_start or at_line_start)
            and up in ("GRANT", "REVOKE", "DENY")
        ):
            in_privilege_stmt, priv_saw_clause, stmt_start, i = True, False, False, i + 1
            continue
        if paren_depth == 0 and in_privilege_stmt and up:
            if up in ("ON", "TO", "FROM"):
                priv_saw_clause = True
            elif up == "CREATE" and priv_saw_clause and at_line_start:
                in_privilege_stmt = priv_saw_clause = False
        if paren_depth == 0 and begin_depth == 0 and not in_privilege_stmt and up == "CREATE":
            stmt_start, j = False, i + 1
            if _kw(j, "OR") and _kw(j + 1, "REPLACE", "ALTER"):
                j += 2
            while j < n and tokens[j].kind == "ident":
                mj = tokens[j].text.upper()
                if mj in _SQL_CREATE_MODIFIERS:
                    j += 1
                elif (mj == "ALGORITHM" and j + 2 < n and _is_punct(tokens[j + 1], "=")) or (
                    mj == "SQL" and j + 2 < n and _kw(j + 1, "SECURITY")
                ):
                    j += 3
                elif mj == "DEFINER" and j + 2 < n and _is_punct(tokens[j + 1], "="):
                    j += 3
                    if j + 1 < n and _is_punct(tokens[j], "(") and _is_punct(tokens[j + 1], ")"):
                        j += 2
                    if j + 1 < n and _is_punct(tokens[j], "@"):
                        j += 2
                else:
                    break
            if j < n and tokens[j].kind == "ident" and tokens[j].text.upper() in ("FUNCTION", "PROCEDURE", "PROC", "TRIGGER"):  # fmt: skip
                in_routine_stmt = True
            if j < n and tokens[j].kind == "ident" and tokens[j].text.upper() in _SQL_TARGET_KINDS:
                j += 1
                if _kw(j, "IF") and _kw(j + 1, "NOT") and _kw(j + 2, "EXISTS"):
                    j += 3
                if j < n and tokens[j].kind in ("ident", "quoted_ident"):
                    first_part = tokens[j].text.strip()
                    if first_part:
                        parts, j = [first_part], j + 1
                        while (
                            j + 1 < n and _is_punct(tokens[j], ".") and tokens[j + 1].kind in ("ident", "quoted_ident")
                        ):
                            if seg := tokens[j + 1].text.strip():
                                parts.append(seg)
                            j += 2
                        results.append((".".join(parts), parts))
                        i = j
                        continue
        if paren_depth == 0:
            stmt_start = False
        i += 1
    return results


# ---------------------------------------------------------------------------
# 4. Prisma (.prisma)
# ---------------------------------------------------------------------------


def parse_prisma_declarations(text: str) -> list[str]:
    """Parse depth-0 ``model``, ``enum``, and ``view`` declaration names from a Prisma schema."""
    tokens = tokenize_dsl(
        text,
        line_comments=("//",),
        block_comments=True,
        double_quote_mode="string",
        single_quotes=False,
    )
    decls: list[str] = []
    n = len(tokens)
    i = 0
    while i < n:
        tok = tokens[i]
        if (
            tok.kind == "ident"
            and tok.text in _PRISMA_BLOCK_KINDS
            and i + 2 < n
            and _is_ident(tokens[i + 1])
            and _is_punct(tokens[i + 2], "{")
        ):
            decls.append(tokens[i + 1].text)
            i = _skip_balanced(tokens, i + 2, n, "{", "}")
            continue
        if _is_punct(tok, "{"):
            i = _skip_balanced(tokens, i, n, "{", "}")
            continue
        i += 1
    return decls


# ---------------------------------------------------------------------------
# 5. Avro IDL (.avdl)
# ---------------------------------------------------------------------------


def _is_avdl_name(tok: DslToken) -> bool:
    return tok.kind in ("ident", "quoted_ident") and bool(tok.text)


def _skip_avdl_annotations(tokens: list[DslToken], start: int, end: int, namespaces: set[str]) -> int:
    """Skip zero or more ``@name`` / ``@name(...)`` Avro IDL annotations, collecting ``@namespace("...")``."""
    i = start
    while i < end and _is_punct(tokens[i], "@"):
        i += 1
        name_parts: list[str] = []
        if i < end and _is_avdl_name(tokens[i]):
            name_parts.append(tokens[i].text)
            i += 1
            while (
                i + 1 < end
                and tokens[i].kind == "punct"
                and tokens[i].text in (".", "-")
                and _is_avdl_name(tokens[i + 1])
            ):
                name_parts.append(tokens[i].text)
                name_parts.append(tokens[i + 1].text)
                i += 2
        ann_name = "".join(name_parts)
        if i < end and _is_punct(tokens[i], "("):
            close_p = _skip_balanced(tokens, i, end, "(", ")")
            if ann_name == "namespace" and close_p == i + 3 and tokens[i + 1].kind == "string":
                ns = tokens[i + 1].text.strip()
                if ns:
                    namespaces.add(ns)
            i = close_p
    return i


def _strip_avdl_annotations_slice(tokens: list[DslToken], start: int, end: int, namespaces: set[str]) -> list[DslToken]:
    """Return slice ``tokens[start:end]`` with all ``@name`` / ``@name(...)`` annotations stripped."""
    cleaned: list[DslToken] = []
    i = start
    while i < end:
        if _is_punct(tokens[i], "@"):
            i = _skip_avdl_annotations(tokens, i, end, namespaces)
            continue
        cleaned.append(tokens[i])
        i += 1
    return cleaned


_OPEN_TO_DEPTH_IDX: dict[str, int] = {"{": 0, "(": 1, "[": 2, "<": 3}
_CLOSE_TO_DEPTH_IDX: dict[str, int] = {"}": 0, ")": 1, "]": 2, ">": 3}


def _step_depths(depths: list[int], ch: str) -> None:
    """Update ``[brace, paren, bracket, angle]`` nesting counters in place for delimiter ``ch``."""
    idx = _OPEN_TO_DEPTH_IDX.get(ch)
    if idx is not None:
        depths[idx] += 1
        return
    idx = _CLOSE_TO_DEPTH_IDX.get(ch)
    if idx is not None and depths[idx] > 0:
        depths[idx] -= 1


def _split_tokens_top_level(tokens: list[DslToken], sep: str) -> list[list[DslToken]]:
    """Split a token sequence on ``punct(sep)`` only at depth 0 of ``{}``, ``()``, ``[]``, and ``<>``."""
    parts: list[list[DslToken]] = []
    cur: list[DslToken] = []
    depths = [0, 0, 0, 0]
    for tok in tokens:
        if tok.kind == "punct":
            ch = tok.text
            if ch == sep and not any(depths):
                parts.append(cur)
                cur = []
                continue
            _step_depths(depths, ch)
        cur.append(tok)
    parts.append(cur)
    return parts


def _scan_avdl_statement_end(tokens: list[DslToken], start: int, end: int) -> tuple[int, bool]:
    """Find the next depth-0 ``;`` starting from ``start``, returning ``(idx_after_semi_or_end, found_semi)``."""
    depths = [0, 0, 0, 0]
    i = start
    while i < end:
        tok = tokens[i]
        if tok.kind == "punct":
            if tok.text == ";" and not any(depths):
                return i + 1, True
            _step_depths(depths, tok.text)
        i += 1
    return end, False


def _is_valid_avdl_throws_tail(tail: list[DslToken]) -> bool:
    """Return True if ``tail`` is empty, ``oneway``, or ``throws Name (, Name)*``."""
    if not tail:
        return True
    if len(tail) == 1 and _is_ident(tail[0], "oneway"):
        return True
    if not _is_ident(tail[0], "throws") or len(tail) < 2:
        return False
    i = 1
    n = len(tail)
    while i < n:
        if not _is_avdl_name(tail[i]):
            return False
        i += 1
        while i + 1 < n and _is_punct(tail[i], ".") and _is_avdl_name(tail[i + 1]):
            i += 2
        if i == n:
            return True
        if not _is_punct(tail[i], ",") or i + 1 >= n:
            return False
        i += 1
    return False


def _extract_avdl_message_name(stmt_tokens: list[DslToken]) -> str | None:
    """Parse a single annotation-stripped Avro IDL statement as a protocol message declaration."""
    if not stmt_tokens:
        return None
    if stmt_tokens[0].kind == "ident" and stmt_tokens[0].text in _AVDL_NON_MESSAGE_HEADS:
        return None

    depths = [0, 0, 0, 0]
    paren_open = -1
    last_top_paren: tuple[int, int] | None = None
    for idx, tok in enumerate(stmt_tokens):
        if tok.kind != "punct":
            continue
        ch = tok.text
        if ch == "(":
            if not any(depths):
                paren_open = idx
            depths[1] += 1
        elif ch == ")" and depths[1] > 0:
            depths[1] -= 1
            if not any(depths) and paren_open != -1:
                last_top_paren = (paren_open, idx)
                paren_open = -1
        else:
            _step_depths(depths, ch)

    if last_top_paren is None:
        return None
    open_p, close_p = last_top_paren
    if not _is_valid_avdl_throws_tail(stmt_tokens[close_p + 1 :]):
        return None
    before_p = stmt_tokens[:open_p]
    if len(before_p) < 2:
        return None
    msg_tok = before_p[-1]
    if not _is_avdl_name(msg_tok) or _is_punct(before_p[-2], "."):
        return None
    if msg_tok.kind == "ident" and msg_tok.text in _AVDL_MSG_SKIP_NAMES:
        return None
    return msg_tok.text


def _extract_avdl_record_fields(
    tokens: list[DslToken], start: int, end: int, namespaces: set[str], out: set[str]
) -> None:
    """Extract field names from an Avro ``record`` or ``error`` block."""
    cleaned = _strip_avdl_annotations_slice(tokens, start, end, namespaces)
    for stmt in _split_tokens_top_level(cleaned, ";"):
        if not stmt:
            continue
        for decl_idx, decl in enumerate(_split_tokens_top_level(stmt, ",")):
            lhs = _split_tokens_top_level(decl, "=")[0]
            if not lhs:
                continue
            if _is_avdl_name(lhs[-1]) and (decl_idx > 0 or len(lhs) >= 2):
                out.add(lhs[-1].text)


def _parse_avdl_scope(
    tokens: list[DslToken],
    start: int,
    end: int,
    *,
    namespaces: set[str],
    types: list[str],
    messages: list[str],
    top_level_messages: list[str],
    allowed_members: set[str],
    in_protocol: bool,
) -> bool:
    """Parse declarations inside either the top-level ``.avdl`` scope or a ``protocol { ... }`` body."""
    saw_protocol = False
    i = start
    while i < end:
        i = _skip_avdl_annotations(tokens, i, end, namespaces)
        if i >= end:
            break
        tok = tokens[i]

        if _is_punct(tok, ";"):
            i += 1
            continue

        if _is_ident(tok, "namespace") and i + 1 < end and _is_avdl_name(tokens[i + 1]):
            parts = [tokens[i + 1].text]
            j = i + 2
            while j + 1 < end and _is_punct(tokens[j], ".") and _is_avdl_name(tokens[j + 1]):
                parts.append(tokens[j + 1].text)
                j += 2
            namespaces.add(".".join(parts))
            i = j + 1 if j < end and _is_punct(tokens[j], ";") else j
            continue

        if _is_ident(tok, "protocol") and i + 1 < end and _is_avdl_name(tokens[i + 1]):
            types.append(tokens[i + 1].text)
            j = _skip_avdl_annotations(tokens, i + 2, end, namespaces)
            if j < end and _is_punct(tokens[j], "{"):
                saw_protocol = True
                block_end = _skip_balanced(tokens, j, end, "{", "}")
                _parse_avdl_scope(
                    tokens,
                    j + 1,
                    _block_inner_end(tokens, j, block_end),
                    namespaces=namespaces,
                    types=types,
                    messages=messages,
                    top_level_messages=top_level_messages,
                    allowed_members=allowed_members,
                    in_protocol=True,
                )
                i = block_end
            else:
                i = j
            continue

        if _is_ident(tok, "fixed") and i + 1 < end and _is_avdl_name(tokens[i + 1]):
            types.append(tokens[i + 1].text)
            i, _ = _scan_avdl_statement_end(tokens, i + 2, end)
            continue

        if _is_ident(tok, "enum") and i + 1 < end and _is_avdl_name(tokens[i + 1]):
            types.append(tokens[i + 1].text)
            j = _skip_avdl_annotations(tokens, i + 2, end, namespaces)
            if j < end and _is_punct(tokens[j], "{"):
                block_end = _skip_balanced(tokens, j, end, "{", "}")
                enum_tokens = _strip_avdl_annotations_slice(
                    tokens, j + 1, _block_inner_end(tokens, j, block_end), namespaces
                )
                for etok in enum_tokens:
                    if _is_avdl_name(etok):
                        allowed_members.add(etok.text)
                j = block_end
                if j + 1 < end and _is_punct(tokens[j], "=") and _is_avdl_name(tokens[j + 1]):
                    j += 2
                if j < end and _is_punct(tokens[j], ";"):
                    j += 1
            i = j
            continue

        if tok.kind == "ident" and tok.text in ("record", "error") and i + 1 < end and _is_avdl_name(tokens[i + 1]):
            types.append(tokens[i + 1].text)
            j = _skip_avdl_annotations(tokens, i + 2, end, namespaces)
            if j < end and _is_punct(tokens[j], "{"):
                block_end = _skip_balanced(tokens, j, end, "{", "}")
                _extract_avdl_record_fields(
                    tokens, j + 1, _block_inner_end(tokens, j, block_end), namespaces, allowed_members
                )
                j = block_end
                if j < end and _is_punct(tokens[j], ";"):
                    j += 1
            i = j
            continue

        if tok.kind == "ident" and tok.text in ("import", "schema"):
            i, _ = _scan_avdl_statement_end(tokens, i + 1, end)
            continue

        stmt_end, found_semi = _scan_avdl_statement_end(tokens, i, end)
        if found_semi:
            stmt_tokens = _strip_avdl_annotations_slice(tokens, i, stmt_end - 1, namespaces)
            msg_name = _extract_avdl_message_name(stmt_tokens)
            if msg_name is not None:
                if in_protocol:
                    messages.append(msg_name)
                else:
                    top_level_messages.append(msg_name)
        i = stmt_end

    return saw_protocol


def parse_avdl_declarations(text: str) -> AvdlDeclarations:
    """Parse namespaces, protocol/record/enum/fixed/error types, messages, and member names from ``.avdl``."""
    tokens = tokenize_dsl(
        text,
        line_comments=("//",),
        block_comments=True,
        double_quote_mode="string",
        single_quotes=False,
        backtick_ident=True,
    )
    namespaces: set[str] = set()
    types: list[str] = []
    messages: list[str] = []
    top_level_messages: list[str] = []
    allowed_members: set[str] = set()

    saw_protocol = _parse_avdl_scope(
        tokens,
        0,
        len(tokens),
        namespaces=namespaces,
        types=types,
        messages=messages,
        top_level_messages=top_level_messages,
        allowed_members=allowed_members,
        in_protocol=False,
    )
    if not saw_protocol:
        messages.extend(top_level_messages)

    return AvdlDeclarations(
        namespaces=frozenset(namespaces),
        types=tuple(dict.fromkeys(types)),
        messages=tuple(dict.fromkeys(messages)),
        allowed_members=frozenset(allowed_members),
    )
