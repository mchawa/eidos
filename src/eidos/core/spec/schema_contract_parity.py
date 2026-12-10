"""Schema & IDL contract parity verifiers (wsdl, avro, sql_ddl) plus shared parity utilities (CMP-CONTRACT-PARITY-VALIDATOR)."""

from __future__ import annotations

import json
import os
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any

from eidos.core.spec.models import SpecDocument, ValidationReport
from eidos.core.spec.parser import (
    YamlError,
    safe_load_yaml,
    scan_asciidoc_h2_sections,
)
from eidos.core.spec.parser import (
    strip_asciidoc_comments as strip_asciidoc_comments,
)
from eidos.core.workspace.project import (
    STANDARD_EXCLUDED_DIRS,
    _is_test_dir_segment,
    is_dotnet_bin_dir,
    is_polyglot_test_file,
    resolve_spec_and_repo_roots,
)

PROTOCOL_SKIP_DIRS: frozenset[str] = frozenset(STANDARD_EXCLUDED_DIRS | {"bin", "obj"})
AUTH_HEADER_RE = re.compile(r"\b(?:auth|authorization|security|access)\b", re.IGNORECASE)

NON_IFACE_HEADING_RE = re.compile(
    r"\b(?:architectural\s+boundary|boundary|context|background|non[- ]goals?|out[- ]of[- ]scope|exclusions?|excluded|notes?|operational\s+notes|design\s+constraints|quality\s+attributes|migration|deprecated|history|change[- ]?log|rationale|alternatives?)\b",
    re.IGNORECASE,
)
CONTRAST_CUE_RE = re.compile(
    r"\b(?:unlike|out[- ]of[- ]scope|exclud(?:ed|es|ing)|instead\s+of|rather\s+than|does\s+not\s+expose|not\s+exposed|do\s+not\s+(?:call|expose|use)|not\s+part\s+of|handled\s+by|owned\s+by|belongs?\s+to|delegated\s+to|legacy|deprecated)\b",
    re.IGNORECASE,
)

_MAX_WSDL_BYTES = 5 * 1024 * 1024
_XML_UNSAFE_DTD_RE = re.compile(r"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_SQL_DDL_RE = re.compile(
    r"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:TEMP|TEMPORARY|MATERIALIZED)\s+)?(TABLE|VIEW|FUNCTION|PROCEDURE)\s+(?:IF\s+NOT\s+EXISTS\s+)?([`\"\[\]A-Za-z0-9_.-]+)",
    re.IGNORECASE,
)
_PRISMA_DECL_RE = re.compile(r"^\s*(model|enum|view)\s+([A-Za-z_][A-Za-z0-9_]*)\s*\{", re.MULTILINE)
_AVDL_TYPE_RE = re.compile(r"\b(protocol|record|enum|fixed|error)\s+([A-Za-z_][A-Za-z0-9_]*)\b")
_AVDL_NON_MESSAGE_HEAD_RE = re.compile(r"^(?:fixed|import|schema|namespace|protocol|record|enum|error)\b")
_AVDL_THROWS_TAIL_RE = re.compile(r"^throws\s+`?[A-Za-z_][A-Za-z0-9_.]*`?(?:\s*,\s*`?[A-Za-z_][A-Za-z0-9_.]*`?)*$")
_AVDL_MSG_SKIP_NAMES: frozenset[str] = frozenset(
    {"import", "schema", "protocol", "record", "enum", "fixed", "error", "namespace", "throws", "oneway"}
)


_DASH_FENCE_RE = re.compile(r"^[ \t]*(-{4,})[ \t]*$")
_TICK_FENCE_RE = re.compile(r"^[ \t]*(`{3,})[^`\r\n]*$")
_AVRO_BUILTIN_KEYWORDS: frozenset[str] = frozenset(
    {
        "null",
        "boolean",
        "int",
        "long",
        "float",
        "double",
        "bytes",
        "string",
        "record",
        "enum",
        "array",
        "map",
        "fixed",
        "union",
        "error",
        "protocol",
    }
)


def strip_fenced_code_blocks(text: str) -> str:
    """Strip fenced code blocks matching exact opening delimiter length (``-{4,}`` or `` `{3,} ``)."""
    if not text or ("----" not in text and "```" not in text):
        return text
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    idx = 0
    total = len(lines)
    while idx < total:
        raw_line = lines[idx]
        line_no_nl = raw_line.rstrip("\r\n")
        m_fence = _DASH_FENCE_RE.match(line_no_nl) or _TICK_FENCE_RE.match(line_no_nl)
        if m_fence:
            fence = m_fence.group(1)
            close_idx = idx + 1
            while close_idx < total and lines[close_idx].strip() != fence:
                close_idx += 1
            if close_idx < total:
                idx = close_idx + 1
                continue
        out.append(raw_line)
        idx += 1
    return "".join(out)


def _match_rust_raw_string_end(text: str, idx: int) -> int:
    """If ``text[idx:]`` starts a Rust raw string (``r``, ``br``, or ``cr`` + ``#*"..."#*``), return end index; else -1."""
    n = len(text)
    if idx < 0 or idx >= n:
        return -1
    if idx > 0 and (text[idx - 1].isalnum() or text[idx - 1] == "_"):
        return -1
    r_pos = idx
    if text[idx] in ("b", "c"):
        if idx + 1 >= n or text[idx + 1] != "r":
            return -1
        r_pos = idx + 1
    elif text[idx] != "r":
        return -1
    j = r_pos + 1
    while j < n and text[j] == "#":
        j += 1
    if j >= n or text[j] != '"':
        return -1
    closing = '"' + ("#" * (j - r_pos - 1))
    end_r = text.find(closing, j + 1)
    return (end_r + len(closing)) if end_r != -1 else n


def _count_unescaped_triple_quotes(segment: str) -> int:
    """Count unescaped ``\"\"\"`` delimiter runs in ``segment`` (counting empty ``\"\"\"\"\"\"`` as two)."""
    count = 0
    pos = 0
    seg_len = len(segment)
    while pos < seg_len:
        found = segment.find('"""', pos)
        if found == -1:
            break
        bs = 0
        k = found - 1
        while k >= 0 and segment[k] == "\\":
            bs += 1
            k -= 1
        run_end = found + 3
        while run_end < seg_len and segment[run_end] == '"':
            run_end += 1
        if bs % 2 == 0:
            count += 2 if (run_end - found) == 6 else 1
        pos = run_end
    return count


