"""Structural AST diff evaluation, symbol maps, and spec coverage analysis.

Compares AST symbol additions, pairs moved files by content, inspects substantive
specification diffs, and evaluates 1-hop and design subgraph coverage.
"""

from __future__ import annotations

import logging
import posixpath
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import orjson

from eidos.core.index.ast.iac import (
    _STALE_SYMBOL_FILE_EXTS,
    IAC_CONFIG_SYMBOL_KINDS,
    STRUCTURAL_CONFIG_EXTS,
    extract_iac_config_symbols,
)
from eidos.core.index.graph.storage import json_dumps
from eidos.core.spec.parser import (
    YamlError,
    safe_load_yaml,
    split_frontmatter_and_body,
    strip_markdown_comments,
)
from eidos.core.workspace.project import has_brace_glob, match_path_pattern, normalize_rel_path
from eidos.vcs.diff import _get_file_versions

_logger = logging.getLogger(__name__)

SYSTEM_LEVEL_SPEC_PATHS = ("eidos/system.md", "eidos/architecture/system-architecture.md")


def get_system_level_spec_paths(eidos_rel_prefix: str = "eidos") -> tuple[str, str]:
    """Return the system-level specification paths for a given eidos directory relative prefix."""
    prefix = eidos_rel_prefix.strip().replace("\\", "/").strip("/") or "eidos"
    return (f"{prefix}/system.md", f"{prefix}/architecture/system-architecture.md")


def _is_system_level_spec(spec_path: str, system_spec_paths: tuple[str, ...] = SYSTEM_LEVEL_SPEC_PATHS) -> bool:
    """True when spec_path matches one of the system-level specification paths on a path boundary."""
    s_norm = spec_path.replace("\\", "/").lower().strip("/")
    return any(
        s_norm == (sp := sys_p.replace("\\", "/").lower().strip("/")) or s_norm.endswith("/" + sp)
        for sys_p in (*SYSTEM_LEVEL_SPEC_PATHS, *system_spec_paths)
    )


_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)", re.DOTALL)
_OWNERSHIP_KEYS = ("source_path",)
_MIN_ANCHOR_LEN = 3


@dataclass
class _StructuralAddition:
    """Structural additions or public symbol removals of one code file."""

    file: str
    reasons: list[str]
    symbol_names: list[str]
    is_new_file: bool
    boundary_symbol_names: list[str] | None = None
    removed_symbol_names: list[str] | None = None


_OVERLOAD_SUFFIX_RE = re.compile(r"(?<=[A-Za-z0-9_$`])(?:[<#(\[]|:(?!:)).*$")
_CPP_OPERATOR_RE = re.compile(
    r"operator(?:\s*(?:<=>|<<=|>>=|->\*|==|!=|<=|>=|<<|>>|&&|\|\||\+\+|--|->"
    r"|\+=|-=|\*=|/=|%=|\^=|&=|\|=|\(\)|\[\]|[+\-*/%^&|~!=<>,])"
    r"|\s+(?:new\[\]|delete\[\]|new|delete|co_await)(?![A-Za-z0-9_])"
    r'|\s*""\s*[A-Za-z_][A-Za-z0-9_]*)(?=\Z|\s*(?:[<#(\[]|:(?!:)))'
)


def _strip_overload_suffix(raw_name: str) -> str:
    """Strip overload/generic suffixes from the leaf symbol while preserving qualifiers and C++ operator names."""
    s = raw_name.strip()
    n, leaf_start, angle, bracket, quoted, i = len(s), 0, 0, 0, False, 0
    while i < n:
        if i == leaf_start and not (angle or bracket or quoted) and (m := _CPP_OPERATOR_RE.match(s, i)):
            return f"{s[:leaf_start]}{m.group(0)}".strip()
        ch = s[i]
        if ch == "`":
            quoted = not quoted
        elif not quoted:
            if ch in "<>":
                angle += 1 if ch == "<" else (-1 if angle > 0 and (i == 0 or s[i - 1] not in "=-") else 0)
            elif ch in "[]":
                bracket += 1 if ch == "[" else (-1 if bracket > 0 else 0)
            elif not (angle or bracket):
                if ch == ".":
                    leaf_start = i + 1
                elif s.startswith("::", i):
                    leaf_start = i = i + 2
                    continue
                elif ch in "(#:":
                    break
        i += 1
    prefix, leaf = s[:leaf_start], s[leaf_start:]
    return f"{prefix}{_OVERLOAD_SUFFIX_RE.sub('', leaf).strip()}".strip() if leaf else prefix.strip()


def _clean_symbol_name(diff: Any, key: tuple[Any, ...]) -> str:
    """Resolve a qualified symbol name from a symbol-map key, stripping overload suffixes only from code leaf names."""
    if len(key) >= 3:
        kind = str(key[0]).strip() if key[0] else ""
        parent = str(key[1]).strip() if key[1] else ""
        raw_leaf = str(key[2]).strip()
        clean_base = (
            re.sub(r"#\d+$", "", raw_leaf) if kind in IAC_CONFIG_SYMBOL_KINDS else _strip_overload_suffix(raw_leaf)
        )
        try:
            return str(diff.qualified_name((key[0], parent, clean_base, *key[3:]))).strip()
        except (AttributeError, TypeError, ValueError, IndexError, KeyError):
            return f"{parent}.{clean_base}" if parent and clean_base else (clean_base or parent)
    try:
        return _strip_overload_suffix(str(diff.qualified_name(key)))
    except (AttributeError, TypeError, ValueError, IndexError, KeyError):
        return _strip_overload_suffix(str(key[-1]) if key else "")


def _boundary_removed_keys(
    diff: Any,
    smap: _SymbolMapCache | None = None,
    cf: str | None = None,
    *,
    old_from: str | None = None,
) -> list[tuple[Any, ...]]:
    """Return boundary-removed symbol keys from ``diff``, falling back to ``smap`` if ``boundary_removed`` is absent."""
    if diff is not None and hasattr(diff, "boundary_removed"):
        return list(getattr(diff, "boundary_removed", ()) or ())
    if smap is not None and cf is not None and hasattr(smap, "get_boundary") and smap.supports(cf):
        old_b = smap.get_boundary(old_from or cf, 0)
        new_b = smap.get_boundary(cf, 1)
        if old_b:
            from eidos.core.index.ast_diff import diff_symbol_maps

            return list(diff_symbol_maps(old_b, new_b).removed)
    return []


