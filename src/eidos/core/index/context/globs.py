"""Brace-aware CSV splitting and workspace/planned --file glob expansion (CMP-TIERED-CONTEXT-COMPRESSOR)."""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from eidos.core.workspace.project import (
    STANDARD_EXCLUDED_DIRS,
    _has_symlink_loop,
    _safe_is_file,
    _safe_rel_parts,
    _safe_resolve_or_none,
    normalize_repo_rel_path,
)
from eidos.core.workspace.project import (
    _glob_with_py312_recursive_star as _glob_with_py312_recursive_star,
)
from eidos.core.workspace.project import (
    expand_brace_globs as expand_brace_globs,
)
from eidos.core.workspace.project import (
    has_brace_glob as has_brace_glob,
)
from eidos.core.workspace.project_globs import (
    escape_bracket_glob,
    escape_literal_bracket_segments,
    glob_with_literal_brackets,
    has_char_class_range,
    has_glob_magic,
    has_wildcard_glob,
    is_char_class_bracket_segment,
    match_pattern_with_literal_brackets,
    normalize_glob_char_class_negation,
    segment_aware_bracket_escape,
    segment_matches_with_literal_brackets,
)
from eidos.core.workspace.project_globs import (
    split_brace_aware_csv as split_brace_aware_csv,
)
from eidos.core.workspace.project_paths import _is_symlink_or_junction

# Backwards-compatible private aliases delegating directly to canonical project_globs primitives.
_escape_bracket_glob = escape_bracket_glob
_escape_literal_bracket_segments = escape_literal_bracket_segments
_glob_with_literal_brackets = glob_with_literal_brackets
_has_char_class_range = has_char_class_range
_has_glob_magic = has_glob_magic
_has_wildcard_glob = has_wildcard_glob
_is_char_class_bracket_segment = is_char_class_bracket_segment
_match_pattern_with_literal_brackets = match_pattern_with_literal_brackets
_normalize_glob_char_class_negation = normalize_glob_char_class_negation
_segment_aware_bracket_escape = segment_aware_bracket_escape
_segment_matches = segment_matches_with_literal_brackets

_GLOB_EXCLUDED_DIRS = frozenset(STANDARD_EXCLUDED_DIRS | {".hg", ".svn"})


def _has_escaping_leading_prefix(resolved_root: Path, path_segs: Sequence[str]) -> bool:
    """Return True if any existing concrete leading prefix of ``path_segs`` escapes ``resolved_root`` or loops."""
    cur = resolved_root
    for seg in path_segs:
        if not seg or seg == ".":
            continue
        if _has_wildcard_glob(seg) or _is_char_class_bracket_segment(seg):
            break
        cur = cur / seg
        if _has_symlink_loop(cur):
            return True
        is_sym = _is_symlink_or_junction(cur)
        try:
            exists = cur.exists()
        except OSError:
            return True
        if not exists and not is_sym:
            break
        res_cur = _safe_resolve_or_none(cur)
        if res_cur is None or not res_cur.is_relative_to(resolved_root):
            return True
    return False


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


def _has_pre_brace_glob_dotdot(pattern: str) -> bool:
    """Return True when ``pattern`` contains ``..`` inside or immediately following a glob/brace segment."""
    posix = pattern.strip().replace("\\", "/")
    if ".." not in posix.split("/"):
        return False
    stack: list[str] = []
    brace_depth = 0
    for seg in posix.split("/"):
        if not seg or seg == ".":
            continue
        if seg == "..":
            if brace_depth > 0 or not stack:
                return True
            prev = stack[-1]
            if "*" in prev or "?" in prev or "{" in prev or "}" in prev or _is_char_class_bracket_segment(prev):
                return True
            stack.pop()
        else:
            stack.append(seg)
        brace_depth = max(0, brace_depth + seg.count("{") - seg.count("}"))
    return False


