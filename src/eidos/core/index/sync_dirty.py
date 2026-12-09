"""Dirty detection, ownership reconciliation, sibling test-dir discovery, and Composer manifest digests (CMP-INCREMENTAL-SYNC-ENGINE)."""

from __future__ import annotations

import contextlib
import hashlib
import os
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eidos.core.index.cochange import is_cochange_dirty
from eidos.core.index.code_graph import (
    _CODE_EXTS,
    _CodeOwnershipResolver,
    _normalize_rel_path,
    index_source_file,
    store_code_symbols,
)
from eidos.core.index.spec_edges import (
    delete_spec_fts_rows,
    index_test_bindings,
)
from eidos.core.index.storage import (
    _advisory_db_lock,
    _immediate_write_transaction,
    _resolve_conn_db_path,
    escape_sql_like,
    json_dumps,
    parse_json_dict,
)
from eidos.core.workspace.config import EidosConfig, find_config_file, load_repo_config_with_errors
from eidos.core.workspace.project import (
    STANDARD_EXCLUDED_DIRS,
    _is_dir_excluded_by_patterns,
    _is_test_dir_segment,
    _safe_resolve_or_none,
    discover_nested_subproject_prefixes,
    discover_nested_subproject_roots,
    expand_brace_globs,
    is_dotnet_bin_dir,
    is_excluded_by_config,
    is_polyglot_test_file,
    parse_test_binding,
)

_GOVERNED_TEXT_EXTS = _CODE_EXTS | frozenset({".md", ".toml", ".json", ".yaml", ".yml"})

_BINARY_OR_ARCHIVE_EXTS = frozenset(
    {
        ".pyc",
        ".db",
        ".sqlite",
        ".sqlite3",
        ".lock",
        ".png",
        ".jpg",
        ".jpeg",
        ".ico",
        ".wasm",
        ".gz",
        ".tar",
        ".zip",
        ".tgz",
    }
)

_EXCLUDED_FILENAMES = frozenset(
    {
        "pnpm-lock.yaml",
        "package-lock.json",
        "yarn.lock",
        "Cargo.lock",
        "uv.lock",
        "poetry.lock",
        "composer.lock",
        "Gemfile.lock",
    }
)


_json_dumps = json_dumps


def _compute_repo_config_sha256(eidos_dir: Path, repo_root: Path) -> str:
    """Return SHA-256 hex digest of optional <eidos_dir>/eidos.yaml, or empty string when absent."""
    cfg_path = find_config_file(eidos_dir=eidos_dir, repo_root=repo_root)
    if cfg_path is None:
        return ""
    try:
        return hashlib.sha256(cfg_path.read_bytes()).hexdigest()
    except OSError:
        return ""


def _compute_php_composer_manifests_sha256(
    repo_root: Path,
    php_rel_paths: Iterable[str],
    nested_dir_strs: set[str],
    ws_exclude: tuple[str, ...],
) -> str:
    """Return deterministic SHA-256 digest of all repository-contained composer.json manifests covering PHP files."""
    php_paths = [p for p in php_rel_paths if p and p.lower().endswith(".php")]
    if not php_paths:
        return ""
    root_res = repo_root.resolve()
    nested_prefixes = tuple(
        os.path.relpath(nd, str(root_res)).replace("\\", "/").rstrip("/") + "/"
        for nd in nested_dir_strs
        if os.path.normpath(nd).startswith(str(root_res) + os.sep)
    )
    candidate_dirs: set[Path] = set()
    if (root_res / "composer.json").is_file():
        candidate_dirs.add(root_res)
    for rel_php in php_paths:
        cur = (root_res / rel_php).parent
        while cur != root_res and cur.is_relative_to(root_res):
            if os.path.normpath(str(cur)) in nested_dir_strs:
                break
            candidate_dirs.add(cur)
            cur = cur.parent

    entries: list[tuple[str, str]] = []
    for cdir in sorted(candidate_dirs):
        comp_path = cdir / "composer.json"
        if not comp_path.is_file():
            continue
        try:
            comp_res = comp_path.resolve()
            if not comp_res.is_relative_to(root_res):
                continue
            rel_comp = comp_res.relative_to(root_res).as_posix()
        except (OSError, RuntimeError, ValueError):
            continue
        if nested_prefixes and rel_comp.startswith(nested_prefixes):
            continue
        if ws_exclude and is_excluded_by_config(rel_comp, ws_exclude):
            continue
        try:
            file_digest = hashlib.sha256(comp_res.read_bytes()).hexdigest()
        except OSError:
            continue
        entries.append((rel_comp, file_digest))

    if not entries:
        return ""
    hasher = hashlib.sha256()
    for rel_comp, file_digest in sorted(entries):
        hasher.update(f"{rel_comp}:{file_digest}\n".encode())
    return hasher.hexdigest()


