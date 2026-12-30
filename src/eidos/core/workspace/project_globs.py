"""Canonical path normalization, brace/char-class glob matching, and literal-route preservation (CMP-PROJECT-RESOLVER)."""

from __future__ import annotations

import contextlib
import errno
import fnmatch
import re
import sys
from pathlib import Path

from eidos.core.workspace.config import (
    expand_brace_globs as expand_brace_globs,
)
from eidos.core.workspace.config import (
    has_brace_glob as has_brace_glob,
)
from eidos.core.workspace.config import (
    parse_first_brace_group as parse_first_brace_group,
)

_parse_first_brace_group = parse_first_brace_group

_MATCH_BRACE_EXPANSION_LIMIT = 256
_CHAR_CLASS_RANGE_RE = re.compile(r"(?:[a-z]-[a-z]|[A-Z]-[A-Z]|[0-9]-[0-9])")
_KEBAB_IDENT_RE = re.compile(r"^[A-Za-z]{2,}(?:-[A-Za-z0-9]{2,})+$")
_ROUTE_BRACKET_SEG_RE = re.compile(
    r"^(?:\[\[(?:\.\.\.)?[A-Za-z_][A-Za-z0-9_=.-]*\]\]|\[(?:\.\.\.)?[A-Za-z_][A-Za-z0-9_=.-]*\])(?:\.[A-Za-z0-9_.-]+)?$"
)
_CONTIGUOUS_LOCALE_ROUTE_PAIRS = frozenset({"de", "hi", "no"})


def _has_symlink_loop_local(path: Path) -> bool:
    try:
        path.stat()
    except OSError as exc:
        return exc.errno == errno.ELOOP or getattr(exc, "winerror", None) == 1921
    return False


def _safe_resolve_local(path: Path) -> Path | None:
    with contextlib.suppress(OSError, RuntimeError, ValueError):
        if not _has_symlink_loop_local(path):
            return path.resolve()
    return None


def _glob_with_py312_recursive_star(base_dir: Path, pat: str) -> list[Path]:
    """Expand ``pat`` under ``base_dir``, appending ``/*`` on trailing ``/**`` for Python < 3.13."""
    pats = [pat]
    if sys.version_info < (3, 13):
        if pat == "**":
            pats.append("**/*")
        elif pat.endswith("/**"):
            pats.append(f"{pat}/*")
    seen: dict[Path, None] = {}
    for gp in pats:
        with contextlib.suppress(OSError, RuntimeError, ValueError, NotImplementedError):
            for cand in base_dir.glob(gp):
                seen[cand] = None
    return sorted(seen)


def normalize_rel_path(
    raw: str,
    *,
    strip_leading_slash: bool = True,
    strip_trailing_slash: bool = True,
) -> str:
    """Normalize a relative POSIX path or pattern without stripping leading dots from dotfiles."""
    s = raw.strip().replace("\\", "/")
    while True:
        if s.startswith("./"):
            nxt = s[2:]
        elif strip_leading_slash and s.startswith("/"):
            nxt = s.lstrip("/")
        else:
            break
        s = nxt
    if strip_trailing_slash:
        s = s.rstrip("/")
    return s


def _normalize_rel_path(raw: str) -> str:
    """Normalize a relative path or pattern preserving trailing directory slashes for glob matching."""
    return normalize_rel_path(raw, strip_leading_slash=True, strip_trailing_slash=False)


def has_glob_magic(path_str: str) -> bool:
    """Return True when ``path_str`` contains glob metacharacters (``*``, ``?``, ``[``, or ``{a,b}``)."""
    return any(ch in path_str for ch in ("*", "?", "[")) or has_brace_glob(path_str)


def has_wildcard_glob(path_str: str) -> bool:
    """Return True when ``path_str`` contains true wildcard glob syntax (excluding bracket-only route segments)."""
    return any(ch in path_str for ch in ("*", "?")) or has_brace_glob(path_str)


_is_glob_segment_or_pattern = has_glob_magic


