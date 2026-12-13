"""Shared low-level helpers for the lifecycle components: spec lookup, ID normalization, YAML frontmatter
surgery, and catalog indexes. This module sits at the bottom of the core import graph (DLT-2026-038)."""

from __future__ import annotations

import contextlib
import re
from collections.abc import Collection
from pathlib import Path
from typing import Any

import orjson

from eidos.core.index.graph.storage import get_cached_spec_document
from eidos.core.spec.models import DOC_TYPE_TO_PREFIX, VALID_SPEC_TYPES
from eidos.core.spec.parser import (
    YamlError,
    dump_spec_document,
    extract_frontmatter,
    parse_spec_file,
    safe_load_yaml,
    split_frontmatter_and_body,
    split_yaml_inline_comment,
)
from eidos.core.workspace.project import _safe_is_file, _safe_resolve_or_none
from eidos.core.workspace.safe_fs import safe_mkdir, safe_unlink


def normalize_id(doc_type_key: str, raw_id: str) -> str:
    """Ensure document ID follows standard prefix conventions."""
    cleaned = raw_id.strip().upper().replace(" ", "-")
    canonical_type = VALID_SPEC_TYPES.get(doc_type_key.lower())
    pfx = DOC_TYPE_TO_PREFIX.get(canonical_type or "")
    if pfx and not cleaned.startswith(pfx):
        cleaned = f"{pfx}{cleaned}"
    return cleaned


def _render_spec(frontmatter: dict[str, Any], body: str) -> str:
    """Serialize a frontmatter dict with yaml.safe_dump and wrap it with an AsciiDoc body (DLT-2026-032)."""
    return dump_spec_document(frontmatter, body)


def _split_raw_frontmatter(raw_content: str) -> tuple[str, str] | None:
    """Split a spec document into (raw_frontmatter_lines, body_text) without re-serializing YAML."""
    raw_yaml, body = split_frontmatter_and_body(raw_content)
    if raw_yaml is None:
        return None
    return raw_yaml, body


_YAML_KEYWORD_SCALARS: frozenset[str] = frozenset(
    {"true", "false", "null", "~", "yes", "no", "on", "off", "y", "n", ".inf", "-.inf", "+.inf", ".nan"}
)


def _is_single_quoted_yaml_token(val: str) -> bool:
    """Return True when ``val`` is a single complete single- or double-quoted YAML scalar with no trailing tokens."""
    n = len(val)
    if n < 2 or "\n" in val or "\r" in val:
        return False
    quote = val[0]
    if quote not in ('"', "'") or val[-1] != quote:
        return False
    i = 1
    while i < n:
        ch = val[i]
        if quote == '"':
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                return i == n - 1
        elif ch == "'":
            if i + 1 < n and val[i + 1] == "'":
                i += 2
                continue
            return i == n - 1
        i += 1
    return False


def _format_yaml_scalar_value(value: str) -> str:
    """Safely format a scalar string for in-place single-line YAML insertion without corrupting frontmatter."""
    val = str(value)
    if _is_single_quoted_yaml_token(val):
        try:
            loaded = safe_load_yaml(val)
            if isinstance(loaded, (str, int, float, bool)):
                return val
        except YamlError:
            pass
    needs_quoting = (
        not val
        or val != val.strip()
        or val.lower() in _YAML_KEYWORD_SCALARS
        or val.startswith(("- ", "? "))
        or any(
            ch in val
            for ch in (":", "#", "\n", "\r", '"', "'", "{", "}", "[", "]", "&", "*", "!", "|", ">", "%", "@", "`", ",")
        )
    )
    if not needs_quoting:
        try:
            parsed_scalar = safe_load_yaml(val)
            if not isinstance(parsed_scalar, str) or parsed_scalar != val:
                needs_quoting = True
        except YamlError:
            needs_quoting = True
    if needs_quoting:
        return orjson.dumps(val).decode("utf-8")
    return val


_split_yaml_inline_comment = split_yaml_inline_comment


_YAML_BLOCK_ITEM_OR_KEY_RE = re.compile(
    r"^(?:[-?](?:[ \t]|$)|(?:[A-Za-z0-9_.-]+|'(?:''|[^'])*'|\"(?:\\.|[^\"\\])*\")[ \t]*:(?:[ \t]|$))"
)