def _check_php_composer_dirty(
    conn: sqlite3.Connection,
    repo_root: Path,
    ws_exclude: tuple[str, ...],
    *,
    repo_config: EidosConfig | None = None,
    php_rel_paths: Iterable[str] | None = None,
    nested_dir_strs: set[str] | None = None,
) -> tuple[bool, str]:
    """Return ``(is_dirty, current_composer_sha)`` for PHP Composer manifests (short-circuiting when zero ``.php`` files exist)."""
    php_paths = (
        [p for p in php_rel_paths if p and p.lower().endswith(".php")]
        if php_rel_paths is not None
        else [
            str(r[0])
            for r in conn.execute(
                "SELECT rel_path FROM indexed_files WHERE doc_type IN ('code/source', 'code/test') AND lower(rel_path) LIKE '%.php';"
            ).fetchall()
            if r[0]
        ]
    )
    if not php_paths:
        current_sha = ""
    else:
        eff_nested = (
            nested_dir_strs
            if nested_dir_strs is not None
            else {
                os.path.normpath(str(p)) for p in discover_nested_subproject_roots(repo_root, repo_config=repo_config)
            }
        )
        current_sha = _compute_php_composer_manifests_sha256(repo_root, php_paths, eff_nested, ws_exclude)
    meta_row = conn.execute("SELECT value FROM metadata WHERE key = 'php_composer_manifests_sha256';").fetchone()
    stored_sha = str(meta_row[0]) if meta_row is not None else None
    is_dirty = (stored_sha is None and current_sha != "") or (stored_sha is not None and stored_sha != current_sha)
    return is_dirty, current_sha


def _declared_invariant_test_binding_files(conn: sqlite3.Connection) -> set[str]:
    """Return normalized repo-relative paths explicitly targeted by active spec invariant ``test_binding`` fields."""
    files: set[str] = set()
    for row in conn.execute("SELECT data_json FROM entities WHERE type = 'invariant';").fetchall():
        idata = parse_json_dict(row[0])
        tb_raw = str(idata.get("test_binding") or "").strip()
        if not tb_raw or tb_raw.upper() == "TBD":
            continue
        parsed = parse_test_binding(tb_raw, allow_bare_file=True)
        if parsed is not None and parsed[0]:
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


def _evict_spec_entity_cascade(
    conn: sqlite3.Connection,
    doc_id: str,
    rel_path: str,
    *,
    evict_code_and_edges: bool = False,
) -> bool:
    """Evict a spec entity and its file-scoped child invariants (returning True when ``rel_path`` was sole owner)."""
    other_owner = (
        conn.execute(
            "SELECT 1 FROM entities WHERE id = ? AND file_path != ?;",
            (doc_id, rel_path),
        ).fetchone()
        if doc_id
        else True
    )
    if other_owner is None:
        delete_spec_fts_rows(conn, doc_id, rel_path)
        if evict_code_and_edges:
            conn.execute(
                "DELETE FROM edges WHERE source_id = ? OR target_id = ? "
                "OR source_id IN (SELECT id FROM entities WHERE file_path = ? AND type = 'invariant') "
                "OR (target_id IN (SELECT id FROM entities WHERE file_path = ? AND type = 'invariant') "
                "    AND source_id IN (SELECT id FROM entities));",
                (doc_id, doc_id, rel_path, rel_path),
            )
            conn.execute("DELETE FROM code_symbols WHERE entity_id = ?;", (doc_id,))
            conn.execute("DELETE FROM symbol_references WHERE entity_id = ?;", (doc_id,))
        conn.execute(
            "DELETE FROM symbol_mappings WHERE entity_id = ? OR entity_id IN "
            "(SELECT id FROM entities WHERE file_path = ? AND type = 'invariant');",
            (doc_id, rel_path),
        )
        conn.execute(
            "DELETE FROM entities WHERE id = ? OR (file_path = ? AND type = 'invariant');",
            (doc_id, rel_path),
        )
        conn.execute("DELETE FROM memory_freshness_cache WHERE memory_id = ?;", (doc_id,))
        return True

    conn.execute(
        "DELETE FROM specs_fts WHERE entity_id IN (SELECT id FROM entities WHERE file_path = ?);",
        (rel_path,),
    )
    conn.execute(
        "DELETE FROM edges WHERE source_id IN (SELECT id FROM entities WHERE file_path = ? AND type = 'invariant') "
        "OR (target_id IN (SELECT id FROM entities WHERE file_path = ? AND type = 'invariant') "
        "    AND source_id IN (SELECT id FROM entities));",
        (rel_path, rel_path),
    )
    conn.execute(
        "DELETE FROM symbol_mappings WHERE entity_id IN "
        "(SELECT id FROM entities WHERE file_path = ? AND type = 'invariant');",
        (rel_path,),
    )
    conn.execute("DELETE FROM entities WHERE file_path = ?;", (rel_path,))
    return False