def split_brace_aware_csv(raw: str) -> list[str]:
    """Split comma-separated file patterns only on commas outside balanced ``{a,b}`` brace groups."""
    if not raw:
        return []
    matched_opens: set[int] = set()
    matched_closes: set[int] = set()
    open_stack: list[int] = []
    for idx, ch in enumerate(raw):
        if ch == "{":
            open_stack.append(idx)
        elif ch == "}" and open_stack:
            matched_opens.add(open_stack.pop())
            matched_closes.add(idx)
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    for idx, ch in enumerate(raw):
        if idx in matched_opens:
            depth += 1
            buf.append(ch)
        elif idx in matched_closes:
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


def normalize_glob_char_class_negation(pat: str) -> str:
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


def has_char_class_range(body: str) -> bool:
    """Return True when ``body`` inside ``[...]`` contains an ascending glob character range like ``a-z`` or ``0-9``."""
    if _KEBAB_IDENT_RE.fullmatch(body):
        return False
    return any(m.group(0)[0] <= m.group(0)[2] for m in _CHAR_CLASS_RANGE_RE.finditer(body))


def is_char_class_bracket_segment(seg: str) -> bool:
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
        if (
            body.startswith(("!", "^", "-"))
            or body.endswith("-")
            or "--" in body
            or body.isdigit()
            or has_char_class_range(body)
        ):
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


def escape_bracket_glob(pat: str) -> str:
    """Escape literal ``[`` and ``]`` characters for globbing while preserving ``*`` and ``?`` wildcards.

    Already-escaped POSIX bracket tokens (``[[]`` and ``[]]``) are preserved so repeated calls are idempotent.
    """
    return re.sub(r"(\[\[\]|\[\]\])|([\[\]])", lambda m: m.group(1) or f"[{m.group(2)}]", pat)


_WILDCARD_SEG_DOUBLE_OR_SPREAD_BRACKET_RE = re.compile(
    r"\[\[(?:\.\.\.)?[A-Za-z_][A-Za-z0-9_=.-]*\]\]|\[\.\.\.[A-Za-z_][A-Za-z0-9_=.-]*\]"
)
_WILDCARD_SEG_LEADING_ROUTE_BRACKET_RE = re.compile(r"^(\[[A-Za-z_][A-Za-z0-9_=.-]*\])")


def _escape_route_brackets_in_wildcard_seg(seg: str) -> str:
    """Escape literal route bracket tokens (e.g. ``[id]``, ``[...slug]``) in a segment that also has ``*``/``?``."""
    escaped = _WILDCARD_SEG_DOUBLE_OR_SPREAD_BRACKET_RE.sub(lambda m: escape_bracket_glob(m.group(0)), seg)
    lead = _WILDCARD_SEG_LEADING_ROUTE_BRACKET_RE.match(escaped)
    if lead is not None and not is_char_class_bracket_segment(lead.group(1)):
        escaped = escape_bracket_glob(lead.group(1)) + escaped[lead.end() :]
    return escaped


def escape_literal_bracket_segments(pat: str, resolved_root: Path | None = None) -> str:
    """Escape ``[``/``]`` on literal route segments across the full pattern (including after ``*``/``**``)."""
    norm_pat = pat.replace("\\", "/")
    if "[" not in norm_pat:
        return norm_pat
    out: list[str] = []
    cur: Path | None = resolved_root
    for seg in norm_pat.split("/"):
        escaped = False
        if (
            cur is not None
            and resolved_root is not None
            and seg
            and seg != "**"
            and not any(ch in seg for ch in ("*", "?"))
        ):
            cand = cur / seg
            cand_res = _safe_resolve_local(cand)
            if (
                cand_res is not None
                and cand_res.exists()
                and (cand_res == resolved_root or cand_res.is_relative_to(resolved_root))
            ):
                out.append(escape_bracket_glob(seg) if ("[" in seg or "]" in seg) else seg)
                cur = cand
                escaped = True
            else:
                cur = None
        else:
            cur = None
        if escaped:
            continue
        if "[" in seg:
            if any(ch in seg for ch in ("*", "?")):
                out.append(_escape_route_brackets_in_wildcard_seg(seg))
            elif not is_char_class_bracket_segment(seg):
                out.append(escape_bracket_glob(seg))
            else:
                out.append(seg)
        else:
            out.append(seg)
    return "/".join(out)