def _match_triple_or_raw_quote_end(
    text: str,
    idx: int,
    *,
    is_raw_triple: bool = False,
    allow_multi_quote_raw: bool = True,
) -> int:
    """If ``text[idx:]`` starts a triple-quoted or C# multi-quote raw string, return end index; else -1."""
    n = len(text)
    if idx < 0 or idx >= n or not text.startswith('"""', idx):
        return -1
    q_end = idx
    while q_end < n and text[q_end] == '"':
        q_end += 1
    q_len = q_end - idx
    ws_end = q_end
    while ws_end < n and text[ws_end] in (" ", "\t"):
        ws_end += 1
    starts_multiline = ws_end < n and text[ws_end] in ("\r", "\n")

    if allow_multi_quote_raw and q_len >= 4:
        closing_raw = '"' * q_len
        if starts_multiline:
            end_raw = text.find(closing_raw, q_end)
            return (end_raw + q_len) if end_raw != -1 else n
        nl_pos = text.find("\n", q_end)
        cr_pos = text.find("\r", q_end)
        line_end = n
        if nl_pos != -1:
            line_end = min(line_end, nl_pos)
        if cr_pos != -1:
            line_end = min(line_end, cr_pos)
        same_line_end = text.find(closing_raw, q_end, line_end)
        if same_line_end != -1 and not (
            q_len == 6 and (text[q_end] in ";,)]}" or text[q_end:line_end].count(closing_raw) % 2 == 0)
        ):
            return same_line_end + q_len

    # Empty triple-quoted literal `""""""` (not followed by newline or a matching 6-quote closer on the same line)
    if q_len == 6 and not starts_multiline:
        return idx + 6

    i = idx + 3
    ws3_end = i
    while ws3_end < n and text[ws3_end] in (" ", "\t"):
        ws3_end += 1
    triple_multiline = ws3_end < n and text[ws3_end] in ("\r", "\n")
    while i < n:
        if not is_raw_triple and text[i] == "\\" and i + 1 < n and text[i + 1] in ('"', "\\"):
            if text[i + 1] == "\\":
                i += 2
                continue
            if text.startswith('"""', i + 1):
                after_q = i + 4
                while after_q < n and text[after_q] == '"':
                    after_q += 1
                if triple_multiline:
                    rem_count = _count_unescaped_triple_quotes(text[after_q:])
                else:
                    nl_p = text.find("\n", after_q)
                    cr_p = text.find("\r", after_q)
                    le = n
                    if nl_p != -1:
                        le = min(le, nl_p)
                    if cr_p != -1:
                        le = min(le, cr_p)
                    rem_count = _count_unescaped_triple_quotes(text[after_q:le])
                if rem_count % 2 == 1:
                    i += 2
                    continue
                i += 1
                continue
            i += 2
        elif text.startswith('"""', i):
            while i + 3 < n and text[i + 3] == '"':
                i += 1
            return i + 3
        else:
            i += 1
    return n


def strip_c_comments(
    text: str,
    *,
    is_rust: bool = False,
    is_go: bool = False,
    is_raw_triple: bool = False,
    allow_multi_quote_raw: bool = True,
) -> str:
    """Single-pass comment stripper preserving string literals (``"..."``, triple-quoted text blocks, ``'...'``, C# ``@"..."`` / raw strings, `` `...` ``, Rust raw strings)."""
    if not text or ("//" not in text and "/*" not in text):
        return text
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "/" and i + 1 < n:
            nxt = text[i + 1]
            if nxt == "/":
                i += 2
                while i < n and text[i] not in "\r\n":
                    i += 1
                continue
            if nxt == "*":
                end_c = text.find("*/", i + 2)
                if end_c == -1:
                    nl_cnt = text[i + 2 :].count("\n")
                    if nl_cnt:
                        out.append("\n" * nl_cnt)
                    break
                nl_cnt = text[i + 2 : end_c].count("\n")
                if nl_cnt:
                    out.append("\n" * nl_cnt)
                else:
                    out.append(" ")
                i = end_c + 2
                continue
        # C# verbatim / verbatim-interpolated string (@"...", $@"...", @$"...")
        if ch in ("@", "$"):
            j = i
            saw_at = False
            while j < n and text[j] in ("@", "$"):
                if text[j] == "@":
                    saw_at = True
                j += 1
            if saw_at and j < n and text[j] == '"':
                out.append(text[i : j + 1])
                i = j + 1
                while i < n:
                    if text[i] == '"':
                        if i + 1 < n and text[i + 1] == '"':
                            out.append('""')
                            i += 2
                        else:
                            out.append('"')
                            i += 1
                            break
                    else:
                        out.append(text[i])
                        i += 1
                continue
        # Rust raw strings: r"..." / r#"..."# / br#"..."# / cr#"..."#
        if ch in ("r", "b", "c"):
            end_r = _match_rust_raw_string_end(text, i)
            if end_r != -1:
                out.append(text[i:end_r])
                i = end_r
                continue
        # Triple-quoted text blocks (Java/Kotlin `"""..."""` and C# raw strings `"""..."""` / `""""...""""`)
        if ch == '"' and not is_rust and not is_go:
            end_tq = _match_triple_or_raw_quote_end(
                text,
                i,
                is_raw_triple=is_raw_triple,
                allow_multi_quote_raw=allow_multi_quote_raw,
            )
            if end_tq != -1:
                out.append(text[i:end_tq])
                i = end_tq
                continue
        if ch == '"':
            out.append('"')
            i += 1
            while i < n:
                c = text[i]
                if c == "\\" and i + 1 < n:
                    out.append(text[i : i + 2])
                    i += 2
                elif c == '"':
                    out.append('"')
                    i += 1
                    break
                else:
                    out.append(c)
                    i += 1
            continue
        if ch == "`":
            out.append("`")
            i += 1
            while i < n:
                c = text[i]
                if c == "\\" and not is_go and i + 1 < n:
                    out.append(text[i : i + 2])
                    i += 2
                elif c == "`":
                    out.append("`")
                    i += 1
                    break
                else:
                    out.append(c)
                    i += 1
            continue
        if ch == "'":
            if is_rust:
                m_char = re.match(r"^'(?:\\(?:'|[^'\r\n]+)|[^'\\\r\n])'", text[i:])
                if m_char:
                    out.append(m_char.group(0))
                    i += m_char.end()
                    continue
            else:
                j = i + 1
                closed_sq = -1
                while j < n and text[j] not in "\r\n":
                    if text[j] == "\\" and j + 1 < n and text[j + 1] not in "\r\n":
                        j += 2
                    elif text[j] == "'":
                        closed_sq = j
                        break
                    else:
                        j += 1
                if closed_sq != -1:
                    out.append(text[i : closed_sq + 1])
                    i = closed_sq + 1
                    continue
        out.append(ch)
        i += 1
    return "".join(out)


