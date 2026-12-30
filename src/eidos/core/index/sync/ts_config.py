"""TypeScript/JavaScript tsconfig/jsconfig JSONC discovery, path-alias probing, and unresolved-import classification (CMP-INCREMENTAL-SYNC-ENGINE)."""

from __future__ import annotations

import contextlib
import logging
import os
import posixpath
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

import orjson

from eidos.core.workspace.config import _is_symlink_or_junction
from eidos.core.workspace.project import (
    STANDARD_EXCLUDED_DIRS,
    is_excluded_by_config,
    normalize_rel_path,
)

_LOGGER = logging.getLogger(__name__)
_JS_TS_SOURCE_EXTS: tuple[str, ...] = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte")
_TS_CONFIG_FILENAMES: tuple[str, ...] = ("tsconfig.json", "jsconfig.json")
_MANIFEST_TRACKED_EXTS: tuple[str, ...] = (".go", ".rs", ".cs", ".fs", ".vb", *_JS_TS_SOURCE_EXTS)
_MAX_TSCONFIG_BYTES: int = 2 * 1024 * 1024
_MAX_TSCONFIG_EXTENDS_DEPTH: int = 16
_MAX_TSCONFIG_EXTENDS_NODES: int = 64
_CONFIG_DIR_PLACEHOLDER = "${configDir}"

_TS_PROBE_EXTS: tuple[str, ...] = (
    ".ts",
    ".tsx",
    ".mts",
    ".cts",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".d.ts",
    ".d.mts",
    ".d.cts",
    ".vue",
    ".svelte",
)
_TS_ESM_EXT_REMAP: dict[str, tuple[str, ...]] = {
    ".js": (".ts", ".tsx", ".d.ts", ".js", ".jsx"),
    ".jsx": (".tsx", ".jsx"),
    ".mjs": (".mts", ".d.mts", ".mjs"),
    ".cjs": (".cts", ".d.cts", ".cjs"),
}
_SVELTEKIT_RELATIVE_TYPE_FILES: frozenset[str] = frozenset(
    {"$types", "$types.js", "$types.ts", "$types.d.ts", "$types.mjs", "$types.mts"}
)
_HARD_EXCLUDED_DISK_DIRS: frozenset[str] = frozenset({"node_modules", ".git"})


def _norm_rel(path: str) -> str:
    return normalize_rel_path(path, strip_leading_slash=False, strip_trailing_slash=True)


def _strip_jsonc_comments(text: str) -> str:
    """Strip ``//`` and ``/* ... */`` comments from JSONC while preserving quoted strings verbatim."""
    out: list[str] = []
    i, n, in_str = 0, len(text), False
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if ch == "\\":
                if i + 1 >= n:
                    raise ValueError("Unterminated escape sequence in JSONC string")
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
        elif ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] not in ("\n", "\r"):
                i += 1
        elif ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            if end < 0:
                raise ValueError("Unterminated block comment in JSONC")
            out.append(" ")
            i = end + 2
        else:
            out.append(ch)
            i += 1
    if in_str:
        raise ValueError("Unterminated string literal in JSONC")
    return "".join(out)


def _strip_jsonc_trailing_commas(text: str) -> str:
    """Remove trailing commas immediately preceding ``}`` or ``]`` outside quoted strings."""
    out: list[str] = []
    i, n, in_str = 0, len(text), False
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
        elif ch == ",":
            j = i + 1
            while j < n and text[j] in (" ", "\t", "\r", "\n"):
                j += 1
            if j >= n or text[j] not in ("}", "]"):
                out.append(ch)
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def parse_jsonc(text: str) -> Any:
    """Parse JSON with Comments (JSONC) and trailing commas into Python values."""
    if text.startswith("\ufeff"):
        text = text[1:]
    return orjson.loads(_strip_jsonc_trailing_commas(_strip_jsonc_comments(text)).encode("utf-8"))


@dataclass(frozen=True)
class TsPathRule:
    """One wildcard ``compilerOptions.paths`` pattern (``prefix*suffix``) with ordered repo-relative targets."""

    pattern: str
    prefix: str
    suffix: str
    targets: tuple[str, ...]


@dataclass(frozen=True)
class TsConfig:
    """Resolved ``tsconfig.json`` / ``jsconfig.json`` path alias, ``baseUrl``, and ``rootDirs`` settings."""

    config_path: str
    config_dir: str
    kind: str
    base_url: str | None
    exact_paths: dict[str, tuple[str, ...]]
    wildcard_paths: tuple[TsPathRule, ...]
    extends_files: tuple[str, ...] = ()
    missing_extends: tuple[str, ...] = ()
    root_dirs: tuple[str, ...] = ()


@dataclass(frozen=True)
class TsConfigContext:
    """Precomputed nearest-ancestor ``tsconfig.json`` / ``jsconfig.json`` lookup table for a repository."""

    repo_root: Path | None
    configs_by_dir: dict[str, TsConfig]
    all_config_files: tuple[str, ...] = ()
    package_imports_by_dir: dict[str, Any] | None = None

    def for_file(self, rel_path: str) -> TsConfig | None:
        """Select the nearest ancestor ``TsConfig`` governing ``rel_path`` (or ``None``)."""
        if not self.configs_by_dir:
            return None
        cur = posixpath.dirname(_norm_rel(rel_path))
        while True:
            if (hit := self.configs_by_dir.get(cur)) is not None:
                return hit
            if not cur:
                return None
            parent = posixpath.dirname(cur)
            if parent == cur:
                return self.configs_by_dir.get("")
            cur = parent