def segment_matches_with_literal_brackets(name: str, seg: str) -> bool:
    """Match a single path segment without letting literal bracketed route segments act as glob character classes."""
    if name == seg:
        return True
    if has_brace_glob(seg):
        return any(segment_matches_with_literal_brackets(name, opt) for opt in expand_brace_globs(seg) if opt != seg)
    if not has_wildcard_glob(seg) and not is_char_class_bracket_segment(seg):
        return False
    return fnmatch.fnmatchcase(name, normalize_glob_char_class_negation(escape_literal_bracket_segments(seg)))


def segment_aware_bracket_escape(resolved_root: Path, pat: str) -> str:
    """Escape ``[``/``]`` on leading segments that exist literally on disk (e.g. Next.js/SvelteKit ``[id]`` routes)."""
    if "[" not in pat:
        return pat
    parts = pat.split("/")
    out: list[str] = []
    cur = resolved_root
    for idx, seg in enumerate(parts):
        if seg and seg != "**" and not any(ch in seg for ch in ("*", "?")):
            cand = cur / seg
            cand_res = _safe_resolve_local(cand)
            if (
                cand_res is not None
                and cand_res.exists()
                and (cand_res == resolved_root or cand_res.is_relative_to(resolved_root))
            ):
                out.append(escape_bracket_glob(seg) if ("[" in seg or "]" in seg) else seg)
                cur = cand
                continue
        out.extend(parts[idx:])
        break
    return "/".join(out)


def glob_with_literal_brackets(resolved_root: Path, pat: str) -> tuple[list[Path], str]:
    """Run ``_glob_with_py312_recursive_star`` with literal-bracket awareness for route segments like ``[id]``."""
    if "[" not in pat:
        return _glob_with_py312_recursive_star(resolved_root, pat), pat
    route_escaped = escape_literal_bracket_segments(pat, resolved_root)
    if route_escaped != pat:
        route_glob = normalize_glob_char_class_negation(route_escaped)
        hits = _glob_with_py312_recursive_star(resolved_root, route_glob)
        if hits:
            return hits, route_glob
    full_escaped = escape_bracket_glob(pat)
    if full_escaped != route_escaped:
        esc_hits = _glob_with_py312_recursive_star(resolved_root, full_escaped)
        if esc_hits:
            return esc_hits, full_escaped
    if route_escaped == pat and any(is_char_class_bracket_segment(seg) for seg in pat.split("/")):
        norm_glob = normalize_glob_char_class_negation(pat)
        raw_hits = _glob_with_py312_recursive_star(resolved_root, norm_glob)
        if raw_hits:
            return raw_hits, norm_glob
    fallback_pat = route_escaped if route_escaped != pat else pat
    return [], normalize_glob_char_class_negation(fallback_pat)


def _escape_regex_char_class_body(cls_body: str, *, allow_leading_dash_range: bool = True) -> str:
    """Escape nested '[' and set-operator runs inside '[...]' to prevent Python 3.14 FutureWarnings and bogus ranges."""
    escaped = re.sub(r"(?<!\\)\[", r"\\[", cls_body)
    for op_ch in ("&", "~", "|"):
        escaped = re.sub(
            rf"(?<!\\){re.escape(op_ch)}{{2,}}",
            lambda m, c=op_ch: f"\\{c}" * len(m.group(0)),
            escaped,
        )
    # Preserve valid leading POSIX range starting at literal '-' (e.g. '[--z]' -> '[\--z]') while escaping
    # any interior or 3+-hyphen runs ('a--z' -> 'a\-\-z', 'a---' -> 'a\-\-\-') so they never form bogus ranges.
    if allow_leading_dash_range and escaped.startswith("--") and len(escaped) >= 3 and escaped[2] != "-":
        head = r"\--"
        tail = re.sub(r"(?<!\\)-{2,}", lambda m: r"\-" * len(m.group(0)), escaped[2:])
        return head + tail
    return re.sub(r"(?<!\\)-{2,}", lambda m: r"\-" * len(m.group(0)), escaped)


