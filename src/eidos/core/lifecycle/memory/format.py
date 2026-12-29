"""Markdown sanitization, summary derivation, field validation, and persistence helpers (CMP-MEMORY-ENGINE)."""

from __future__ import annotations

import os
import re
import secrets
from datetime import date
from pathlib import Path
from typing import Any

from eidos.core.index.graph.graph_index import get_architectural_index
from eidos.core.spec.models import SpecDocument
from eidos.core.spec.parser import (
    dump_spec_document,
    match_markdown_fence_open,
    neutralize_inline_tilde_spans,
    scan_markdown_h2_sections,
    strip_markdown_comments,
    strip_markdown_fenced_blocks,
)
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.project import (
    _safe_resolve_or_none,
    check_not_symlink,
    find_repo_root,
    normalize_rel_path,
)
from eidos.core.workspace.safe_fs import safe_unlink, safe_write_text

VALID_MEMORY_CATEGORIES: tuple[str, ...] = ("feedback", "project", "reference")
VALID_MEMORY_STATUSES: tuple[str, ...] = ("draft", "active", "promoted", "archived")
VALID_MEMORY_PROMOTE_KINDS: tuple[str, ...] = ("decision", "invariant", "policy")

_PROMOTE_KIND_PREFIX: dict[str, str] = {
    "decision": "DEC-",
    "invariant": "INV-",
    "policy": "POL-",
}
_PROMOTE_KIND_ENTITY_TYPE: dict[str, str] = {
    "invariant": "invariant",
    "policy": "product/policy",
}

_MD_HEADING_RE = re.compile(r"^#{1,6}\s+(.+)$")
_BULLET_RE = re.compile(r"^(\s*)([-*+])\s+(.+)$")
_ORDERED_LIST_RE = re.compile(r"^(\s*)\d{1,9}[.)]\s+(.+)$")
_VALID_LANG_RE = re.compile(r"^[A-Za-z0-9_+-]+$")
_HR_OR_SETEXT_RE = re.compile(r"^(?:={3,}|-{3,}|'{3,})$")
_NON_COMMENT_HTML_RE = re.compile(
    r"<(?!!--)(?!(?:https?|mailto):)(?![A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+>)"
    r"(?:(?P<special>[/?!][A-Za-z0-9_?!-])|(?P<tag>[A-Za-z0-9][A-Za-z0-9_.:-]*))"
)

_SUMMARY_MAX_LEN = 220
_ABBREV_END_RE = re.compile(r"(?:^|[\s(\[])(?:e\.g|i\.e|vs|etc|cf|fig|no|dr|mr|ms|v)\.$", re.IGNORECASE)


def _resolve_repo_root(eidos_dir: Path) -> Path:
    resolved = eidos_dir.resolve()
    if (resolved / ".git").exists() or (
        resolved.name in ("eidos", ".spec", "specs", "spec") and (resolved / "eidos").is_dir()
    ):
        return resolved
    if resolved.name in ("eidos", ".spec", "specs", "spec"):
        return resolved.parent
    return find_repo_root(resolved)


def _memory_dirs(eidos_dir: Path) -> tuple[Path, Path]:
    mem_dir = eidos_dir / "memory"
    return mem_dir, mem_dir / "archive"


def _check_memory_write_dirs_not_symlink(eidos_dir: Path) -> None:
    """Reject symlinked ``eidos_dir`` (or symlinked ancestors) and ``eidos/memory`` before write/mkdir operations."""
    from eidos.core.workspace.project import find_symlink_ancestor, validate_contained_path

    raw_abs = eidos_dir if eidos_dir.is_absolute() else (Path.cwd() / eidos_dir)
    norm_abs = Path(os.path.normpath(str(raw_abs)))
    if eidos_dir.is_symlink() or raw_abs.is_symlink() or norm_abs.is_symlink():
        raise ValueError(f"Specifications directory '{eidos_dir}' cannot be a symbolic link.")

    sym_anc = find_symlink_ancestor(raw_abs / "memory")
    if sym_anc is None and norm_abs != raw_abs:
        sym_anc = find_symlink_ancestor(norm_abs / "memory")
    if sym_anc is not None:
        raise ValueError(f"Parent directory '{sym_anc}' of '{eidos_dir}' cannot be a symbolic link (symlink).")

    if _safe_resolve_or_none(eidos_dir) is None or _safe_resolve_or_none(norm_abs) is None:
        raise ValueError(f"Specifications directory '{eidos_dir}' cannot be resolved safely.")
    for root_cand in dict.fromkeys((eidos_dir, raw_abs, norm_abs)):
        mem_dir, arch_dir = _memory_dirs(root_cand)
        validate_contained_path(mem_dir, root=root_cand, require_contained=False, error_cls=ValueError)
        validate_contained_path(arch_dir, root=root_cand, require_contained=False, error_cls=ValueError)


