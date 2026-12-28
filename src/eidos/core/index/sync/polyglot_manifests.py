"""Polyglot manifest discovery (Go, Rust, PHP Composer, TypeScript/JavaScript) and manifest dirty checks (CMP-INCREMENTAL-SYNC-ENGINE)."""

from __future__ import annotations

import contextlib
import hashlib
import os
import posixpath
import re
import sqlite3
import tomllib
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import orjson

from eidos.core.index.graph.storage import _resolve_conn_db_path
from eidos.core.index.sync.ts_config import (
    _JS_TS_SOURCE_EXTS as _JS_TS_SOURCE_EXTS,
)
from eidos.core.index.sync.ts_config import (
    _MANIFEST_TRACKED_EXTS as _MANIFEST_TRACKED_EXTS,
)
from eidos.core.index.sync.ts_config import (
    _TS_CONFIG_FILENAMES as _TS_CONFIG_FILENAMES,
)
from eidos.core.index.sync.ts_config import (
    TsConfig as TsConfig,
)
from eidos.core.index.sync.ts_config import (
    TsConfigContext as TsConfigContext,
)
from eidos.core.index.sync.ts_config import (
    TsPathRule as TsPathRule,
)
from eidos.core.index.sync.ts_config import (
    _collect_ts_extends_paths as _collect_ts_extends_paths,
)
from eidos.core.index.sync.ts_config import (
    _resolve_nearest_ts_config_lazy as _resolve_nearest_ts_config_lazy,
)
from eidos.core.index.sync.ts_config import (
    discover_package_json_dependencies as discover_package_json_dependencies,
)
from eidos.core.index.sync.ts_config import (
    discover_ts_config_context as discover_ts_config_context,
)
from eidos.core.index.sync.ts_config import (
    parse_jsonc as parse_jsonc,
)
from eidos.core.workspace.config import load_repo_config_with_errors
from eidos.core.workspace.project import (
    STANDARD_EXCLUDED_DIRS,
    discover_nested_subproject_roots,
    is_excluded_by_config,
    normalize_rel_path,
)

_GO_MOD_MODULE_RE = re.compile(r'^\s*module\s+["`]?([^\s"`]+)["`]?')
_RUST_STDLIB_CRATES = frozenset({"std", "core", "alloc", "proc_macro", "test"})


def _normalize_rel_path(path: str) -> str:
    return normalize_rel_path(path, strip_leading_slash=False, strip_trailing_slash=True)


def _resolve_local_php_rel(
    raw_val: str,
    base_dir: Path | None,
    eff_root: Path | None,
    allowed: set[str],
    nested_roots: set[Path],
) -> str | None:
    """Resolve ``raw_val`` strictly within ``eff_root`` and ``allowed`` local `.php` files, rejecting escapes and nested subprojects."""
    if eff_root is None:
        joined = posixpath.join(base_dir.as_posix(), raw_val) if base_dir is not None else raw_val
        norm = _normalize_rel_path(posixpath.normpath(joined))
        return norm if norm in allowed else None
    try:
        cand = Path(raw_val)
        resolved = cand.resolve() if cand.is_absolute() else ((base_dir or eff_root) / cand).resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    if not resolved.is_relative_to(eff_root) or any(
        resolved == nr or resolved.is_relative_to(nr) for nr in nested_roots
    ):
        return None
    rel = _normalize_rel_path(resolved.relative_to(eff_root).as_posix())
    return rel if rel in allowed else None


