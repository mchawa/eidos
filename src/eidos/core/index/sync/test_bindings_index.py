"""Test-file binding discovery, repo-containment path validation, and invariant coverage indexing (CMP-INCREMENTAL-SYNC-ENGINE)."""

from __future__ import annotations

import contextlib
import hashlib
import os
import sqlite3
from pathlib import Path
from typing import Any

import orjson

from eidos.core.index.ast.indexer import extract_test_file_cache_payload
from eidos.core.index.ast.preprocess import matches_bound_test_symbol
from eidos.core.index.graph.storage import (
    escape_sql_like,
    json_dumps,
    parse_json_dict,
    upsert_edge,
)
from eidos.core.index.sync.code_graph import (
    _CODE_EXTS,
    _SOURCE_AST_MEM_CACHE,
    _TEST_BINDING_MEM_CACHE,
    _can_use_ast_mem_cache,
    _find_import_line,
    _normalize_rel_path,
    _upsert_file_tokens_fts,
    store_code_symbols,
)
from eidos.core.workspace.config import load_repo_config_with_errors
from eidos.core.workspace.project import (
    _PLACEHOLDER_PATHS,
    _is_dir_excluded_by_patterns,
    _safe_is_dir,
    _safe_is_file,
    _safe_resolve_or_none,
    discover_nested_subproject_prefixes,
    expand_brace_globs,
    has_brace_glob,
    is_excluded_by_config,
    is_test_binding_path_allowed,
    normalize_rel_path,
    parse_test_binding,
)


def _is_absolute_or_drive_path(raw: str) -> bool:
    """Return True when ``raw`` is empty, contains NUL, is absolute, or carries a drive/UNC anchor."""
    if not raw or "\x00" in raw or raw.startswith(("/", "\\")):
        return True
    if len(raw) >= 2 and raw[0].isalpha() and raw[1] == ":":
        return True
    p = Path(raw)
    return p.is_absolute() or bool(p.anchor)


def _is_under_nested_prefixes(rel_path: str, nested_prefixes: tuple[str, ...]) -> bool:
    """Return True when ``rel_path`` equals or lies beneath any nested subproject prefix."""
    if not rel_path or not nested_prefixes:
        return False
    return any(
        rel_path == (np := pref.rstrip("/")) or rel_path.startswith(f"{np}/")
        for pref in nested_prefixes
        if pref.rstrip("/")
    )


def _read_file_stat_bytes(p_file: Path) -> tuple[os.stat_result, bytes] | None:
    """Return ``(stat_result, raw_bytes)`` for ``p_file``, or ``None`` if unreadable or broken."""
    try:
        return p_file.stat(), p_file.read_bytes()
    except OSError:
        return None


def _is_allowed_test_binding_for_repo(
    tb_rel: str,
    repo_root: Path,
    root_res: Path,
    *,
    eidos_dir: Path | None = None,
    repo_config: Any = None,
    nested_prefixes: tuple[str, ...] = (),
) -> tuple[bool, Path | None, str]:
    """Validate ``tb_rel`` is repo-contained, non-excluded, and outside nested monorepo subprojects."""
    allowed, abs_p = is_test_binding_path_allowed(
        tb_rel,
        repo_root,
        eidos_dir=eidos_dir,
        repo_config=repo_config,
    )
    if not allowed or abs_p is None:
        return False, None, ""
    norm_rel = abs_p.relative_to(root_res).as_posix()
    norm_input = _normalize_rel_path(tb_rel)
    if _is_under_nested_prefixes(norm_rel, nested_prefixes) or _is_under_nested_prefixes(norm_input, nested_prefixes):
        return False, None, ""
    return True, abs_p, norm_rel


