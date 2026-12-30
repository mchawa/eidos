"""Polyglot wildcard/glob re-export expansion, aliased/2-statement barrel tracking, and same-package/namespace consumer helpers (CMP-DRIFT-DETECTOR)."""

from __future__ import annotations

import ast
import contextlib
import posixpath
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any, ClassVar

from eidos.core.index.ast.iac import IAC_CONFIG_SYMBOL_KINDS
from eidos.core.index.ast.indexer import get_ast_indexer
from eidos.core.index.ast.lexers import blank_comments_outside_strings, parse_sg_root
from eidos.core.index.ast.preprocess import (
    _extract_python_dunder_all_from_source,
    _parse_python_ast,
)
from eidos.core.index.ast_diff import boundary_symbol_map, public_symbol_map
from eidos.core.index.sync.code_graph import (
    _resolve_rust_import_file,
    build_module_to_file_map,
    resolve_import_target_file,
)
from eidos.core.index.sync.ts_config import (
    _match_ts_paths_rule,
    _resolve_nearest_ts_config_lazy,
)
from eidos.vcs.consumers_symbols import (
    _JS_TS_EXTS,
    _MIN_SYMBOL_TOKEN_LEN,
    _NAMESPACE_EXTS,
    _extract_python_top_level_assigns,
    _FileChangeSummary,
    _inspect_js_ts_default_and_aliases,
    _is_python_dunder,
    _is_wildcard_reexport_key,
    _JsTsImportBinding,
    _norm_path,
)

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


def _covered_by_reexports(clean_name: str, reexports: set[str]) -> bool:
    """True when ``clean_name`` or its enclosing top-level symbol is present as a boundary re-export."""
    return clean_name in reexports or ("." in clean_name and clean_name.split(".", 1)[0] in reexports)


_BARREL_FILENAMES = frozenset(
    {
        "__init__.py",
        "index.ts",
        "index.tsx",
        "index.mts",
        "index.cts",
        "index.js",
        "index.jsx",
        "index.mjs",
        "index.cjs",
        "mod.rs",
        "lib.rs",
    }
)
_WILDCARD_REEXPORT_RE = re.compile(r"(?:export\s+\*\s+from\b|import\s+\*|\bpub(?:\s*\([^)]*\))?\s+use\b[^;]*::\s*\*)")


def _extract_rust_pub_wildcard_keys(raw_text: str) -> list[str]:
    """Return ``<mod>::*`` keys for public Rust ``pub use ...::*;`` wildcard re-export declarations."""
    if not raw_text or "*" not in raw_text or "use" not in raw_text:
        return []
    keys: list[str] = []
    seen: set[str] = set()
    with contextlib.suppress(RuntimeError, ValueError):
        rs_root = parse_sg_root(raw_text, "rust").root()

        def _walk_wc(node: Any, prefix: str = "") -> None:
            nk = node.kind()
            if nk == "use_wildcard":
                raw_txt = node.text().strip()
                mod_part = raw_txt[:-3].strip() if raw_txt.endswith("::*") else raw_txt.rstrip("*").rstrip(":").strip()
                full_mod = f"{prefix}::{mod_part}" if (prefix and mod_part) else (mod_part or prefix)
                if full_mod:
                    wc_key = f"{full_mod}::*"
                    if wc_key not in seen:
                        seen.add(wc_key)
                        keys.append(wc_key)
            elif nk == "scoped_use_list":
                p_node, l_node = node.field("path"), node.field("list")
                p_txt = p_node.text().strip() if p_node is not None else ""
                next_prefix = f"{prefix}::{p_txt}" if (prefix and p_txt) else (p_txt or prefix)
                if l_node is not None:
                    _walk_wc(l_node, next_prefix)
            elif nk == "use_list":
                for ch in node.children():
                    if ch.kind() in ("use_wildcard", "scoped_use_list", "use_list"):
                        _walk_wc(ch, prefix)

        for udecl in rs_root.find_all(kind="use_declaration"):
            vis_node = next((c for c in udecl.children() if c.kind() == "visibility_modifier"), None)
            if vis_node is None or re.fullmatch(r"pub\s*\(\s*(?:in\s+)?self\s*\)", vis_node.text().strip()):
                continue
            if (arg := udecl.field("argument")) is not None:
                _walk_wc(arg)
    return keys


