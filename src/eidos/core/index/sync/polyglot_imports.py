"""Polyglot import target resolution and PolyglotImportContext construction (CMP-INCREMENTAL-SYNC-ENGINE)."""

from __future__ import annotations

import contextlib
import posixpath
import sqlite3
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eidos.core.index.ast.indexer import AstGrepIndexer
from eidos.core.index.graph.storage import (
    build_spec_path_resolver,
    is_active_entity_status,
    iter_sqlite_chunks,
    parse_json_dict,
    resolve_repo_root_from_conn,
)
from eidos.core.index.languages.base import ImportKind
from eidos.core.index.languages.js_ts import classify_js_ts_import_specifier
from eidos.core.index.sync.polyglot_manifests import (
    _discover_package_json_imports,
    _is_external_pkg_import_for_file,
    _lookup_pkg_imports_for_file,
    _match_pkg_imports_entry,
    _normalize_rel_path,
    _resolve_nearest_pkg_imports_lazy,
    _resolves_pkg_import_on_disk,
    build_php_composer_context_from_db,
    discover_go_module_roots,
    discover_php_composer_context,
    discover_rust_crate_map,
)
from eidos.core.index.sync.polyglot_manifests import (
    _resolve_local_php_rel as _resolve_local_php_rel,
)
from eidos.core.index.sync.ts_config import (
    TsConfig,
    TsConfigContext,
    _is_abs_or_drive_path,
    _is_dir_only_js_ts_spec,
    _is_framework_virtual_relative_import,
    _is_js_ts_file,
    _iter_ts_root_dirs_candidates,
    _match_ts_paths_rule,
    _probe_js_ts_target,
    _resolve_nearest_ts_config_lazy,
    _resolves_js_ts_import_on_disk,
    _strip_js_ts_spec_query_hash,
    discover_package_json_dependencies,
    discover_ts_config_context,
)
from eidos.core.index.sync.ts_config import (
    UnresolvedJsTsImportsSummary as UnresolvedJsTsImportsSummary,
)
from eidos.core.workspace.project import (
    STANDARD_EXCLUDED_DIRS,
    discover_nested_subproject_roots,
    expand_brace_globs,
    extract_entity_paths,
    matches_owned_paths,
)

_CODE_EXTS = frozenset(AstGrepIndexer.LANGUAGE_MAP.keys())
_GOVERNED_NON_CODE_EXTS = frozenset(
    {
        ".json",
        ".md",
        ".yaml",
        ".yml",
        ".toml",
        ".txt",
        ".xml",
        ".ini",
        ".cfg",
        ".conf",
        ".adoc",
        ".html",
        ".css",
        ".scss",
        ".sql",
        ".proto",
        ".graphql",
        ".gql",
        ".sh",
        ".ps1",
        ".bat",
        ".tf",
        ".tofu",
        ".hcl",
    }
)
_KNOWN_FILE_EXTS = _CODE_EXTS | _GOVERNED_NON_CODE_EXTS
_NAMESPACE_EXTS: tuple[str, ...] = (".cs", ".java", ".kt", ".kts")


def build_module_to_file_map(known_files: Iterable[str]) -> dict[str, str]:
    """Map polyglot import module names and stem paths to repo-relative source file paths."""
    module_to_file: dict[str, str] = {}
    ordered_files = sorted(
        known_files,
        key=lambda kf: (1 if posixpath.splitext(kf)[1].lower() in _GOVERNED_NON_CODE_EXTS else 0, kf),
    )
    for kf in ordered_files:
        if kf.endswith(".py"):
            no_ext = kf[:-3]
            if no_ext.endswith("/__init__"):
                pkg_dotted = no_ext[:-9].replace("/", ".")
                module_to_file.setdefault(pkg_dotted, kf)
                if pkg_dotted.startswith("src."):
                    module_to_file.setdefault(pkg_dotted[4:], kf)
            mod_dotted = no_ext.replace("/", ".")
            module_to_file.setdefault(mod_dotted, kf)
            if mod_dotted.startswith("src."):
                module_to_file.setdefault(mod_dotted[4:], kf)
        else:
            stem_path, _ = posixpath.splitext(kf)
            module_to_file.setdefault(stem_path, kf)
            if stem_path.endswith("/index"):
                module_to_file.setdefault(stem_path[:-6], kf)
    return module_to_file


_discover_rust_crate_map = discover_rust_crate_map


def _rust_crate_root_for(src_file: str, known_files: set[str]) -> str:
    """Find nearest enclosing Rust crate source root directory for ``src_file``."""
    cur = posixpath.dirname(src_file)
    src_fallback: str | None = None
    while True:
        lib_cand = f"{cur}/lib.rs" if cur else "lib.rs"
        main_cand = f"{cur}/main.rs" if cur else "main.rs"
        if lib_cand in known_files or main_cand in known_files:
            return cur
        if src_fallback is None and posixpath.basename(cur) == "src":
            src_fallback = cur
        if not cur:
            break
        parent = posixpath.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return src_fallback if src_fallback is not None else ""


def _resolve_rust_module_in_dir(
    base_dir: str,
    rel_segs: list[str],
    known_files: set[str],
    *,
    src_file: str,
    allow_lib: bool = True,
    allow_main: bool = True,
    allow_root_fallback: bool = True,
) -> str | None:
    """Resolve Rust module segments under ``base_dir`` checking ``<path>.rs`` and ``<path>/mod.rs`` longest-first."""
    for k in range(len(rel_segs), 0, -1):
        prefix = "/".join(rel_segs[:k])
        cand_base = f"{base_dir}/{prefix}".strip("/") if base_dir else prefix
        for cand in (f"{cand_base}.rs", f"{cand_base}/mod.rs"):
            if cand in known_files and cand != src_file:
                return cand
    if not allow_root_fallback:
        return None
    fallbacks: list[str] = [
        f"{base_dir}/mod.rs" if base_dir else "mod.rs",
        f"{base_dir}.rs" if base_dir else "",
    ]
    if allow_lib:
        fallbacks.append(f"{base_dir}/lib.rs" if base_dir else "lib.rs")
    if allow_main:
        fallbacks.append(f"{base_dir}/main.rs" if base_dir else "main.rs")
    for fallback in fallbacks:
        if fallback and fallback in known_files and fallback != src_file:
            return fallback
    return None