class _SymbolMapCache:
    """Parses each (file, side) version at most once per drift run."""

    def __init__(self, versions: dict[str, tuple[str | None, str | None]], *, repo_root: Path | None = None) -> None:
        self._versions = versions
        self._repo_root = repo_root
        self._maps: dict[tuple[str, int], dict[tuple[Any, ...], str]] = {}
        self._boundary_maps: dict[tuple[str, int], dict[tuple[Any, ...], str]] = {}
        self._raw_symbols: dict[tuple[str, int], list[Any]] = {}

    @staticmethod
    def supports(cf: str) -> bool:
        from eidos.core.index.ast_diff import AST_DIFF_EXTS

        suffix = Path(cf).suffix.lower()
        return suffix in AST_DIFF_EXTS or suffix in STRUCTURAL_CONFIG_EXTS

    def versions_of(self, cf: str) -> tuple[str | None, str | None]:
        return self._versions.get(cf, (None, None))

    def get_raw_symbols(self, cf: str, side: int) -> list[Any]:
        """Cached raw symbol list of ``cf`` at ``side`` (0 = old, 1 = new)."""
        key = (cf, side)
        if key not in self._raw_symbols:
            content = self.versions_of(cf)[side]
            if content is None or not self.supports(cf):
                self._raw_symbols[key] = []
            elif Path(cf).suffix.lower() in STRUCTURAL_CONFIG_EXTS:
                self._raw_symbols[key] = extract_iac_config_symbols(Path(cf), content)
            else:
                from eidos.core.index.ast.indexer import get_ast_indexer

                self._raw_symbols[key] = get_ast_indexer().extract_symbols(Path(cf), content)
        return self._raw_symbols[key]

    def get(self, cf: str, side: int) -> dict[tuple[Any, ...], str]:
        """Public symbol map of ``cf`` at ``side`` (0 = old, 1 = new)."""
        from eidos.core.index.ast_diff import public_symbol_map

        key = (cf, side)
        if key not in self._maps:
            content = self.versions_of(cf)[side]
            self._maps[key] = (
                public_symbol_map(content, cf, _symbols=self.get_raw_symbols(cf, side)) if content is not None else {}
            )
        return self._maps[key]

    def get_boundary(self, cf: str, side: int) -> dict[tuple[Any, ...], str]:
        """Boundary-exported symbol map of ``cf`` at ``side`` (0 = old, 1 = new)."""
        from eidos.core.index.ast_diff import boundary_symbol_map

        key = (cf, side)
        if key not in self._boundary_maps:
            content = self.versions_of(cf)[side]
            self._boundary_maps[key] = (
                boundary_symbol_map(content, cf, _symbols=self.get_raw_symbols(cf, side)) if content is not None else {}
            )
        return self._boundary_maps[key]

    def diff(self, cf: str, old_from: str | None = None) -> Any:
        """Public symbol diff of ``cf`` (old side taken from ``old_from`` for moved files)."""
        from eidos.core.index.ast_diff import diff_symbol_maps

        src_old = old_from or cf
        return diff_symbol_maps(
            self.get(src_old, 0),
            self.get(cf, 1),
            old_boundary_map=self.get_boundary(src_old, 0),
            new_boundary_map=self.get_boundary(cf, 1),
        )


def _normalize_ws(text: str) -> str:
    return " ".join(text.split())


def _pair_moved_files(
    versions: dict[str, tuple[str | None, str | None]],
    smap: _SymbolMapCache,
) -> dict[str, str]:
    """Pair added files with deleted files of the same change set that they were moved/renamed from."""
    added = sorted(cf for cf, (old, new) in versions.items() if old is None and new is not None)
    deleted = sorted(cf for cf, (old, new) in versions.items() if old is not None and new is None)
    if not added or not deleted:
        return {}

    candidates: list[tuple[int, int, str, str]] = []
    for a in added:
        a_text = _normalize_ws(versions[a][1] or "")
        for d in deleted:
            if Path(a).suffix.lower() != Path(d).suffix.lower():
                continue
            if a_text == _normalize_ws(versions[d][0] or ""):
                candidates.append((0, 0, a, d))
                continue
            if not smap.supports(a):
                continue
            d_keys = set(smap.get(d, 0))
            if d_keys and d_keys <= set(smap.get(a, 1)):
                candidates.append((1, -len(d_keys), a, d))

    pairs: dict[str, str] = {}
    used: set[str] = set()
    for _, _, a, d in sorted(candidates):
        if a not in pairs and d not in used:
            pairs[a] = d
            used.add(d)
    return pairs


def _covered_by_reexports(clean_name: str, reexports: set[str]) -> bool:
    """True when ``clean_name`` or its enclosing top-level symbol is present as a boundary re-export."""
    return clean_name in reexports or ("." in clean_name and clean_name.split(".", 1)[0] in reexports)


def _expand_wildcard_reexports(
    cf: str,
    reexports: set[str],
    smap: Any,
    side: int,
    *,
    repo_root: Path | None = None,
    known_files: set[str] | None = None,
    ts_context: Any = None,
    by_spec: dict[str, set[str]] | None = None,
) -> set[str]:
    """Expand JS/TS ``*:<spec>`` wildcard re-exports into named symbols from target modules."""
    specs = [r[2:] for r in reexports if r.startswith("*:")]
    if not specs or smap is None or not hasattr(smap, "get_boundary"):
        return reexports
    from eidos.core.index.ast_diff import boundary_symbol_map
    from eidos.core.index.sync.polyglot_imports import resolve_import_target_file

    expanded = set(reexports)
    smap_versions: dict[str, Any] = getattr(smap, "_versions", {}) or {}
    known = set(smap_versions) | (known_files or set())
    root_res = repo_root.resolve() if repo_root is not None else None
    for spec in specs:
        target = resolve_import_target_file(cf, spec, known, {}, repo_root=repo_root, ts_context=ts_context)
        if not target and root_res is not None and repo_root is not None and spec.startswith("."):
            base = posixpath.normpath(posixpath.join(posixpath.dirname(cf.replace("\\", "/")), spec))
            probes = [base] if Path(base).suffix else []
            stem = base.rsplit(".", 1)[0] if base.endswith((".js", ".jsx", ".mjs", ".cjs")) else base
            exts = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
            probes.extend(stem + s for s in (*exts, "/index.ts", "/index.tsx", "/index.js"))
            target = next(
                (p for p in probes if (repo_root / p).is_file() and (repo_root / p).resolve().is_relative_to(root_res)),
                None,
            )
        if not target or target == cf:
            continue
        t_bmap: dict[tuple[Any, ...], str] | None = None
        if target in smap_versions:
            t_bmap = smap.get_boundary(target, side)
        elif root_res is not None and repo_root is not None:
            cand = repo_root / target
            if cand.is_file() and cand.resolve().is_relative_to(root_res):
                try:
                    t_bmap = boundary_symbol_map(cand.read_text(encoding="utf-8", errors="replace"), target)
                except OSError:
                    t_bmap = None
        if t_bmap:
            t_names = {
                c for k in t_bmap if (c := _clean_symbol_name(None, k)) and c != "default" and not c.startswith("*")
            }
            expanded.update(t_names)
            if by_spec is not None:
                by_spec[f"*:{spec}"] = t_names
    return expanded