def _declared_invariant_test_binding_files(
    conn: sqlite3.Connection,
    repo_root: Path | None = None,
    *,
    eidos_dir: Path | None = None,
    repo_config: Any = None,
    nested_prefixes: tuple[str, ...] | None = None,
) -> set[str]:
    """Return normalized repo-relative paths explicitly targeted by active spec invariant ``test_binding`` fields."""
    files: set[str] = set()
    root_res = repo_root.resolve() if repo_root is not None else None
    eff_cfg = repo_config
    eff_nested: tuple[str, ...] = ()
    if repo_root is not None and root_res is not None:
        if eff_cfg is None and (eidos_dir is not None or (root_res / "eidos" / "eidos.yaml").exists()):
            eff_cfg, _ = load_repo_config_with_errors(eidos_dir=eidos_dir, repo_root=root_res)
        eff_nested = (
            nested_prefixes
            if nested_prefixes is not None
            else discover_nested_subproject_prefixes(root_res, repo_config=eff_cfg)
        )
    for row in conn.execute("SELECT data_json FROM entities WHERE type = 'invariant';").fetchall():
        tb_raw = str(parse_json_dict(row[0]).get("test_binding") or "").strip()
        parsed = parse_test_binding(tb_raw, allow_bare_file=True) if tb_raw else None
        if parsed is None or not parsed[0]:
            continue
        if repo_root is not None and root_res is not None:
            ok, _, norm_rel = _is_allowed_test_binding_for_repo(
                parsed[0],
                repo_root,
                root_res,
                eidos_dir=eidos_dir,
                repo_config=eff_cfg,
                nested_prefixes=eff_nested,
            )
            if ok and norm_rel:
                files.add(norm_rel)
        elif ".." not in parsed[0].split("/"):
            files.add(_normalize_rel_path(parsed[0]))
    return files


def _delete_test_binding_artifacts(conn: sqlite3.Connection, rel_path: str) -> None:
    """Remove cached test-binding rows, ``test_binding`` mappings, and ``asserts`` edges for ``rel_path``."""
    conn.execute("DELETE FROM test_binding_cache WHERE file_path = ?;", (rel_path,))
    conn.execute("DELETE FROM symbol_mappings WHERE symbol = ? AND kind = 'test_binding';", (rel_path,))
    prefix_like = f"{escape_sql_like(rel_path)}::%"
    conn.execute(
        "DELETE FROM edges WHERE rel_type = 'asserts' AND (source_id = ? OR source_id LIKE ? ESCAPE '\\');",
        (rel_path, prefix_like),
    )


def _resolve_contained_code_file(
    p_file: Path,
    root_res: Path,
    *,
    ws_exclude: tuple[str, ...] = (),
    nested_prefixes: tuple[str, ...] = (),
) -> tuple[Path, str] | None:
    """Resolve ``p_file`` strictly inside ``root_res`` and reject broken, escaping, nested, or excluded targets."""
    res_p = _safe_resolve_or_none(p_file)
    if res_p is None or res_p == root_res or not _safe_is_file(res_p):
        return None
    root_s = str(root_res)
    root_pref = root_s if root_s.endswith(("/", "\\")) else root_s + os.sep
    root_pref_nc = os.path.normcase(root_pref)
    res_s = str(res_p)
    if not os.path.normcase(res_s).startswith(root_pref_nc):
        return None
    target_rel = res_s[len(root_pref) :].replace("\\", "/")
    if _is_under_nested_prefixes(target_rel, nested_prefixes):
        return None
    if ws_exclude and is_excluded_by_config(target_rel, ws_exclude):
        return None
    p_s = str(p_file)
    if ".." not in p_file.parts and os.path.normcase(p_s).startswith(root_pref_nc):
        link_rel = p_s[len(root_pref) :].replace("\\", "/")
        if link_rel != target_rel:
            if _is_under_nested_prefixes(link_rel, nested_prefixes):
                return None
            if ws_exclude and is_excluded_by_config(link_rel, ws_exclude):
                return None
    return res_p, target_rel


def _resolve_contained_prefix_steps(parts: list[str], root_res: Path) -> Path | None:
    """Walk path segments step-by-step on disk, rejecting any intermediate symlink that escapes ``root_res``."""
    cur = root_res
    for seg in parts:
        cur = cur / seg
        res = _safe_resolve_or_none(cur)
        if res is None or not res.is_relative_to(root_res):
            return None
        cur = res
    return cur


def _collapse_clean_rel_segments(raw_rel: str) -> str:
    """Collapse empty and ``.`` segments without altering literal ``[segment]`` routes or wildcards."""
    return "/".join(seg for seg in raw_rel.split("/") if seg and seg != ".")