def _resolve_rust_import_file(
    src_file: str,
    imp: str,
    known_files: set[str],
    rust_crates: dict[str, str] | None = None,
) -> str | None:
    """Resolve a Rust ``use`` or ``mod`` import specifier to a repo-relative ``.rs`` file."""
    norm_src = _normalize_rel_path(src_file)
    clean = imp.lstrip(":").strip()
    segs = [s for s in clean.split("::") if s and s != "*"]
    if not segs:
        return None
    base_name = posixpath.basename(norm_src)
    src_dir = posixpath.dirname(norm_src)
    is_mod_root = base_name in ("lib.rs", "main.rs", "mod.rs")

    if segs[0] == "crate":
        crate_root = _rust_crate_root_for(norm_src, known_files)
        return _resolve_rust_module_in_dir(
            crate_root,
            segs[1:],
            known_files,
            src_file=norm_src,
            allow_lib=(base_name != "main.rs"),
            allow_main=(base_name != "lib.rs"),
        )

    if segs[0] == "self":
        sub_dir = src_dir if is_mod_root else posixpath.splitext(norm_src)[0]
        return _resolve_rust_module_in_dir(
            sub_dir,
            segs[1:],
            known_files,
            src_file=norm_src,
            allow_root_fallback=False,
        )

    if segs[0] == "super":
        n_super = 0
        while n_super < len(segs) and segs[n_super] == "super":
            n_super += 1
        ups = n_super if is_mod_root else (n_super - 1)
        parts = [p for p in src_dir.split("/") if p]
        crate_root = _rust_crate_root_for(norm_src, known_files)
        crate_depth = len([p for p in crate_root.split("/") if p])
        if len(parts) - ups < crate_depth:
            return None
        target_dir = "/".join(parts[: len(parts) - ups])
        return _resolve_rust_module_in_dir(
            target_dir,
            segs[n_super:],
            known_files,
            src_file=norm_src,
            allow_lib=(base_name != "main.rs"),
            allow_main=(base_name != "lib.rs"),
        )

    if rust_crates and segs[0] in rust_crates:
        return _resolve_rust_module_in_dir(
            rust_crates[segs[0]],
            segs[1:],
            known_files,
            src_file=norm_src,
            allow_lib=True,
            allow_main=False,
        )

    return None


def _resolve_go_import_files(
    src_file: str,
    imp: str,
    known_files: set[str],
    go_modules: list[tuple[str, str]],
    go_files_by_dir: dict[str, list[str]] | None = None,
) -> list[str]:
    """Resolve a Go package import path to all non-test ``.go`` files in the target intra-repo package directory."""
    if not imp:
        return []
    norm_src = _normalize_rel_path(src_file)
    if go_files_by_dir is None:
        go_files_by_dir = {}
        for kf in sorted(known_files):
            norm_kf = _normalize_rel_path(kf)
            if norm_kf.endswith(".go") and not norm_kf.endswith("_test.go"):
                go_files_by_dir.setdefault(posixpath.dirname(norm_kf), []).append(norm_kf)

    clean_imp = imp.strip().rstrip("/")
    if go_modules:
        for mod_dir, mod_path in go_modules:
            if clean_imp == mod_path or clean_imp.startswith(f"{mod_path}/"):
                sub = clean_imp[len(mod_path) :].lstrip("/")
                target_dir = f"{mod_dir}/{sub}".strip("/") if mod_dir else sub
                return [f for f in go_files_by_dir.get(target_dir, ()) if f != norm_src]
        return []

    return [f for f in go_files_by_dir.get(clean_imp, ()) if f != norm_src]


def _resolve_php_import_files(
    src_file: str,
    imp: str,
    php_context: dict[str, Any],
) -> list[str]:
    """Resolve one PHP namespace import, class reference, or literal include path to local indexed `.php` files."""
    if not imp:
        return []
    norm_src = _normalize_rel_path(src_file)
    eff_root: Path | None = php_context.get("root")
    allowed: set[str] = php_context.get("allowed", set())
    declarations: dict[str, set[str]] | None = php_context.get("declarations")
    mappings: list[tuple[str, str, str, Path]] = php_context.get("mappings", [])
    classmap_files: set[str] = php_context.get("classmap_files", set())
    nested_roots: set[Path] = php_context.get("nested_roots", set())

    targets: set[str] = set()
    reference = imp.strip()

    # 1. File include/require path (relative, repo-contained absolute, or __DIR__/__FILE__-evaluated local path)
    if "/" in reference or reference.lower().endswith(".php"):
        ref_slash = reference.replace("\\", "/")
        src_base = (eff_root / Path(norm_src).parent) if eff_root is not None else Path(posixpath.dirname(norm_src))
        rel_hit = _resolve_local_php_rel(ref_slash, src_base, eff_root, allowed, nested_roots)
        if (
            rel_hit is None
            and not _is_abs_or_drive_path(ref_slash)
            and not ref_slash.startswith(("./", "../"))
            and ref_slash not in (".", "..")
        ):
            root_base = eff_root if eff_root is not None else Path("")
            rel_hit = _resolve_local_php_rel(ref_slash, root_base, eff_root, allowed, nested_roots)
        if rel_hit and rel_hit != norm_src:
            targets.add(rel_hit)
        return sorted(targets)

    clean_ref = reference.lstrip("\\")
    candidates = declarations.get(clean_ref.lower(), set()) if declarations is not None else set()

    # 2. Composer classmap (unambiguous local declaration)
    if declarations is not None and classmap_files:
        mapped = candidates & classmap_files
        if len(mapped) == 1:
            targets.update(mapped)

    # 3. Composer PSR-4 / PSR-0 deterministic longest-prefix resolution (with fallback to shorter prefixes)
    matched = [m for m in mappings if clean_ref.startswith(m[0])]
    if matched:
        psr_targets: set[str] = set()
        active_len = len(matched[0][0])
        for prefix, base_path, standard, mdir in matched:
            if len(prefix) != active_len:
                if psr_targets:
                    break
                active_len = len(prefix)
            tail = clean_ref[len(prefix) :] if standard == "psr-4" else clean_ref
            if not tail:
                continue
            if standard == "psr-0":
                ns_part, sep, cls_part = tail.rpartition("\\")
                rel_php = (
                    f"{ns_part.replace(chr(92), '/')}/{cls_part.replace('_', '/')}.php"
                    if sep
                    else f"{cls_part.replace('_', '/')}.php"
                )
            else:
                rel_php = f"{tail.replace(chr(92), '/')}.php"
            cand_rel = _resolve_local_php_rel(
                posixpath.join(base_path, rel_php) if base_path else rel_php,
                mdir,
                eff_root,
                allowed,
                nested_roots,
            )
            if cand_rel and (declarations is None or not candidates or cand_rel in candidates):
                psr_targets.add(cand_rel)
        targets.update(psr_targets)

    # 4. Fallback: unambiguous local indexed declaration when no Composer mapping resolved it
    if not targets and declarations is not None and len(candidates) == 1:
        targets.update(candidates)

    targets.discard(norm_src)
    return sorted(targets)