def _resolve_rust_wildcard_target(
    norm_cf: str,
    wc_key: str,
    known: set[str],
    repo_root: Path | None,
) -> str | None:
    """Resolve a Rust ``<mod>::*`` wildcard key from ``norm_cf`` to its target module file path."""
    raw_mod = wc_key[:-3].lstrip(":").strip() if wc_key.endswith("::*") else ""
    if not raw_mod:
        return None
    rust_specs = (
        [raw_mod]
        if (raw_mod in ("crate", "self", "super") or raw_mod.startswith(("crate::", "self::", "super::")))
        else [f"self::{raw_mod}", f"crate::{raw_mod}", raw_mod]
    )
    for rspec in rust_specs:
        target = _resolve_rust_import_file(norm_cf, rspec, known)
        if target and target != norm_cf:
            return target
    if repo_root is None:
        return None
    root_res = repo_root.resolve()
    segs = [s for s in raw_mod.split("::") if s]
    base_name = posixpath.basename(norm_cf)
    src_dir = posixpath.dirname(norm_cf)
    is_mod_root = base_name in ("lib.rs", "main.rs", "mod.rs")
    mod_dir = src_dir if is_mod_root else posixpath.splitext(norm_cf)[0]
    crate_dir = src_dir
    cur = src_dir
    while cur:
        if (repo_root / cur / "lib.rs").is_file() or (repo_root / cur / "main.rs").is_file():
            crate_dir = cur
            break
        cur = posixpath.dirname(cur)
    base_dirs: list[tuple[str, list[str]]] = []
    if segs and segs[0] == "crate":
        base_dirs.append((crate_dir, segs[1:]))
    elif segs and segs[0] == "self":
        base_dirs.append((mod_dir, segs[1:]))
    elif segs and segs[0] == "super":
        n_super = 0
        while n_super < len(segs) and segs[n_super] == "super":
            n_super += 1
        ups = n_super if is_mod_root else (n_super - 1)
        parts = [p for p in src_dir.split("/") if p]
        if ups <= len(parts):
            base_dirs.append(("/".join(parts[: len(parts) - ups]), segs[n_super:]))
    elif segs:
        base_dirs.append((mod_dir, segs))
        if crate_dir != mod_dir:
            base_dirs.append((crate_dir, segs))
    rs_probes: list[str] = []
    for bdir, rel_segs in base_dirs:
        if rel_segs:
            prefix = f"{bdir}/{'/'.join(rel_segs)}".strip("/") if bdir else "/".join(rel_segs)
            rs_probes.extend([f"{prefix}.rs", f"{prefix}/mod.rs"])
        else:
            rs_probes.extend([f"{bdir}/mod.rs" if bdir else "mod.rs", f"{bdir}/lib.rs" if bdir else "lib.rs"])
    for raw_p in rs_probes:
        cand_rel = _norm_path(raw_p)
        if not cand_rel or cand_rel == norm_cf or cand_rel.startswith(".."):
            continue
        if cand_rel in known:
            return cand_rel
        cand_fs = repo_root / cand_rel
        with contextlib.suppress(OSError, ValueError):
            if cand_fs.is_file() and cand_fs.resolve().is_relative_to(root_res):
                return cand_rel
    return None


def _barrel_reexport_tokens(sym_name: str, sym_tok: str) -> set[str]:
    """Return candidate tokens a named re-export barrel may mention for ``sym_name`` (leaf + enclosing type names)."""
    tokens: set[str] = set()
    if sym_tok:
        tokens.add(sym_tok)
    parent_part = ""
    if "." in sym_name:
        parent_part = sym_name.rsplit(".", 1)[0].strip()
    elif "::" in sym_name:
        parent_part = sym_name.rsplit("::", 1)[0].strip()
    if parent_part:
        for seg in re.split(r"::|\.", parent_part):
            clean_seg = seg.strip().lower()
            if len(clean_seg) >= _MIN_SYMBOL_TOKEN_LEN:
                tokens.add(clean_seg)
    return tokens


def _is_facade_candidate(mid_file: str, mid_owner: str, target_file: str, target_owner: str) -> bool:
    """True when ``mid_file`` is an eligible 1-hop re-export barrel or same-package/component facade."""
    if posixpath.basename(mid_file).lower() in _BARREL_FILENAMES:
        return True
    if mid_owner and target_owner and mid_owner == target_owner:
        return True
    return posixpath.dirname(mid_file) == posixpath.dirname(target_file)


def _is_wildcard_barrel(idx: Any, mid_file: str, *, target_file: str | None = None) -> bool:
    """True when a barrel file contains wildcard re-export syntax (``export * from``, ``import *``, ``pub use ...::*``)."""
    if posixpath.basename(mid_file).lower() not in _BARREL_FILENAMES:
        return False
    root = getattr(idx, "root", None)
    if root is None:
        return False
    barrel_path = Path(root) / mid_file
    if not barrel_path.is_file():
        return False
    with contextlib.suppress(OSError):
        raw_text = barrel_path.read_text(encoding="utf-8", errors="replace")
        if mid_file.lower().endswith(".rs"):
            wc_keys = _extract_rust_pub_wildcard_keys(raw_text)
            if not wc_keys:
                return False
            if target_file is None:
                return True
            norm_mid = _norm_path(mid_file)
            norm_tgt = _norm_path(target_file)
            return any(
                _resolve_rust_wildcard_target(norm_mid, wk, {norm_mid, norm_tgt}, Path(root)) == norm_tgt
                for wk in wc_keys
            )
        return bool(_WILDCARD_REEXPORT_RE.search(raw_text))
    return False