@dataclass(frozen=True)
class UnresolvedJsTsImportsSummary:
    """Structured diagnostic summary of unresolved alias-like/local JS/TS imports."""

    total_js_ts_imports: int
    unresolved_count: int
    sample_specifiers: tuple[str, ...]
    sample_prefixes: tuple[str, ...]
    sample_locations: tuple[str, ...]
    has_ts_config: bool
    ts_config_files: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Serialize diagnostic summary into JSON-compatible dict."""
        return {
            "total_js_ts_imports": self.total_js_ts_imports,
            "unresolved_count": self.unresolved_count,
            "sample_specifiers": list(self.sample_specifiers),
            "sample_prefixes": list(self.sample_prefixes),
            "sample_locations": list(self.sample_locations),
            "has_ts_config": self.has_ts_config,
            "ts_config_files": list(self.ts_config_files),
        }

    def format_warning(self) -> str | None:
        """Format a concise actionable warning for ``eidos drift``, or ``None`` when ``unresolved_count == 0``."""
        if self.unresolved_count <= 0:
            return None
        details_parts: list[str] = []
        if self.sample_prefixes:
            details_parts.append(f"prefixes: {', '.join(self.sample_prefixes[:5])}")
        if self.sample_specifiers:
            details_parts.append(f"e.g. {', '.join(self.sample_specifiers[:5])}")
        details = f" ({'; '.join(details_parts)})" if details_parts else ""
        if self.sample_prefixes and all(p == "#" for p in self.sample_prefixes):
            hint = (
                'Import boundary checks may miss unindexed couplings; verify package.json "imports" subpath mappings.'
            )
        elif self.has_ts_config:
            hint = "Import boundary checks may miss unindexed couplings; verify compilerOptions.paths / baseUrl in tsconfig.json or jsconfig.json."
        else:
            hint = "No tsconfig.json/jsconfig.json was found — import boundary checks may miss unindexed couplings; verify tsconfig.json/jsconfig.json paths."
        return (
            f"Unresolved local/alias JS/TS imports: {self.unresolved_count} of {self.total_js_ts_imports} "
            f"JS/TS imports failed to resolve{details}. {hint}"
        )


def _validate_contained_json_file(
    cand: Path,
    eff_root: Path,
    *,
    max_file_bytes: int = _MAX_TSCONFIG_BYTES,
) -> Path | None:
    """Resolve ``cand`` and verify it is a regular file strictly inside ``eff_root`` within ``max_file_bytes``."""
    try:
        resolved = cand.resolve()
        if not resolved.is_relative_to(eff_root) or not resolved.is_file():
            return None
        if resolved.stat().st_size > max_file_bytes:
            _LOGGER.debug("Skipping oversized TS/JS config %s (> %d bytes)", resolved, max_file_bytes)
            return None
    except (OSError, RuntimeError, ValueError):
        return None
    return resolved


def _safe_read_jsonc_dict(
    path: Path,
    eff_root: Path,
    *,
    max_file_bytes: int = _MAX_TSCONFIG_BYTES,
    raw_cache: dict[Path, dict[str, Any] | None] | None = None,
) -> tuple[Path, dict[str, Any]] | None:
    """Read and parse a repo-contained JSONC dict file, returning ``None`` gracefully on errors."""
    resolved = _validate_contained_json_file(path, eff_root, max_file_bytes=max_file_bytes)
    if resolved is None:
        return None
    if raw_cache is not None and resolved in raw_cache:
        cached = raw_cache[resolved]
        return (resolved, cached) if cached is not None else None
    parsed: Any = None
    try:
        parsed = parse_jsonc(resolved.read_bytes().decode("utf-8", errors="replace"))
    except (OSError, ValueError, RuntimeError) as exc:
        _LOGGER.debug("Ignoring malformed TS/JS JSONC config %s: %s", resolved, exc)
    result = parsed if isinstance(parsed, dict) else None
    if raw_cache is not None:
        raw_cache[resolved] = result
    return (resolved, result) if result is not None else None


def _is_abs_or_drive_path(path_str: str) -> bool:
    return path_str.startswith("/") or (len(path_str) >= 2 and path_str[1] == ":" and path_str[0].isalpha())


def _normalize_ts_template(raw: str, *, anchor_dir: str, leaf_dir: str) -> str | None:
    """Normalize a tsconfig ``baseUrl`` or ``paths`` target template relative to ``repo_root``, rejecting escapes."""
    clean = raw.strip().replace("\\", "/")
    if not clean:
        return None
    if _CONFIG_DIR_PLACEHOLDER in clean:
        joined = clean.replace(_CONFIG_DIR_PLACEHOLDER, leaf_dir if leaf_dir else ".")
    else:
        if _is_abs_or_drive_path(clean):
            return None
        joined = posixpath.join(anchor_dir, clean) if anchor_dir else clean
    if _is_abs_or_drive_path(joined) or "*/.." in joined:
        return None
    norm = posixpath.normpath(joined)
    if norm == ".." or norm.startswith("../"):
        return None
    return "" if norm == "." else norm.lstrip("/")


def _extract_pkg_export_targets(
    val: Any,
    *,
    preferred: tuple[str, ...] = ("default", "import", "require", "types", "node"),
    _depth: int = 0,
) -> list[str]:
    """Recursively unwrap string, list, and nested conditional ``package.json`` export/import targets."""
    if _depth > 12 or val is None:
        return []
    if isinstance(val, str):
        return [s] if (s := val.strip()) else []
    out: list[str] = []
    items: Iterable[Any] = (
        val
        if isinstance(val, list)
        else (
            [val[k] for k in preferred if k in val] + [val[k] for k in val if k not in preferred]
            if isinstance(val, dict)
            else ()
        )
    )
    for sub in items:
        for hit in _extract_pkg_export_targets(sub, preferred=preferred, _depth=_depth + 1):
            if hit not in out:
                out.append(hit)
    return out


def _extract_pkg_export_target(val: Any) -> str | None:
    hits = _extract_pkg_export_targets(val)
    return hits[0] if hits else None


_PathT = TypeVar("_PathT", Path, str)


def _extract_pkg_extends_candidates(pkg_data: dict[str, Any], subpath: str) -> list[str]:
    """Extract ordered ``exports``/``main`` candidate target strings from a ``package.json`` dict."""
    exports = pkg_data.get("exports")
    if subpath:
        if not isinstance(exports, dict):
            return []
        return [t for ek in (f"./{subpath}", f"./{subpath}.json") for t in _extract_pkg_export_targets(exports.get(ek))]
    cands = (
        _extract_pkg_export_targets(exports.get("."))
        if isinstance(exports, dict)
        else ([exports.strip()] if isinstance(exports, str) and exports.strip() else [])
    )
    if isinstance(mv := pkg_data.get("main"), str) and mv.strip():
        cands.append(mv.strip())
    return cands


def _normalize_virtual_rel(raw: str, *, anchor_dir: str = "", repo_root: Path | None = None) -> str | None:
    """Normalize a virtual POSIX path relative to the repo root without touching disk, rejecting escapes."""
    clean = raw.strip().replace("\\", "/")
    if not clean:
        return None
    if _is_abs_or_drive_path(clean):
        if repo_root is None:
            return None
        root_posix = posixpath.normpath(repo_root.as_posix().replace("\\", "/"))
        cand_posix = posixpath.normpath(clean)
        if cand_posix == root_posix:
            return ""
        root_prefix = "/" if root_posix == "/" else f"{root_posix}/"
        return cand_posix[len(root_prefix) :].lstrip("/") if cand_posix.startswith(root_prefix) else None
    norm = posixpath.normpath(posixpath.join(anchor_dir, clean) if anchor_dir else clean)
    return None if norm == ".." or norm.startswith("../") else ("" if norm == "." else norm.lstrip("/"))


def _path_to_rel(path: Path | None, eff_root: Path) -> str | None:
    if path is None:
        return None
    with contextlib.suppress(ValueError):
        return _norm_rel(path.relative_to(eff_root).as_posix())
    return None


def _probe_disk_ts_json(
    base_cand: Path, eff_root: Path, *, dir_only: bool = False, max_file_bytes: int = _MAX_TSCONFIG_BYTES
) -> Path | None:
    cands: list[Path] = []
    if not dir_only:
        cands.append(base_cand)
        if not base_cand.name.lower().endswith(".json"):
            cands.append(Path(f"{base_cand}.json"))
    cands.append(base_cand / "tsconfig.json")
    for p in cands:
        if (hit := _validate_contained_json_file(p, eff_root, max_file_bytes=max_file_bytes)) is not None:
            return hit
    return None


def _resolve_extends_spec(
    raw_spec: str,
    config_dir: _PathT,
    leaf_dir_str: str,
    *,
    probe_rel: Callable[[_PathT, str, bool], _PathT | None],
    probe_root: Callable[[str, bool], _PathT | None],
    iter_nm_dirs: Callable[[_PathT], Iterable[_PathT]],
    read_pkg_json: Callable[[_PathT, str], tuple[_PathT, dict[str, Any]] | None],
) -> _PathT | None:
    """Resolve one ``tsconfig.json`` ``extends`` target (relative, ``${configDir}``, or ``node_modules``)."""
    spec = raw_spec.strip().replace("\\", "/")
    if not spec:
        return None
    dir_only = spec.endswith("/")
    if _CONFIG_DIR_PLACEHOLDER in spec:
        return probe_root(spec.replace(_CONFIG_DIR_PLACEHOLDER, leaf_dir_str), dir_only)
    if spec in (".", "..") or spec.startswith(("./", "../")):
        return probe_rel(config_dir, spec, dir_only)
    if _is_abs_or_drive_path(spec):
        return probe_root(spec, dir_only)
    parts = [p for p in spec.split("/") if p]
    if parts and parts[0].startswith("@"):
        pkg_name, subpath = (f"{parts[0]}/{parts[1]}", "/".join(parts[2:])) if len(parts) >= 2 else ("", "")
    else:
        pkg_name, subpath = (parts[0], "/".join(parts[1:])) if parts else ("", "")
    for nm_dir in iter_nm_dirs(config_dir):
        if (hit := probe_rel(nm_dir, spec, False)) is not None:
            return hit
        if pkg_name and (pkg_hit := read_pkg_json(nm_dir, pkg_name)) is not None:
            pkg_dir, pkg_data = pkg_hit
            for target in _extract_pkg_extends_candidates(pkg_data, subpath):
                if (hit := probe_rel(pkg_dir, target, False)) is not None:
                    return hit
    return None


def _resolve_ts_extends_target(
    raw_spec: str,
    config_dir: Path,
    eff_root: Path,
    leaf_config_dir: Path,
    *,
    max_file_bytes: int = _MAX_TSCONFIG_BYTES,
) -> Path | None:
    """Resolve one ``tsconfig.json`` ``extends`` target strictly within ``eff_root``."""

    def _iter_nm(cur: Path) -> Iterable[Path]:
        while cur == eff_root or cur.is_relative_to(eff_root):
            if (nm := cur / "node_modules").is_dir():
                yield nm
            if cur == eff_root or cur.parent == cur:
                break
            cur = cur.parent

    def _read_pkg(nm: Path, pkg: str) -> tuple[Path, dict[str, Any]] | None:
        pkg_dir = nm / pkg
        pf = _validate_contained_json_file(pkg_dir / "package.json", eff_root, max_file_bytes=max_file_bytes)
        if pf is not None:
            with contextlib.suppress(OSError, ValueError):
                if isinstance(data := orjson.loads(pf.read_bytes()), dict):
                    return pkg_dir, data
        return None

    return _resolve_extends_spec(
        raw_spec,
        config_dir,
        leaf_config_dir.as_posix(),
        probe_rel=lambda d, s, do: _probe_disk_ts_json(d / s, eff_root, dir_only=do, max_file_bytes=max_file_bytes),
        probe_root=lambda s, do: _probe_disk_ts_json(Path(s), eff_root, dir_only=do, max_file_bytes=max_file_bytes),
        iter_nm_dirs=_iter_nm,
        read_pkg_json=_read_pkg,
    )


def _resolve_ts_reference_target(
    raw_path: str, config_dir: Path, eff_root: Path, *, max_file_bytes: int = _MAX_TSCONFIG_BYTES
) -> Path | None:
    """Resolve one solution-style ``tsconfig.json`` ``references[].path`` strictly within ``eff_root``."""
    spec = raw_path.strip().replace("\\", "/")
    if not spec or _is_abs_or_drive_path(spec):
        return None
    return _probe_disk_ts_json(config_dir / spec, eff_root, dir_only=spec.endswith("/"), max_file_bytes=max_file_bytes)


def _extract_reference_paths(cur_data: dict[str, Any]) -> list[str]:
    """Return ``references[].path`` entries when ``cur_data`` is a solution-style config (empty ``files`` or no ``paths``/``baseUrl``)."""
    raw_refs = cur_data.get("references")
    if not isinstance(raw_refs, list) or not raw_refs:
        return []
    opts = cur_data.get("compilerOptions")
    has_own_resolution = isinstance(opts, dict) and (bool(opts.get("paths")) or bool(opts.get("baseUrl")))
    has_empty_files = isinstance(cur_data.get("files"), list) and len(cur_data["files"]) == 0
    if has_own_resolution and not has_empty_files:
        return []
    return [
        rp.strip()
        for item in raw_refs
        if isinstance(item, dict) and isinstance(rp := item.get("path"), str) and rp.strip()
    ]


def _resolve_ts_config_graph_core(
    leaf_rel: str,
    leaf_data: dict[str, Any],
    *,
    read_node: Callable[[str], tuple[str, dict[str, Any]] | None],
    resolve_extends: Callable[[str, str, str], str | None],
    resolve_reference: Callable[[str, str], str | None],
    kind: str | None = None,
    lexical_dir_rel: str | None = None,
    _ancestry: frozenset[str] | None = None,
    _depth: int = 0,
    _budget: list[int] | None = None,
) -> TsConfig:
    """Resolve and merge one ``tsconfig.json``/``jsconfig.json`` graph over injected node/target resolvers."""
    res_dir_rel = posixpath.dirname(leaf_rel)
    leaf_dir_rel = lexical_dir_rel if lexical_dir_rel is not None else res_dir_rel
    eff_kind = kind or ("jsconfig" if posixpath.basename(leaf_rel).lower() == "jsconfig.json" else "tsconfig")
    budget = _budget if _budget is not None else [0]
    ancestry = _ancestry if _ancestry is not None else frozenset({leaf_rel})

    ref_cfgs: list[TsConfig] = []
    ext_rels: set[str] = set()
    missing_exts: list[str] = []
    if _depth < _MAX_TSCONFIG_EXTENDS_DEPTH:
        for ref_spec in reversed(_extract_reference_paths(leaf_data)):
            if budget[0] >= _MAX_TSCONFIG_EXTENDS_NODES:
                break
            ref_target = resolve_reference(ref_spec, res_dir_rel)
            if ref_target is None and lexical_dir_rel is not None and lexical_dir_rel != res_dir_rel:
                ref_target = resolve_reference(ref_spec, lexical_dir_rel)
            if ref_target is None:
                if ref_spec not in missing_exts:
                    missing_exts.append(ref_spec)
                continue
            if ref_target in ancestry:
                _LOGGER.debug("Skipping cyclic tsconfig reference %s -> %s", leaf_rel, ref_target)
                continue
            if (ref_loaded := read_node(ref_target)) is None:
                continue
            ref_rel, ref_data = ref_loaded
            ref_cfg = _resolve_ts_config_graph_core(
                ref_rel,
                ref_data,
                read_node=read_node,
                resolve_extends=resolve_extends,
                resolve_reference=resolve_reference,
                _ancestry=ancestry | {ref_rel},
                _depth=_depth + 1,
                _budget=budget,
            )
            if ref_rel != leaf_rel:
                ext_rels.add(ref_rel)
            ext_rels.update(ref_cfg.extends_files)
            missing_exts.extend(m for m in ref_cfg.missing_extends if m not in missing_exts)
            ref_cfgs.append(ref_cfg)

    ordered: list[tuple[str, dict[str, Any]]] = []

    def _visit(cur_rel: str, cur_data: dict[str, Any], cur_anc: frozenset[str], cur_depth: int) -> None:
        budget[0] += 1
        if cur_depth < _MAX_TSCONFIG_EXTENDS_DEPTH:
            raw_ext = cur_data.get("extends")
            ext_specs = (
                [raw_ext.strip()]
                if isinstance(raw_ext, str) and raw_ext.strip()
                else [s.strip() for s in raw_ext if isinstance(s, str) and s.strip()]
                if isinstance(raw_ext, list)
                else []
            )
            cur_dir_rel = posixpath.dirname(cur_rel)
            for ext_spec in ext_specs:
                if budget[0] >= _MAX_TSCONFIG_EXTENDS_NODES:
                    break
                ext_target = resolve_extends(ext_spec, cur_dir_rel, leaf_dir_rel)
                if (
                    ext_target is None
                    and cur_rel == leaf_rel
                    and lexical_dir_rel is not None
                    and lexical_dir_rel != cur_dir_rel
                ):
                    ext_target = resolve_extends(ext_spec, lexical_dir_rel, leaf_dir_rel)
                if ext_target is None:
                    if ext_spec not in missing_exts:
                        missing_exts.append(ext_spec)
                    continue
                if ext_target in cur_anc:
                    _LOGGER.debug("Skipping cyclic tsconfig extends %s -> %s", cur_rel, ext_target)
                    continue
                if (ext_loaded := read_node(ext_target)) is None:
                    continue
                ext_rel, ext_data = ext_loaded
                if ext_rel != leaf_rel:
                    ext_rels.add(ext_rel)
                _visit(ext_rel, ext_data, cur_anc | {ext_rel}, cur_depth + 1)
        ordered.append((cur_rel, cur_data))

    _visit(leaf_rel, leaf_data, ancestry, _depth)

    eff_base_url: str | None = None
    eff_root_dirs: tuple[str, ...] = ()
    merged_raw_paths: dict[str, tuple[list[str], str, str | None, str | None, str | None]] = {}
    for cur_rel, cur_data in ordered:
        cur_res_dir_rel = posixpath.dirname(cur_rel)
        is_sym_leaf = cur_rel == leaf_rel and leaf_dir_rel != cur_res_dir_rel
        cur_dir_rel = leaf_dir_rel if is_sym_leaf else cur_res_dir_rel
        alt_sym_dir = cur_res_dir_rel if is_sym_leaf else None
        opts = cur_data.get("compilerOptions")
        if not isinstance(opts, dict):
            continue

        def _norm_opt(
            raw_v: str, _cd: str = cur_dir_rel, _ad: str | None = alt_sym_dir, _rd: str = cur_res_dir_rel
        ) -> str | None:
            hit = _normalize_ts_template(raw_v, anchor_dir=_cd, leaf_dir=leaf_dir_rel)
            return (
                hit if hit is not None or _ad is None else _normalize_ts_template(raw_v, anchor_dir=_ad, leaf_dir=_rd)
            )

        own_base_url: str | None = None
        if (
            isinstance(raw_base := opts.get("baseUrl"), str)
            and raw_base.strip()
            and (nb := _norm_opt(raw_base)) is not None
        ):
            own_base_url = eff_base_url = nb
        if isinstance(raw_root_dirs := opts.get("rootDirs"), list):
            norm_roots = tuple(
                dict.fromkeys(
                    nr for r in raw_root_dirs if isinstance(r, str) and r.strip() and (nr := _norm_opt(r)) is not None
                )
            )
            if norm_roots:
                eff_root_dirs = norm_roots
        if isinstance(raw_paths := opts.get("paths"), dict):
            for pat, vals in raw_paths.items():
                if not (isinstance(pat, str) and pat and pat.count("*") <= 1 and isinstance(vals, list)):
                    continue
                if clean_targets := [t.strip() for t in vals if isinstance(t, str) and t.strip()]:
                    merged_raw_paths[pat] = (clean_targets, cur_dir_rel, own_base_url, eff_base_url, alt_sym_dir)

    exact_paths: dict[str, tuple[str, ...]] = {}
    wildcard_by_pat: dict[str, TsPathRule] = {}
    merged_base_url: str | None = None
    merged_root_dirs: tuple[str, ...] = ()
    for ref_cfg in ref_cfgs:
        merged_base_url = ref_cfg.base_url if ref_cfg.base_url is not None else merged_base_url
        merged_root_dirs = ref_cfg.root_dirs or merged_root_dirs
        exact_paths.update(ref_cfg.exact_paths)
        wildcard_by_pat.update((w.pattern, w) for w in ref_cfg.wildcard_paths)
    merged_base_url = eff_base_url if eff_base_url is not None else merged_base_url
    merged_root_dirs = eff_root_dirs or merged_root_dirs

    for pat, (raw_targets, def_dir_rel, def_own_base, def_eff_base, alt_sym_dir) in merged_raw_paths.items():
        primary = (
            def_own_base if def_own_base is not None else (eff_base_url if eff_base_url is not None else def_dir_rel)
        )
        fallbacks = dict.fromkeys(a for a in (def_eff_base, def_dir_rel, alt_sym_dir) if a is not None and a != primary)
        resolved_targets = tuple(
            dict.fromkeys(
                t
                for anchor, skip_cd in ((primary, False), *((a, True) for a in fallbacks))
                for raw_t in raw_targets
                if (not skip_cd or _CONFIG_DIR_PLACEHOLDER not in raw_t)
                and (t := _normalize_ts_template(raw_t, anchor_dir=anchor, leaf_dir=leaf_dir_rel)) is not None
            )
        )
        if not resolved_targets:
            continue
        if "*" not in pat:
            exact_paths[pat] = resolved_targets
        else:
            prefix, suffix = pat.split("*", 1)
            wildcard_by_pat[pat] = TsPathRule(pattern=pat, prefix=prefix, suffix=suffix, targets=resolved_targets)

    wildcard_rules = tuple(sorted(wildcard_by_pat.values(), key=lambda r: (-len(r.prefix), -len(r.suffix), r.pattern)))
    ext_rels.discard(leaf_rel)
    return TsConfig(
        config_path=leaf_rel,
        config_dir=leaf_dir_rel,
        kind=eff_kind,
        base_url=merged_base_url,
        exact_paths=exact_paths,
        wildcard_paths=wildcard_rules,
        extends_files=tuple(sorted(ext_rels)),
        missing_extends=tuple(missing_exts),
        root_dirs=merged_root_dirs,
    )


def resolve_tsconfig_graph(
    entry_path: str,
    read_json: Callable[[str], dict[str, Any] | None],
    *,
    repo_root: Path | None = None,
) -> TsConfig | None:
    """Resolve and merge a ``tsconfig.json``/``jsconfig.json`` graph purely in memory via ``read_json``."""
    if not (entry_rel := _normalize_virtual_rel(entry_path, repo_root=repo_root)):
        return None
    cache: dict[str, dict[str, Any] | None] = {}

    def _read_cached(rel: str) -> dict[str, Any] | None:
        if rel not in cache:
            raw = read_json(rel)
            cache[rel] = raw if isinstance(raw, dict) else None
        return cache[rel]

    if (leaf_data := _read_cached(entry_rel)) is None:
        return None

    def _probe(base_rel: str | None, *, dir_only: bool = False) -> str | None:
        if base_rel is None:
            return None
        cands: list[str] = []
        if not dir_only and base_rel:
            cands.append(base_rel)
            if not base_rel.lower().endswith(".json"):
                cands.append(f"{base_rel}.json")
        cands.append(f"{base_rel}/tsconfig.json" if base_rel else "tsconfig.json")
        return next((p for p in cands if _read_cached(p) is not None), None)

    def _iter_nm(cur: str) -> Iterable[str]:
        while True:
            yield f"{cur}/node_modules" if cur else "node_modules"
            if not cur or (parent := posixpath.dirname(cur)) == cur:
                break
            cur = parent

    def _vrel(raw: str, ad: str = "") -> str | None:
        return _normalize_virtual_rel(raw, anchor_dir=ad, repo_root=repo_root)

    def _read_pkg(nm: str, pkg: str) -> tuple[str, dict[str, Any]] | None:
        pdir = _vrel(pkg, nm)
        return (pdir, data) if pdir is not None and (data := _read_cached(f"{pdir}/package.json")) is not None else None

    return _resolve_ts_config_graph_core(
        entry_rel,
        leaf_data,
        read_node=lambda rel: (rel, data) if (data := _read_cached(rel)) is not None else None,
        resolve_extends=lambda spec, cdir, ldir: _resolve_extends_spec(
            spec,
            cdir,
            ldir or ".",
            probe_rel=lambda d, s, do: _probe(_vrel(s, d), dir_only=do),
            probe_root=lambda s, do: _probe(_vrel(s), dir_only=do),
            iter_nm_dirs=_iter_nm,
            read_pkg_json=_read_pkg,
        ),
        resolve_reference=lambda raw_p, cdir: (
            None
            if not (sp := raw_p.strip().replace("\\", "/")) or _is_abs_or_drive_path(sp)
            else _probe(_vrel(sp, cdir), dir_only=sp.endswith("/"))
        ),
    )


def _load_ts_config_file(
    config_path: Path,
    eff_root: Path,
    *,
    max_file_bytes: int = _MAX_TSCONFIG_BYTES,
    raw_cache: dict[Path, dict[str, Any] | None] | None = None,
    lexical_dir_rel: str | None = None,
) -> TsConfig | None:
    """Parse one ``tsconfig.json`` / ``jsconfig.json``, isolating each solution ``references`` entry independently."""
    loaded = _safe_read_jsonc_dict(config_path, eff_root, max_file_bytes=max_file_bytes, raw_cache=raw_cache)
    if loaded is None or (leaf_rel := _path_to_rel(loaded[0], eff_root)) is None:
        return None

    def _dp(rel: str) -> Path:
        return eff_root / rel if rel else eff_root

    def _read_node(rel: str) -> tuple[str, dict[str, Any]] | None:
        hit = _safe_read_jsonc_dict(eff_root / rel, eff_root, max_file_bytes=max_file_bytes, raw_cache=raw_cache)
        return (r, hit[1]) if hit is not None and (r := _path_to_rel(hit[0], eff_root)) is not None else None

    return _resolve_ts_config_graph_core(
        leaf_rel,
        loaded[1],
        read_node=_read_node,
        resolve_extends=lambda s, cd, ld: _path_to_rel(
            _resolve_ts_extends_target(s, _dp(cd), eff_root, _dp(ld), max_file_bytes=max_file_bytes), eff_root
        ),
        resolve_reference=lambda s, cd: _path_to_rel(
            _resolve_ts_reference_target(s, _dp(cd), eff_root, max_file_bytes=max_file_bytes), eff_root
        ),
        kind="jsconfig" if config_path.name.lower() == "jsconfig.json" else "tsconfig",
        lexical_dir_rel=lexical_dir_rel,
    )


def _collect_ts_extends_paths(
    config_path: Path,
    eff_root: Path,
    *,
    max_file_bytes: int = _MAX_TSCONFIG_BYTES,
    raw_cache: dict[Path, dict[str, Any] | None] | None = None,
) -> set[Path]:
    """Collect resolved repo-local ``extends`` and solution ``references`` JSON paths for ``config_path``."""
    lex_dir: str | None = None
    if config_path.is_symlink():
        with contextlib.suppress(ValueError):
            lex_dir = posixpath.dirname(_norm_rel(config_path.relative_to(eff_root).as_posix()))
    cfg = _load_ts_config_file(
        config_path, eff_root, max_file_bytes=max_file_bytes, raw_cache=raw_cache, lexical_dir_rel=lex_dir
    )
    return {eff_root / rel for rel in cfg.extends_files} if cfg is not None else set()


def _collect_js_ts_manifest_dirs(
    eff_root: Path,
    known_files: Iterable[str] | None,
    *,
    target_filenames: tuple[str, ...],
    ignore_dirs: Iterable[str] | None = None,
    nested_roots: set[Path] | None = None,
    ws_exclude: tuple[str, ...] = (),
    include_root_when_empty: bool = False,
) -> set[Path]:
    """Collect candidate directories containing ``target_filenames`` via ancestor walk (when ``known_files`` given) or pruned walk."""
    eff_nested = nested_roots or set()
    eff_ignore = (
        frozenset(STANDARD_EXCLUDED_DIRS) | frozenset(ignore_dirs)
        if ignore_dirs is not None
        else frozenset(STANDARD_EXCLUDED_DIRS)
    )
    candidate_dirs: set[Path] = set()
    if known_files is not None:
        js_ts_files = [
            norm for kf in known_files if kf and (norm := _norm_rel(str(kf))).lower().endswith(_JS_TS_SOURCE_EXTS)
        ]
        if not js_ts_files:
            return {eff_root} if include_root_when_empty else set()
        candidate_dirs.add(eff_root)
        for rel_f in js_ts_files:
            if any(part in eff_ignore for part in Path(rel_f).parts[:-1]):
                continue
            cur = (eff_root / rel_f).parent
            while cur != eff_root and cur.is_relative_to(eff_root):
                if cur in eff_nested or any(cur.is_relative_to(nr) for nr in eff_nested):
                    break
                candidate_dirs.add(cur)
                cur = cur.parent
        return candidate_dirs

    for dirpath, dirnames, filenames in os.walk(str(eff_root)):
        cur_dir = Path(dirpath)
        next_dirs: list[str] = []
        for d in dirnames:
            if d in eff_ignore or d.startswith("."):
                continue
            child = cur_dir / d
            if _is_symlink_or_junction(child):
                continue
            try:
                res_child = child.resolve()
            except (OSError, RuntimeError, ValueError):
                continue
            if not res_child.is_relative_to(eff_root) or res_child in eff_nested:
                continue
            if ws_exclude and is_excluded_by_config(_norm_rel(res_child.relative_to(eff_root).as_posix()), ws_exclude):
                continue
            next_dirs.append(d)
        dirnames[:] = next_dirs
        if any(fn in target_filenames for fn in filenames):
            candidate_dirs.add(cur_dir)
    return candidate_dirs


def discover_ts_config_context(
    repo_root: Path | None,
    known_files: Iterable[str] | None = None,
    *,
    ignore_dirs: Iterable[str] | None = None,
    nested_roots: set[Path] | None = None,
    ws_exclude: tuple[str, ...] = (),
    max_file_bytes: int = _MAX_TSCONFIG_BYTES,
) -> TsConfigContext:
    """Discover and parse ``tsconfig.json`` / ``jsconfig.json`` configs under ``repo_root`` (``tsconfig.json`` wins per dir)."""
    if repo_root is None:
        return TsConfigContext(repo_root=None, configs_by_dir={}, all_config_files=())
    try:
        eff_root = repo_root.resolve()
    except (OSError, RuntimeError, ValueError):
        return TsConfigContext(repo_root=None, configs_by_dir={}, all_config_files=())
    if not eff_root.is_dir():
        return TsConfigContext(repo_root=eff_root, configs_by_dir={}, all_config_files=())

    eff_nested = nested_roots or set()
    candidate_dirs = _collect_js_ts_manifest_dirs(
        eff_root,
        known_files,
        target_filenames=_TS_CONFIG_FILENAMES,
        ignore_dirs=ignore_dirs,
        nested_roots=eff_nested,
        ws_exclude=ws_exclude,
    )
    configs_by_dir: dict[str, TsConfig] = {}
    all_config_files: set[str] = set()
    raw_cache: dict[Path, dict[str, Any] | None] = {}

    for cdir in sorted(candidate_dirs):
        if any(cdir == nr or cdir.is_relative_to(nr) for nr in eff_nested):
            continue
        try:
            cdir_rel = "" if cdir == eff_root else _norm_rel(cdir.relative_to(eff_root).as_posix())
        except ValueError:
            continue
        selected: TsConfig | None = None
        for cfg_name in _TS_CONFIG_FILENAMES:
            cfg_file = cdir / cfg_name
            if not cfg_file.is_file():
                continue
            resolved_cfg = _validate_contained_json_file(cfg_file, eff_root, max_file_bytes=max_file_bytes)
            if resolved_cfg is None or any(resolved_cfg == nr or resolved_cfg.is_relative_to(nr) for nr in eff_nested):
                continue
            rel_cfg = _norm_rel(resolved_cfg.relative_to(eff_root).as_posix())
            lex_rel_cfg = f"{cdir_rel}/{cfg_name}" if cdir_rel else cfg_name
            if ws_exclude and (
                is_excluded_by_config(rel_cfg, ws_exclude) or is_excluded_by_config(lex_rel_cfg, ws_exclude)
            ):
                continue
            parsed_cfg = _load_ts_config_file(
                cfg_file, eff_root, max_file_bytes=max_file_bytes, raw_cache=raw_cache, lexical_dir_rel=cdir_rel
            )
            if parsed_cfg is None:
                continue
            all_config_files.add(lex_rel_cfg)
            if parsed_cfg.config_path != lex_rel_cfg:
                all_config_files.add(parsed_cfg.config_path)
            all_config_files.update(parsed_cfg.extends_files)
            selected = parsed_cfg
            break
        if selected is not None:
            configs_by_dir[cdir_rel] = selected

    return TsConfigContext(
        repo_root=eff_root, configs_by_dir=configs_by_dir, all_config_files=tuple(sorted(all_config_files))
    )


def _resolve_existing_dir(repo_root: Path | None) -> Path | None:
    if repo_root is None:
        return None
    with contextlib.suppress(OSError, RuntimeError, ValueError):
        eff = repo_root.resolve()
        return eff if eff.is_dir() else None
    return None


def discover_package_json_dependencies(
    repo_root: Path | None,
    known_files: Iterable[str] | None = None,
    *,
    ignore_dirs: Iterable[str] | None = None,
    nested_roots: set[Path] | None = None,
    ws_exclude: tuple[str, ...] = (),
    max_file_bytes: int = _MAX_TSCONFIG_BYTES,
) -> frozenset[str]:
    """Collect declared npm package names from repo-contained ``package.json`` files."""
    if (eff_root := _resolve_existing_dir(repo_root)) is None:
        return frozenset()

    eff_nested = nested_roots or set()
    candidate_dirs = _collect_js_ts_manifest_dirs(
        eff_root,
        known_files,
        target_filenames=("package.json",),
        ignore_dirs=ignore_dirs,
        nested_roots=eff_nested,
        ws_exclude=ws_exclude,
        include_root_when_empty=True,
    )
    deps: set[str] = set()
    for cdir in sorted(candidate_dirs):
        resolved = _validate_contained_json_file(cdir / "package.json", eff_root, max_file_bytes=max_file_bytes)
        if resolved is None or any(resolved == nr or resolved.is_relative_to(nr) for nr in eff_nested):
            continue
        if ws_exclude and is_excluded_by_config(_norm_rel(resolved.relative_to(eff_root).as_posix()), ws_exclude):
            continue
        with contextlib.suppress(OSError, ValueError):
            data = orjson.loads(resolved.read_bytes())
            if isinstance(data, dict):
                for sec in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
                    if isinstance(sec_val := data.get(sec), dict):
                        deps.update(k.strip() for k in sec_val if isinstance(k, str) and k.strip())
    return frozenset(deps)


_LAZY_TS_CONFIG_CACHE: dict[tuple[str, str], tuple[tuple[tuple[str, int, int], ...], TsConfig]] = {}
_LAZY_TS_CONFIG_CACHE_MAX = 256


def _stat_signature(paths: Iterable[Path]) -> tuple[tuple[str, int, int], ...] | None:
    sig: list[tuple[str, int, int]] = []
    for p in paths:
        try:
            st = p.stat()
        except OSError:
            return None
        sig.append((str(p), st.st_mtime_ns, st.st_size))
    return tuple(sig)


def _resolve_nearest_ts_config_lazy(
    repo_root: Path | None,
    rel_path: str,
    *,
    max_file_bytes: int = _MAX_TSCONFIG_BYTES,
) -> TsConfig | None:
    """Resolve the nearest ancestor ``TsConfig`` for ``rel_path`` using a stat-validated bounded cache."""
    if not rel_path or (eff_root := _resolve_existing_dir(repo_root)) is None:
        return None
    cur = posixpath.dirname(_norm_rel(rel_path))
    while True:
        cdir = (eff_root / cur) if cur else eff_root
        for cfg_name in _TS_CONFIG_FILENAMES:
            cfg_file = cdir / cfg_name
            resolved = _validate_contained_json_file(cfg_file, eff_root, max_file_bytes=max_file_bytes)
            if resolved is None:
                continue
            cache_key = (str(eff_root), f"{cur}:{resolved}")
            if (cached := _LAZY_TS_CONFIG_CACHE.get(cache_key)) is not None:
                if _stat_signature(Path(p_str) for p_str, _, _ in cached[0]) == cached[0]:
                    return cached[1]
                _LAZY_TS_CONFIG_CACHE.pop(cache_key, None)
            if (
                loaded := _load_ts_config_file(cfg_file, eff_root, max_file_bytes=max_file_bytes, lexical_dir_rel=cur)
            ) is not None:
                if not loaded.missing_extends:
                    sig = _stat_signature([resolved, *(eff_root / ext for ext in loaded.extends_files)])
                    if sig is not None:
                        if len(_LAZY_TS_CONFIG_CACHE) >= _LAZY_TS_CONFIG_CACHE_MAX:
                            _LAZY_TS_CONFIG_CACHE.clear()
                        _LAZY_TS_CONFIG_CACHE[cache_key] = (sig, loaded)
                return loaded
        if not cur or (parent := posixpath.dirname(cur)) == cur:
            return None
        cur = parent


def _is_js_ts_file(rel_path: str) -> bool:
    """Return True when ``rel_path`` has a TypeScript/JavaScript/SFC source extension."""
    return rel_path.lower().endswith(_JS_TS_SOURCE_EXTS)


def _strip_js_ts_spec_query_hash(spec: str) -> str:
    """Strip Vite/bundler ``?query`` and trailing ``#fragment`` suffixes while preserving leading ``#`` subpath imports."""
    s = spec.strip()
    if not s:
        return ""
    q_idx = s.find("?")
    h_idx = s.find("#", 1)
    cut = min((i for i in (q_idx, h_idx) if i >= 0), default=-1)
    return s[:cut].strip() if cut >= 0 else s