def _advance_yaml_line_state(
    line: str,
    in_single: bool,
    in_double: bool,
    flow_depth: int,
    block_scalar_indent: int | None,
    plain_scalar_indent: int | None = None,
) -> tuple[bool, bool, int, int | None, int | None]:
    """Advance top-level YAML scalar/flow parser state across a single line (respecting node-start boundaries)."""
    stripped = line.strip()
    indent = len(line) - len(line.lstrip(" \t"))
    if block_scalar_indent is not None:
        if not stripped or indent > block_scalar_indent:
            return in_single, in_double, flow_depth, block_scalar_indent, None
        block_scalar_indent = None
    if plain_scalar_indent is not None and stripped and indent <= plain_scalar_indent:
        plain_scalar_indent = None

    if not stripped and not in_single and not in_double and flow_depth == 0:
        return in_single, in_double, flow_depth, block_scalar_indent, plain_scalar_indent

    is_plain_continuation = (
        not in_single
        and not in_double
        and flow_depth == 0
        and indent > 0
        and plain_scalar_indent is not None
        and indent > plain_scalar_indent
        and not _YAML_BLOCK_ITEM_OR_KEY_RE.match(stripped)
    )

    n_chars = len(line)
    idx = 0
    started_unquoted = not in_single and not in_double
    unquoted_tail_chars: list[str] = []
    at_node_start = not in_single and not in_double and not is_plain_continuation
    in_plain_scalar = is_plain_continuation
    prev_closed_quote = False
    while idx < n_chars:
        ch = line[idx]
        if in_single:
            if ch == "'":
                if idx + 1 < n_chars and line[idx + 1] == "'":
                    idx += 2
                    continue
                in_single = False
                prev_closed_quote = True
            idx += 1
            continue
        if in_double:
            if ch == "\\":
                idx += 2
                continue
            if ch == '"':
                in_double = False
                prev_closed_quote = True
            idx += 1
            continue
        if ch == "#" and (idx == 0 or line[idx - 1] in (" ", "\t")):
            break

        if at_node_start:
            if ch in (" ", "\t"):
                unquoted_tail_chars.append(ch)
                idx += 1
                continue
            if ch in ("-", "?") and (idx + 1 == n_chars or line[idx + 1] in (" ", "\t")) and flow_depth == 0:
                unquoted_tail_chars.append(ch)
                idx += 1
                continue
            if ch in ("&", "!"):
                start_prop = idx
                idx += 1
                while idx < n_chars and line[idx] not in (" ", "\t", ",", "]", "}"):
                    idx += 1
                unquoted_tail_chars.append(line[start_prop:idx])
                continue
            if ch == "'":
                in_single = True
                at_node_start = False
                in_plain_scalar = False
                prev_closed_quote = False
                unquoted_tail_chars.clear()
                idx += 1
                continue
            if ch == '"':
                in_double = True
                at_node_start = False
                in_plain_scalar = False
                prev_closed_quote = False
                unquoted_tail_chars.clear()
                idx += 1
                continue
            if ch in ("{", "["):
                flow_depth += 1
                at_node_start = True
                in_plain_scalar = False
                prev_closed_quote = False
                unquoted_tail_chars.append(ch)
                idx += 1
                continue
            if ch in ("}", "]") and flow_depth > 0:
                flow_depth = max(0, flow_depth - 1)
                at_node_start = False
                in_plain_scalar = False
                prev_closed_quote = False
                unquoted_tail_chars.append(ch)
                idx += 1
                continue
            at_node_start = False
            in_plain_scalar = flow_depth == 0
            prev_closed_quote = False
            unquoted_tail_chars.append(ch)
            idx += 1
            continue

        # Inside a plain scalar or after a closed quote / flow item
        if (
            ch == ":" and (idx + 1 == n_chars or line[idx + 1] in (" ", "\t") or (flow_depth > 0 and prev_closed_quote))
        ) or (flow_depth > 0 and ch == ","):
            at_node_start = True
            in_plain_scalar = False
            prev_closed_quote = False
            unquoted_tail_chars.append(ch)
        elif flow_depth > 0 and ch in ("{", "["):
            flow_depth += 1
            at_node_start = True
            in_plain_scalar = False
            prev_closed_quote = False
            unquoted_tail_chars.append(ch)
        elif flow_depth > 0 and ch in ("}", "]"):
            flow_depth = max(0, flow_depth - 1)
            at_node_start = False
            in_plain_scalar = False
            prev_closed_quote = False
            unquoted_tail_chars.append(ch)
        else:
            if ch not in (" ", "\t"):
                prev_closed_quote = False
            unquoted_tail_chars.append(ch)
        idx += 1

    if started_unquoted and not in_single and not in_double and flow_depth == 0:
        unquoted_tail = "".join(unquoted_tail_chars).strip()
        if re.search(r"(?:^|:[ \t]+|-[ \t]+)(?:(?:![^\s]*|&[^\s]+)[ \t]+)*[|>][0-9+-]*$", unquoted_tail):
            block_scalar_indent = indent
            in_plain_scalar = False

    next_plain_indent: int | None = None
    if block_scalar_indent is None and in_plain_scalar and not in_single and not in_double and flow_depth == 0:
        next_plain_indent = plain_scalar_indent if plain_scalar_indent is not None else indent
    return in_single, in_double, flow_depth, block_scalar_indent, next_plain_indent