def _boundary_and_reexports(
    cf: str, smap: Any, diff: Any, side: int, *, repo_root: Path | None = None
) -> tuple[set[str], set[str], dict[str, set[str]]]:
    """Return ``(boundary_names, expanded_reexport_names, wildcard_expansions)`` for ``cf`` on ``side``."""
    bmap = smap.get_boundary(cf, side) if hasattr(smap, "get_boundary") and smap.supports(cf) else {}
    names = {_clean_symbol_name(diff, k) for k in bmap}
    eff_root = repo_root if repo_root is not None else getattr(smap, "_repo_root", None)
    wc_map: dict[str, set[str]] = {}
    raw_re = {_clean_symbol_name(diff, k) for k in bmap if k and k[0] == "export"}
    reexps = _expand_wildcard_reexports(cf, raw_re, smap, side, repo_root=eff_root, by_spec=wc_map)
    return names, reexps, wc_map


def _is_covered_boundary_key(
    k: tuple[Any, ...], diff: Any, other_bnd: set[str], other_re: set[str], wc_map: dict[str, set[str]]
) -> bool:
    clean = _clean_symbol_name(diff, k)
    if (k and k[0] == "export" and clean in other_bnd) or _covered_by_reexports(clean, other_re):
        return True
    exp = wc_map.get(clean)
    return bool(exp) and all(n in other_bnd or _covered_by_reexports(n, other_re) for n in exp)


def _has_effective_structural_diff(cf: str, smap: _SymbolMapCache, sd: Any, *, repo_root: Path | None = None) -> bool:
    """Return True when ``sd`` contains net public/boundary changes beyond same-name def<->re-export refactors."""
    if getattr(sd, "changed", ()):
        return True
    old_bnd, old_re, old_wc = _boundary_and_reexports(cf, smap, sd, 0, repo_root=repo_root)
    new_bnd, new_re, new_wc = _boundary_and_reexports(cf, smap, sd, 1, repo_root=repo_root)
    return (
        any(not _covered_by_reexports(_clean_symbol_name(sd, k), old_re) for k in getattr(sd, "added", ()) or ())
        or any(not _covered_by_reexports(_clean_symbol_name(sd, k), new_re) for k in getattr(sd, "removed", ()) or ())
        or any(
            not _is_covered_boundary_key(k, sd, old_bnd, old_re, new_wc)
            for k in getattr(sd, "boundary_added", ()) or ()
        )
        or any(
            not _is_covered_boundary_key(k, sd, new_bnd, new_re, old_wc) for k in _boundary_removed_keys(sd, smap, cf)
        )
    )


def _structural_addition_for(
    cf: str,
    smap: _SymbolMapCache,
    *,
    symbol_diff: Any = None,
    moved_from: str | None = None,
    repo_root: Path | None = None,
) -> _StructuralAddition | None:
    """Return the structural additions or public symbol removals of a structurally changed file."""
    old_content, new_content = smap.versions_of(cf)
    if new_content is None:
        if old_content is None:
            return None
        diff = symbol_diff if symbol_diff is not None else smap.diff(cf)
        removed_keys = list(dict.fromkeys([*getattr(diff, "removed", ()), *_boundary_removed_keys(diff, smap, cf)]))
        removed_names = list(dict.fromkeys(_clean_symbol_name(diff, k) for k in removed_keys))
        if not removed_names:
            return None
        reasons = list(dict.fromkeys(f"removed {k[0]} '{_clean_symbol_name(diff, k)}'" for k in removed_keys))
        return _StructuralAddition(cf, reasons, [], False, [], removed_names)
    if moved_from is None and old_content is None:
        diff = smap.diff(cf)
        boundary_added_keys = list(getattr(diff, "boundary_added", ()) or ())
        added_keys = list(dict.fromkeys([*getattr(diff, "added", ()), *boundary_added_keys]))
        raw_boundary_added = (
            boundary_added_keys if hasattr(diff, "boundary_added") else list(getattr(diff, "added", ()))
        )
        return _StructuralAddition(
            cf,
            [f"added file '{cf}'"],
            list(dict.fromkeys(_clean_symbol_name(diff, k) for k in added_keys)),
            True,
            list(dict.fromkeys(_clean_symbol_name(diff, k) for k in raw_boundary_added)),
            [],
        )
    diff = smap.diff(cf, old_from=moved_from) if moved_from else (symbol_diff or smap.diff(cf))
    src_old = moved_from or cf
    still_present = {_clean_symbol_name(diff, k) for k in smap.get(cf, 1)} if smap.supports(cf) else set()
    cur_bnd, cur_re, cur_wc = _boundary_and_reexports(cf, smap, diff, 1, repo_root=repo_root)
    prev_bnd, prev_re, prev_wc = _boundary_and_reexports(src_old, smap, diff, 0, repo_root=repo_root)
    still_present_any = still_present | cur_bnd
    pub_removed_keys = [
        k
        for k in getattr(diff, "removed", ())
        if _clean_symbol_name(diff, k) not in still_present_any
        and not _covered_by_reexports(_clean_symbol_name(diff, k), cur_re)
    ]
    bnd_removed_keys = [
        k
        for k in _boundary_removed_keys(diff, smap, cf, old_from=moved_from)
        if _clean_symbol_name(diff, k) not in cur_bnd
        and not _is_covered_boundary_key(k, diff, cur_bnd, cur_re, prev_wc)
    ]
    removed_keys = list(dict.fromkeys([*pub_removed_keys, *bnd_removed_keys]))
    removed_names = list(dict.fromkeys(_clean_symbol_name(diff, k) for k in removed_keys))
    pub_added_keys = [
        k for k in getattr(diff, "added", ()) if not _covered_by_reexports(_clean_symbol_name(diff, k), prev_re)
    ]
    boundary_added_keys = [
        k
        for k in (getattr(diff, "boundary_added", ()) or ())
        if not _is_covered_boundary_key(k, diff, prev_bnd, prev_re, cur_wc)
    ]
    added_keys = list(dict.fromkeys([*pub_added_keys, *boundary_added_keys]))
    if not added_keys and not removed_names:
        return None
    reasons = list(
        dict.fromkeys(
            [
                *[f"added {k[0]} '{_clean_symbol_name(diff, k)}'" for k in added_keys],
                *[f"removed {k[0]} '{_clean_symbol_name(diff, k)}'" for k in removed_keys],
            ]
        )
    )
    raw_boundary_added = boundary_added_keys if hasattr(diff, "boundary_added") else pub_added_keys
    return _StructuralAddition(
        file=cf,
        reasons=reasons,
        symbol_names=list(dict.fromkeys(_clean_symbol_name(diff, k) for k in added_keys)),
        is_new_file=False,
        boundary_symbol_names=list(dict.fromkeys(_clean_symbol_name(diff, k) for k in raw_boundary_added)),
        removed_symbol_names=removed_names,
    )


