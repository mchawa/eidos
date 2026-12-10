"""AsciiDoc sanitization, summary derivation, field validation, and persistence helpers (CMP-MEMORY-ENGINE)."""

from __future__ import annotations

import os
import re
import secrets
from datetime import date
from pathlib import Path
from typing import Any

from eidos.core.index.graph_index import get_architectural_index
from eidos.core.spec.models import SpecDocument
from eidos.core.spec.parser import dump_spec_document, scan_asciidoc_h2_sections
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.project import (
    _safe_resolve_or_none,
    atomic_write_bytes,
    check_not_symlink,
    find_repo_root,
    normalize_rel_path,
)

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

_MD_FENCE_RE = re.compile(r"^(`{3,}|~{3,})\s*([^\s`~]*)(.*)$")
_PREPROC_RE = re.compile(r"^(\s*)(include|ifdef|ifndef|ifeval|endif)::", re.IGNORECASE)
_MD_HEADING_RE = re.compile(r"^#{1,6}\s+(.+)$")
_ADOC_HEADING_RE = re.compile(r"^={1,6}\s+(.+)$")
_BULLET_RE = re.compile(r"^(\s*)([-*])\s+(.+)$")
_ORDERED_LIST_RE = re.compile(r"^\s*\d+\.\s+(.+)$")
_CALLOUT_LINE_RE = re.compile(r"^<(\d+)>\s+(.*)$")
_VALID_LANG_RE = re.compile(r"^[A-Za-z0-9_+-]+$")
_ADOC_DELIM_RE = re.compile(r"^(?:={4,}|\|={3,}|\+{4,}|/{4,}|\*{4,}|_{4,}|\.{4,}|--)$")
_DASH_RUN_RE = re.compile(r"^-{4,}$")
_DOT_RUN_RE = re.compile(r"^\.{4,}$")