def discover_go_module_roots(
    repo_root: Path | None,
    known_files: Iterable[str],
) -> list[tuple[str, str]]:
    """Discover ``(rel_dir, module_path)`` pairs from ``go.mod`` files covering ``known_files``, longest module first."""
    if repo_root is None:
        return []
    eff_root = repo_root.resolve()
    candidate_dirs: set[str] = {""}
    for kf in known_files:
        norm = _normalize_rel_path(kf)
        if not norm.endswith(".go"):
            continue
        cur = posixpath.dirname(norm)
        while cur:
            candidate_dirs.add(cur)
            parent = posixpath.dirname(cur)
            if parent == cur:
                break
            cur = parent

    modules: list[tuple[str, str]] = []
    for rel_dir in sorted(candidate_dirs):
        go_mod = (eff_root / rel_dir / "go.mod") if rel_dir else (eff_root / "go.mod")
        if not go_mod.is_file():
            continue
        with contextlib.suppress(OSError):
            for raw_line in go_mod.read_text(encoding="utf-8", errors="replace").splitlines():
                stripped = raw_line.split("//", 1)[0].strip()
                if not stripped:
                    continue
                m = _GO_MOD_MODULE_RE.match(stripped)
                if m:
                    mod_path = m.group(1).strip().rstrip("/")
                    if mod_path:
                        modules.append((rel_dir, mod_path))
                    break
    modules.sort(key=lambda item: (-len(item[1]), -len(item[0]), item[0]))
    return modules


def discover_rust_crate_map(
    repo_root: Path | None,
    known_files: Iterable[str],
) -> dict[str, str]:
    """Map normalized Rust workspace library crate names (``-`` -> ``_``) to their repo-relative source root directory."""
    norm_known = {_normalize_rel_path(kf) for kf in known_files if kf}
    eff_root = repo_root.resolve() if repo_root is not None else None
    crate_map: dict[str, str] = {}

    # 1. Discover Cargo.toml manifests along ancestor directories of .rs files (handles unindexed lib.rs & custom [lib].path).
    if eff_root is not None:
        pkg_dirs: set[str] = {""}
        for kf in norm_known:
            if not kf.endswith(".rs"):
                continue
            cur = posixpath.dirname(kf)
            while cur:
                pkg_dirs.add(cur)
                parent = posixpath.dirname(cur)
                if parent == cur:
                    break
                cur = parent
        for pkg_dir in sorted(pkg_dirs):
            cargo_toml = (eff_root / pkg_dir / "Cargo.toml") if pkg_dir else (eff_root / "Cargo.toml")
            if not cargo_toml.is_file():
                continue
            with contextlib.suppress(OSError, tomllib.TOMLDecodeError):
                parsed = tomllib.loads(cargo_toml.read_text(encoding="utf-8", errors="replace"))
                pkg_tbl = parsed.get("package") if isinstance(parsed, dict) else None
                lib_tbl = parsed.get("lib") if isinstance(parsed, dict) else None
                if not isinstance(pkg_tbl, dict):
                    continue
                lib_path_rel = str(lib_tbl.get("path", "")).strip() if isinstance(lib_tbl, dict) else ""
                default_lib = f"{pkg_dir}/src/lib.rs" if pkg_dir else "src/lib.rs"
                explicit_lib = (
                    _normalize_rel_path(posixpath.normpath(posixpath.join(pkg_dir, lib_path_rel)))
                    if lib_path_rel
                    else ""
                )
                has_lib = bool(
                    isinstance(lib_tbl, dict)
                    or default_lib in norm_known
                    or (eff_root / default_lib).is_file()
                    or (explicit_lib and (explicit_lib in norm_known or (eff_root / explicit_lib).is_file()))
                )
                if not has_lib:
                    continue
                raw_name = ""
                if isinstance(lib_tbl, dict) and isinstance(lib_tbl.get("name"), str) and lib_tbl["name"].strip():
                    raw_name = lib_tbl["name"].strip()
                elif isinstance(pkg_tbl.get("name"), str) and pkg_tbl["name"].strip():
                    raw_name = pkg_tbl["name"].strip()
                if not raw_name:
                    continue
                crate_slug = raw_name.replace("-", "_")
                src_dir = posixpath.dirname(explicit_lib) if explicit_lib else (f"{pkg_dir}/src" if pkg_dir else "src")
                crate_map.setdefault(crate_slug, src_dir)

    # 2. Fallback for library crates present in known_files without Cargo.toml on disk (never shadow Rust stdlib names).
    known_src_dirs = set(crate_map.values())
    for kf in sorted(norm_known):
        if not (kf.endswith("/lib.rs") or kf == "lib.rs"):
            continue
        src_dir = posixpath.dirname(kf)
        if src_dir in known_src_dirs:
            continue
        pkg_dir = posixpath.dirname(src_dir) if posixpath.basename(src_dir) == "src" else src_dir
        dir_slug = posixpath.basename(pkg_dir).replace("-", "_") if pkg_dir else ""
        if dir_slug and dir_slug not in _RUST_STDLIB_CRATES:
            crate_map.setdefault(dir_slug, src_dir)

    return crate_map