def _nested_prefixes_from_dir_strs(nested_dir_strs: set[str], root_res: Path) -> tuple[str, ...]:
    """Derive normalized POSIX nested-subproject prefixes from resolved nested directory strings."""
    prefixes: list[str] = []
    for nd in sorted(nested_dir_strs):
        p_nd = Path(os.path.normpath(nd))
        try:
            rel = p_nd.relative_to(root_res).as_posix().strip("/")
        except ValueError:
            res_nd = _safe_resolve_or_none(p_nd)
            if res_nd is None or not res_nd.is_relative_to(root_res):
                continue
            rel = res_nd.relative_to(root_res).as_posix().strip("/")
        if rel and rel != ".":
            prefixes.append(f"{rel}/")
    return tuple(prefixes)


def _resolve_test_include_target(
    rel_cand: str,
    root_res: Path,
    nested_dir_strs: set[str],
    nested_prefixes: tuple[str, ...],
    ws_exclude: tuple[str, ...],
    *,
    allow_file: bool = True,
) -> tuple[str, bool] | None:
    """Validate and canonicalize a ``workspace.tests.include`` dir or file target inside ``root_res``.

    Rejects targets when either the lexical path or the resolved target path escapes ``root_res``,
    matches ``ws_exclude``, or lies under a nested subproject. Returns ``(resolved_norm_path, is_dir)``.
    """
    parts = [seg for seg in rel_cand.split("/") if seg and seg != "."]
    if not parts or any(seg == ".." for seg in parts):
        return None
    lex_rel = "/".join(parts)
    lex_full = os.path.normpath(os.path.join(str(root_res), lex_rel))
    resolved = _resolve_contained_prefix_steps(parts, root_res)
    if resolved is None or resolved == root_res or not resolved.is_relative_to(root_res):
        return None
    is_dir = _safe_is_dir(resolved)
    is_file = (not is_dir) and allow_file and _safe_is_file(resolved)
    if not is_dir and not is_file:
        return None
    res_full = os.path.normpath(str(resolved))
    res_rel = resolved.relative_to(root_res).as_posix()
    if lex_full in nested_dir_strs or res_full in nested_dir_strs:
        return None
    if _is_under_nested_prefixes(lex_rel, nested_prefixes) or _is_under_nested_prefixes(res_rel, nested_prefixes):
        return None
    if ws_exclude:
        if is_dir:
            if _is_dir_excluded_by_patterns(lex_rel, ws_exclude) or _is_dir_excluded_by_patterns(res_rel, ws_exclude):
                return None
        elif is_excluded_by_config(lex_rel, ws_exclude) or is_excluded_by_config(res_rel, ws_exclude):
            return None
    return res_full, is_dir


