"""Parser for AsciiDoc files containing YAML frontmatter."""

import re
from pathlib import Path
from typing import Any, cast

import fast_yaml

from eidos.core.spec.models import TYPE_TO_SCHEMA_NAME, SpecDocument

_OPENING_DELIMITER_RE = re.compile(r"\A---[ \t]*(?:\r?\n|\Z)")
_CLOSING_DELIMITER_RE = re.compile(r"^---[ \t]*(?:\r?\n|\Z)", re.MULTILINE)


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
    """Split an AsciiDoc specification into (raw_frontmatter_yaml_or_None, body_text).

    Anchored strictly at file start (after optional UTF-8 BOM) and ignores indented
    '---' lines inside YAML block scalars or multiline strings.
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
    """Serialize a frontmatter mapping with safe_dump_yaml and wrap it with an AsciiDoc body."""
    fm_yaml = safe_dump_yaml(frontmatter)
    clean_body = body.lstrip("\r\n")
    return f"---\n{fm_yaml}---\n{clean_body}"


def parse_spec_file(path: Path) -> SpecDocument:
    """Parse an .adoc specification file with YAML frontmatter."""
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

_H2_HEADING_RE = re.compile(r"^==[ \t]+(.+?)[ \t]*$")
_MD_FENCE_LINE_RE = re.compile(r"^(`{3,}|~{3,})")
_ADOC_BLOCK_DELIM_RE = re.compile(r"^(?:-{4,}|={4,}|\.{4,}|\+{4,}|/{4,}|\*{4,}|_{4,})$")
_ADOC_TABLE_DELIM_RE = re.compile(r"^\|={3,}$")
_ADOC_VERBATIM_DELIM_RE = re.compile(r"^(?:-{4,}|\.{4,}|\+{4,})$")
_ADOC_COMMENT_DELIM_RE = re.compile(r"^/{4,}$")
_ADOC_ATTR_LINE_RE = re.compile(r"^:!?[A-Za-z0-9_.-]+!?:.*$")
_ADOC_BLOCK_ATTR_RE = re.compile(r"^\[[^\]\r\n]+\]$")


def _match_open_md_fence(lines: list[str], idx: int, stripped: str) -> tuple[str, int] | None:
    """Return ``(fence_char, fence_len)`` when ``stripped`` opens a closed multi-line Markdown code fence."""
    opened = match_markdown_fence_open(stripped)
    if opened is None:
        return None
    ch, flen, _ = opened
    for scan in range(idx + 1, len(lines)):
        cand = lines[scan].strip()
        if len(cand) >= flen and cand == ch * len(cand):
            return ch, flen
    return None


def is_root_system_spec_file(file_path: Path) -> bool:
    """Return True when ``file_path`` is a root ``system.adoc`` rather than a nested spec or design system."""
    if file_path.name.lower() != "system.adoc":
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


def strip_asciidoc_comments(text: str) -> str:
    """Strip AsciiDoc ``/{4,}`` block comments and ``^//`` line comments outside verbatim fences without corrupting ``https://`` URLs."""
    if not text or "//" not in text:
        return text
    lines = text.splitlines(keepends=True)
    total = len(lines)
    out: list[str] = []
    in_fence_char: str | None = None
    in_fence_len = 0
    verbatim_delim: str | None = None
    block_delim: str | None = None
    for idx, raw_line in enumerate(lines):
        stripped = raw_line.strip()
        if in_fence_char is not None:
            if len(stripped) >= in_fence_len and stripped == in_fence_char * len(stripped):
                in_fence_char = None
                in_fence_len = 0
            out.append(raw_line)
            continue
        if verbatim_delim is not None:
            if stripped == verbatim_delim:
                verbatim_delim = None
            out.append(raw_line)
            continue
        if block_delim is not None:
            if stripped == block_delim:
                block_delim = None
            continue
        fence = _match_open_md_fence(lines, idx, stripped)
        if fence is not None:
            in_fence_char, in_fence_len = fence
            out.append(raw_line)
            continue
        if _ADOC_VERBATIM_DELIM_RE.fullmatch(stripped):
            if any(lines[s].strip() == stripped for s in range(idx + 1, total)):
                verbatim_delim = stripped
            out.append(raw_line)
            continue
        if _ADOC_COMMENT_DELIM_RE.fullmatch(stripped):
            if any(lines[s].strip() == stripped for s in range(idx + 1, total)):
                block_delim = stripped
            continue
        if raw_line.lstrip(" \t").startswith("//"):
            continue
        out.append(raw_line)
    return "".join(out)


