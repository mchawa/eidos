"""Pure-stdlib explicit O(n) SQL lexer state machine and top-level statement segmenter.

Supports PostgreSQL, SQLite, MySQL, and T-SQL lexical and statement-boundary
constructs without backtracking regular expressions:

- Standard single-quoted strings ``'...'`` with ``''`` escaping, PostgreSQL
  ``E'...'`` escape strings, and smart MySQL ``\\'`` handling that keeps
  trailing-backslash defaults (``DEFAULT '\\' NOT NULL``, ``'\\'::text``,
  ``'\\'||'a'``) cleanly closed.
- PostgreSQL dollar-quoted strings (``$$...$$``, ``$tag$...$tag$``).
- Line comments (``-- ...``, MySQL ``# ...`` outside identifiers/operators)
  and PostgreSQL-compatible nested ``/* ... */`` block comments.
- Quoted identifiers (``"..."``, `` `...` ``, ``[...]`` with ``]]`` escape).
- MySQL ``DELIMITER`` client directives and T-SQL ``GO`` batch separators.
- Top-level statement segmentation separating routine/trigger/compound
  ``BEGIN ... END`` (and ``BEGIN ATOMIC ... END``) blocks from transaction
  control (``BEGIN;``, ``BEGIN TRANSACTION;``, ``BEGIN IMMEDIATE;``,
  ``BEGIN [NOT] DEFERRABLE;``, etc.) and column/identifier ``begin``/``end``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum

SQL_CREATE_MODIFIERS: frozenset[str] = frozenset(
    {"GLOBAL", "LOCAL", "TEMP", "TEMPORARY", "UNLOGGED", "MATERIALIZED"}
) | frozenset({"FOREIGN", "RECURSIVE", "VIRTUAL", "EDITIONABLE", "NONEDITIONABLE"})
SQL_TARGET_KINDS: frozenset[str] = frozenset({"TABLE", "VIEW", "FUNCTION", "PROCEDURE", "PROC"})
SQL_ROUTINE_KINDS: frozenset[str] = frozenset({"FUNCTION", "PROCEDURE", "PROC", "TRIGGER", "EVENT"})

_SQL_STRING_CLOSE_FOLLOW: frozenset[str] = frozenset(" \t\r\n\f\v,);]|+=:<>!/-*")
_SQL_WHITESPACE: frozenset[str] = frozenset(" \t\r\n\f\v")
_ASCII_IDENT_START: frozenset[str] = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_")
_ASCII_IDENT_CONT: frozenset[str] = _ASCII_IDENT_START | frozenset("0123456789$")
_ASCII_DIGITS: frozenset[str] = frozenset("0123456789")
_ASCII_NUM_CONT: frozenset[str] = _ASCII_IDENT_START | _ASCII_DIGITS

_TSQL_TEMP_IDENT_PREV_KEYWORDS: frozenset[str] = frozenset(
    {"TABLE", "EXISTS", "FROM", "JOIN", "INTO", "UPDATE", "TRUNCATE", "ON", "PROCEDURE", "PROC"}
)
_TX_NEXT_KEYWORDS: frozenset[str] = frozenset(
    {"TRANSACTION", "TRAN", "WORK", "DISTRIBUTED", "IMMEDIATE", "DEFERRED"}
) | frozenset({"EXCLUSIVE", "ISOLATION", "READ", "NOT", "DEFERRABLE"})
_DDL_IDENT_PREV_KEYWORDS: frozenset[str] = frozenset(
    {"COLUMN", "ADD", "DROP", "ALTER", "RENAME", "MODIFY", "CHANGE", "OF"}
)
_NON_BLOCK_PREV_KEYWORDS: frozenset[str] = _DDL_IDENT_PREV_KEYWORDS | frozenset(
    {"SET", "SELECT", "FROM", "WHERE", "ON", "TO", "INTO", "BY", "AND", "OR"}
)
_END_IDENT_PREV_KEYWORDS: frozenset[str] = _NON_BLOCK_PREV_KEYWORDS | frozenset({"THEN", "ELSE", "WHEN"})
_CASE_IDENT_NEXT_KEYWORDS: frozenset[str] = frozenset(
    {"FROM", "WHERE", "GROUP", "ORDER", "LIMIT", "HAVING", "INTO", "SET", "AS", "END"}
)
_CASE_IDENT_NEXT_PUNCT: frozenset[str] = frozenset(";,.)]=")
_NON_BLOCK_PREV_PUNCT: frozenset[str] = frozenset(".,=<>!+-*/|")
_BEGIN_STOP_PUNCT: frozenset[str] = frozenset(";,.=<>!+-*/()[]|:")
_END_NON_BLOCK_FOLLOW: frozenset[str] = frozenset({"IF", "LOOP", "WHILE", "REPEAT", "FOR"})
_END_TRY_CATCH_FOLLOW: frozenset[str] = frozenset({"TRY", "CATCH"})

_SEMICOLONLESS_CONT_PUNCT: frozenset[str] = frozenset(".,=<>!+-*/|(:")
_SEMICOLONLESS_CONT_KEYWORDS: frozenset[str] = frozenset(
    {"AS", "DO", "ALSO", "INSTEAD", "THEN", "ELSE", "EXPLAIN", "WITH"}
) | frozenset({"UNION", "INTERSECT", "EXCEPT", "ON", "TO", "FROM", "OF"})
_PRIVILEGE_START_KEYWORDS: frozenset[str] = frozenset({"GRANT", "REVOKE", "DENY"})
_PRIVILEGE_CLAUSE_KEYWORDS: frozenset[str] = frozenset({"ON", "TO", "FROM"})


class SqlLexerState(Enum):
    """Explicit states of the linear-time SQL lexer state machine."""

    NORMAL = "normal"
    LINE_COMMENT = "line_comment"
    BLOCK_COMMENT = "block_comment"
    SINGLE_QUOTED_STRING = "single_quoted_string"
    PG_ESCAPE_STRING = "pg_escape_string"
    DOLLAR_QUOTED_STRING = "dollar_quoted_string"
    DOUBLE_QUOTED_IDENT = "double_quoted_ident"
    BACKTICK_IDENT = "backtick_ident"
    BRACKET_IDENT = "bracket_ident"
    IDENT = "ident"
    NUMBER = "number"


_SINGLE_CHAR_STATES: dict[str, SqlLexerState] = {
    '"': SqlLexerState.DOUBLE_QUOTED_IDENT,
    "'": SqlLexerState.SINGLE_QUOTED_STRING,
    "$": SqlLexerState.DOLLAR_QUOTED_STRING,
    "`": SqlLexerState.BACKTICK_IDENT,
    "[": SqlLexerState.BRACKET_IDENT,
}


@dataclass(frozen=True, slots=True)
class SqlToken:
    """Single lexical token emitted by ``tokenize_sql``."""

    kind: str  # "ident" | "quoted_ident" | "string" | "number" | "punct" | "delimiter"
    text: str
    start: int
    end: int
    line: int = 1


_SQL_POST_STRING_KEYWORDS: frozenset[str] = (
    frozenset({"NOT", "NULL", "AS", "AND", "OR", "IS", "IN", "ON", "THEN", "ELSE", "END", "WHEN"})
    | frozenset({"FROM", "WHERE", "GROUP", "ORDER", "HAVING", "LIMIT", "OFFSET", "UNION", "INTERSECT", "EXCEPT"})
    | frozenset({"DEFAULT", "PRIMARY", "UNIQUE", "CHECK", "REFERENCES", "COLLATE", "CONSTRAINT", "COMMENT"})
    | frozenset({"GENERATED", "WITHOUT", "STRICT", "USING", "RETURNING", "SET", "VALUES", "INTO", "ASC", "DESC"})
    | frozenset({"NULLS", "LIKE", "ILIKE", "SIMILAR", "BETWEEN", "CASE", "COMMIT", "GO", "DELIMITER", "ENGINE"})
    | frozenset({"CHARACTER", "CHARSET", "AUTO_INCREMENT", "UNSIGNED"})
)


def _has_mysql_closing_quote_ahead(text: str, after_pos: int, quote: str) -> bool:
    """Bounded O(1) lookahead after ``\\'`` followed by space/tab/comma to distinguish MySQL escapes from PG trailing ``\\``."""
    n = len(text)
    first_ch = text[after_pos]
    j = after_pos + 1 if first_ch == "," else after_pos
    while j < n and text[j] in (" ", "\t"):
        j += 1
    if j >= n or text[j] in "\r\n,);]|+=:<>!/-*":
        return False
    ch = text[j]
    if ch == quote:
        return first_ch != "," and (j + 1 >= n or text[j + 1] in _SQL_STRING_CLOSE_FOLLOW)
    leading_sql_kw = False
    if first_ch != "," and ch in _ASCII_IDENT_START:
        w_end = j + 1
        while w_end < n and text[w_end] in _ASCII_NUM_CONT:
            w_end += 1
        leading_sql_kw = text[j:w_end].upper() in _SQL_POST_STRING_KEYWORDS
    limit, k, quote_count = min(n, j + 256), j, 0
    while k < limit:
        c = text[k]
        if c in ("\r", "\n", ";") or (quote_count == 0 and c in (",", ")") and (leading_sql_kw or first_ch == ",")):
            break
        if c == "\\" and k + 1 < limit:
            if text[k + 1] == quote:
                return True
            k += 2
            continue
        if c == quote:
            if k + 1 < limit and text[k + 1] == quote:
                k += 2
                continue
            quote_count += 1
            if quote_count == 1 and (k + 1 >= n or text[k + 1] in _SQL_STRING_CLOSE_FOLLOW):
                return True
        k += 1
    return quote_count % 2 == 1