def _resolve_js_ts_import_file(
    norm_src: str,
    imp: str,
    norm_known: set[str],
    module_to_file: dict[str, str],
    *,
    fallback_parent: bool = False,
    repo_root: Path | None = None,
    ts_context: TsConfigContext | None = None,
) -> str | None:
    """Resolve one JS/TS/SFC import specifier using relative paths, package.json ``imports``, tsconfig ``paths``/``baseUrl``, and ESM remapping."""
    spec = _strip_js_ts_spec_query_hash(imp)
    if not spec:
        return None
    dir_only = _is_dir_only_js_ts_spec(spec)

    # 1. Relative imports (./..., ../..., ., ..)
    if spec in (".", "..") or spec.startswith(("./", "../")):
        joined = posixpath.normpath(posixpath.join(posixpath.dirname(norm_src), spec))
        if joined != ".." and not joined.startswith("../"):
            cand = "" if joined == "." else _normalize_rel_path(joined)
            hit = _probe_js_ts_target(cand, norm_known, dir_only=dir_only)
            if hit is not None:
                return hit
            if cand and not dir_only:
                base_imp = cand[:-3] if cand.endswith(".js") else (cand[:-4] if cand.endswith(".jsx") else cand)
                if (mod_hit := module_to_file.get(base_imp)) is not None:
                    return mod_hit
        ts_cfg = (
            ts_context.for_file(norm_src)
            if ts_context is not None
            else _resolve_nearest_ts_config_lazy(repo_root, norm_src)
        )
        for root_cand in _iter_ts_root_dirs_candidates(norm_src, spec, ts_cfg):
            if (root_hit := _probe_js_ts_target(root_cand, norm_known, dir_only=dir_only)) is not None:
                return root_hit
        return None

    # 2. Node.js package.json "imports" subpath mappings (#...)
    if spec.startswith("#"):
        eff_pkg_root = (
            repo_root if repo_root is not None else (ts_context.repo_root if ts_context is not None else None)
        )
        pkg_entries = (
            _lookup_pkg_imports_for_file(ts_context.package_imports_by_dir, norm_src)
            if (ts_context is not None and ts_context.package_imports_by_dir is not None)
            else _resolve_nearest_pkg_imports_lazy(eff_pkg_root, norm_src)
        )
        for pkg_entry in pkg_entries:
            matched_pkg = _match_pkg_imports_entry(pkg_entry, spec)
            if matched_pkg is None:
                continue
            pkg_targets, pkg_wildcard = matched_pkg
            for target_tpl in pkg_targets:
                raw_cand = target_tpl.replace("*", pkg_wildcard, 1) if "*" in target_tpl else target_tpl
                hit = _probe_js_ts_target(raw_cand, norm_known, dir_only=dir_only)
                if hit is not None:
                    return hit

    # 3. Nearest ancestor tsconfig.json / jsconfig.json paths & baseUrl resolution
    ts_cfg = (
        ts_context.for_file(norm_src)
        if ts_context is not None
        else _resolve_nearest_ts_config_lazy(repo_root, norm_src)
    )
    if ts_cfg is not None:
        matched_rule = _match_ts_paths_rule(ts_cfg, spec)
        if matched_rule is not None:
            targets, wildcard_val = matched_rule
            for target_tpl in targets:
                raw_cand = target_tpl.replace("*", wildcard_val, 1) if "*" in target_tpl else target_tpl
                hit = _probe_js_ts_target(raw_cand, norm_known, dir_only=dir_only)
                if hit is not None:
                    return hit
        if ts_cfg.base_url is not None and not spec.startswith("/"):
            base_cand = posixpath.join(ts_cfg.base_url, spec) if ts_cfg.base_url else spec
            hit = _probe_js_ts_target(base_cand, norm_known, dir_only=dir_only)
            if hit is not None:
                return hit

    # 4. Backwards-compatible generic repo-relative / module_to_file fallback
    norm_imp = _normalize_rel_path(spec)
    if dir_only:
        return _probe_js_ts_target(norm_imp, norm_known, dir_only=True) if norm_imp else None
    if norm_imp in norm_known:
        return norm_imp
    hit = module_to_file.get(spec) or module_to_file.get(norm_imp)
    if hit is not None or not fallback_parent or "/" not in spec:
        return hit
    return module_to_file.get(spec.rsplit("/", 1)[0])