def _filter_sibling_relocated_symbols(
    removed_symbol_names: list[str],
    *,
    cf: str,
    cid: str,
    all_comp_mappings: list[tuple[str, str, str]],
    smap: _SymbolMapCache,
    idx: Any = None,
) -> list[str]:
    """Exclude symbols relocated to sibling or child-component source_path files under the same owner (INV-DRIFT-DIFF-AWARE-COVERAGE)."""
    if not removed_symbol_names:
        return []
    cf_norm = cf.replace("\\", "/")
    valid_owner_ids: set[str] = {cid} if cid else set()
    conn = None
    if idx is not None and cid:
        try:
            conn = idx._get_connection()
            child_rows = conn.execute(
                "SELECT source_id FROM edges WHERE target_id = ? AND rel_type = 'part_of';",
                (cid,),
            ).fetchall()
            valid_owner_ids.update(str(r[0]).strip() for r in child_rows if r[0])
        except (sqlite3.Error, OSError) as exc:
            _logger.debug("Skipping child component lookup due to SQLite error: %s", exc)
    present_in_siblings: set[str] = set()
    sibling_imported: set[str] = set()
    has_smap = smap is not None and smap.supports(cf)
    old_defs = {
        (
            re.sub(r"#\d+$", "", str(k[2]).strip())
            if (len(k) >= 3 and str(k[0]) in IAC_CONFIG_SYMBOL_KINDS)
            else _strip_overload_suffix(str(k[2] if len(k) >= 3 else k[-1]))
        )
        for k in (smap.get(cf, 0) if has_smap else ())
    }
    old_boundary = smap.get_boundary(cf, 0) if (has_smap and hasattr(smap, "get_boundary")) else {}
    import_only_removed = {s for s in removed_symbol_names if ("export", "", s) in old_boundary and s not in old_defs}
    for other_cf, other_cid, _ in all_comp_mappings:
        if other_cid not in valid_owner_ids or other_cf.replace("\\", "/") == cf_norm:
            continue
        if not smap.supports(other_cf):
            continue
        sibling_maps = [smap.get(other_cf, 1)]
        if hasattr(smap, "get_boundary"):
            sibling_maps.append(smap.get_boundary(other_cf, 1))
        for sym_map in sibling_maps:
            for key in sym_map:
                parent = str(key[1]) if len(key) >= 3 and key[1] else ""
                raw_name = str(key[2]) if len(key) >= 3 else str(key[-1])
                base = (
                    re.sub(r"#\d+$", "", raw_name.strip())
                    if (len(key) >= 3 and str(key[0]) in IAC_CONFIG_SYMBOL_KINDS)
                    else _strip_overload_suffix(raw_name)
                )
                if base:
                    present_in_siblings.add(base)
                    if parent:
                        present_in_siblings.add(f"{parent}.{base}")
        if import_only_removed and hasattr(smap, "versions_of") and (other_new := smap.versions_of(other_cf)[1]):
            from eidos.core.index.ast.indexer import get_ast_indexer

            for imp_raw in get_ast_indexer().extract_imports(Path(other_cf), other_new):
                leaf = str(imp_raw).strip().rsplit(".", 1)[-1].rsplit("::", 1)[-1].rsplit("/", 1)[-1]
                if leaf:
                    sibling_imported.add(leaf)

    def _remaining_after_filter(candidates: list[str]) -> list[str]:
        return [
            s
            for s in candidates
            if s not in present_in_siblings and not (s in import_only_removed and s in sibling_imported)
        ]

    remaining = _remaining_after_filter(removed_symbol_names)
    if remaining and conn is not None and valid_owner_ids:
        try:
            rows = conn.execute(
                """
                SELECT DISTINCT kind, symbol, parent_symbol FROM code_symbols
                WHERE entity_id IN (SELECT value FROM json_each(?)) AND file_path != ? AND is_test = 0
                  AND kind NOT IN ('namespace', 'http_endpoint', 'http_request');
                """,
                (orjson.dumps(sorted(valid_owner_ids)).decode("utf-8"), cf_norm),
            ).fetchall()
            for r in rows:
                if r["kind"] == "import":
                    if leaf := str(r["symbol"] or "").strip().rsplit(".", 1)[-1].rsplit("::", 1)[-1].rsplit("/", 1)[-1]:
                        sibling_imported.add(leaf)
                    continue
                raw_sym = str(r["symbol"] or "").strip()
                sym = raw_sym if str(r["kind"] or "") in IAC_CONFIG_SYMBOL_KINDS else _strip_overload_suffix(raw_sym)
                parent = str(r["parent_symbol"] or "")
                if sym:
                    present_in_siblings.add(sym)
                    if parent:
                        present_in_siblings.add(f"{parent}.{sym}")
        except (sqlite3.Error, OSError) as exc:
            _logger.debug("Skipping sibling symbol lookup due to SQLite error: %s", exc)
        remaining = _remaining_after_filter(remaining)
    return remaining


def _split_spec(content: str | None) -> tuple[str | None, str]:
    """Split a spec into (raw frontmatter text or None, Markdown body)."""
    return split_frontmatter_and_body(content or "")