def scan_doubled_quote(
    text: str,
    start: int,
    quote: str,
    *,
    allow_backslash: bool = False,
    smart_sql_backslash: bool = False,
) -> tuple[str, int, int]:
    """Scan a doubled-delimiter string or quoted identifier starting right after opening ``quote``."""
    n = len(text)
    i = start
    buf: list[str] = []
    newlines = 0
    saw_mysql_quote_escape = False
    while i < n:
        ch = text[i]
        if allow_backslash and ch == "\\" and i + 1 < n:
            nxt = text[i + 1]
            if smart_sql_backslash:
                if nxt == "\\":
                    buf.append("\\")
                    i += 2
                    continue
                if nxt == quote:
                    if i + 2 >= n or text[i + 2] in _SQL_STRING_CLOSE_FOLLOW:
                        if saw_mysql_quote_escape or (
                            i + 2 < n
                            and text[i + 2] in (" ", "\t", ",")
                            and _has_mysql_closing_quote_ahead(text, i + 2, quote)
                        ):
                            saw_mysql_quote_escape = True
                            buf.append(quote)
                            i += 2
                            continue
                        # PostgreSQL/SQLite trailing literal backslash (e.g. DEFAULT '\' NOT NULL, '\'::text).
                        buf.append(ch)
                        i += 1
                        continue
                    if text[i + 2] == quote:
                        if i + 3 >= n or text[i + 3] in _SQL_STRING_CLOSE_FOLLOW:
                            # MySQL escaped quote immediately before the closing quote (e.g. '\'hello\'').
                            saw_mysql_quote_escape = True
                            buf.append(quote)
                            i += 2
                            continue
                        # Standard SQL literal backslash followed by a doubled-quote escape (e.g. 'a\''b').
                        buf.append(ch)
                        i += 1
                        continue
                    # MySQL escaped quote inside string content (e.g. 'it\'s ...').
                    saw_mysql_quote_escape = True
                    buf.append(quote)
                    i += 2
                    continue
                buf.append(ch)
                i += 1
                continue
            if nxt == "\n":
                newlines += 1
            buf.append(nxt)
            i += 2
            continue
        if ch == quote:
            if i + 1 < n and text[i + 1] == quote:
                buf.append(quote)
                i += 2
                continue
            return "".join(buf), i + 1, newlines
        if ch == "\n":
            newlines += 1
        buf.append(ch)
        i += 1
    return "".join(buf), n, newlines


