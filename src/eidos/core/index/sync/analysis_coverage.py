"""Unified polyglot analysis coverage telemetry for drift and governance health (CMP-INCREMENTAL-SYNC-ENGINE)."""

from __future__ import annotations

import contextlib
import os
import posixpath
import sqlite3
import subprocess
from collections import Counter
from collections.abc import Mapping, Sequence
from itertools import takewhile
from pathlib import Path
from typing import Any

from eidos.core.index.ast.iac import _EXCLUDED_CONFIG_FILENAMES, IAC_CONFIG_EXTS, YAML_CONFIG_EXTS
from eidos.core.index.ast.preprocess import AST_LANGUAGE_MAP
from eidos.core.index.graph.storage import is_active_entity_status, parse_json_dict, resolve_repo_root_from_conn
from eidos.core.index.languages.base import ImportKind
from eidos.core.index.languages.registry import (
    get_language_adapter,
    get_language_adapter_by_name,
    summarize_language_capabilities,
)
from eidos.core.index.sync import polyglot_imports as _poly
from eidos.core.workspace import project as _proj
from eidos.core.workspace.config import EidosConfig, _is_symlink_or_junction, load_repo_config_with_errors

_IGNORED_EXTS: frozenset[str] = frozenset(
    {".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".ico", ".bmp", ".svg", ".pdf", ".md", ".rst"}
) | frozenset({".woff", ".woff2", ".ttf", ".eot", ".otf", ".mp4", ".webm", ".mp3", ".wav", ".ogg"})
_IGNORED_NAMES: frozenset[str] = frozenset(
    {".gitkeep", ".ds_store", ".gitignore", ".gitattributes", ".editorconfig", ".env.example", "bun.lock", "bun.lockb"}
)
_AST_EXTS: frozenset[str] = frozenset(AST_LANGUAGE_MAP.keys()) | IAC_CONFIG_EXTS
_SKIP_KINDS: frozenset[ImportKind] = frozenset(
    {ImportKind.STDLIB, ImportKind.EXTERNAL, ImportKind.VIRTUAL, ImportKind.UNKNOWN}
)
_JVM_TLDS: frozenset[str] = frozenset({"com", "org", "net", "io", "dev", "app", "edu", "gov", "me", "co"}) | frozenset(
    {"uk", "de", "fr", "jp", "au", "ca", "ch", "nl", "se", "ai"}
)
_JVM_SHARED_UMBRELLA_ROOTS: frozenset[str] = frozenset(
    {
        "org.apache",
        "com.google",
        "io.github",
        "io.gitlab",
        "com.github",
        "org.springframework",
        "org.eclipse",
        "org.jetbrains",
        "io.netty",
        "io.grpc",
        "com.fasterxml",
        "org.junit",
        "org.slf4j",
        "com.amazonaws",
        "software.amazon",
        "com.microsoft",
        "com.azure",
        "org.codehaus",
        "net.sf",
        "org.jboss",
        "org.hibernate",
        "io.quarkus",
        "io.micronaut",
        "org.gradle",
    }
)
_JVM_HOSTING_UMBRELLA_ROOTS: frozenset[str] = frozenset({"io.github", "io.gitlab", "com.github"})
_DOTNET_SHARED_UMBRELLA_ROOTS: frozenset[str] = frozenset(
    {
        "microsoft",
        "azure",
        "google",
        "amazon",
        "aws",
        "system",
        "apache",
        "newtonsoft",
        "serilog",
        "nunit",
        "xunit",
        "moq",
        "grpc",
        "opentelemetry",
    }
)


def empty_analysis_coverage() -> dict[str, Any]:
    """Return an empty, deterministic JSON-serializable ``analysis_coverage`` telemetry payload."""
    return {
        "language_capability_tiers": summarize_language_capabilities(()),
        "unanalyzed_owned_files": {"count": 0, "by_extension": {}, "sample_files": []},
        "unresolved_local_imports_by_lang": {},
    }


def _norm(path: str) -> str:
    return _proj.normalize_rel_path(path, strip_leading_slash=False, strip_trailing_slash=True)


def _gitignored_paths(repo_root: Path, rel_paths: Sequence[str]) -> set[str]:
    if not rel_paths or _proj.find_git_root(repo_root) is None:
        return set()
    with contextlib.suppress(OSError):
        cmd = ["git", "check-ignore", "--stdin", "-z"]
        inp = "\0".join(p.replace("\\", "/") for p in rel_paths)
        res = subprocess.run(
            cmd,
            cwd=repo_root,
            input=inp,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if res.returncode in (0, 1) and res.stdout:
            return {item.replace("\\", "/") for item in res.stdout.split("\0") if item}
    return set()


def _extract_owned_patterns(conn: sqlite3.Connection | None) -> list[str]:
    if conn is None:
        return []
    with contextlib.suppress(sqlite3.OperationalError):
        q = "SELECT status, data_json FROM entities WHERE type IN ('tech/container', 'tech/component') ORDER BY id ASC;"
        return list(
            dict.fromkeys(
                clean
                for row in conn.execute(q).fetchall()
                if is_active_entity_status(row["status"])
                for raw in _proj.extract_entity_paths(parse_json_dict(row["data_json"]))
                for exp in _proj.expand_brace_globs(raw)
                if (clean := str(exp).strip())
            )
        )
    return []


def _is_unanalyzed_file(rel: str, eidos_parts: list[str], rf: _proj.RepoFileFilter, indexed: set[str]) -> bool:
    p = Path(rel)
    parts = [s.lower() for s in p.parts]
    if not parts or any(s in _proj.STANDARD_EXCLUDED_DIRS for s in parts[:-1]):
        return False
    if (
        (eidos_parts and parts[: len(eidos_parts)] == eidos_parts)
        or rf.is_excluded(rel)
        or rf.is_under_nested_subproject(rel)
    ):
        return False
    name, ext = p.name.lower(), p.suffix.lower()
    if name in _IGNORED_NAMES or name in _EXCLUDED_CONFIG_FILENAMES or ext in _IGNORED_EXTS or ext in _AST_EXTS:
        return False
    return not (ext in YAML_CONFIG_EXTS and rel in indexed)


def _discover_owned_files(
    conn: sqlite3.Connection | None,
    root: Path,
    pats: Sequence[str],
    eidos_parts: list[str],
    rf: _proj.RepoFileFilter,
    need_code: bool,
    need_unana: bool,
) -> tuple[list[str], list[str], set[str]]:
    indexed: list[str] = []
    if conn is not None:
        with contextlib.suppress(sqlite3.OperationalError):
            q = "SELECT rel_path FROM indexed_files WHERE doc_type = 'code/source' ORDER BY rel_path ASC;"
            for (raw_p,) in conn.execute(q).fetchall():
                np = _norm(str(raw_p or ""))
                if np and not rf.is_excluded(np) and not rf.is_under_nested_subproject(np):
                    indexed.append(np)
    idx_set = set(indexed)
    owned_code: list[str] = []
    if need_code and indexed and pats:
        code_only = [p for p in indexed if Path(p).suffix.lower() in (_AST_EXTS | YAML_CONFIG_EXTS)]
        exc = _gitignored_paths(root, code_only) | rf.excluded_paths(
            code_only, include_generated=True, include_nested=True
        )
        owned_code = sorted(
            p for p in code_only if p not in exc and any(_proj.match_path_pattern(p, pt) > 0 for pt in pats)
        )
    if not need_unana or not pats or not root.is_dir():
        return owned_code, [], idx_set

    scan_dirs: list[Path] = []
    explicit_files: list[Path] = []
    seen_t: set[str] = set()
    for pat in pats:
        clean = str(pat).strip().strip("\"'").replace("\\", "/").lstrip("./").rstrip("/")
        segs = list(
            takewhile(lambda s: not any(c in s for c in "*?["), (s for s in clean.split("/") if s and s != "."))
        )
        tgt = root / "/".join(segs) if segs else root
        res = None if _is_symlink_or_junction(tgt) else _proj._safe_resolve_or_none(tgt)
        if res is None or not res.is_relative_to(root) or (k := res.as_posix()) in seen_t:
            continue
        seen_t.add(k)
        (explicit_files if res.is_file() else scan_dirs).append(res) if (res.is_file() or res.is_dir()) else None

    cands: list[str] = []
    seen: set[str] = set()

    def _add(fp: Path) -> None:
        res = None if fp.is_symlink() else _proj._safe_resolve_or_none(fp)
        if res is None or not res.is_relative_to(root) or not res.is_file():
            return
        rel = _norm(res.relative_to(root).as_posix())
        if (
            rel
            and rel not in seen
            and _is_unanalyzed_file(rel, eidos_parts, rf, idx_set)
            and any(_proj.match_path_pattern(rel, pt) > 0 for pt in pats)
        ):
            seen.add(rel)
            cands.append(rel)

    for fp in explicit_files:
        _add(fp)
    visited: set[str] = set()
    for base in scan_dirs:
        for dp, dnames, fnames in os.walk(base, followlinks=False):
            cur = Path(dp)
            if cur.as_posix() in visited:
                dnames[:] = []
                continue
            visited.add(cur.as_posix())
            kept: list[str] = []
            for d in sorted(dnames):
                ch = cur / d
                skip = d in _proj.STANDARD_EXCLUDED_DIRS or d.startswith(".") or _is_symlink_or_junction(ch)
                if skip or _proj.is_dotnet_bin_dir(ch) or rf.is_submodule_dir(ch):
                    continue
                rc = _proj._safe_resolve_or_none(ch)
                if rc is None or not rc.is_relative_to(root):
                    continue
                rd = _norm(rc.relative_to(root).as_posix())
                is_ed = bool(eidos_parts and [s.lower() for s in Path(rd).parts][: len(eidos_parts)] == eidos_parts)
                if not is_ed and not rf.is_under_nested_subproject(rd):
                    kept.append(d)
            dnames[:] = kept
            for fn in sorted(fnames):
                _add(cur / fn)

    if not cands:
        return owned_code, [], idx_set
    exc_u = _gitignored_paths(root, cands) | rf.excluded_paths(
        cands, include_generated=True, include_nested=True, include_submodules=True
    )
    return owned_code, sorted(p for p in cands if p not in exc_u), idx_set


def _contained(root: Path | None, rel: str, *, allow_empty: bool = False) -> Path | None:
    norm = _norm(rel) if root is not None else ""
    if root is None or (not norm and not allow_empty) or norm == ".." or norm.startswith("../"):
        return None
    if norm and any(s in _proj.STANDARD_EXCLUDED_DIRS for s in norm.split("/")):
        return None
    res = _proj._safe_resolve_or_none((root / norm) if norm else root)
    if res is None or not res.is_relative_to(root):
        return None
    return None if any(s in _proj.STANDARD_EXCLUDED_DIRS for s in res.relative_to(root).parts) else res


def _exists_file(root: Path | None, rel: str) -> bool:
    return (p := _contained(root, rel)) is not None and p.is_file()


def _exists_dir_ext(root: Path | None, rel_dir: str, ext: str) -> bool:
    if (dp := _contained(root, rel_dir, allow_empty=True)) is None or not dp.is_dir():
        return False
    with contextlib.suppress(OSError):
        return any(e.is_file() and e.name.lower().endswith(ext) for e in dp.iterdir())
    return False


def _load_defined_symbols(conn: sqlite3.Connection) -> dict[str, set[str]]:
    defined: dict[str, set[str]] = {}
    with contextlib.suppress(sqlite3.OperationalError):
        q = "SELECT file_path, symbol, kind FROM code_symbols WHERE is_test = 0 AND is_primary = 1;"
        for r in conn.execute(q).fetchall():
            fp, sym, kind = _norm(str(r["file_path"] or "")), str(r["symbol"] or "").strip(), str(r["kind"] or "")
            if not fp or not sym:
                continue
            bucket = defined.setdefault(fp, set())
            if kind != "import":
                bucket.add(sym)
                bucket.update(sym.rsplit(sep, 1)[-1] for sep in (".", "::", "\\") if sep in sym)
            elif (bn := posixpath.basename(fp)) in ("lib.rs", "mod.rs", "main.rs", "__init__.py") and (
                leaf := sym.rsplit("." if bn == "__init__.py" else "::", 1)[-1].strip()
            ) not in ("", "*"):
                bucket.add(leaf)
    return defined


def _resolve_target(ctx: _poly.PolyglotImportContext, root: Path | None, src: str, imp: str) -> list[str]:
    opts: dict[str, Any] = {"repo_root": root, "go_modules": ctx.go_modules, "go_files_by_dir": ctx.go_files_by_dir}
    opts.update({"rust_crates": ctx.rust_crates, "php_context": ctx.php_context, "_known_normalized": True})
    return _poly.resolve_import_target_files(src, imp, ctx.known_files, ctx.module_to_file, **opts)


def _check_python(
    src: str,
    imp: str,
    kind: ImportKind,
    ctx: _poly.PolyglotImportContext,
    root: Path | None,
    py_roots: frozenset[str],
    file_imps: set[str],
    defined: Mapping[str, set[str]] | None = None,
) -> str | None:
    if kind == ImportKind.PACKAGE and imp.split(".", 1)[0] not in py_roots:
        return None
    if kind == ImportKind.RELATIVE:
        lvl = len(imp) - len(imp.lstrip("."))
        rem, dots = imp[lvl:], imp[:lvl]
        if "." in rem:
            par = dots + rem.rsplit(".", 1)[0]
            if par in file_imps and _resolve_target(ctx, root, src, par):
                return None
        elif (
            rem
            and dots in file_imps
            and defined
            and any(rem in defined.get(h, ()) for h in _resolve_target(ctx, root, src, dots))
        ):
            return None
        parts = src.split("/")[:-1]
        if lvl - 1 <= len(parts):
            base = "/".join(parts[: len(parts) - (lvl - 1)])
            cand = f"{base}/{rem.replace('.', '/')}".strip("/") if rem else base
            probes = (f"{cand}.py", f"{cand}.pyi", f"{cand}/__init__.py") if cand else ("__init__.py",)
            if (
                any(_exists_file(root, c) for c in probes)
                or _exists_dir_ext(root, cand, ".py")
                or _exists_dir_ext(root, cand, ".pyi")
            ):
                return None
            if cand and any(kf.startswith(f"{cand}/") and kf.endswith((".py", ".pyi")) for kf in ctx.known_files):
                return None
        return dots
    if "." in imp and (par := imp.rsplit(".", 1)[0]) in file_imps and _resolve_target(ctx, root, src, par):
        return None
    rm = imp.replace(".", "/")
    for b in (rm, f"src/{rm}"):
        if any(_exists_file(root, f"{b}{s}") for s in (".py", ".pyi", "/__init__.py")) or _exists_dir_ext(
            root, b, ".py"
        ):
            return None
    return f"{imp.split('.', 1)[0]}."


def _check_rust(
    src: str,
    imp: str,
    kind: ImportKind,
    ctx: _poly.PolyglotImportContext,
    root: Path | None,
    defined: Mapping[str, set[str]],
) -> str | None:
    segs = [s for s in imp.strip().lstrip(":").split("::") if s and s != "*"]
    if not segs or (kind == ImportKind.PACKAGE and segs[0] not in ctx.rust_crates):
        return None
    rseg, bname, sdir = segs[0], posixpath.basename(src), posixpath.dirname(src)
    is_root = bname in ("lib.rs", "main.rs", "mod.rs")
    croot = _poly._rust_crate_root_for(src, ctx.known_files)
    allow_lib, allow_main, allow_syms = bname != "main.rs", bname != "lib.rs", True
    if rseg == "crate":
        bdir, rsegs = croot, segs[1:]
    elif rseg == "self":
        bdir, rsegs = (sdir if is_root else posixpath.splitext(src)[0]), segs[1:]
    elif rseg == "super":
        nsup = next((i for i, s in enumerate(segs) if s != "super"), len(segs))
        ups = nsup if is_root else (nsup - 1)
        parts = [p for p in sdir.split("/") if p]
        if len(parts) - ups < len([p for p in croot.split("/") if p]):
            return "super::"
        bdir, rsegs = "/".join(parts[: len(parts) - ups]), segs[nsup:]
    else:
        bdir, rsegs, allow_lib, allow_main = ctx.rust_crates[rseg], segs[1:], True, False
    for k in range(len(rsegs), 0, -1):
        cb = f"{bdir}/{'/'.join(rsegs[:k])}".strip("/") if bdir else "/".join(rsegs[:k])
        if any(c in ctx.known_files or _exists_file(root, c) for c in (f"{cb}.rs", f"{cb}/mod.rs")):
            return None
    rfiles = [
        f"{bdir}/mod.rs" if bdir else "mod.rs",
        *([f"{bdir}.rs"] if bdir else []),
        *([f"{bdir}/lib.rs" if bdir else "lib.rs"] if allow_lib else []),
        *([f"{bdir}/main.rs" if bdir else "main.rs"] if allow_main else []),
    ]
    existing = [rf for rf in rfiles if rf in ctx.known_files or _exists_file(root, rf)]
    if (not rsegs and existing) or (allow_syms and rsegs and any(rsegs[0] in defined.get(rf, ()) for rf in existing)):
        return None
    return f"{rseg}::"


def _check_php(
    src: str, imp: str, kind: ImportKind, ctx: _poly.PolyglotImportContext, root: Path | None, php_roots: frozenset[str]
) -> str | None:
    pctx, spec = (ctx.php_context or {}), imp.strip().strip("'\"")
    if kind == ImportKind.RELATIVE:
        ref = spec.replace("\\", "/")
        ref = ("." + ref[7:].lstrip()) if ref.startswith("__DIR__") else ref
        joined = _norm(posixpath.normpath(posixpath.join(posixpath.dirname(src), ref)))
        if "vendor" in joined.split("/") or _exists_file(root, joined) or _exists_file(root, ref):
            return None
        for pfx in ("../", "./", "__DIR__"):
            if spec.startswith(pfx):
                return pfx
        return ".php"
    clean = spec.lstrip("\\")
    decls: dict[str, set[str]] = pctx.get("declarations") or {}
    if clean.lower() in decls or any(d.startswith(f"{clean.lower()}\\") for d in decls):
        return None
    if matched := [m for m in (pctx.get("mappings") or []) if clean.startswith(m[0])]:
        for pref, bpath, std, mdir in matched:
            tail = clean[len(pref) :] if std == "psr-4" else clean
            if not tail:
                return None
            if std == "psr-0":
                ns_part, sep, cls_part = tail.rpartition("\\")
                rdir = (
                    f"{ns_part.replace(chr(92), '/')}/{cls_part.replace('_', '/')}"
                    if sep
                    else cls_part.replace("_", "/")
                )
            else:
                rdir = tail.replace("\\", "/")
            cands = (
                posixpath.join(bpath, f"{rdir}.php") if bpath else f"{rdir}.php",
                posixpath.join(bpath, rdir) if bpath else rdir,
            )
            for cand in cands:
                rc = _proj._safe_resolve_or_none(mdir / cand)
                if root is not None and rc is not None and rc.is_relative_to(root) and (rc.is_file() or rc.is_dir()):
                    return None
        if non_empty := [m for m in matched if m[0]]:
            return non_empty[0][0]
    first = clean.split("\\", 1)[0]
    return f"{first}\\" if first.lower() in php_roots else None


def _check_ns(
    src: str, imp: str, ctx: _poly.PolyglotImportContext, prefixes: frozenset[str], defined: Mapping[str, set[str]]
) -> str | None:
    if not prefixes:
        return None
    probe = imp.strip()
    for pfx in ("global::", "static "):
        if probe.startswith(pfx):
            probe = probe[len(pfx) :].strip()
    is_wc = probe.endswith(".*")
    probe = probe[:-2].strip() if is_wc else probe
    mpref = next((p for p in sorted(prefixes, key=len, reverse=True) if probe == p or probe.startswith(f"{p}.")), None)
    if not probe or mpref is None or probe in ctx.ns_to_files:
        return None
    if any(ns.startswith(f"{probe}.") for ns in ctx.ns_to_files):
        return None
    if "." in probe:
        parts = probe.split(".")
        for i in range(len(parts) - 1, 0, -1):
            cns = ".".join(parts[:i])
            if cns in ctx.ns_to_files and any(
                parts[i] in defined.get(fp, ()) or posixpath.splitext(posixpath.basename(fp))[0] == parts[i]
                for fp in ctx.ns_to_files[cns]
            ):
                return None
    return None if _resolve_target(ctx, ctx.repo_root, src, probe) else f"{mpref}."


def _derive_local_ns_prefixes(
    ns_to_files: Mapping[str, set[str]],
    lang: str,
    exts: tuple[str, ...],
) -> frozenset[str]:
    """Derive local namespace prefixes via longest common prefix per root bucket without colliding with shared umbrellas."""
    buckets: dict[tuple[str, ...], list[list[str]]] = {}
    for ns, files in ns_to_files.items():
        if not any(f.endswith(exts) for f in files):
            continue
        segs = [s for s in ns.split(".") if s]
        if not segs:
            continue
        if lang == "jvm":
            if len(segs) >= 2 and segs[0].lower() in _JVM_TLDS:
                root2 = f"{segs[0].lower()}.{segs[1].lower()}"
                if root2 in _JVM_SHARED_UMBRELLA_ROOTS:
                    if len(segs) < 3:
                        continue
                    depth = 4 if (root2 in _JVM_HOSTING_UMBRELLA_ROOTS and len(segs) >= 4) else 3
                    bkey = tuple(s.lower() for s in segs[:depth])
                else:
                    bkey = (segs[0].lower(), segs[1].lower())
            else:
                bkey = (segs[0].lower(),)
        else:
            if segs[0].lower() in _DOTNET_SHARED_UMBRELLA_ROOTS:
                if len(segs) < 2:
                    continue
                bkey = (segs[0].lower(), segs[1].lower())
            else:
                bkey = (segs[0].lower(),)
        buckets.setdefault(bkey, []).append(segs)

    prefixes: set[str] = set()
    for group in buckets.values():
        lcp = list(group[0])
        for segs in group[1:]:
            common = 0
            for a, b in zip(lcp, segs, strict=False):
                if a != b:
                    break
                common += 1
            lcp = lcp[:common]
        if lcp:
            prefixes.add(".".join(lcp))
    return frozenset(prefixes)


def _check_non_js_import(
    lang: str,
    src: str,
    imp: str,
    kind: ImportKind,
    ctx: _poly.PolyglotImportContext,
    root: Path | None,
    defined: Mapping[str, set[str]],
    roots: tuple[frozenset[str], frozenset[str], Mapping[str, frozenset[str]], Mapping[str, set[str]]],
) -> str | None:
    if kind in _SKIP_KINDS or (lang != "rust" and _resolve_target(ctx, root, src, imp)):
        return None
    py_roots, php_roots, ns_pfxs, by_file = roots
    if lang == "python":
        return _check_python(src, imp, kind, ctx, root, py_roots, by_file.get(src, set()), defined)
    if lang == "go":
        clean, sdir = imp.strip().strip('"`').rstrip("/"), posixpath.dirname(src)
        if clean != imp and _resolve_target(ctx, root, src, clean):
            return None
        if kind == ImportKind.RELATIVE:
            tdir = _norm(posixpath.normpath(posixpath.join(sdir, clean)))
            return (
                None
                if (tdir == sdir or _exists_dir_ext(root, tdir, ".go"))
                else ("../" if clean.startswith("../") else "./")
            )
        for mod_dir, mod_path in ctx.go_modules:
            if clean == mod_path or clean.startswith(f"{mod_path}/"):
                tdir = (
                    f"{mod_dir}/{clean[len(mod_path) :].lstrip('/')}".strip("/")
                    if mod_dir
                    else clean[len(mod_path) :].lstrip("/")
                )
                return None if (tdir == sdir or _exists_dir_ext(root, tdir, ".go")) else f"{mod_path}/"
        return None
    if lang == "rust":
        return _check_rust(src, imp, kind, ctx, root, defined)
    if lang == "php":
        return _check_php(src, imp, kind, ctx, root, php_roots)
    if lang in ("dotnet", "jvm"):
        return _check_ns(src, imp, ctx, ns_pfxs[lang], defined)
    if lang == "ruby" and kind == ImportKind.RELATIVE:
        clean = imp.strip().strip("'\"")
        clean = f"./{clean[17:].lstrip('/')}" if clean.startswith("require_relative:") else clean
        joined = _norm(posixpath.normpath(posixpath.join(posixpath.dirname(src), clean)))
        return (
            None
            if (_exists_file(root, joined) or _exists_file(root, f"{joined}.rb"))
            else ("../" if clean.startswith("../") else "./")
        )
    return None


def _collect_unresolved_by_lang(
    root: Path | None, conn: sqlite3.Connection | None, eidos: Path, cfg: EidosConfig, cap: int
) -> dict[str, dict[str, Any]]:
    if conn is None:
        return {}
    rows: list[tuple[str, str, int]] = []
    with contextlib.suppress(sqlite3.OperationalError):
        q = "SELECT file_path, symbol, line_start FROM code_symbols WHERE kind = 'import' AND is_primary = 1 AND is_test = 0 ORDER BY file_path, line_start, symbol;"
        rows = [
            (fp, sym, max(1, int(r["line_start"] or 1)))
            for r in conn.execute(q).fetchall()
            if (fp := _norm(str(r["file_path"] or ""))) and (sym := str(r["symbol"] or "").strip())
        ]
    if not rows:
        return {}

    ctx = _poly.build_polyglot_import_context(conn, repo_root=root, repo_config=cfg)
    defined = _load_defined_symbols(conn)
    by_lang: dict[str, list[tuple[str, str, int]]] = {}
    by_file: dict[str, set[str]] = {}
    for fp, sym, ln in rows:
        if (ad := get_language_adapter(fp)) is not None:
            by_lang.setdefault(ad.name, []).append((fp, sym, ln))
            by_file.setdefault(fp, set()).add(sym)

    out: dict[str, dict[str, Any]] = {}
    js_ad = get_language_adapter_by_name("js_ts")
    if "js_ts" in by_lang and js_ad is not None and js_ad.capabilities.unresolved_import_diagnostics:
        js = _poly.collect_unresolved_js_ts_imports(
            root, conn=conn, eidos_dir=eidos, repo_config=cfg, poly_ctx=ctx, max_samples=cap
        )
        ju = int(getattr(js, "unresolved_count", 0) or 0)
        jt = int(getattr(js, "total_js_ts_imports", 0) or 0) or max(len(by_lang["js_ts"]), ju)
        if jt > 0:
            out["js_ts"] = {
                "total_imports": jt,
                "unresolved_count": ju,
                "sample_prefixes": list(getattr(js, "sample_prefixes", ()) or ())[:cap],
                "sample_locations": list(getattr(js, "sample_locations", ()) or ())[:cap],
            }

    py_roots = frozenset(m.split(".", 1)[0] for m, f in ctx.module_to_file.items() if f.endswith(".py"))
    php_roots = frozenset(d.split("\\", 1)[0].lower() for d in ((ctx.php_context or {}).get("declarations") or {}) if d)
    ns_pfxs = {
        lang: _derive_local_ns_prefixes(ctx.ns_to_files, lang, exts)
        for lang, exts in (("dotnet", (".cs",)), ("jvm", (".java", ".kt", ".kts")))
    }
    roots_bundle = (py_roots, php_roots, ns_pfxs, by_file)

    for lang in sorted(k for k in by_lang if k != "js_ts"):
        if (ad := get_language_adapter_by_name(lang)) is None or not ad.capabilities.unresolved_import_diagnostics:
            continue
        unres, pcounts, locs, seen_locs = 0, Counter(), [], set()
        for src, imp, ln in by_lang[lang]:
            kind = ad.classify_import_specifier(imp, source_rel_path=src)
            pref = _check_non_js_import(lang, src, imp, kind, ctx, root, defined, roots_bundle)
            if pref is not None:
                unres += 1
                pcounts[pref] += 1
                if (loc := f"{src}:{ln} -> {imp}") not in seen_locs and len(locs) < cap:
                    seen_locs.add(loc)
                    locs.append(loc)
        pfxs = [p for p, _ in sorted(pcounts.items(), key=lambda kv: (-kv[1], kv[0]))[:cap]]
        out[lang] = {
            "total_imports": len(by_lang[lang]),
            "unresolved_count": unres,
            "sample_prefixes": pfxs,
            "sample_locations": locs,
        }
    return dict(sorted(out.items()))


def collect_analysis_coverage(
    repo_root: Path,
    *,
    conn: sqlite3.Connection | None = None,
    eidos_dir: Path | None = None,
    repo_config: EidosConfig | None = None,
    owned_files: Sequence[str] | None = None,
    unanalyzed_files: Sequence[str] | None = None,
    max_samples: int = 10,
    git_repo_root: Path | None = None,
    source_ref: str | None = None,
) -> dict[str, Any]:
    """Collect unified, deterministic polyglot analysis coverage telemetry for ``drift`` and ``index health``."""
    root = _proj._safe_resolve_or_none(Path(repo_root)) or Path(repo_root)
    raw_ed = Path(eidos_dir) if eidos_dir is not None else root / "eidos"
    ed = _proj._safe_resolve_or_none(raw_ed) or raw_ed
    cfg = repo_config if repo_config is not None else load_repo_config_with_errors(eidos_dir=ed, repo_root=root)[0]
    eff_conn = conn
    if eff_conn is None and (ed / ".cache" / "index.db").is_file():
        from eidos.core.index.graph.graph_index import get_architectural_index

        eff_conn = get_architectural_index(repo_root=root, eidos_dir=ed)._get_connection()
    if eff_conn is not None and (croot := resolve_repo_root_from_conn(eff_conn, fallback=root)) is not None:
        root = croot
    try:
        ed_parts = [s.lower() for s in Path(ed.relative_to(root).as_posix().strip("/")).parts if s not in ("", ".")]
    except ValueError:
        ed_parts = [ed.name.lower()] if ed.name else ["eidos"]

    cap = max(1, int(max_samples))
    rf = _proj.RepoFileFilter.for_repo(
        root, eidos_dir=ed, git_repo_root=git_repo_root, source_ref=source_ref, repo_config=cfg
    )
    need_disc = owned_files is None or unanalyzed_files is None
    pats = _extract_owned_patterns(eff_conn) if owned_files is None else []
    owned_code, disc_unana, idx_set = (
        _discover_owned_files(
            eff_conn,
            root,
            pats,
            ed_parts,
            rf,
            owned_files is None,
            owned_files is None and unanalyzed_files is None,
        )
        if need_disc
        else ([], [], set())
    )
    if unanalyzed_files is not None:
        unana = sorted({_norm(str(f)) for f in unanalyzed_files if f and _norm(str(f))})
    elif owned_files is not None:
        unana = sorted(
            {np for f in owned_files if (np := _norm(str(f))) and _is_unanalyzed_file(np, ed_parts, rf, idx_set)}
        )
    elif pats:
        unana = disc_unana
    else:
        unana = []
    owned = (
        sorted({_norm(str(f)) for f in owned_files if f and _norm(str(f))})
        if owned_files is not None
        else sorted(set(owned_code) | set(unana))
    )
    by_ext = dict(sorted(Counter(Path(fp).suffix.lower() or "<none>" for fp in unana).items()))
    return {
        "language_capability_tiers": summarize_language_capabilities(owned, unanalyzed_paths=unana),
        "unanalyzed_owned_files": {"count": len(unana), "by_extension": by_ext, "sample_files": unana[:cap]},
        "unresolved_local_imports_by_lang": _collect_unresolved_by_lang(root, eff_conn, ed, cfg, cap),
    }