def discover_php_composer_context(
    repo_root: Path | None,
    known_files: Iterable[str],
    *,
    declarations: dict[str, set[str]] | None = None,
    nested_roots: set[Path] | None = None,
    ws_exclude: tuple[str, ...] = (),
    include_dev_eager: bool = False,
) -> dict[str, Any]:
    """Discover repository-contained local PHP files and declarative Composer autoload metadata without executing PHP/Composer."""
    eff_root = repo_root.resolve() if repo_root is not None else None
    eff_nested = nested_roots or set()
    allowed: set[str] = set()
    for kf in known_files:
        norm = _normalize_rel_path(kf)
        if not norm.endswith(".php") or any(part in STANDARD_EXCLUDED_DIRS for part in Path(norm).parts):
            continue
        if ws_exclude and is_excluded_by_config(norm, ws_exclude):
            continue
        if eff_root is not None:
            try:
                resolved = (eff_root / norm).resolve()
            except (OSError, RuntimeError, ValueError):
                continue
            if not resolved.is_relative_to(eff_root) or any(
                resolved == nr or resolved.is_relative_to(nr) for nr in eff_nested
            ):
                continue
        allowed.add(norm)

    filtered_decls: dict[str, set[str]] | None = None
    if declarations is not None:
        filtered_decls = {sym_key: kept for sym_key, files in declarations.items() if (kept := files & allowed)}

    mappings: list[tuple[str, str, str, Path]] = []
    eager_files_by_manifest: dict[Path, set[str]] = {}
    classmap_files: set[str] = set()

    if eff_root is not None:
        manifest_dirs: set[Path] = {eff_root}
        for rel_php in allowed:
            cur = (eff_root / rel_php).parent
            while cur != eff_root and cur.is_relative_to(eff_root) and cur not in eff_nested:
                manifest_dirs.add(cur)
                cur = cur.parent

        for mdir in sorted(manifest_dirs):
            comp_file = mdir / "composer.json"
            if not comp_file.is_file() or any(mdir == nr or mdir.is_relative_to(nr) for nr in eff_nested):
                continue
            try:
                resolved_comp = comp_file.resolve()
                if not resolved_comp.is_relative_to(eff_root):
                    continue
                rel_comp = _normalize_rel_path(resolved_comp.relative_to(eff_root).as_posix())
                if ws_exclude and is_excluded_by_config(rel_comp, ws_exclude):
                    continue
                metadata = orjson.loads(resolved_comp.read_bytes())
            except (OSError, ValueError, RuntimeError):
                continue
            if not isinstance(metadata, dict):
                continue
            for section in ("autoload", "autoload-dev"):
                config = metadata.get(section)
                if not isinstance(config, dict):
                    continue
                for standard in ("psr-4", "psr-0"):
                    prefixes = config.get(standard)
                    if not isinstance(prefixes, dict):
                        continue
                    for prefix, raw_paths in prefixes.items():
                        path_items = raw_paths if isinstance(raw_paths, list) else [raw_paths]
                        for raw_p in path_items:
                            if isinstance(prefix, str) and isinstance(raw_p, str):
                                mappings.append((prefix, raw_p, standard, mdir))
                if section == "autoload" or include_dev_eager:
                    files_cfg = config.get("files")
                    if isinstance(files_cfg, list):
                        for raw_f in files_cfg:
                            if isinstance(raw_f, str) and (
                                rel_f := _resolve_local_php_rel(raw_f, mdir, eff_root, allowed, eff_nested)
                            ):
                                eager_files_by_manifest.setdefault(mdir, set()).add(rel_f)
                cm_cfg = config.get("classmap")
                if isinstance(cm_cfg, list):
                    for raw_cm in cm_cfg:
                        if not isinstance(raw_cm, str):
                            continue
                        with contextlib.suppress(OSError, RuntimeError, ValueError):
                            cm_resolved = (mdir / raw_cm).resolve()
                            if cm_resolved.is_relative_to(eff_root):
                                for rel_f in allowed:
                                    f_resolved = (eff_root / rel_f).resolve()
                                    if f_resolved == cm_resolved or f_resolved.is_relative_to(cm_resolved):
                                        classmap_files.add(rel_f)

    mappings.sort(key=lambda m: (-len(m[0]), m[0], m[1], str(m[3])))
    return {
        "root": eff_root,
        "allowed": allowed,
        "declarations": filtered_decls,
        "mappings": mappings,
        "eager_files_by_manifest": eager_files_by_manifest,
        "classmap_files": classmap_files,
        "nested_roots": eff_nested,
    }