def _is_dir_only_js_ts_spec(spec: str) -> bool:
    """Return True when ``spec`` explicitly targets a directory barrel (trailing ``/``, ``.``, or ``..``)."""
    return spec in (".", "..") or spec.endswith(("/", "/.", "/.."))


def _iter_js_ts_probe_candidates(cand: str, *, dir_only: bool = False) -> list[str]:
    """Expand a repo-relative JS/TS candidate path into ordered ESM-remapped, direct, and barrel probes."""
    raw_slash = cand.replace("\\", "/") if cand else ""
    eff_dir_only = dir_only or raw_slash.endswith("/")
    norm = posixpath.normpath(raw_slash) if raw_slash else ""
    if norm == ".." or norm.startswith("../"):
        return []
    clean = "" if norm == "." else norm.lstrip("/").rstrip("/")
    probes: list[str] = []
    if clean and not eff_dir_only:
        low = clean.lower()
        for src_ext, mapped_exts in _TS_ESM_EXT_REMAP.items():
            if low.endswith(src_ext):
                stem = clean[: -len(src_ext)]
                if stem:
                    probes.extend(f"{stem}{m_ext}" for m_ext in mapped_exts)
                break
        probes.append(clean)
        probes.extend(f"{clean}{ext}" for ext in _TS_PROBE_EXTS)
    barrel_prefix = f"{clean}/index" if clean else "index"
    probes.extend(f"{barrel_prefix}{ext}" for ext in _TS_PROBE_EXTS)
    return probes