def _normalized_body_lines(body: str) -> list[str]:
    """Markdown body lines without HTML comments or blank lines, inner whitespace collapsed."""
    cleaned = strip_markdown_comments(body or "")
    out: list[str] = []
    for raw in cleaned.splitlines():
        line = raw.strip()
        if not line:
            continue
        out.append(_normalize_ws(line))
    return out


def _parse_frontmatter(raw: str | None) -> dict[str, Any] | None:
    """Parsed frontmatter mapping, ``{}`` when absent, ``None`` when it is not valid YAML."""
    if raw is None:
        return {}
    try:
        data = safe_load_yaml(raw)
    except YamlError:
        return None
    if data is None:
        return {}
    return data if isinstance(data, dict) else None


def _spec_frontmatter(content: str | None) -> dict[str, Any]:
    return _parse_frontmatter(_split_spec(content)[0]) or {}


def _canonical(value: Any) -> str:
    return json_dumps(value, sort_keys=True)


def _declared_source_patterns(frontmatter: dict[str, Any]) -> list[str]:
    """Explicit file/glob ownership declared by a spec via ``source_path``."""
    patterns: list[str] = []

    def _add(value: Any) -> None:
        if isinstance(value, str) and value.strip():
            patterns.append(value.strip())
        elif isinstance(value, list):
            for item in value:
                _add(item)

    _add(frontmatter.get("source_path"))
    return patterns


_TRAILING_FILE_EXT_RE = re.compile(r"^(?:\.[A-Za-z0-9_-]+)*\.([A-Za-z0-9]+)(?![A-Za-z0-9_(])")


def _has_non_filename_symbol_match(text: str, pat: re.Pattern[str]) -> bool:
    """Return True if ``pat`` matches ``text`` at any position not followed by a bare filename extension."""
    for m in pat.finditer(text):
        ext_m = _TRAILING_FILE_EXT_RE.match(text[m.end() :])
        if ext_m is not None and ext_m.group(1).lower() in _STALE_SYMBOL_FILE_EXTS:
            continue
        return True
    return False


class _SpecDiffInspector:
    """Per-run, cached inspection of how a modified specification changed (DLT-2026-039)."""

    def __init__(
        self,
        root: Path,
        base_ref: str | None,
        head_ref: str,
        uncommitted: bool,
        merge_base: str | None = None,
        versions_fn: Any = None,
    ) -> None:
        self._root = root
        self._base_ref = base_ref
        self._head_ref = head_ref
        self._uncommitted = uncommitted
        self.merge_base = merge_base
        self._versions_fn = versions_fn
        self._versions: dict[str, tuple[str | None, str | None]] = {}

    def versions(self, spec: str) -> tuple[str | None, str | None]:
        if spec not in self._versions:
            if self._versions_fn is not None:
                self._versions[spec] = self._versions_fn(spec)
            else:
                self._versions[spec] = _get_file_versions(
                    self._root,
                    spec,
                    base_ref=self._base_ref,
                    head_ref=self._head_ref,
                    uncommitted=self._uncommitted,
                    merge_base=self.merge_base,
                )
        return self._versions[spec]

    def is_new_spec(self, spec: str) -> bool:
        old, new = self.versions(spec)
        return old is None and new is not None

    def is_substantive(self, spec: str) -> bool:
        """True when the frontmatter data or the comment/whitespace-normalized body differs."""
        old, new = self.versions(spec)
        if new is None:
            return False
        if old is None:
            return True
        if old == new:
            return False

        spec_lower = spec.lower()
        if spec_lower.endswith(".json"):
            try:
                return _canonical(orjson.loads(old)) != _canonical(orjson.loads(new))
            except (orjson.JSONDecodeError, TypeError, ValueError):
                return _normalize_ws(old) != _normalize_ws(new)

        if spec_lower.endswith((".yaml", ".yml")):
            try:
                return _canonical(safe_load_yaml(old)) != _canonical(safe_load_yaml(new))
            except (YamlError, TypeError, ValueError):
                return _normalize_ws(old) != _normalize_ws(new)

        old_raw, old_body = _split_spec(old)
        new_raw, new_body = _split_spec(new)
        old_fm, new_fm = _parse_frontmatter(old_raw), _parse_frontmatter(new_raw)
        if old_fm is None or new_fm is None:
            fm_changed = _normalize_ws(old_raw or "") != _normalize_ws(new_raw or "")
        else:
            fm_changed = _canonical(old_fm) != _canonical(new_fm)
        if fm_changed:
            return True
        return _normalize_ws(" ".join(_normalized_body_lines(old_body))) != _normalize_ws(
            " ".join(_normalized_body_lines(new_body))
        )

    def declares_at_base(self, spec: str, cf: str) -> bool:
        """True when the spec, at the base revision, already declared ``cf`` via an explicit file or glob pattern."""
        old, _ = self.versions(spec)
        cf_norm = cf.replace("\\", "/").strip("/")
        for p in _declared_source_patterns(_spec_frontmatter(old)):
            p_norm = p.replace("\\", "/").strip("/")
            if (
                any(ch in p_norm for ch in "*?[") or has_brace_glob(p_norm) or p_norm == cf_norm
            ) and match_path_pattern(cf, p) > 0:
                return True
        return False

    def is_anchored(
        self,
        spec: str,
        cf: str,
        symbol_names: list[str],
        *,
        boundary_symbol_names: list[str] | None = None,
    ) -> bool:
        """True when the spec edit changes ownership keys or its added content names the file or a new symbol."""
        old, new = self.versions(spec)
        if old is None:
            return True
        if new is None:
            return False
        old_raw, old_body = _split_spec(old)
        new_raw, new_body = _split_spec(new)
        old_fm, new_fm = _parse_frontmatter(old_raw) or {}, _parse_frontmatter(new_raw) or {}
        if any(_canonical(old_fm.get(k)) != _canonical(new_fm.get(k)) for k in _OWNERSHIP_KEYS):
            return True

        added = list((Counter(_normalized_body_lines(new_body)) - Counter(_normalized_body_lines(old_body))).elements())
        added += [_canonical(v) for k, v in new_fm.items() if _canonical(v) != _canonical(old_fm.get(k))]
        needles = {cf, Path(cf).name, *symbol_names, *(boundary_symbol_names or ())}
        needles.update(
            n.replace(".", "::")
            for n in list(needles)
            if "." in n and n not in (cf, Path(cf).name) and not any(ch in n for ch in (":", "/", "*"))
        )
        patterns = [
            re.compile(
                rf"(?<![A-Za-z0-9_./:-]){re.escape(n)}(?![A-Za-z0-9_/*\[\-]|:[A-Za-z0-9_/*.-])"
                if any(ch in n for ch in (":", "/", "*"))
                else rf"(?<![A-Za-z0-9_-]){re.escape(n)}(?![A-Za-z0-9_\[\-]|:[A-Za-z0-9_/*.-])"
            )
            for n in sorted(needles)
            if n and len(n) >= _MIN_ANCHOR_LEN
        ]
        return any(p.search(line) for line in added for p in patterns)

    def head_content(self, spec: str) -> str | None:
        """Return the head (new) content of ``spec``, falling back to disk when unmodified."""
        old, new = self.versions(spec)
        if new is not None:
            return new
        if old is None:
            for cand in (self._root / spec, self._root / "eidos" / spec):
                if cand.is_file():
                    try:
                        return cand.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        pass
        return None

    def has_stale_removed_symbols(self, spec: str, removed_symbol_names: list[str]) -> bool:
        """True when ``spec`` at head still references any deleted public symbol in ``removed_symbol_names``."""
        if not removed_symbol_names:
            return False
        content = self.head_content(spec)
        if not content:
            return False
        _raw_fm, body = _split_spec(content)
        lines = _normalized_body_lines(body)
        if not lines:
            return False
        spans = [m.group(1) for line in lines for m in re.finditer(r"`([^`]+)`", line)]
        for raw_sym in removed_symbol_names:
            if not raw_sym or len(raw_sym) < _MIN_ANCHOR_LEN:
                continue
            cand_syms = [raw_sym]
            if "." in raw_sym and not any(ch in raw_sym for ch in (":", "/", "*")):
                cand_syms.append(raw_sym.replace(".", "::"))
            for sym in cand_syms:
                has_prose_delim = any(ch in sym for ch in ("_", ".", "::", ":", "/"))
                is_compound = has_prose_delim or "-" in sym or any(c.isupper() for c in sym)
                compound_pat = re.compile(
                    rf"(?<![A-Za-z0-9_./:-]){re.escape(sym)}(?![A-Za-z0-9_/*\[\-]|:[A-Za-z0-9_/*.-])"
                )
                matched = False
                for span in spans:
                    s_clean = span.strip()
                    if s_clean == sym or re.search(rf"(?<![A-Za-z0-9_./:-]){re.escape(sym)}\s*\(", s_clean):
                        matched = True
                        break
                    if is_compound and _has_non_filename_symbol_match(s_clean, compound_pat):
                        matched = True
                        break
                if not matched and has_prose_delim:
                    matched = any(_has_non_filename_symbol_match(line, compound_pat) for line in lines)
                if matched:
                    return True
        return False