def load_contract_mapping_file(
    doc: SpecDocument,
    spec_file: Path,
    protocol_label: str,
    report: ValidationReport,
) -> dict[str, Any] | None:
    """Load a YAML/JSON contract ``specification_file`` and verify that its root value is a mapping."""
    try:
        data = safe_load_yaml(spec_file.read_text(encoding="utf-8"))
    except (OSError, YamlError) as exc:
        report.broken_references.append(
            f"Invalid {protocol_label} specification_file in {doc.file_path.name}: '{spec_file.name}' failed to parse ({exc})"
        )
        return None
    if not isinstance(data, dict):
        report.broken_references.append(
            f"Invalid {protocol_label} specification_file in {doc.file_path.name}: '{spec_file.name}' root must be a mapping"
        )
        return None
    return data


def _is_auth_header_cell(cell: str) -> bool:
    """Return True when ``cell`` is a table header label for an authorization column (never a route path or call)."""
    if not cell or cell.startswith(("/", "[", "@")):
        return False
    if re.match(r"^(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+/", cell):
        return False
    if re.search(r"\b(?:security|depends|authorize|requireauthorization)\s*\(", cell, re.IGNORECASE):
        return False
    return bool(AUTH_HEADER_RE.search(cell))


_ADOC_COLS_ATTR_RE = re.compile(r'\bcols\s*=\s*(?:"([^"]+)"|\'([^\']+)\'|([^\],\s]+))', re.IGNORECASE)
_ADOC_CELL_SPEC_RE_PART = r"(?:\d+\*)?(?:(?:\d+(?:\.\d+)?|\.\d+)\+)?(?:[<^>])?(?:\.[<^>])?[adehlms]?"
_ADOC_CELL_PREFIX_RE = re.compile(rf"^{_ADOC_CELL_SPEC_RE_PART}\|")
_ADOC_INLINE_CELL_SPEC_SUFFIX_RE = re.compile(rf"[ \t]+(?=\S){_ADOC_CELL_SPEC_RE_PART}$")
_ADOC_BLOCK_META_RE = re.compile(r"^(?:\.[^.\s].*|\[[^\]]+\]|//.*)$")
_ADOC_CELL_DIRECTIVE_RE = re.compile(
    r"^\[(?:"
    r"(?:source|listing|literal|verse|quote|pass|stem|latexmath|asciimath|mermaid|plantuml"
    r"|autowidth|header|footer|unbreakable|discrete"
    r"|NOTE|TIP|IMPORTANT|WARNING|CAUTION)(?=[\],.#%\s])"
    r"|(?:cols|options|opts|role|id|title|caption|width|frame|grid|stripes|subs)\s*="
    r"|[%][A-Za-z_-]"
    r"|[#][A-Za-z0-9_-]"
    r"|\.[A-Za-z_-]"
    r"|,\s*[A-Za-z_]"
    r")[^\]]*\]$"
)


def _parse_asciidoc_cols_count(attr_line: str) -> int | None:
    """Parse the column count from an AsciiDoc table ``[cols="..."]`` attribute line."""
    m = _ADOC_COLS_ATTR_RE.search(attr_line)
    if not m:
        return None
    spec = (m.group(1) or m.group(2) or m.group(3) or "").strip()
    if not spec:
        return None
    if spec.isdigit():
        val = int(spec)
        return val if val >= 1 else None
    total = 0
    for part in re.split(r"[,;]", spec):
        tok = part.strip()
        if not tok:
            continue
        m_mul = re.match(r"^(\d+)\*", tok)
        total += int(m_mul.group(1)) if m_mul else 1
    return total if total >= 1 else None


def _has_unescaped_trailing_pipe(stripped_line: str) -> bool:
    """Return True if ``stripped_line`` ends with an unescaped ``|`` delimiter."""
    r_trimmed = stripped_line.rstrip()
    if not r_trimmed.endswith("|"):
        return False
    bs_end = 0
    k = len(r_trimmed) - 2
    while k >= 0 and r_trimmed[k] == "\\":
        bs_end += 1
        k -= 1
    return bs_end % 2 == 0


def _split_asciidoc_table_cells(stripped_line: str, *, strip_trailing_empty: bool = False) -> list[str]:
    """Split an AsciiDoc table cell line on unescaped ``|`` delimiters, unescaping ``\\|`` to ``|``."""
    m_pfx = _ADOC_CELL_PREFIX_RE.match(stripped_line)
    if not m_pfx:
        return []
    rest = stripped_line[m_pfx.end() :]
    cells: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(rest)
    while i < n:
        ch = rest[i]
        if ch == "|":
            bs_count = 0
            k = i - 1
            while k >= 0 and rest[k] == "\\":
                bs_count += 1
                k -= 1
            if bs_count % 2 == 1:
                # Remove the single backslash escaping `|`
                if buf and buf[-1] == "\\":
                    buf.pop()
                buf.append("|")
            else:
                cells.append(_ADOC_INLINE_CELL_SPEC_SUFFIX_RE.sub("", "".join(buf)))
                buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    cells.append("".join(buf))
    if (
        strip_trailing_empty
        and len(cells) > 1
        and not cells[-1].strip()
        and _has_unescaped_trailing_pipe(stripped_line)
    ):
        cells.pop()
    return cells