def _append_glob_regex_piece(out: list[str], piece: str) -> None:
    """Append a compiled glob regex token while collapsing redundant adjacent unbounded wildcards."""
    if not piece:
        return
    if out:
        prev = out[-1]
        if piece == prev and piece in (".*", "(?:.+/)?", "(?:/|/.+/)", "[^/]*"):
            return
        if prev == ".*" and piece in ("(?:.+/)?", "[^/]*", "(?:/.*)?"):
            return
        if piece == ".*" and prev in ("(?:.+/)?", "[^/]*"):
            out[-1] = ".*"
            return
        if prev == "(?:/|/.+/)" and piece == "(?:.+/)?":
            return
    out.append(piece)


def _glob_fragment_to_regex(glob_pat: str, *, literal_brackets: bool = False) -> str:
    """Convert a POSIX path glob fragment (supporting **, *, ?, [...], and {a,b}) into an unanchored regex."""
    i = 0
    n = len(glob_pat)
    out: list[str] = []
    while i < n:
        if glob_pat[i : i + 4] == "/**/":
            i += 4
            while glob_pat[i : i + 3] == "**/":
                i += 3
            if glob_pat[i:] == "**":
                out.append("/.*")
                i = n
            else:
                _append_glob_regex_piece(out, "(?:/|/.+/)")
        elif glob_pat[i : i + 3] == "**/" and (i == 0 or glob_pat[i - 1] == "/"):
            i += 3
            while glob_pat[i : i + 3] == "**/":
                i += 3
            if glob_pat[i:] == "**":
                _append_glob_regex_piece(out, ".*")
                i = n
            else:
                _append_glob_regex_piece(out, "(?:.+/)?")
        elif glob_pat[i : i + 3] == "/**" and i + 3 == n:
            _append_glob_regex_piece(out, "(?:/.*)?")
            i += 3
        elif glob_pat[i : i + 2] == "**":
            _append_glob_regex_piece(out, ".*")
            i += 2
            while i < n and glob_pat[i] == "*":
                i += 1
        elif glob_pat[i] == "*":
            _append_glob_regex_piece(out, "[^/]*")
            i += 1
        elif glob_pat[i] == "?":
            out.append("[^/]")
            i += 1
        elif glob_pat[i] == "{":
            brace = _parse_first_brace_group(glob_pat, i)
            if brace is not None and brace[0] == i:
                _, close_idx, options = brace
                alt_pairs = [(opt, _glob_fragment_to_regex(opt, literal_brackets=literal_brackets)) for opt in options]
                alt_regexes = list(dict.fromkeys(rx for _, rx in alt_pairs))
                if ".*" in alt_regexes:
                    _append_glob_regex_piece(out, ".*")
                elif "(?:.+/)?" in alt_regexes:
                    # `**/` (`(?:.+/)?`) strictly subsumes `""` and every slash-terminated prefix alternative.
                    kept = list(
                        dict.fromkeys(
                            rx for opt, rx in alt_pairs if rx == "(?:.+/)?" or (opt != "" and not opt.endswith("/"))
                        )
                    )
                    _append_glob_regex_piece(out, kept[0] if len(kept) == 1 else f"(?:{'|'.join(kept)})")
                elif len(alt_regexes) == 1:
                    _append_glob_regex_piece(out, alt_regexes[0])
                else:
                    out.append(f"(?:{'|'.join(alt_regexes)})")
                i = close_idx + 1
            else:
                out.append(re.escape("{"))
                i += 1
        elif glob_pat[i] == "[" and not literal_brackets:
            j = i + 1
            if j < n and glob_pat[j] in ("!", "^"):
                j += 1
            if j < n and glob_pat[j] == "]":
                j += 1
            while j < n and glob_pat[j] != "]":
                j += 1
            if j < n:
                cls_body = glob_pat[i + 1 : j]
                if cls_body.startswith(("!", "^")):
                    rest = cls_body[1:]
                    slash_sfx = "" if "/" in rest else "/"
                    if rest == "-":
                        cls_body = r"^/\-"
                    elif rest.startswith(("]", "-")):
                        first_ch = r"\-" if rest[0] == "-" else rest[0]
                        rem = _escape_regex_char_class_body(rest[1:], allow_leading_dash_range=False)
                        if rem.startswith("-"):
                            rem = r"\-" + rem[1:]
                        cls_body = (
                            ("^" + first_ch + rem[:-1] + slash_sfx + r"\-")
                            if rem.endswith("-") and not rem.endswith(r"\-")
                            else ("^" + first_ch + rem + slash_sfx)
                        )
                    else:
                        cls_body = "^" + slash_sfx + _escape_regex_char_class_body(rest)
                else:
                    cls_body = _escape_regex_char_class_body(cls_body)
                out.append(f"[{cls_body}]")
                i = j + 1
            else:
                out.append(re.escape("["))
                i += 1
        else:
            out.append(re.escape(glob_pat[i]))
            i += 1
    return "".join(out)


