"""Code ownership resolution, AST symbol persistence, and polyglot import graph derivation (CMP-INCREMENTAL-SYNC-ENGINE)."""

from __future__ import annotations

import contextlib
import hashlib
import os
import posixpath
import re
import sqlite3
import tomllib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import orjson

from eidos.core.index.ast.indexer import AstGrepIndexer
from eidos.core.index.ast.preprocess import CodeSymbol
from eidos.core.index.graph.storage import (
    _resolve_conn_db_path,
    build_spec_path_resolver,
    is_active_entity_status,
    iter_sqlite_chunks,
    json_dumps,
    parse_json_dict,
    resolve_repo_root_from_conn,
    upsert_edge,
)
from eidos.core.index.http.linker import _derive_http_request_edges
from eidos.core.workspace.config import _is_symlink_or_junction, load_repo_config_with_errors
from eidos.core.workspace.project import (
    STANDARD_EXCLUDED_DIRS,
    _is_test_dir_segment,
    discover_nested_subproject_roots,
    expand_brace_globs,
    extract_entity_paths,
    is_dotnet_bin_dir,
    is_excluded_by_config,
    is_polyglot_test_file,
    match_path_pattern,
    matches_owned_paths,
    normalize_rel_path,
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
    }
)
_KNOWN_FILE_EXTS = _CODE_EXTS | _GOVERNED_NON_CODE_EXTS
_NAMESPACE_EXTS: tuple[str, ...] = (".cs", ".java", ".kt", ".kts")
_FILE_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{3,}")

_json_dumps = json_dumps


def _normalize_rel_path(path: str) -> str:
    return normalize_rel_path(path, strip_leading_slash=False, strip_trailing_slash=True)


def _upsert_file_tokens_fts(conn: sqlite3.Connection, rel_path: str, doc_type: str, text: str) -> None:
    """Replace the FTS5 token row for ``rel_path`` with deduplicated identifier/entity tokens."""
    conn.execute("DELETE FROM file_tokens_fts WHERE rel_path = ?;", (rel_path,))
    if not text:
        return
    unique_tokens = dict.fromkeys(_FILE_TOKEN_RE.findall(text.lower()))
    if unique_tokens:
        conn.execute(
            "INSERT INTO file_tokens_fts (rel_path, doc_type, tokens) VALUES (?, ?, ?);",
            (rel_path, doc_type, " ".join(unique_tokens)),
        )