_SUMMARY_MAX_LEN = 220
_ADOC_ATTR_BLOCK_RE = re.compile(r"^\[[^\]\n]+\]$")
_ADOC_BULLET_PREFIX_RE = re.compile(r"^\s*(?:\*{1,5}|[-+])\s+(.+)$")
_ADOC_ORD_PREFIX_RE = re.compile(r"^\s*(?:\.{1,5}|\d+\.)\s+(.+)$")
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
    import contextlib
    import tempfile

    raw_abs = eidos_dir if eidos_dir.is_absolute() else (Path.cwd() / eidos_dir)
    norm_abs = Path(os.path.normpath(str(raw_abs)))
    if eidos_dir.is_symlink() or raw_abs.is_symlink() or norm_abs.is_symlink():
        raise ValueError(f"Specifications directory '{eidos_dir}' cannot be a symbolic link.")

    stop_ancestors: set[Path] = set()
    cwd_res = _safe_resolve_or_none(Path.cwd())
    host_bases: list[Path] = [Path(tempfile.gettempdir()), Path.cwd()]
    with contextlib.suppress(OSError, RuntimeError):
        host_bases.append(Path.home())
    for base in host_bases:
        stop_ancestors.add(base)
        stop_ancestors.add(Path(os.path.normpath(str(base))))
        resolved_base = _safe_resolve_or_none(base)
        if resolved_base is not None:
            stop_ancestors.add(resolved_base)
    pwd_env = os.environ.get("PWD")
    if pwd_env and cwd_res is not None:
        pwd_p = Path(pwd_env)
        if _safe_resolve_or_none(pwd_p) == cwd_res:
            stop_ancestors.add(pwd_p)
            stop_ancestors.add(Path(os.path.normpath(str(pwd_p))))

    def _is_stop_ancestor(anc: Path) -> bool:
        if anc in stop_ancestors or anc.absolute() in stop_ancestors:
            return True
        return anc.is_absolute() and anc.parent == Path(anc.anchor) and anc.name in ("tmp", "var", "etc")

    def _check_parents(target_path: Path) -> None:
        for anc in target_path.parents:
            if _is_stop_ancestor(anc):
                break
            if anc.is_symlink():
                raise ValueError(f"Parent directory '{anc}' of '{eidos_dir}' cannot be a symbolic link (symlink).")
            if (anc / ".git").exists():
                break

    # Validate both uncollapsed raw_abs (catching sym_dir/../real_eidos) and collapsed norm_abs
    # (catching nonexist/../sym_dir/eidos and nonexist/../eidos).
    _check_parents(raw_abs)
    if norm_abs != raw_abs:
        _check_parents(norm_abs)

    # Also walk uncollapsed lexical segments below the deepest host/.git stop ancestor to catch
    # chained traversals such as nonexist/../sym_dir/../real_eidos before mkdir creates nonexist/.
    raw_parts = raw_abs.parts
    if raw_parts:
        anchor = raw_abs.anchor
        cur = Path(anchor) if anchor else Path(".")
        start_idx = 1 if anchor else 0
        deepest_stop_idx = start_idx - 1
        deepest_stop_path = cur
        found_git_stop = False
        for idx in range(start_idx, len(raw_parts)):
            part = raw_parts[idx]
            if part == "..":
                break
            if part in ("", "."):
                continue
            cur = cur / part
            is_sym = False
            with contextlib.suppress(OSError):
                is_sym = cur.is_symlink()
            if _is_stop_ancestor(cur):
                deepest_stop_idx = idx
                deepest_stop_path = cur
                found_git_stop = False
            elif not is_sym and not found_git_stop and norm_abs.is_relative_to(cur) and (cur / ".git").exists():
                deepest_stop_idx = idx
                deepest_stop_path = cur
                found_git_stop = True

        walk_cur = deepest_stop_path
        for part in raw_parts[deepest_stop_idx + 1 :]:
            if part in ("", "."):
                continue
            if part == "..":
                walk_cur = walk_cur.parent
                continue
            walk_cur = walk_cur / part
            if _is_stop_ancestor(walk_cur):
                continue
            if walk_cur.is_symlink():
                raise ValueError(f"Parent directory '{walk_cur}' of '{eidos_dir}' cannot be a symbolic link (symlink).")

    if _safe_resolve_or_none(eidos_dir) is None or _safe_resolve_or_none(norm_abs) is None:
        raise ValueError(f"Specifications directory '{eidos_dir}' cannot be resolved safely.")
    for root_cand in dict.fromkeys((eidos_dir, raw_abs, norm_abs)):
        mem_dir, arch_dir = _memory_dirs(root_cand)
        check_not_symlink(mem_dir, root=root_cand, error_cls=ValueError)
        check_not_symlink(arch_dir, root=root_cand, error_cls=ValueError)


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
    """Generate a collision-resistant ``(MEM-<SLUG>-<4HEX>, mem-<slug>-<4hex>.adoc)`` pair."""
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
                existing_names.update(p.name.lower() for p in d.glob("*.adoc"))

    for _ in range(64):
        suffix = secrets.token_hex(2)
        filename = f"mem-{slug}-{suffix}.adoc"
        if filename.lower() not in existing_names:
            return f"MEM-{slug.upper()}-{suffix.upper()}", filename
    suffix = secrets.token_hex(3)
    return f"MEM-{slug.upper()}-{suffix.upper()}", f"mem-{slug}-{suffix}.adoc"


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


def _escape_code_line(line: str) -> str:
    if _PREPROC_RE.match(line):
        return f"\\{line}"
    return line


def _match_md_fence_open(stripped: str) -> tuple[str, int, str] | None:
    """Return ``(fence_char, fence_len, raw_lang)`` when ``stripped`` opens a CommonMark fenced code block."""
    m_fence = _MD_FENCE_RE.match(stripped)
    if not m_fence:
        return None
    fence_token = m_fence.group(1)
    fence_char = fence_token[0]
    fence_len = len(fence_token)
    rest = stripped[fence_len:]
    # CommonMark §4.5: backtick fence info strings cannot contain backticks; also reject inline ~~~...~~~ spans.
    if fence_char == "`" and "`" in rest:
        return None
    if fence_char == "~" and ("~" * fence_len) in rest:
        return None
    return fence_char, fence_len, m_fence.group(2)