def _expand_polyglot_wildcard_reexports(
    cf: str,
    reexports: set[str],
    smap: Any,
    side: int,
    *,
    repo_root: Path | None = None,
    known_files: set[str] | None = None,
    ts_context: Any = None,
    by_key: dict[str, set[str]] | None = None,
    _visited: set[str] | None = None,
) -> set[str]:
    """Expand JS/TS ``*:<spec>``, Python ``*:<mod>``, and Rust ``<mod>::*`` wildcard re-exports into target symbol names."""
    wc_keys = [r for r in reexports if _is_wildcard_reexport_key(r)]
    if not wc_keys or smap is None or not hasattr(smap, "get_boundary"):
        return set(reexports)
    norm_cf = _norm_path(cf)
    visited = set(_visited or ())
    if norm_cf in visited or len(visited) >= 6:
        return set(reexports)
    visited.add(norm_cf)

    expanded = set(reexports)
    suffix = Path(norm_cf).suffix.lower()
    raw_versions: dict[str, Any] = getattr(smap, "_versions", {}) or {}
    norm_versions = {_norm_path(k): k for k in raw_versions}
    known = set(norm_versions) | {_norm_path(k) for k in (known_files or ())}
    root_res = repo_root.resolve() if repo_root is not None else None

    def _probe_rel_candidates(probes: Iterable[str]) -> str | None:
        for raw_p in probes:
            cand_rel = _norm_path(raw_p)
            if not cand_rel or cand_rel == norm_cf or cand_rel.startswith(".."):
                continue
            if cand_rel in known:
                return cand_rel
            if repo_root is not None and root_res is not None:
                cand_fs = repo_root / cand_rel
                with contextlib.suppress(OSError, ValueError):
                    if cand_fs.is_file() and cand_fs.resolve().is_relative_to(root_res):
                        return cand_rel
        return None

    def _read_target_source(target_rel: str) -> str | None:
        if target_rel in norm_versions:
            return smap.versions_of(norm_versions[target_rel])[side]
        if repo_root is not None and root_res is not None:
            cand_fs = repo_root / target_rel
            with contextlib.suppress(OSError, ValueError):
                if cand_fs.is_file() and cand_fs.resolve().is_relative_to(root_res):
                    return cand_fs.read_text(encoding="utf-8", errors="replace")
        return None

    def _js_ts_probes_for(base_rel: str) -> list[str]:
        exts = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
        probes = [base_rel] if Path(base_rel).suffix else []
        stem = base_rel.rsplit(".", 1)[0] if base_rel.endswith((".js", ".jsx", ".mjs", ".cjs")) else base_rel
        probes.extend(stem + ext for ext in exts)
        probes.extend(f"{stem}/index{ext}" for ext in exts)
        return probes

    def _collect_bmap_names(
        target_rel: str,
        bmap: dict[tuple[Any, ...], str],
        *,
        skip_default: bool = False,
        skip_names: set[str] | frozenset[str] = frozenset(),
        skip_private: bool = False,
    ) -> set[str]:
        direct: set[str] = set()
        nested_wcs: set[str] = set()
        for k in bmap:
            if len(k) >= 3 and k[1]:
                continue
            c = _clean_symbol_name(None, k)
            if not c or (skip_default and (c == "default" or c in skip_names)) or (skip_private and c.startswith("_")):
                continue
            if _is_wildcard_reexport_key(c):
                nested_wcs.add(c)
            else:
                direct.add(c)
        if nested_wcs:
            nested_exp = _expand_polyglot_wildcard_reexports(
                target_rel,
                nested_wcs,
                smap,
                side,
                repo_root=repo_root,
                known_files=known,
                ts_context=ts_context,
                _visited=visited,
            )
            direct.update(
                n
                for n in nested_exp
                if not _is_wildcard_reexport_key(n)
                and not (skip_default and n == "default")
                and not (skip_private and n.startswith("_"))
            )
        return direct

    py_mod_map = build_module_to_file_map(known) if suffix == ".py" else {}
    for wc_key in wc_keys:
        target: str | None = None
        if suffix in _JS_TS_EXTS and wc_key.startswith("*:"):
            spec = wc_key[2:].strip()
            if not spec:
                continue
            target = resolve_import_target_file(norm_cf, spec, known, {}, repo_root=repo_root, ts_context=ts_context)
            if not target and repo_root is not None:
                if spec.startswith("."):
                    base = posixpath.normpath(posixpath.join(posixpath.dirname(norm_cf), spec))
                    target = _probe_rel_candidates(_js_ts_probes_for(base))
                else:
                    ts_cfg = _resolve_nearest_ts_config_lazy(repo_root, norm_cf)
                    if ts_cfg is not None:
                        cand_bases: list[str] = []
                        matched_rule = _match_ts_paths_rule(ts_cfg, spec)
                        if matched_rule is not None:
                            targets_tpl, wc_val = matched_rule
                            cand_bases.extend(tpl.replace("*", wc_val, 1) if "*" in tpl else tpl for tpl in targets_tpl)
                        if ts_cfg.base_url is not None and not spec.startswith("/"):
                            cand_bases.append(posixpath.join(ts_cfg.base_url, spec) if ts_cfg.base_url else spec)
                        for cb in cand_bases:
                            target = _probe_rel_candidates(_js_ts_probes_for(cb))
                            if target:
                                break
            if not target or target == norm_cf:
                continue
            t_src: str | None = None
            if target in norm_versions:
                t_bmap: dict[tuple[Any, ...], str] | None = smap.get_boundary(norm_versions[target], side)
                if t_bmap:
                    t_src = _read_target_source(target)
            else:
                t_src = _read_target_source(target)
                t_bmap = boundary_symbol_map(t_src, target) if t_src is not None else None
            if t_bmap:
                default_only_names: set[str] = set()
                if t_src and ("default" in t_src or "module.exports" in t_src):
                    has_def, def_name, def_also_named, _aliases, _has_def_reexp = _inspect_js_ts_default_and_aliases(
                        t_src, Path(target).suffix.lower()
                    )
                    if has_def and def_name and not def_also_named:
                        default_only_names.add(def_name)
                direct_names = _collect_bmap_names(target, t_bmap, skip_default=True, skip_names=default_only_names)
                expanded.update(direct_names)
                if by_key is not None:
                    by_key.setdefault(wc_key, set()).update(direct_names)

        elif suffix == ".py" and wc_key.startswith("*:"):
            spec = wc_key[2:].strip()
            if not spec:
                continue
            target = resolve_import_target_file(norm_cf, spec, known, py_mod_map, repo_root=repo_root)
            if not target and repo_root is not None:
                probes: list[str] = []
                if spec.startswith("."):
                    level = len(spec) - len(spec.lstrip("."))
                    rem = spec[level:].replace(".", "/")
                    parts = [p for p in norm_cf.split("/")[:-1] if p]
                    if level - 1 <= len(parts):
                        base = "/".join(parts[: len(parts) - (level - 1)])
                        cand = f"{base}/{rem}".strip("/") if rem else base
                        probes = [f"{cand}.py", f"{cand}/__init__.py"] if cand else ["__init__.py"]
                else:
                    rem = spec.replace(".", "/")
                    probes = [f"{rem}.py", f"{rem}/__init__.py", f"src/{rem}.py", f"src/{rem}/__init__.py"]
                target = _probe_rel_candidates(probes)
            if not target or target == norm_cf or (t_src := _read_target_source(target)) is None:
                continue
            py_all = _extract_python_dunder_all_from_source(t_src)
            if py_all is not None:
                direct_names = {n for n in py_all if n and not _is_python_dunder(n)}
            else:
                if target in norm_versions:
                    raw_t = norm_versions[target]
                    merged_bmap = {
                        **(smap.get(raw_t, side) if hasattr(smap, "get") else {}),
                        **smap.get_boundary(raw_t, side),
                    }
                else:
                    merged_bmap = {**public_symbol_map(t_src, target), **boundary_symbol_map(t_src, target)}
                direct_names = _collect_bmap_names(target, merged_bmap, skip_private=True)
                for aname, _, _ in _extract_python_top_level_assigns(t_src) or ():
                    if not aname.startswith("_"):
                        direct_names.add(aname)
            expanded.update(direct_names)
            if by_key is not None:
                by_key.setdefault(wc_key, set()).update(direct_names)

        elif suffix == ".rs" and wc_key.endswith("::*"):
            target = _resolve_rust_wildcard_target(norm_cf, wc_key, known, repo_root)
            if not target or target == norm_cf:
                continue
            t_bmap = (
                smap.get_boundary(norm_versions[target], side)
                if target in norm_versions
                else (
                    boundary_symbol_map(t_src, target) if (t_src := _read_target_source(target)) is not None else None
                )
            )
            if t_bmap:
                direct_names = _collect_bmap_names(target, t_bmap)
                expanded.update(direct_names)
                if by_key is not None:
                    by_key.setdefault(wc_key, set()).update(direct_names)

    return expanded


