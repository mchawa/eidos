"""Brace-aware CSV splitting and workspace/planned --file glob expansion (CMP-TIERED-CONTEXT-COMPRESSOR)."""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path
from typing import Any

from eidos.core.workspace.project import (
    STANDARD_EXCLUDED_DIRS,
    _glob_with_py312_recursive_star,
    _safe_is_file,
    _safe_rel_parts,
    _safe_resolve_or_none,
    has_brace_glob,
    match_path_pattern,
)
from eidos.core.workspace.project import (
    expand_brace_globs as expand_brace_globs,
)

_GLOB_EXCLUDED_DIRS = frozenset(STANDARD_EXCLUDED_DIRS | {".hg", ".svn"})
_CHAR_CLASS_RANGE_RE = re.compile(r"(?:[a-z]-[a-z]|[A-Z]-[A-Z]|[0-9]-[0-9])")
_KEBAB_IDENT_RE = re.compile(r"^[A-Za-z]{2,}(?:-[A-Za-z0-9]{2,})+$")
_ROUTE_BRACKET_SEG_RE = re.compile(
    r"^(?:\[\[(?:\.\.\.)?[A-Za-z_][A-Za-z0-9_=.-]*\]\]|\[(?:\.\.\.)?[A-Za-z_][A-Za-z0-9_=.-]*\])(?:\.[A-Za-z0-9_.-]+)?$"
)
_CONTIGUOUS_LOCALE_ROUTE_PAIRS = frozenset({"de", "hi", "no"})


def _normalize_glob_char_class_negation(pat: str) -> str:
    """Translate unescaped regex-style ``[^...]`` negation to glob/fnmatch ``[!...]``."""
    if "[^" not in pat:
        return pat
    out: list[str] = []
    i = 0
    n = len(pat)
    while i < n:
        if pat[i] == "[":
            if pat[i : i + 3] in ("[[]", "[]]"):
                out.append(pat[i : i + 3])
                i += 3
                continue
            j = i + 1
            if j < n and pat[j] in ("!", "^"):
                j += 1
            if j < n and pat[j] == "]":
                j += 1
            while j < n and pat[j] != "]":
                j += 1
            if j < n:
                if pat[i + 1] == "^" and j > i + 2:
                    out.append("[!")
                    out.append(pat[i + 2 : j + 1])
                else:
                    out.append(pat[i : j + 1])
                i = j + 1
                continue
        out.append(pat[i])
        i += 1
    return "".join(out)


def _has_char_class_range(body: str) -> bool:
    """Return True when ``body`` inside ``[...]`` contains an ascending glob character range like ``a-z`` or ``0-9``."""
    if _KEBAB_IDENT_RE.fullmatch(body):
        return False
    return any(m.group(0)[0] <= m.group(0)[2] for m in _CHAR_CLASS_RANGE_RE.finditer(body))


def _is_char_class_bracket_segment(seg: str) -> bool:
    """Return True if ``seg`` uses ``[...]`` as a glob character class rather than a literal route segment like ``[locale]``."""
    if "[" not in seg or "]" not in seg:
        return False
    idx = 0
    n = len(seg)
    groups: list[str] = []
    while idx < n:
        open_i = seg.find("[", idx)
        if open_i < 0:
            break
        if open_i + 1 < n and seg[open_i + 1] == "[":
            return False
        close_i = seg.find("]", open_i + 1)
        if close_i < 0:
            break
        groups.append(seg[open_i + 1 : close_i])
        idx = close_i + 1
    if not groups:
        return False
    for body in groups:
        if not body or body.startswith("..."):
            continue
        if body.startswith(("!", "^")) or body.isdigit() or _has_char_class_range(body):
            return True
    if _ROUTE_BRACKET_SEG_RE.fullmatch(seg):
        if len(groups) == 1:
            body = groups[0]
            if (
                len(body) == 2
                and body.islower()
                and body.isalpha()
                and ord(body[1]) == ord(body[0]) + 1
                and body not in _CONTIGUOUS_LOCALE_ROUTE_PAIRS
            ):
                return True
        return False
    return not any(body.startswith("...") for body in groups)