def _extract_test_include_targets(
    root: Path,
    patterns: tuple[str, ...],
    nested_dir_strs: set[str],
    ws_exclude: tuple[str, ...],
) -> tuple[list[str], list[str]]:
    """Resolve root directories and files referenced by workspace.tests.include globs (including braces & leading wildcards)."""
    dirs: list[str] = []
    seen_dirs: set[str] = set()
    files: list[str] = []
    seen_files: set[str] = set()
    leading_wildcard_pats: list[str] = []
    root_res = root.resolve()
    root_str = str(root_res)

    for raw_pat in patterns:
        for expanded in expand_brace_globs(raw_pat):
            raw_norm = expanded.strip().replace("\\", "/")
            has_trailing_slash = raw_norm.endswith("/")
            while raw_norm.startswith("./"):
                raw_norm = raw_norm[2:]
            pat = raw_norm.strip("/")
            if not pat or any(seg == ".." for seg in pat.split("/")):
                continue
            has_star_q = any(ch in pat for ch in "*?")
            has_bracket = "[" in pat
            handled_literal = False
            if not has_star_q and has_bracket:
                lit_full = os.path.normpath(os.path.join(root_str, pat))
                resolved_lit = _safe_resolve_or_none(Path(lit_full))
                if (
                    resolved_lit is not None
                    and resolved_lit.is_relative_to(root_res)
                    and lit_full not in nested_dir_strs
                    and os.path.exists(lit_full)
                ):
                    handled_literal = True
                    if not (ws_exclude and is_excluded_by_config(pat, ws_exclude)):
                        if os.path.isdir(lit_full):
                            if lit_full not in seen_dirs:
                                seen_dirs.add(lit_full)
                                dirs.append(lit_full)
                        elif os.path.isfile(lit_full) and lit_full not in seen_files:
                            seen_files.add(lit_full)
                            files.append(lit_full)
            if handled_literal:
                continue
            if has_star_q or has_bracket:
                if has_star_q and has_bracket:
                    lit_parts: list[str] = []
                    for part in pat.split("/"):
                        if any(ch in part for ch in "*?"):
                            break
                        if part:
                            lit_parts.append(part)
                    lit_prefix = "/".join(lit_parts)
                    if lit_prefix and "[" in lit_prefix:
                        lit_full = os.path.normpath(os.path.join(root_str, lit_prefix))
                        resolved_lit = _safe_resolve_or_none(Path(lit_full))
                        if (
                            resolved_lit is not None
                            and resolved_lit.is_relative_to(root_res)
                            and lit_full not in nested_dir_strs
                            and os.path.isdir(lit_full)
                        ):
                            if (
                                not (ws_exclude and _is_dir_excluded_by_patterns(lit_prefix, ws_exclude))
                                and lit_full not in seen_dirs
                            ):
                                seen_dirs.add(lit_full)
                                dirs.append(lit_full)
                            continue
                prefix_parts: list[str] = []
                for part in pat.split("/"):
                    if any(ch in part for ch in "*?["):
                        break
                    if part:
                        prefix_parts.append(part)
                prefix = "/".join(prefix_parts)
                if not prefix:
                    leading_wildcard_pats.append(f"{pat}/" if has_trailing_slash else pat)
                    continue
                if ws_exclude and _is_dir_excluded_by_patterns(prefix, ws_exclude):
                    continue
                full_p = os.path.normpath(os.path.join(root_str, prefix))
                resolved_full = _safe_resolve_or_none(Path(full_p))
                if resolved_full is None or not resolved_full.is_relative_to(root_res):
                    continue
                if full_p not in nested_dir_strs and full_p not in seen_dirs and os.path.isdir(full_p):
                    seen_dirs.add(full_p)
                    dirs.append(full_p)
            else:
                if ws_exclude and is_excluded_by_config(pat, ws_exclude):
                    continue
                full_p = os.path.normpath(os.path.join(root_str, pat))
                resolved_full = _safe_resolve_or_none(Path(full_p))
                if resolved_full is None or not resolved_full.is_relative_to(root_res):
                    continue
                if full_p in nested_dir_strs:
                    continue
                if os.path.isdir(full_p):
                    if full_p not in seen_dirs:
                        seen_dirs.add(full_p)
                        dirs.append(full_p)
                elif os.path.isfile(full_p) and full_p not in seen_files:
                    seen_files.add(full_p)
                    files.append(full_p)

    if leading_wildcard_pats and root_res.is_dir():
        for dirpath, dirnames, filenames in os.walk(root_str):
            next_dirs: list[str] = []
            for d in dirnames:
                if d in STANDARD_EXCLUDED_DIRS or d.startswith("."):
                    continue
                child_str = os.path.normpath(os.path.join(dirpath, d))
                if child_str in nested_dir_strs or is_dotnet_bin_dir(Path(child_str)):
                    continue
                if ws_exclude:
                    rel_d = os.path.relpath(child_str, root_str).replace("\\", "/")
                    if _is_dir_excluded_by_patterns(rel_d, ws_exclude):
                        continue
                next_dirs.append(d)
            dirnames[:] = next_dirs
            for fn in filenames:
                if Path(fn).suffix.lower() not in _CODE_EXTS:
                    continue
                full_f = os.path.normpath(os.path.join(dirpath, fn))
                if full_f in seen_files:
                    continue
                p_full = Path(full_f)
                if p_full.is_symlink():
                    continue
                resolved_full = _safe_resolve_or_none(p_full)
                if resolved_full is None or not resolved_full.is_relative_to(root_res):
                    continue
                rel_f = os.path.relpath(full_f, root_str).replace("\\", "/")
                if ws_exclude and is_excluded_by_config(rel_f, ws_exclude):
                    continue
                if is_excluded_by_config(rel_f, leading_wildcard_pats):
                    seen_files.add(full_f)
                    files.append(full_f)

    return dirs, files