def match_dollar_quote_delim(text: str, idx: int) -> str | None:
    """Return PostgreSQL ``$tag$`` opening delimiter at ``idx``, or ``None`` if not a dollar-quote."""
    n = len(text)
    j = idx + 1
    if j >= n:
        return None
    ch = text[j]
    if ch == "$":
        return "$$"
    if ch not in _ASCII_IDENT_START and not ch.isalpha():
        return None
    j += 1
    while j < n and (text[j] in _ASCII_NUM_CONT or text[j].isalnum()):
        j += 1
    if j < n and text[j] == "$":
        return text[idx : j + 1]
    return None


def try_scan_bracket_ident(text: str, idx: int) -> tuple[str, int] | None:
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
        ch = text[j]
        if ch in ("\r", "\n", "["):
            return None
        if ch == "]":
            if j + 1 < n and text[j + 1] == "]":
                buf.append("]")
                j += 2
                continue
            ident = "".join(buf)
            return (ident, j + 1) if ident else None
        buf.append(ch)
        j += 1
    return None


def skip_block_comment(text: str, start: int, *, nested: bool = True) -> tuple[int, int]:
    """Skip a ``/* ... */`` block comment starting at ``start`` and return ``(next_idx, newline_count)``."""
    n = len(text)
    if not nested:
        close = text.find("*/", start + 2)
        if close == -1:
            return n, text.count("\n", start + 2)
        return close + 2, text.count("\n", start + 2, close)

    depth = 1
    i = start + 2
    newlines = 0
    while i < n and depth > 0:
        if text[i] == "/" and i + 1 < n and text[i + 1] == "*":
            depth += 1
            i += 2
        elif text[i] == "*" and i + 1 < n and text[i + 1] == "/":
            depth -= 1
            i += 2
        else:
            if text[i] == "\n":
                newlines += 1
            i += 1
    return i, newlines