def resolve_import_target_files(
    src_file: str,
    imp: str,
    known_files: set[str],
    module_to_file: dict[str, str],
    *,
    fallback_parent: bool = False,
    repo_root: Path | None = None,
    go_modules: list[tuple[str, str]] | None = None,
    go_files_by_dir: dict[str, list[str]] | None = None,
    rust_crates: dict[str, str] | None = None,
    php_context: dict[str, Any] | None = None,
    ts_context: TsConfigContext | None = None,
    _known_normalized: bool = False,
) -> list[str]:
    """Resolve one extracted AST import string to one or more known repo-relative source files (Go/Rust/PHP/TS/JS aware)."""
    if not src_file or not imp:
        return []
    norm_src = _normalize_rel_path(src_file)
    norm_known = (
        known_files
        if (_known_normalized or all("\\" not in f and not f.startswith("./") for f in known_files))
        else {_normalize_rel_path(f) for f in known_files}
    )
    if norm_src.endswith(".go"):
        eff_go_mods = go_modules if go_modules is not None else discover_go_module_roots(repo_root, norm_known)
        return _resolve_go_import_files(norm_src, imp, norm_known, eff_go_mods, go_files_by_dir=go_files_by_dir)
    if norm_src.endswith(".rs"):
        eff_crates = rust_crates if rust_crates is not None else discover_rust_crate_map(repo_root, norm_known)
        rs_hit = _resolve_rust_import_file(norm_src, imp, norm_known, rust_crates=eff_crates)
        return [rs_hit] if rs_hit else []
    if norm_src.endswith(".php"):
        eff_php = php_context if php_context is not None else discover_php_composer_context(repo_root, norm_known)
        return _resolve_php_import_files(norm_src, imp, eff_php)
    single = resolve_import_target_file(
        norm_src,
        imp,
        norm_known,
        module_to_file,
        fallback_parent=fallback_parent,
        repo_root=repo_root,
        ts_context=ts_context,
        _known_normalized=True,
    )
    return [single] if single else []


def resolve_import_target_file(
    src_file: str,
    imp: str,
    known_files: set[str],
    module_to_file: dict[str, str],
    *,
    fallback_parent: bool = False,
    repo_root: Path | None = None,
    ts_context: TsConfigContext | None = None,
    _known_normalized: bool = False,
) -> str | None:
    """Resolve one extracted AST import string from ``src_file`` to a known repo-relative source file."""
    if not src_file or not imp:
        return None
    norm_src = _normalize_rel_path(src_file)
    norm_known = (
        known_files
        if (_known_normalized or all("\\" not in f and not f.startswith("./") for f in known_files))
        else {_normalize_rel_path(f) for f in known_files}
    )
    if norm_src.endswith(".go"):
        go_hits = _resolve_go_import_files(
            norm_src,
            imp,
            norm_known,
            discover_go_module_roots(repo_root, norm_known),
        )
        return go_hits[0] if go_hits else None
    if norm_src.endswith(".rs"):
        return _resolve_rust_import_file(
            norm_src,
            imp,
            norm_known,
            rust_crates=discover_rust_crate_map(repo_root, norm_known),
        )
    if norm_src.endswith(".php"):
        php_hits = _resolve_php_import_files(
            norm_src,
            imp,
            discover_php_composer_context(repo_root, norm_known),
        )
        return php_hits[0] if php_hits else None
    if norm_src.endswith(".py"):
        if imp.startswith("."):
            level = len(imp) - len(imp.lstrip("."))
            rem = imp[level:].replace(".", "/")
            parts = norm_src.split("/")[:-1]
            if level - 1 <= len(parts):
                base = "/".join(parts[: len(parts) - (level - 1)])
                cand = f"{base}/{rem}".strip("/") if rem else base
                if cand and f"{cand}.py" in norm_known:
                    return f"{cand}.py"
                init_cand = f"{cand}/__init__.py" if cand else "__init__.py"
                if init_cand in norm_known:
                    return init_cand
            return None
        hit = module_to_file.get(imp)
        if hit is not None or not fallback_parent or "." not in imp:
            return hit
        return module_to_file.get(imp.rsplit(".", 1)[0])
    if _is_js_ts_file(norm_src):
        return _resolve_js_ts_import_file(
            norm_src,
            imp,
            norm_known,
            module_to_file,
            fallback_parent=fallback_parent,
            repo_root=repo_root,
            ts_context=ts_context,
        )
    if imp.startswith("."):
        norm_imp = _normalize_rel_path(posixpath.normpath(posixpath.join(posixpath.dirname(norm_src), imp)))
        if norm_imp in norm_known:
            return norm_imp
        base_imp = (
            norm_imp[:-3] if norm_imp.endswith(".js") else (norm_imp[:-4] if norm_imp.endswith(".jsx") else norm_imp)
        )
        return module_to_file.get(base_imp)
    norm_imp = _normalize_rel_path(imp)
    if norm_imp in norm_known:
        return norm_imp
    if norm_src.endswith((".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx")):
        same_dir_imp = _normalize_rel_path(posixpath.normpath(posixpath.join(posixpath.dirname(norm_src), norm_imp)))
        if same_dir_imp in norm_known:
            return same_dir_imp
    hit = module_to_file.get(imp) or module_to_file.get(norm_imp)
    if hit is not None or not fallback_parent or "/" not in imp:
        return hit
    return module_to_file.get(imp.rsplit("/", 1)[0])


@dataclass
class PolyglotImportContext:
    """Precomputed polyglot module/package/crate/Composer/namespace/TS-config resolution context."""

    repo_root: Path | None
    known_files: set[str]
    module_to_file: dict[str, str]
    go_modules: list[tuple[str, str]]
    go_files_by_dir: dict[str, list[str]]
    rust_crates: dict[str, str]
    php_context: dict[str, Any] | None
    ns_to_files: dict[str, set[str]]
    file_declared_ns: dict[str, set[str]]
    ts_context: TsConfigContext | None = None


def load_component_to_container_map(
    conn: sqlite3.Connection,
    *,
    active_only: bool = False,
) -> dict[str, str]:
    """Build ``CMP-* -> CNT-*`` parent mapping from ``entities.data_json['container']`` and ``part_of`` edges."""
    cmp_to_cnt: dict[str, str] = {}
    active_cmps: set[str] = set()
    active_cnts: set[str] = set()
    with contextlib.suppress(sqlite3.OperationalError):
        resolve_ref = build_spec_path_resolver(conn)
        if active_only:
            for cid_row in conn.execute("SELECT id, status FROM entities WHERE type = 'tech/container';").fetchall():
                cnt_id = str(cid_row["id"] or "").strip()
                if cnt_id and is_active_entity_status(cid_row["status"]):
                    active_cnts.add(cnt_id)
        for row in conn.execute("SELECT id, status, data_json FROM entities WHERE type = 'tech/component';").fetchall():
            eid = str(row["id"] or "").strip()
            if not eid:
                continue
            if active_only:
                if not is_active_entity_status(row["status"]):
                    continue
                active_cmps.add(eid)
            fm = parse_json_dict(row["data_json"])
            raw_cnt = fm.get("container")
            if raw_cnt:
                rcnt = str(resolve_ref(raw_cnt) or "").strip()
                if rcnt.startswith("CNT-") and (not active_only or rcnt in active_cnts):
                    cmp_to_cnt[eid] = rcnt
        for src_id, dst_id in conn.execute("SELECT source_id, target_id FROM edges WHERE rel_type = 'part_of';"):
            s = str(src_id or "").strip()
            d = str(dst_id or "").strip()
            if not s or not d:
                continue
            if active_only and (s not in active_cmps or d not in active_cnts):
                continue
            cmp_to_cnt[s] = d
    return cmp_to_cnt