def sanitize_memory_asciidoc_body(raw_text: str) -> str:
    """Normalize agent-supplied Markdown or AsciiDoc prose into zero-warning AsciiDoc (INV-ASCIIDOC-ZERO-WARNING-HYGIENE)."""
    lines = (raw_text or "").replace("\r\n", "\n").replace("\r", "\n").splitlines()
    out: list[str] = []
    prev_list_depth = 0
    idx = 0
    total = len(lines)

    while idx < total:
        line = lines[idx]
        stripped = line.strip()

        # 1. Markdown fenced code blocks (``` or ~~~ with optional trailing info/metadata)
        fence_open = _match_md_fence_open(stripped)
        if fence_open is not None:
            prev_list_depth = 0
            fence_char, fence_len, raw_lang = fence_open
            lang = _normalize_code_lang(raw_lang)
            close_re = re.compile(rf"^{re.escape(fence_char)}{{{fence_len},}}\s*$")
            buf: list[str] = []
            max_dash = 0
            idx += 1
            while idx < total:
                inner = lines[idx]
                if close_re.match(inner.strip()):
                    idx += 1
                    break
                escaped = _escape_code_line(inner)
                buf.append(escaped)
                if _DASH_RUN_RE.match(escaped.strip()):
                    max_dash = max(max_dash, len(escaped.strip()))
                idx += 1
            delim = "-" * max(4, max_dash + 1)
            if out and out[-1] != "":
                out.append("")
            out.append(f"[source,{lang}]")
            out.append(delim)
            out.extend(buf)
            out.append(delim)
            out.append("")
            continue

        # 2. Native AsciiDoc listing blocks (exact-length ---- / ----- pairing)
        if _DASH_RUN_RE.match(stripped):
            prev_list_depth = 0
            delim_len = len(stripped)
            close_idx: int | None = None
            for scan in range(idx + 1, total):
                if lines[scan].strip() == stripped:
                    close_idx = scan
                    break
            if close_idx is not None:
                inner_lines = [_escape_code_line(lines[k]) for k in range(idx + 1, close_idx)]
                out.append(stripped)
                out.extend(inner_lines)
                out.append(stripped)
                if close_idx + 1 < total and lines[close_idx + 1].strip():
                    out.append("")
                idx = close_idx + 1
                continue
            # Standalone ---- / Setext underline (no closing delimiter) -> safe horizontal rule
            if out and out[-1] != "":
                out.append("")
            if delim_len >= 4:
                out.append("'''")
                out.append("")
            idx += 1
            continue

        # 2b. Native AsciiDoc literal blocks (exact-length .... / ..... pairing)
        if _DOT_RUN_RE.match(stripped):
            prev_list_depth = 0
            close_idx = None
            for scan in range(idx + 1, total):
                if lines[scan].strip() == stripped:
                    close_idx = scan
                    break
            if close_idx is not None:
                inner_lines = [_escape_code_line(lines[k]) for k in range(idx + 1, close_idx)]
                out.append(stripped)
                out.extend(inner_lines)
                out.append(stripped)
                if close_idx + 1 < total and lines[close_idx + 1].strip():
                    out.append("")
                idx = close_idx + 1
                continue
            # Standalone unpaired .... -> neutralize as inline literal code span so it cannot open a literal block
            out.append(f"`{stripped}`")
            idx += 1
            continue

        # 3. Preprocessor directives (include::, ifdef::, ifndef::, ifeval::, endif::)
        if _PREPROC_RE.match(line):
            prev_list_depth = 0
            out.append(f"`{stripped}`")
            idx += 1
            continue

        # 4. AsciiDoc delimited block markers & Setext === underlines
        if _ADOC_DELIM_RE.match(stripped):
            prev_list_depth = 0
            close_idx = None
            if stripped in ("====", "****", "____", "////"):
                for scan in range(idx + 1, total):
                    if lines[scan].strip() == stripped:
                        close_idx = scan
                        break
            if close_idx is not None:
                out.append(stripped)
                for k in range(idx + 1, close_idx):
                    inner_k = lines[k]
                    out.append(f"`{inner_k.strip()}`" if _PREPROC_RE.match(inner_k) else inner_k)
                out.append(stripped)
                out.append("")
                idx = close_idx + 1
                continue
            if re.fullmatch(r"={4,}", stripped):
                if out and out[-1] != "":
                    out.append("")
                out.append("'''")
                out.append("")
                idx += 1
                continue
            out.append(f"`{stripped}`")
            idx += 1
            continue

        if stripped == "---":
            prev_list_depth = 0
            if out and out[-1] != "":
                out.append("")
            out.append("'''")
            out.append("")
            idx += 1
            continue

        m_md_h = _MD_HEADING_RE.match(stripped)
        if m_md_h:
            prev_list_depth = 0
            if out and out[-1] != "":
                out.append("")
            out.append(f"*{m_md_h.group(1).strip()}*")
            out.append("")
            idx += 1
            continue

        m_adoc_h = _ADOC_HEADING_RE.match(stripped)
        if m_adoc_h:
            prev_list_depth = 0
            if out and out[-1] != "":
                out.append("")
            out.append(f"*{m_adoc_h.group(1).strip()}*")
            out.append("")
            idx += 1
            continue

        m_list = _BULLET_RE.match(line)
        if m_list:
            indent_len = len(m_list.group(1).replace("\t", "  "))
            desired_depth = min(3, (indent_len // 2) + 1)
            depth = min(desired_depth, prev_list_depth + 1) if prev_list_depth > 0 else 1
            if prev_list_depth == 0 and out and out[-1] != "":
                out.append("")
            out.append(f"{'*' * depth} {m_list.group(3).strip()}")
            prev_list_depth = depth
            idx += 1
            continue

        m_ord = _ORDERED_LIST_RE.match(line)
        if m_ord:
            if prev_list_depth == 0 and out and out[-1] != "":
                out.append("")
            out.append(f". {m_ord.group(1).strip()}")
            prev_list_depth = 1
            idx += 1
            continue

        m_callout = _CALLOUT_LINE_RE.match(stripped)
        if m_callout:
            prev_list_depth = 0
            out.append(f"\\<{m_callout.group(1)}> {m_callout.group(2)}")
            idx += 1
            continue

        if stripped:
            prev_list_depth = 0
        out.append(line)
        idx += 1

    return "\n".join(out).strip()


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
    lines = (guidance or "").replace("\r\n", "\n").replace("\r", "\n").splitlines()
    total = len(lines)
    in_fence_char: str | None = None
    in_fence_len = 0
    in_adoc_delim: str | None = None

    for idx, raw_line in enumerate(lines):
        stripped = raw_line.strip()
        if in_fence_char is not None:
            if re.fullmatch(rf"{re.escape(in_fence_char)}{{{in_fence_len},}}", stripped):
                in_fence_char = None
            continue
        if in_adoc_delim is not None:
            if stripped == in_adoc_delim:
                in_adoc_delim = None
            continue
        if not stripped:
            continue
        fence_open = _match_md_fence_open(stripped)
        if fence_open is not None:
            in_fence_char, in_fence_len, _raw_lang = fence_open
            continue
        if (
            _DASH_RUN_RE.match(stripped)
            or _DOT_RUN_RE.match(stripped)
            or stripped in ("====", "****", "____", "////", "++++")
        ):
            if any(lines[scan].strip() == stripped for scan in range(idx + 1, total)):
                in_adoc_delim = stripped
            continue
        if (
            stripped in ("---", "'''")
            or stripped.startswith("//")
            or _ADOC_ATTR_BLOCK_RE.match(stripped)
            or _PREPROC_RE.match(raw_line)
        ):
            continue

        candidate = stripped
        m_md_h = _MD_HEADING_RE.match(candidate)
        if m_md_h:
            candidate = m_md_h.group(1).strip()
        else:
            m_adoc_h = _ADOC_HEADING_RE.match(candidate)
            if m_adoc_h:
                candidate = m_adoc_h.group(1).strip()
            else:
                m_bul = _ADOC_BULLET_PREFIX_RE.match(raw_line)
                if m_bul:
                    candidate = m_bul.group(1).strip()
                else:
                    m_ord = _ADOC_ORD_PREFIX_RE.match(raw_line)
                    if m_ord:
                        candidate = m_ord.group(1).strip()

        candidate = " ".join(candidate.split()).strip()
        if any(ch.isalnum() for ch in candidate):
            first_sent = _first_sentence(candidate)
            return _truncate_word_boundary(first_sent or candidate, _SUMMARY_MAX_LEN)

    return _truncate_word_boundary(title, _SUMMARY_MAX_LEN)


def _extract_raw_memory_sections(body: str) -> tuple[str, str, str, str, list[tuple[str, str]]]:
    """Losslessly extract ``(preamble, guidance, why, why_heading, extra_sections)`` ignoring headings in code blocks."""
    scanned, _has_h2 = scan_asciidoc_h2_sections(body)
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
    safe_title = " ".join((title or "").split()).strip()
    parts = [f"= Memory: {safe_title}", ":toc: left"]
    clean_preamble = (preamble or "").strip()
    clean_guidance = (guidance or "").strip()
    clean_why = (why or "").strip()
    if clean_preamble:
        parts.append(f"\n{clean_preamble}")
    if clean_guidance:
        parts.append(f"\n== Guidance\n\n{clean_guidance}")
    if clean_why:
        parts.append(f"\n== {why_heading.strip() or 'Why'}\n\n{clean_why}")
    for heading, content in extra_sections or ():
        if heading.strip() and content.strip():
            parts.append(f"\n== {heading.strip()}\n\n{content.strip()}")
    return "\n".join(parts).rstrip() + "\n"


def _render_memory_body(title: str, guidance: str, why: str) -> str:
    clean_guidance = sanitize_memory_asciidoc_body(guidance)
    clean_why = sanitize_memory_asciidoc_body(why)
    return _render_memory_body_from_sections(title, clean_guidance, clean_why)


def _normalize_memory_path(raw: str) -> str:
    return normalize_rel_path(raw, strip_leading_slash=False, strip_trailing_slash=False)


def _iter_memory_files(eidos_dir: Path, *, include_archived: bool = True) -> list[tuple[Path, bool]]:
    mem_dir, arch_dir = _memory_dirs(eidos_dir)
    found: list[tuple[Path, bool]] = []
    if mem_dir.is_symlink() or not mem_dir.is_dir():
        return found
    mem_root = mem_dir.resolve()
    for p in sorted(mem_dir.glob("*.adoc")):
        if p.is_symlink() or not p.is_file():
            continue
        if p.name.startswith("_") or p.name.lower() == "readme.adoc":
            continue
        if not p.resolve().is_relative_to(mem_root):
            continue
        found.append((p, False))
    if include_archived and arch_dir.is_dir() and not arch_dir.is_symlink():
        arch_root = arch_dir.resolve()
        if arch_root.is_relative_to(mem_root):
            for p in sorted(arch_dir.glob("*.adoc")):
                if p.is_symlink() or not p.is_file():
                    continue
                if p.name.startswith("_") or p.name.lower() == "readme.adoc":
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

    atomic_write_bytes(
        target_file,
        dump_spec_document(fm, body).encode("utf-8"),
        root=eidos_dir,
        error_cls=ValueError,
    )
    if unlink_source is not None and unlink_source.resolve() != target_file.resolve() and unlink_source.exists():
        unlink_source.unlink()

    idx = _sync_index_silently(eidos_dir)
    repo_root = _resolve_repo_root(eidos_dir)
    try:
        rel_path = target_file.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        rel_path = target_file.as_posix()
    return idx, repo_root, rel_path
