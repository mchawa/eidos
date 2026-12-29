"""Declarative specification edge reconstruction, invariant test-binding indexing, and FTS symbol projection (CMP-INCREMENTAL-SYNC-ENGINE)."""

from __future__ import annotations

import contextlib
import hashlib
import os
import posixpath
import re
import sqlite3
from pathlib import Path
from typing import Any

import orjson

from eidos.core.index.ast.iac import IAC_CONFIG_SYMBOL_KINDS as _IAC_CONFIG_SYMBOL_KINDS
from eidos.core.index.ast.indexer import extract_test_file_cache_payload
from eidos.core.index.ast.preprocess import matches_bound_test_symbol
from eidos.core.index.graph.fts_query import compound_identifier_subtokens
from eidos.core.index.graph.storage import (
    SQLITE_IN_CHUNK,
    build_spec_path_resolver,
    escape_sql_like,
    iter_sqlite_chunks,
    json_dumps,
    parse_json_dict,
    upsert_edge,
)
from eidos.core.index.sync.code_graph import (
    _CODE_EXTS,
    _SOURCE_AST_MEM_CACHE,
    _TEST_BINDING_MEM_CACHE,
    _can_use_ast_mem_cache,
    _derive_ast_import_edges,
    _find_import_line,
    _normalize_rel_path,
    _upsert_file_tokens_fts,
    store_code_symbols,
)
from eidos.core.workspace.config import _is_symlink_or_junction_entry, load_repo_config_with_errors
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

_SQLITE_ID_BATCH_SIZE = SQLITE_IN_CHUNK
_SPEC_REF_TOKEN_RE = re.compile(r"\b[A-Z]{2,5}-[A-Z0-9_-]+\b")

_iter_id_chunks = iter_sqlite_chunks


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


def _resolve_contained_spec_file(
    p_file: Path,
    eidos_res: Path,
    root_res: Path,
    *,
    eidos_dir: Path | None = None,
) -> Path | None:
    """Resolve ``p_file`` strictly inside ``eidos_res`` (and ``root_res`` when nested), rejecting escapes/loops/broken symlinks."""
    raw_p = Path(p_file)
    if ".." in raw_p.parts:
        return None
    anchored_p = raw_p if raw_p.is_absolute() else (Path.cwd() / raw_p)
    if ".." in anchored_p.parts:
        return None
    norm_p = Path(os.path.normpath(str(anchored_p)))

    res_p = _safe_resolve_or_none(norm_p)
    if res_p is None or res_p == eidos_res or not res_p.is_relative_to(eidos_res) or not _safe_is_file(res_p):
        return None
    if eidos_res.is_relative_to(root_res) and not res_p.is_relative_to(root_res):
        return None

    candidate_bases: list[Path] = []
    for raw_base in (eidos_res, eidos_dir):
        if raw_base is None:
            continue
        anc_base = raw_base if raw_base.is_absolute() else (Path.cwd() / raw_base)
        norm_base = Path(os.path.normpath(str(anc_base)))
        if norm_base not in candidate_bases:
            candidate_bases.append(norm_base)

    lexical_p_variants: list[Path] = [norm_p]
    if not raw_p.is_absolute():
        cwd_res = _safe_resolve_or_none(Path.cwd())
        if cwd_res is not None:
            alt_p = Path(os.path.normpath(str(cwd_res / raw_p)))
            if alt_p not in lexical_p_variants:
                lexical_p_variants.append(alt_p)

    matched_rel_parts: tuple[str, ...] | None = None
    for cand_p in lexical_p_variants:
        for cand_base in candidate_bases:
            if cand_p.is_relative_to(cand_base):
                rel_parts = cand_p.relative_to(cand_base).parts
                if rel_parts:
                    matched_rel_parts = rel_parts
                    break
        if matched_rel_parts is not None:
            break

    if matched_rel_parts is None or ".." in matched_rel_parts:
        return None

    cur = eidos_res
    for seg in matched_rel_parts[:-1]:
        cur = cur / seg
        step_res = _safe_resolve_or_none(cur)
        if step_res is None or not step_res.is_relative_to(eidos_res):
            return None
        cur = step_res
    return res_p


def _iter_contained_eidos_spec_entries(eidos_dir: Path, root_res: Path) -> list[tuple[str, float]]:
    """Return ``(full_path, st_mtime)`` for every contained ``.md`` spec under ``eidos_dir``, skipping broken/escaping symlinks."""
    eidos_res = _safe_resolve_or_none(eidos_dir)
    if eidos_res is None:
        return []
    eidos_in_root = eidos_res.is_relative_to(root_res)
    entries: list[tuple[str, float]] = []

    def _scan(dir_path: str) -> None:
        try:
            with os.scandir(dir_path) as it:
                for entry in it:
                    name = entry.name
                    if name.startswith("."):
                        continue
                    try:
                        is_sym = entry.is_symlink()
                        if not _is_symlink_or_junction_entry(entry) and entry.is_dir(follow_symlinks=False):
                            res_sub = _safe_resolve_or_none(Path(entry.path))
                            if (
                                res_sub is not None
                                and res_sub.is_relative_to(eidos_res)
                                and (not eidos_in_root or res_sub.is_relative_to(root_res))
                            ):
                                _scan(entry.path)
                            continue
                    except OSError:
                        continue
                    if not name.endswith(".md") or name.startswith("_") or name.lower() == "readme.md":
                        continue
                    full_path = entry.path
                    if is_sym:
                        if (
                            _resolve_contained_spec_file(Path(full_path), eidos_res, root_res, eidos_dir=eidos_dir)
                            is None
                        ):
                            continue
                    else:
                        try:
                            if not entry.is_file(follow_symlinks=False):
                                continue
                        except OSError:
                            continue
                    try:
                        st = entry.stat()
                    except OSError:
                        continue
                    entries.append((full_path, st.st_mtime))
        except OSError:
            return

    _scan(str(eidos_dir))
    return entries