def resolve_unindexed_file_owners(
    rel_path: str,
    components: Iterable[dict[str, Any]],
) -> list[str]:
    """Resolve ``rel_path`` against ``components`` evaluating ``CMP-*`` (``tech/component``) ahead of ``CNT-*`` (``tech/container``)."""
    norm_rel = _normalize_rel_path(rel_path)
    if not norm_rel:
        return []
    cmp_hits: list[tuple[int, str]] = []
    cnt_hits: list[tuple[int, str]] = []
    for comp in components:
        if not isinstance(comp, dict):
            continue
        cid = str(comp.get("id") or "").strip()
        if not cid or not is_active_entity_status(comp.get("status", "active")):
            continue
        raw_paths = comp.get("_owned_paths")
        patterns = list(raw_paths) if isinstance(raw_paths, (list, tuple)) else extract_entity_paths(comp)
        if not patterns:
            continue
        expanded_patterns: list[str] = []
        for pat in patterns:
            expanded_patterns.extend(expand_brace_globs(str(pat)))
        matched, specificity = matches_owned_paths(norm_rel, expanded_patterns)
        if not matched:
            continue
        etype = str(comp.get("type") or "").strip()
        is_cmp = etype == "tech/component" or (not etype and cid.startswith("CMP-"))
        if is_cmp:
            cmp_hits.append((specificity, cid))
        else:
            cnt_hits.append((specificity, cid))
    if cmp_hits:
        best_spec = max(s for s, _ in cmp_hits)
        return [cid for _s, cid in sorted((s, cid) for s, cid in cmp_hits if s == best_spec)]
    if cnt_hits:
        best_spec = max(s for s, _ in cnt_hits)
        return [cid for _s, cid in sorted((s, cid) for s, cid in cnt_hits if s == best_spec)]
    return []


def build_polyglot_import_context(
    conn: sqlite3.Connection,
    *,
    repo_root: Path | None = None,
    repo_config: Any = None,
    known_files: Iterable[str] | None = None,
) -> PolyglotImportContext:
    """Build a unified polyglot module, Go package, Rust crate, PHP Composer, TS/JS config, and C#/Java/Kotlin namespace context."""
    eff_root = resolve_repo_root_from_conn(conn, fallback=repo_root)
    if known_files is None:
        norm_known: set[str] = set()
        with contextlib.suppress(sqlite3.OperationalError):
            for (fp,) in conn.execute(
                "SELECT DISTINCT file_path FROM code_symbols WHERE is_test = 0 "
                "UNION SELECT rel_path FROM indexed_files WHERE doc_type = 'code/source';"
            ).fetchall():
                if fp:
                    norm_fp = _normalize_rel_path(str(fp))
                    if norm_fp:
                        norm_known.add(norm_fp)
    else:
        norm_known = {_normalize_rel_path(str(f)) for f in known_files if f and _normalize_rel_path(str(f))}

    module_to_file = build_module_to_file_map(norm_known)
    go_modules = discover_go_module_roots(eff_root, norm_known)
    go_files_by_dir: dict[str, list[str]] = {}
    for kf in sorted(norm_known):
        if kf.endswith(".go") and not kf.endswith("_test.go"):
            go_files_by_dir.setdefault(posixpath.dirname(kf), []).append(kf)
    rust_crates = discover_rust_crate_map(eff_root, norm_known)
    php_context = build_php_composer_context_from_db(conn, eff_root, norm_known, repo_config=repo_config)
    ts_context: TsConfigContext | None = None
    if eff_root is not None and any(_is_js_ts_file(kf) for kf in norm_known):
        ws_exclude = repo_config.workspace.exclude if repo_config is not None else ()
        nested_roots = set(discover_nested_subproject_roots(eff_root, repo_config=repo_config))
        ts_context = _discover_ts_and_pkg_imports_context(
            eff_root, norm_known, nested_roots=nested_roots, ws_exclude=ws_exclude
        )

    ns_to_files: dict[str, set[str]] = {}
    file_declared_ns: dict[str, set[str]] = {}
    with contextlib.suppress(sqlite3.OperationalError):
        for row in conn.execute(
            "SELECT symbol, file_path FROM code_symbols WHERE kind = 'namespace' AND is_primary = 1 AND is_test = 0;"
        ).fetchall():
            ns_name = str(row["symbol"] or "").strip()
            ns_file = _normalize_rel_path(str(row["file_path"] or ""))
            if ns_name and ns_file and ns_file in norm_known:
                ns_to_files.setdefault(ns_name, set()).add(ns_file)
                file_declared_ns.setdefault(ns_file, set()).add(ns_name)

    return PolyglotImportContext(
        repo_root=eff_root,
        known_files=norm_known,
        module_to_file=module_to_file,
        go_modules=go_modules,
        go_files_by_dir=go_files_by_dir,
        rust_crates=rust_crates,
        php_context=php_context,
        ns_to_files=ns_to_files,
        file_declared_ns=file_declared_ns,
        ts_context=ts_context,
    )