def _probe_js_ts_target(cand: str, norm_known: set[str], *, dir_only: bool = False) -> str | None:
    """Probe a repo-relative JS/TS candidate path with ESM extension remapping, extension probing, and barrel indexes."""
    return next((p for p in _iter_js_ts_probe_candidates(cand, dir_only=dir_only) if p in norm_known), None)


def _probe_js_ts_target_on_disk(
    cand: str,
    eff_root: Path,
    *,
    excluded_dirs: frozenset[str] = frozenset(STANDARD_EXCLUDED_DIRS),
    dir_only: bool = False,
) -> bool:
    """Return True when ``cand`` resolves to an existing repo-contained non-excluded file on disk."""
    for probe in _iter_js_ts_probe_candidates(cand, dir_only=dir_only):
        if any(part in excluded_dirs for part in probe.split("/")[:-1]):
            continue
        fp = eff_root / probe
        if not fp.is_file():
            continue
        with contextlib.suppress(OSError, RuntimeError, ValueError):
            resolved = fp.resolve()
            if resolved.is_relative_to(eff_root) and resolved.is_file():
                rel_parts = resolved.relative_to(eff_root).parts
                if not any(part in excluded_dirs for part in rel_parts[:-1]):
                    return True
    return False


def _iter_ts_root_dirs_candidates(norm_src: str, spec: str, ts_cfg: TsConfig | None) -> list[str]:
    """Expand a relative JS/TS import across sibling ``compilerOptions.rootDirs`` virtual roots."""
    if ts_cfg is None or len(ts_cfg.root_dirs) < 2:
        return []
    matching_roots = [root for root in ts_cfg.root_dirs if not root or norm_src.startswith(f"{root}/")]
    if not matching_roots:
        return []
    src_root = max(matching_roots, key=len)
    rel_in_root = norm_src[len(src_root) + 1 :] if src_root else norm_src
    joined = posixpath.normpath(posixpath.join(posixpath.dirname(rel_in_root), spec))
    if joined == ".." or joined.startswith("../"):
        return []
    rel_target = "" if joined == "." else _norm_rel(joined)
    return list(
        dict.fromkeys(
            posixpath.join(r, rel_target) if (r and rel_target) else (r or rel_target)
            for r in ts_cfg.root_dirs
            if r != src_root
        )
    )