def _try_scan_mysql_delimiter_directive(text: str, idx: int) -> tuple[str, int] | None:
    """Parse a standalone MySQL ``DELIMITER <symbol>`` directive line; return ``(new_delim, line_end)`` or ``None``."""
    n = len(text)
    if idx + 10 > n or text[idx : idx + 9].upper() != "DELIMITER" or text[idx + 9] not in (" ", "\t"):
        return None
    j = idx + 9
    while j < n and text[j] in (" ", "\t"):
        j += 1
    if j >= n or text[j] in ("\r", "\n"):
        return None
    val_start = j
    while j < n and text[j] not in _SQL_WHITESPACE:
        j += 1
    cand = text[val_start:j]
    if not cand or len(cand) > 16 or cand.startswith(("--", "/*", "#")):
        return None
    for ch in cand:
        if ch.isalnum() or ch in ("_", "'", '"', "`"):
            return None
    rest = j
    while rest < n and text[rest] in (" ", "\t"):
        rest += 1
    if rest < n and text[rest] not in ("\r", "\n") and not text.startswith("--", rest) and text[rest] != "#":
        return None
    nl = text.find("\n", rest)
    return cand, (n if nl == -1 else nl)


def _is_tsql_temp_ident(text: str, idx: int, tokens: list[SqlToken], line: int) -> bool:
    """Return True if ``#...`` / ``##...`` at ``idx`` is a T-SQL temp object identifier rather than a MySQL comment."""
    n = len(text)
    hash_end = idx + 2 if (idx + 1 < n and text[idx + 1] == "#") else idx + 1
    if hash_end >= n or not (text[hash_end] in _ASCII_IDENT_START or text[hash_end].isalpha()) or not tokens:
        return False
    prev = tokens[-1]
    if prev.kind == "ident" and prev.text.upper() in _TSQL_TEMP_IDENT_PREV_KEYWORDS:
        return True
    return prev.kind == "punct" and prev.text == "." and prev.line == line