def _validate_contained_spec_path(
    raw_path: str,
    root_res: Path,
    *,
    allow_glob: bool = False,
    ws_exclude: tuple[str, ...] = (),
    nested_prefixes: tuple[str, ...] = (),
    strip_trailing_slash: bool = True,
    preserve_symlink: bool = False,
) -> str | None:
    """Validate and normalize a spec-declared repo-relative path or glob inside ``root_res``.

    Rejects placeholders (``TBD``, ``N/A``, ``None``), absolute paths, parent-traversal escapes,
    symlink escapes, nested subproject paths, and ``workspace.exclude`` paths while preserving
    literal Next.js/SvelteKit bracketed route segments such as ``[locale]``.
    """
    raw = str(raw_path or "").strip()
    if not raw or raw.upper() in _PLACEHOLDER_PATHS or _is_absolute_or_drive_path(raw):
        return None
    norm_keep = normalize_rel_path(raw, strip_leading_slash=False, strip_trailing_slash=False)
    has_trailing_slash = norm_keep.endswith("/")
    norm_stripped = norm_keep.rstrip("/")
    if (
        not norm_stripped
        or norm_stripped == "."
        or norm_stripped.upper() in _PLACEHOLDER_PATHS
        or _is_absolute_or_drive_path(norm_stripped)
    ):
        return None

    expanded_items = expand_brace_globs(norm_stripped) if has_brace_glob(norm_stripped) else [norm_stripped]
    if not expanded_items or (
        not allow_glob and (len(expanded_items) != 1 or any(ch in expanded_items[0] for ch in "*?"))
    ):
        return None

    all_excluded = bool(ws_exclude or nested_prefixes)
    for exp in expanded_items:
        exp_s = exp.strip().rstrip("/")
        if not exp_s or exp_s == "." or exp_s.upper() in _PLACEHOLDER_PATHS or _is_absolute_or_drive_path(exp_s):
            return None
        raw_parts = [seg for seg in exp_s.split("/") if seg]
        if any(seg == ".." for seg in raw_parts):
            return None
        clean_parts = [seg for seg in raw_parts if seg != "."]
        if not clean_parts:
            return None
        clean_exp = "/".join(clean_parts)
        if any(ch in clean_exp for ch in "*?"):
            if not allow_glob:
                return None
            lit_parts: list[str] = []
            for part in clean_parts:
                if any(ch in part for ch in "*?"):
                    break
                lit_parts.append(part)
            if lit_parts:
                lex_pref = "/".join(lit_parts)
                pref_res = _resolve_contained_prefix_steps(lit_parts, root_res)
                if pref_res is None:
                    return None
                rel_pref = pref_res.relative_to(root_res).as_posix() if pref_res != root_res else ""
                if _is_under_nested_prefixes(lex_pref, nested_prefixes) or _is_under_nested_prefixes(
                    rel_pref, nested_prefixes
                ):
                    continue
                if ws_exclude and (
                    _is_dir_excluded_by_patterns(lex_pref, ws_exclude)
                    or (rel_pref and _is_dir_excluded_by_patterns(rel_pref, ws_exclude))
                ):
                    continue
            all_excluded = False
        else:
            abs_cand = _resolve_contained_prefix_steps(clean_parts, root_res)
            if abs_cand is None or abs_cand == root_res:
                return None
            rel_cand = abs_cand.relative_to(root_res).as_posix()
            if _is_under_nested_prefixes(clean_exp, nested_prefixes) or _is_under_nested_prefixes(
                rel_cand, nested_prefixes
            ):
                continue
            is_cand_dir = _safe_is_dir(abs_cand)
            if ws_exclude and (
                is_excluded_by_config(clean_exp, ws_exclude)
                or is_excluded_by_config(rel_cand, ws_exclude)
                or (
                    is_cand_dir
                    and (
                        _is_dir_excluded_by_patterns(clean_exp, ws_exclude)
                        or _is_dir_excluded_by_patterns(rel_cand, ws_exclude)
                    )
                )
            ):
                continue
            all_excluded = False

    if all_excluded:
        return None
    if not allow_glob and len(expanded_items) == 1:
        single_parts = [seg for seg in expanded_items[0].strip().rstrip("/").split("/") if seg and seg != "."]
        abs_single = _resolve_contained_prefix_steps(single_parts, root_res)
        if abs_single is None or abs_single == root_res:
            return None
        if preserve_symlink and _safe_is_file(abs_single):
            lex_single = "/".join(single_parts)
            p_cand = root_res / lex_single
            if p_cand.is_symlink():
                return lex_single
        return abs_single.relative_to(root_res).as_posix()
    collapsed = _collapse_clean_rel_segments(norm_stripped)
    if not collapsed:
        return None
    if len(expanded_items) == 1:
        raw_parts = [seg for seg in collapsed.split("/") if seg and seg != "."]
        static_prefix: list[str] = []
        glob_tail: list[str] = []
        for idx_seg, seg in enumerate(raw_parts):
            if any(ch in seg for ch in "*?["):
                glob_tail = raw_parts[idx_seg:]
                break
            static_prefix.append(seg)
        if static_prefix:
            abs_pref = _resolve_contained_prefix_steps(static_prefix, root_res)
            if (
                abs_pref is not None
                and abs_pref != root_res
                and (
                    _safe_is_dir(abs_pref)
                    or (not glob_tail and _safe_is_file(abs_pref) and not (root_res / collapsed).is_symlink())
                )
            ):
                canon_pref = abs_pref.relative_to(root_res).as_posix()
                collapsed = f"{canon_pref}/{'/'.join(glob_tail)}" if glob_tail else canon_pref
    return collapsed if (strip_trailing_slash or not has_trailing_slash) else f"{collapsed}/"