def _is_governed_source_file(path_str: str) -> bool:
    """Return True if ``path_str`` has a governed source/text extension and is not a lockfile or archive."""
    slash = path_str.rfind("/")
    if "\\" in path_str:
        slash = max(slash, path_str.rfind("\\"))
    base = path_str[slash + 1 :] if slash >= 0 else path_str
    if not base or base[0] == "." or base in _EXCLUDED_FILENAMES:
        return False
    dot = base.rfind(".")
    if dot <= 0:
        return False
    ext = base[dot:].lower()
    if ext not in _GOVERNED_TEXT_EXTS:
        return False
    if base.find(".") == dot:
        return True
    parts = base.lower().split(".")[1:-1]
    return not any(f".{p}" in _BINARY_OR_ARCHIVE_EXTS for p in parts)


@dataclass
class IndexSyncStats:
    """Statistics from an incremental index sync pass."""

    total_specs_scanned: int = 0
    indexed_new: int = 0
    updated_modified: int = 0
    pruned_deleted: int = 0
    duration_ms: float = 0.0
    was_clean: bool = True
    duplicate_id_collisions: list[str] = field(default_factory=list)


def reconcile_code_ownership(
    index: Any,
    conn: sqlite3.Connection,
    ast_idx: Any,
    resolver: _CodeOwnershipResolver,
    processed: set[str],
    *,
    repo_config: EidosConfig | None = None,
) -> set[str]:
    """Recursively index every container package directory and re-attribute files whose owners changed.

    Returns the set of entity IDs whose code-symbol ownership changed during reconciliation.
    """
    changed_owner_ids: set[str] = set()

    def _record_owner(eid: Any) -> None:
        s = str(eid or "").strip()
        if s and s not in ("source", "tests"):
            changed_owner_ids.add(s)

    cfg = (
        repo_config
        if repo_config is not None
        else load_repo_config_with_errors(eidos_dir=index.eidos_dir, repo_root=index.root)[0]
    )
    ws_exclude = cfg.workspace.exclude
    nested_roots = set(discover_nested_subproject_roots(index.root, repo_config=cfg))
    nested_prefixes = discover_nested_subproject_prefixes(index.root, repo_config=cfg)
    candidates: dict[str, Path] = {}
    pkg_dirs = resolver.package_dirs()
    for pkg in sorted(pkg_dirs):
        abs_pkg = (index.root / pkg).resolve()
        if not abs_pkg.is_dir() or abs_pkg in nested_roots:
            continue
        if ws_exclude:
            try:
                rel_pkg = abs_pkg.relative_to(index.root).as_posix()
            except ValueError:
                rel_pkg = pkg
            if _is_dir_excluded_by_patterns(rel_pkg, ws_exclude):
                continue
        for dirpath, dirnames, filenames in os.walk(str(abs_pkg)):
            next_dirs: list[str] = []
            for d in sorted(dirnames):
                child = Path(dirpath) / d
                if (
                    d in STANDARD_EXCLUDED_DIRS
                    or d.startswith(".")
                    or child.resolve() in nested_roots
                    or is_dotnet_bin_dir(child)
                ):
                    continue
                if ws_exclude:
                    try:
                        rel_dir = child.relative_to(index.root).as_posix()
                    except ValueError:
                        rel_dir = d
                    if _is_dir_excluded_by_patterns(rel_dir, ws_exclude):
                        continue
                next_dirs.append(d)
            dirnames[:] = next_dirs
            for fn in sorted(filenames):
                p_file = Path(dirpath) / fn
                if not _is_governed_source_file(fn):
                    continue
                try:
                    rel_code = str(p_file.relative_to(index.root)).replace("\\", "/")
                except ValueError:
                    continue
                if nested_prefixes and rel_code.startswith(nested_prefixes):
                    continue
                if ws_exclude and is_excluded_by_config(rel_code, ws_exclude):
                    continue
                candidates.setdefault(rel_code, p_file)

    manifest = {
        r["rel_path"]: r["doc_id"]
        for r in conn.execute("SELECT rel_path, doc_id FROM indexed_files WHERE doc_type = 'code/source';")
    }
    spec_files = {
        _normalize_rel_path(exp_s)
        for r in conn.execute("SELECT DISTINCT symbol FROM symbol_mappings WHERE kind = 'specification_file';")
        if r[0]
        for exp_s in expand_brace_globs(str(r[0]))
        if not any(ch in exp_s for ch in "*?")
    }
    for rel_code in sorted(set(manifest) | resolver.declared_files() | spec_files):
        if nested_prefixes and rel_code.startswith(nested_prefixes):
            continue
        if ws_exclude and is_excluded_by_config(rel_code, ws_exclude):
            continue
        if rel_code not in candidates:
            abs_known = (index.root / rel_code).resolve()
            if abs_known.is_file() and _is_governed_source_file(abs_known.name):
                candidates[rel_code] = abs_known

    # Bidirectional reclassification: demote code/test rows back to code/source when workspace.tests config excludes them,
    # while preserving files explicitly targeted by active spec invariant test_binding declarations.
    explicit_test_bindings = _declared_invariant_test_binding_files(conn)
    existing_tests = [
        r["rel_path"]
        for r in conn.execute("SELECT rel_path FROM indexed_files WHERE doc_type = 'code/test';").fetchall()
    ]
    for rel_test in existing_tests:
        if rel_test in processed:
            continue
        if nested_prefixes and rel_test.startswith(nested_prefixes):
            continue
        if ws_exclude and is_excluded_by_config(rel_test, ws_exclude):
            continue
        is_explicit_tb = rel_test in explicit_test_bindings and not (
            cfg.workspace.tests.exclude and is_excluded_by_config(rel_test, cfg.workspace.tests.exclude)
        )
        if not is_explicit_tb and not is_polyglot_test_file(
            rel_test,
            repo_root=index.root,
            eidos_dir=index.eidos_dir,
            package_paths=pkg_dirs,
            repo_config=cfg,
        ):
            store_code_symbols(conn, rel_test, [], [])
            _delete_test_binding_artifacts(conn, rel_test)
            abs_test = (index.root / rel_test).resolve()
            if (
                abs_test.is_file()
                and _is_governed_source_file(abs_test.name)
                and (rel_test in candidates or bool(resolver.owners(rel_test)))
            ):
                stat = abs_test.stat()
                raw_bytes = abs_test.read_bytes()
                index_source_file(
                    conn,
                    ast_idx,
                    abs_test,
                    rel_test,
                    stat.st_mtime,
                    hashlib.sha256(raw_bytes).hexdigest(),
                    resolver,
                    raw_bytes=raw_bytes,
                )
                for owner_id in resolver.owners(rel_test):
                    _record_owner(owner_id)
                processed.add(rel_test)
            else:
                conn.execute("DELETE FROM indexed_files WHERE rel_path = ?;", (rel_test,))
                conn.execute("DELETE FROM file_tokens_fts WHERE rel_path = ?;", (rel_test,))

    for rel_code, p_file in sorted(candidates.items()):
        if rel_code in processed:
            continue
        is_explicit_tb = rel_code in explicit_test_bindings and not (
            cfg.workspace.tests.exclude and is_excluded_by_config(rel_code, cfg.workspace.tests.exclude)
        )
        if is_explicit_tb or is_polyglot_test_file(
            rel_code,
            repo_root=index.root,
            eidos_dir=index.eidos_dir,
            package_paths=pkg_dirs,
            repo_config=cfg,
        ):
            if rel_code in manifest:
                _record_owner(manifest[rel_code])
                for (prev_eid,) in conn.execute(
                    "SELECT DISTINCT entity_id FROM code_symbols WHERE file_path = ? AND is_test = 0;",
                    (rel_code,),
                ).fetchall():
                    _record_owner(prev_eid)
                store_code_symbols(conn, rel_code, [], [])
                conn.execute("DELETE FROM symbol_mappings WHERE symbol = ? AND kind = 'source_path';", (rel_code,))
                stat = p_file.stat()
                raw_bytes = p_file.read_bytes()
                t_sha = hashlib.sha256(raw_bytes).hexdigest()
                conn.execute(
                    """
                    INSERT OR REPLACE INTO indexed_files (rel_path, mtime, sha256, doc_id, doc_type)
                    VALUES (?, ?, ?, 'tests', 'code/test');
                    """,
                    (rel_code, stat.st_mtime, t_sha),
                )
                index_test_bindings(
                    conn, ast_idx, p_file, rel_code, sha=t_sha, raw_bytes=raw_bytes, mtime_ns=stat.st_mtime_ns
                )
                processed.add(rel_code)
            continue
        owners = resolver.owners(rel_code)
        stored: set[str] | None = None
        if rel_code in manifest and manifest[rel_code] == (owners[0] if owners else "source"):
            stored = {
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT entity_id FROM code_symbols WHERE file_path = ? AND is_test = 0;", (rel_code,)
                )
            }
            if not stored or stored == set(owners):
                continue
        if stored is None:
            stored = {
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT entity_id FROM code_symbols WHERE file_path = ? AND is_test = 0;", (rel_code,)
                )
            }
        if rel_code in manifest:
            _record_owner(manifest[rel_code])
        for prev_eid in stored:
            _record_owner(prev_eid)
        for new_eid in owners:
            _record_owner(new_eid)
        stat = p_file.stat()
        raw_bytes = p_file.read_bytes()
        index_source_file(
            conn,
            ast_idx,
            p_file,
            rel_code,
            stat.st_mtime,
            hashlib.sha256(raw_bytes).hexdigest(),
            resolver,
            raw_bytes=raw_bytes,
        )
    return changed_owner_ids