def _expand_context_file_pattern(root: Path, conn: Any, pattern: str) -> list[str]:
    """Deterministically expand a repo-relative glob pattern across existing files and planned governed paths."""
    if _has_pre_brace_glob_dotdot(pattern):
        return []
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
    is_unc = raw_pat.startswith("//")
    if raw_pat.startswith("/") or is_win_abs:
        if is_win_abs and os.name != "nt":
            return []
        # Reject `<glob>/..` traversal before collapsing `..` segments.
        raw_body = raw_pat[2:] if (is_win_abs or is_unc) else raw_pat
        check_segs: list[str] = []
        for seg in raw_body.split("/"):
            if not seg or seg == ".":
                continue
            if seg == "..":
                if not check_segs or _has_glob_magic(check_segs[-1]):
                    return []
                check_segs.pop()
            else:
                check_segs.append(seg)
        # Resolve leading static (non-glob, non-'..') prefix so symlinked ancestors (e.g. macOS /tmp) match resolved_root.
        raw_parts = [s for s in raw_body.split("/") if s]
        prefix_anchor = f"{raw_pat[:2]}/" if is_win_abs else ("//" if is_unc else "/")
        first_special = next((i for i, s in enumerate(raw_parts) if s == ".." or _has_glob_magic(s)), len(raw_parts))
        if first_special > 0 and not (is_unc and os.name != "nt"):
            static_path = Path(prefix_anchor + "/".join(raw_parts[:first_special]))
            if static_path.is_absolute():
                if _has_symlink_loop(static_path):
                    return []
                res_static = _safe_resolve_or_none(static_path)
                if res_static is not None:
                    res_static_str = res_static.as_posix().rstrip("/")
                    tail = "/".join(raw_parts[first_special:])
                    raw_pat = f"{res_static_str}/{tail}" if tail else res_static_str
                    is_win_abs = len(raw_pat) >= 3 and raw_pat[0].isalpha() and raw_pat[1] == ":" and raw_pat[2] == "/"
                    is_unc = raw_pat.startswith("//")
        if is_win_abs:
            drive = raw_pat[:2]
            norm_abs = f"{drive}{posixpath.normpath(raw_pat[2:])}"
            if norm_abs.lower().startswith(root_prefix.lower()):
                pat = norm_abs[len(root_prefix) :]
            else:
                return []
        else:
            norm_abs = posixpath.normpath(raw_pat)
            if (is_unc and norm_abs.lower().startswith(root_prefix.lower())) or norm_abs.startswith(root_prefix):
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

    def _contained_glob_rel(cand: Path) -> str | None:
        norm_c, escaped_c = normalize_repo_rel_path(
            cand,
            repo_root=resolved_root,
            reject_escaping_symlinks=True,
            preserve_contained_symlinks=True,
        )
        if escaped_c or not norm_c:
            return None
        lex_parts = norm_c.split("/")
        if any(part in _GLOB_EXCLUDED_DIRS for part in lex_parts):
            return None
        res_parts = _safe_rel_parts(cand, resolved_root)
        if res_parts is None or any(part in _GLOB_EXCLUDED_DIRS for part in res_parts):
            return None
        return norm_c

    if not has_wildcard:
        literal_cand = resolved_root / pat
        if _safe_is_file(literal_cand):
            rel_match = _contained_glob_rel(literal_cand)
            if rel_match is not None:
                existing_matches.append(rel_match)
    if not existing_matches and (has_wildcard or has_char_class):
        glob_candidates, _ = _glob_with_literal_brackets(resolved_root, pat)
        for candidate in glob_candidates:
            if not _safe_is_file(candidate):
                continue
            rel_match = _contained_glob_rel(candidate)
            if rel_match is not None:
                existing_matches.append(rel_match)

    if existing_matches or existing_only:
        return sorted(dict.fromkeys(existing_matches))

    # Never synthesize planned paths when a concrete leading prefix traverses an escaping symlink/junction/loop.
    segs = norm_segs
    if _has_escaping_leading_prefix(resolved_root, segs):
        return []

    # Fallback for planned not-yet-created files in proposed SpecDeltas:
    # 1) Walk existing parent directory segments on disk when at least one directory segment matches.
    synthesized: list[str] = []
    if len(segs) >= 2:
        dir_segs = segs[:-1]
        leaf_concrete = (
            segs[-1]
            if (not _has_wildcard_glob(segs[-1]) and not _is_char_class_bracket_segment(segs[-1]))
            else _concretize_glob_segment(segs[-1])
        )

        def _dir_visit_key(resolved_dir: Path, st: os.stat_result) -> tuple[int, int] | str:
            if st.st_ino != 0:
                return (st.st_dev, st.st_ino)
            return os.path.normcase(str(resolved_dir))

        try:
            root_st = resolved_root.stat()
            root_visited: frozenset[tuple[int, int] | str] = frozenset({_dir_visit_key(resolved_root, root_st)})
        except OSError:
            root_visited = frozenset()

        def _can_descend_dir(
            child: Path, visited_dirs: frozenset[tuple[int, int] | str]
        ) -> tuple[bool, frozenset[tuple[int, int] | str]]:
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
            visit_key = _dir_visit_key(resolved_child, st)
            if visit_key in visited_dirs:
                return False, visited_dirs
            return True, visited_dirs | {visit_key}

        def _walk_dirs(
            cur_dir: Path,
            idx: int,
            matched_depth: int,
            rel_prefix: tuple[str, ...],
            visited_dirs: frozenset[tuple[int, int] | str],
        ) -> None:
            if idx >= len(dir_segs):
                if matched_depth > 0:
                    cand_parts = (*rel_prefix, leaf_concrete)
                    if not _has_escaping_leading_prefix(resolved_root, cand_parts):
                        synthesized.append("/".join(cand_parts))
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
            matched_dirs: list[tuple[Path, frozenset[tuple[int, int] | str]]] = []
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
                cand_parts = (*rel_prefix, *rest, leaf_concrete)
                if not _has_escaping_leading_prefix(resolved_root, cand_parts):
                    synthesized.append("/".join(cand_parts))

        _walk_dirs(resolved_root, 0, 0, (), root_visited)

    # 2) Match indexed symbol_mappings paths and governed source_path / owned_path / package_path prefixes.
    if conn is None:
        return sorted(dict.fromkeys(synthesized))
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
                if not _has_escaping_leading_prefix(resolved_root, sym.split("/")):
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
                    cand_parts = (*head, *tail)
                    if not _has_escaping_leading_prefix(resolved_root, cand_parts):
                        synthesized.append("/".join(cand_parts))

    return sorted(dict.fromkeys(synthesized))