def _parse_asciidoc_table_block(
    table_lines: list[str],
    explicit_cols: int | None,
) -> list[tuple[str, list[str]]]:
    """Parse lines inside ``|=== ... |===`` into logical ``(raw_row_text, clean_cells)`` rows."""
    entries: list[tuple[str, list[str], bool, int]] = []
    para_idx = 0
    saw_entry_in_para = False
    active_fence: str | None = None
    in_comment_block = False

    for raw_line in table_lines:
        stripped = raw_line.strip()
        if active_fence is not None:
            if stripped == active_fence:
                active_fence = None
            continue
        if in_comment_block:
            if len(stripped) >= 4 and stripped == "/" * len(stripped):
                in_comment_block = False
            continue
        if len(stripped) >= 4 and stripped == "/" * len(stripped):
            in_comment_block = True
            continue
        if stripped.startswith("//"):
            continue
        m_fence = _DASH_FENCE_RE.match(raw_line) or _TICK_FENCE_RE.match(raw_line)
        if m_fence:
            active_fence = m_fence.group(1)
            continue
        if not stripped:
            if saw_entry_in_para:
                para_idx += 1
                saw_entry_in_para = False
            continue
        if _ADOC_CELL_PREFIX_RE.match(stripped) and not stripped.startswith("|==="):
            line_cells = _split_asciidoc_table_cells(stripped, strip_trailing_empty=False)
            r_trimmed = stripped.rstrip()
            has_closing_pipe = (
                len(line_cells) > 1
                and not line_cells[-1].strip()
                and _has_unescaped_trailing_pipe(r_trimmed)
                and not _ADOC_INLINE_CELL_SPEC_SUFFIX_RE.search(r_trimmed[:-1])
            )
            entries.append((raw_line, line_cells, has_closing_pipe, para_idx))
            saw_entry_in_para = True
        elif entries and not _ADOC_CELL_DIRECTIVE_RE.match(stripped):
            prev_raw, prev_cells, _prev_trailing, prev_para = entries[-1]
            if prev_cells:
                unescaped = stripped.replace(r"\|", "|")
                joined_cell = f"{prev_cells[-1].rstrip()} {unescaped}".strip() if prev_cells[-1].strip() else unescaped
                prev_cells[-1] = joined_cell
                entries[-1] = (f"{prev_raw} {stripped}", prev_cells, False, prev_para)

    if not entries:
        return []

    if explicit_cols is not None and explicit_cols >= 1:
        col_count = explicit_cols
    else:
        para_groups: list[list[tuple[str, list[str], bool]]] = []
        last_p: int | None = None
        for raw_l, cells_l, trailing_l, p_idx in entries:
            if p_idx != last_p:
                para_groups.append([])
                last_p = p_idx
            para_groups[-1].append((raw_l, cells_l, trailing_l))
        first_para = para_groups[0]
        if len(para_groups) > 1 and len(first_para) > 1 and all(len(entry[1]) == 1 for entry in first_para):
            p0_cells = len(first_para)
            p1_cells = sum(len(entry[1]) for entry in para_groups[1])
            col_count = p0_cells if p1_cells >= p0_cells else 1
        else:
            _first_raw, first_cells, first_trailing = first_para[0]
            if first_trailing and len(first_cells) >= 3:
                has_unclosed_full_row = any(
                    not trailing and len(cells) >= len(first_cells) for _r, cells, trailing, _p in entries
                )
                col_count = len(first_cells) if has_unclosed_full_row else (len(first_cells) - 1)
            else:
                col_count = max(1, len(first_cells))

    rows: list[tuple[str, list[str]]] = []

    def _emit_row(row_lines: list[str], raw_cells: list[str]) -> None:
        if not raw_cells:
            return
        raw_row = (
            row_lines[0] if len(row_lines) == 1 else "| " + " | ".join(c.strip().replace("|", r"\|") for c in raw_cells)
        )
        clean_cells = [c.strip().strip("`*") for c in raw_cells]
        rows.append((raw_row, clean_cells))

    cur_lines: list[str] = []
    cur_cells: list[str] = []
    for raw_line, line_cells, has_closing_pipe, _p_idx in entries:
        effective_cells = line_cells[:-1] if (has_closing_pipe and len(line_cells) == col_count + 1) else line_cells
        if cur_cells and (len(cur_cells) >= col_count or len(cur_cells) + len(effective_cells) > col_count):
            _emit_row(cur_lines, cur_cells)
            cur_lines = []
            cur_cells = []
        cur_lines.append(raw_line)
        cur_cells.extend(effective_cells)
        if len(cur_cells) >= col_count:
            _emit_row(cur_lines, cur_cells)
            cur_lines = []
            cur_cells = []
    if cur_cells:
        _emit_row(cur_lines, cur_cells)

    return rows


def iter_asciidoc_section_rows(
    sec_chunk: str,
) -> Iterator[tuple[str, list[str] | None, bool, bool]]:
    """Yield ``(raw_text, clean_cells_or_None, in_delimited_table, is_first_row_of_table)`` across single- and multi-line tables."""
    lines = sec_chunk.splitlines()
    idx = 0
    total = len(lines)
    pending_cols: int | None = None

    while idx < total:
        raw_line = lines[idx]
        stripped = raw_line.strip()
        if stripped.startswith("|==="):
            table_lines: list[str] = []
            active_fence: str | None = None
            idx += 1
            while idx < total:
                t_raw = lines[idx]
                t_stripped = t_raw.strip()
                if active_fence is not None:
                    if t_stripped == active_fence:
                        active_fence = None
                    table_lines.append(t_raw)
                    idx += 1
                    continue
                m_f = _DASH_FENCE_RE.match(t_raw) or _TICK_FENCE_RE.match(t_raw)
                if m_f:
                    active_fence = m_f.group(1)
                    table_lines.append(t_raw)
                    idx += 1
                    continue
                if t_stripped.startswith("|==="):
                    idx += 1
                    break
                table_lines.append(t_raw)
                idx += 1
            parsed_rows = _parse_asciidoc_table_block(table_lines, pending_cols)
            pending_cols = None
            for row_idx, (raw_row, clean_cells) in enumerate(parsed_rows):
                yield raw_row, clean_cells, True, row_idx == 0
            continue

        if stripped.startswith("[") and stripped.endswith("]"):
            parsed_cols = _parse_asciidoc_cols_count(stripped)
            if parsed_cols is not None:
                pending_cols = parsed_cols
        elif stripped and not _ADOC_BLOCK_META_RE.match(stripped):
            pending_cols = None

        if stripped.startswith("|"):
            raw_cells = _split_asciidoc_table_cells(stripped, strip_trailing_empty=True)
            clean_cells = [c.strip().strip("`*") for c in raw_cells]
            yield raw_line, clean_cells, False, False
        else:
            yield raw_line, None, False, False
        idx += 1