def _glob_to_anchored_regex(glob_pat: str, *, literal_brackets: bool = False) -> str:
    """Convert a POSIX path glob pattern into a full-path anchored regex where '*' does not cross '/'."""
    return f"^{_glob_fragment_to_regex(glob_pat, literal_brackets=literal_brackets)}$"


def match_path_pattern(rel_file: str, pattern: str) -> int:
    """Return specificity score (>0) if rel_file matches pattern, or 0 if no match.

    Higher scores indicate more specific ownership matches:
    - Exact file path match: 2000 + len(pattern)
    - Directory prefix or glob with leading directory prefix: 500 + len(leading_dir_prefix) + len(tail_literals)
    - Wildcard-only or root-level glob match (e.g. '**/*.css', '*.py'): 100 + len(tail_literals)
    """
    norm_file = _normalize_rel_path(rel_file)
    norm_pat = _normalize_rel_path(pattern)
    if not norm_file or not norm_pat:
        return 0

    if has_brace_glob(norm_pat):
        expanded = expand_brace_globs(norm_pat, max_expansions=_MATCH_BRACE_EXPANSION_LIMIT + 1)
        if expanded and len(expanded) <= _MATCH_BRACE_EXPANSION_LIMIT:
            best = 0
            for branch in expanded:
                if branch == norm_pat or has_brace_glob(branch):
                    continue
                score = match_path_pattern(norm_file, branch)
                if score > best:
                    best = score
            return best

    if not any(ch in norm_pat for ch in "*?") and not has_brace_glob(norm_pat):
        if norm_file == norm_pat:
            return 2000 + len(norm_pat)
        prefix = norm_pat.rstrip("/")
        if prefix and (norm_file == prefix or norm_file.startswith(prefix + "/")):
            return 500 + len(prefix)
        if "[" not in norm_pat:
            return 0

    if norm_pat.endswith("/**") and not any(ch in norm_pat[:-3] for ch in "*?") and not has_brace_glob(norm_pat[:-3]):
        base_dir = norm_pat[:-3].rstrip("/")
        if base_dir and (norm_file == base_dir or norm_file.startswith(base_dir + "/")):
            return (500 if "/" in norm_pat else 100) + len(base_dir)
        if "[" not in base_dir:
            return 0

    eff_pat = escape_literal_bracket_segments(norm_pat) if "[" in norm_pat else norm_pat
    parts = [p for p in norm_pat.split("/") if p]

    def _score_glob_segments(literal_brackets: bool) -> int:
        leading_parts: list[str] = []
        for idx, seg in enumerate(parts):
            is_glob = (
                (any(ch in seg for ch in ("*", "?")) or has_brace_glob(seg))
                if literal_brackets
                else (has_wildcard_glob(seg) or is_char_class_bracket_segment(seg))
            )
            if is_glob:
                break
            if idx < len(parts) - 1:
                leading_parts.append(seg)
        leading_dir_prefix = "/".join(leading_parts)
        has_leading_dir = bool(leading_dir_prefix) and "/" in norm_pat
        tail_segments = parts[len(leading_parts) :]
        if literal_brackets:
            meta_chars = "*?{},/" if has_brace_glob(norm_pat) else "*?/"
        else:
            meta_chars = "*?[]{},/" if has_brace_glob(norm_pat) else "*?[]/"
        tail_literals = "".join(ch for seg in tail_segments for ch in seg if ch not in meta_chars)
        if has_leading_dir:
            return 500 + len(leading_dir_prefix) + len(tail_literals)
        return 100 + len(tail_literals)

    regex_str = _glob_to_anchored_regex(eff_pat)
    try:
        matched = bool(re.match(regex_str, norm_file))
    except re.error:
        matched = fnmatch.fnmatchcase(norm_file, eff_pat)

    if matched:
        return _score_glob_segments(literal_brackets=False)

    if has_brace_glob(norm_pat) and not any(ch in norm_pat for ch in "*?"):
        dir_prefix_pat = f"{eff_pat.rstrip('/')}/**"
        if dir_prefix_pat != "/**":
            dir_regex_str = _glob_to_anchored_regex(dir_prefix_pat)
            try:
                dir_matched = bool(re.match(dir_regex_str, norm_file))
            except re.error:
                dir_matched = False
            if dir_matched:
                return _score_glob_segments(literal_brackets=False)

    if "[" in norm_pat and "[" in norm_file:
        lit_regex_str = _glob_to_anchored_regex(norm_pat, literal_brackets=True)
        try:
            lit_matched = bool(re.match(lit_regex_str, norm_file))
        except re.error:
            lit_matched = False
        if lit_matched:
            return _score_glob_segments(literal_brackets=True)
        if has_brace_glob(norm_pat) and not any(ch in norm_pat for ch in "*?"):
            dir_prefix_pat = f"{norm_pat.rstrip('/')}/**"
            if dir_prefix_pat != "/**":
                lit_dir_regex = _glob_to_anchored_regex(dir_prefix_pat, literal_brackets=True)
                try:
                    lit_dir_matched = bool(re.match(lit_dir_regex, norm_file))
                except re.error:
                    lit_dir_matched = False
                if lit_dir_matched:
                    return _score_glob_segments(literal_brackets=True)

    return 0