def _collect_1hop_spec_targets(
    idx: Any,
    cf: str,
    cid: str,
    spath: str,
    *,
    system_spec_paths: tuple[str, ...] = SYSTEM_LEVEL_SPEC_PATHS,
) -> tuple[set[str], set[str]]:
    """Return (allowed_spec_paths, allowed_entity_ids) within 1 hop of a code file's owners."""
    allowed_paths: set[str] = {spath.replace("\\", "/").lower()}
    allowed_ids: set[str] = {cid.lower()}

    if idx is None:
        return allowed_paths, allowed_ids

    seed_ids: set[str] = {cid}
    resolved_data_by_id: dict[str, dict[str, Any]] = {}
    for m in idx.resolve_symbol_or_path(cf):
        if m.get("type") not in ("tech/container", "tech/component"):
            continue
        eid = m.get("entity_id")
        fp = m.get("file_path")
        if eid:
            seed_ids.add(eid)
            allowed_ids.add(eid.lower())
            if isinstance(m.get("data"), dict):
                resolved_data_by_id.setdefault(eid, m["data"])
        if fp:
            allowed_paths.add(str(fp).replace("\\", "/").lower())

    neighborhoods: dict[str, list[dict[str, Any]]] = {}
    queue = list(seed_ids)
    while queue:
        sid = queue.pop(0)
        if sid not in neighborhoods:
            neighborhoods[sid] = idx.get_k_hop_neighborhood(sid, max_depth=1, min_confidence="derived")
        neighbors = neighborhoods[sid]
        self_node = next((n for n in neighbors if n.get("id") == sid), None)
        self_type = (self_node or {}).get("type", "")
        self_data = (self_node or {}).get("data") or resolved_data_by_id.get(sid) or {}

        if self_type == "tech/component" or (not self_type and sid.startswith("CMP-")):
            parent_cnt = str(self_data.get("container") or "").strip()
            parent_cnt_norm = parent_cnt.replace("\\", "/").lower()
            is_path_ref = "/" in parent_cnt_norm or parent_cnt_norm.endswith(".md")
            if parent_cnt and not is_path_ref and parent_cnt not in seed_ids:
                seed_ids.add(parent_cnt)
                allowed_ids.add(parent_cnt.lower())
                queue.append(parent_cnt)
            for nb in neighbors:
                if nb.get("type") != "tech/container":
                    continue
                nb_id = str(nb.get("id") or "").strip()
                nb_fp = (
                    str(nb.get("file_path") or (nb.get("data") or {}).get("file_path") or "").replace("\\", "/").lower()
                )
                nb_rel = str(nb.get("via_rel_type") or "").strip()
                matches_parent = (
                    (not is_path_ref and nb_id == parent_cnt)
                    or (is_path_ref and nb_rel == "part_of")
                    or (
                        is_path_ref
                        and bool(nb_fp)
                        and (
                            nb_fp == parent_cnt_norm
                            or nb_fp.endswith(f"/{parent_cnt_norm}")
                            or parent_cnt_norm.endswith(f"/{nb_fp}")
                        )
                    )
                )
                if nb_id and matches_parent and nb_id not in seed_ids:
                    seed_ids.add(nb_id)
                    allowed_ids.add(nb_id.lower())
                    if nb_fp:
                        allowed_paths.add(nb_fp)
                    queue.append(nb_id)

    for sid in seed_ids:
        for n in neighborhoods.get(sid, ()):
            nid = n.get("id", "")
            ntype = n.get("type", "")
            ndata = n.get("data", {}) or {}
            if ntype not in ("tech/contract", "product/capability", "tech/container", "tech/component"):
                continue
            if ntype in ("tech/container", "tech/component") and nid not in seed_ids:
                continue
            if nid.startswith("POL-") or nid.startswith("PER-"):
                continue
            if nid:
                allowed_ids.add(nid.lower())
            nfp = n.get("file_path")
            if nfp:
                allowed_paths.add(str(nfp).replace("\\", "/").lower())
            if ntype == "tech/contract" and ndata.get("specification_file"):
                spec_f = ndata["specification_file"]
                for sf in spec_f if isinstance(spec_f, list) else [spec_f]:
                    if isinstance(sf, str) and sf.strip():
                        allowed_paths.add(normalize_rel_path(sf).lower())

    allowed_paths = {p for p in allowed_paths if not _is_system_level_spec(p, system_spec_paths)}
    return allowed_paths, allowed_ids