def iter_section_lines_with_auth_column(
    sec_chunk: str,
    is_first_row_data_fn: Callable[[list[str], str], bool],
) -> Iterator[tuple[str, list[str] | None, str]]:
    """Yield ``(raw_line, clean_table_cells_or_None, auth_cell)`` for single-/multi-line tables while preserving headerless row 1."""
    auth_col_idx: int | None = None
    for raw_line, clean_cells, in_delimited, is_first_row in iter_asciidoc_section_rows(sec_chunk):
        if clean_cells is None:
            auth_col_idx = None
            if not raw_line.strip():
                continue
            yield raw_line, None, ""
            continue
        if in_delimited and is_first_row:
            auth_col_idx = None
            if not is_first_row_data_fn(clean_cells, raw_line.strip()):
                for idx, c in enumerate(clean_cells):
                    if _is_auth_header_cell(c):
                        auth_col_idx = idx
                        break
                continue
        elif not in_delimited:
            auth_col_idx = None
        auth_cell = clean_cells[auth_col_idx] if auth_col_idx is not None and auth_col_idx < len(clean_cells) else ""
        yield raw_line, clean_cells, auth_cell


def iter_contract_interface_sections(body: str) -> list[str]:
    """Return body sections eligible for reverse phantom-entry checks (preserving single-H2 contracts)."""
    stripped = strip_fenced_code_blocks(body)
    scanned, has_h2 = scan_asciidoc_h2_sections(stripped)
    if not has_h2:
        return [stripped]
    preamble_chunks = [content for heading, content in scanned if not heading and content]
    h2_items = [(heading, content) for heading, content in scanned if heading]
    sections: list[str] = list(preamble_chunks)
    for heading, content in h2_items:
        if (len(h2_items) > 1 or sections) and NON_IFACE_HEADING_RE.search(heading):
            continue
        sections.append(content)
    return sections


def collect_protocol_source_files(
    spec_file: Path | list[Path],
    allowed_exts: frozenset[str],
    *,
    skip_tests: bool = True,
) -> list[Path]:
    """Safely expand a file, directory, or list of Paths into concrete files matching ``allowed_exts``."""
    raw_targets = [spec_file] if isinstance(spec_file, Path) else list(spec_file)
    files: list[Path] = []
    seen: set[Path] = set()

    def _matches_ext(path: Path) -> bool:
        lower_name = path.name.lower()
        return any(lower_name.endswith(ext) for ext in allowed_exts)

    for target in raw_targets:
        if target.is_file():
            if _matches_ext(target) and target not in seen:
                seen.add(target)
                files.append(target)
        elif target.is_dir():
            _, target_repo_root = resolve_spec_and_repo_roots(None, target)
            resolved_repo = target_repo_root.resolve() if target_repo_root.exists() else None
            for root_s, dirnames, filenames in os.walk(target):
                cur_dir = Path(root_s)
                is_repo_top = resolved_repo is not None and cur_dir.resolve() == resolved_repo
                dirnames[:] = sorted(
                    d
                    for d in dirnames
                    if d not in PROTOCOL_SKIP_DIRS
                    and not d.startswith(".")
                    and not is_dotnet_bin_dir(cur_dir / d)
                    and (not skip_tests or not _is_test_dir_segment(d, allow_root_names=is_repo_top))
                )
                for fn in sorted(filenames):
                    cand = cur_dir / fn
                    if skip_tests and (
                        is_polyglot_test_file(cand, repo_root=resolved_repo)
                        or is_polyglot_test_file(cand.relative_to(target))
                    ):
                        continue
                    if _matches_ext(cand) and cand not in seen:
                        seen.add(cand)
                        files.append(cand)
    return files


def format_spec_target_label(spec_file: Path | list[Path]) -> str:
    """Return a concise human-readable label for a single or multi-file contract target."""
    if isinstance(spec_file, Path):
        return spec_file.name
    return spec_file[0].name if len(spec_file) == 1 else f"{len(spec_file)} files"


def check_forward_and_reverse_symbols(
    doc: SpecDocument,
    target_label: str,
    body: str,
    forward_symbols: list[str],
    *,
    allowed_symbols: set[str] | None = None,
    forward_aliases: Mapping[str, Iterable[str]] | None = None,
    entity_label: str,
    table_header_re: str,
    fallback_table_header_re: str | None = None,
    backtick_prefixes: tuple[str, ...],
    token_pattern: str = r"[A-Za-z_][A-Za-z0-9_.:/-]*",
    case_insensitive: bool = False,
    report: ValidationReport,
) -> None:
    """Verify forward presence of ``forward_symbols`` and reverse phantom drift across interface tables and backticked tokens."""
    search_flags = re.IGNORECASE if case_insensitive else 0
    for sym in forward_symbols:
        aliases = forward_aliases.get(sym, ()) if forward_aliases else ()
        candidates = (sym, *aliases)
        if not any(
            re.search(rf"(?<![A-Za-z0-9_./:-]){re.escape(cand)}(?![A-Za-z0-9_./:-])", body, flags=search_flags)
            for cand in candidates
        ):
            report.broken_references.append(
                f"Contract drift in {doc.file_path.name}: {entity_label} '{sym}' defined in '{target_label}' "
                f"is not documented in contract '{doc.doc_id}'"
            )

    valid_set = set(allowed_symbols if allowed_symbols is not None else forward_symbols)
    valid_lookup = {s.lower() for s in valid_set} if case_insensitive else valid_set

    prefix_alt = "|".join(re.escape(p) for p in backtick_prefixes)
    backtick_re = re.compile(rf"`\s*(?:{prefix_alt})\s+({token_pattern})(?:\s*\([^`]*\))?\s*`", re.IGNORECASE)
    cell_re = re.compile(rf"^{token_pattern}$")
    header_re = re.compile(table_header_re, re.IGNORECASE)
    fallback_header_re = re.compile(fallback_table_header_re, re.IGNORECASE) if fallback_table_header_re else None

    seen_phantom: set[str] = set()

    def _record_if_phantom(candidate: str) -> None:
        cand = candidate.strip()
        key = cand.lower() if case_insensitive else cand
        if not cand or key in valid_lookup or key in seen_phantom:
            return
        seen_phantom.add(key)
        report.broken_references.append(
            f"Contract drift in {doc.file_path.name}: documented {entity_label} '{cand}' in contract '{doc.doc_id}' "
            f"does not exist in '{target_label}'"
        )

    for sec_chunk in iter_contract_interface_sections(body):
        target_col_idx: int | None = None
        for raw_line, cells, in_delimited, is_first_row in iter_asciidoc_section_rows(sec_chunk):
            if cells is not None:
                if in_delimited and is_first_row:
                    target_col_idx = None
                    for idx, c in enumerate(cells):
                        if header_re.search(c):
                            target_col_idx = idx
                            break
                    if target_col_idx is None and fallback_header_re is not None:
                        for idx, c in enumerate(cells):
                            if fallback_header_re.search(c):
                                target_col_idx = idx
                                break
                    continue
                if not in_delimited:
                    target_col_idx = None
                if target_col_idx is not None and target_col_idx < len(cells):
                    raw_cell = cells[target_col_idx].strip()
                    cand = raw_cell.split("(", 1)[0].strip()
                    if cell_re.fullmatch(cand):
                        _record_if_phantom(cand)
                continue

            target_col_idx = None
            for m_doc in backtick_re.finditer(raw_line):
                clause_before = re.split(r"[.;!?]", raw_line[: m_doc.start()])[-1]
                if CONTRAST_CUE_RE.search(clause_before):
                    continue
                _record_if_phantom(m_doc.group(1))