def scan_asciidoc_h2_sections(body: str) -> tuple[list[tuple[str, str]], bool]:
    """Scan top-level AsciiDoc ``== Heading`` sections ignoring headings inside fenced or delimited blocks.

    Returns ``(sections, has_h2)`` where ``sections`` is an ordered list of ``(heading, content)`` tuples
    (with an initial ``("", preamble)`` tuple when non-header prose precedes the first H2 or no H2 exists).
    """
    lines = (body or "").replace("\r\n", "\n").replace("\r", "\n").splitlines()
    total = len(lines)
    in_fence_char: str | None = None
    in_fence_len = 0
    in_adoc_delim: str | None = None

    preamble_lines: list[str] = []
    h2_sections: list[tuple[str, list[str]]] = []
    in_doc_header = True

    for idx, line in enumerate(lines):
        stripped = line.strip()

        if in_fence_char is not None:
            if len(stripped) >= in_fence_len and stripped == in_fence_char * len(stripped):
                in_fence_char = None
                in_fence_len = 0
            if not in_adoc_delim or not _ADOC_COMMENT_DELIM_RE.fullmatch(in_adoc_delim):
                (h2_sections[-1][1] if h2_sections else preamble_lines).append(line)
            continue

        if in_adoc_delim is not None:
            is_comment_block = bool(_ADOC_COMMENT_DELIM_RE.fullmatch(in_adoc_delim))
            if stripped == in_adoc_delim:
                in_adoc_delim = None
            if not is_comment_block:
                (h2_sections[-1][1] if h2_sections else preamble_lines).append(line)
            continue

        if _ADOC_COMMENT_DELIM_RE.fullmatch(stripped):
            if any(lines[scan].strip() == stripped for scan in range(idx + 1, total)):
                in_adoc_delim = stripped
            continue

        if not h2_sections and in_doc_header:
            if not stripped:
                continue
            if stripped.startswith("= ") and not stripped.startswith("== "):
                continue
            if _ADOC_ATTR_LINE_RE.match(stripped):
                continue
            in_doc_header = False

        fence = _match_open_md_fence(lines, idx, stripped)
        if fence is not None:
            in_fence_char, in_fence_len = fence
            (h2_sections[-1][1] if h2_sections else preamble_lines).append(line)
            continue

        if _ADOC_BLOCK_DELIM_RE.match(stripped) or _ADOC_TABLE_DELIM_RE.match(stripped):
            has_close = any(lines[scan].strip() == stripped for scan in range(idx + 1, total))
            if has_close:
                in_adoc_delim = stripped
            (h2_sections[-1][1] if h2_sections else preamble_lines).append(line)
            continue

        m_h2 = _H2_HEADING_RE.match(line)
        if m_h2:
            h2_sections.append((m_h2.group(1).strip(), []))
            continue

        (h2_sections[-1][1] if h2_sections else preamble_lines).append(line)

    preamble = "\n".join(preamble_lines).strip()
    rendered_h2 = [(heading, "\n".join(buf).strip()) for heading, buf in h2_sections]
    has_h2 = bool(rendered_h2)
    if preamble:
        return [("", preamble), *rendered_h2], has_h2
    return rendered_h2, has_h2


def _first_prose_paragraph(section_text: str) -> str:
    """Extract and collapse the first non-empty prose paragraph or bullet from an AsciiDoc section."""
    lines = section_text.splitlines()
    total = len(lines)
    para: list[str] = []
    in_fence_char: str | None = None
    in_fence_len = 0
    in_adoc_delim: str | None = None

    for idx, raw_line in enumerate(lines):
        stripped = raw_line.strip()
        if in_fence_char is not None:
            if len(stripped) >= in_fence_len and stripped == in_fence_char * len(stripped):
                in_fence_char = None
                in_fence_len = 0
            continue
        if in_adoc_delim is not None:
            if stripped == in_adoc_delim:
                in_adoc_delim = None
            continue
        if not stripped:
            if para:
                break
            continue
        fence = _match_open_md_fence(lines, idx, stripped)
        if fence is not None:
            if para:
                break
            in_fence_char, in_fence_len = fence
            continue
        if re.fullmatch(r"`{3,}|~{3,}", stripped):
            if para:
                break
            continue
        if _ADOC_BLOCK_DELIM_RE.match(stripped) or _ADOC_TABLE_DELIM_RE.match(stripped):
            if para:
                break
            close_tok = stripped
            if any(lines[scan].strip() == close_tok for scan in range(idx + 1, total)):
                in_adoc_delim = close_tok
            continue
        if _ADOC_BLOCK_ATTR_RE.match(stripped) or stripped.startswith("//"):
            continue
        if stripped.startswith("="):
            if para:
                break
            continue
        para.append(stripped)

    if not para:
        return ""
    if len(para) == 1:
        para[0] = re.sub(r"^\*+[ \t]+", "", para[0]).strip()
    return " ".join(" ".join(para).split())