def _spec_index_rel_path(path: Path | str, root_res: Path) -> str:
    """Compute canonical slash-normalized ``indexed_files.rel_path`` key relative to ``root_res``."""
    full_str = str(path)
    root_str = str(root_res)
    root_prefix = root_str if root_str.endswith(("/", "\\")) else root_str + os.sep
    if os.path.normcase(full_str).startswith(os.path.normcase(root_prefix)):
        return full_str[len(root_prefix) :].replace("\\", "/")
    try:
        return os.path.relpath(full_str, root_str).replace("\\", "/")
    except ValueError:
        return full_str.replace("\\", "/")


def _load_contained_spec_updates(
    conn: sqlite3.Connection,
    spec_updates: list[Path],
    repo_root: Path,
    root_res: Path,
    eidos_dir: Path,
    eidos_res: Path | None,
    parse_spec_fn: Any,
) -> tuple[dict[str, sqlite3.Row], list[tuple[Path, str, float, str, Any]]]:
    """Load and parse contained spec updates strictly inside ``eidos_res``, rejecting escaping/broken symlinks."""
    cached_rows: dict[str, sqlite3.Row] = {}
    if spec_updates:
        with contextlib.suppress(sqlite3.Error):
            for row in conn.execute("SELECT file_path, mtime_ns, sha256, doc_json FROM spec_validation_cache"):
                cached_rows[row["file_path"]] = row
    parsed_specs: list[tuple[Path, str, float, str, Any]] = []
    if eidos_res is None:
        return cached_rows, parsed_specs
    for p in spec_updates:
        if _resolve_contained_spec_file(p, eidos_res, root_res, eidos_dir=eidos_dir) is None:
            continue
        rel_p = _spec_index_rel_path(p, root_res)
        try:
            st = p.stat()
            mtime = st.st_mtime
        except OSError:
            continue
        doc, sha, _ = parse_spec_fn(
            p,
            mtime_ns=st.st_mtime_ns,
            st_size=st.st_size,
            cached_row=cached_rows.get(rel_p),
        )
        if doc is None or not sha:
            continue
        parsed_specs.append((p, rel_p, mtime, sha, doc))
    return cached_rows, parsed_specs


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


def _project_design_client_edges(conn: sqlite3.Connection) -> None:
    """Project inferred_path mappings and container styled_by / styles_container edges from design/client specs."""
    conn.execute("DELETE FROM symbol_mappings WHERE kind = 'inferred_path';")
    conn.execute(
        """
        DELETE FROM edges
        WHERE rel_type = 'styles_container'
           OR (
               rel_type = 'styled_by'
               AND source_id NOT LIKE 'CLT-%'
               AND source_id NOT LIKE 'UIC-%'
               AND source_id NOT IN (SELECT id FROM entities WHERE type IN ('design/client', 'design/ui-component'))
           );
        """
    )
    client_cnt_rows = conn.execute(
        "SELECT source_id, target_id FROM edges WHERE rel_type = 'implemented_by' AND source_id LIKE 'CLT-%';"
    ).fetchall()
    for clt_id, cnt_id in client_cnt_rows:
        cnt_paths = [
            r[0]
            for r in conn.execute(
                """
                SELECT DISTINCT symbol FROM symbol_mappings
                WHERE kind IN ('owned_path', 'package_path', 'source_path')
                  AND (entity_id = ? OR entity_id IN (
                      SELECT target_id FROM edges WHERE source_id = ? AND rel_type = 'contains_component'
                  ));
                """,
                (cnt_id, cnt_id),
            ).fetchall()
        ]
        for pat in cnt_paths:
            conn.execute("INSERT OR IGNORE INTO symbol_mappings VALUES (?, ?, 'inferred_path');", (pat, clt_id))
        ds_rows = conn.execute(
            """
            WITH RECURSIVE ds_tree(ds_id) AS (
                SELECT target_id FROM edges WHERE source_id = ? AND rel_type = 'styled_by'
                UNION
                SELECT e.target_id FROM edges e JOIN ds_tree d ON e.source_id = d.ds_id
                WHERE e.rel_type = 'extends'
            )
            SELECT DISTINCT ds_id FROM ds_tree;
            """,
            (clt_id,),
        ).fetchall()
        for (ds_id,) in ds_rows:
            upsert_edge(conn, cnt_id, ds_id, "styled_by", "declared_spec", f"client:{clt_id}")
            upsert_edge(conn, ds_id, cnt_id, "styles_container", "declared_spec", f"client:{clt_id}")
            for pat in cnt_paths:
                conn.execute("INSERT OR IGNORE INTO symbol_mappings VALUES (?, ?, 'inferred_path');", (pat, ds_id))