def _escape_literal_bracket_segments(pat: str, resolved_root: Path | None = None) -> str:
    """Escape ``[``/``]`` on literal route segments across the full pattern (including after ``*``/``**``)."""
    if "[" not in pat:
        return pat
    out: list[str] = []
    cur: Path | None = resolved_root
    for seg in pat.split("/"):
        escaped = False
        if (
            cur is not None
            and resolved_root is not None
            and seg
            and seg != "**"
            and not any(ch in seg for ch in ("*", "?"))
        ):
            cand = cur / seg
            cand_res = _safe_resolve_or_none(cand)
            if (
                cand_res is not None
                and cand_res.exists()
                and (cand_res == resolved_root or cand_res.is_relative_to(resolved_root))
            ):
                out.append(_escape_bracket_glob(seg) if ("[" in seg or "]" in seg) else seg)
                cur = cand
                escaped = True
            else:
                cur = None
        else:
            cur = None
        if escaped:
            continue
        if "[" in seg and not any(ch in seg for ch in ("*", "?")) and not _is_char_class_bracket_segment(seg):
            out.append(_escape_bracket_glob(seg))
        else:
            out.append(seg)
    return "/".join(out)


def _segment_matches(name: str, seg: str) -> bool:
    """Match a single path segment without letting literal bracketed route segments act as glob character classes."""
    if name == seg:
        return True
    if not _has_wildcard_glob(seg) and not _is_char_class_bracket_segment(seg):
        return False
    return fnmatch.fnmatchcase(name, _normalize_glob_char_class_negation(_escape_literal_bracket_segments(seg)))


def _match_pattern_with_literal_brackets(sym: str, pat: str) -> bool:
    """Match indexed literal path ``sym`` against query ``pat`` while preserving literal ``[segment]`` routes."""
    if "[" not in pat:
        return match_path_pattern(sym, pat) > 0
    has_wc = _has_wildcard_glob(pat)
    has_cc = any(_is_char_class_bracket_segment(s) for s in pat.split("/"))
    if not has_wc and not has_cc:
        return sym == pat or sym.startswith(f"{pat}/")
    return match_path_pattern(sym, _escape_literal_bracket_segments(pat)) > 0


def split_brace_aware_csv(raw: str) -> list[str]:
    """Split comma-separated file patterns only on commas outside balanced ``{a,b}`` brace groups."""
    if not raw:
        return []
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    for idx, ch in enumerate(raw):
        if ch == "{":
            if "}" in raw[idx + 1 :]:
                depth += 1
            buf.append(ch)
        elif ch == "}" and depth > 0:
            depth -= 1
            buf.append(ch)
        elif ch == "," and depth == 0:
            item = "".join(buf).strip()
            if item:
                parts.append(item)
            buf.clear()
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _has_glob_magic(path_str: str) -> bool:
    return any(ch in path_str for ch in ("*", "?", "[")) or has_brace_glob(path_str)


def _has_wildcard_glob(path_str: str) -> bool:
    """Return True when ``path_str`` contains true wildcard glob syntax (excluding bracket-only route segments)."""
    return any(ch in path_str for ch in ("*", "?")) or has_brace_glob(path_str)


def _escape_bracket_glob(pat: str) -> str:
    """Escape literal ``[`` and ``]`` characters for globbing while preserving ``*`` and ``?`` wildcards."""
    return re.sub(r"([\[\]])", r"[\1]", pat)