def build_php_composer_context_from_db(
    conn: sqlite3.Connection,
    repo_root: Path | None,
    known_files: Iterable[str],
    *,
    repo_config: Any = None,
) -> dict[str, Any] | None:
    """Build a shared Composer + local-declaration PHP context from SQLite, honoring monorepo & exclude config."""
    norm_known = [_normalize_rel_path(kf) for kf in known_files if kf]
    if not any(kf.endswith(".php") for kf in norm_known):
        return None
    eff_root = Path(repo_root).resolve() if repo_root is not None else None
    if repo_config is None and eff_root is not None:
        db_file = _resolve_conn_db_path(conn)
        cand_eidos = (
            db_file.parent.parent
            if (db_file is not None and db_file.name == "index.db" and db_file.parent.name == ".cache")
            else None
        )
        if cand_eidos is not None and (cand_eidos.is_relative_to(eff_root) or (cand_eidos / "eidos.yaml").is_file()):
            eff_eidos = cand_eidos
        else:
            eff_eidos = eff_root / "eidos"
        repo_config = load_repo_config_with_errors(eidos_dir=eff_eidos, repo_root=eff_root)[0]
    ws_exclude = repo_config.workspace.exclude if repo_config is not None else ()
    nested_roots = (
        set(discover_nested_subproject_roots(eff_root, repo_config=repo_config)) if eff_root is not None else set()
    )
    php_declarations: dict[str, set[str]] = {}
    for decl_sym, decl_fp in conn.execute(
        """
        SELECT symbol, file_path FROM code_symbols
        WHERE file_path LIKE '%.php'
          AND parent_symbol = ''
          AND kind NOT IN ('import', 'namespace', 'http_endpoint', 'http_request')
          AND is_test = 0;
        """
    ).fetchall():
        if decl_sym and decl_fp:
            php_declarations.setdefault(str(decl_sym).lower(), set()).add(_normalize_rel_path(str(decl_fp)))
    return discover_php_composer_context(
        eff_root,
        norm_known,
        declarations=php_declarations,
        nested_roots=nested_roots,
        ws_exclude=ws_exclude,
    )