def _discover_ts_and_pkg_imports_context(
    eff_root: Path,
    known_files: Iterable[str],
    *,
    nested_roots: set[Path],
    ws_exclude: tuple[str, ...],
) -> TsConfigContext:
    """Discover both ``tsconfig.json``/``jsconfig.json`` and ``package.json`` ``imports`` in one context."""
    ts_ctx = discover_ts_config_context(eff_root, known_files, nested_roots=nested_roots, ws_exclude=ws_exclude)
    pkg_imports = _discover_package_json_imports(
        eff_root, known_files, nested_roots=nested_roots, ws_exclude=ws_exclude
    )
    return TsConfigContext(
        repo_root=ts_ctx.repo_root,
        configs_by_dir=ts_ctx.configs_by_dir,
        all_config_files=ts_ctx.all_config_files,
        package_imports_by_dir=pkg_imports,
    )


def build_reverse_test_import_map(
    conn: sqlite3.Connection,
    *,
    repo_root: Path | None = None,
    repo_config: Any = None,
    fallback_parent: bool = False,
    include_same_pkg_go_tests: bool = True,
    known_files: Iterable[str] | None = None,
    test_files: Iterable[str] | None = None,
) -> dict[str, set[str]]:
    """Map each production source file to test files importing it (with C#/Java/Kotlin namespaces & optional Go ``*_test.go``)."""
    poly_ctx = build_polyglot_import_context(
        conn,
        repo_root=repo_root,
        repo_config=repo_config,
        known_files=known_files,
    )
    importers_by_target: dict[str, set[str]] = {}
    if not poly_ctx.known_files:
        return importers_by_target

    clean_test_filter = (
        sorted({_normalize_rel_path(str(tf)) for tf in test_files if tf and _normalize_rel_path(str(tf))})
        if test_files is not None
        else None
    )
    test_import_rows: list[Any] = []
    with contextlib.suppress(sqlite3.OperationalError):
        if clean_test_filter is not None:
            for chunk in iter_sqlite_chunks(clean_test_filter):
                ph = ",".join("?" for _ in chunk)
                test_import_rows.extend(
                    conn.execute(
                        f"SELECT file_path, symbol FROM code_symbols WHERE is_test = 1 AND kind = 'import' AND file_path IN ({ph});",
                        tuple(chunk),
                    ).fetchall()
                )
        else:
            test_import_rows = conn.execute(
                "SELECT file_path, symbol FROM code_symbols WHERE is_test = 1 AND kind = 'import';"
            ).fetchall()

    eff_ts_context = poly_ctx.ts_context
    if poly_ctx.repo_root is not None:
        js_ts_test_files = {
            _normalize_rel_path(str(r["file_path"] or ""))
            for r in test_import_rows
            if r["file_path"] and _is_js_ts_file(_normalize_rel_path(str(r["file_path"] or "")))
        }
        if js_ts_test_files:
            ws_exclude = repo_config.workspace.exclude if repo_config is not None else ()
            nested_roots = set(discover_nested_subproject_roots(poly_ctx.repo_root, repo_config=repo_config))
            eff_ts_context = _discover_ts_and_pkg_imports_context(
                poly_ctx.repo_root,
                poly_ctx.known_files | js_ts_test_files,
                nested_roots=nested_roots,
                ws_exclude=ws_exclude,
            )

    for r in test_import_rows:
        tf = _normalize_rel_path(str(r["file_path"] or ""))
        imp_sym = str(r["symbol"] or "").strip()
        if not tf or not imp_sym:
            continue
        targets = resolve_import_target_files(
            tf,
            imp_sym,
            poly_ctx.known_files,
            poly_ctx.module_to_file,
            fallback_parent=fallback_parent,
            repo_root=poly_ctx.repo_root,
            go_modules=poly_ctx.go_modules,
            go_files_by_dir=poly_ctx.go_files_by_dir,
            rust_crates=poly_ctx.rust_crates,
            php_context=poly_ctx.php_context,
            ts_context=eff_ts_context,
            _known_normalized=True,
        )
        if not targets and tf.endswith(_NAMESPACE_EXTS) and poly_ctx.ns_to_files:
            probe = imp_sym[:-2] if imp_sym.endswith(".*") else imp_sym
            while probe:
                if probe in poly_ctx.ns_to_files:
                    targets = sorted(poly_ctx.ns_to_files[probe])
                    break
                if "." not in probe:
                    break
                probe = probe.rsplit(".", 1)[0]
        for tgt in targets:
            ntgt = _normalize_rel_path(str(tgt))
            if ntgt and ntgt != tf:
                importers_by_target.setdefault(ntgt, set()).add(tf)

    if include_same_pkg_go_tests and poly_ctx.go_files_by_dir:
        go_test_files: set[str] = set()
        if clean_test_filter is not None:
            go_test_files.update(tf for tf in clean_test_filter if tf.endswith("_test.go"))
        else:
            with contextlib.suppress(sqlite3.OperationalError):
                for (gtf,) in conn.execute(
                    "SELECT rel_path FROM indexed_files WHERE doc_type = 'code/test' AND lower(rel_path) LIKE '%_test.go' "
                    "UNION SELECT DISTINCT file_path FROM code_symbols WHERE is_test = 1 AND lower(file_path) LIKE '%_test.go';"
                ).fetchall():
                    if gtf:
                        norm_gtf = _normalize_rel_path(str(gtf))
                        if norm_gtf.endswith("_test.go"):
                            go_test_files.add(norm_gtf)
        if go_test_files:
            go_tests_by_dir: dict[str, set[str]] = {}
            for gtf in go_test_files:
                go_tests_by_dir.setdefault(posixpath.dirname(gtf), set()).add(gtf)
            for pkg_dir, src_go_files in poly_ctx.go_files_by_dir.items():
                dir_tests = go_tests_by_dir.get(pkg_dir)
                if not dir_tests:
                    continue
                for src_go in src_go_files:
                    importers_by_target.setdefault(src_go, set()).update(tf for tf in dir_tests if tf != src_go)

    return importers_by_target