class _CodeOwnershipResolver:
    """Deterministic, spec-order-independent attribution of source files to owning components/containers.

    Built once per sync from the persisted specification state, so every file resolves identically no matter
    which spec was processed first. Precedence (DLT-2026-034, DLT-2026-112):

    1. exact literal ``source_path`` declared by a ``tech/component`` (lowest component id wins; every other declaring
       entity is kept as a secondary owner, see ``owners()``);
    2. highest-scoring ``owned_path`` pattern (``match_path_pattern``), prioritizing ``tech/component`` over ``tech/container``;
    3. longest ``package_path`` prefix (path-boundary aware) across all entries of all components and containers.
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._active_component_sources: dict[str, str] = {}
        self._active_component_patterns: list[tuple[str, str]] = []
        self._active_owned: list[tuple[str, str]] = []
        self._active_packages: list[tuple[str, str]] = []
        self._active_declared_by: dict[str, set[str]] = {}

        self._inactive_component_sources: dict[str, str] = {}
        self._inactive_component_patterns: list[tuple[str, str]] = []
        self._inactive_owned: list[tuple[str, str]] = []
        self._inactive_packages: list[tuple[str, str]] = []
        self._inactive_declared_by: dict[str, set[str]] = {}

        self._declared_by: dict[str, set[str]] = {}
        for row in conn.execute(
            """
            SELECT id, status, data_json FROM entities
            WHERE type = 'tech/component'
            ORDER BY
                CASE WHEN LOWER(COALESCE(status, 'active')) IN ('deprecated', 'archived', 'rejected', 'superseded', 'retired') THEN 1 ELSE 0 END,
                id;
            """
        ):
            fm = parse_json_dict(row["data_json"])
            if not fm:
                continue
            is_active = is_active_entity_status(row["status"]) and is_active_entity_status(fm.get("status"))
            comp_sources = self._active_component_sources if is_active else self._inactive_component_sources
            comp_patterns = self._active_component_patterns if is_active else self._inactive_component_patterns
            declared_tier = self._active_declared_by if is_active else self._inactive_declared_by
            raw = fm.get("source_path")
            paths = raw if isinstance(raw, list) else ([raw] if raw else [])
            cid = str(row["id"] or "")
            for raw_sp in paths:
                for sp in expand_brace_globs(str(raw_sp)):
                    norm = _normalize_rel_path(str(sp))
                    if not norm:
                        continue
                    has_star_q = any(ch in norm for ch in "*?")
                    if has_star_q:
                        if cid:
                            comp_patterns.append((norm, cid))
                        continue
                    has_bracket = "[" in norm
                    last_seg = norm.rsplit("/", 1)[-1]
                    seg_ext = posixpath.splitext(last_seg)[1].lower()
                    if cid and (has_bracket or not seg_ext or seg_ext not in _KNOWN_FILE_EXTS):
                        comp_patterns.append((norm, cid))
                    if seg_ext:
                        comp_sources.setdefault(norm, cid)
                        declared_tier.setdefault(norm, set()).add(cid)
                        self._declared_by.setdefault(norm, set()).add(cid)

        raw_owned: list[tuple[str, str, Any]] = [
            (r["symbol"], r["entity_id"], r["status"])
            for r in conn.execute(
                """
                SELECT s.symbol, s.entity_id, e.status
                FROM symbol_mappings s
                LEFT JOIN entities e ON e.id = s.entity_id
                WHERE s.kind = 'owned_path'
                ORDER BY
                    CASE WHEN LOWER(COALESCE(e.status, 'active')) IN ('deprecated', 'archived', 'rejected', 'superseded', 'retired') THEN 1 ELSE 0 END,
                    CASE WHEN e.type = 'tech/component' THEN 0 ELSE 1 END,
                    s.entity_id,
                    s.symbol;
                """
            )
        ]
        self._scan_dirs: set[str] = set()
        for raw_sym, ent_id, ent_status in raw_owned:
            is_active = is_active_entity_status(ent_status)
            owned_bucket = self._active_owned if is_active else self._inactive_owned
            declared_tier = self._active_declared_by if is_active else self._inactive_declared_by
            for sym in expand_brace_globs(str(raw_sym)):
                norm = _normalize_rel_path(sym)
                if not norm:
                    continue
                owned_bucket.append((norm, ent_id))
                has_star_q = any(ch in norm for ch in "*?")
                has_bracket = "[" in norm
                if has_star_q or has_bracket:
                    prefix_parts = []
                    for part in norm.split("/"):
                        if any(ch in part for ch in "*?["):
                            break
                        prefix_parts.append(part)
                    if prefix_parts:
                        self._scan_dirs.add("/".join(prefix_parts))
                if not has_star_q:
                    self._scan_dirs.add(norm)
                    if "." in norm.rsplit("/", 1)[-1]:
                        declared_tier.setdefault(norm, set()).add(ent_id)
                        self._declared_by.setdefault(norm, set()).add(ent_id)
                elif has_bracket:
                    lit_parts = []
                    for part in norm.split("/"):
                        if any(ch in part for ch in "*?"):
                            break
                        lit_parts.append(part)
                    if lit_parts:
                        self._scan_dirs.add("/".join(lit_parts))
        for r in conn.execute(
            """
            SELECT s.symbol, s.entity_id, e.status
            FROM symbol_mappings s
            LEFT JOIN entities e ON e.id = s.entity_id
            WHERE s.kind = 'package_path'
            ORDER BY
                CASE WHEN LOWER(COALESCE(e.status, 'active')) IN ('deprecated', 'archived', 'rejected', 'superseded', 'retired') THEN 1 ELSE 0 END,
                CASE WHEN e.type = 'tech/component' THEN 0 ELSE 1 END,
                s.entity_id,
                s.symbol;
            """
        ):
            is_active = is_active_entity_status(r["status"])
            pkg_bucket = self._active_packages if is_active else self._inactive_packages
            declared_tier = self._active_declared_by if is_active else self._inactive_declared_by
            for exp_pkg in expand_brace_globs(str(r["symbol"])):
                norm = _normalize_rel_path(exp_pkg)
                if not norm:
                    continue
                has_star_q = any(ch in norm for ch in "*?")
                has_bracket = "[" in norm
                if has_star_q or has_bracket:
                    prefix_parts = []
                    for part in norm.split("/"):
                        if any(ch in part for ch in "*?["):
                            break
                        prefix_parts.append(part)
                    if prefix_parts:
                        self._scan_dirs.add("/".join(prefix_parts))
                if has_star_q:
                    if has_bracket:
                        lit_parts = []
                        for part in norm.split("/"):
                            if any(ch in part for ch in "*?"):
                                break
                            lit_parts.append(part)
                        if lit_parts:
                            self._scan_dirs.add("/".join(lit_parts))
                    continue
                pkg_bucket.append((norm, r["entity_id"]))
                self._scan_dirs.add(norm)
                if "." in norm.rsplit("/", 1)[-1]:  # literal file declared as package_path
                    declared_tier.setdefault(norm, set()).add(r["entity_id"])
                    self._declared_by.setdefault(norm, set()).add(r["entity_id"])

    def package_dirs(self) -> set[str]:
        """All literal ``package_path`` entries and non-glob ``owned_path`` prefixes (callers filter for existing directories)."""
        return (
            set(self._scan_dirs) | {pp for pp, _ in self._active_packages} | {pp for pp, _ in self._inactive_packages}
        )

    def declared_owners(self, rel_path: str) -> set[str]:
        """Entities that explicitly declare ``rel_path`` as a source/package file."""
        return self._declared_by.get(_normalize_rel_path(rel_path), set())

    def declared_files(self) -> set[str]:
        """Every literal source file explicitly declared by any entity."""
        return set(self._declared_by)

    @staticmethod
    def _resolve_in_tier(
        rel: str,
        comp_sources: dict[str, str],
        comp_patterns: list[tuple[str, str]],
        owned: list[tuple[str, str]],
        packages: list[tuple[str, str]],
    ) -> str | None:
        hit = comp_sources.get(rel)
        if hit:
            return hit

        best_score = 0
        owner: str | None = None
        for pattern, entity_id in comp_patterns:
            score = match_path_pattern(rel, pattern)
            if score > best_score:
                best_score, owner = score, entity_id
        if owner:
            return owner

        for pattern, entity_id in owned:
            score = match_path_pattern(rel, pattern)
            if score > best_score:
                best_score, owner = score, entity_id
        if owner:
            return owner

        best_len = -1
        for pkg, entity_id in packages:
            if (rel == pkg or rel.startswith(pkg + "/")) and len(pkg) > best_len:
                best_len, owner = len(pkg), entity_id
        return owner

    def owners(self, rel_path: str) -> list[str]:
        """Entity IDs owning a file: the resolved primary owner first, then every other entity
        that explicitly declares the file (sorted by id). Active entities always supersede
        deprecated/retired/archived/rejected/superseded entities. Empty when unowned."""
        rel = _normalize_rel_path(rel_path)
        active_primary = self._resolve_in_tier(
            rel,
            self._active_component_sources,
            self._active_component_patterns,
            self._active_owned,
            self._active_packages,
        )
        if active_primary:
            result = [active_primary]
            for entity_id in sorted(self._active_declared_by.get(rel, set()) - {active_primary}):
                result.append(entity_id)
            return result
        inactive_primary = self._resolve_in_tier(
            rel,
            self._inactive_component_sources,
            self._inactive_component_patterns,
            self._inactive_owned,
            self._inactive_packages,
        )
        if not inactive_primary:
            return []
        result = [inactive_primary]
        for entity_id in sorted(self._inactive_declared_by.get(rel, set()) - {inactive_primary}):
            result.append(entity_id)
        return result

    def resolve(self, rel_path: str) -> str | None:
        """Return owning entity id or None for a repo-relative source path (active entities beat inactive)."""
        rel = _normalize_rel_path(rel_path)
        active_hit = self._resolve_in_tier(
            rel,
            self._active_component_sources,
            self._active_component_patterns,
            self._active_owned,
            self._active_packages,
        )
        if active_hit:
            return active_hit
        return self._resolve_in_tier(
            rel,
            self._inactive_component_sources,
            self._inactive_component_patterns,
            self._inactive_owned,
            self._inactive_packages,
        )


def store_code_symbols(
    conn: sqlite3.Connection,
    rel_path: str,
    owners: list[str],
    symbols: list[Any],
    imports: Sequence[str | tuple[str, int]] | None = None,
    *,
    is_test: bool = False,
    references: Sequence[Any] | None = None,
) -> None:
    """Replace all persisted symbols and symbol references of one source or test file (delete-then-insert)."""
    conn.execute("DELETE FROM code_symbols WHERE file_path = ?;", (rel_path,))
    conn.execute("DELETE FROM symbol_references WHERE source_file = ?;", (rel_path,))
    is_test_int = 1 if is_test else 0

    for position, entity_id in enumerate(owners):
        is_prim = 1 if position == 0 else 0
        for sym in symbols:
            parent = sym.parent_symbol or ""
            conn.execute(
                """
                INSERT OR IGNORE INTO code_symbols
                (file_path, symbol, kind, parent_symbol, line_start, line_end, signature, entity_id, is_primary, is_test)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    rel_path,
                    sym.name,
                    sym.kind,
                    parent,
                    sym.line_start,
                    sym.line_end,
                    sym.signature or "",
                    entity_id,
                    is_prim,
                    is_test_int,
                ),
            )
        for imp_entry in imports or ():
            if isinstance(imp_entry, tuple):
                imp, imp_line = imp_entry
            else:
                imp, imp_line = imp_entry, 0
            if imp:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO code_symbols
                    (file_path, symbol, kind, parent_symbol, line_start, line_end, signature, entity_id, is_primary, is_test)
                    VALUES (?, ?, 'import', '', ?, ?, '', ?, ?, ?);
                    """,
                    (rel_path, imp, imp_line, imp_line, entity_id, is_prim, is_test_int),
                )
    if references and owners:
        primary_entity = owners[0]
        conn.executemany(
            """
            INSERT INTO symbol_references
            (source_file, entity_id, caller_symbol, referenced_symbol, ref_kind, line_num, is_test)
            VALUES (?, ?, ?, ?, ?, ?, ?);
            """,
            [
                (
                    rel_path,
                    primary_entity,
                    str(getattr(ref, "caller_symbol", "") or ""),
                    str(getattr(ref, "referenced_symbol", "") or ""),
                    str(getattr(ref, "ref_kind", "call") or "call"),
                    int(getattr(ref, "line_num", 0) or 0),
                    is_test_int,
                )
                for ref in references
                if getattr(ref, "referenced_symbol", "")
            ],
        )


def restore_code_mappings(conn: sqlite3.Connection, entity_id: str) -> None:
    """Re-create ``source_path`` rows in ``symbol_mappings`` for an entity from persisted code state."""
    ent_row = conn.execute("SELECT data_json FROM entities WHERE id = ?;", (entity_id,)).fetchone()
    patterns: list[str] = []
    if ent_row and ent_row["data_json"]:
        fm = parse_json_dict(ent_row["data_json"])
        if fm:
            patterns = [exp_pat for raw_pat in extract_entity_paths(fm) for exp_pat in expand_brace_globs(str(raw_pat))]

    cand_files = [
        r[0]
        for r in conn.execute(
            """
            SELECT DISTINCT file_path FROM code_symbols WHERE entity_id = ? AND is_test = 0
            UNION
            SELECT rel_path FROM indexed_files WHERE doc_type = 'code/source' AND doc_id = ?;
            """,
            (entity_id, entity_id),
        ).fetchall()
        if r[0]
    ]
    valid_files = [
        fp
        for fp in cand_files
        if os.path.splitext(fp)[1].lower() in _CODE_EXTS and any(match_path_pattern(fp, pat) > 0 for pat in patterns)
    ]
    for fp in valid_files:
        conn.execute(
            "INSERT OR IGNORE INTO symbol_mappings (symbol, entity_id, kind) VALUES (?, ?, 'source_path');",
            (fp, entity_id),
        )


_SOURCE_AST_MEM_CACHE: dict[tuple[Any, ...], tuple[list[Any], list[tuple[str, int]], list[Any]]] = {}
_TEST_BINDING_MEM_CACHE: dict[tuple[type[Any], str, str], tuple[dict[str, list[str]], str, str]] = {}


def _can_use_ast_mem_cache(ast_idx: Any) -> bool:
    cls = type(ast_idx)
    inst_dict = getattr(ast_idx, "__dict__", {})
    return (
        cls.__module__.startswith("eidos.")
        and "extract_symbols" not in inst_dict
        and "extract_imports" not in inst_dict
        and "extract_references" not in inst_dict
        and "extract_declared_namespaces" not in inst_dict
        and "extract_http_endpoints" not in inst_dict
        and "extract_http_requests" not in inst_dict
        and "extract_test_bindings" not in inst_dict
        and "list_test_functions" not in inst_dict
    )


def _find_import_line(content: str | None, imp: str) -> int:
    """Locate 1-based line number of an import target in source text (defaults to 1)."""
    if not content or not imp:
        return 1
    clean = imp.lstrip(".")
    base_name = clean.rsplit("/", 1)[-1]
    stem, ext = posixpath.splitext(base_name)
    if ext.lower() in _KNOWN_FILE_EXTS and stem:
        leaf = stem
    else:
        leaf = base_name.rsplit(".", 1)[-1].rsplit("::", 1)[-1].rstrip("*")
    for idx, line in enumerate(content.splitlines(), start=1):
        s = line.strip()
        if not s or s.startswith(("//", "/*", "*")) or (s.startswith("#") and not s[1:].lstrip().startswith("include")):
            continue
        if (clean and clean in s) or (
            leaf
            and leaf in s
            and (
                any(kw in s for kw in ("import", "from", "using", "use ", "mod ", "require", "#include"))
                or (s.startswith("#") and s[1:].lstrip().startswith("include"))
            )
        ):
            return idx
    return 1


def index_source_file(
    conn: sqlite3.Connection,
    ast_idx: Any,
    path: Path,
    rel_path: str,
    mtime: float,
    sha: str,
    resolver: _CodeOwnershipResolver,
    raw_bytes: bytes | None = None,
) -> None:
    """Index one non-test source or governed text file for all its resolved owners (one AST parse)."""
    owners = resolver.owners(rel_path)
    owner_ids = set(owners)
    is_ast_code = path.suffix.lower() in _CODE_EXTS
    keep = (resolver.declared_owners(rel_path) | owner_ids) if is_ast_code else resolver.declared_owners(rel_path)
    for stale in conn.execute(
        "SELECT entity_id FROM symbol_mappings WHERE symbol = ? AND kind = 'source_path';", (rel_path,)
    ).fetchall():
        if stale["entity_id"] not in keep:
            conn.execute(
                "DELETE FROM symbol_mappings WHERE symbol = ? AND entity_id = ? AND kind = 'source_path';",
                (rel_path, stale["entity_id"]),
            )
    if is_ast_code:
        for entity_id in sorted(owner_ids):
            conn.execute(
                "INSERT OR IGNORE INTO symbol_mappings (symbol, entity_id, kind) VALUES (?, ?, 'source_path');",
                (rel_path, entity_id),
            )

    if raw_bytes is not None:
        content: str | None = raw_bytes.decode("utf-8", errors="replace")
    else:
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            content = None

    if owners and is_ast_code:
        use_cache = bool(sha) and _can_use_ast_mem_cache(ast_idx)
        cache_key = (type(ast_idx), str(path.resolve()), sha) if use_cache else None
        cached = _SOURCE_AST_MEM_CACHE.get(cache_key) if cache_key is not None else None
        if cached is not None:
            symbols, imports, references = cached
        else:
            symbols = list(ast_idx.extract_symbols(path, content))
            if path.suffix.lower() in (".cs", ".java", ".kt", ".kts") and hasattr(
                ast_idx, "extract_declared_namespaces"
            ):
                for ns in ast_idx.extract_declared_namespaces(path, content):
                    symbols.append(
                        CodeSymbol(
                            name=ns,
                            kind="namespace",
                            file_path=rel_path,
                            line_start=1,
                            line_end=1,
                        )
                    )
            base_symbols = list(symbols)
            if hasattr(ast_idx, "extract_http_endpoints"):
                ep_fn = ast_idx.extract_http_endpoints
                ep_syms = (
                    ep_fn(path, content, _symbols=base_symbols)
                    if type(ast_idx) is AstGrepIndexer
                    and "extract_http_endpoints" not in getattr(ast_idx, "__dict__", {})
                    else ep_fn(path, content)
                )
                for ep in ep_syms:
                    ep.file_path = rel_path
                    symbols.append(ep)
            if hasattr(ast_idx, "extract_http_requests"):
                rq_fn = ast_idx.extract_http_requests
                rq_syms = (
                    rq_fn(path, content, _symbols=base_symbols)
                    if type(ast_idx) is AstGrepIndexer
                    and "extract_http_requests" not in getattr(ast_idx, "__dict__", {})
                    else rq_fn(path, content)
                )
                for rq in rq_syms:
                    rq.file_path = rel_path
                    symbols.append(rq)
            raw_imports = ast_idx.extract_imports(path, content) if hasattr(ast_idx, "extract_imports") else []
            imports: list[tuple[str, int]] = [(imp, _find_import_line(content, imp)) for imp in raw_imports]
            references = (
                list(ast_idx.extract_references(path, content)) if hasattr(ast_idx, "extract_references") else []
            )
            if cache_key is not None:
                _SOURCE_AST_MEM_CACHE[cache_key] = (symbols, imports, references)
    else:
        symbols = []
        imports = []
        references = []
    store_code_symbols(conn, rel_path, owners, symbols, imports=imports, references=references)
    conn.execute(
        """
        INSERT OR REPLACE INTO indexed_files (rel_path, mtime, sha256, doc_id, doc_type)
        VALUES (?, ?, ?, ?, 'code/source');
        """,
        (rel_path, mtime, sha, owners[0] if owners else "source"),
    )
    _upsert_file_tokens_fts(conn, rel_path, "code/source", content or "")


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


_GO_MOD_MODULE_RE = re.compile(r'^\s*module\s+["`]?([^\s"`]+)["`]?')
_RUST_STDLIB_CRATES = frozenset({"std", "core", "alloc", "proc_macro", "test"})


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

    # 1. File include/require path (relative or __DIR__/__FILE__-evaluated local path)
    if "/" in reference or reference.endswith(".php"):
        src_base = (eff_root / Path(norm_src).parent) if eff_root is not None else Path(posixpath.dirname(norm_src))
        rel_hit = _resolve_local_php_rel(reference, src_base, eff_root, allowed, nested_roots)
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
    _known_normalized: bool = False,
) -> list[str]:
    """Resolve one extracted AST import string to one or more known repo-relative source files (Go/Rust/PHP aware)."""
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
    """Precomputed polyglot module/package/crate/Composer/namespace resolution context."""

    repo_root: Path | None
    known_files: set[str]
    module_to_file: dict[str, str]
    go_modules: list[tuple[str, str]]
    go_files_by_dir: dict[str, list[str]]
    rust_crates: dict[str, str]
    php_context: dict[str, Any] | None
    ns_to_files: dict[str, set[str]]
    file_declared_ns: dict[str, set[str]]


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
    """Build a unified polyglot module, Go package, Rust crate, PHP Composer, and C#/Java/Kotlin namespace context."""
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