def _check_polyglot_manifests_dirty(
    conn: sqlite3.Connection,
    root_res: Path,
    ws_exclude: tuple[str, ...],
    *,
    source_rel_paths: Iterable[str] | None = None,
    nested_dir_strs: set[str] | None = None,
    repo_config: Any = None,
) -> tuple[bool, str]:
    """Compute a combined SHA-256 digest over ``go.mod``, ``Cargo.toml``, ``.*proj``, and ``tsconfig.json``/``jsconfig.json`` (+ ``extends``) manifests."""
    eff_root = root_res.resolve()
    root_str = str(root_res)
    root_pref = root_str if root_str.endswith(("/", "\\")) else root_str + os.sep
    root_pref_cmp = os.path.normcase(root_pref)
    eff_nested = (
        nested_dir_strs
        if nested_dir_strs is not None
        else {os.path.normpath(str(p)) for p in discover_nested_subproject_roots(root_res, repo_config=repo_config)}
    )
    rel_sources = (
        list(source_rel_paths)
        if source_rel_paths is not None
        else [
            str(r[0])
            for r in conn.execute(
                "SELECT rel_path FROM indexed_files WHERE doc_type IN ('code/source', 'code/test');"
            ).fetchall()
            if r[0]
        ]
    )
    cand_paths: set[str] = set()
    ts_config_cands: set[str] = set()
    visited_dirs: set[Path] = set()
    visited_dotnet_dirs: set[Path] = set()
    for rel_f in rel_sources:
        low = str(rel_f).lower()
        if not low.endswith(_MANIFEST_TRACKED_EXTS):
            continue
        is_dotnet = low.endswith((".cs", ".fs", ".vb"))
        cur = (root_res / str(rel_f)).parent
        while os.path.normcase(str(cur)).startswith(root_pref_cmp) or cur == root_res:
            cur_s = os.path.normpath(str(cur))
            if cur_s in eff_nested:
                break
            if cur not in visited_dirs:
                visited_dirs.add(cur)
                for m_name in ("go.mod", "Cargo.toml"):
                    mp = cur / m_name
                    if mp.is_file() and not mp.is_symlink():
                        cand_paths.add(str(mp))
                for ts_name in _TS_CONFIG_FILENAMES:
                    mp = cur / ts_name
                    if mp.is_file() and not mp.is_symlink():
                        ts_config_cands.add(str(mp))
            if is_dotnet and cur not in visited_dotnet_dirs:
                visited_dotnet_dirs.add(cur)
                with contextlib.suppress(OSError), os.scandir(cur) as it:
                    for entry in it:
                        if entry.name.lower().endswith((".csproj", ".fsproj", ".vbproj")) and entry.is_file(
                            follow_symlinks=False
                        ):
                            cand_paths.add(entry.path)
            if cur == root_res or cur.parent == cur:
                break
            cur = cur.parent

    # Always inspect repo root (and immediate non-excluded subdirs) for root go.mod / Cargo.toml / .*proj / tsconfig / jsconfig
    with contextlib.suppress(OSError), os.scandir(root_res) as it:
        for entry in it:
            low = entry.name.lower()
            with contextlib.suppress(OSError):
                if (
                    low in ("go.mod", "cargo.toml") or low.endswith((".csproj", ".fsproj", ".vbproj"))
                ) and entry.is_file(follow_symlinks=False):
                    cand_paths.add(entry.path)
                elif low in _TS_CONFIG_FILENAMES and entry.is_file(follow_symlinks=False):
                    ts_config_cands.add(entry.path)
                elif (
                    entry.is_dir(follow_symlinks=False)
                    and not entry.name.startswith(".")
                    and entry.name not in STANDARD_EXCLUDED_DIRS
                    and os.path.normpath(entry.path) not in eff_nested
                ):
                    with contextlib.suppress(OSError), os.scandir(entry.path) as sub_it:
                        for sub in sub_it:
                            sub_low = sub.name.lower()
                            if (
                                sub_low in ("go.mod", "cargo.toml")
                                or sub_low.endswith((".csproj", ".fsproj", ".vbproj"))
                            ) and sub.is_file(follow_symlinks=False):
                                cand_paths.add(sub.path)
                            elif sub_low in _TS_CONFIG_FILENAMES and sub.is_file(follow_symlinks=False):
                                ts_config_cands.add(sub.path)

    # Expand non-excluded tsconfig.json / jsconfig.json manifests with their repo-local extends targets.
    if ts_config_cands:
        raw_ts_cache: dict[Path, dict[str, Any] | None] = {}
        for ts_full in sorted(ts_config_cands):
            norm_ts = os.path.normpath(ts_full)
            if not os.path.normcase(norm_ts).startswith(root_pref_cmp):
                continue
            rel_ts = norm_ts[len(root_pref) :].replace("\\", "/")
            if ws_exclude and is_excluded_by_config(rel_ts, ws_exclude):
                continue
            cand_paths.add(norm_ts)
            for ext_res in _collect_ts_extends_paths(Path(norm_ts), eff_root, raw_cache=raw_ts_cache):
                with contextlib.suppress(ValueError):
                    rel_ext = ext_res.relative_to(eff_root).as_posix()
                    cand_paths.add(str(root_res / rel_ext))

    digest_items: list[tuple[str, str]] = []
    for full_p in sorted(cand_paths):
        norm_p = os.path.normpath(full_p)
        if not os.path.normcase(norm_p).startswith(root_pref_cmp):
            continue
        rel_m = norm_p[len(root_pref) :].replace("\\", "/")
        if ws_exclude and is_excluded_by_config(rel_m, ws_exclude):
            continue
        try:
            raw = Path(norm_p).read_bytes()
        except OSError:
            continue
        digest_items.append((rel_m, hashlib.sha256(raw).hexdigest()))

    if not digest_items:
        current_sha = ""
    else:
        h = hashlib.sha256()
        for rel_m, f_sha in digest_items:
            h.update(f"{rel_m}:{f_sha}\n".encode())
        current_sha = h.hexdigest()

    meta_row = conn.execute("SELECT value FROM metadata WHERE key = 'polyglot_manifests_sha256';").fetchone()
    stored_sha = str(meta_row[0]) if meta_row is not None else None
    is_dirty = (stored_sha is None and current_sha != "") or (stored_sha is not None and stored_sha != current_sha)
    return is_dirty, current_sha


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
    root_str = str(root_res)
    root_prefix_cmp = os.path.normcase(root_str if root_str.endswith(("/", "\\")) else root_str + os.sep)
    nested_prefixes = tuple(
        os.path.relpath(nd, root_str).replace("\\", "/").rstrip("/") + "/"
        for nd in nested_dir_strs
        if os.path.normcase(os.path.normpath(nd)).startswith(root_prefix_cmp)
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
    repo_config: Any = None,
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


def _refresh_test_manifest_digests(
    conn: sqlite3.Connection,
    repo_root: Path,
    root_res: Path,
    ws_exclude: tuple[str, ...],
    candidate_test_files: Iterable[str],
    *,
    current_composer_sha: str,
    current_manifests_sha: str,
    nested_dir_strs: set[str],
    repo_config: Any = None,
) -> tuple[str, str, bool]:
    """Refresh PHP Composer and Go/Rust/.NET/TS/JS manifest digests after Phase 6 test indexing."""
    test_rels = [rel_t.lower() for rel_t in candidate_test_files]
    new_composer = current_composer_sha
    composer_updated = False
    if any(rel_t.endswith(".php") for rel_t in test_rels):
        _, refreshed_composer = _check_php_composer_dirty(
            conn,
            repo_root,
            ws_exclude,
            nested_dir_strs=nested_dir_strs,
        )
        if refreshed_composer != current_composer_sha:
            new_composer = refreshed_composer
            composer_updated = True
    new_manifests = current_manifests_sha
    if any(rel_t.endswith(_MANIFEST_TRACKED_EXTS) for rel_t in test_rels):
        _, refreshed_manifests = _check_polyglot_manifests_dirty(
            conn,
            root_res,
            ws_exclude,
            nested_dir_strs=nested_dir_strs,
            repo_config=repo_config,
        )
        if refreshed_manifests != current_manifests_sha:
            new_manifests = refreshed_manifests
    return new_composer, new_manifests, composer_updated