def _has_duplicate_top_level_yaml_key(yaml_text: str, key: str) -> bool:
    """Return True if ``yaml_text`` declares more than one top-level unquoted or quoted ``key`` entry."""
    sq_key = key.replace("'", "''")
    dq_key = key.replace("\\", "\\\\").replace('"', '\\"')
    top_key_re = re.compile(rf"^(?:{re.escape(key)}|'{re.escape(sq_key)}'|\"{re.escape(dq_key)}\")[ \t]*:(?:[ \t]|$)")
    in_s = False
    in_d = False
    f_depth = 0
    blk_indent: int | None = None
    pln_indent: int | None = None
    matches = 0
    for line in yaml_text.splitlines():
        stripped = line.strip()
        indent = len(line) - len(line.lstrip(" \t"))
        if blk_indent is not None and stripped and indent <= blk_indent:
            blk_indent = None
        if pln_indent is not None and stripped and indent <= pln_indent:
            pln_indent = None
        if (
            not in_s
            and not in_d
            and f_depth == 0
            and blk_indent is None
            and pln_indent is None
            and indent == 0
            and top_key_re.match(line)
        ):
            matches += 1
            if matches > 1:
                return True
        in_s, in_d, f_depth, blk_indent, pln_indent = _advance_yaml_line_state(
            line, in_s, in_d, f_depth, blk_indent, pln_indent
        )
    return False