def _validate_iso_date(raw: str, field_name: str) -> str:
    cleaned = raw.strip()
    try:
        date.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValueError(f"Invalid {field_name} '{raw}': expected ISO date YYYY-MM-DD.") from exc
    return cleaned


def generate_memory_id(
    title: str,
    eidos_dir: Path | None = None,
    *,
    max_slug_len: int = 36,
) -> tuple[str, str]:
    """Generate a collision-resistant ``(MEM-<SLUG>-<4HEX>, mem-<slug>-<4hex>.md)`` pair."""
    raw_slug = re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")
    if len(raw_slug) > max_slug_len:
        window = raw_slug[: max_slug_len + 1]
        cut = window.rfind("-")
        slug = window[:cut].strip("-") if cut >= 6 else raw_slug[:max_slug_len].strip("-")
    else:
        slug = raw_slug
    slug = slug or "note"

    existing_names: set[str] = set()
    if eidos_dir is not None:
        mem_dir, arch_dir = _memory_dirs(eidos_dir)
        for d in (mem_dir, arch_dir):
            if d.is_dir():
                existing_names.update(p.name.lower() for p in d.glob("*.md"))

    for _ in range(64):
        suffix = secrets.token_hex(2)
        filename = f"mem-{slug}-{suffix}.md"
        if filename.lower() not in existing_names:
            return f"MEM-{slug.upper()}-{suffix.upper()}", filename
    suffix = secrets.token_hex(3)
    return f"MEM-{slug.upper()}-{suffix.upper()}", f"mem-{slug}-{suffix}.md"


def _safe_target_lists(fm: dict[str, Any]) -> tuple[list[str], list[str]]:
    raw_targets = fm.get("targets")
    targets = raw_targets if isinstance(raw_targets, dict) else {}
    raw_entities = targets.get("entities")
    raw_paths = targets.get("paths")
    entities = (
        [str(e).strip() for e in raw_entities if isinstance(e, str) and e.strip()]
        if isinstance(raw_entities, list)
        else []
    )
    paths = (
        [str(p).strip() for p in raw_paths if isinstance(p, str) and p.strip()] if isinstance(raw_paths, list) else []
    )
    return entities, paths


def _has_symlink_component(path: Path, stop_at: Path) -> bool:
    """Return True if ``path`` or any ancestor up to ``stop_at`` is a symbolic link."""
    try:
        check_not_symlink(path, stop_at=stop_at)
        return False
    except ValueError:
        return True


def _normalize_code_lang(raw_lang: str) -> str:
    cleaned = (raw_lang or "").strip()
    if cleaned.lower() == "c#":
        return "csharp"
    if cleaned.lower() == "f#":
        return "fsharp"
    return cleaned if cleaned and _VALID_LANG_RE.match(cleaned) else "text"


def _match_md_fence_open(stripped: str) -> tuple[str, int, str] | None:
    """Return ``(fence_char, fence_len, raw_lang)`` when ``stripped`` opens a CommonMark fenced code block."""
    opened = match_markdown_fence_open(stripped)
    if opened is None:
        return None
    fence_char, fence_len, info = opened
    lang_tok = info.strip().split(None, 1)[0] if info.strip() else ""
    return fence_char, fence_len, lang_tok


def _emit_fenced_block(out: list[str], buf: list[str], lang: str) -> None:
    max_bt = 0
    for ln in buf:
        for m in re.finditer(r"`+", ln):
            max_bt = max(max_bt, len(m.group(0)))
    fence = "`" * max(3, max_bt + 1)
    if out and out[-1] != "":
        out.append("")
    out.append(f"{fence}{lang}")
    out.extend(buf)
    out.append(fence)
    out.append("")