def _segment_aware_bracket_escape(resolved_root: Path, pat: str) -> str:
    """Escape ``[``/``]`` on leading segments that exist literally on disk (e.g. Next.js/SvelteKit ``[id]`` routes)."""
    if "[" not in pat:
        return pat
    parts = pat.split("/")
    out: list[str] = []
    cur = resolved_root
    for idx, seg in enumerate(parts):
        if seg and seg != "**" and not any(ch in seg for ch in ("*", "?")):
            cand = cur / seg
            cand_res = _safe_resolve_or_none(cand)
            if (
                cand_res is not None
                and cand_res.exists()
                and (cand_res == resolved_root or cand_res.is_relative_to(resolved_root))
            ):
                out.append(_escape_bracket_glob(seg) if ("[" in seg or "]" in seg) else seg)
                cur = cand
                continue
        out.extend(parts[idx:])
        break
    return "/".join(out)


def _glob_with_literal_brackets(resolved_root: Path, pat: str) -> tuple[list[Path], str]:
    """Run ``_glob_with_py312_recursive_star`` with literal-bracket awareness for route segments like ``[id]``."""
    if "[" not in pat:
        return _glob_with_py312_recursive_star(resolved_root, pat), pat
    route_escaped = _escape_literal_bracket_segments(pat, resolved_root)
    if route_escaped != pat:
        route_glob = _normalize_glob_char_class_negation(route_escaped)
        hits = _glob_with_py312_recursive_star(resolved_root, route_glob)
        if hits:
            return hits, route_glob
    full_escaped = _escape_bracket_glob(pat)
    if full_escaped != route_escaped:
        esc_hits = _glob_with_py312_recursive_star(resolved_root, full_escaped)
        if esc_hits:
            return esc_hits, full_escaped
    if route_escaped == pat and any(_is_char_class_bracket_segment(seg) for seg in pat.split("/")):
        norm_glob = _normalize_glob_char_class_negation(pat)
        raw_hits = _glob_with_py312_recursive_star(resolved_root, norm_glob)
        if raw_hits:
            return raw_hits, norm_glob
    fallback_pat = route_escaped if route_escaped != pat else pat
    return [], _normalize_glob_char_class_negation(fallback_pat)


def _choose_head_seg(sp: str, pp: str) -> str:
    """Choose the concrete segment when aligning an indexed ``symbol_mappings`` prefix with a query pattern."""
    if sp == pp or not _has_glob_magic(sp):
        return sp
    if not _has_glob_magic(pp):
        return pp
    if not _has_wildcard_glob(sp) and not _is_char_class_bracket_segment(sp):
        return sp
    if not _has_wildcard_glob(pp) and not _is_char_class_bracket_segment(pp):
        return pp
    return _concretize_glob_segment(pp)


def _concretize_glob_segment(seg: str) -> str:
    if seg == "**":
        return "_planned_dir"
    cleaned = re.sub(r"\[[^\]]*\]", "_p", seg)
    cleaned = re.sub(r"[*?]+", "_planned", cleaned)
    return cleaned or "_planned"


def _expand_context_file_pattern(root: Path, conn: Any, pattern: str) -> list[str]:
    """Deterministically expand a repo-relative glob pattern across existing files and planned governed paths."""
    brace_variants = expand_brace_globs(pattern)
    if len(brace_variants) > 1:
        resolved_root = root.resolve()
        existing_union: list[str] = []
        for variant in brace_variants:
            for m in _expand_single_context_file_pattern(resolved_root, conn, variant, existing_only=True):
                if m not in existing_union:
                    existing_union.append(m)
        if existing_union:
            return sorted(existing_union)
        planned_union: list[str] = []
        for variant in brace_variants:
            for m in _expand_single_context_file_pattern(resolved_root, conn, variant, existing_only=False):
                if m not in planned_union:
                    planned_union.append(m)
        return sorted(planned_union)
    return _expand_single_context_file_pattern(root.resolve(), conn, pattern, existing_only=False)