def verify_wsdl_contract(doc: SpecDocument, spec_file: Path, report: ValidationReport) -> None:
    """Verify bidirectional parity between a WSDL 1.1/2.0 XML file and the contract."""
    try:
        if spec_file.stat().st_size > _MAX_WSDL_BYTES:
            report.broken_references.append(
                f"Invalid WSDL specification_file in {doc.file_path.name}: '{spec_file.name}' exceeds 5 MiB limit"
            )
            return
        raw_xml = spec_file.read_text(encoding="utf-8")
    except OSError:
        return

    if _XML_UNSAFE_DTD_RE.search(raw_xml):
        report.broken_references.append(
            f"Invalid WSDL specification_file in {doc.file_path.name}: '{spec_file.name}' contains disallowed XML DTD/ENTITY declaration"
        )
        return

    try:
        root = ET.fromstring(raw_xml)
    except ET.ParseError as exc:
        report.broken_references.append(
            f"Invalid WSDL specification_file in {doc.file_path.name}: '{spec_file.name}' failed to parse ({exc})"
        )
        return

    def _local(tag: str) -> str:
        return tag.rsplit("}", 1)[-1]

    services: list[str] = []
    operations: list[str] = []
    for elem in root.iter():
        lname = _local(elem.tag)
        if lname == "service":
            name = (elem.attrib.get("name") or "").strip()
            if name:
                services.append(name)
        elif lname in ("portType", "interface"):
            for child in elem:
                if _local(child.tag) == "operation":
                    op_name = (child.attrib.get("name") or "").strip()
                    if op_name:
                        operations.append(op_name)

    defined = list(dict.fromkeys([*services, *operations]))
    if not defined:
        return

    body = strip_asciidoc_comments(doc.body or "")
    check_forward_and_reverse_symbols(
        doc,
        spec_file.name,
        body,
        defined,
        entity_label="WSDL symbol",
        table_header_re=r"\b(?:operation|service)\b",
        backtick_prefixes=("operation", "service"),
        report=report,
    )


def _blank_avdl_strings(text: str) -> str:
    """Replace double-quoted string literal contents in ``.avdl`` text with spaces (preserving newlines)."""
    if '"' not in text:
        return text
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == '"':
            out.append('"')
            i += 1
            while i < n:
                c = text[i]
                if c == "\\" and i + 1 < n:
                    out.append("\n" if text[i + 1] == "\n" else "  ")
                    i += 2
                    continue
                if c == '"':
                    out.append('"')
                    i += 1
                    break
                out.append("\n" if c == "\n" else " ")
                i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _strip_avdl_annotations(chunk: str) -> str:
    """Remove ``@name`` and balanced ``@name(...)`` annotations from string-blanked ``.avdl`` text."""
    out: list[str] = []
    i = 0
    n = len(chunk)
    while i < n:
        if chunk[i] == "@" and i + 1 < n and (chunk[i + 1].isalpha() or chunk[i + 1] == "_"):
            j = i + 1
            while j < n and (chunk[j].isalnum() or chunk[j] in "_.-"):
                j += 1
            k = j
            while k < n and chunk[k] in " \t\r\n":
                k += 1
            if k < n and chunk[k] == "(":
                depth = 1
                k += 1
                while k < n and depth > 0:
                    if chunk[k] == "(":
                        depth += 1
                    elif chunk[k] == ")":
                        depth -= 1
                    k += 1
                i = k
            else:
                i = j
            out.append(" ")
            continue
        out.append(chunk[i])
        i += 1
    return "".join(out)


def _split_avdl_top_level(text: str, sep: str) -> list[str]:
    """Split ``text`` on ``sep`` only at depth 0 of ``{}``, ``()``, ``[]``, and ``<>``."""
    parts: list[str] = []
    start = 0
    brace = paren = bracket = angle = 0
    for i, ch in enumerate(text):
        if ch == "{":
            brace += 1
        elif ch == "}" and brace > 0:
            brace -= 1
        elif ch == "(":
            paren += 1
        elif ch == ")" and paren > 0:
            paren -= 1
        elif ch == "[":
            bracket += 1
        elif ch == "]" and bracket > 0:
            bracket -= 1
        elif ch == "<":
            angle += 1
        elif ch == ">" and angle > 0:
            angle -= 1
        elif ch == sep and brace == 0 and paren == 0 and bracket == 0 and angle == 0:
            parts.append(text[start:i])
            start = i + 1
    parts.append(text[start:])
    return parts