def _resolve_and_prune_dangling_spec_edges(conn: sqlite3.Connection) -> None:
    """Resolve relative spec path endpoints on edges to entity IDs and prune remaining dangling spec edges."""
    conn.execute(
        """
        UPDATE OR IGNORE edges
        SET target_id = COALESCE(
            (
                SELECT CASE WHEN COUNT(DISTINCT doc_id) = 1 THEN MIN(doc_id) ELSE NULL END
                FROM indexed_files
                WHERE doc_type NOT IN ('code/source', 'code/test')
                  AND doc_id IS NOT NULL AND doc_id != ''
                  AND doc_id IN (SELECT id FROM entities)
                  AND (
                      rel_path = edges.target_id
                      OR 'eidos/' || rel_path = edges.target_id
                      OR rel_path = 'eidos/' || edges.target_id
                  )
            ),
            (
                SELECT CASE WHEN COUNT(DISTINCT doc_id) = 1 THEN MIN(doc_id) ELSE NULL END
                FROM indexed_files
                WHERE doc_type NOT IN ('code/source', 'code/test')
                  AND doc_id IS NOT NULL AND doc_id != ''
                  AND doc_id IN (SELECT id FROM entities)
                  AND length(rel_path) > length(edges.target_id)
                  AND substr(rel_path, -(length(edges.target_id) + 1)) = '/' || edges.target_id
            )
        )
        WHERE target_id NOT IN (SELECT id FROM entities);
        """
    )
    conn.execute(
        """
        DELETE FROM edges
        WHERE target_id NOT IN (SELECT id FROM entities)
          AND rel_type NOT IN ('consumes_api', 'promoted_to');
        """
    )
    conn.execute(
        """
        UPDATE OR IGNORE edges
        SET source_id = COALESCE(
            (
                SELECT CASE WHEN COUNT(DISTINCT doc_id) = 1 THEN MIN(doc_id) ELSE NULL END
                FROM indexed_files
                WHERE doc_type NOT IN ('code/source', 'code/test')
                  AND doc_id IS NOT NULL AND doc_id != ''
                  AND doc_id IN (SELECT id FROM entities)
                  AND (
                      rel_path = edges.source_id
                      OR 'eidos/' || rel_path = edges.source_id
                      OR rel_path = 'eidos/' || edges.source_id
                  )
            ),
            (
                SELECT CASE WHEN COUNT(DISTINCT doc_id) = 1 THEN MIN(doc_id) ELSE NULL END
                FROM indexed_files
                WHERE doc_type NOT IN ('code/source', 'code/test')
                  AND doc_id IS NOT NULL AND doc_id != ''
                  AND doc_id IN (SELECT id FROM entities)
                  AND length(rel_path) > length(edges.source_id)
                  AND substr(rel_path, -(length(edges.source_id) + 1)) = '/' || edges.source_id
            )
        )
        WHERE source_id NOT IN (SELECT id FROM entities)
          AND rel_type != 'asserts';
        """
    )
    conn.execute(
        """
        DELETE FROM edges
        WHERE source_id NOT IN (SELECT id FROM entities)
          AND rel_type != 'asserts';
        """
    )