def _expand_single_context_file_pattern(
    resolved_root: Path,
    conn: Any,
    pattern: str,
    *,
    existing_only: bool = False,
) -> list[str]:
    """Expand a single brace-free glob pattern against existing files or planned governed paths."""
    import posixpath

    root_posix = resolved_root.as_posix().rstrip("/")
    root_prefix = f"{root_posix}/"
    raw_pat = pattern.strip().replace("\\", "/")
    is_win_abs = len(raw_pat) >= 3 and raw_pat[0].isalpha() and raw_pat[1] == ":" and raw_pat[2] == "/"
    if raw_pat.startswith("/") or is_win_abs:
        if is_win_abs:
            drive = raw_pat[:2]
            norm_abs = f"{drive}{posixpath.normpath(raw_pat[2:])}"
            if norm_abs.lower().startswith(root_prefix.lower()):
                pat = norm_abs[len(root_prefix) :]
            else:
                return []
        else:
            norm_abs = posixpath.normpath(raw_pat)
            if norm_abs.startswith(root_prefix):
                pat = norm_abs[len(root_prefix) :]
            else:
                return []
    else:
        pat = raw_pat
        while pat.startswith("./"):
            pat = pat[2:]
    norm_segs: list[str] = []
    for seg in pat.split("/"):
        if not seg or seg == ".":
            continue
        if seg == "..":
            if not norm_segs or _has_glob_magic(norm_segs[-1]):
                return []
            norm_segs.pop()
        else:
            norm_segs.append(seg)
    if not norm_segs:
        return []
    pat = "/".join(norm_segs)

    existing_matches: list[str] = []
    has_wildcard = _has_wildcard_glob(pat)
    has_char_class = any(_is_char_class_bracket_segment(seg) for seg in norm_segs)
    if not has_wildcard:
        literal_cand = resolved_root / pat
        if _safe_is_file(literal_cand):
            rel_parts = _safe_rel_parts(literal_cand, resolved_root)
            if rel_parts is not None and not any(part in _GLOB_EXCLUDED_DIRS for part in rel_parts):
                existing_matches.append("/".join(rel_parts))
    if not existing_matches and (has_wildcard or has_char_class):
        glob_candidates, _ = _glob_with_literal_brackets(resolved_root, pat)
        for candidate in glob_candidates:
            if not _safe_is_file(candidate):
                continue
            rel_parts = _safe_rel_parts(candidate, resolved_root)
            if rel_parts is None or any(part in _GLOB_EXCLUDED_DIRS for part in rel_parts):
                continue
            existing_matches.append("/".join(rel_parts))

    if existing_matches or existing_only:
        return sorted(dict.fromkeys(existing_matches))

    # Fallback for planned not-yet-created files in proposed SpecDeltas:
    # 1) Walk existing parent directory segments on disk when at least one directory segment matches.
    synthesized: list[str] = []
    segs = norm_segs
    if len(segs) >= 2:
        dir_segs = segs[:-1]
        leaf_concrete = (
            segs[-1]
            if (not _has_wildcard_glob(segs[-1]) and not _is_char_class_bracket_segment(segs[-1]))
            else _concretize_glob_segment(segs[-1])
        )

        try:
            root_st = resolved_root.stat()
            root_visited: frozenset[tuple[int, int]] = frozenset({(root_st.st_dev, root_st.st_ino)})
        except OSError:
            root_visited = frozenset()

        def _can_descend_dir(
            child: Path, visited_dirs: frozenset[tuple[int, int]]
        ) -> tuple[bool, frozenset[tuple[int, int]]]:
            if child.name in _GLOB_EXCLUDED_DIRS:
                return False, visited_dirs
            try:
                if not child.is_dir():
                    return False, visited_dirs
                resolved_child = _safe_resolve_or_none(child)
                if resolved_child is None or not resolved_child.is_relative_to(resolved_root):
                    return False, visited_dirs
                st = resolved_child.stat()
            except OSError:
                return False, visited_dirs
            inode_key = (st.st_dev, st.st_ino)
            if inode_key in visited_dirs:
                return False, visited_dirs
            return True, visited_dirs | {inode_key}

        def _walk_dirs(
            cur_dir: Path,
            idx: int,
            matched_depth: int,
            rel_prefix: tuple[str, ...],
            visited_dirs: frozenset[tuple[int, int]],
        ) -> None:
            if idx >= len(dir_segs):
                if matched_depth > 0:
                    synthesized.append("/".join((*rel_prefix, leaf_concrete)))
                return
            seg = dir_segs[idx]
            if seg == "**":
                _walk_dirs(cur_dir, idx + 1, matched_depth, rel_prefix, visited_dirs)
                try:
                    children = sorted(cur_dir.iterdir(), key=lambda p: p.name)
                except OSError:
                    children = []
                for child in children:
                    ok_dir, next_visited = _can_descend_dir(child, visited_dirs)
                    if ok_dir:
                        _walk_dirs(child, idx, matched_depth + 1, (*rel_prefix, child.name), next_visited)
                return

            try:
                children = sorted(cur_dir.iterdir(), key=lambda p: p.name)
            except OSError:
                children = []
            matched_dirs: list[tuple[Path, frozenset[tuple[int, int]]]] = []
            for c in children:
                if _segment_matches(c.name, seg):
                    ok_dir, next_visited = _can_descend_dir(c, visited_dirs)
                    if ok_dir:
                        matched_dirs.append((c, next_visited))
            if matched_dirs:
                for child, next_visited in matched_dirs:
                    _walk_dirs(child, idx + 1, matched_depth + 1, (*rel_prefix, child.name), next_visited)
            elif matched_depth > 0 and not _has_wildcard_glob(seg) and not _is_char_class_bracket_segment(seg):
                rest = tuple(
                    s
                    if (not _has_wildcard_glob(s) and not _is_char_class_bracket_segment(s))
                    else _concretize_glob_segment(s)
                    for s in dir_segs[idx:]
                )
                synthesized.append("/".join((*rel_prefix, *rest, leaf_concrete)))

        _walk_dirs(resolved_root, 0, 0, (), root_visited)

    # 2) Match indexed symbol_mappings paths and governed source_path / owned_path / package_path prefixes.
    for row in conn.execute(
        "SELECT DISTINCT symbol, kind FROM symbol_mappings WHERE symbol IS NOT NULL AND symbol != '';"
    ).fetchall():
        raw_sym = str(row["symbol"]).strip().replace("\\", "/").strip("/")
        kind = str(row["kind"] or "")
        if not raw_sym:
            continue
        for sym in expand_brace_globs(raw_sym):
            sym = sym.strip("/")
            if not sym:
                continue
            if not _has_wildcard_glob(sym) and _match_pattern_with_literal_brackets(sym, pat):
                synthesized.append(sym)
                continue
            if kind in ("package_path", "owned_path", "inferred_path", "source_path"):
                sym_parts = [s for s in sym.split("/") if s and s != "."]
                while sym_parts and sym_parts[-1] in ("**", "*"):
                    sym_parts.pop()
                if (
                    sym_parts
                    and len(segs) >= len(sym_parts)
                    and "**" not in segs[: len(sym_parts)]
                    and "**" not in sym_parts
                    and all(
                        _segment_matches(sp, pp) or _segment_matches(pp, sp)
                        for sp, pp in zip(sym_parts, segs[: len(sym_parts)], strict=False)
                    )
                ):
                    head = [_choose_head_seg(sp, pp) for sp, pp in zip(sym_parts, segs[: len(sym_parts)], strict=False)]
                    tail = [
                        s
                        if (not _has_wildcard_glob(s) and not _is_char_class_bracket_segment(s))
                        else _concretize_glob_segment(s)
                        for s in segs[len(sym_parts) :]
                    ]
                    synthesized.append("/".join((*head, *tail)))

    return sorted(dict.fromkeys(synthesized))
