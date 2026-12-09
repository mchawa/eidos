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
    seg_escaped = _segment_aware_bracket_escape(resolved_root, pat)
    if seg_escaped != pat:
        hits = _glob_with_py312_recursive_star(resolved_root, seg_escaped)
        if hits:
            return hits, seg_escaped
    raw_hits = _glob_with_py312_recursive_star(resolved_root, pat)
    if raw_hits:
        return raw_hits, pat
    full_escaped = _escape_bracket_glob(pat)
    if full_escaped != seg_escaped:
        esc_hits = _glob_with_py312_recursive_star(resolved_root, full_escaped)
        if esc_hits:
            return esc_hits, full_escaped
    return [], pat


def _choose_head_seg(sp: str, pp: str) -> str:
    """Choose the concrete segment when aligning an indexed ``symbol_mappings`` prefix with a query pattern."""
    if sp == pp or not _has_glob_magic(sp):
        return sp
    if not _has_glob_magic(pp):
        return pp
    if not _has_wildcard_glob(sp):
        return sp
    if not _has_wildcard_glob(pp):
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
    if not _has_wildcard_glob(pat):
        literal_cand = resolved_root / pat
        if _safe_is_file(literal_cand):
            rel_parts = _safe_rel_parts(literal_cand, resolved_root)
            if rel_parts is not None and not any(part in _GLOB_EXCLUDED_DIRS for part in rel_parts):
                existing_matches.append("/".join(rel_parts))
    if not existing_matches:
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
        leaf_concrete = segs[-1] if not _has_wildcard_glob(segs[-1]) else _concretize_glob_segment(segs[-1])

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
                if c.name == seg or fnmatch.fnmatchcase(c.name, seg):
                    ok_dir, next_visited = _can_descend_dir(c, visited_dirs)
                    if ok_dir:
                        matched_dirs.append((c, next_visited))
            if matched_dirs:
                for child, next_visited in matched_dirs:
                    _walk_dirs(child, idx + 1, matched_depth + 1, (*rel_prefix, child.name), next_visited)
            elif matched_depth > 0 and not _has_wildcard_glob(seg):
                rest = tuple(s if not _has_wildcard_glob(s) else _concretize_glob_segment(s) for s in dir_segs[idx:])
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
            if not _has_wildcard_glob(sym) and match_path_pattern(sym, pat) > 0:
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
                        sp == pp or fnmatch.fnmatchcase(sp, pp) or fnmatch.fnmatchcase(pp, sp)
                        for sp, pp in zip(sym_parts, segs[: len(sym_parts)], strict=False)
                    )
                ):
                    head = [_choose_head_seg(sp, pp) for sp, pp in zip(sym_parts, segs[: len(sym_parts)], strict=False)]
                    tail = [
                        s if not _has_wildcard_glob(s) else _concretize_glob_segment(s) for s in segs[len(sym_parts) :]
                    ]
                    synthesized.append("/".join((*head, *tail)))

    return sorted(dict.fromkeys(synthesized))