def _set_frontmatter_scalar(raw_content: str, key: str, value: str) -> str:
    """Update a top-level scalar key in YAML frontmatter without corrupting multiline quoted or block scalars."""
    parts = _split_raw_frontmatter(raw_content)
    if parts is None:
        return raw_content
    raw_yaml, body = parts
    safe_val = _format_yaml_scalar_value(value)
    key_re = re.compile(rf"^({re.escape(key)}[ \t]*:[ \t]*)([^\r\n]*)$")
    lines = raw_yaml.splitlines()
    found = False
    out_lines: list[str] = []
    in_single = False
    in_double = False
    flow_depth = 0
    block_scalar_indent: int | None = None
    plain_scalar_indent: int | None = None
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        stripped = line.strip()
        indent = len(line) - len(line.lstrip(" \t"))
        if block_scalar_indent is not None and stripped and indent <= block_scalar_indent:
            block_scalar_indent = None
        if plain_scalar_indent is not None and stripped and indent <= plain_scalar_indent:
            plain_scalar_indent = None

        at_top_level = (
            not in_single
            and not in_double
            and flow_depth == 0
            and block_scalar_indent is None
            and plain_scalar_indent is None
            and indent == 0
        )
        m = key_re.match(line) if (at_top_level and not found) else None
        if m is not None:
            found = True
            _old_val, trailing_comment = _split_yaml_inline_comment(m.group(2))
            val_single, val_double, val_flow, val_block, val_plain = _advance_yaml_line_state(
                line, False, False, 0, None, None
            )
            prefix = m.group(1) if m.group(1).endswith((" ", "\t")) else f"{m.group(1)} "
            out_lines.append(f"{prefix}{safe_val}{trailing_comment if not (val_single or val_double) else ''}")
            i += 1
            trailing_blanks: list[str] = []
            while i < n:
                nxt = lines[i]
                if val_single or val_double or val_flow > 0:
                    val_single, val_double, val_flow, val_block, val_plain = _advance_yaml_line_state(
                        nxt, val_single, val_double, val_flow, val_block, val_plain
                    )
                    trailing_blanks.clear()
                    i += 1
                    continue
                if not nxt.strip():
                    trailing_blanks.append(nxt)
                    i += 1
                    continue
                nxt_indent = len(nxt) - len(nxt.lstrip(" \t"))
                if nxt_indent > 0 or val_block is not None:
                    if val_block is not None and nxt_indent <= val_block:
                        val_block = None
                        break
                    trailing_blanks.clear()
                    i += 1
                    continue
                break
            out_lines.extend(trailing_blanks)
            continue

        out_lines.append(line)
        in_single, in_double, flow_depth, block_scalar_indent, plain_scalar_indent = _advance_yaml_line_state(
            line, in_single, in_double, flow_depth, block_scalar_indent, plain_scalar_indent
        )
        i += 1

    parsed_orig: dict[str, Any] | None = None
    with contextlib.suppress(YamlError):
        loaded_orig = safe_load_yaml(raw_yaml)
        if isinstance(loaded_orig, dict):
            parsed_orig = loaded_orig

    expected_val: Any = value
    with contextlib.suppress(YamlError):
        expected_val = safe_load_yaml(safe_val)

    new_yaml = "\n".join(out_lines) if found else f"{raw_yaml.rstrip()}\n{key}: {safe_val}"
    try:
        parsed_new = safe_load_yaml(new_yaml)
        if (
            isinstance(parsed_new, dict)
            and parsed_new.get(key) == expected_val
            and type(parsed_new.get(key)) is type(expected_val)
            and (
                parsed_orig is None
                or ((found or key not in parsed_orig) and set(parsed_new.keys()) == (set(parsed_orig.keys()) | {key}))
            )
            and not _has_duplicate_top_level_yaml_key(new_yaml, key)
        ):
            return f"---\n{new_yaml}\n---\n{body}"
    except YamlError:
        pass
    if parsed_orig is not None:
        with contextlib.suppress(YamlError):
            parsed_copy = dict(parsed_orig)
            parsed_copy[key] = expected_val
            return dump_spec_document(parsed_copy, body)
    return f"---\n{new_yaml}\n---\n{body}"


def _single_line(text: str) -> str:
    """Collapse whitespace/newlines so user input cannot break AsciiDoc headings."""
    return " ".join(str(text).split())