def _extract_py_rs_reexport_aliases(raw_text: str, suffix: str) -> tuple[dict[str, set[str]], set[str]]:
    """Extract ``(orig -> {alias, ...}, unaliased_exports)`` for Python and Rust barrel/facade files."""
    aliases: dict[str, set[str]] = {}
    unaliased: set[str] = set()
    if suffix == ".py":
        try:
            tree = _parse_python_ast(raw_text)
        except (SyntaxError, ValueError):
            return aliases, unaliased
        local_to_orig: dict[str, str] = {}

        def _walk_py_stmts(stmts: list[ast.stmt]) -> None:
            for stmt in stmts:
                if isinstance(stmt, ast.ImportFrom):
                    for al in stmt.names:
                        if al.name == "*":
                            continue
                        if al.asname and al.asname != al.name:
                            aliases.setdefault(al.name, set()).add(al.asname)
                            local_to_orig[al.asname] = al.name
                        else:
                            unaliased.add(al.name)
                            local_to_orig[al.name] = al.name
                elif isinstance(stmt, ast.Import):
                    for al in stmt.names:
                        leaf = al.name.rsplit(".", 1)[-1]
                        if al.asname and al.asname != leaf:
                            aliases.setdefault(leaf, set()).add(al.asname)
                            local_to_orig[al.asname] = leaf
                elif isinstance(stmt, ast.Assign) and isinstance(stmt.value, ast.Name):
                    if orig := local_to_orig.get(stmt.value.id):
                        for tgt in stmt.targets:
                            if isinstance(tgt, ast.Name) and tgt.id != orig and not tgt.id.startswith("_"):
                                aliases.setdefault(orig, set()).add(tgt.id)
                elif isinstance(stmt, (ast.If, ast.Try, ast.TryStar)):
                    for sub in (
                        stmt.body,
                        stmt.orelse,
                        *(h.body for h in getattr(stmt, "handlers", ())),
                        getattr(stmt, "finalbody", ()),
                    ):
                        _walk_py_stmts(list(sub))

        _walk_py_stmts(tree.body)
        return aliases, unaliased

    if suffix == ".rs" and "use" in raw_text:
        with contextlib.suppress(RuntimeError, ValueError):
            rs_root = parse_sg_root(raw_text, "rust").root()

            def _walk_rs_use(node: Any, parent_leaf: str = "") -> None:
                nk = node.kind()
                if nk == "use_as_clause":
                    p_node, a_node = node.field("path"), node.field("alias")
                    alias_txt = a_node.text().strip() if a_node is not None else ""
                    if p_node is None or not alias_txt or alias_txt == "_":
                        return
                    orig_txt = (
                        (p_node.field("name").text().strip() if p_node.field("name") is not None else "")
                        if p_node.kind() == "scoped_identifier"
                        else p_node.text().strip()
                    )
                    orig_txt = parent_leaf if orig_txt == "self" else orig_txt
                    if orig_txt:
                        if alias_txt != orig_txt:
                            aliases.setdefault(orig_txt, set()).add(alias_txt)
                        else:
                            unaliased.add(orig_txt)
                elif nk in ("identifier", "scoped_identifier"):
                    name_n = node.field("name") if nk == "scoped_identifier" else node
                    rname = name_n.text().strip() if name_n is not None else ""
                    if rname and rname not in ("self", "super", "crate", "_", "*"):
                        unaliased.add(rname)
                elif nk == "scoped_use_list":
                    p_node, l_node = node.field("path"), node.field("list")
                    next_leaf = ""
                    if p_node is not None:
                        path_node = p_node.field("name") if p_node.kind() == "scoped_identifier" else p_node
                        next_leaf = path_node.text().strip() if path_node is not None else ""
                    if l_node is not None:
                        _walk_rs_use(l_node, next_leaf)
                elif nk == "use_list":
                    for ch in node.children():
                        if ch.kind() == "self" and parent_leaf not in ("", "self", "super", "crate"):
                            unaliased.add(parent_leaf)
                        elif ch.kind() in (
                            "identifier",
                            "scoped_identifier",
                            "use_as_clause",
                            "scoped_use_list",
                            "use_list",
                        ):
                            _walk_rs_use(ch, parent_leaf)

            for udecl in rs_root.find_all(kind="use_declaration"):
                vis_node = next((c for c in udecl.children() if c.kind() == "visibility_modifier"), None)
                if vis_node is None or re.fullmatch(r"pub\s*\(\s*(?:in\s+)?self\s*\)", vis_node.text().strip()):
                    continue
                if (arg := udecl.field("argument")) is not None:
                    _walk_rs_use(arg)
    return aliases, unaliased