def matches_owned_paths(rel_file: str, patterns: list[str]) -> tuple[bool, int]:
    """Check if rel_file matches any pattern in patterns; returns (matched, best_specificity_score)."""
    best = 0
    for pat in patterns:
        score = match_path_pattern(rel_file, pat)
        if score > best:
            best = score
    return (best > 0), best


def match_pattern_with_literal_brackets(sym: str, pat: str) -> bool:
    """Match indexed literal path ``sym`` against query ``pat`` while preserving literal ``[segment]`` routes."""
    if has_brace_glob(pat):
        return any(match_pattern_with_literal_brackets(sym, opt) for opt in expand_brace_globs(pat) if opt != pat)
    norm_sym_keep_slash = normalize_rel_path(sym, strip_trailing_slash=False)
    norm_sym = norm_sym_keep_slash.rstrip("/")
    norm_pat_keep_slash = normalize_rel_path(pat, strip_trailing_slash=False)
    norm_pat = norm_pat_keep_slash.rstrip("/")
    if "[" not in norm_pat:
        return match_path_pattern(sym, pat) > 0
    has_wc = has_wildcard_glob(norm_pat)
    has_cc = any(is_char_class_bracket_segment(s) for s in norm_pat.split("/"))
    if not has_wc and not has_cc:
        return bool(norm_pat) and (norm_sym == norm_pat or norm_sym.startswith(f"{norm_pat}/"))
    return match_path_pattern(norm_sym_keep_slash, norm_pat_keep_slash) > 0