def _escape_html_segment(seg: str) -> str:
    """Escape raw non-comment HTML-like tags in ``seg`` in strictly O(N) time."""
    if "<" not in seg:
        return seg
    seg_len = len(seg)
    next_gt = -1
    next_lt = -1

    def _sub_tag(match: re.Match[str]) -> str:
        nonlocal next_gt, next_lt
        start = match.start()
        bs = 0
        idx = start - 1
        while idx >= 0 and seg[idx] == "\\":
            bs += 1
            idx -= 1
        if bs % 2 == 1:
            return match.group(0)
        if match.group("special") is not None:
            return f"\\{match.group(0)}"
        after = match.end()
        if after >= seg_len or seg[after].isspace():
            return f"\\{match.group(0)}"
        if next_gt < after and next_gt != seg_len:
            found_gt = seg.find(">", after)
            next_gt = found_gt if found_gt != -1 else seg_len
        if next_lt < after and next_lt != seg_len:
            found_lt = seg.find("<", after)
            next_lt = found_lt if found_lt != -1 else seg_len
        if next_gt < seg_len or next_lt < seg_len:
            return f"\\{match.group(0)}"
        return match.group(0)

    return _NON_COMMENT_HTML_RE.sub(_sub_tag, seg)


def _iter_inline_code_spans(line: str) -> list[tuple[int, int]]:
    """Find CommonMark inline backtick code spans ``(start, end)`` in strictly O(N) time."""
    if "`" not in line:
        return []
    n = len(line)
    runs: list[tuple[int, int, int]] = []
    runs_by_len: dict[int, list[tuple[int, int]]] = {}
    i = 0
    while i < n:
        if line[i] == "`":
            j = i + 1
            while j < n and line[j] == "`":
                j += 1
            k = j - i
            runs.append((i, j, k))
            runs_by_len.setdefault(k, []).append((i, j))
            i = j
        else:
            i += 1

    spans: list[tuple[int, int]] = []
    cursor_by_len: dict[int, int] = {}
    pos = 0
    for r_start, _r_end, k in runs:
        if r_start < pos:
            continue
        bucket = runs_by_len[k]
        c = cursor_by_len.get(k, 0)
        b_len = len(bucket)
        while c < b_len and bucket[c][0] <= r_start:
            c += 1
        cursor_by_len[k] = c
        if c < b_len:
            c_end = bucket[c][1]
            spans.append((r_start, c_end))
            cursor_by_len[k] = c + 1
            pos = c_end
    return spans


def _escape_raw_html_outside_code(line: str) -> str:
    """Backslash-escape raw non-comment HTML-like tags outside inline backtick spans in strictly O(N) time."""
    if "<" not in line:
        return line
    if "`" not in line:
        return _escape_html_segment(line)

    parts: list[str] = []
    pos = 0
    for span_start, span_end in _iter_inline_code_spans(line):
        if span_start > pos:
            parts.append(_escape_html_segment(line[pos:span_start]))
        parts.append(line[span_start:span_end])
        pos = span_end
    if pos < len(line):
        parts.append(_escape_html_segment(line[pos:]))
    return "".join(parts)