def _extract_avdl_messages(msg_scan_text: str) -> list[str]:
    """Extract protocol message names from preprocessed ``.avdl`` text with balanced paren/brace awareness."""
    protocol_bodies: list[str] = []
    n_m = len(msg_scan_text)
    for pm in re.finditer(r"\bprotocol\s+`?[A-Za-z_][A-Za-z0-9_]*`?\s*\{", msg_scan_text):
        brace_start = pm.end() - 1
        depth = 1
        pos = brace_start + 1
        while pos < n_m and depth > 0:
            if msg_scan_text[pos] == "{":
                depth += 1
            elif msg_scan_text[pos] == "}":
                depth -= 1
            pos += 1
        if depth == 0:
            protocol_bodies.append(msg_scan_text[brace_start + 1 : pos - 1])

    scan_bodies = protocol_bodies if protocol_bodies else [msg_scan_text]
    messages: list[str] = []
    for body in scan_bodies:
        stmts = _split_avdl_top_level(body, ";")
        for raw_stmt in stmts[:-1]:
            stmt = raw_stmt.strip()
            if not stmt or _AVDL_NON_MESSAGE_HEAD_RE.match(stmt):
                continue
            brace = paren = bracket = angle = 0
            paren_open = -1
            last_top_paren: tuple[int, int] | None = None
            for idx, ch in enumerate(stmt):
                if ch == "{":
                    brace += 1
                elif ch == "}" and brace > 0:
                    brace -= 1
                elif ch == "[":
                    bracket += 1
                elif ch == "]" and bracket > 0:
                    bracket -= 1
                elif ch == "<":
                    angle += 1
                elif ch == ">" and angle > 0:
                    angle -= 1
                elif ch == "(":
                    if brace == 0 and bracket == 0 and angle == 0 and paren == 0:
                        paren_open = idx
                    paren += 1
                elif ch == ")" and paren > 0:
                    paren -= 1
                    if brace == 0 and bracket == 0 and angle == 0 and paren == 0 and paren_open != -1:
                        last_top_paren = (paren_open, idx)
                        paren_open = -1
            if last_top_paren is None:
                continue
            open_p, close_p = last_top_paren
            tail = stmt[close_p + 1 :].strip()
            if tail and tail != "oneway" and not _AVDL_THROWS_TAIL_RE.match(tail):
                continue
            before_p = stmt[:open_p].rstrip()
            m_name = re.search(r"(?:`([A-Za-z_][A-Za-z0-9_]*)`|(?<![A-Za-z0-9_.])([A-Za-z_][A-Za-z0-9_]*))$", before_p)
            if not m_name:
                continue
            ret_type = before_p[: m_name.start()].rstrip()
            if not ret_type or ret_type.endswith("."):
                continue
            msg_name = m_name.group(1) or m_name.group(2)
            if msg_name and msg_name not in _AVDL_MSG_SKIP_NAMES:
                messages.append(msg_name)
    return messages


def _collect_avro_json_symbols(
    node: object,
    types_out: list[str],
    fields_out: list[str],
    *,
    allowed_out: set[str] | None = None,
    forward_aliases: dict[str, set[str]] | None = None,
    enclosing_ns: str = "",
) -> None:
    if isinstance(node, list):
        for item in node:
            _collect_avro_json_symbols(
                item,
                types_out,
                fields_out,
                allowed_out=allowed_out,
                forward_aliases=forward_aliases,
                enclosing_ns=enclosing_ns,
            )
        return
    if not isinstance(node, dict):
        return
    avro_type = node.get("type")
    raw_ns = node.get("namespace")
    cur_ns = raw_ns.strip() if isinstance(raw_ns, str) else enclosing_ns
    name = node.get("name")
    if avro_type in ("record", "enum", "fixed", "error") and isinstance(name, str) and name.strip():
        clean_name = name.strip()
        if "." in clean_name:
            full_name = clean_name
            base_name = clean_name.rsplit(".", 1)[-1]
            cur_ns = clean_name.rsplit(".", 1)[0]
            types_out.append(base_name)
            if allowed_out is not None:
                allowed_out.add(full_name)
                allowed_out.add(base_name)
            if forward_aliases is not None:
                forward_aliases.setdefault(base_name, set()).add(full_name)
        else:
            types_out.append(clean_name)
            if cur_ns:
                full_name = f"{cur_ns}.{clean_name}"
                if allowed_out is not None:
                    allowed_out.add(full_name)
                if forward_aliases is not None:
                    forward_aliases.setdefault(clean_name, set()).add(full_name)
    if avro_type == "enum":
        raw_symbols = node.get("symbols")
        if isinstance(raw_symbols, list) and allowed_out is not None:
            for sym in raw_symbols:
                if isinstance(sym, str) and sym.strip():
                    allowed_out.add(sym.strip())
    raw_fields = node.get("fields")
    if isinstance(raw_fields, list):
        for field in raw_fields:
            if isinstance(field, dict):
                fname = field.get("name")
                if isinstance(fname, str) and fname.strip():
                    fields_out.append(fname.strip())
                _collect_avro_json_symbols(
                    field.get("type"),
                    types_out,
                    fields_out,
                    allowed_out=allowed_out,
                    forward_aliases=forward_aliases,
                    enclosing_ns=cur_ns,
                )
    if isinstance(avro_type, (dict, list)):
        _collect_avro_json_symbols(
            avro_type,
            types_out,
            fields_out,
            allowed_out=allowed_out,
            forward_aliases=forward_aliases,
            enclosing_ns=cur_ns,
        )
    for nested_key in ("items", "values"):
        if nested_key in node:
            _collect_avro_json_symbols(
                node[nested_key],
                types_out,
                fields_out,
                allowed_out=allowed_out,
                forward_aliases=forward_aliases,
                enclosing_ns=cur_ns,
            )