def tokenize_sql(text: str) -> list[SqlToken]:
    """Tokenize SQL text in a single linear O(n) pass using explicit lexer states."""
    tokens: list[SqlToken] = []
    append = tokens.append
    tok_cls = SqlToken
    n = len(text)
    i = 0
    line = 1
    paren_depth = 0
    active_delimiter = ";"
    has_custom_delim = False
    delim_first = ";"
    next_close_bracket = 0  # Monotonic index of next `]` (`n` = none remaining)
    next_dollar = 0  # Monotonic index of next `$` (`n` = none remaining)

    while i < n:
        ch = text[i]
        if ch in _SQL_WHITESPACE:
            if ch == "\n":
                line += 1
            i += 1
            continue

        # Recognize standalone MySQL DELIMITER directives at top-level line start.
        if (ch == "D" or ch == "d") and paren_depth == 0 and (not tokens or tokens[-1].line != line):
            delim_directive = _try_scan_mysql_delimiter_directive(text, i)
            if delim_directive is not None:
                active_delimiter, i = delim_directive
                has_custom_delim = active_delimiter != ";"
                delim_first = active_delimiter[0]
                continue

        # Active custom MySQL delimiter (e.g. `//`, `$$`, `;;`), preserving `--` / `/*` comments.
        if (
            has_custom_delim
            and ch == delim_first
            and not (ch == "-" and i + 1 < n and text[i + 1] == "-")
            and not (ch == "/" and i + 1 < n and text[i + 1] == "*")
            and text.startswith(active_delimiter, i)
        ):
            end_i = i + len(active_delimiter)
            append(tok_cls("delimiter", active_delimiter, i, end_i, line))
            i = end_i
            continue

        # Explicit state transition from SqlLexerState.NORMAL.
        state = _SINGLE_CHAR_STATES.get(ch)
        if state is None:
            if ch in _ASCII_IDENT_START or ch.isalpha():
                state = (
                    SqlLexerState.PG_ESCAPE_STRING
                    if (ch in ("E", "e") and i + 1 < n and text[i + 1] == "'")
                    else SqlLexerState.IDENT
                )
            elif ch in _ASCII_DIGITS or ch.isdigit():
                state = SqlLexerState.NUMBER
            elif ch == "-" and i + 1 < n and text[i + 1] == "-":
                state = SqlLexerState.LINE_COMMENT
            elif ch == "/" and i + 1 < n and text[i + 1] == "*":
                state = SqlLexerState.BLOCK_COMMENT
            elif ch == "#":
                if _is_tsql_temp_ident(text, i, tokens, line):
                    state = SqlLexerState.IDENT
                elif tokens and tokens[-1].line == line and i + 1 < n and text[i + 1] in (">", "-"):
                    state = SqlLexerState.NORMAL
                else:
                    state = SqlLexerState.LINE_COMMENT
            else:
                state = SqlLexerState.NORMAL

        if state is SqlLexerState.IDENT:
            start_i = i
            if ch == "#":
                i += 2 if (i + 1 < n and text[i + 1] == "#") else 1
            i += 1
            while i < n:
                cur = text[i]
                if has_custom_delim and cur == delim_first and text.startswith(active_delimiter, i):
                    break
                if (
                    cur in _ASCII_IDENT_CONT
                    or (cur == "#" and i + 1 < n and (text[i + 1] in _ASCII_NUM_CONT or text[i + 1].isalnum()))
                    or (cur > "\x7f" and cur.isalnum())
                ):
                    i += 1
                else:
                    break
            append(tok_cls("ident", text[start_i:i], start_i, i, line))
        elif state is SqlLexerState.NORMAL:
            if ch == "(":
                paren_depth += 1
            elif ch == ")":
                paren_depth = max(0, paren_depth - 1)
            append(tok_cls("punct", ch, i, i + 1, line))
            i += 1
        elif state is SqlLexerState.BRACKET_IDENT:
            if i >= next_close_bracket:
                found_br = text.find("]", i + 1)
                next_close_bracket = n if found_br == -1 else found_br
            bracket_match = try_scan_bracket_ident(text, i) if next_close_bracket < n else None
            if bracket_match is not None:
                val, end_i = bracket_match
                append(tok_cls("quoted_ident", val, i, end_i, line))
                i = end_i
            else:
                append(tok_cls("punct", "[", i, i + 1, line))
                i += 1
        elif state is SqlLexerState.SINGLE_QUOTED_STRING:
            start_i, start_line = i, line
            val, i, nl_cnt = scan_doubled_quote(text, i + 1, "'", allow_backslash=True, smart_sql_backslash=True)
            line += nl_cnt
            append(tok_cls("string", val, start_i, i, start_line))
        elif state is SqlLexerState.DOLLAR_QUOTED_STRING:
            if i >= next_dollar:
                found_dl = text.find("$", i + 1)
                next_dollar = n if found_dl == -1 else found_dl
            delim = match_dollar_quote_delim(text, i) if next_dollar < n else None
            if delim is not None:
                start_i, start_line = i, line
                body_start = i + len(delim)
                close = text.find(delim, body_start)
                content, i = (text[body_start:], n) if close == -1 else (text[body_start:close], close + len(delim))
                line += content.count("\n")
                append(tok_cls("string", content, start_i, i, start_line))
            else:
                append(tok_cls("punct", "$", i, i + 1, line))
                i += 1
        elif state is SqlLexerState.NUMBER:
            start_i = i
            i += 1
            while i < n and (text[i] in _ASCII_NUM_CONT or text[i].isalnum()):
                i += 1
            append(tok_cls("number", text[start_i:i], start_i, i, line))
        elif state is SqlLexerState.LINE_COMMENT:
            nl = text.find("\n", i + 1)
            i = n if nl == -1 else nl
        elif state is SqlLexerState.BLOCK_COMMENT:
            i, nl_cnt = skip_block_comment(text, i, nested=True)
            line += nl_cnt
        elif state is SqlLexerState.DOUBLE_QUOTED_IDENT:
            start_i, start_line = i, line
            val, i, nl_cnt = scan_doubled_quote(text, i + 1, '"')
            line += nl_cnt
            append(tok_cls("quoted_ident", val, start_i, i, start_line))
        elif state is SqlLexerState.PG_ESCAPE_STRING:
            start_i, start_line = i, line
            val, i, nl_cnt = scan_doubled_quote(text, i + 2, "'", allow_backslash=True)
            line += nl_cnt
            append(tok_cls("string", val, start_i, i, start_line))
        else:  # SqlLexerState.BACKTICK_IDENT
            start_i, start_line = i, line
            val, i, nl_cnt = scan_doubled_quote(text, i + 1, "`")
            line += nl_cnt
            append(tok_cls("quoted_ident", val, start_i, i, start_line))

    return tokens