def _derive_ast_import_edges(
    conn: sqlite3.Connection,
    resolver: _CodeOwnershipResolver | None = None,
    repo_root: Path | None = None,
    *,
    repo_config: Any = None,
) -> None:
    """Derive component consumes_api and container depends_on edges from AST imports, namespaces, .csproj ProjectReferences, and contract links."""
    if resolver is None:
        resolver = _CodeOwnershipResolver(conn)

    conn.execute("DELETE FROM code_couplings;")
    conn.execute("DELETE FROM edges WHERE rel_type = 'consumes_api';")
    conn.execute("DELETE FROM edges WHERE rel_type = 'consumes' AND provenance = 'ast_http';")

    comp_to_cnt = load_component_to_container_map(conn)

    def _effective_cnt_and_comp(rel_path: str, ent_id: str = "") -> tuple[str, str]:
        if not ent_id:
            ent_id = resolver.resolve(rel_path) or ""
        if ent_id.startswith("CMP-"):
            return comp_to_cnt.get(ent_id, ""), ent_id
        return ent_id, ""

    def _record_coupling(
        src_cnt: str,
        src_cmp: str,
        dst_cnt: str,
        dst_cmp: str,
        provenance: str,
        src_file: str,
        line_no: int,
        target_ref: str,
    ) -> None:
        src_ent = src_cmp or src_cnt
        dst_ent = dst_cmp or dst_cnt
        if not src_ent or not dst_ent:
            return
        if src_ent == dst_ent and (not src_cnt or src_cnt == dst_cnt):
            return
        conn.execute(
            """
            INSERT OR IGNORE INTO code_couplings
            (source_entity_id, target_entity_id, source_cnt_id, target_cnt_id, provenance, src_file, line_start, target_ref)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (src_ent, dst_ent, src_cnt, dst_cnt, provenance, src_file, max(1, int(line_no or 1)), target_ref),
        )

    known_files: set[str] = set()
    for (fp,) in conn.execute(
        "SELECT DISTINCT file_path FROM code_symbols WHERE is_test = 0 UNION SELECT rel_path FROM indexed_files WHERE doc_type = 'code/source';"
    ):
        if fp:
            known_files.add(_normalize_rel_path(fp))
    eff_check_root = repo_root or resolve_repo_root_from_conn(conn)
    for df in resolver.declared_files():
        if "[" not in df or (eff_check_root is not None and (eff_check_root / df).is_file()):
            known_files.add(df)

    poly_ctx = build_polyglot_import_context(
        conn,
        repo_root=repo_root,
        repo_config=repo_config,
        known_files=known_files,
    )
    eff_root = poly_ctx.repo_root
    module_to_file = poly_ctx.module_to_file
    go_modules = poly_ctx.go_modules
    go_files_by_dir = poly_ctx.go_files_by_dir
    rust_crates = poly_ctx.rust_crates
    php_context = poly_ctx.php_context

    ns_to_owners: dict[str, set[tuple[str, str]]] = {}
    file_declared_ns: dict[str, set[str]] = {}
    ns_owner_counts: dict[str, dict[tuple[str, str], int]] = {}
    for ns_sym, ns_file, ns_ent in conn.execute(
        "SELECT symbol, file_path, entity_id FROM code_symbols WHERE kind = 'namespace' AND is_primary = 1 AND is_test = 0;"
    ).fetchall():
        ns_name = str(ns_sym or "").strip()
        if ns_name:
            norm_ns_file = _normalize_rel_path(ns_file)
            owner = _effective_cnt_and_comp(norm_ns_file, str(ns_ent or ""))
            ns_to_owners.setdefault(ns_name, set()).add(owner)
            file_declared_ns.setdefault(norm_ns_file, set()).add(ns_name)
            owner_counts = ns_owner_counts.setdefault(ns_name, {})
            owner_counts[owner] = owner_counts.get(owner, 0) + 1

    ast_cnt_deps: dict[tuple[str, str], str] = {}
    csproj_cnt_deps: set[tuple[str, str]] = set()

    if eff_root is not None and eff_root.is_dir():
        nested_roots = set(discover_nested_subproject_roots(eff_root, repo_config=repo_config))
        pkg_dirs = resolver.package_dirs()
        seen_csproj: set[Path] = set()
        csproj_files: list[Path] = []
        resolved_pkg_dirs = sorted(
            {
                cand_dir
                for pkg_dir in pkg_dirs
                if (cand_dir := (eff_root / pkg_dir).resolve()).is_dir() and cand_dir not in nested_roots
            },
            key=lambda p: os.path.normcase(str(p)),
        )
        top_pkg_dirs: list[Path] = []
        for cand_dir in resolved_pkg_dirs:
            cand_s = os.path.normcase(str(cand_dir))
            covered_by_parent = False
            for parent in top_pkg_dirs:
                parent_s = os.path.normcase(str(parent))
                if cand_s == parent_s:
                    covered_by_parent = True
                    break
                parent_prefix = parent_s if parent_s.endswith(("/", "\\")) else parent_s + os.sep
                if cand_s.startswith(parent_prefix):
                    rel_parts = cand_s[len(parent_prefix) :].split(os.sep)
                    if not any(seg.startswith(".") or seg in STANDARD_EXCLUDED_DIRS for seg in rel_parts):
                        covered_by_parent = True
                        break
            if not covered_by_parent:
                top_pkg_dirs.append(cand_dir)
        for cand_dir in top_pkg_dirs:
            for dirpath, dirnames, filenames in os.walk(str(cand_dir)):
                dirnames[:] = [
                    d
                    for d in dirnames
                    if d not in STANDARD_EXCLUDED_DIRS
                    and not d.startswith(".")
                    and not _is_symlink_or_junction(Path(dirpath) / d)
                    and (Path(dirpath) / d).resolve() not in nested_roots
                    and not is_dotnet_bin_dir(Path(dirpath) / d)
                ]
                for fn in filenames:
                    if fn.lower().endswith((".csproj", ".fsproj", ".vbproj")):
                        cp = (Path(dirpath) / fn).resolve()
                        if cp not in seen_csproj:
                            seen_csproj.add(cp)
                            csproj_files.append(cp)
        with contextlib.suppress(OSError), os.scandir(eff_root) as it:
            for entry in it:
                with contextlib.suppress(OSError):
                    if entry.name.lower().endswith((".csproj", ".fsproj", ".vbproj")) and entry.is_file():
                        cp = Path(entry.path).resolve()
                        if cp not in seen_csproj:
                            seen_csproj.add(cp)
                            csproj_files.append(cp)
                    elif (
                        entry.is_dir(follow_symlinks=False)
                        and not entry.name.startswith(".")
                        and entry.name not in STANDARD_EXCLUDED_DIRS
                    ):
                        ep = Path(entry.path).resolve()
                        if ep not in nested_roots:
                            with contextlib.suppress(OSError), os.scandir(ep) as sub_it:
                                for sub in sub_it:
                                    with contextlib.suppress(OSError):
                                        if (
                                            sub.name.lower().endswith((".csproj", ".fsproj", ".vbproj"))
                                            and sub.is_file()
                                        ):
                                            cp = Path(sub.path).resolve()
                                            if cp not in seen_csproj:
                                                seen_csproj.add(cp)
                                                csproj_files.append(cp)

        def _resolve_csproj_owner(proj_file: Path) -> tuple[str, str]:
            try:
                rel_proj = _normalize_rel_path(str(proj_file.relative_to(eff_root)))
            except ValueError:
                return "", ""
            cnt_id, cmp_id = _effective_cnt_and_comp(rel_proj)
            if cnt_id or cmp_id:
                return cnt_id, cmp_id
            rel_dir = posixpath.dirname(rel_proj)
            probe_cs = f"{rel_dir}/_.cs" if rel_dir else "_.cs"
            return _effective_cnt_and_comp(probe_cs)

        proj_ref_re = re.compile(r"""<ProjectReference\b[^>]*\bInclude\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
        for cp in sorted(csproj_files):
            try:
                rel_cp = _normalize_rel_path(str(cp.relative_to(eff_root)))
            except ValueError:
                continue
            if is_polyglot_test_file(rel_cp, repo_root=eff_root, package_paths=pkg_dirs) or _is_test_dir_segment(
                cp.parent.name, allow_root_names=True
            ):
                continue
            src_cnt, src_cmp = _resolve_csproj_owner(cp)
            if not src_cnt and not src_cmp:
                continue
            with contextlib.suppress(OSError):
                proj_text = cp.read_text(encoding="utf-8", errors="replace")
                for m_ref in proj_ref_re.finditer(proj_text):
                    inc_raw = m_ref.group(1).strip().replace("\\", "/")
                    if not inc_raw:
                        continue
                    target_cp = (cp.parent / inc_raw).resolve()
                    if not target_cp.is_relative_to(eff_root):
                        continue
                    rel_target = _normalize_rel_path(str(target_cp.relative_to(eff_root)))
                    if is_polyglot_test_file(
                        rel_target, repo_root=eff_root, package_paths=pkg_dirs
                    ) or _is_test_dir_segment(target_cp.parent.name, allow_root_names=True):
                        continue
                    dst_cnt, dst_cmp = _resolve_csproj_owner(target_cp)
                    ref_line = proj_text.count("\n", 0, m_ref.start()) + 1
                    ev = f"{rel_cp}:{ref_line} -> {rel_target}"
                    if (src_cmp and dst_cmp and src_cmp != dst_cmp) or (src_cnt and dst_cnt and src_cnt != dst_cnt):
                        _record_coupling(src_cnt, src_cmp, dst_cnt, dst_cmp, "ast_import", rel_cp, ref_line, rel_target)
                    if src_cmp and dst_cmp and src_cmp != dst_cmp:
                        upsert_edge(conn, src_cmp, dst_cmp, "consumes_api", "ast_import", ev)
                    if (
                        src_cnt
                        and dst_cnt
                        and src_cnt != dst_cnt
                        and src_cnt.startswith("CNT-")
                        and dst_cnt.startswith("CNT-")
                    ):
                        csproj_cnt_deps.add((src_cnt, dst_cnt))
                        ast_cnt_deps.setdefault((src_cnt, dst_cnt), ev)

    import_rows = conn.execute(
        """
        SELECT file_path, symbol, entity_id, line_start
        FROM code_symbols
        WHERE kind = 'import' AND is_primary = 1 AND is_test = 0
        ORDER BY file_path, line_start, symbol;
        """
    ).fetchall()

    for row in import_rows:
        src_file = _normalize_rel_path(row["file_path"])
        imp = str(row["symbol"] or "").strip()
        imp_line = max(1, int(row["line_start"] or 1))
        if not src_file or not imp:
            continue

        dst_files = resolve_import_target_files(
            src_file,
            imp,
            known_files,
            module_to_file,
            repo_root=eff_root,
            go_modules=go_modules,
            go_files_by_dir=go_files_by_dir,
            rust_crates=rust_crates,
            php_context=php_context,
            _known_normalized=True,
        )

        if not dst_files:
            if src_file.endswith(_NAMESPACE_EXTS):
                probe = imp[:-2] if imp.endswith(".*") else imp
                matched_ns = ""
                while probe:
                    if probe in ns_to_owners:
                        matched_ns = probe
                        break
                    if "." not in probe:
                        break
                    probe = probe.rsplit(".", 1)[0]
                if matched_ns and matched_ns not in file_declared_ns.get(src_file, ()):
                    target_owners = ns_to_owners[matched_ns]
                    src_cnt, src_cmp = _effective_cnt_and_comp(src_file, row["entity_id"])
                    src_owner = (src_cnt, src_cmp)
                    src_in_targets = src_owner in target_owners
                    counts_for_ns = ns_owner_counts.get(matched_ns, {})
                    src_ns_count = counts_for_ns.get(src_owner, 0)
                    for dst_cnt, dst_cmp in sorted(target_owners):
                        dst_owner = (dst_cnt, dst_cmp)
                        if dst_owner == src_owner:
                            continue
                        if (dst_cnt, src_cnt) in csproj_cnt_deps:
                            continue
                        if src_in_targets and not (
                            (src_cnt, dst_cnt) in csproj_cnt_deps
                            or (src_cnt == dst_cnt and counts_for_ns.get(dst_owner, 0) > src_ns_count)
                        ):
                            continue
                        ev_ns = f"{src_file}:{imp_line} -> namespace:{matched_ns}"
                        if (src_cmp and dst_cmp and src_cmp != dst_cmp) or (src_cnt and dst_cnt and src_cnt != dst_cnt):
                            _record_coupling(
                                src_cnt,
                                src_cmp,
                                dst_cnt,
                                dst_cmp,
                                "ast_import",
                                src_file,
                                imp_line,
                                f"namespace:{matched_ns}",
                            )
                        if src_cmp and dst_cmp and src_cmp != dst_cmp:
                            upsert_edge(conn, src_cmp, dst_cmp, "consumes_api", "ast_import", ev_ns)
                        if (
                            src_cnt
                            and dst_cnt
                            and src_cnt != dst_cnt
                            and src_cnt.startswith("CNT-")
                            and dst_cnt.startswith("CNT-")
                        ):
                            ast_cnt_deps.setdefault((src_cnt, dst_cnt), ev_ns)
            continue

        src_cnt, src_cmp = _effective_cnt_and_comp(src_file, row["entity_id"])
        seen_go_dst_owners: set[tuple[str, str]] = set()
        for dst_file in dst_files:
            if dst_file == src_file:
                continue
            dst_cnt, dst_cmp = _effective_cnt_and_comp(dst_file)
            if src_file.endswith(".go"):
                # Avoid multiplying identical Go package import couplings across every file in the same target component.
                dst_owner_key = (dst_cnt, dst_cmp)
                if dst_owner_key in seen_go_dst_owners:
                    continue
                seen_go_dst_owners.add(dst_owner_key)
                target_ref = posixpath.dirname(dst_file) or dst_file
            else:
                target_ref = dst_file
            ev_imp = f"{src_file}:{imp_line} -> {target_ref}"

            if (src_cmp and dst_cmp and src_cmp != dst_cmp) or (src_cnt and dst_cnt and src_cnt != dst_cnt):
                _record_coupling(src_cnt, src_cmp, dst_cnt, dst_cmp, "ast_import", src_file, imp_line, target_ref)
            if src_cmp and dst_cmp and src_cmp != dst_cmp:
                upsert_edge(conn, src_cmp, dst_cmp, "consumes_api", "ast_import", ev_imp)
            if src_cnt and dst_cnt and src_cnt != dst_cnt and src_cnt.startswith("CNT-") and dst_cnt.startswith("CNT-"):
                ast_cnt_deps.setdefault((src_cnt, dst_cnt), ev_imp)

    if php_context is not None and php_context["eager_files_by_manifest"] and eff_root is not None:
        for mdir, eager_set in sorted(php_context["eager_files_by_manifest"].items(), key=lambda kv: str(kv[0])):
            eager_targets = sorted(eager_set)
            for php_src in sorted(php_context["allowed"]):
                try:
                    if not (eff_root / php_src).resolve().is_relative_to(mdir):
                        continue
                except (OSError, RuntimeError, ValueError):
                    continue
                src_cnt, src_cmp = _effective_cnt_and_comp(php_src)
                if not src_cnt and not src_cmp:
                    continue
                for eager_dst in eager_targets:
                    if eager_dst == php_src:
                        continue
                    dst_cnt, dst_cmp = _effective_cnt_and_comp(eager_dst)
                    ev_eager = f"{php_src}:1 -> {eager_dst}"
                    if (src_cmp and dst_cmp and src_cmp != dst_cmp) or (src_cnt and dst_cnt and src_cnt != dst_cnt):
                        _record_coupling(src_cnt, src_cmp, dst_cnt, dst_cmp, "ast_import", php_src, 1, eager_dst)
                    if src_cmp and dst_cmp and src_cmp != dst_cmp:
                        upsert_edge(conn, src_cmp, dst_cmp, "consumes_api", "ast_import", ev_eager)
                    if (
                        src_cnt
                        and dst_cnt
                        and src_cnt != dst_cnt
                        and src_cnt.startswith("CNT-")
                        and dst_cnt.startswith("CNT-")
                    ):
                        ast_cnt_deps.setdefault((src_cnt, dst_cnt), ev_eager)

    conn.execute("DELETE FROM edges WHERE rel_type = 'depends_on';")

    for src_cnt, dst_cnt, ctr_ev in conn.execute(
        """
        SELECT DISTINCT
            COALESCE(p_src.target_id, c_edge.source_id) AS src_cnt,
            COALESCE(p_prov.target_id, p_edge.source_id) AS dst_cnt,
            'contract:' || c_edge.target_id AS ctr_ev
        FROM edges c_edge
        LEFT JOIN edges p_src ON p_src.source_id = c_edge.source_id AND p_src.rel_type = 'part_of'
        JOIN edges p_edge ON p_edge.target_id = c_edge.target_id AND p_edge.rel_type = 'provides'
        LEFT JOIN edges p_prov ON p_prov.source_id = p_edge.source_id AND p_prov.rel_type = 'part_of'
        WHERE c_edge.rel_type = 'consumes'
          AND c_edge.provenance = 'declared_spec'
          AND COALESCE(p_src.target_id, c_edge.source_id) LIKE 'CNT-%'
          AND COALESCE(p_prov.target_id, p_edge.source_id) LIKE 'CNT-%'
          AND COALESCE(p_src.target_id, c_edge.source_id) != COALESCE(p_prov.target_id, p_edge.source_id)
        UNION
        SELECT DISTINCT
            COALESCE(p_src.target_id, c_edge.source_id) AS src_cnt,
            c_edge.target_id AS dst_cnt,
            c_edge.evidence AS ctr_ev
        FROM edges c_edge
        LEFT JOIN edges p_src ON p_src.source_id = c_edge.source_id AND p_src.rel_type = 'part_of'
        WHERE c_edge.rel_type = 'consumes'
          AND c_edge.provenance = 'declared_spec'
          AND COALESCE(p_src.target_id, c_edge.source_id) LIKE 'CNT-%'
          AND c_edge.target_id LIKE 'CNT-%'
          AND COALESCE(p_src.target_id, c_edge.source_id) != c_edge.target_id;
        """
    ).fetchall():
        upsert_edge(conn, src_cnt, dst_cnt, "depends_on", "declared_spec", ctr_ev or "")

    for (src_cnt, dst_cnt), ev_str in sorted(ast_cnt_deps.items()):
        upsert_edge(conn, src_cnt, dst_cnt, "depends_on", "ast_import", ev_str)

    for src_cnt, dst_cnt, api_ev in conn.execute(
        """
        SELECT DISTINCT
            p_src.target_id AS src_cnt,
            COALESCE(p_dst.target_id, api_edge.target_id) AS dst_cnt,
            api_edge.evidence
        FROM edges api_edge
        JOIN edges p_src ON p_src.source_id = api_edge.source_id AND p_src.rel_type = 'part_of'
        LEFT JOIN edges p_dst ON p_dst.source_id = api_edge.target_id AND p_dst.rel_type = 'part_of'
        WHERE api_edge.rel_type = 'consumes_api'
          AND p_src.target_id LIKE 'CNT-%'
          AND COALESCE(p_dst.target_id, api_edge.target_id) LIKE 'CNT-%'
          AND p_src.target_id != COALESCE(p_dst.target_id, api_edge.target_id);
        """
    ).fetchall():
        upsert_edge(conn, src_cnt, dst_cnt, "depends_on", "ast_import", api_ev or "")

    _derive_http_request_edges(conn, resolver, repo_root=eff_root)


def _check_polyglot_manifests_dirty(
    conn: sqlite3.Connection,
    root_res: Path,
    ws_exclude: tuple[str, ...],
    *,
    source_rel_paths: Iterable[str] | None = None,
    nested_dir_strs: set[str] | None = None,
    repo_config: Any = None,
) -> tuple[bool, str]:
    """Compute a combined SHA-256 digest over ``go.mod``, ``Cargo.toml``, and ``.*proj`` manifests."""
    root_str = str(root_res)
    root_pref = root_str if root_str.endswith(("/", "\\")) else root_str + os.sep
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
            for r in conn.execute("SELECT rel_path FROM indexed_files WHERE doc_type = 'code/source';").fetchall()
            if r[0]
        ]
    )
    cand_paths: set[str] = set()
    visited_dirs: set[Path] = set()
    for rel_f in rel_sources:
        low = str(rel_f).lower()
        if not low.endswith((".go", ".rs", ".cs", ".fs", ".vb")):
            continue
        is_dotnet = low.endswith((".cs", ".fs", ".vb"))
        cur = (root_res / str(rel_f)).parent
        while str(cur).startswith(root_pref) or cur == root_res:
            cur_s = os.path.normpath(str(cur))
            if cur_s in eff_nested:
                break
            if cur not in visited_dirs:
                visited_dirs.add(cur)
                for m_name in ("go.mod", "Cargo.toml"):
                    mp = cur / m_name
                    if mp.is_file() and not mp.is_symlink():
                        cand_paths.add(str(mp))
            if is_dotnet:
                with contextlib.suppress(OSError), os.scandir(cur) as it:
                    for entry in it:
                        if entry.name.lower().endswith((".csproj", ".fsproj", ".vbproj")) and entry.is_file(
                            follow_symlinks=False
                        ):
                            cand_paths.add(entry.path)
            if cur == root_res or cur.parent == cur:
                break
            cur = cur.parent

    # Always inspect repo root (and immediate non-excluded subdirs) for root go.mod / Cargo.toml / .*proj
    with contextlib.suppress(OSError), os.scandir(root_res) as it:
        for entry in it:
            low = entry.name.lower()
            with contextlib.suppress(OSError):
                if (
                    low in ("go.mod", "cargo.toml") or low.endswith((".csproj", ".fsproj", ".vbproj"))
                ) and entry.is_file(follow_symlinks=False):
                    cand_paths.add(entry.path)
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

    digest_items: list[tuple[str, str]] = []
    for full_p in sorted(cand_paths):
        norm_p = os.path.normpath(full_p)
        if not norm_p.startswith(root_pref):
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