def _is_framework_virtual_relative_import(clean_spec: str) -> bool:
    """Return True for build-time generated relative route types (React Router ``+types/*``, SvelteKit ``$types``)."""
    norm = posixpath.normpath(clean_spec)
    if norm in (".", ".."):
        return False
    parts = norm.split("/")
    return parts[-1] in _SVELTEKIT_RELATIVE_TYPE_FILES or "+types" in parts[:-1]


def _match_ts_paths_rule(
    ts_cfg: TsConfig,
    imp: str,
    *,
    allow_catch_all: bool = True,
) -> tuple[tuple[str, ...], str] | None:
    """Match ``imp`` against ``ts_cfg`` ``paths`` rules (exact match first, then longest wildcard prefix)."""
    if (exact := ts_cfg.exact_paths.get(imp)) is not None:
        return exact, ""
    for rule in ts_cfg.wildcard_paths:
        if not allow_catch_all and not rule.prefix and not rule.suffix:
            continue
        min_len = len(rule.prefix) + len(rule.suffix)
        if len(imp) >= min_len and imp.startswith(rule.prefix) and (not rule.suffix or imp.endswith(rule.suffix)):
            end_idx = len(imp) - len(rule.suffix) if rule.suffix else len(imp)
            return rule.targets, imp[len(rule.prefix) : end_idx]
    return None