def _is_punct(tok: SqlToken, ch: str) -> bool:
    return tok.kind == "punct" and tok.text == ch


def _is_kw(tokens: Sequence[SqlToken], idx: int, *names: str) -> bool:
    return idx < len(tokens) and tokens[idx].kind == "ident" and tokens[idx].text.upper() in names


def _is_ident_usage_prev(
    tokens: Sequence[SqlToken], idx: int, prev_keywords: frozenset[str] = _NON_BLOCK_PREV_KEYWORDS
) -> bool:
    """Return True when ``tokens[idx - 1]`` forces ``tokens[idx]`` to be a column/table identifier, not a block keyword."""
    if idx == 0:
        return False
    prev = tokens[idx - 1]
    return (prev.kind == "punct" and prev.text in _NON_BLOCK_PREV_PUNCT) or (
        prev.kind == "ident" and prev.text.upper() in prev_keywords
    )


def _is_case_ident_usage(tokens: Sequence[SqlToken], idx: int) -> bool:
    """Return True when ``CASE`` at ``idx`` is a column/table identifier rather than a ``CASE ... END`` expression."""
    if idx > 0:
        prev = tokens[idx - 1]
        if (prev.kind == "punct" and prev.text == ".") or (
            prev.kind == "ident" and prev.text.upper() in _DDL_IDENT_PREV_KEYWORDS
        ):
            return True
    if idx + 1 < len(tokens):
        nxt = tokens[idx + 1]
        if (nxt.kind == "punct" and nxt.text in _CASE_IDENT_NEXT_PUNCT) or (
            nxt.kind == "ident" and nxt.text.upper() in _CASE_IDENT_NEXT_KEYWORDS
        ):
            return True
    return False