def sanitize_memory_markdown_body(raw_text: str) -> str:
    """Normalize agent-supplied prose into strict Eidos Markdown (INV-MARKDOWN-DIALECT-ENFORCEMENT)."""
    lines = (raw_text or "").replace("\r\n", "\n").replace("\r", "\n").splitlines()
    out: list[str] = []
    in_list = False
    idx = 0
    total = len(lines)

    while idx < total:
        line = lines[idx]
        stripped = line.strip()

        # 1. Markdown fenced code blocks (``` or ~~~) — normalize fence length & language, auto-close at EOF
        fence_open = _match_md_fence_open(stripped)
        if fence_open is not None:
            in_list = False
            fence_char, fence_len, raw_lang = fence_open
            lang = _normalize_code_lang(raw_lang)
            close_re = re.compile(rf"^{re.escape(fence_char)}{{{fence_len},}}\s*$")
            buf: list[str] = []
            idx += 1
            while idx < total:
                inner = lines[idx]
                if close_re.match(inner.strip()):
                    idx += 1
                    break
                buf.append(inner)
                idx += 1
            _emit_fenced_block(out, buf, lang)
            continue

        # 2. Standalone horizontal rules / Setext underline traps (---, ----, ===, ''')
        if _HR_OR_SETEXT_RE.match(stripped):
            in_list = False
            if out and out[-1] != "":
                out.append("")
            out.append("---")
            out.append("")
            idx += 1
            continue

        # 3. Markdown headings inside memory sections -> bold sub-label so H2 structure stays clean
        m_h = _MD_HEADING_RE.match(stripped)
        if m_h:
            in_list = False
            if out and out[-1] != "":
                out.append("")
            out.append(f"**{_escape_raw_html_outside_code(m_h.group(1).strip())}**")
            out.append("")
            idx += 1
            continue

        # 5. Bullet lists (-, *, +) clamped to max 2-space indent to avoid indented code blocks
        m_bul = _BULLET_RE.match(line)
        if m_bul:
            indent_len = len(m_bul.group(1).replace("\t", "  "))
            nested = in_list and indent_len >= 2
            prefix = "  - " if nested else "- "
            if not in_list and out and out[-1] != "":
                out.append("")
            out.append(f"{prefix}{_escape_raw_html_outside_code(m_bul.group(3).strip())}")
            in_list = True
            idx += 1
            continue

        # 6. Ordered lists
        m_ord = _ORDERED_LIST_RE.match(line)
        if m_ord:
            if not in_list and out and out[-1] != "":
                out.append("")
            out.append(f"1. {_escape_raw_html_outside_code(m_ord.group(2).strip())}")
            in_list = True
            idx += 1
            continue

        # 7. Blank lines or plain paragraphs (strip 4+ space indent outside lists so no indented code block forms)
        if not stripped:
            in_list = False
            if out and out[-1] != "":
                out.append("")
            idx += 1
            continue

        clean_line = stripped if (not in_list and (line.startswith("\t") or line.startswith("    "))) else line
        in_list = False
        out.append(_escape_raw_html_outside_code(clean_line))
        idx += 1

    return neutralize_inline_tilde_spans("\n".join(out).strip())