def extract_asciidoc_section_summary(
    body: str,
    heading_pattern: str,
    *,
    bullet_label_pattern: str | None = None,
    first_paragraph_only: bool = True,
) -> str:
    """Extract a fence/comment-aware H2 section summary or ``*Label:*`` / ``* *Label*:`` bullet fallback."""
    if not body:
        return ""
    clean_body = strip_asciidoc_comments(body)
    sections, _has_h2 = scan_asciidoc_h2_sections(clean_body)
    heading_re = re.compile(rf"(?:{heading_pattern})", re.IGNORECASE)

    for heading, content in sections:
        if heading and heading_re.search(heading) and content.strip():
            extracted = _first_prose_paragraph(content) if first_paragraph_only else content.strip()
            if extracted:
                return extracted

    if bullet_label_pattern:
        # Mask fenced/delimited code blocks before searching for inline `*Label:*` / `* *Label*:` bullets
        unmasked_lines: list[str] = []
        raw_lines = clean_body.replace("\r\n", "\n").replace("\r", "\n").splitlines()
        total = len(raw_lines)
        in_fence_char: str | None = None
        in_fence_len = 0
        in_adoc_delim: str | None = None
        for idx, rline in enumerate(raw_lines):
            st = rline.strip()
            if in_fence_char is not None:
                if len(st) >= in_fence_len and st == in_fence_char * len(st):
                    in_fence_char = None
                    in_fence_len = 0
                continue
            if in_adoc_delim is not None:
                if st == in_adoc_delim:
                    in_adoc_delim = None
                continue
            fence = _match_open_md_fence(raw_lines, idx, st)
            if fence is not None:
                in_fence_char, in_fence_len = fence
                continue
            if (_ADOC_BLOCK_DELIM_RE.match(st) or _ADOC_TABLE_DELIM_RE.match(st)) and any(
                raw_lines[s].strip() == st for s in range(idx + 1, total)
            ):
                in_adoc_delim = st
                continue
            unmasked_lines.append(rline)
        prose_only = "\n".join(unmasked_lines)
        inline_m = re.search(
            rf"^[ \t]*(?:\*(?:{bullet_label_pattern}):\*|\*[ \t]*\*(?:{bullet_label_pattern}):?\*:?)[ \t]*(?:\n+[ \t]*\*?[ \t]*)?(.+?)(?=\n[ \t]*\n|\n[ \t]*\*[ \t]*\*|\n==+[ \t]+|\Z)",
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
    """Parse an .adoc specification from pre-read content."""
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


_ASCIIDOC_VERBATIM_FENCE_RE = re.compile(r"^[ \t]*(-{4,}|\.{4,}|\+{4,})[ \t]*$")
_MARKDOWN_TILDE_TICK_FENCE_RE = re.compile(r"^([ \t]*)(`{3,}|~{3,})([^\r\n]*)$")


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


def strip_asciidoc_fenced_blocks(text: str) -> str:
    """Strip matched AsciiDoc verbatim (``----``, ``....``, ``++++``) and Markdown fenced (`` ``` ``, ``~~~``) blocks."""
    if not text or not any(tok in text for tok in ("----", "....", "++++", "```", "~~~")):
        return text
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    idx = 0
    total = len(lines)
    while idx < total:
        raw_line = lines[idx]
        line_no_nl = raw_line.rstrip("\r\n")
        m_ad = _ASCIIDOC_VERBATIM_FENCE_RE.match(line_no_nl)
        if m_ad:
            fence = m_ad.group(1)
            close_idx = idx + 1
            while close_idx < total and lines[close_idx].strip() != fence:
                close_idx += 1
            if close_idx < total:
                idx = close_idx + 1
                continue
        else:
            fence_open = match_markdown_fence_open(line_no_nl)
            if fence_open is not None:
                fence_char, min_len, _info = fence_open
                close_idx = idx + 1
                while close_idx < total:
                    cand = lines[close_idx].strip()
                    if len(cand) >= min_len and set(cand) == {fence_char}:
                        break
                    close_idx += 1
                if close_idx < total:
                    idx = close_idx + 1
                    continue
        out.append(raw_line)
        idx += 1
    return "".join(out)