def rebuild_spec_edges(
    conn: sqlite3.Connection,
    updated_doc_ids: set[str] | None = None,
    *,
    derive_imports: bool = True,
) -> None:
    """Rebuild specification-declared relational edges from persisted entity frontmatter.

    When ``updated_doc_ids`` is provided on incremental single-spec edits, only non-test edges touching
    ``updated_doc_ids`` (and their child invariants) are evicted and rebuilt alongside their
    1-hop neighbors and any previously unresolved edge sources.
    """
    _resolve_ref = build_spec_path_resolver(conn)

    clean_ids = sorted(d for d in (updated_doc_ids or ()) if d)
    if updated_doc_ids is not None and clean_ids:
        child_id_set: set[str] = set()
        for chunk in _iter_id_chunks(clean_ids):
            ph = ",".join("?" for _ in chunk)
            for (tid,) in conn.execute(
                f"""
                SELECT target_id FROM edges
                WHERE source_id IN ({ph})
                  AND rel_type IN (
                      'asserts', 'contains_container', 'describes_system',
                      'graduated_from', 'graduated_to', 'implemented_by',
                      'styled_by', 'styles_container', 'extends',
                      'serves_persona', 'delivered_by', 'has_screen', 'has_flow', 'uses_screen',
                      'anchors_entity', 'promoted_to'
                  );
                """,
                tuple(chunk),
            ).fetchall():
                if tid:
                    child_id_set.add(tid)
            for (sid,) in conn.execute(
                f"""
                SELECT source_id FROM edges
                WHERE target_id IN ({ph})
                  AND rel_type IN (
                      'contains_container', 'describes_system', 'graduated_from', 'graduated_to',
                      'implemented_by', 'styled_by', 'styles_container', 'extends',
                      'serves_persona', 'delivered_by', 'has_screen', 'has_flow', 'uses_screen',
                      'anchors_entity', 'promoted_to'
                  );
                """,
                tuple(chunk),
            ).fetchall():
                if sid:
                    child_id_set.add(sid)
            for (inv_id,) in conn.execute(
                f"""
                SELECT id FROM entities
                WHERE type = 'invariant' AND file_path IN (SELECT file_path FROM entities WHERE id IN ({ph}));
                """,
                tuple(chunk),
            ).fetchall():
                if inv_id:
                    child_id_set.add(inv_id)

        evict_ids = sorted(set(clean_ids) | child_id_set)
        non_inv_entities = {
            r[0]: (r[1] or "", r[2] or "", r[3] or "")
            for r in conn.execute(
                "SELECT id, file_path, data_json, type FROM entities WHERE type != 'invariant';"
            ).fetchall()
            if r[0]
        }
        non_inv_id_set = set(non_inv_entities)

        neighbor_candidates: set[str] = set()
        linked_targets: set[str] = set()
        for chunk in _iter_id_chunks(evict_ids):
            evict_ph = ",".join("?" for _ in chunk)
            for src_id, dst_id in conn.execute(
                f"SELECT source_id, target_id FROM edges WHERE target_id IN ({evict_ph}) AND provenance != 'git_cochange';",
                tuple(chunk),
            ).fetchall():
                if src_id:
                    neighbor_candidates.add(src_id)
                if dst_id:
                    linked_targets.add(dst_id)
            for (dst_id,) in conn.execute(
                f"SELECT target_id FROM edges WHERE source_id IN ({evict_ph}) AND provenance != 'git_cochange';",
                tuple(chunk),
            ).fetchall():
                if dst_id:
                    neighbor_candidates.add(dst_id)

        for (dangling_src,) in conn.execute(
            "SELECT DISTINCT source_id FROM edges WHERE target_id NOT IN (SELECT id FROM entities);"
        ).fetchall():
            if dangling_src:
                neighbor_candidates.add(dangling_src)

        scope_set = ((neighbor_candidates | set(evict_ids)) & non_inv_id_set) | set(clean_ids)

        # Include any existing entity whose frontmatter JSON mentions a newly added/unlinked target spec
        # in a single O(N) Python pass (zero SQLite expression depth or parameter limits).
        unlinked_evict = set(evict_ids) - linked_targets
        if unlinked_evict:
            unlinked_basenames = {
                Path(non_inv_entities[eid][0]).name
                for eid in unlinked_evict
                if eid in non_inv_entities and non_inv_entities[eid][0]
            }
            for cand_id, (_cand_fp, cand_json, _cand_type) in non_inv_entities.items():
                if cand_id in scope_set or not cand_json:
                    continue
                if unlinked_evict.intersection(_SPEC_REF_TOKEN_RE.findall(cand_json)) or any(
                    bn in cand_json for bn in unlinked_basenames
                ):
                    scope_set.add(cand_id)

        # Include design/client and tech/architecture entities so indirect design and C4 Level 1 edges stay consistent.
        clt_rows = conn.execute(
            "SELECT id FROM entities WHERE type IN ('design/client', 'tech/architecture');"
        ).fetchall()
        if clt_rows:
            scope_set.update(r[0] for r in clt_rows if r[0])

        # Preserve 2-hop graduated_to edges via archived SpecDeltas when any product/exploration is in scope_set.
        exp_scope_ids = sorted(
            eid
            for eid in scope_set
            if eid.startswith("EXP-") or (eid in non_inv_entities and non_inv_entities[eid][2] == "product/exploration")
        )
        if exp_scope_ids:
            for exp_chunk in _iter_id_chunks(exp_scope_ids):
                exp_ph = ",".join("?" for _ in exp_chunk)
                for (grad_tid,) in conn.execute(
                    f"SELECT target_id FROM edges WHERE source_id IN ({exp_ph}) AND rel_type = 'graduated_to';",
                    tuple(exp_chunk),
                ).fetchall():
                    if grad_tid and grad_tid in non_inv_id_set:
                        scope_set.add(grad_tid)
            for exp_eid in exp_scope_ids:
                exp_entry = non_inv_entities.get(exp_eid)
                if not exp_entry or not exp_entry[1]:
                    continue
                with contextlib.suppress(TypeError, ValueError):
                    exp_fm = orjson.loads(exp_entry[1])
                    exp_fp = _normalize_rel_path(str(exp_entry[0] or exp_eid))
                    if isinstance(exp_fm, dict) and isinstance(exp_fm.get("decision"), dict):
                        raw_res_deltas = exp_fm["decision"].get("resulting_deltas")
                        for dlt_ref in raw_res_deltas if isinstance(raw_res_deltas, list) else []:
                            dlt_id = _resolve_ref(dlt_ref, source_file_path=exp_fp)
                            if dlt_id and dlt_id in non_inv_id_set:
                                scope_set.add(dlt_id)

        for chunk in _iter_id_chunks(evict_ids):
            evict_ph = ",".join("?" for _ in chunk)
            conn.execute(
                f"""
                DELETE FROM edges
                WHERE source_id IN ({evict_ph})
                  AND provenance != 'git_cochange'
                  AND NOT (rel_type = 'asserts' AND instr(source_id, '::') > 0);
                """,
                tuple(chunk),
            )
            conn.execute(
                f"""
                DELETE FROM edges
                WHERE target_id IN ({evict_ph})
                  AND provenance != 'git_cochange'
                  AND NOT (rel_type = 'asserts' AND instr(source_id, '::') > 0);
                """,
                tuple(chunk),
            )

        scope_ids = sorted(scope_set)
        rows = []
        for chunk in _iter_id_chunks(scope_ids):
            scope_ph = ",".join("?" for _ in chunk)
            rows.extend(
                conn.execute(
                    f"SELECT id, type, file_path, data_json FROM entities WHERE type != 'invariant' AND id IN ({scope_ph});",
                    tuple(chunk),
                ).fetchall()
            )
        rows.sort(key=lambda r: str(r["id"]))
    else:
        conn.execute(
            """
            DELETE FROM edges
            WHERE provenance != 'git_cochange'
              AND NOT (rel_type = 'asserts' AND instr(source_id, '::') > 0);
            """
        )
        rows = conn.execute(
            "SELECT id, type, file_path, data_json FROM entities WHERE type != 'invariant' ORDER BY id;"
        ).fetchall()

    sys_ids = [
        r[0]
        for r in conn.execute("SELECT id FROM entities WHERE type = 'product/system' ORDER BY id;").fetchall()
        if r[0]
    ]
    cnt_ids = [
        r[0]
        for r in conn.execute("SELECT id FROM entities WHERE type = 'tech/container' ORDER BY id;").fetchall()
        if r[0]
    ]
    archived_delta_targets: dict[str, set[str]] = {}

    def _as_list(raw: Any) -> list[Any]:
        return raw if isinstance(raw, list) else []

    for row in rows:
        doc_id = row["id"]
        doc_type = row["type"]
        spec_fp = _normalize_rel_path(str(row["file_path"] or doc_id))
        try:
            fm = orjson.loads(row["data_json"])
        except (TypeError, ValueError):
            continue
        if not isinstance(fm, dict):
            continue

        domain = _resolve_ref(fm.get("domain", ""), source_file_path=spec_fp)
        if domain:
            upsert_edge(conn, doc_id, domain, "realizes", "declared_spec", f"{spec_fp}:domain")

        for dec in _as_list(fm.get("decisions")):
            if isinstance(dec, dict) and dec.get("graduated_from"):
                grad_id = _resolve_ref(dec["graduated_from"], source_file_path=spec_fp)
                if grad_id:
                    upsert_edge(conn, doc_id, grad_id, "graduated_from", "declared_spec", f"{spec_fp}:graduated_from")

        if doc_type == "tech/architecture":
            c4_ctx = fm.get("c4_context")
            if isinstance(c4_ctx, dict):
                for actor_ref in _as_list(c4_ctx.get("actors")):
                    actor_id = _resolve_ref(actor_ref, source_file_path=spec_fp)
                    if actor_id:
                        upsert_edge(
                            conn, doc_id, actor_id, "serves_persona", "declared_spec", f"{spec_fp}:c4_context.actors"
                        )
            for sys_id in sys_ids:
                upsert_edge(conn, doc_id, sys_id, "describes_system", "declared_spec", f"{spec_fp}:type")
            for cnt_id in cnt_ids:
                upsert_edge(conn, doc_id, cnt_id, "contains_container", "declared_spec", f"{spec_fp}:type")

        if doc_type == "product/exploration":
            exp_dec = fm.get("decision")
            if isinstance(exp_dec, dict):
                for dlt_ref in _as_list(exp_dec.get("resulting_deltas")):
                    dlt_id = _resolve_ref(dlt_ref, source_file_path=spec_fp)
                    if dlt_id:
                        upsert_edge(
                            conn,
                            doc_id,
                            dlt_id,
                            "graduated_to",
                            "declared_spec",
                            f"{spec_fp}:decision.resulting_deltas",
                        )

        contracts = fm.get("contracts", {})
        if isinstance(contracts, dict):
            for prov in _as_list(contracts.get("provides")):
                prov_id = _resolve_ref(prov, source_file_path=spec_fp)
                if prov_id:
                    upsert_edge(conn, doc_id, prov_id, "provides", "declared_spec", f"{spec_fp}:contracts.provides")
            for req in _as_list(contracts.get("consumes")):
                req_id = _resolve_ref(req, source_file_path=spec_fp)
                if req_id:
                    upsert_edge(conn, doc_id, req_id, "consumes", "declared_spec", f"{spec_fp}:contracts.consumes")

        if doc_type == "tech/contract":
            owning = _resolve_ref(fm.get("container"), source_file_path=spec_fp)
            if owning:
                upsert_edge(conn, owning, doc_id, "provides", "declared_spec", f"{spec_fp}:container")
                upsert_edge(conn, doc_id, owning, "owned_by", "declared_spec", f"{spec_fp}:container")

        if doc_type == "design/client":
            cnt_ref = _resolve_ref(fm.get("container"), source_file_path=spec_fp)
            ds_ref = _resolve_ref(fm.get("design_system"), source_file_path=spec_fp)
            if cnt_ref:
                upsert_edge(conn, doc_id, cnt_ref, "implemented_by", "declared_spec", f"{spec_fp}:container")
            if ds_ref:
                upsert_edge(conn, doc_id, ds_ref, "styled_by", "declared_spec", f"{spec_fp}:design_system")
            for scr_ref in _as_list(fm.get("screens")):
                scr_id = _resolve_ref(scr_ref, source_file_path=spec_fp)
                if scr_id:
                    upsert_edge(conn, doc_id, scr_id, "has_screen", "declared_spec", f"{spec_fp}:screens")
            for flw_ref in _as_list(fm.get("flows")):
                flw_id = _resolve_ref(flw_ref, source_file_path=spec_fp)
                if flw_id:
                    upsert_edge(conn, doc_id, flw_id, "has_flow", "declared_spec", f"{spec_fp}:flows")

        if doc_type == "design/system":
            for clt_ref in _as_list(fm.get("clients")):
                clt_id = _resolve_ref(clt_ref, source_file_path=spec_fp)
                if clt_id:
                    upsert_edge(conn, clt_id, doc_id, "styled_by", "declared_spec", f"{spec_fp}:clients")
            if fm.get("extends"):
                parent_ds = _resolve_ref(fm["extends"], source_file_path=spec_fp)
                if parent_ds:
                    upsert_edge(conn, doc_id, parent_ds, "extends", "declared_spec", f"{spec_fp}:extends")

        if doc_type == "design/ui-component":
            ds_ref = _resolve_ref(fm.get("design_system"), source_file_path=spec_fp)
            if ds_ref:
                upsert_edge(conn, doc_id, ds_ref, "styled_by", "declared_spec", f"{spec_fp}:design_system")

        if doc_type == "design/flow":
            for step in _as_list(fm.get("steps")):
                if not isinstance(step, dict):
                    continue
                step_clt = _resolve_ref(step.get("client"), source_file_path=spec_fp)
                if step_clt:
                    upsert_edge(conn, step_clt, doc_id, "has_flow", "declared_spec", f"{spec_fp}:steps.client")
                step_scr = _resolve_ref(step.get("screen"), source_file_path=spec_fp)
                if step_scr:
                    upsert_edge(conn, doc_id, step_scr, "uses_screen", "declared_spec", f"{spec_fp}:steps.screen")

        biz = fm.get("business", {})
        if isinstance(biz, dict):
            for pol in _as_list(biz.get("policies")):
                pol_ref = _resolve_ref(pol, source_file_path=spec_fp)
                if pol_ref:
                    upsert_edge(conn, doc_id, pol_ref, "governed_by", "declared_spec", f"{spec_fp}:business.policies")
            for per in _as_list(biz.get("personas")):
                per_ref = _resolve_ref(per, source_file_path=spec_fp)
                if per_ref:
                    upsert_edge(
                        conn, doc_id, per_ref, "serves_persona", "declared_spec", f"{spec_fp}:business.personas"
                    )

        exp = fm.get("experience", {})
        if isinstance(exp, dict):
            for exp_key in ("clients", "design_systems", "screens", "flows", "ui_components"):
                for exp_ref in _as_list(exp.get(exp_key)):
                    exp_id = _resolve_ref(exp_ref, source_file_path=spec_fp)
                    if exp_id:
                        upsert_edge(
                            conn, doc_id, exp_id, "delivered_by", "declared_spec", f"{spec_fp}:experience.{exp_key}"
                        )

        tech = fm.get("technical", {})
        invariants = list(_as_list(fm.get("invariants")))
        if isinstance(tech, dict):
            tech_targets = (
                list(_as_list(tech.get("containers")))
                + list(_as_list(tech.get("components")))
                + list(_as_list(tech.get("contracts")))
            )
            for comp_ref in tech_targets:
                target_id = _resolve_ref(comp_ref, source_file_path=spec_fp)
                if target_id:
                    upsert_edge(conn, doc_id, target_id, "implements", "declared_spec", f"{spec_fp}:technical")
            invariants.extend(_as_list(tech.get("invariants")))

        if doc_type == "tech/component":
            cnt_id = _resolve_ref(fm.get("container"), source_file_path=spec_fp)
            if cnt_id:
                upsert_edge(conn, cnt_id, doc_id, "contains_component", "declared_spec", f"{spec_fp}:container")
                upsert_edge(conn, doc_id, cnt_id, "part_of", "declared_spec", f"{spec_fp}:container")

        if doc_type == "delta/mutation":
            row_fp = f"/{str(row['file_path'] or '').replace(chr(92), '/').lstrip('/')}"
            is_archived_delta_edge = "/deltas/archive/" in row_fp
            for m in _as_list(fm.get("mutations")):
                if not isinstance(m, dict):
                    continue
                v = m.get("target")
                if isinstance(v, str) and v.strip():
                    target_val = _resolve_ref(v, source_file_path=spec_fp)
                    if not is_archived_delta_edge:
                        upsert_edge(conn, doc_id, target_val, "affects", "declared_spec", f"{spec_fp}:mutations")
                    elif not str(target_val).startswith("DLT-"):
                        t_set = archived_delta_targets.setdefault(doc_id, set())
                        t_set.add(target_val)

        if doc_type == "agent/memory":
            mem_targets = fm.get("targets")
            if isinstance(mem_targets, dict):
                raw_mem_entities = mem_targets.get("entities")
                for ent_ref in raw_mem_entities if isinstance(raw_mem_entities, list) else []:
                    ent_id = _resolve_ref(ent_ref, source_file_path=spec_fp)
                    if ent_id:
                        upsert_edge(
                            conn,
                            doc_id,
                            ent_id,
                            "anchors_entity",
                            "declared_spec",
                            f"{spec_fp}:targets.entities",
                        )
            promoted_ref = fm.get("promoted_to")
            if isinstance(promoted_ref, str) and promoted_ref.strip():
                prom_id = _resolve_ref(promoted_ref, source_file_path=spec_fp)
                if prom_id:
                    upsert_edge(
                        conn,
                        doc_id,
                        prom_id,
                        "promoted_to",
                        "declared_spec",
                        f"{spec_fp}:promoted_to",
                    )

        for inv in invariants:
            iid = inv.get("id") if isinstance(inv, dict) else None
            if isinstance(iid, str) and iid.strip():
                upsert_edge(conn, doc_id, iid.strip(), "asserts", "declared_spec", f"{spec_fp}:invariants")

    for e_src, e_dst, e_ev in conn.execute(
        """
        SELECT DISTINCT e_exp.source_id, e_aff.target_id, e_exp.evidence
        FROM edges e_exp
        JOIN edges e_aff ON e_aff.source_id = e_exp.target_id AND e_aff.rel_type = 'affects'
        WHERE e_exp.rel_type = 'graduated_to'
          AND e_aff.target_id NOT LIKE 'DLT-%';
        """
    ).fetchall():
        upsert_edge(conn, e_src, e_dst, "graduated_to", "declared_spec", e_ev or "")

    for arch_dlt_id, t_vals in archived_delta_targets.items():
        exp_rows = conn.execute(
            "SELECT DISTINCT source_id, evidence FROM edges WHERE target_id = ? AND rel_type = 'graduated_to';",
            (arch_dlt_id,),
        ).fetchall()
        for er in exp_rows:
            for tv in t_vals:
                upsert_edge(conn, er["source_id"], tv, "graduated_to", "declared_spec", er["evidence"] or "")

    if derive_imports:
        _derive_ast_import_edges(conn)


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