def _get_py_rs_reexport_aliases(
    mid_file: str,
    idx_root: Path | None,
    cache: dict[str, tuple[dict[str, set[str]], set[str]]],
) -> tuple[dict[str, set[str]], set[str]]:
    """Return cached ``(aliases, unaliased)`` re-export maps for a Python or Rust barrel file."""
    if mid_file in cache:
        return cache[mid_file]
    mid_suffix = Path(mid_file).suffix.lower()
    if mid_suffix not in (".py", ".rs") or idx_root is None:
        res: tuple[dict[str, set[str]], set[str]] = ({}, set())
        cache[mid_file] = res
        return res
    try:
        raw_text = (idx_root / mid_file).read_text(encoding="utf-8", errors="replace")
    except OSError:
        res = ({}, set())
    else:
        res = _extract_py_rs_reexport_aliases(raw_text, mid_suffix)
    cache[mid_file] = res
    return res


def _add_same_package_and_namespace_edges(
    *,
    summaries: dict[str, _FileChangeSummary],
    versions: dict[str, tuple[str | None, str | None]],
    idx_root: Path | None,
    go_files_by_dir: dict[str, Any],
    ns_to_files: dict[str, set[str]],
    file_declared_ns: dict[str, set[str]],
    file_owner: dict[str, str],
    importers_by_target: dict[str, dict[str, tuple[int, str, bool]]],
) -> set[tuple[str, str]]:
    """Add symbol-scoped same-package (Go) and same-namespace (Java/Kotlin/C#) sibling edges."""
    norm_versions = {_norm_path(k): v for k, v in versions.items()}
    go_pkg_cache: dict[str, str | None] = {}

    def _go_package_name(rel_file: str) -> str | None:
        if rel_file in go_pkg_cache:
            return go_pkg_cache[rel_file]
        pkg_name: str | None = None
        src_txt: str | None = None
        if rel_file in norm_versions:
            old_v, new_v = norm_versions[rel_file]
            src_txt = new_v if new_v is not None else old_v
        elif idx_root is not None:
            with contextlib.suppress(OSError):
                src_txt = (idx_root / rel_file).read_text(encoding="utf-8", errors="replace")
        if src_txt:
            cleaned_go = blank_comments_outside_strings(src_txt, ".go")
            m_pkg = re.search(r"^\s*package\s+([A-Za-z_][A-Za-z0-9_]*)\b", cleaned_go, re.MULTILINE)
            if m_pkg:
                pkg_name = m_pkg.group(1)
        go_pkg_cache[rel_file] = pkg_name
        return pkg_name

    same_pkg_edges: set[tuple[str, str]] = set()
    ast_indexer = get_ast_indexer()
    for target_file in summaries:
        if target_file.endswith(".go") and not target_file.endswith("_test.go"):
            target_pkg = _go_package_name(target_file)
            for sib in go_files_by_dir.get(posixpath.dirname(target_file), ()):
                if sib == target_file:
                    continue
                sib_pkg = _go_package_name(sib)
                if target_pkg and sib_pkg and target_pkg != sib_pkg:
                    continue
                bucket = importers_by_target.setdefault(target_file, {})
                if sib not in bucket:
                    bucket[sib] = (1, file_owner.get(sib, ""), True)
                    same_pkg_edges.add((sib, target_file))
        elif target_file.endswith(_NAMESPACE_EXTS):
            target_is_cs = target_file.endswith(".cs")
            target_ns_set = set(file_declared_ns.get(target_file, ()))
            if target_file in norm_versions:
                old_v, _new_v = norm_versions[target_file]
                if old_v:
                    target_ns_set.update(ast_indexer.extract_declared_namespaces(target_file, old_v))
            for ns_name in sorted(target_ns_set):
                for sib in sorted(ns_to_files.get(ns_name, ())):
                    if sib == target_file or not sib.endswith(_NAMESPACE_EXTS):
                        continue
                    if sib.endswith(".cs") != target_is_cs:
                        continue
                    bucket = importers_by_target.setdefault(target_file, {})
                    if sib not in bucket:
                        bucket[sib] = (1, file_owner.get(sib, ""), True)
                        same_pkg_edges.add((sib, target_file))
    return same_pkg_edges