def _discover_sibling_test_dirs(
    root: Path,
    candidate_dirs: list[Path],
    nested_dir_strs: set[str],
    *,
    ws_exclude: tuple[str, ...] = (),
) -> list[str]:
    """Discover root and sibling test directories (e.g. ``*.Tests``, ``*.UnitTests``) near tracked package roots."""
    resolved_root = root.resolve()
    parent_dirs: list[Path] = [resolved_root]
    seen_parents: set[Path] = {resolved_root}
    for cand in candidate_dirs:
        parent = cand.resolve().parent
        if parent not in seen_parents and (parent == resolved_root or parent.is_relative_to(resolved_root)):
            seen_parents.add(parent)
            parent_dirs.append(parent)

    discovered: list[str] = []
    seen_dirs: set[str] = set()
    for pdir in parent_dirs:
        if not pdir.is_dir():
            continue
        with contextlib.suppress(OSError), os.scandir(pdir) as it:
            for entry in it:
                if entry.name.startswith(".") or entry.name in STANDARD_EXCLUDED_DIRS:
                    continue
                try:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                norm_dir = os.path.normpath(entry.path)
                if norm_dir in nested_dir_strs or norm_dir in seen_dirs:
                    continue
                if ws_exclude:
                    try:
                        rel_entry = Path(norm_dir).resolve().relative_to(resolved_root).as_posix()
                    except ValueError:
                        rel_entry = entry.name
                    if _is_dir_excluded_by_patterns(rel_entry, ws_exclude):
                        continue
                if _is_test_dir_segment(entry.name, allow_root_names=True):
                    seen_dirs.add(norm_dir)
                    discovered.append(norm_dir)
    return discovered