def index_test_bindings(
    conn: sqlite3.Connection,
    ast_idx: Any,
    test_path: Path,
    rel_test: str,
    sha: str = "",
    raw_bytes: bytes | None = None,
    mtime_ns: int | None = None,
) -> None:
    """Persist 'file::func' -> INV-* test-binding edges and test_binding_cache row for a single test file."""
    prefix_like = f"{escape_sql_like(rel_test)}::%"
    conn.execute(
        "DELETE FROM edges WHERE rel_type = 'asserts' AND source_id LIKE ? ESCAPE '\\';",
        (prefix_like,),
    )
    conn.execute(
        "DELETE FROM symbol_mappings WHERE symbol = ? AND kind = 'test_binding';",
        (rel_test,),
    )
    if mtime_ns is None:
        with contextlib.suppress(OSError):
            mtime_ns = test_path.stat().st_mtime_ns
        if mtime_ns is None:
            mtime_ns = 0
    if raw_bytes is None:
        with contextlib.suppress(OSError):
            raw_bytes = test_path.read_bytes()
    content = raw_bytes.decode("utf-8", errors="replace") if raw_bytes is not None else ""
    if not sha and raw_bytes is not None:
        sha = hashlib.sha256(raw_bytes).hexdigest()

    use_cache = bool(sha) and _can_use_ast_mem_cache(ast_idx)
    cache_key = (type(ast_idx), str(test_path.resolve()), sha) if use_cache else None
    cached_payload = _TEST_BINDING_MEM_CACHE.get(cache_key) if cache_key is not None else None
    functions: dict[str, list[str]] | None = None
    functions_json = ""
    file_tokens_json = ""
    if cached_payload is not None:
        functions, functions_json, file_tokens_json = cached_payload
    elif use_cache:
        row = conn.execute(
            "SELECT sha256, functions_json, file_tokens_json FROM test_binding_cache WHERE file_path = ?;",
            (rel_test,),
        ).fetchone()
        if row is not None and row[0] == sha:
            with contextlib.suppress(ValueError, TypeError):
                functions = orjson.loads(row[1])
                functions_json = row[1]
                file_tokens_json = row[2]
                if cache_key is not None:
                    _TEST_BINDING_MEM_CACHE[cache_key] = (functions, functions_json, file_tokens_json)
    if functions is None:
        functions, _file_tokens_list, functions_json, file_tokens_json = extract_test_file_cache_payload(
            rel_test, content, ast_idx
        )
        if cache_key is not None:
            _TEST_BINDING_MEM_CACHE[cache_key] = (functions, functions_json, file_tokens_json)

    conn.execute(
        """
        INSERT OR REPLACE INTO test_binding_cache
        (file_path, mtime_ns, sha256, functions_json, file_tokens_json)
        VALUES (?, ?, ?, ?, ?);
        """,
        (rel_test, mtime_ns, sha, functions_json, file_tokens_json),
    )
    if test_path.suffix.lower() in _CODE_EXTS:
        src_cache_key = (type(ast_idx), "test", str(test_path.resolve()), sha) if use_cache else None
        src_cached = _SOURCE_AST_MEM_CACHE.get(src_cache_key) if src_cache_key is not None else None
        if src_cached is not None:
            test_symbols = list(src_cached[0])
            test_imports: list[Any] = list(src_cached[1])
            test_references: list[Any] = list(src_cached[2])
        else:
            test_symbols = (
                list(ast_idx.extract_symbols(test_path, content)) if hasattr(ast_idx, "extract_symbols") else []
            )
            raw_test_imports = (
                ast_idx.extract_imports(test_path, content) if hasattr(ast_idx, "extract_imports") else []
            )
            test_imports = [(imp, _find_import_line(content, imp)) for imp in raw_test_imports]
            test_references = (
                list(ast_idx.extract_references(test_path, content)) if hasattr(ast_idx, "extract_references") else []
            )
            if src_cache_key is not None:
                _SOURCE_AST_MEM_CACHE[src_cache_key] = (
                    list(test_symbols),
                    list(test_imports),
                    list(test_references),
                )
        known_test_names = {s.name for s in test_symbols} | {
            f"{s.parent_symbol}::{s.name}" for s in test_symbols if s.parent_symbol
        }
        if test_path.suffix.lower() == ".php":
            known_test_names.update(
                f"{s.parent_symbol.rsplit(chr(92), 1)[-1]}::{s.name}" for s in test_symbols if s.parent_symbol
            )
        if functions:
            from eidos.core.index.ast.indexer import CodeSymbol

            php_spans: dict[str, tuple[int, int]] = {}
            is_php_test = test_path.suffix.lower() == ".php"
            if is_php_test:
                from eidos.core.index.ast.php import extract_php_test_spans

                php_spans = {name: (start, end) for name, start, end, _ in extract_php_test_spans(content)}
            for fn_key in functions:
                bare_fn = fn_key.split("::")[-1] if "::" in fn_key else fn_key
                if fn_key not in known_test_names and (is_php_test or bare_fn not in known_test_names):
                    lstart, lend = php_spans.get(fn_key, (1, 1))
                    sym_name = fn_key if is_php_test else bare_fn
                    test_symbols.append(
                        CodeSymbol(
                            name=sym_name,
                            kind="function",
                            file_path=rel_test,
                            line_start=lstart,
                            line_end=lend,
                        )
                    )
                    known_test_names.add(sym_name)
        store_code_symbols(
            conn,
            rel_test,
            ["tests"],
            test_symbols,
            imports=test_imports,
            is_test=True,
            references=test_references,
        )
    else:
        store_code_symbols(conn, rel_test, [], [])
    _upsert_file_tokens_fts(conn, rel_test, "code/test", content)
    for test_name, fn_tokens in functions.items():
        identifier = f"{rel_test}::{test_name}"
        for inv_id in fn_tokens:
            if not inv_id.startswith("INV-"):
                continue
            upsert_edge(conn, identifier, inv_id, "asserts", "ast_symbol", identifier)
            conn.execute(
                "INSERT OR IGNORE INTO symbol_mappings VALUES (?, ?, 'test_binding');",
                (rel_test, inv_id),
            )
            inv_row = conn.execute("SELECT data_json FROM entities WHERE id = ?", (inv_id,)).fetchone()
            if inv_row:
                idata = parse_json_dict(inv_row["data_json"])
                idata["has_test_coverage"] = True
                if identifier not in idata.get("matching_tests", []):
                    idata.setdefault("matching_tests", []).append(identifier)
                conn.execute(
                    "UPDATE entities SET data_json = ? WHERE id = ?",
                    (json_dumps(idata), inv_id),
                )


