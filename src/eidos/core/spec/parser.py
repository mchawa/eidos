"""Parser for Markdown specification files containing YAML frontmatter (CMP-SPEC-PARSER)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, cast

import fast_yaml
from markdown_it import MarkdownIt
from markdown_it.token import Token

from eidos.core.spec.models import TYPE_TO_SCHEMA_NAME, SpecDocument

_OPENING_DELIMITER_RE = re.compile(r"\A---[ \t]*(?:\r?\n|\Z)")
_CLOSING_DELIMITER_RE = re.compile(r"^---[ \t]*(?:\r?\n|\Z)", re.MULTILINE)
_MARKDOWN_TILDE_TICK_FENCE_RE = re.compile(r"^([ \t]*)(`{3,}|~{3,})([^\r\n]*)$")

_MD_PARSER = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])


class YamlError(ValueError):
    """Raised when fast_yaml fails to parse or emit a YAML document."""


def safe_load_yaml(stream_or_str: str | bytes | Any) -> Any:
    """Parse a YAML string, bytes buffer, or file-like stream into native Python types via fast_yaml."""
    read_fn = getattr(stream_or_str, "read", None)
    raw = read_fn() if callable(read_fn) else stream_or_str
    if raw is None:
        return None
    if isinstance(raw, (bytes, bytearray, memoryview)):
        raw_str = bytes(raw).decode("utf-8", errors="replace")
    elif isinstance(raw, str):
        raw_str = raw
    else:
        raise YamlError(f"Unsupported YAML input type: {type(raw).__name__}")
    if not raw_str.strip():
        return None
    try:
        if "\n---" in raw_str or "\n..." in raw_str or raw_str.lstrip().startswith(("---", "...")):
            docs = [d for d in fast_yaml.safe_load_all(raw_str) if d is not None]
            if not docs:
                return None
            if len(docs) > 1:
                raise YamlError("Expected a single document in the YAML stream, found multiple documents")
            return docs[0]
        return fast_yaml.safe_load(raw_str)
    except YamlError:
        raise
    except (fast_yaml.YAMLError, ValueError) as exc:
        raise YamlError(str(exc) or "Invalid YAML syntax") from exc


def safe_dump_yaml(data: Any, stream: Any = None, **kwargs: Any) -> str:
    """Serialize Python data into clean block-style YAML via fast_yaml."""
    dump_kwargs = {"sort_keys": False, "default_flow_style": False, **kwargs}
    try:
        out: str = cast(Any, fast_yaml).safe_dump(data, **dump_kwargs) or ""
    except (fast_yaml.YAMLError, ValueError, TypeError) as exc:
        raise YamlError(str(exc) or "Failed to emit YAML") from exc

    if stream is not None and hasattr(stream, "write"):
        stream.write(out)
    return out


def split_frontmatter_and_body(content: str) -> tuple[str | None, str]:
    """Split a Markdown specification into ``(raw_frontmatter_yaml_or_None, body_text)``.

    Anchored strictly at file start (after optional UTF-8 BOM) and ignores indented
    ``---`` lines inside YAML block scalars or multiline strings.
    """
    if not content:
        return None, ""
    cleaned = content.lstrip("\ufeff")
    open_match = _OPENING_DELIMITER_RE.match(cleaned)
    if not open_match or open_match.end() >= len(cleaned):
        return None, content

    rest = cleaned[open_match.end() :]
    close_matches = list(_CLOSING_DELIMITER_RE.finditer(rest))
    if not close_matches:
        return None, content

    # Try each column-0 '---' delimiter in order; if there are multiple column-0 '---'
    # lines (e.g. an unindented '---' inside a multiline quoted scalar or in the body),
    # prefer the first delimiter whose preceding slice is a valid YAML mapping.
    chosen = close_matches[0]
    if len(close_matches) > 1:
        for cand in close_matches:
            cand_yaml = rest[: cand.start()].rstrip("\r\n")
            try:
                parsed = safe_load_yaml(cand_yaml)
                if isinstance(parsed, dict):
                    chosen = cand
                    break
            except YamlError:
                continue

    raw_yaml = rest[: chosen.start()].rstrip("\r\n")
    body = rest[chosen.end() :]
    return raw_yaml, body


def dump_spec_document(frontmatter: dict[str, Any], body: str) -> str:
    """Serialize a frontmatter mapping with ``safe_dump_yaml`` and wrap it with a Markdown body."""
    fm_yaml = safe_dump_yaml(frontmatter)
    clean_body = body.lstrip("\r\n")
    return f"---\n{fm_yaml}---\n{clean_body}"


def parse_spec_file(path: Path) -> SpecDocument:
    """Parse a ``.md`` specification file with YAML frontmatter."""
    try:
        content = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        return SpecDocument(
            file_path=path,
            frontmatter={},
            body="",
            doc_type="unknown",
            doc_id=path.stem,
            errors=[f"Invalid UTF-8 encoding: {exc}"],
        )
    except OSError as exc:
        return SpecDocument(
            file_path=path,
            frontmatter={},
            body="",
            doc_type="unknown",
            doc_id=path.stem,
            errors=[f"Failed to read specification file: {exc}"],
        )
    return _parse_spec_content(path, content)


def parse_markdown_tokens(text: str) -> list[Token]:
    """Parse CommonMark + GFM Markdown body text into ``markdown-it-py`` AST tokens."""
    if not text:
        return []
    return _MD_PARSER.parse(text)


_NON_ROOT_SPEC_SUBDIRS = (
    "systems",
    "design",
    "domains",
    "architecture",
    "containers",
    "components",
    "contracts",
    "policies",
    "personas",
    "deltas",
    "explorations",
    "clients",
    "screens",
    "flows",
    "capabilities",
    "memory",
)


def is_root_system_spec_file(file_path: Path) -> bool:
    """Return True when ``file_path`` is a root ``system.md`` rather than a nested spec or design system."""
    if file_path.name.lower() != "system.md":
        return False
    parents = list(file_path.parents)
    parent = parents[0] if parents else Path(".")
    parent_lower = parent.name.lower()
    if parent_lower in _NON_ROOT_SPEC_SUBDIRS or parent_lower == "archive":
        return False
    gp_lower = parents[1].name.lower() if len(parents) > 1 else ""
    ggp_lower = parents[2].name.lower() if len(parents) > 2 else ""
    if parent_lower in ("eidos", ".spec"):
        if gp_lower == "systems" and ggp_lower == "design":
            return False
    elif gp_lower in _NON_ROOT_SPEC_SUBDIRS or gp_lower == "archive":
        return False

    rel_between: list[str] = [parent_lower] if parent_lower else []
    for anc in parents[1:]:
        anc_lower = anc.name.lower()
        if not anc_lower:
            continue
        is_repo_root_anc = anc.is_dir() and (
            (anc / ".git").exists()
            or any((anc / m).is_file() for m in ("pyproject.toml", "package.json", "Cargo.toml", "go.mod"))
            or ((anc / "eidos").is_dir() and (anc / "eidos") != parent)
            or ((anc / ".spec").is_dir() and (anc / ".spec") != parent)
        )
        if parent_lower in ("eidos", ".spec") and is_repo_root_anc:
            break
        if (
            not is_repo_root_anc
            and any(seg in _NON_ROOT_SPEC_SUBDIRS or seg == "archive" for seg in rel_between)
            and anc_lower in ("eidos", ".spec", "specs", "spec")
        ):
            return False
        if parent_lower not in ("eidos", ".spec") and anc_lower in ("eidos", ".spec") and not is_repo_root_anc:
            return False
        rel_between.append(anc_lower)
    return True


def resolve_spec_line_offset(file_path: Path | None, body_line: int) -> int:
    """Lazily resolve a 1-based body line number to its 1-based line number in ``file_path``."""
    if file_path is None:
        return body_line
    try:
        raw_text = file_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return body_line

    raw_yaml, body = split_frontmatter_and_body(raw_text)
    if raw_yaml is None:
        return body_line

    prefix = raw_text[: len(raw_text) - len(body)]
    return len(prefix.splitlines()) + body_line


def match_markdown_fence_open(line: str, *, max_indent: int | None = None) -> tuple[str, int, str] | None:
    """Return ``(fence_char, fence_len, info)`` when ``line`` opens a CommonMark fenced code block.

    Rejects backtick fences containing backticks in the info string (CommonMark §4.5) and
    inline tilde spans like ``~~~foo~~~`` that carry a matching closing tilde run on the same line.
    """
    m_md = _MARKDOWN_TILDE_TICK_FENCE_RE.match(line)
    if not m_md:
        return None
    indent, fence, info = m_md.group(1), m_md.group(2), m_md.group(3)
    if max_indent is not None and len(indent.expandtabs(4)) > max_indent:
        return None
    fence_char = fence[0]
    fence_len = len(fence)
    if fence_char == "`" and "`" in info:
        return None
    if fence_char == "~" and ("~" * fence_len) in info:
        return None
    return fence_char, fence_len, info


def _is_matching_fence_close(line: str, fence_char: str, min_len: int) -> bool:
    stripped = line.strip()
    return len(stripped) >= min_len and set(stripped) == {fence_char}


def strip_markdown_comments(text: str) -> str:
    """Strip HTML comments (``<!-- ... -->``) outside fenced code blocks and inline code spans."""
    if not text or "<!--" not in text:
        return text
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    in_fence_char: str | None = None
    in_fence_len = 0
    in_comment = False

    for raw_line in lines:
        line_no_nl = raw_line.rstrip("\r\n")
        nl = raw_line[len(line_no_nl) :]

        if in_fence_char is not None:
            if _is_matching_fence_close(line_no_nl, in_fence_char, in_fence_len):
                in_fence_char = None
                in_fence_len = 0
            out.append(raw_line)
            continue

        if not in_comment:
            fence = match_markdown_fence_open(line_no_nl, max_indent=3)
            if fence is not None:
                in_fence_char, in_fence_len, _ = fence
                out.append(raw_line)
                continue

        if not in_comment and "<!--" not in line_no_nl:
            out.append(raw_line)
            continue

        buf: list[str] = []
        i = 0
        n = len(line_no_nl)
        saw_comment = in_comment
        while i < n:
            if in_comment:
                close_pos = line_no_nl.find("-->", i)
                if close_pos == -1:
                    i = n
                    break
                in_comment = False
                i = close_pos + 3
                continue
            if line_no_nl[i] == "`":
                j = i
                while j < n and line_no_nl[j] == "`":
                    j += 1
                ticks = line_no_nl[i:j]
                close_code = line_no_nl.find(ticks, j)
                if close_code != -1:
                    buf.append(line_no_nl[i : close_code + len(ticks)])
                    i = close_code + len(ticks)
                else:
                    buf.append(ticks)
                    i = j
                continue
            if line_no_nl.startswith("<!--", i):
                saw_comment = True
                close_pos = line_no_nl.find("-->", i + 4)
                if close_pos == -1:
                    in_comment = True
                    i = n
                    break
                i = close_pos + 3
                continue
            buf.append(line_no_nl[i])
            i += 1

        rendered = "".join(buf)
        if saw_comment and not rendered.strip():
            continue
        out.append(rendered + nl)

    return "".join(out)


def _is_inline_tilde_span_line(line: str) -> bool:
    """Return True for lines like ``~~~strike~~~`` that CommonMark would misparse as a tilde code fence."""
    m = _MARKDOWN_TILDE_TICK_FENCE_RE.match(line)
    if not m:
        return False
    indent, fence, info = m.group(1), m.group(2), m.group(3)
    return len(indent.expandtabs(4)) <= 3 and fence[0] == "~" and fence in info


def neutralize_inline_tilde_spans(text: str) -> str:
    """Escape leading inline tilde spans (``~~~foo~~~``) outside real fences so CommonMark never opens a fence."""
    if not text or "~~~" not in text:
        return text
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    in_fence_char: str | None = None
    in_fence_len = 0
    for raw_line in lines:
        line_no_nl = raw_line.rstrip("\r\n")
        if in_fence_char is not None:
            if _is_matching_fence_close(line_no_nl, in_fence_char, in_fence_len):
                in_fence_char = None
                in_fence_len = 0
            out.append(raw_line)
            continue
        fence_open = match_markdown_fence_open(line_no_nl, max_indent=3)
        if fence_open is not None:
            in_fence_char, in_fence_len, _ = fence_open
            out.append(raw_line)
            continue
        if _is_inline_tilde_span_line(line_no_nl):
            tilde_pos = raw_line.find("~")
            out.append(raw_line[:tilde_pos] + "\\" + raw_line[tilde_pos:])
            continue
        out.append(raw_line)
    return "".join(out)


def _neutralize_unclosed_fences(text: str) -> str:
    """Replace lone unclosed fence delimiters and inline tilde spans so draft specs never swallow trailing sections."""
    if not text or ("```" not in text and "~~~" not in text):
        return text
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    idx = 0
    total = len(lines)
    while idx < total:
        raw_line = lines[idx]
        line_no_nl = raw_line.rstrip("\r\n")
        fence_open = match_markdown_fence_open(line_no_nl, max_indent=3)
        if fence_open is not None:
            fence_char, min_len, _info = fence_open
            close_idx = idx + 1
            while close_idx < total:
                if _is_matching_fence_close(lines[close_idx], fence_char, min_len):
                    break
                close_idx += 1
            if close_idx < total:
                out.extend(lines[idx : close_idx + 1])
                idx = close_idx + 1
            else:
                out.append("\n" if raw_line.endswith("\n") else "")
                idx += 1
            continue
        if _is_inline_tilde_span_line(line_no_nl):
            tilde_pos = raw_line.find("~")
            out.append(raw_line[:tilde_pos] + "\\" + raw_line[tilde_pos:])
            idx += 1
            continue
        out.append(raw_line)
        idx += 1
    return "".join(out)


def strip_markdown_fenced_blocks(text: str) -> str:
    """Strip CommonMark fenced code blocks (`` ``` `` and ``~~~``) from Markdown text."""
    if not text or ("```" not in text and "~~~" not in text):
        return text
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    idx = 0
    total = len(lines)
    while idx < total:
        raw_line = lines[idx]
        line_no_nl = raw_line.rstrip("\r\n")
        fence_open = match_markdown_fence_open(line_no_nl, max_indent=3)
        if fence_open is not None:
            fence_char, min_len, _info = fence_open
            close_idx = idx + 1
            while close_idx < total:
                if _is_matching_fence_close(lines[close_idx], fence_char, min_len):
                    break
                close_idx += 1
            if close_idx < total:
                idx = close_idx + 1
                continue
        out.append(raw_line)
        idx += 1
    return "".join(out)


def scan_markdown_h2_sections(body: str) -> tuple[list[tuple[str, str]], bool]:
    """Scan top-level Markdown ``## Heading`` sections via ``markdown-it-py`` AST tokens.

    Returns ``(sections, has_h2)`` where ``sections`` is an ordered list of ``(heading, content)`` tuples
    (with an initial ``("", preamble)`` tuple when non-title prose precedes the first H2 or no H2 exists).
    """
    normalized = strip_markdown_comments((body or "").replace("\r\n", "\n").replace("\r", "\n"))
    if not normalized.strip():
        return [], False

    lines = normalized.split("\n")
    tokens = _MD_PARSER.parse(_neutralize_unclosed_fences(normalized))

    h2_positions: list[tuple[int, int, str]] = []
    leading_h1_end = 0
    saw_non_h1_block = False

    for idx, tok in enumerate(tokens):
        if tok.level != 0 or tok.map is None:
            continue
        if tok.type == "heading_open" and tok.tag == "h2":
            inline_tok = tokens[idx + 1] if idx + 1 < len(tokens) else None
            heading_text = inline_tok.content.strip() if inline_tok is not None else ""
            h2_positions.append((tok.map[0], tok.map[1], heading_text))
            saw_non_h1_block = True
        elif not h2_positions and not saw_non_h1_block and tok.type == "heading_open" and tok.tag == "h1":
            leading_h1_end = tok.map[1]
        elif tok.nesting >= 0 and tok.type not in ("heading_close",):
            saw_non_h1_block = True

    first_h2_start = h2_positions[0][0] if h2_positions else len(lines)
    preamble = "\n".join(lines[leading_h1_end:first_h2_start]).strip()

    rendered_h2: list[tuple[str, str]] = []
    for pos_idx, (_start, end, heading) in enumerate(h2_positions):
        next_start = h2_positions[pos_idx + 1][0] if pos_idx + 1 < len(h2_positions) else len(lines)
        section_body = "\n".join(lines[end:next_start]).strip()
        rendered_h2.append((heading, section_body))

    has_h2 = bool(rendered_h2)
    if preamble:
        return [("", preamble), *rendered_h2], has_h2
    return rendered_h2, has_h2


def _first_prose_paragraph(section_text: str) -> str:
    """Extract and collapse the first non-empty prose paragraph or bullet item from a Markdown section."""
    tokens = _MD_PARSER.parse(_neutralize_unclosed_fences(section_text))
    skip_depth = 0
    in_paragraph = False
    for tok in tokens:
        if tok.type in ("table_open", "heading_open"):
            skip_depth += 1
            continue
        if tok.type in ("table_close", "heading_close"):
            skip_depth = max(0, skip_depth - 1)
            continue
        if skip_depth > 0:
            continue
        if tok.type == "paragraph_open":
            in_paragraph = True
            continue
        if tok.type == "paragraph_close":
            in_paragraph = False
            continue
        if in_paragraph and tok.type == "inline":
            collapsed = " ".join(tok.content.split()).strip()
            if collapsed:
                return collapsed
    return ""


def extract_markdown_section_summary(
    body: str,
    heading_pattern: str,
    *,
    bullet_label_pattern: str | None = None,
    first_paragraph_only: bool = True,
) -> str:
    """Extract a comment/fence-aware H2 section summary or ``**Label**:`` bullet fallback from Markdown."""
    if not body:
        return ""
    clean_body = strip_markdown_comments(body)
    sections, _has_h2 = scan_markdown_h2_sections(clean_body)
    heading_re = re.compile(rf"(?:{heading_pattern})", re.IGNORECASE)

    for heading, content in sections:
        if heading and heading_re.search(heading) and content.strip():
            extracted = _first_prose_paragraph(content) if first_paragraph_only else content.strip()
            if extracted:
                return extracted

    if bullet_label_pattern:
        prose_only = strip_markdown_fenced_blocks(clean_body.replace("\r\n", "\n").replace("\r", "\n"))
        inline_m = re.search(
            rf"^[ \t]*(?:[-*+][ \t]+)?\*\*(?:{bullet_label_pattern}):?\*\*:?[ \t]*(?:\n+[ \t]*[-*+]?[ \t]*)?(.+?)(?=\n[ \t]*\n|\n[ \t]*[-*+][ \t]+\*\*|\n#+[ \t]+|\Z)",
            prose_only,
            re.MULTILINE | re.DOTALL | re.IGNORECASE,
        )
        if inline_m:
            extracted = inline_m.group(1).strip()
            if extracted:
                return _first_prose_paragraph(extracted) if first_paragraph_only else extracted
    return ""


def split_yaml_inline_comment(val_part: str) -> tuple[str, str]:
    """Split a single-line YAML value from a trailing ``# ...`` comment respecting quotes and flow collections."""
    in_single = False
    in_double = False
    flow_depth = 0
    at_node_start = True
    idx = 0
    n = len(val_part)
    while idx < n:
        ch = val_part[idx]
        if in_single:
            if ch == "'":
                if idx + 1 < n and val_part[idx + 1] == "'":
                    idx += 2
                    continue
                in_single = False
            idx += 1
            continue
        if in_double:
            if ch == "\\":
                idx += 2
                continue
            if ch == '"':
                in_double = False
            idx += 1
            continue
        if ch == "#" and (idx == 0 or val_part[idx - 1] in (" ", "\t")):
            ws_start = idx
            while ws_start > 0 and val_part[ws_start - 1] in (" ", "\t"):
                ws_start -= 1
            return val_part[:ws_start], val_part[ws_start:]
        if at_node_start:
            if ch in (" ", "\t"):
                idx += 1
                continue
            if ch in ("&", "!"):
                idx += 1
                while idx < n and val_part[idx] not in (" ", "\t", ",", "]", "}"):
                    idx += 1
                continue
            if ch == "'":
                in_single = True
                at_node_start = False
            elif ch == '"':
                in_double = True
                at_node_start = False
            elif ch in ("{", "["):
                flow_depth += 1
                at_node_start = True
            else:
                at_node_start = False
        elif flow_depth > 0:
            if ch in ("{", "["):
                flow_depth += 1
                at_node_start = True
            elif ch in ("}", "]"):
                flow_depth = max(0, flow_depth - 1)
                at_node_start = False
            elif ch == "," or (
                ch == ":" and (idx + 1 == n or val_part[idx + 1] in (" ", "\t") or val_part[idx - 1] in ("'", '"'))
            ):
                at_node_start = True
        idx += 1
    return val_part.rstrip(" \t"), ""


def resolve_local_schema_ref(node: dict[str, Any], defs: dict[str, Any]) -> dict[str, Any]:
    """Cycle-safely resolve local ``#/$defs/...`` JSON Schema references while preserving sibling keys."""
    if not isinstance(node, dict):
        return {}
    current = dict(node)
    seen: set[str] = set()
    while isinstance(current.get("$ref"), str) and str(current["$ref"]).startswith("#/$defs/"):
        def_key = str(current["$ref"]).removeprefix("#/$defs/")
        if def_key in seen:
            break
        seen.add(def_key)
        target = defs.get(def_key) if isinstance(defs, dict) else None
        if not isinstance(target, dict):
            break
        resolved = dict(target)
        for k, v in current.items():
            if k != "$ref":
                resolved[k] = v
        current = resolved
    return current


def _parse_spec_content(path: Path, content: str) -> SpecDocument:
    """Parse a ``.md`` specification from pre-read content."""
    if not content.strip():
        if is_root_system_spec_file(path):
            return SpecDocument(
                file_path=path,
                frontmatter={},
                body="",
                doc_type="product/system",
                doc_id="SYS-UNINITIALIZED",
            )
        return SpecDocument(
            file_path=path,
            frontmatter={},
            body="",
            doc_type="unknown",
            doc_id=path.stem,
            errors=["Missing YAML frontmatter block (delimited by '---')"],
        )

    frontmatter_dict, body, parse_error = extract_frontmatter(content)

    doc = SpecDocument(
        file_path=path,
        frontmatter=frontmatter_dict or {},
        body=body,
        doc_type="unknown",
        doc_id=path.stem,
    )
    fm_model = doc.model
    doc.doc_type = fm_model.type or "unknown"
    doc.doc_id = fm_model.id or path.stem
    schema_rel = TYPE_TO_SCHEMA_NAME.get(doc.doc_type)
    doc.schema_ref = (
        f"schemas/v1/{schema_rel}"
        if schema_rel is not None
        else (f"schemas/v1/{doc.doc_type}.schema.yaml" if "/" in doc.doc_type else None)
    )
    doc.title = fm_model.title

    if parse_error:
        doc.errors.append(f"Frontmatter parse error: {parse_error}")
    elif not frontmatter_dict:
        doc.errors.append("Missing YAML frontmatter block (delimited by '---')")

    return doc


def extract_frontmatter(content: str) -> tuple[dict | None, str, str | None]:
    """Extract YAML frontmatter between file-start-anchored '---' markers."""
    cleaned = content.lstrip("\ufeff")
    if not _OPENING_DELIMITER_RE.match(cleaned):
        return None, content, "No opening frontmatter delimiter ('---')"

    raw_yaml, body = split_frontmatter_and_body(cleaned)
    if raw_yaml is None:
        return None, content, "No closing frontmatter delimiter ('---')"

    try:
        data = safe_load_yaml(raw_yaml)
        if not isinstance(data, dict):
            return None, body, "Frontmatter must be a YAML mapping (key-value dictionary)"
        return data, body, None
    except YamlError as exc:
        return None, body, str(exc)