_NODE_BUILTIN_MODULES: frozenset[str] = (
    frozenset({"assert", "async_hooks", "buffer", "child_process", "cluster", "console", "constants", "crypto"})
    | frozenset({"dgram", "diagnostics_channel", "dns", "domain", "events", "fs", "http", "http2", "https"})
    | frozenset({"inspector", "module", "net", "os", "path", "perf_hooks", "process", "punycode", "querystring"})
    | frozenset({"readline", "repl", "sqlite", "stream", "string_decoder", "sys", "test", "timers", "tls"})
    | frozenset({"trace_events", "tty", "url", "util", "v8", "vm", "wasi", "worker_threads", "zlib"})
)
_STATIC_ASSET_EXTS: frozenset[str] = (
    frozenset({".css", ".scss", ".sass", ".less", ".styl", ".pcss", ".svg", ".png", ".jpg", ".jpeg", ".gif"})
    | frozenset({".webp", ".avif", ".ico", ".bmp", ".woff", ".woff2", ".ttf", ".eot", ".otf", ".mp4", ".webm"})
    | frozenset({".mp3", ".wav", ".ogg", ".pdf", ".wasm", ".json", ".txt", ".md", ".mdx", ".yaml", ".yml"})
    | frozenset({".toml", ".graphql", ".gql", ".sql", ".html"})
)
_EXTERNAL_PROTOCOL_PREFIXES: tuple[str, ...] = (
    "node:",
    "http://",
    "https://",
    "data:",
    "file:",
    "virtual:",
    "astro:",
    "cloudflare:",
    "bun:",
    "deno:",
    "jsr:",
    "npm:",
    "webpack:",
)
_EXPLICIT_ALIAS_PREFIXES: tuple[str, ...] = ("@/", "~/", "@@/", "~~/", "#/", "$/", "!/")
_CONVENTIONAL_LOCAL_ROOT_DIRS: frozenset[str] = frozenset({"src", "app", "lib", "components"})
_SVELTEKIT_VIRTUAL_PREFIXES: tuple[str, ...] = ("$app/", "$env/", "$service-worker")
_TOP_LEVEL_DIR_SKIP: frozenset[str] = frozenset(
    STANDARD_EXCLUDED_DIRS | {"eidos", "docs", "tests", "test", "__tests__", "scripts"}
)


def _classify_unresolved_js_ts_import(
    imp: str,
    *,
    declared_deps: frozenset[str],
    top_level_dirs: frozenset[str],
    ts_cfg: TsConfig | None,
) -> str | None:
    """Return an alias/local prefix if an unresolved JS/TS specifier looks local/aliased, else ``None``."""
    spec = imp.strip()
    if not spec or spec.lower().startswith(_EXTERNAL_PROTOCOL_PREFIXES):
        return None
    clean_spec = _strip_js_ts_spec_query_hash(spec)
    if not clean_spec or posixpath.splitext(clean_spec)[1].lower() in _STATIC_ASSET_EXTS:
        return None
    if classify_js_ts_import_specifier(clean_spec) is ImportKind.VIRTUAL:
        return None
    root_seg = clean_spec.split("/", 1)[0]
    if root_seg in _NODE_BUILTIN_MODULES:
        return None
    if clean_spec == "." or clean_spec.startswith("./"):
        return None if _is_framework_virtual_relative_import(clean_spec) else "./"
    if clean_spec == ".." or clean_spec.startswith("../"):
        return None if _is_framework_virtual_relative_import(clean_spec) else "../"
    if clean_spec.startswith("@"):
        parts = clean_spec.split("/")
        npm_pkg = f"{parts[0]}/{parts[1]}" if (len(parts) >= 2 and len(parts[0]) > 1) else ""
    else:
        npm_pkg = root_seg
    if npm_pkg and npm_pkg in declared_deps:
        return None
    for pref in _EXPLICIT_ALIAS_PREFIXES:
        if clean_spec.startswith(pref):
            return pref
    if clean_spec.startswith("#") and len(clean_spec) > 1:
        return "#"
    if clean_spec.startswith("$") and len(clean_spec) > 1:
        if any(clean_spec == vp or clean_spec.startswith(vp) for vp in _SVELTEKIT_VIRTUAL_PREFIXES):
            return None
        return f"{root_seg}/" if "/" in clean_spec else "$"
    if ts_cfg is not None and _match_ts_paths_rule(ts_cfg, clean_spec, allow_catch_all=False) is not None:
        return f"{root_seg}/" if "/" in clean_spec else clean_spec
    if (
        "/" in clean_spec
        and not clean_spec.startswith("@")
        and (root_seg in _CONVENTIONAL_LOCAL_ROOT_DIRS or root_seg in top_level_dirs)
    ):
        return f"{root_seg}/"
    return None


def _collect_repo_top_level_dirs(eff_root: Path | None, norm_known: set[str]) -> frozenset[str]:
    dirs: set[str] = set()
    for kf in norm_known:
        if "/" in kf:
            top = kf.split("/", 1)[0]
            if top and not top.startswith(".") and top not in _TOP_LEVEL_DIR_SKIP:
                dirs.add(top)
    if eff_root is not None and eff_root.is_dir():
        with contextlib.suppress(OSError):
            for entry in eff_root.iterdir():
                if entry.name.startswith(".") or entry.name in _TOP_LEVEL_DIR_SKIP:
                    continue
                with contextlib.suppress(OSError):
                    if entry.is_dir() and not entry.is_symlink():
                        dirs.add(entry.name)
    return frozenset(dirs)