def skip_sql_create_modifiers(tokens: Sequence[SqlToken], start: int) -> int:
    """Advance from ``CREATE`` at ``start`` past ``OR REPLACE|ALTER`` and dialect modifiers to the object-kind token."""
    n = len(tokens)
    j = start + 1
    if _is_kw(tokens, j, "OR") and _is_kw(tokens, j + 1, "REPLACE", "ALTER"):
        j += 2
    while j < n and tokens[j].kind == "ident":
        mj = tokens[j].text.upper()
        if (
            mj in SQL_CREATE_MODIFIERS
            or (mj in ("CONSTRAINT", "EVENT") and _is_kw(tokens, j + 1, "TRIGGER"))
            or (mj == "AGGREGATE" and _is_kw(tokens, j + 1, "FUNCTION"))
        ):
            j += 1
        elif (mj == "ALGORITHM" and j + 2 < n and _is_punct(tokens[j + 1], "=")) or (
            mj == "SQL" and j + 2 < n and _is_kw(tokens, j + 1, "SECURITY")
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
    return j


def _should_split_semicolonless_statement(
    current: list[SqlToken],
    up: str,
    *,
    in_privilege_stmt: bool,
    priv_saw_clause: bool,
    in_routine_stmt: bool,
) -> bool:
    """Return True when a line-start DDL/privilege keyword begins a new semicolon-less top-level statement."""
    if not current:
        return False
    if in_privilege_stmt:
        return priv_saw_clause and up in ("CREATE", "ALTER", "DROP", "GRANT", "REVOKE", "DENY")
    if in_routine_stmt:
        return False
    prev = current[-1]
    if (prev.kind == "punct" and prev.text in _SEMICOLONLESS_CONT_PUNCT) or (
        prev.kind == "ident" and prev.text.upper() in _SEMICOLONLESS_CONT_KEYWORDS
    ):
        return False
    if up in ("CREATE", "GRANT", "REVOKE", "DENY"):
        return True
    if up in ("ALTER", "DROP"):
        return not (current[0].kind == "ident" and current[0].text.upper() == "ALTER")
    return False


def split_sql_tokens_into_statements(tokens: Sequence[SqlToken]) -> list[list[SqlToken]]:
    """Segment a SQL token stream into top-level statements with explicit routine/transaction/batch tracking."""
    statements: list[list[SqlToken]] = []
    current: list[SqlToken] = []
    paren_depth = begin_depth = case_depth = 0
    in_privilege_stmt = priv_saw_clause = in_routine_stmt = False

    def _flush(*, reset_blocks: bool) -> None:
        nonlocal current, begin_depth, case_depth, in_privilege_stmt, priv_saw_clause, in_routine_stmt
        if current:
            statements.append(current)
            current = []
        in_privilege_stmt = priv_saw_clause = in_routine_stmt = False
        if reset_blocks:
            begin_depth = case_depth = 0

    n = len(tokens)
    i = 0
    while i < n:
        tok = tokens[i]
        kind = tok.kind
        if kind == "punct":
            pt = tok.text
            if pt not in ("(", ")", ";"):
                current.append(tok)
            elif pt == "(":
                paren_depth += 1
                current.append(tok)
            elif pt == ")":
                paren_depth = max(0, paren_depth - 1)
                current.append(tok)
            elif paren_depth > 0 or begin_depth > 0:
                current.append(tok)
            else:
                case_depth = 0
                _flush(reset_blocks=False)
            i += 1
            continue

        if paren_depth > 0 or (kind != "ident" and kind != "delimiter"):
            current.append(tok)
            i += 1
            continue

        if kind == "delimiter":
            _flush(reset_blocks=True)
            i += 1
            continue

        at_line_start = i == 0 or tokens[i - 1].line != tok.line
        up = tok.text.upper()

        # Standalone T-SQL batch separator: `GO` or `GO <count>` on its own line.
        if up == "GO" and at_line_start:
            if i + 1 == n or tokens[i + 1].line != tok.line:
                _flush(reset_blocks=True)
                i += 1
                continue
            if (
                tokens[i + 1].kind == "number"
                and tokens[i + 1].text.isdigit()
                and tokens[i + 1].line == tok.line
                and (i + 2 == n or tokens[i + 2].line != tok.line)
            ):
                _flush(reset_blocks=True)
                i += 2
                continue

        if (
            begin_depth == 0
            and case_depth == 0
            and at_line_start
            and _should_split_semicolonless_statement(
                current,
                up,
                in_privilege_stmt=in_privilege_stmt,
                priv_saw_clause=priv_saw_clause,
                in_routine_stmt=in_routine_stmt,
            )
        ):
            _flush(reset_blocks=False)

        stmt_start = not current

        if up == "CASE" and not _is_case_ident_usage(tokens, i):
            case_depth += 1
            current.append(tok)
            i += 1
            continue

        if up == "BEGIN":
            prev_is_label = i > 0 and _is_punct(tokens[i - 1], ":") and not (i > 1 and _is_punct(tokens[i - 2], ":"))
            next_is_tx = i + 1 < n and tokens[i + 1].kind == "ident" and tokens[i + 1].text.upper() in _TX_NEXT_KEYWORDS
            next_is_catch = i + 1 < n and tokens[i + 1].kind == "ident" and tokens[i + 1].text.upper() == "CATCH"
            next_is_stop = (
                i + 1 >= n
                or tokens[i + 1].kind == "delimiter"
                or (tokens[i + 1].kind == "punct" and tokens[i + 1].text in _BEGIN_STOP_PUNCT)
            )
            if (
                (stmt_start or begin_depth > 0 or in_routine_stmt or prev_is_label or next_is_catch)
                and not _is_ident_usage_prev(tokens, i)
                and not next_is_tx
                and not next_is_stop
                and not (case_depth > 0 and begin_depth == 0 and not in_routine_stmt)
            ):
                begin_depth += 1
            current.append(tok)
            i += 1
            continue

        if up == "END" and not _is_ident_usage_prev(tokens, i, _END_IDENT_PREV_KEYWORDS):
            nxt_up = tokens[i + 1].text.upper() if i + 1 < n and tokens[i + 1].kind == "ident" else ""
            if nxt_up == "CASE":
                case_depth = max(0, case_depth - 1)
                current.extend((tok, tokens[i + 1]))
                i += 2
                continue
            if nxt_up in _END_NON_BLOCK_FOLLOW:
                current.extend((tok, tokens[i + 1]))
                i += 2
                continue
            if nxt_up in _END_TRY_CATCH_FOLLOW:
                next_idx = i + 2
                has_semi = nxt_up == "TRY" and next_idx < n and _is_punct(tokens[next_idx], ";")
                catch_idx = next_idx + 1 if has_semi else next_idx
                followed_by_catch = (
                    nxt_up == "TRY" and _is_kw(tokens, catch_idx, "BEGIN") and _is_kw(tokens, catch_idx + 1, "CATCH")
                )
                if begin_depth > 0:
                    begin_depth -= 1
                    if not followed_by_catch:
                        in_routine_stmt = in_routine_stmt and begin_depth > 0
                current.extend((tok, tokens[i + 1]))
                if followed_by_catch and has_semi:
                    current.append(tokens[next_idx])
                    i = catch_idx
                else:
                    i += 2
                continue
            if case_depth > 0:
                case_depth -= 1
            elif begin_depth > 0:
                begin_depth -= 1
                in_routine_stmt = in_routine_stmt and begin_depth > 0
            current.append(tok)
            i += 1
            continue

        if begin_depth == 0 and stmt_start and up in _PRIVILEGE_START_KEYWORDS:
            in_privilege_stmt, priv_saw_clause = True, False
        elif in_privilege_stmt and up in _PRIVILEGE_CLAUSE_KEYWORDS:
            priv_saw_clause = True
        elif begin_depth == 0 and stmt_start and up == "CREATE":
            kind_idx = skip_sql_create_modifiers(tokens, i)
            if kind_idx < n and tokens[kind_idx].kind == "ident" and tokens[kind_idx].text.upper() in SQL_ROUTINE_KINDS:
                in_routine_stmt = True
        elif (
            begin_depth == 0
            and stmt_start
            and up == "ALTER"
            and i + 1 < n
            and tokens[i + 1].kind == "ident"
            and tokens[i + 1].text.upper() in SQL_ROUTINE_KINDS
        ):
            in_routine_stmt = True

        current.append(tok)
        i += 1

    if current:
        statements.append(current)
    return statements


def split_sql_top_level_statements(text: str) -> list[list[SqlToken]]:
    """Tokenize ``text`` and split it into top-level SQL statements."""
    return split_sql_tokens_into_statements(tokenize_sql(text))


def parse_sql_create_declaration(stmt: Sequence[SqlToken]) -> tuple[str, list[str]] | None:
    """Extract ``(qualified_name, parts)`` from a top-level ``CREATE (TABLE|VIEW|FUNCTION|PROCEDURE|PROC)`` statement."""
    n = len(stmt)
    if n < 3 or stmt[0].kind != "ident" or stmt[0].text.upper() != "CREATE":
        return None
    j = skip_sql_create_modifiers(stmt, 0)
    if j >= n or stmt[j].kind != "ident" or stmt[j].text.upper() not in SQL_TARGET_KINDS:
        return None
    j += 1
    if _is_kw(stmt, j, "IF") and _is_kw(stmt, j + 1, "NOT") and _is_kw(stmt, j + 2, "EXISTS"):
        j += 3
    if j >= n or stmt[j].kind not in ("ident", "quoted_ident"):
        return None
    first_part = stmt[j].text.strip()
    if not first_part:
        return None
    parts = [first_part]
    j += 1
    while j + 1 < n and _is_punct(stmt[j], ".") and stmt[j + 1].kind in ("ident", "quoted_ident"):
        seg = stmt[j + 1].text.strip()
        if seg:
            parts.append(seg)
        j += 2
    return (".".join(parts), parts)