def _resolves_js_ts_import_on_disk(norm_src: str, imp: str, eff_root: Path | None, ts_cfg: TsConfig | None) -> bool:
    """Return True when a relative or tsconfig-mapped JS/TS import targets an existing repo-contained file on disk."""
    if eff_root is None or not (spec := _strip_js_ts_spec_query_hash(imp)):
        return False
    dir_only = _is_dir_only_js_ts_spec(spec)
    if spec in (".", "..") or spec.startswith(("./", "../")):
        joined = posixpath.normpath(posixpath.join(posixpath.dirname(norm_src), spec))
        if (
            joined != ".."
            and not joined.startswith("../")
            and _probe_js_ts_target_on_disk("" if joined == "." else _norm_rel(joined), eff_root, dir_only=dir_only)
        ):
            return True
        return any(
            _probe_js_ts_target_on_disk(rc, eff_root, excluded_dirs=_HARD_EXCLUDED_DISK_DIRS, dir_only=dir_only)
            for rc in _iter_ts_root_dirs_candidates(norm_src, spec, ts_cfg)
        )
    if ts_cfg is not None:
        if (matched := _match_ts_paths_rule(ts_cfg, spec)) is not None and any(
            _probe_js_ts_target_on_disk(t.replace("*", matched[1], 1) if "*" in t else t, eff_root, dir_only=dir_only)
            for t in matched[0]
        ):
            return True
        if ts_cfg.base_url is not None and not spec.startswith("/"):
            return _probe_js_ts_target_on_disk(
                posixpath.join(ts_cfg.base_url, spec) if ts_cfg.base_url else spec, eff_root, dir_only=dir_only
            )
    return False