def find_spec_by_id_or_path(
    eidos_dir: Path,
    target: str,
    *,
    include_archived: bool = True,
) -> Path | None:
    """Resolve a document ID, unambiguous DLT-* prefix, relative path, or filename to an existing spec path."""
    target_clean = target.strip()
    if not target_clean:
        return None
    eidos_resolved = _safe_resolve_or_none(eidos_dir)
    if eidos_resolved is None:
        return None

    def _is_archived_path(cand: Path) -> bool:
        res = _safe_resolve_or_none(cand)
        if res is None:
            return False
        try:
            rel_parts = res.relative_to(eidos_resolved).parts
        except ValueError:
            rel_parts = cand.parts
        return any(pt.lower() == "archive" for pt in rel_parts)

    def _allowed_archive(cand: Path) -> bool:
        return include_archived or not _is_archived_path(cand)

    def _resolve_contained_adoc(cand: Path) -> Path | None:
        if cand.suffix.lower() != ".adoc" or cand.is_symlink() or not cand.is_file():
            return None
        resolved = _safe_resolve_or_none(cand)
        if resolved is None or not resolved.is_relative_to(eidos_resolved):
            return None
        return resolved if _allowed_archive(resolved) else None

    # 1. Exact path or relative path (must be a .adoc file inside eidos_dir)
    resolved_direct = _resolve_contained_adoc(Path(target_clean))
    if resolved_direct is not None:
        return resolved_direct

    norm_target = target_clean.replace("\\", "/")
    candidates = [norm_target]
    if eidos_resolved.name and norm_target.startswith(f"{eidos_resolved.name}/"):
        candidates.append(norm_target.removeprefix(f"{eidos_resolved.name}/"))

    for cand_str in candidates:
        resolved_rel = _resolve_contained_adoc(eidos_dir / cand_str)
        if resolved_rel is not None:
            return resolved_rel

        if not cand_str.lower().endswith(".adoc"):
            resolved_adoc = _resolve_contained_adoc(eidos_dir / f"{cand_str}.adoc")
            if resolved_adoc is not None:
                return resolved_adoc

    # Explicit directory-qualified paths must never fall back to basename stripping or DLT-* prefix matching.
    if "/" in target_clean or "\\" in target_clean:
        return None

    # 2. Search by ID or filename across .adoc files in eidos_dir
    target_lower = target_clean.lower()
    is_explicit_adoc = target_lower.endswith(".adoc")
    target_stem_lower = target_lower.removesuffix(".adoc")
    stem_only = target_stem_lower.replace("_", "-").rstrip("-")
    is_bare_year_delta = not is_explicit_adoc and bool(re.fullmatch(r"dlt-\d{4}", stem_only, re.IGNORECASE))
    if is_bare_year_delta:
        return None
    prefix_needle = f"{stem_only}-" if (not is_explicit_adoc and stem_only.startswith("dlt-")) else ""
    prefix_candidates: list[tuple[Path, str]] = []
    stem_match: Path | None = None
    adoc_candidates = sorted(
        eidos_dir.rglob("*.adoc"),
        key=lambda cand_p: (0 if cand_p.is_symlink() else (1 if _is_archived_path(cand_p) else 0), cand_p.as_posix()),
    )
    for p in adoc_candidates:
        if p.is_symlink() or not p.is_file():
            continue
        resolved_p = _safe_resolve_or_none(p)
        if resolved_p is None or not resolved_p.is_relative_to(eidos_resolved) or not _allowed_archive(resolved_p):
            continue
        if p.name.lower() == target_lower:
            return resolved_p
        if not is_explicit_adoc and stem_match is None and p.stem.lower() == target_stem_lower:
            stem_match = resolved_p
        if is_explicit_adoc:
            continue
        matched_prefix = bool(prefix_needle and p.stem.lower().replace("_", "-").startswith(prefix_needle))
        doc_label = p.name
        try:
            doc, _, _ = get_cached_spec_document(p)
            if doc is not None and doc.doc_id:
                doc_label = f"{doc.doc_id} ({p.name})"
                doc_id_lower = doc.doc_id.lower()
                if doc_id_lower in (target_lower, target_stem_lower):
                    return resolved_p
                if prefix_needle and doc_id_lower.replace("_", "-").startswith(prefix_needle):
                    matched_prefix = True
        except OSError:
            pass
        if matched_prefix:
            prefix_candidates.append((resolved_p, doc_label))

    if stem_match is not None:
        return stem_match

    if len(prefix_candidates) == 1:
        return prefix_candidates[0][0]
    if len(prefix_candidates) > 1:
        active_candidates = [(c, lbl) for c, lbl in prefix_candidates if not _is_archived_path(c)]
        if len(active_candidates) == 1:
            return active_candidates[0][0]
        colliding = active_candidates if len(active_candidates) > 1 else prefix_candidates
        labels = ", ".join(lbl for _, lbl in colliding)
        raise ValueError(
            f"Ambiguous specification prefix '{target_clean}' matches multiple specifications: {labels}. "
            f"Specify the full ID or file path."
        )

    return None