def verify_avro_contract(doc: SpecDocument, spec_file: Path, report: ValidationReport) -> None:
    """Verify bidirectional parity for Avro .avsc (JSON) and .avdl (IDL) schemas."""
    suffix = spec_file.suffix.lower()
    try:
        text = spec_file.read_text(encoding="utf-8")
    except OSError:
        return

    defined_types: list[str] = []
    defined_members: list[str] = []
    allowed_only: set[str] = set()
    forward_aliases: dict[str, set[str]] = {}

    if suffix == ".avsc":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            report.broken_references.append(
                f"Invalid Avro specification_file in {doc.file_path.name}: '{spec_file.name}' failed to parse ({exc})"
            )
            return
        _collect_avro_json_symbols(
            data,
            defined_types,
            defined_members,
            allowed_out=allowed_only,
            forward_aliases=forward_aliases,
        )
    elif suffix == ".avdl":
        stripped = strip_c_comments(text)
        avdl_namespaces = {
            ns.strip()
            for ns in (
                *re.findall(r'@namespace\s*\(\s*"([^"]+)"\s*\)', stripped),
                *re.findall(r"\bnamespace\s+([A-Za-z_][A-Za-z0-9_.]*)\s*;", stripped),
            )
            if ns.strip()
        }
        blanked = _blank_avdl_strings(stripped)
        for m in _AVDL_TYPE_RE.finditer(blanked):
            tname = m.group(2)
            defined_types.append(tname)
            for ns in avdl_namespaces:
                fqn = f"{ns}.{tname}"
                allowed_only.add(fqn)
                forward_aliases.setdefault(tname, set()).add(fqn)

        block_spans: list[tuple[int, int]] = []
        n_b = len(blanked)
        for bm in re.finditer(r"\b(record|error|enum)\s+`?([A-Za-z_][A-Za-z0-9_]*)`?\s*\{", blanked):
            kind = bm.group(1)
            brace_start = bm.end() - 1
            depth = 1
            pos = brace_start + 1
            while pos < n_b and depth > 0:
                if blanked[pos] == "{":
                    depth += 1
                elif blanked[pos] == "}":
                    depth -= 1
                pos += 1
            if depth != 0:
                continue
            brace_end = pos - 1
            span_end = brace_end + 1
            if kind == "enum":
                m_default = re.match(r"\s*=\s*`?[A-Za-z_][A-Za-z0-9_]*`?\s*;", blanked[span_end:])
                if m_default:
                    span_end += m_default.end()
            block_spans.append((bm.start(), span_end))
            block_body = _strip_avdl_annotations(blanked[brace_start + 1 : brace_end])
            if kind == "enum":
                for raw_sym in block_body.split(","):
                    tok = raw_sym.strip().strip("`")
                    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", tok):
                        allowed_only.add(tok)
            else:
                for stmt in _split_avdl_top_level(block_body, ";"):
                    stmt_s = stmt.strip()
                    if not stmt_s:
                        continue
                    for decl_idx, decl in enumerate(_split_avdl_top_level(stmt_s, ",")):
                        lhs = _split_avdl_top_level(decl, "=")[0].strip()
                        if not lhs:
                            continue
                        m_id = re.search(r"`?([A-Za-z_][A-Za-z0-9_]*)`?\s*$", lhs)
                        if m_id and (decl_idx > 0 or lhs[: m_id.start()].strip()):
                            allowed_only.add(m_id.group(1))

        if block_spans:
            chars = list(blanked)
            for sp_start, sp_end in block_spans:
                for idx in range(sp_start, sp_end):
                    if chars[idx] != "\n":
                        chars[idx] = " "
            msg_scan_text = _strip_avdl_annotations("".join(chars))
        else:
            msg_scan_text = _strip_avdl_annotations(blanked)

        defined_members.extend(_extract_avdl_messages(msg_scan_text))
    else:
        return

    forward = list(dict.fromkeys([*defined_types, *defined_members]))
    if not forward:
        return

    body = strip_asciidoc_comments(doc.body or "")
    check_forward_and_reverse_symbols(
        doc,
        spec_file.name,
        body,
        forward,
        allowed_symbols=set(forward) | allowed_only | set(_AVRO_BUILTIN_KEYWORDS),
        forward_aliases=forward_aliases or None,
        entity_label="Avro symbol",
        table_header_re=r"\b(?:name|symbol|record|enum|fixed|error|message|field)\b",
        fallback_table_header_re=r"\btype\b",
        backtick_prefixes=("record", "enum", "fixed", "error", "message"),
        report=report,
    )


def verify_sql_ddl_contract(doc: SpecDocument, spec_file: Path | list[Path], report: ValidationReport) -> None:
    """Verify bidirectional parity for SQL DDL (.sql) and Prisma (.prisma) database contracts."""
    source_files = collect_protocol_source_files(spec_file, frozenset({".sql", ".prisma"}))
    if not source_files:
        return

    seen_lower: set[str] = set()
    parsed_objects: list[tuple[str, list[str]]] = []
    allowed_objects: set[str] = set()

    for path in source_files:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if path.suffix.lower() == ".prisma":
            cleaned = strip_c_comments(text)
            for m in _PRISMA_DECL_RE.finditer(cleaned):
                obj_name = m.group(2)
                low_key = obj_name.lower()
                if low_key not in seen_lower:
                    seen_lower.add(low_key)
                    parsed_objects.append((obj_name, [obj_name]))
                allowed_objects.add(obj_name)
        else:
            cleaned = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
            cleaned = re.sub(r"--[^\r\n]*", "", cleaned)
            for m in _SQL_DDL_RE.finditer(cleaned):
                raw_name = m.group(2).strip().rstrip("(")
                parts = [p.strip('`"[]') for p in raw_name.split(".") if p.strip('`"[]')]
                if not parts:
                    continue
                full_name = ".".join(parts)
                low_key = full_name.lower()
                if low_key not in seen_lower:
                    seen_lower.add(low_key)
                    parsed_objects.append((full_name, parts))
                allowed_objects.add(full_name)
                for idx in range(1, len(parts)):
                    allowed_objects.add(".".join(parts[idx:]))

    if not parsed_objects:
        return

    suffix_counts: dict[str, int] = {}
    for _full_name, parts in parsed_objects:
        for idx in range(len(parts)):
            suffix_low = ".".join(parts[idx:]).lower()
            suffix_counts[suffix_low] = suffix_counts.get(suffix_low, 0) + 1

    forward_objects: list[str] = []
    forward_aliases: dict[str, set[str]] = {}
    for full_name, parts in parsed_objects:
        forward_objects.append(full_name)
        for idx in range(1, len(parts)):
            suffix_name = ".".join(parts[idx:])
            if suffix_counts.get(suffix_name.lower(), 0) == 1:
                forward_aliases.setdefault(full_name, set()).add(suffix_name)

    body = strip_asciidoc_comments(doc.body or "")
    check_forward_and_reverse_symbols(
        doc,
        format_spec_target_label(spec_file),
        body,
        forward_objects,
        allowed_symbols=allowed_objects,
        forward_aliases=forward_aliases or None,
        entity_label="SQL/DDL object",
        table_header_re=r"\b(?:table|view|function|procedure|model|enum|object)\b",
        backtick_prefixes=("table", "view", "function", "procedure", "model", "enum"),
        case_insensitive=True,
        report=report,
    )