def collect_unresolved_js_ts_imports(
    repo_root: Path | None,
    *,
    conn: sqlite3.Connection | None = None,
    eidos_dir: Path | None = None,
    repo_config: Any = None,
    poly_ctx: PolyglotImportContext | None = None,
    imports: Iterable[tuple[str, str] | tuple[str, str, int]] | None = None,
    known_files: Iterable[str] | None = None,
    max_samples: int = 10,
) -> UnresolvedJsTsImportsSummary:
    """Inspect JS/TS imports and summarize unresolved specifiers that look like local or path-aliased imports."""
    eff_root: Path | None = None
    if repo_root is not None:
        with contextlib.suppress(OSError, RuntimeError, ValueError):
            eff_root = Path(repo_root).resolve()

    eff_conn = conn
    if eff_conn is None and imports is None:
        if eff_root is None:
            return UnresolvedJsTsImportsSummary(0, 0, (), (), (), False, ())
        target_eidos = Path(eidos_dir) if eidos_dir is not None else (eff_root / "eidos")
        if not (target_eidos / ".cache" / "index.db").is_file():
            return UnresolvedJsTsImportsSummary(0, 0, (), (), (), False, ())
        from eidos.core.index.graph.graph_index import get_architectural_index

        idx = get_architectural_index(repo_root=eff_root, eidos_dir=target_eidos)
        eff_conn = idx._get_connection()

    if eff_root is None and eff_conn is not None:
        eff_root = resolve_repo_root_from_conn(eff_conn, fallback=None)

    js_ts_imports: list[tuple[str, str, int]] = []
    if imports is not None:
        for entry in imports:
            if len(entry) == 3:
                raw_src, raw_imp, raw_line = entry
                line_no = max(1, int(raw_line or 1))
            else:
                raw_src, raw_imp = entry
                line_no = 1
            norm_src = _normalize_rel_path(str(raw_src or ""))
            clean_imp = str(raw_imp or "").strip()
            if norm_src and clean_imp and _is_js_ts_file(norm_src):
                js_ts_imports.append((norm_src, clean_imp, line_no))
    elif eff_conn is not None:
        with contextlib.suppress(sqlite3.OperationalError):
            for row in eff_conn.execute(
                """
                SELECT file_path, symbol, line_start
                FROM code_symbols
                WHERE kind = 'import' AND is_primary = 1 AND is_test = 0
                ORDER BY file_path, line_start, symbol;
                """
            ).fetchall():
                norm_src = _normalize_rel_path(str(row["file_path"] or ""))
                clean_imp = str(row["symbol"] or "").strip()
                line_no = max(1, int(row["line_start"] or 1))
                if norm_src and clean_imp and _is_js_ts_file(norm_src):
                    js_ts_imports.append((norm_src, clean_imp, line_no))

    if not js_ts_imports:
        return UnresolvedJsTsImportsSummary(0, 0, (), (), (), False, ())

    ws_exclude = repo_config.workspace.exclude if repo_config is not None else ()
    nested_roots = (
        set(discover_nested_subproject_roots(eff_root, repo_config=repo_config)) if eff_root is not None else set()
    )

    if poly_ctx is not None:
        if known_files is not None:
            norm_known = {_normalize_rel_path(str(f)) for f in known_files if f and _normalize_rel_path(str(f))}
            module_to_file = build_module_to_file_map(norm_known)
        else:
            norm_known = poly_ctx.known_files
            module_to_file = poly_ctx.module_to_file
        ts_ctx = poly_ctx.ts_context
    elif eff_conn is not None and known_files is None:
        built_ctx = build_polyglot_import_context(eff_conn, repo_root=eff_root, repo_config=repo_config)
        norm_known = built_ctx.known_files
        module_to_file = built_ctx.module_to_file
        ts_ctx = built_ctx.ts_context
    else:
        norm_known = {_normalize_rel_path(str(f)) for f in (known_files or ()) if f and _normalize_rel_path(str(f))}
        module_to_file = build_module_to_file_map(norm_known)
        ts_ctx = None

    scan_files = norm_known | {src for src, _, _ in js_ts_imports}
    if ts_ctx is None and eff_root is not None:
        ts_ctx = _discover_ts_and_pkg_imports_context(
            eff_root, scan_files, nested_roots=nested_roots, ws_exclude=ws_exclude
        )
    elif ts_ctx is not None and ts_ctx.package_imports_by_dir is None and eff_root is not None:
        pkg_imports = _discover_package_json_imports(
            eff_root, scan_files, nested_roots=nested_roots, ws_exclude=ws_exclude
        )
        ts_ctx = TsConfigContext(
            repo_root=ts_ctx.repo_root,
            configs_by_dir=ts_ctx.configs_by_dir,
            all_config_files=ts_ctx.all_config_files,
            package_imports_by_dir=pkg_imports,
        )
    has_ts_config = bool(ts_ctx is not None and ts_ctx.all_config_files)
    ts_config_files = ts_ctx.all_config_files if ts_ctx is not None else ()
    pkg_imports_map = ts_ctx.package_imports_by_dir if ts_ctx is not None else None

    declared_deps = discover_package_json_dependencies(
        eff_root,
        scan_files,
        nested_roots=nested_roots,
        ws_exclude=ws_exclude,
    )
    top_level_dirs = _collect_repo_top_level_dirs(eff_root, norm_known)

    unresolved_count = 0
    prefix_counts: Counter[str] = Counter()
    sample_specs: list[str] = []
    seen_specs: set[str] = set()
    sample_locs: list[str] = []
    seen_locs: set[str] = set()
    cap = max(1, int(max_samples))

    for src_file, imp, line_no in js_ts_imports:
        resolved = resolve_import_target_file(
            src_file,
            imp,
            norm_known,
            module_to_file,
            repo_root=eff_root,
            ts_context=ts_ctx,
            _known_normalized=True,
        )
        if resolved is not None:
            continue
        ts_cfg = ts_ctx.for_file(src_file) if ts_ctx is not None else None
        prefix = _classify_unresolved_js_ts_import(
            imp,
            declared_deps=declared_deps,
            top_level_dirs=top_level_dirs,
            ts_cfg=ts_cfg,
        )
        if prefix is None:
            continue
        if _is_external_pkg_import_for_file(src_file, imp, eff_root, pkg_imports_map):
            continue
        if _resolves_pkg_import_on_disk(src_file, imp, eff_root, pkg_imports_map):
            continue
        if _resolves_js_ts_import_on_disk(src_file, imp, eff_root, ts_cfg):
            continue
        unresolved_count += 1
        prefix_counts[prefix] += 1
        if imp not in seen_specs and len(sample_specs) < cap:
            seen_specs.add(imp)
            sample_specs.append(imp)
        loc = f"{src_file}:{line_no} -> {imp}"
        if loc not in seen_locs and len(sample_locs) < cap:
            seen_locs.add(loc)
            sample_locs.append(loc)

    ordered_prefixes = tuple(p for p, _ in sorted(prefix_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:cap])
    return UnresolvedJsTsImportsSummary(
        total_js_ts_imports=len(js_ts_imports),
        unresolved_count=unresolved_count,
        sample_specifiers=tuple(sample_specs),
        sample_prefixes=ordered_prefixes,
        sample_locations=tuple(sample_locs),
        has_ts_config=has_ts_config,
        ts_config_files=ts_config_files,
    )