def _has_surviving_pkg_or_namespace_sibling(
    target_file: str,
    summary: _FileChangeSummary,
    deleted_files: set[str],
    go_files_by_dir: dict[str, Any],
    ns_to_files: dict[str, set[str]],
) -> bool:
    """True when a deleted doc-only Go or namespace file has a non-deleted sibling in its package/namespace."""
    if target_file.endswith(".go"):
        sibs = go_files_by_dir.get(posixpath.dirname(target_file), ())
        return any(s != target_file and s not in deleted_files for s in sibs)
    if summary.deleted_namespaces:
        return any(
            sf != target_file and sf not in deleted_files
            for ns in summary.deleted_namespaces
            for sf in ns_to_files.get(ns, ())
        )
    return False


def _collect_facade_candidates(
    *,
    summaries: dict[str, _FileChangeSummary],
    importers_by_target: dict[str, dict[str, tuple[int, str, bool]]],
    file_owner: dict[str, str],
    same_pkg_edges: set[tuple[str, str]],
    excluded_diff_files: set[str],
) -> tuple[set[str], dict[str, list[tuple[str, int, str]]]]:
    """Collect candidate token files (1-hop + 2-hop barrel/facade importers) and eligible 1-hop facades."""
    candidate_token_files: set[str] = set()
    facade_candidates: dict[str, list[tuple[str, int, str]]] = {}
    for target_file, summary in summaries.items():
        direct_importers = importers_by_target.get(target_file, {})
        target_owner = file_owner.get(target_file, "")
        for src_file, (line_no, src_ent, _is_ns) in direct_importers.items():
            candidate_token_files.add(src_file)
            if (
                not summary.is_deleted
                and (src_file, target_file) not in same_pkg_edges
                and _is_facade_candidate(src_file, src_ent, target_file, target_owner)
                and src_file in importers_by_target
            ):
                facade_candidates.setdefault(target_file, []).append((src_file, line_no, src_ent))
                for hop2_file in importers_by_target[src_file]:
                    if hop2_file not in excluded_diff_files and hop2_file != target_file:
                        candidate_token_files.add(hop2_file)
    return candidate_token_files, facade_candidates