def find_references_to_spec(eidos_dir: Path, target_id: str, target_path: Path) -> list[Path]:
    """Find other specification documents that reference target_id or target_path using word-bounded matching."""
    referencing_files: list[Path] = []
    seen_resolved: set[Path] = set()
    target_resolved = _safe_resolve_or_none(target_path)
    eidos_resolved = _safe_resolve_or_none(eidos_dir)
    if target_resolved is None or eidos_resolved is None:
        return referencing_files
    rel_path_str = (
        str(target_resolved.relative_to(eidos_resolved)).replace("\\", "/")
        if target_resolved.is_relative_to(eidos_resolved)
        else target_path.name
    )
    id_pattern = re.compile(rf"(?<![A-Za-z0-9_-]){re.escape(target_id)}(?![A-Za-z0-9_-])", re.IGNORECASE)
    eidos_prefix = rf"(?:{re.escape(eidos_resolved.name)}/|eidos/)?" if eidos_resolved.name else r"(?:eidos/)?"
    path_pattern = re.compile(rf"(?<![A-Za-z0-9_./-]){eidos_prefix}{re.escape(rel_path_str)}(?![A-Za-z0-9_./-])")
    adoc_ref_pattern = re.compile(
        r"(?<![A-Za-z0-9_./-])((?:(?:\.\.?|[A-Za-z0-9_.-]+)/)*[A-Za-z0-9_.-]+\.adoc)(?![A-Za-z0-9_./-])"
    )

    def _matches_doc_relative_ref(cand_parent: Path, text: str) -> bool:
        if ".adoc" not in text:
            return False
        for m in adoc_ref_pattern.finditer(text):
            ref_str = m.group(1)
            if ref_str.startswith("/") or "\x00" in ref_str:
                continue
            cur = cand_parent
            unsafe = False
            for seg in ref_str.split("/"):
                if seg in ("", "."):
                    continue
                if seg == "..":
                    cur = cur.parent
                    if cur != eidos_resolved and not cur.is_relative_to(eidos_resolved):
                        unsafe = True
                        break
                    continue
                cur = cur / seg
                try:
                    if cur.is_symlink():
                        unsafe = True
                        break
                except OSError:
                    unsafe = True
                    break
            if unsafe:
                continue
            ref_res = _safe_resolve_or_none(cur)
            if ref_res is not None and ref_res == target_resolved and ref_res.is_relative_to(eidos_resolved):
                return True
        return False

    status_re = re.compile(
        r"^status[ \t]*:[ \t]*['\"]?(applied|rejected)['\"]?[ \t]*(?:#.*)?$",
        re.MULTILINE | re.IGNORECASE,
    )
    for p in sorted(eidos_dir.rglob("*.adoc")):
        if p.is_symlink() or not p.is_file():
            continue
        resolved_p = _safe_resolve_or_none(p)
        if resolved_p is None or not resolved_p.is_relative_to(eidos_resolved):
            continue
        if resolved_p == target_resolved or resolved_p in seen_resolved:
            continue
        rel_parts: tuple[str, ...] = ()
        try:
            rel_parts = resolved_p.relative_to(eidos_resolved).parts
            if (rel_parts and rel_parts[0].lower() == "memory") or any(part.lower() == "archive" for part in rel_parts):
                continue
        except ValueError:
            pass
        try:
            content = p.read_text(encoding="utf-8")
            if rel_parts and rel_parts[0].lower() == "deltas":
                fm_dict, _, _ = extract_frontmatter(content)
                if isinstance(fm_dict, dict):
                    if str(fm_dict.get("status", "")).strip().lower() in ("applied", "rejected"):
                        continue
                else:
                    raw_yaml, _ = split_frontmatter_and_body(content)
                    if raw_yaml and status_re.search(raw_yaml):
                        continue
            if (
                id_pattern.search(content)
                or path_pattern.search(content)
                or _matches_doc_relative_ref(resolved_p.parent, content)
            ):
                referencing_files.append(resolved_p)
                seen_resolved.add(resolved_p)
        except (OSError, UnicodeDecodeError):
            continue

    return referencing_files