def _prune_stale_synthetic_assert_edges(conn: sqlite3.Connection) -> None:
    """Drop synthetic parametrized/suffix ``asserts`` edges no longer declared by any invariant's ``test_binding``."""
    cache_funcs: dict[str, dict[str, list[str]]] = {}
    for c_fp, c_fjson in conn.execute("SELECT file_path, functions_json FROM test_binding_cache;").fetchall():
        with contextlib.suppress(ValueError, TypeError):
            parsed_funcs = orjson.loads(c_fjson)
            if isinstance(parsed_funcs, dict):
                cache_funcs[str(c_fp)] = parsed_funcs
    if not cache_funcs:
        return

    declared_refs: dict[str, set[str]] = {}
    for inv_id, raw_json in conn.execute("SELECT id, data_json FROM entities WHERE type = 'invariant';").fetchall():
        tb_raw = str(parse_json_dict(raw_json).get("test_binding") or "").strip()
        parsed_tb = parse_test_binding(tb_raw, allow_bare_file=False) if tb_raw else None
        if parsed_tb is not None and parsed_tb[0] and parsed_tb[1]:
            norm_f = _normalize_rel_path(parsed_tb[0])
            if norm_f:
                declared_refs.setdefault(str(inv_id), set()).add(f"{norm_f}::{parsed_tb[1]}")

    stale_edges: list[tuple[str, str]] = []
    for src_id, tgt_id in conn.execute(
        "SELECT source_id, target_id FROM edges WHERE rel_type = 'asserts' AND instr(source_id, '::') > 0;"
    ).fetchall():
        src_s, tgt_s = str(src_id), str(tgt_id)
        parsed_edge = parse_test_binding(src_s)
        if parsed_edge is None:
            stale_edges.append((src_s, tgt_s))
            continue
        ef, efunc = parsed_edge
        funcs = cache_funcs.get(ef)
        if funcs is None:
            continue
        if efunc in funcs and tgt_s in funcs[efunc]:
            continue
        still_declared = src_s in declared_refs.get(tgt_s, ()) and any(
            tgt_s in toks for k, toks in funcs.items() if matches_bound_test_symbol(k, efunc, ef)
        )
        if not still_declared:
            stale_edges.append((src_s, tgt_s))

    if stale_edges:
        conn.executemany(
            "DELETE FROM edges WHERE source_id = ? AND target_id = ? AND rel_type = 'asserts';",
            stale_edges,
        )