def check_index_dirty(index: Any) -> tuple[bool, list[Path], list[Path]]:
    """Perform sub-5ms dirty checking comparing filesystem mtime with indexed state."""
    conn = index._get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT rel_path, mtime, sha256 FROM indexed_files;")
    db_files = {row["rel_path"]: (row["mtime"], row["sha256"]) for row in cursor.fetchall()}

    disk_files: set[str] = set()
    to_update: list[Path] = []
    mtime_refreshes: list[tuple[float, str]] = []

    if not index.eidos_dir.exists():
        deleted = [Path(rel) for rel in db_files]
        return len(deleted) > 0, [], deleted

    cfg, _ = load_repo_config_with_errors(eidos_dir=index.eidos_dir, repo_root=index.root)
    ws_exclude = cfg.workspace.exclude

    root_str = str(index.root)
    root_prefix = root_str if root_str.endswith(("/", "\\")) else root_str + os.sep
    root_len = len(root_prefix)
    nested_roots = set(discover_nested_subproject_roots(index.root, repo_config=cfg))
    nested_dir_strs = {os.path.normpath(str(nr)) for nr in nested_roots}
    nested_prefixes = discover_nested_subproject_prefixes(index.root, repo_config=cfg)

    def _rel_path(full_str: str) -> str:
        if full_str.startswith(root_prefix):
            return full_str[root_len:].replace("\\", "/")
        try:
            return os.path.relpath(full_str, root_str).replace("\\", "/")
        except ValueError:
            return full_str.replace("\\", "/")

    def _check_file_str(full_str: str, rel_key: str, st_mtime: float) -> None:
        cached = db_files.get(rel_key)
        if not cached:
            to_update.append(Path(full_str))
        elif abs(st_mtime - cached[0]) > 1e-7:
            try:
                with open(full_str, "rb") as f:
                    digest = hashlib.sha256(f.read()).hexdigest()
            except OSError:
                return
            if digest != cached[1]:
                to_update.append(Path(full_str))
            else:
                mtime_refreshes.append((st_mtime, rel_key))
                db_files[rel_key] = (st_mtime, cached[1])

    # 1. Living specifications in eidos/ (.adoc)
    def _scan_eidos_dir(dir_path: str) -> None:
        try:
            with os.scandir(dir_path) as it:
                for entry in it:
                    name = entry.name
                    if name.startswith("."):
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            _scan_eidos_dir(entry.path)
                            continue
                    except OSError:
                        continue
                    if not name.endswith(".adoc") or name.startswith("_") or name.lower() == "readme.adoc":
                        continue
                    full_path = entry.path
                    rel_p = _rel_path(full_path)
                    disk_files.add(rel_p)
                    try:
                        st = entry.stat()
                    except OSError:
                        continue
                    _check_file_str(full_path, rel_p, st.st_mtime)
        except OSError:
            return

    _scan_eidos_dir(str(index.eidos_dir))

    # 2. Tracked code, test, and governed text files
    excluded_dirs = STANDARD_EXCLUDED_DIRS
    tracked_code_dirs: set[str] = set()
    explicit_code_files: list[str] = []

    for std_dir in ("src", "tests", "test"):
        cand = os.path.normpath(os.path.join(root_str, std_dir))
        if os.path.isdir(cand) and cand not in nested_dir_strs:
            if ws_exclude and _is_dir_excluded_by_patterns(std_dir, ws_exclude):
                continue
            tracked_code_dirs.add(cand)

    inc_dirs, inc_files = _extract_test_include_targets(
        index.root,
        cfg.workspace.tests.include,
        nested_dir_strs,
        ws_exclude,
    )
    explicit_code_files.extend(inc_files)

    package_paths: set[str] = set()
    cursor.execute(
        "SELECT DISTINCT symbol FROM symbol_mappings WHERE kind IN ('package_path', 'source_path', 'owned_path', 'test_binding', 'specification_file');"
    )
    package_paths.update(row[0].strip() for row in cursor.fetchall())
    for raw_pp in sorted(package_paths):
        if not raw_pp:
            continue
        for exp_pp in expand_brace_globs(raw_pp.replace("\\", "/")):
            pp = exp_pp.strip()
            if not pp:
                continue
            if any(ch in pp for ch in "*?["):
                candidates_pp: list[str] = []
                if not any(ch in pp for ch in "*?"):
                    lit_full = os.path.normpath(os.path.join(root_str, pp))
                    if not any(seg == ".." for seg in pp.split("/")) and os.path.exists(lit_full):
                        candidates_pp.append(pp)
                else:
                    lit_parts = []
                    for part in pp.split("/"):
                        if any(ch in part for ch in "*?"):
                            break
                        if part:
                            lit_parts.append(part)
                    lit_pp = "/".join(lit_parts)
                    if (
                        lit_pp
                        and "[" in lit_pp
                        and not any(seg == ".." for seg in lit_parts)
                        and os.path.isdir(os.path.normpath(os.path.join(root_str, lit_pp)))
                    ):
                        candidates_pp.append(lit_pp)
                if not candidates_pp:
                    prefix_parts = []
                    for part in pp.split("/"):
                        if any(ch in part for ch in "*?["):
                            break
                        if part:
                            prefix_parts.append(part)
                    pref = "/".join(prefix_parts)
                    if pref:
                        candidates_pp.append(pref)
            else:
                candidates_pp = [pp]
            for cand_pp in candidates_pp:
                full_pp = os.path.normpath(os.path.join(root_str, cand_pp))
                if full_pp in nested_dir_strs:
                    continue
                if os.path.isdir(full_pp):
                    if ws_exclude and _is_dir_excluded_by_patterns(_rel_path(full_pp), ws_exclude):
                        continue
                    tracked_code_dirs.add(full_pp)
                else:
                    explicit_code_files.append(full_pp)

    for sibling_test_dir in _discover_sibling_test_dirs(
        index.root,
        [Path(d) for d in sorted(tracked_code_dirs)],
        nested_dir_strs,
        ws_exclude=ws_exclude,
    ):
        tracked_code_dirs.add(sibling_test_dir)

    # Deduplicate child directories whose parent directory is already in tracked_code_dirs
    top_code_dirs: list[str] = []
    for d in sorted(tracked_code_dirs):
        if not any(d == parent or d.startswith(parent + os.sep) for parent in top_code_dirs):
            top_code_dirs.append(d)

    top_code_prefixes = tuple(d + os.sep for d in top_code_dirs if os.path.isdir(d))

    def _is_covered_by_top_code_dirs(abs_path: str) -> bool:
        if not _is_governed_source_file(abs_path):
            return False
        for pref in top_code_prefixes:
            if abs_path.startswith(pref):
                sub_parts = abs_path[len(pref) :].split(os.sep)[:-1]
                if not any(part in excluded_dirs or part.startswith(".") for part in sub_parts):
                    return True
        return False

    def _scan_code_dir(dir_path: str, *, test_only: bool = False) -> None:
        if os.path.normpath(dir_path) in nested_dir_strs:
            return
        if ws_exclude:
            rel_d = _rel_path(dir_path)
            if rel_d and rel_d != "." and _is_dir_excluded_by_patterns(rel_d, ws_exclude):
                return
        try:
            with os.scandir(dir_path) as it:
                for entry in it:
                    name = entry.name
                    if name.startswith(".") or name in excluded_dirs:
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if os.path.normpath(entry.path) in nested_dir_strs or is_dotnet_bin_dir(Path(entry.path)):
                                continue
                            if ws_exclude and _is_dir_excluded_by_patterns(_rel_path(entry.path), ws_exclude):
                                continue
                            _scan_code_dir(entry.path, test_only=test_only)
                            continue
                    except OSError:
                        continue
                    if not _is_governed_source_file(name):
                        continue
                    full_file = entry.path
                    rel_code = _rel_path(full_file)
                    if nested_prefixes and rel_code.startswith(nested_prefixes):
                        continue
                    if ws_exclude and is_excluded_by_config(rel_code, ws_exclude):
                        continue
                    if test_only and not is_polyglot_test_file(
                        rel_code,
                        repo_root=index.root,
                        eidos_dir=index.eidos_dir,
                        repo_config=cfg,
                    ):
                        continue
                    if rel_code in disk_files:
                        continue
                    disk_files.add(rel_code)
                    try:
                        st = entry.stat()
                    except OSError:
                        continue
                    _check_file_str(full_file, rel_code, st.st_mtime)
        except OSError:
            return

    for code_dir in top_code_dirs:
        if os.path.isdir(code_dir):
            _scan_code_dir(code_dir)

    for inc_dir in inc_dirs:
        if os.path.isdir(inc_dir) and not any(
            inc_dir == parent or inc_dir.startswith(parent + os.sep) for parent in top_code_dirs
        ):
            _scan_code_dir(inc_dir, test_only=True)

    for full_pp in explicit_code_files:
        rel_code = _rel_path(full_pp)
        if nested_prefixes and rel_code.startswith(nested_prefixes):
            continue
        if ws_exclude and is_excluded_by_config(rel_code, ws_exclude):
            continue
        if rel_code in disk_files:
            continue
        if not _is_covered_by_top_code_dirs(full_pp) and _is_governed_source_file(full_pp) and os.path.isfile(full_pp):
            disk_files.add(rel_code)
            try:
                stat = os.stat(full_pp)
            except OSError:
                continue
            _check_file_str(full_pp, rel_code, stat.st_mtime)

    for rel_tracked in db_files:
        if nested_prefixes and rel_tracked.startswith(nested_prefixes):
            continue
        if not rel_tracked.endswith(".adoc") and rel_tracked not in disk_files:
            if ws_exclude and is_excluded_by_config(rel_tracked, ws_exclude):
                continue
            abs_tracked = os.path.normpath(os.path.join(root_str, rel_tracked))
            if _is_covered_by_top_code_dirs(abs_tracked):
                continue
            if os.path.isfile(abs_tracked):
                disk_files.add(rel_tracked)
                try:
                    stat = os.stat(abs_tracked)
                except OSError:
                    continue
                _check_file_str(abs_tracked, rel_tracked, stat.st_mtime)

    if mtime_refreshes:
        lock_db = _resolve_conn_db_path(conn, getattr(index, "db_path", None))
        with _advisory_db_lock(lock_db, non_blocking=True) as acquired:
            if acquired:
                with contextlib.suppress(sqlite3.OperationalError), _immediate_write_transaction(conn):
                    conn.executemany(
                        "UPDATE indexed_files SET mtime = ? WHERE rel_path = ?;",
                        mtime_refreshes,
                    )

    to_update.sort()
    deleted = sorted(Path(rel) for rel in db_files.keys() - disk_files)
    needs_test_imports = False
    needs_ast_fts_enrichment = False
    needs_ast_constants_backfill = False
    if not to_update and not deleted and db_files:
        ti_row = cursor.execute("SELECT value FROM metadata WHERE key = 'test_imports_indexed';").fetchone()
        if ti_row is None or ti_row[0] != "1":
            has_tests = cursor.execute("SELECT 1 FROM indexed_files WHERE doc_type = 'code/test' LIMIT 1;").fetchone()
            needs_test_imports = has_tests is not None
        fts_row = cursor.execute("SELECT value FROM metadata WHERE key = 'ast_fts_symbols_enriched';").fetchone()
        if fts_row is None or fts_row[0] != "1":
            has_code = cursor.execute("SELECT 1 FROM indexed_files WHERE doc_type = 'code/source' LIMIT 1;").fetchone()
            needs_ast_fts_enrichment = has_code is not None
        const_row = cursor.execute("SELECT value FROM metadata WHERE key = 'ast_constants_indexed';").fetchone()
        if const_row is None or const_row[0] != "1":
            has_code_c = cursor.execute(
                "SELECT 1 FROM indexed_files WHERE doc_type = 'code/source' LIMIT 1;"
            ).fetchone()
            needs_ast_constants_backfill = has_code_c is not None

    current_cfg_sha = _compute_repo_config_sha256(index.eidos_dir, index.root)
    cfg_meta_row = cursor.execute("SELECT value FROM metadata WHERE key = 'repo_config_sha256';").fetchone()
    stored_cfg_sha = str(cfg_meta_row[0]) if cfg_meta_row is not None else None
    config_changed = (stored_cfg_sha is None and current_cfg_sha != "") or (
        stored_cfg_sha is not None and stored_cfg_sha != current_cfg_sha
    )
    composer_changed, _ = _check_php_composer_dirty(
        conn,
        index.root,
        ws_exclude,
        php_rel_paths=(p for p in disk_files if p.lower().endswith(".php")),
        nested_dir_strs=nested_dir_strs,
    )
    cc_cfg = cfg.context.cochange
    cochange_dirty = is_cochange_dirty(
        conn,
        index.root,
        enabled=cc_cfg.enabled,
        window_commits=cc_cfg.window_commits,
        max_files_per_commit=cc_cfg.max_files_per_commit,
        half_life_days=cc_cfg.half_life_days,
    )
    is_dirty = (
        len(to_update) > 0
        or len(deleted) > 0
        or needs_test_imports
        or needs_ast_fts_enrichment
        or needs_ast_constants_backfill
        or config_changed
        or composer_changed
        or cochange_dirty
    )
    return is_dirty, to_update, deleted