def _truncate_word_boundary(text: str, max_len: int = _SUMMARY_MAX_LEN) -> str:
    """Collapse whitespace and cleanly truncate ``text`` on word boundaries to ``<= max_len`` chars."""
    collapsed = " ".join((text or "").split()).strip()
    if len(collapsed) <= max_len:
        return collapsed
    budget = max(1, max_len - 3)
    cut = collapsed[: budget + 1].rfind(" ")
    prefix = collapsed[:cut].rstrip(" ,;:-") if cut >= max(1, budget // 2) else collapsed[:budget].rstrip()
    return f"{prefix}..."


def _first_sentence(text: str) -> str:
    """Return the first sentence of ``text`` without splitting inside parentheses or on common abbreviations."""
    paren_depth = 0
    n = len(text)
    for idx, ch in enumerate(text):
        if ch == "(":
            paren_depth += 1
        elif ch == ")" and paren_depth > 0:
            paren_depth -= 1
        elif ch in ".!?" and paren_depth == 0 and idx + 1 < n and text[idx + 1].isspace():
            prefix = text[: idx + 1]
            if ch == "." and _ABBREV_END_RE.search(prefix):
                continue
            return prefix.strip()
    return text.strip()


def _derive_memory_summary(title: str, guidance: str) -> str:
    """Deterministically derive a concise single-line summary (<= 220 chars) from guidance or title."""
    cleaned = strip_markdown_fenced_blocks(
        strip_markdown_comments((guidance or "").replace("\r\n", "\n").replace("\r", "\n"))
    )
    for raw_line in cleaned.splitlines():
        stripped = raw_line.strip()
        if _match_md_fence_open(stripped) is not None:
            break
        if not stripped or _HR_OR_SETEXT_RE.match(stripped):
            continue

        candidate = stripped.lstrip(">").strip()
        if re.fullmatch(r"\[!(?:NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]", candidate, re.IGNORECASE):
            continue
        m_h = _MD_HEADING_RE.match(candidate)
        if m_h:
            candidate = m_h.group(1).strip()
        else:
            m_bul = _BULLET_RE.match(candidate)
            if m_bul:
                candidate = m_bul.group(3).strip()
            else:
                m_ord = _ORDERED_LIST_RE.match(candidate)
                if m_ord:
                    candidate = m_ord.group(2).strip()

        candidate = " ".join(candidate.split()).strip()
        if any(ch.isalnum() for ch in candidate):
            first_sent = _first_sentence(candidate)
            return _truncate_word_boundary(first_sent or candidate, _SUMMARY_MAX_LEN)

    return _truncate_word_boundary(title, _SUMMARY_MAX_LEN)


def _extract_raw_memory_sections(body: str) -> tuple[str, str, str, str, list[tuple[str, str]]]:
    """Losslessly extract ``(preamble, guidance, why, why_heading, extra_sections)`` ignoring headings in code blocks."""
    scanned, _has_h2 = scan_markdown_h2_sections(body)
    preamble = ""
    h2_items = scanned
    if scanned and scanned[0][0] == "":
        preamble = scanned[0][1]
        h2_items = scanned[1:]
    guidance_raw = ""
    why_raw = ""
    why_heading = "Why"
    extra: list[tuple[str, str]] = []
    for heading_orig, content in h2_items:
        heading_low = heading_orig.lower()
        if heading_low == "guidance" and not guidance_raw:
            guidance_raw = content
        elif heading_low in ("why", "rationale", "context") and not why_raw:
            why_raw = content
            why_heading = heading_orig
        elif content:
            extra.append((heading_orig, content))
    return preamble, guidance_raw, why_raw, why_heading, extra


def _render_memory_body_from_sections(
    title: str,
    guidance: str,
    why: str,
    extra_sections: list[tuple[str, str]] | None = None,
    *,
    preamble: str = "",
    why_heading: str = "Why",
) -> str:
    safe_title = _escape_raw_html_outside_code(" ".join((title or "").split()).strip())
    parts = [f"# Memory: {safe_title}"]
    clean_preamble = (preamble or "").strip()
    clean_guidance = (guidance or "").strip()
    clean_why = (why or "").strip()
    if clean_preamble:
        parts.append(f"\n{clean_preamble}")
    if clean_guidance:
        parts.append(f"\n## Guidance\n\n{clean_guidance}")
    if clean_why:
        safe_why_heading = _escape_raw_html_outside_code(why_heading.strip() or "Why")
        parts.append(f"\n## {safe_why_heading}\n\n{clean_why}")
    for heading, content in extra_sections or ():
        if heading.strip() and content.strip():
            safe_heading = _escape_raw_html_outside_code(heading.strip())
            parts.append(f"\n## {safe_heading}\n\n{content.strip()}")
    return "\n".join(parts).rstrip() + "\n"


def _render_memory_body(title: str, guidance: str, why: str) -> str:
    clean_guidance = sanitize_memory_markdown_body(guidance)
    clean_why = sanitize_memory_markdown_body(why)
    return _render_memory_body_from_sections(title, clean_guidance, clean_why)


def _normalize_memory_path(raw: str) -> str:
    return normalize_rel_path(raw, strip_leading_slash=False, strip_trailing_slash=False)


def _iter_memory_files(eidos_dir: Path, *, include_archived: bool = True) -> list[tuple[Path, bool]]:
    mem_dir, arch_dir = _memory_dirs(eidos_dir)
    found: list[tuple[Path, bool]] = []
    if mem_dir.is_symlink() or not mem_dir.is_dir():
        return found
    mem_root = mem_dir.resolve()
    for p in sorted(mem_dir.glob("*.md")):
        if p.is_symlink() or not p.is_file():
            continue
        if p.name.startswith("_") or p.name.lower() == "readme.md":
            continue
        if not p.resolve().is_relative_to(mem_root):
            continue
        found.append((p, False))
    if include_archived and arch_dir.is_dir() and not arch_dir.is_symlink():
        arch_root = arch_dir.resolve()
        if arch_root.is_relative_to(mem_root):
            for p in sorted(arch_dir.glob("*.md")):
                if p.is_symlink() or not p.is_file():
                    continue
                if p.name.startswith("_") or p.name.lower() == "readme.md":
                    continue
                if not p.resolve().is_relative_to(arch_root):
                    continue
                found.append((p, True))
    return found


def _sync_index_silently(eidos_dir: Path) -> Any:
    repo_root = _resolve_repo_root(eidos_dir)
    idx = get_architectural_index(repo_root=repo_root, eidos_dir=eidos_dir)
    idx.sync(force=False)
    return idx


def _validate_memory_fields(
    *,
    title: str | None = None,
    category: str | None = None,
    summary: str | None = None,
    status: str | None = None,
    status_label: str = "status",
) -> tuple[str | None, str | None, str | None, str | None]:
    """Validate optional memory scalar fields, returning normalized ``(title, category, summary, status)``."""
    norm_title: str | None = None
    if title is not None:
        norm_title = " ".join(title.split()).strip()
        if not norm_title:
            raise ValueError("Memory --title cannot be empty.")

    norm_cat: str | None = None
    if category is not None:
        norm_cat = category.strip().lower()
        if norm_cat == "user":
            raise ValueError(
                "Category 'user' is excluded from Git-tracked eidos/memory/. "
                "Keep personal developer preferences in client-native memory; use feedback, project, or reference for shared team knowledge."
            )
        if norm_cat not in VALID_MEMORY_CATEGORIES:
            raise ValueError(f"Invalid category '{category}'. Expected one of: {', '.join(VALID_MEMORY_CATEGORIES)}.")

    norm_summary: str | None = None
    if summary is not None:
        norm_summary = " ".join(summary.split()).strip()
        if not norm_summary:
            raise ValueError("Memory --summary cannot be empty.")
        if len(norm_summary) > _SUMMARY_MAX_LEN:
            raise ValueError(
                f"Memory --summary exceeds {_SUMMARY_MAX_LEN} characters ({len(norm_summary)} chars); keep summaries concise."
            )

    norm_status: str | None = None
    if status is not None:
        norm_status = status.strip().lower()
        if norm_status not in ("active", "draft"):
            raise ValueError(f"Invalid {status_label} '{status}'. Expected 'active' or 'draft'.")

    return norm_title, norm_cat, norm_summary, norm_status


def _persist_validated_memory_doc(
    eidos_dir: Path,
    target_file: Path,
    fm: dict[str, Any],
    body: str,
    *,
    doc_id: str,
    error_prefix: str,
    unlink_source: Path | None = None,
) -> tuple[Any, Path, str]:
    """Schema-validate, write ``target_file``, optionally unlink ``unlink_source``, sync index, and return ``(idx, repo_root, rel_path)``."""
    _check_memory_write_dirs_not_symlink(eidos_dir)
    check_not_symlink(target_file, root=eidos_dir, error_cls=ValueError)
    raw_eidos_abs = eidos_dir if eidos_dir.is_absolute() else (Path.cwd() / eidos_dir)
    norm_eidos_abs = Path(os.path.normpath(str(raw_eidos_abs)))
    raw_target_abs = target_file if target_file.is_absolute() else (Path.cwd() / target_file)
    norm_target_abs = Path(os.path.normpath(str(raw_target_abs)))
    if norm_target_abs != raw_target_abs or norm_eidos_abs != raw_eidos_abs:
        check_not_symlink(norm_target_abs, root=norm_eidos_abs, error_cls=ValueError)
    doc = SpecDocument(
        file_path=target_file,
        frontmatter=fm,
        body=body,
        doc_type="agent/memory",
        doc_id=doc_id,
    )
    errors = SpecValidator().validate_document(doc, root_dir=eidos_dir)
    if errors:
        raise ValueError(f"{error_prefix}: {'; '.join(errors)}")

    safe_write_text(
        target_file,
        dump_spec_document(fm, body),
        root=eidos_dir,
        error_cls=ValueError,
    )
    if unlink_source is not None and unlink_source.resolve() != target_file.resolve() and unlink_source.exists():
        safe_unlink(unlink_source, root=eidos_dir, missing_ok=True, error_cls=ValueError)

    idx = _sync_index_silently(eidos_dir)
    repo_root = _resolve_repo_root(eidos_dir)
    try:
        rel_path = target_file.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        rel_path = target_file.as_posix()
    return idx, repo_root, rel_path