def prune_stale_test_binding_edges(conn: sqlite3.Connection) -> None:
    """Drop test-binding edges whose invariant entity or test file no longer exists."""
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
    conn.execute(
        """
        DELETE FROM symbol_mappings
        WHERE kind = 'test_binding'
          AND entity_id NOT IN (SELECT id FROM entities WHERE type = 'invariant');
        """
    )


def delete_spec_fts_rows(conn: sqlite3.Connection, doc_id: str, rel_path: str) -> None:
    """Delete the FTS rows of a specification and of every child entity (e.g. ``INV-*``) declared in its file."""
    conn.execute(
        "DELETE FROM specs_fts WHERE entity_id = ? OR entity_id IN (SELECT id FROM entities WHERE file_path = ?);",
        (doc_id, rel_path),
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

    assert_edges: dict[str, list[str]] = {}
    for source_id, target_id in conn.execute(
        "SELECT source_id, target_id FROM edges WHERE rel_type = 'asserts' AND instr(source_id, '::') > 0;"
    ).fetchall():
        parsed_edge = parse_test_binding(source_id)
        if parsed_edge is not None and _is_tb_allowed(parsed_edge[0])[0]:
            assert_edges.setdefault(target_id, []).append(source_id)

    test_cache_by_file: dict[str, tuple[dict[str, list[str]], set[str]]] | None = None

    def _get_cached_test_tokens(tb_file: str, abs_tb: Path | None) -> tuple[dict[str, list[str]], set[str]]:
        nonlocal test_cache_by_file
        if test_cache_by_file is None:
            test_cache_by_file = {}
            for c_fp, c_fjson, c_ftjson in conn.execute(
                "SELECT file_path, functions_json, file_tokens_json FROM test_binding_cache;"
            ).fetchall():
                with contextlib.suppress(ValueError, TypeError):
                    test_cache_by_file[c_fp] = (
                        orjson.loads(c_fjson),
                        set(orjson.loads(c_ftjson)),
                    )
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


_DEFINED_FTS_SYMBOL_KINDS = (
    "class",
    "function",
    "method",
    "interface",
    "struct",
    "enum",
    "variable",
    "constant",
    "type",
    *sorted(_IAC_CONFIG_SYMBOL_KINDS),
)
_ENTRYPOINT_FTS_FILE_STEMS = frozenset({"__init__", "index", "main", "mod", "lib", "route", "page", "layout"})
_GENERIC_FTS_PARENT_DIRS = frozenset({"src", "lib", "app", "pkg", "internal", "cmd"})


def _collect_entity_fts_tokens(rows: list[Any]) -> dict[str, list[str]]:
    """Collect deduplicated component-defined AST symbols and non-trivial file stems per owning entity."""
    by_entity: dict[str, list[str]] = {}
    seen_per_entity: dict[str, set[str]] = {}

    def _add_tok(tok: str, seen: set[str], bucket: list[str]) -> None:
        if tok and tok not in seen:
            seen.add(tok)
            bucket.append(tok)

    for row in rows:
        eid = str(row[0] or "")
        sym = str(row[1] or "").strip()
        fp = str(row[2] or "").strip()
        if not eid:
            continue
        bucket = by_entity.setdefault(eid, [])
        seen = seen_per_entity.setdefault(eid, set())

        if fp:
            norm_fp = _normalize_rel_path(fp)
            stem = posixpath.basename(norm_fp).rsplit(".", 1)[0]
            if stem.lower() in _ENTRYPOINT_FTS_FILE_STEMS:
                parent = posixpath.basename(posixpath.dirname(norm_fp))
                if len(parent) >= 3 and parent.lower() not in _GENERIC_FTS_PARENT_DIRS:
                    _add_tok(parent, seen, bucket)
                    for st in compound_identifier_subtokens(parent).split():
                        if len(st) >= 3:
                            _add_tok(st, seen, bucket)
            elif len(stem) >= 3:
                _add_tok(stem, seen, bucket)
                for st in compound_identifier_subtokens(stem).split():
                    if len(st) >= 3:
                        _add_tok(st, seen, bucket)

        if sym:
            _add_tok(sym, seen, bucket)
            for st in compound_identifier_subtokens(sym).split():
                _add_tok(st, seen, bucket)
    return by_entity


def _project_ast_code_symbols_into_fts(
    conn: sqlite3.Connection,
    target_entity_ids: set[str] | None = None,
    fresh_base_symbols: dict[str, str] | None = None,
) -> None:
    """Deterministically project non-test defined AST symbols and non-trivial file stems into specs_fts.symbols."""
    if target_entity_ids is not None and not target_entity_ids:
        return

    local_base_symbols = fresh_base_symbols or {}
    kinds_sql = ", ".join(f"'{k}'" for k in _DEFINED_FTS_SYMBOL_KINDS)
    raw_sym_rows: list[Any] = []
    if target_entity_ids is not None:
        clean_targets = sorted(t for t in target_entity_ids if t)
        if not clean_targets:
            return
        spec_rows = []
        for chunk in _iter_id_chunks(clean_targets):
            ph = ",".join("?" for _ in chunk)
            raw_sym_rows.extend(
                conn.execute(
                    f"""
                    SELECT DISTINCT entity_id, symbol, file_path FROM code_symbols
                    WHERE is_test = 0
                      AND kind IN ({kinds_sql})
                      AND entity_id IN ({ph})
                    ORDER BY entity_id, symbol, file_path;
                    """,
                    tuple(chunk),
                ).fetchall()
            )
            spec_rows.extend(
                conn.execute(
                    f"""
                    SELECT f.rowid, f.entity_id, f.title, f.jtbd_or_rule, f.body_text, f.symbols, e.type, e.data_json
                    FROM specs_fts f
                    JOIN entities e ON e.id = f.entity_id
                    WHERE e.type != 'invariant'
                      AND f.entity_id IN ({ph});
                    """,
                    tuple(chunk),
                ).fetchall()
            )
    else:
        raw_sym_rows = list(
            conn.execute(
                f"""
                SELECT DISTINCT entity_id, symbol, file_path FROM code_symbols
                WHERE is_test = 0
                  AND kind IN ({kinds_sql})
                ORDER BY entity_id, symbol, file_path;
                """
            ).fetchall()
        )
        spec_rows = conn.execute(
            """
            SELECT f.rowid, f.entity_id, f.title, f.jtbd_or_rule, f.body_text, f.symbols, e.type, e.data_json
            FROM specs_fts f
            JOIN entities e ON e.id = f.entity_id
            WHERE e.type != 'invariant';
            """
        ).fetchall()

    by_entity = _collect_entity_fts_tokens(raw_sym_rows)

    for srow in spec_rows:
        rowid = srow[0]
        entity_id = srow[1]
        cur_symbols = str(srow[5] or "")
        if entity_id in local_base_symbols:
            base_symbols = local_base_symbols[entity_id]
        else:
            title = str(srow[2] or "")
            jtbd_or_rule = str(srow[3] or "")
            body_clean = str(srow[4] or "")
            decompounded = compound_identifier_subtokens(f"{title} {jtbd_or_rule} {body_clean}")
            base_symbols = decompounded.strip() if decompounded else ""

        existing_tokens = set(base_symbols.split())
        new_parts: list[str] = []
        for tok in by_entity.get(entity_id, ()):
            if tok and tok not in existing_tokens:
                new_parts.append(tok)
                existing_tokens.add(tok)

        recomputed = f"{base_symbols} {' '.join(new_parts)}".strip()
        if recomputed != cur_symbols:
            conn.execute("UPDATE specs_fts SET symbols = ? WHERE rowid = ?;", (recomputed, rowid))