def _path_in(changed_spec: str, allowed_paths: set[str]) -> bool:
    s_norm = changed_spec.replace("\\", "/").lower().strip("/")
    return any(
        ap
        and (
            s_norm == (ap_norm := ap.replace("\\", "/").lower().strip("/"))
            or s_norm.endswith("/" + ap_norm)
            or ap_norm.endswith("/" + s_norm)
        )
        for ap in allowed_paths
    )


def _relevant_changed_specs(
    changed_specs: list[str],
    allowed_paths: set[str],
    allowed_ids: set[str],
    *,
    system_spec_paths: tuple[str, ...] = SYSTEM_LEVEL_SPEC_PATHS,
) -> list[str]:
    """Modified spec files inside the 1-hop neighborhood of a modified code file (system-level specs excluded)."""
    return [
        s
        for s in changed_specs
        if not _is_system_level_spec(s.replace("\\", "/").lower(), system_spec_paths)
        and _path_in(s.replace("\\", "/").lower(), allowed_paths)
    ]


def _spec_coverage_verdict(
    changed_specs: list[str],
    allowed_paths: set[str],
    allowed_ids: set[str],
    *,
    addition: _StructuralAddition | None = None,
    removed_symbol_names_override: list[str] | None = None,
    owner_spec: str = "",
    inspector: _SpecDiffInspector | None = None,
    system_spec_paths: tuple[str, ...] = SYSTEM_LEVEL_SPEC_PATHS,
) -> tuple[bool, str | None, list[str]]:
    """Decide whether modified specs cover a code file; returns ``(covered, rejection_rule, rejected_specs)``."""
    relevant = _relevant_changed_specs(
        changed_specs,
        allowed_paths,
        allowed_ids,
        system_spec_paths=system_spec_paths,
    )
    if not relevant:
        return False, None, []

    if inspector is not None:
        substantive = [s for s in relevant if inspector.is_substantive(s)]
        if not substantive:
            return False, "trivial_spec_diff", relevant
    else:
        substantive = relevant

    if addition is None or not owner_spec or inspector is None:
        return True, None, []

    effective_removed = (
        removed_symbol_names_override if removed_symbol_names_override is not None else addition.removed_symbol_names
    )
    if effective_removed:
        stale_specs = (
            [owner_spec] if owner_spec and inspector.has_stale_removed_symbols(owner_spec, effective_removed) else []
        )
        if stale_specs:
            return False, "stale_removed_symbol", stale_specs

    owner_norm = owner_spec.replace("\\", "/").lower()
    owner_changed = [s for s in substantive if s.replace("\\", "/").lower() == owner_norm]
    if addition.is_new_file:
        owner_is_new = any(inspector.is_new_spec(s) for s in owner_changed)
        needs_anchor = not owner_is_new and not inspector.declares_at_base(owner_spec, addition.file)
        if needs_anchor and not any(
            inspector.is_anchored(s, addition.file, addition.symbol_names) for s in owner_changed
        ):
            return False, "missing_anchor", relevant
        return True, None, []

    boundary_syms = addition.symbol_names if addition.boundary_symbol_names is None else addition.boundary_symbol_names
    if (
        boundary_syms
        and not owner_changed
        and not any(
            inspector.is_new_spec(s)
            or inspector.is_anchored(
                s,
                addition.file,
                addition.symbol_names,
                boundary_symbol_names=boundary_syms,
            )
            for s in substantive
        )
    ):
        return False, "missing_anchor", relevant
    return True, None, []


def _resolve_bound_design_ids(idx: Any, cf: str, owner_ids: set[str]) -> set[str]:
    """Resolve the design clients (CLT-*) and design systems (DS-*) bound to a frontend file via the graph."""
    bound: set[str] = set()
    if idx is None:
        return bound
    for m in idx.resolve_symbol_or_path(cf):
        if m.get("type") in ("design/client", "design/system") and m.get("entity_id"):
            bound.add(m["entity_id"])
    expanded_owners = set(owner_ids)
    for oid in list(owner_ids):
        for n in idx.get_k_hop_neighborhood(oid, max_depth=1, min_confidence="derived"):
            ntype = n.get("type")
            nid = n.get("id")
            rel = n.get("via_rel_type") or n.get("relationship")
            if ntype in ("design/client", "design/system") and nid:
                bound.add(nid)
            elif (
                nid
                and ntype in ("tech/container", "product/capability")
                and rel in ("part_of", "contains_component", "implements", "implemented_by")
            ):
                expanded_owners.add(nid)
    for oid in expanded_owners - owner_ids:
        for n in idx.get_k_hop_neighborhood(oid, max_depth=1, min_confidence="derived"):
            if n.get("type") in ("design/client", "design/system") and n.get("id"):
                bound.add(n["id"])
    return bound