class _ReadOnlySmapStub:
    """Minimal ``smap`` adapter allowing wildcard expansion against on-disk files when ``smap`` is None."""

    _versions: ClassVar[dict[str, Any]] = {}

    @staticmethod
    def get_boundary(_cf: str, _side: int) -> dict[tuple[Any, ...], str]:
        return {}


def _resolve_barrel_propagated_symbols(
    *,
    idx: Any,
    idx_root: Path | None,
    mid_file: str,
    summary: _FileChangeSummary,
    mid_binding: _JsTsImportBinding | None,
    tokens_by_file: dict[str, set[str]],
    excluded_diff_files: set[str],
    smap: Any,
    py_rs_alias_cache: dict[str, tuple[dict[str, set[str]], set[str]]],
) -> list[tuple[str, str, str, str, set[str]]]:
    """Compute propagated ``(orig_sym, exposed_sym, exposed_tok, exposed_exact, orig_kinds)`` tuples across a barrel."""
    propagated: list[tuple[str, str, str, str, set[str]]] = []
    seen_prop: set[tuple[str, str]] = set()

    def _add_prop(orig_s: str, exp_s: str, exp_t: str, exp_ex: str, kinds: set[str]) -> None:
        pk = (orig_s, exp_s)
        if pk not in seen_prop:
            seen_prop.add(pk)
            propagated.append((orig_s, exp_s, exp_t, exp_ex, kinds))

    if mid_binding is not None and not mid_binding.has_dynamic_or_cjs:
        if mid_binding.reexported:
            for sym_name, _sym_tok in summary.symbol_tokens.items():
                is_member = "." in sym_name or "::" in sym_name
                root_name = sym_name.split(".", 1)[0] if is_member else sym_name
                suffix_part = sym_name[len(root_name) :] if is_member else ""
                sym_exact = summary.symbol_exact_tokens.get(sym_name, "")
                exposed_roots: set[str] = set()
                if root_name in mid_binding.reexported:
                    exposed_roots.update(mid_binding.reexported[root_name])
                if (
                    root_name == "default" or root_name in summary.default_export_symbols
                ) and "default" in mid_binding.reexported:
                    exposed_roots.update(mid_binding.reexported["default"])
                for exp_root in sorted(exposed_roots):
                    exp_sym = f"{exp_root}{suffix_part}"
                    exp_exact = exp_root if (not is_member or sym_exact == root_name) else sym_exact
                    _add_prop(sym_name, exp_sym, exp_exact.lower(), exp_exact, summary.symbol_kinds[sym_name])
            if summary.default_export_removed and "default" in mid_binding.reexported:
                def_orig = summary.default_export_symbol or "default"
                for exp_root in sorted(mid_binding.reexported["default"]):
                    _add_prop(def_orig, exp_root, exp_root.lower(), exp_root, {"symbol_removed"})
        if mid_binding.namespace_exports:
            for ns_name in sorted(mid_binding.namespace_exports):
                for sym_name, sym_tok in summary.symbol_tokens.items():
                    if sym_name == "default":
                        continue
                    sym_exact = summary.symbol_exact_tokens.get(sym_name, "")
                    _add_prop(sym_name, f"{ns_name}.{sym_name}", sym_tok, sym_exact, summary.symbol_kinds[sym_name])
        if mid_binding.has_wildcard_reexport:
            for sym_name, sym_tok in summary.symbol_tokens.items():
                if sym_name == "default":
                    continue
                sym_exact = summary.symbol_exact_tokens.get(sym_name, "")
                _add_prop(sym_name, sym_name, sym_tok, sym_exact, summary.symbol_kinds[sym_name])
        if (
            mid_binding.has_namespace
            and not mid_binding.has_wildcard_reexport
            and not mid_binding.namespace_exports
            and not mid_binding.reexported
        ):
            mid_tokens = tokens_by_file.get(mid_file, set())
            for sym_name, sym_tok in summary.symbol_tokens.items():
                if any(tok in mid_tokens for tok in _barrel_reexport_tokens(sym_name, sym_tok)):
                    sym_exact = summary.symbol_exact_tokens.get(sym_name, "")
                    _add_prop(sym_name, sym_name, sym_tok, sym_exact, summary.symbol_kinds[sym_name])
    elif mid_file.lower().endswith(".rs"):
        py_rs_aliases, py_rs_unaliased = _get_py_rs_reexport_aliases(mid_file, idx_root, py_rs_alias_cache)
        rs_wc_exported: set[str] = set()
        if idx_root is not None:
            with contextlib.suppress(OSError):
                raw_rs = (Path(idx_root) / mid_file).read_text(encoding="utf-8", errors="replace")
                rs_wc_keys = _extract_rust_pub_wildcard_keys(raw_rs)
                if rs_wc_keys:
                    eff_smap = smap if (smap is not None and hasattr(smap, "get_boundary")) else _ReadOnlySmapStub()
                    wc_set = set(rs_wc_keys)
                    for side in (0, 1):
                        exp = _expand_polyglot_wildcard_reexports(
                            mid_file, wc_set, eff_smap, side, repo_root=Path(idx_root)
                        )
                        rs_wc_exported.update(n for n in exp if not _is_wildcard_reexport_key(n))
        for sym_name, sym_tok in summary.symbol_tokens.items():
            sym_exact = summary.symbol_exact_tokens.get(sym_name, "")
            is_member = "." in sym_name or "::" in sym_name
            sep = "::" if "::" in sym_name and "." not in sym_name else "."
            root_name = sym_name.split(sep, 1)[0] if is_member else sym_name
            suffix_part = sym_name[len(root_name) :] if is_member else ""
            if root_name in rs_wc_exported or sym_name in rs_wc_exported or root_name in py_rs_unaliased:
                _add_prop(sym_name, sym_name, sym_tok, sym_exact, summary.symbol_kinds[sym_name])
            for alias in sorted(py_rs_aliases.get(root_name, ())):
                exp_sym = f"{alias}{suffix_part}"
                exp_exact = alias if (not is_member or sym_exact == root_name) else sym_exact
                _add_prop(sym_name, exp_sym, exp_exact.lower(), exp_exact, summary.symbol_kinds[sym_name])
    elif _is_wildcard_barrel(idx, mid_file):
        py_rs_aliases, _py_rs_unaliased = _get_py_rs_reexport_aliases(mid_file, idx_root, py_rs_alias_cache)
        for sym_name, sym_tok in summary.symbol_tokens.items():
            sym_exact = summary.symbol_exact_tokens.get(sym_name, "")
            _add_prop(sym_name, sym_name, sym_tok, sym_exact, summary.symbol_kinds[sym_name])
            is_member = "." in sym_name or "::" in sym_name
            sep = "::" if "::" in sym_name and "." not in sym_name else "."
            root_name = sym_name.split(sep, 1)[0] if is_member else sym_name
            suffix_part = sym_name[len(root_name) :] if is_member else ""
            for alias in sorted(py_rs_aliases.get(root_name, ())):
                exp_sym = f"{alias}{suffix_part}"
                exp_exact = alias if (not is_member or sym_exact == root_name) else sym_exact
                _add_prop(sym_name, exp_sym, exp_exact.lower(), exp_exact, summary.symbol_kinds[sym_name])
    else:
        mid_tokens = tokens_by_file.get(mid_file, set())
        py_rs_aliases, py_rs_unaliased = _get_py_rs_reexport_aliases(mid_file, idx_root, py_rs_alias_cache)
        for sym_name, sym_tok in summary.symbol_tokens.items():
            if not any(tok in mid_tokens for tok in _barrel_reexport_tokens(sym_name, sym_tok)):
                continue
            sym_exact = summary.symbol_exact_tokens.get(sym_name, "")
            is_member = "." in sym_name or "::" in sym_name
            sep = "::" if "::" in sym_name and "." not in sym_name else "."
            root_name = sym_name.split(sep, 1)[0] if is_member else sym_name
            suffix_part = sym_name[len(root_name) :] if is_member else ""
            aliases_for_root = py_rs_aliases.get(root_name)
            if aliases_for_root:
                for alias in sorted(aliases_for_root):
                    exp_sym = f"{alias}{suffix_part}"
                    exp_exact = alias if (not is_member or sym_exact == root_name) else sym_exact
                    _add_prop(sym_name, exp_sym, exp_exact.lower(), exp_exact, summary.symbol_kinds[sym_name])
                if root_name in py_rs_unaliased:
                    _add_prop(sym_name, sym_name, sym_tok, sym_exact, summary.symbol_kinds[sym_name])
            else:
                _add_prop(sym_name, sym_name, sym_tok, sym_exact, summary.symbol_kinds[sym_name])

    if (
        propagated
        and mid_file in excluded_diff_files
        and smap is not None
        and hasattr(smap, "get_boundary")
        and smap.supports(mid_file)
    ):
        mid_old_boundary = {_clean_symbol_name(None, bk) for bk in smap.get_boundary(mid_file, 0)}
        if mid_old_boundary:
            propagated = [
                item
                for item in propagated
                if not (
                    item[4] == {"symbol_added"}
                    and (
                        _covered_by_reexports(item[0], mid_old_boundary)
                        or _covered_by_reexports(item[1], mid_old_boundary)
                    )
                )
            ]
    return propagated