def resolve_safe_archive_dest(
    archive_dir: Path,
    src_name: str,
    doc_id: str = "",
    *,
    create_dir: bool = True,
    src_path: Path | None = None,
    strict_primary_symlink: bool = True,
    filename_label: str = "archive",
    reserved_dests: Collection[Path] | None = None,
) -> Path:
    """Resolve an archive destination inside ``archive_dir``, refusing symlinks and disambiguating ID/name collisions."""
    if archive_dir.is_symlink():
        raise ValueError(f"Archive directory '{archive_dir}' cannot be a symbolic link (symlink).")
    if Path(src_name).name != src_name or src_name in ("", ".", ".."):
        raise ValueError(f"Invalid {filename_label} filename '{src_name}'.")
    if create_dir:
        safe_mkdir(archive_dir, root=archive_dir, error_cls=ValueError)

    arch_root = archive_dir.resolve(strict=False)
    reserved_resolved: set[Path] = {p.resolve(strict=False) for p in reserved_dests} if reserved_dests else set()
    doc_id_upper = str(doc_id or "").strip().upper()
    same_src_resolved = (
        src_path.resolve() if (src_path is not None and not src_path.is_symlink() and src_path.exists()) else None
    )

    def _check_candidate(cand: Path, *, strict_symlink_error: bool) -> Path | None:
        if cand.is_symlink():
            if strict_symlink_error:
                raise ValueError(f"Archive destination '{cand}' cannot be a symbolic link (symlink).")
            return None
        cand_res = cand.resolve(strict=False)
        if not cand_res.is_relative_to(arch_root) or cand_res == arch_root:
            raise ValueError(f"Archive destination '{cand}' resolves outside '{archive_dir}'.")
        if cand_res in reserved_resolved:
            return None
        if same_src_resolved is not None and cand_res == same_src_resolved:
            return cand_res if create_dir else cand
        if not cand.exists() and not cand_res.exists():
            return cand_res if (src_path is not None and create_dir) else cand
        if doc_id_upper and not cand.is_symlink() and _safe_is_file(cand):
            existing_doc = parse_spec_file(cand)
            existing_fm_id = (
                str(existing_doc.frontmatter.get("id") or "").strip().upper()
                if isinstance(existing_doc.frontmatter, dict)
                else ""
            )
            if not existing_doc.errors and existing_fm_id == doc_id_upper:
                return cand
        return None

    primary = _check_candidate(archive_dir / src_name, strict_symlink_error=strict_primary_symlink)
    if primary is not None:
        return primary

    stem = Path(src_name).stem
    id_slug = re.sub(r"[^a-z0-9_-]+", "-", doc_id_upper.lower()).strip("-_") if doc_id_upper else ""
    fallback_names: list[str] = []
    if id_slug and id_slug != stem.lower():
        fallback_names.append(f"{id_slug}.adoc")
        fallback_names.append(f"{stem}-{id_slug}.adoc")
    fallback_names.extend(f"{stem}-{idx}.adoc" for idx in range(1, 256))

    for fname in fallback_names:
        alt_ok = _check_candidate(archive_dir / fname, strict_symlink_error=False)
        if alt_ok is not None:
            return alt_ok

    raise ValueError(f"Archive destination collision for '{src_name}' ('{doc_id}') under '{archive_dir}'.")


def unlink_spec_with_ref_check_and_prune_parent(
    eidos_dir: Path,
    file_path: Path,
    doc_id: str,
    *,
    entity_noun: str,
    force: bool = False,
) -> tuple[bool, str, list[Path]]:
    """Verify no active cross-references (unless ``force``), unlink ``file_path``, and prune empty parent dir."""
    references = find_references_to_spec(eidos_dir, doc_id, file_path)
    if references and not force:
        refs_str = ", ".join(p.name for p in references[:5])
        return (
            False,
            f"Cannot delete '{doc_id}': referenced by {len(references)} specification(s) ({refs_str}). Use --force to delete anyway.",
            references,
        )

    safe_unlink(file_path, root=eidos_dir, missing_ok=False, error_cls=ValueError)
    parent = file_path.parent
    eidos_resolved = eidos_dir.resolve()
    parent_resolved = parent.resolve()
    if (
        parent_resolved != eidos_resolved
        and parent_resolved.is_relative_to(eidos_resolved)
        and parent.exists()
        and not any(parent.iterdir())
    ):
        with contextlib.suppress(OSError):
            parent.rmdir()

    return True, f"Successfully deleted {entity_noun} '{doc_id}' ({file_path.name}).", references


def _build_spec_catalog(
    eidos_dir: Path,
) -> tuple[dict[str, tuple[Path, str, dict[str, Any]]], set[str]]:
    """Build fast lookup indexes across living specs: specs_by_id, invariants."""
    specs_by_id, invariant_map = _build_spec_catalog_with_invariants(eidos_dir)
    return specs_by_id, set(invariant_map.keys())


def _build_spec_catalog_with_invariants(
    eidos_dir: Path,
) -> tuple[dict[str, tuple[Path, str, dict[str, Any]]], dict[str, tuple[Path, dict[str, Any]]]]:
    """Build lookup indexes including owning file and dict for each invariant via ArchitecturalIndex."""
    if not eidos_dir.exists():
        return {}, {}

    from eidos.core.workspace.project import resolve_spec_and_repo_roots

    resolved_eidos, repo_root = resolve_spec_and_repo_roots(eidos_dir)
    from eidos.core.index.graph.graph_index import get_architectural_index

    idx = get_architectural_index(eidos_dir=resolved_eidos, repo_root=repo_root)
    return idx.get_spec_catalog(eidos_dir=eidos_dir, bypass_debounce=True)