def _resolve_token_manifest_path(tok: str, fp: str, *, repo_root: Path | None = None) -> str:
    """Resolve a design system's ``tokens.manifest`` path relative to ``Path(fp).parent`` unless already rooted."""
    tok_raw, fp_norm = tok.strip().replace("\\", "/"), fp.strip().replace("\\", "/")
    fp_dir = posixpath.dirname(fp_norm)
    tok_norm = posixpath.normpath(tok_raw).removeprefix("./")
    fp_low = fp_norm.lower()
    design_idx = fp_low.find("/design/")
    spec_prefix = (
        fp_norm[:design_idx]
        if design_idx > 0
        else ("" if fp_low.startswith("design/") else (fp_norm.split("/", 1)[0] if "/" in fp_norm else ""))
    )
    rel_candidate = (posixpath.normpath(posixpath.join(fp_dir, tok_raw)) if fp_dir else tok_norm).removeprefix("./")
    is_explicit_relative = tok_raw.startswith(("./", "../")) or tok_raw in (".", "..")
    spec_pref_low = spec_prefix.lower().rstrip("/")
    spec_pref_base = posixpath.basename(spec_pref_low) if spec_pref_low else ""
    tok_norm_low = tok_norm.lower()
    if (
        not is_explicit_relative
        and "/" in tok_norm
        and (
            (bool(spec_pref_low) and tok_norm_low.startswith(f"{spec_pref_low}/"))
            or (bool(spec_pref_base) and tok_norm_low.startswith(f"{spec_pref_base}/"))
            or tok_norm_low.startswith("eidos/")
        )
    ):
        return tok_norm
    if repo_root is not None and not is_explicit_relative and not tok_raw.startswith("/"):
        for cand in (
            rel_candidate,
            posixpath.normpath(posixpath.join(spec_prefix, tok_norm)) if spec_prefix else "",
            tok_norm if "/" in tok_norm else "",
        ):
            if cand and not cand.startswith("..") and (repo_root / cand).is_file():
                return cand
    return rel_candidate


def _collect_design_subgraph(
    design_entities: list[dict[str, Any]],
    bound_ids: set[str],
    *,
    repo_root: Path | None = None,
) -> tuple[set[str], set[str]]:
    """Return (spec_paths, entity_ids) of the design subgraph owned by the bound CLT-*/DS-* entities."""
    by_id: dict[str, dict[str, Any]] = {
        str(eid): e for e in design_entities if isinstance((eid := e.get("id")), str) and eid
    }

    def _clean_rel_posix(raw: str) -> str:
        norm = posixpath.normpath(raw.replace("\\", "/"))
        while norm.startswith("./"):
            norm = norm[2:]
        return norm.lstrip("/").lower()

    fp_by_id: dict[str, str] = {
        eid: _clean_rel_posix(str(e.get("file_path") or "")) for eid, e in by_id.items() if e.get("file_path")
    }

    def _resolve_design_ref(raw_ref: Any, source_fp: str = "") -> str | None:
        if not isinstance(raw_ref, str):
            return None
        ref = raw_ref.strip()
        if not ref:
            return None
        if ref in by_id:
            return ref
        ref_norm = ref.replace("\\", "/")
        candidates: list[str] = []
        if source_fp and not ref_norm.startswith("/"):
            src_dir = posixpath.dirname(source_fp.replace("\\", "/"))
            joined = posixpath.normpath(posixpath.join(src_dir, ref_norm)) if src_dir else posixpath.normpath(ref_norm)
            if joined and not joined.startswith(".."):
                candidates.append(_clean_rel_posix(joined))
        cleaned = posixpath.normpath(ref_norm)
        if cleaned and not cleaned.startswith(".."):
            cleaned_norm = _clean_rel_posix(cleaned)
            if cleaned_norm not in candidates:
                candidates.append(cleaned_norm)
        for cand in candidates:
            for eid, efp in fp_by_id.items():
                if efp == cand:
                    return eid
            suffix_hits = [eid for eid, efp in fp_by_id.items() if efp.endswith("/" + cand) or cand.endswith("/" + efp)]
            if len(suffix_hits) == 1:
                return suffix_hits[0]
        return None

    ids = {b for b in bound_ids if b in by_id}
    changed = True
    while changed:
        changed = False
        for eid in list(ids):
            e = by_id.get(eid, {})
            e_fp = str(e.get("file_path") or "")
            candidates: list[Any] = [
                e.get("design_system"),
                e.get("extends"),
            ]
            for ref in candidates:
                resolved = _resolve_design_ref(ref, e_fp)
                if resolved and resolved not in ids:
                    ids.add(resolved)
                    changed = True

    paths: set[str] = set()
    sub_ids: set[str] = set(ids)
    client_owned_refs: set[str] = set()
    for eid in ids:
        e = by_id[eid]
        fp = str(e.get("file_path") or "").replace("\\", "/")
        if fp:
            paths.add(fp.lower())
        if e.get("type") == "design/system":
            raw_tokens = e.get("tokens")
            tokens = raw_tokens if isinstance(raw_tokens, dict) else {}
            tok = tokens.get("manifest")
            if isinstance(tok, str) and tok.strip() and fp:
                tok_path = _resolve_token_manifest_path(tok, fp, repo_root=repo_root)
                paths.add(tok_path.replace("\\", "/").lower())
        if e.get("type") == "design/client":
            for key in ("screens", "flows"):
                for ref in e.get(key, []) or []:
                    if isinstance(ref, str) and ref.strip():
                        r_clean = ref.strip().replace("\\", "/")
                        resolved_ref = _resolve_design_ref(r_clean, fp)
                        if resolved_ref:
                            sub_ids.add(resolved_ref)
                            target_fp = str(by_id[resolved_ref].get("file_path") or "").replace("\\", "/")
                            if target_fp:
                                paths.add(target_fp.lower())
                        else:
                            client_owned_refs.add(r_clean.lower())
                            paths.add(r_clean.lower())

    systems = {i for i in ids if by_id[i].get("type") == "design/system"}
    clients = {i for i in ids if by_id[i].get("type") == "design/client"}
    changed = True
    while changed:
        changed = False
        for e in design_entities:
            eid = e.get("id")
            if not eid or eid in sub_ids:
                continue
            etype = e.get("type")
            fp = str(e.get("file_path") or "").replace("\\", "/")
            fp_low = fp.lower()
            member = False
            if etype == "design/ui-component":
                ds_ref = _resolve_design_ref(e.get("design_system"), fp)
                impl_ref = _resolve_design_ref(e.get("implements"), fp)
                member = ds_ref in systems or impl_ref in sub_ids
            elif etype in ("design/screen", "design/flow"):
                if eid.lower() in client_owned_refs or (
                    fp_low and any(fp_low == r or fp_low.endswith("/" + r) for r in client_owned_refs)
                ):
                    member = True
                elif etype == "design/flow" and e.get("flow_type") != "cross_client":
                    step_clients = [
                        _resolve_design_ref(s.get("client"), fp) or str(s.get("client")).strip()
                        for s in (e.get("steps") or [])
                        if isinstance(s, dict) and isinstance(s.get("client"), str) and str(s.get("client")).strip()
                    ]
                    member = bool(step_clients) and all(c in clients for c in step_clients)
            if member:
                sub_ids.add(eid)
                if fp_low:
                    paths.add(fp_low)
                changed = True
    return paths, sub_ids