def prune_stale_test_binding_edges(conn: sqlite3.Connection) -> None:
    """Drop test-binding edges whose invariant entity, test file, or synthetic parametrized binding no longer exists."""
    conn.execute(
        """
        DELETE FROM edges
        WHERE rel_type = 'asserts'
          AND source_id NOT IN (SELECT id FROM entities)
          AND (
            target_id NOT IN (SELECT id FROM entities)
            OR instr(source_id, '::') = 0
            OR substr(source_id, 1, instr(source_id, '::') - 1) NOT IN (
                SELECT rel_path FROM indexed_files WHERE doc_type = 'code/test'
            )
          );
        """
    )
    _prune_stale_synthetic_assert_edges(conn)
    conn.execute(
        """
        DELETE FROM symbol_mappings
        WHERE kind = 'test_binding'
          AND entity_id NOT IN (SELECT id FROM entities WHERE type = 'invariant');
        """
    )


def _reconcile_invariant_coverage(
    index: Any,
    conn: sqlite3.Connection,
    ast_idx: Any,
    *,
    repo_config: Any = None,
    nested_prefixes: tuple[str, ...] | None = None,
) -> None:
    """Reconcile invariant entity has_test_coverage and matching_tests against AST-verified test bindings."""
    inv_rows = conn.execute("SELECT id, data_json FROM entities WHERE type = 'invariant';").fetchall()
    if not inv_rows:
        return

    root_res = index.root.resolve()
    eff_cfg = (
        repo_config
        if repo_config is not None
        else load_repo_config_with_errors(eidos_dir=index.eidos_dir, repo_root=root_res)[0]
    )
    eff_nested = (
        nested_prefixes
        if nested_prefixes is not None
        else discover_nested_subproject_prefixes(root_res, repo_config=eff_cfg)
    )

    def _is_tb_allowed(tb_rel: str) -> tuple[bool, Path | None, str]:
        return _is_allowed_test_binding_for_repo(
            tb_rel,
            index.root,
            root_res,
            eidos_dir=index.eidos_dir,
            repo_config=eff_cfg,
            nested_prefixes=eff_nested,
        )

    for (tb_sym,) in conn.execute(
        "SELECT DISTINCT symbol FROM symbol_mappings WHERE kind = 'test_binding';"
    ).fetchall():
        if not tb_sym or not _is_tb_allowed(str(tb_sym))[0]:
            conn.execute("DELETE FROM symbol_mappings WHERE symbol = ? AND kind = 'test_binding';", (tb_sym,))

    inv_id_set = {str(r["id"]) for r in inv_rows if r["id"]}
    indexed_test_files = {
        str(r[0])
        for r in conn.execute("SELECT rel_path FROM indexed_files WHERE doc_type = 'code/test';").fetchall()
        if r[0]
    }
    test_cache_by_file: dict[str, tuple[dict[str, list[str]], set[str]]] = {}
    for c_fp, c_fjson, c_ftjson in conn.execute(
        "SELECT file_path, functions_json, file_tokens_json FROM test_binding_cache;"
    ).fetchall():
        with contextlib.suppress(ValueError, TypeError):
            parsed_funcs = orjson.loads(c_fjson)
            parsed_toks = set(orjson.loads(c_ftjson))
            if isinstance(parsed_funcs, dict):
                c_fp_s = str(c_fp)
                test_cache_by_file[c_fp_s] = (parsed_funcs, parsed_toks)
                if (
                    c_fp_s in indexed_test_files
                    and parsed_funcs
                    and (parsed_toks & inv_id_set)
                    and _is_tb_allowed(c_fp_s)[0]
                ):
                    for fn_name, fn_toks in parsed_funcs.items():
                        ident = f"{c_fp_s}::{fn_name}"
                        for tok in fn_toks:
                            if tok in inv_id_set:
                                upsert_edge(conn, ident, tok, "asserts", "ast_symbol", ident)
                                conn.execute(
                                    "INSERT OR IGNORE INTO symbol_mappings VALUES (?, ?, 'test_binding');",
                                    (c_fp_s, tok),
                                )

    assert_edges: dict[str, list[str]] = {}
    for source_id, target_id in conn.execute(
        "SELECT source_id, target_id FROM edges WHERE rel_type = 'asserts' AND instr(source_id, '::') > 0 ORDER BY source_id ASC;"
    ).fetchall():
        parsed_edge = parse_test_binding(source_id)
        if parsed_edge is not None and _is_tb_allowed(parsed_edge[0])[0]:
            assert_edges.setdefault(target_id, []).append(source_id)

    def _get_cached_test_tokens(tb_file: str, abs_tb: Path | None) -> tuple[dict[str, list[str]], set[str]]:
        if tb_file not in test_cache_by_file and abs_tb is not None and abs_tb.is_file():
            index_test_bindings(conn, ast_idx, abs_tb, tb_file)
            c_row = conn.execute(
                "SELECT functions_json, file_tokens_json FROM test_binding_cache WHERE file_path = ?;",
                (tb_file,),
            ).fetchone()
            if c_row is not None:
                with contextlib.suppress(ValueError, TypeError):
                    test_cache_by_file[tb_file] = (
                        orjson.loads(c_row[0]),
                        set(orjson.loads(c_row[1])),
                    )
        return test_cache_by_file.get(tb_file, ({}, set()))

    for row in inv_rows:
        iid = row["id"]
        inv_data = parse_json_dict(row["data_json"])
        if not inv_data:
            continue

        ast_matches = list(dict.fromkeys(assert_edges.get(iid, [])))
        test = str(inv_data.get("test_binding") or "").strip()

        if test:
            parsed_tb = parse_test_binding(test, allow_bare_file=True)
            if parsed_tb is None:
                matching: list[str] = []
                has_coverage = False
            else:
                tb_file, tb_func = parsed_tb
                tb_allowed, abs_tb, norm_tb = _is_tb_allowed(tb_file)
                tb_verified = False

                if not tb_allowed:
                    matching = []
                    has_coverage = False
                else:
                    conn.execute(
                        "INSERT OR IGNORE INTO symbol_mappings VALUES (?, ?, 'test_binding');",
                        (norm_tb, iid),
                    )

                    if tb_func:
                        target_ref = f"{norm_tb}::{tb_func}"
                        if target_ref in ast_matches:
                            tb_verified = True
                        elif abs_tb is not None and abs_tb.is_file():
                            funcs, _ = _get_cached_test_tokens(norm_tb, abs_tb)
                            candidate_token_lists = (
                                [funcs[tb_func]]
                                if tb_func in funcs
                                else [
                                    toks for k, toks in funcs.items() if matches_bound_test_symbol(k, tb_func, norm_tb)
                                ]
                            )
                            tb_verified = any(iid in toks for toks in candidate_token_lists)
                            if tb_verified:
                                upsert_edge(conn, target_ref, iid, "asserts", "ast_symbol", target_ref)
                        matching = list(dict.fromkeys([target_ref, *ast_matches])) if tb_verified else []
                        has_coverage = tb_verified
                    else:
                        if any(m.startswith(f"{norm_tb}::") for m in ast_matches):
                            tb_verified = True
                        elif abs_tb is not None and abs_tb.is_file():
                            _, file_tokens = _get_cached_test_tokens(norm_tb, abs_tb)
                            tb_verified = iid in file_tokens
                        matching = list(dict.fromkeys([norm_tb, *ast_matches])) if tb_verified else []
                        has_coverage = tb_verified
        else:
            matching = ast_matches
            has_coverage = bool(matching)

        if inv_data.get("has_test_coverage") != has_coverage or inv_data.get("matching_tests") != matching:
            inv_data["has_test_coverage"] = has_coverage
            inv_data["matching_tests"] = matching
            conn.execute(
                "UPDATE entities SET data_json = ? WHERE id = ?;",
                (json_dumps(inv_data), iid),
            )
