"""Static invariant test binding verification and orphan invariant detection (CMP-DRIFT-DETECTOR).

Extracts invariants declared in capabilities, policies, containers, C4 components,
and design UI components (UIC-*), and verifies bidirectional static test bindings across polyglot languages.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import orjson

from eidos.core.index.ast_indexer import (
    _has_function_level_fixture,
    _strip_commented_out_code_blocks,
    extract_test_file_cache_payload,
)
from eidos.core.index.storage import (
    get_cached_spec_document,
    load_spec_validation_cache,
    load_test_binding_cache,
    save_test_binding_cache,
)
from eidos.core.workspace.config import EidosConfig, load_repo_config_with_errors
from eidos.core.workspace.project import (
    STANDARD_EXCLUDED_DIRS,
    _is_dir_excluded_by_patterns,
    discover_nested_subproject_roots,
    find_git_root,
    get_tracked_files,
    is_excluded_by_config,
    is_polyglot_test_file,
)
from eidos.vcs.diff import _discover_container_package_paths


@dataclass
class InvariantTrace:
    """Traceability record linking a living spec invariant to automated tests."""

    invariant_id: str
    rule: str
    spec_path: str
    spec_id: str
    test_binding: str | None
    has_test_coverage: bool
    matching_tests: list[str] = field(default_factory=list)


@dataclass
class _CachedTestFile:
    """Hydrated test file metadata from test_binding_cache."""

    file_path: str
    mtime_ns: int
    sha256: str
    functions: dict[str, list[str]] = field(default_factory=dict)
    file_tokens: set[str] = field(default_factory=set)


_EXACT_INV_OR_POL_RE = re.compile(r"(?<![A-Z0-9_-])((?:INV|POL)-[A-Z0-9]+(?:-[A-Z0-9]+)*)(?![A-Z0-9_]|-[A-Z0-9])")
_EXACT_INV_RE = re.compile(r"(?<![A-Z0-9_-])(INV-[A-Z0-9]+(?:-[A-Z0-9]+)*)(?![A-Z0-9_]|-[A-Z0-9])")
# Numeric-only IDs (e.g. "INV-2026-000123") denote invoice/sequence numbers unless declared in specs.
_NUMERIC_INVOICE_ID_RE = re.compile(r"^INV-\d+(?:-\d+)*$")
_TS_JS_EXTS = frozenset({".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"})
_TS_STR_LIT_PAT = r"('(?:\\.|[^'\\\r\n])*'|\"(?:\\.|[^\"\\\r\n])*\"|`(?:\\[\s\S]|[^`\\])*`)"
_TS_ACTIVE_CALL_RE = re.compile(
    r"(?<![A-Za-z0-9_$.])(?:test|it)"
    r"(?:\s*\.\s*(?:only|concurrent|serial))?"
    r"(?:\s*\.\s*each\s*\([^)]*\))?"
    r"\s*\(\s*" + _TS_STR_LIT_PAT
)
_TS_DISABLED_OR_SUITE_CALL_RE = re.compile(
    r"(?<![A-Za-z0-9_$.])(?:"
    r"(?:test|it)\s*\.\s*(?:skip|todo|fixme)(?:\s*\.\s*each\s*\([^)]*\))?"
    r"|x(?:it|test)"
    r"|x?describe(?:\s*\.\s*[A-Za-z_]\w*)?(?:\s*\.\s*each\s*\([^)]*\))?"
    r")\s*\(\s*" + _TS_STR_LIT_PAT
)
_TS_DISABLED_CALL_START_RE = re.compile(
    r"(?<![A-Za-z0-9_$.])(?:"
    r"(?:test|it|describe)\s*\.\s*(?:skip|todo|fixme)(?:\s*\.\s*each\s*\([^)]*\))?"
    r"|x(?:it|test|describe)(?:\s*\.\s*each\s*\([^)]*\))?"
    r")\s*\("
)
_TS_DESCRIBE_TITLE_RE = re.compile(
    r"((?<![A-Za-z0-9_$.])describe"
    r"(?:\s*\.\s*[A-Za-z_]\w*)?"
    r"(?:\s*\.\s*each\s*\([^)]*\))?"
    r"\s*\(\s*)(?:'(?:\\.|[^'\\\r\n])*'|\"(?:\\.|[^\"\\\r\n])*\"|`(?:\\[\s\S]|[^`\\])*`)"
)
_TS_LEADING_COMMENTS_RE = re.compile(r"\A(?:\s|//[^\n]*\n|/\*[\s\S]*?\*/)+")
_TS_SLICE_DISABLED_OR_SUITE_HEAD_RE = re.compile(
    r"^(?:(?:test|it)\s*\.\s*(?:skip|todo|fixme)\b|x(?:it|test)\b|x?describe\b)"
)


def _inv_token_pattern(iid: str) -> re.Pattern[str]:
    """Compile boundary-accurate pattern for an INV-*/POL-* ID (allowing lowercase prose suffixes like -compliant)."""
    return re.compile(rf"(?<![A-Z0-9_-]){re.escape(iid)}(?![A-Z0-9_]|-[A-Z0-9])")


def _normalize_inv_tokens(raw_tokens: Iterable[str]) -> list[str]:
    """Normalize extracted INV-*/POL-* tokens so lowercase prose suffixes (-compliant) strip cleanly."""
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in raw_tokens:
        for tok in _EXACT_INV_OR_POL_RE.findall(str(raw)):
            if tok not in seen:
                seen.add(tok)
                normalized.append(tok)
    return normalized


def _is_disabled_or_suite_ts_slice(slice_text: str) -> bool:
    """Return True if a TS/JS test function slice is a skipped/todo/fixme call or a describe(...) wrapper."""
    stripped = _TS_LEADING_COMMENTS_RE.sub("", slice_text, count=1).lstrip()
    return bool(_TS_SLICE_DISABLED_OR_SUITE_HEAD_RE.match(stripped))


def _rewind_ts_attached_comment_lines(text: str, line_start: int, min_pos: int) -> int:
    """Walk backward across immediately preceding comment-only lines attached to a disabled or suite call."""
    cur = line_start
    while cur > min_pos:
        prev_nl = text.rfind("\n", min_pos, cur - 1)
        cand_start = min_pos if prev_nl == -1 else prev_nl + 1
        prev_line = text[cand_start : cur - 1].strip()
        if prev_line.startswith("//"):
            cur = cand_start
            continue
        if prev_line.endswith("*/"):
            open_blk = text.rfind("/*", min_pos, cur - 1)
            if open_blk != -1:
                blk_line_nl = text.rfind("\n", min_pos, open_blk)
                blk_line_start = min_pos if blk_line_nl == -1 else blk_line_nl + 1
                if not text[blk_line_start:open_blk].strip():
                    cur = blk_line_start
                    continue
        break
    return cur


def _scan_and_strip_ts_calls(content: str) -> tuple[str, set[str], set[str]]:
    """Comment/string-aware single-pass TS/JS test scanner returning (stripped_code, active_titles, all_titles)."""
    if not _TS_DISABLED_CALL_START_RE.search(content) and not _TS_DESCRIBE_TITLE_RE.search(content):
        return content, set(), set()

    n = len(content)
    pos = 0
    last_emit = 0
    chunks: list[str] = []
    saw_disabled_or_suite = False
    active_titles: set[str] = set()
    all_titles: set[str] = set()

    while pos < n:
        ch = content[pos]
        if ch == "/" and pos + 1 < n:
            nxt = content[pos + 1]
            if nxt == "/":
                nl = content.find("\n", pos + 2)
                pos = n if nl == -1 else nl + 1
                continue
            if nxt == "*":
                end_blk = content.find("*/", pos + 2)
                pos = n if end_blk == -1 else end_blk + 2
                continue
        if ch in ("'", '"'):
            q = ch
            pos += 1
            while pos < n and content[pos] not in ("\r", "\n"):
                if content[pos] == "\\" and pos + 1 < n:
                    pos += 2
                    continue
                if content[pos] == q:
                    pos += 1
                    break
                pos += 1
            continue
        if ch == "`":
            pos += 1
            while pos < n:
                if content[pos] == "\\" and pos + 1 < n:
                    pos += 2
                    continue
                if content[pos] == "`":
                    pos += 1
                    break
                pos += 1
            continue

        if ch in ("t", "i", "d", "x") and (pos == 0 or not (content[pos - 1].isalnum() or content[pos - 1] in "_$.")):
            m_dis = _TS_DISABLED_CALL_START_RE.match(content, pos)
            if m_dis is not None:
                saw_disabled_or_suite = True
                line_start = max(last_emit, content.rfind("\n", 0, pos) + 1)
                if not content[line_start:pos].strip():
                    drop_start = _rewind_ts_attached_comment_lines(content, line_start, last_emit)
                else:
                    drop_start = pos
                open_paren = m_dis.end() - 1
                depth = 0
                idx = open_paren
                quote: str | None = None
                while idx < n:
                    c = content[idx]
                    if quote is not None:
                        if c == "\\" and idx + 1 < n:
                            idx += 2
                            continue
                        if c == quote or (quote in ("'", '"') and c in ("\r", "\n")):
                            quote = None
                    else:
                        if c == "/" and idx + 1 < n and content[idx + 1] == "/":
                            nl = content.find("\n", idx + 2)
                            idx = n if nl == -1 else nl + 1
                            continue
                        if c == "/" and idx + 1 < n and content[idx + 1] == "*":
                            end_blk = content.find("*/", idx + 2)
                            idx = n if end_blk == -1 else end_blk + 2
                            continue
                        if c in ("'", '"', "`"):
                            quote = c
                        elif c == "(":
                            depth += 1
                        elif c == ")":
                            depth -= 1
                            if depth == 0:
                                idx += 1
                                break
                    idx += 1
                disabled_span = content[pos:idx]
                for m_inner in _TS_DISABLED_OR_SUITE_CALL_RE.finditer(disabled_span):
                    all_titles.add(m_inner.group(1)[1:-1])
                for m_inner_act in _TS_ACTIVE_CALL_RE.finditer(disabled_span):
                    all_titles.add(m_inner_act.group(1)[1:-1])
                chunks.append(content[last_emit:drop_start])
                last_emit = idx
                pos = idx
                continue

            m_desc = _TS_DESCRIBE_TITLE_RE.match(content, pos)
            if m_desc is not None:
                saw_disabled_or_suite = True
                raw_lit = content[pos + len(m_desc.group(1)) : m_desc.end()]
                all_titles.add(raw_lit[1:-1])
                line_start = max(last_emit, content.rfind("\n", 0, pos) + 1)
                if not content[line_start:pos].strip():
                    drop_start = _rewind_ts_attached_comment_lines(content, line_start, last_emit)
                    indent_ws = content[line_start:pos]
                else:
                    drop_start = pos
                    indent_ws = ""
                chunks.append(content[last_emit:drop_start])
                chunks.append(f'{indent_ws}{m_desc.group(1)}""')
                last_emit = m_desc.end()
                pos = m_desc.end()
                continue

            m_act = _TS_ACTIVE_CALL_RE.match(content, pos)
            if m_act is not None:
                act_title = m_act.group(1)[1:-1]
                active_titles.add(act_title)
                all_titles.add(act_title)
                pos = m_act.end()
                continue

        pos += 1

    if not saw_disabled_or_suite:
        return content, active_titles, set()
    if not active_titles:
        return "", set(), all_titles
    chunks.append(content[last_emit:])
    return "".join(chunks), active_titles, all_titles


def _strip_ts_disabled_and_suite_calls(content: str) -> str:
    """Strip disabled TS/JS test calls (test.skip/todo/fixme, xit, xtest) and suite-only describe blocks for regex fallback."""
    stripped, _, _ = _scan_and_strip_ts_calls(content)
    return stripped


def _filter_valid_test_functions(file_path: str, file_content: str, funcs: dict[str, str]) -> dict[str, str]:
    """Filter out TS/JS disabled modifiers (.skip, .todo, .fixme, xit, xtest, describe.skip) and bare describe(...) wrappers."""
    if Path(file_path).suffix.lower() not in _TS_JS_EXTS:
        return funcs
    _, active_titles, all_titles = _scan_and_strip_ts_calls(file_content)
    rejected_titles = (all_titles - active_titles) if all_titles else set()
    return {
        fname: fbody
        for fname, fbody in funcs.items()
        if fname not in rejected_titles and not _is_disabled_or_suite_ts_slice(fbody)
    }


def _build_cached_test_file_entry(
    rel: str,
    tcontent: str,
    mtime_ns: int,
    sha256: str,
    ast_idx: Any,
) -> tuple[_CachedTestFile, str, str]:
    """Extract test functions and file-level tokens in a single AST pass for caching."""
    raw_functions, raw_file_tokens, _, _ = extract_test_file_cache_payload(rel, tcontent, ast_idx)
    is_ts_js = Path(rel).suffix.lower() in _TS_JS_EXTS
    if is_ts_js:
        stripped_ts, active_titles, all_titles = _scan_and_strip_ts_calls(tcontent)
        has_ts_disabled_or_suite = stripped_ts != tcontent
        rejected_titles = (all_titles - active_titles) if has_ts_disabled_or_suite else set()
    else:
        stripped_ts = tcontent
        has_ts_disabled_or_suite = False
        rejected_titles = set()

    functions: dict[str, list[str]] = {}
    for fname, toks in raw_functions.items():
        if fname in rejected_titles:
            continue
        norm_toks = _normalize_inv_tokens(toks)
        if norm_toks:
            functions[fname] = norm_toks

    if has_ts_disabled_or_suite:
        allowed_ts_tokens = set(_EXACT_INV_OR_POL_RE.findall(stripped_ts))
        for fn_toks in functions.values():
            allowed_ts_tokens.update(fn_toks)
        file_tokens_list = [t for t in _normalize_inv_tokens(raw_file_tokens) if t in allowed_ts_tokens]
    else:
        file_tokens_list = _normalize_inv_tokens(raw_file_tokens)

    functions_json = orjson.dumps(functions, option=orjson.OPT_SORT_KEYS).decode("utf-8")
    file_tokens_json = orjson.dumps(sorted(file_tokens_list)).decode("utf-8")
    entry = _CachedTestFile(
        file_path=rel,
        mtime_ns=mtime_ns,
        sha256=sha256,
        functions=functions,
        file_tokens=set(file_tokens_list),
    )
    return entry, functions_json, file_tokens_json


def _load_or_update_test_binding_cache(
    repo_root: Path,
    eidos_dir: Path | None = None,
    *,
    repo_config: EidosConfig | None = None,
) -> dict[str, _CachedTestFile]:
    """Stat polyglot test files and load or incrementally update test_binding_cache in eidos/.cache/index.db."""
    root = repo_root.resolve()
    if not root.exists():
        return {}

    if eidos_dir is None:
        effective_eidos = (root / "eidos").resolve()
    elif not eidos_dir.is_absolute():
        effective_eidos = (root / eidos_dir).resolve()
    else:
        effective_eidos = eidos_dir.resolve()
    db_path = effective_eidos / ".cache" / "index.db"

    cfg = (
        repo_config
        if repo_config is not None
        else load_repo_config_with_errors(eidos_dir=effective_eidos, repo_root=root)[0]
    )
    ws_exclude = cfg.workspace.exclude
    pkg_paths = _discover_container_package_paths(effective_eidos) if effective_eidos.is_dir() else None

    cached_rows: dict[str, sqlite3.Row] = {}
    if effective_eidos.exists():
        cached_rows = load_test_binding_cache(db_path)

    discovered: list[tuple[str, Path, int]] = []
    used_git_tracked = False
    if find_git_root(root) is not None:
        tracked_rels = get_tracked_files(root, eidos_dir=effective_eidos, repo_config=cfg)
        if tracked_rels:
            used_git_tracked = True
            for rel in tracked_rels:
                rel_norm = rel.replace("\\", "/")
                rel_parts = Path(rel_norm).parts
                if any(d in STANDARD_EXCLUDED_DIRS or d.startswith(".") for d in rel_parts[:-1]):
                    continue
                file_path = root / rel_norm
                if is_polyglot_test_file(
                    Path(rel_norm),
                    repo_root=root,
                    package_paths=pkg_paths,
                    eidos_dir=effective_eidos,
                    repo_config=cfg,
                ):
                    try:
                        mtime_ns = file_path.stat().st_mtime_ns
                    except OSError:
                        continue
                    discovered.append((rel_norm, file_path, mtime_ns))

    if not used_git_tracked:
        nested_roots = set(discover_nested_subproject_roots(root, repo_config=cfg))
        for dirpath, dirnames, filenames in os.walk(root):
            cur = Path(dirpath)
            next_dirs: list[str] = []
            for d in dirnames:
                child = cur / d
                if d in STANDARD_EXCLUDED_DIRS or d.startswith(".") or child.resolve() in nested_roots:
                    continue
                if ws_exclude:
                    try:
                        rel_child = child.relative_to(root).as_posix()
                    except ValueError:
                        rel_child = d
                    if _is_dir_excluded_by_patterns(rel_child, ws_exclude):
                        continue
                next_dirs.append(d)
            dirnames[:] = next_dirs
            for fn in filenames:
                file_path = cur / fn
                rel = str(file_path.relative_to(root)).replace("\\", "/")
                if ws_exclude and is_excluded_by_config(rel, ws_exclude):
                    continue
                if is_polyglot_test_file(
                    Path(rel),
                    repo_root=root,
                    package_paths=pkg_paths,
                    eidos_dir=effective_eidos,
                    repo_config=cfg,
                ):
                    try:
                        mtime_ns = file_path.stat().st_mtime_ns
                    except OSError:
                        continue
                    discovered.append((rel, file_path, mtime_ns))

    result: dict[str, _CachedTestFile] = {}
    seen_rels: set[str] = set()
    to_upsert: list[tuple[str, int, str, str, str]] = []
    ast_idx: Any = None

    for rel, file_path, mtime_ns in sorted(discovered, key=lambda item: item[0]):
        seen_rels.add(rel)
        row = cached_rows.get(rel)
        if row is not None and row["mtime_ns"] == mtime_ns:
            with contextlib.suppress(ValueError, TypeError, KeyError):
                raw_fn_map = orjson.loads(row["functions_json"])
                norm_fn_map = {k: nt for k, v in raw_fn_map.items() if (nt := _normalize_inv_tokens(v))}
                result[rel] = _CachedTestFile(
                    file_path=rel,
                    mtime_ns=mtime_ns,
                    sha256=row["sha256"],
                    functions=norm_fn_map,
                    file_tokens=set(_normalize_inv_tokens(orjson.loads(row["file_tokens_json"]))),
                )
                continue

        try:
            raw_bytes = file_path.read_bytes()
        except OSError:
            continue
        sha256 = hashlib.sha256(raw_bytes).hexdigest()

        if row is not None and row["sha256"] == sha256:
            with contextlib.suppress(ValueError, TypeError, KeyError):
                raw_fn_map = orjson.loads(row["functions_json"])
                norm_fn_map = {k: nt for k, v in raw_fn_map.items() if (nt := _normalize_inv_tokens(v))}
                result[rel] = _CachedTestFile(
                    file_path=rel,
                    mtime_ns=mtime_ns,
                    sha256=sha256,
                    functions=norm_fn_map,
                    file_tokens=set(_normalize_inv_tokens(orjson.loads(row["file_tokens_json"]))),
                )
                to_upsert.append(
                    (
                        rel,
                        mtime_ns,
                        sha256,
                        row["functions_json"],
                        row["file_tokens_json"],
                    )
                )
                continue

        if ast_idx is None:
            from eidos.core.index.ast_indexer import get_ast_indexer

            ast_idx = get_ast_indexer()

        tcontent = raw_bytes.decode("utf-8", errors="replace")
        entry, functions_json, file_tokens_json = _build_cached_test_file_entry(
            rel, tcontent, mtime_ns, sha256, ast_idx
        )
        result[rel] = entry
        to_upsert.append(
            (
                rel,
                mtime_ns,
                sha256,
                functions_json,
                file_tokens_json,
            )
        )

    deleted_keys = [k for k in cached_rows if k not in seen_rels]
    if effective_eidos.exists() and (to_upsert or deleted_keys):
        save_test_binding_cache(db_path, to_upsert, deleted_keys)

    return result


def _verify_single_invariant(
    iid: str,
    tb: str | None,
    repo_root: Path,
    all_tests_content: dict[str, Any],
    inv_to_test_funcs: dict[str, list[str]],
    ast_idx: Any = None,
    *,
    repo_config: EidosConfig | None = None,
) -> list[str]:
    """Strictly verify static invariant coverage against test_binding (file::func or file) or test suite."""
    uses_cached_entries = (
        any(isinstance(v, _CachedTestFile) for v in all_tests_content.values()) or not all_tests_content
    )
    pattern: re.Pattern[str] | None = None

    if tb:
        parts = [p.strip() for p in tb.split("::") if p.strip()]
        if not parts:
            return []
        tb_file = parts[0].replace("\\", "/")
        tb_func = "::".join(parts[1:]) if len(parts) > 1 else None
        root_res = repo_root.resolve()
        try:
            tb_path = (repo_root / tb_file).resolve()
            norm_tb = tb_path.relative_to(root_res).as_posix()
        except (OSError, ValueError):
            return []
        if repo_config is not None:
            if repo_config.workspace.exclude and is_excluded_by_config(norm_tb, repo_config.workspace.exclude):
                return []
            if repo_config.workspace.tests.exclude and is_excluded_by_config(
                norm_tb, repo_config.workspace.tests.exclude
            ):
                return []
        if not tb_path.exists():
            return []

        entry = all_tests_content.get(tb_file)
        if entry is None:
            try:
                raw_bytes = tb_path.read_bytes()
                tcontent = raw_bytes.decode("utf-8", errors="replace")
            except OSError:
                return []
            if uses_cached_entries:
                if ast_idx is None:
                    from eidos.core.index.ast_indexer import get_ast_indexer

                    ast_idx = get_ast_indexer()
                st_mtime_ns = tb_path.stat().st_mtime_ns if tb_path.exists() else 0
                sha256 = hashlib.sha256(raw_bytes).hexdigest()
                entry, _, _ = _build_cached_test_file_entry(tb_file, tcontent, st_mtime_ns, sha256, ast_idx)
                all_tests_content[tb_file] = entry
            else:
                all_tests_content[tb_file] = tcontent
                entry = tcontent

        if isinstance(entry, _CachedTestFile):
            if tb_func:
                candidate_token_lists: list[list[str]] = []
                if tb_func in entry.functions:
                    candidate_token_lists.append(entry.functions[tb_func])
                elif "::" not in tb_func and Path(tb_file).suffix.lower() != ".php":
                    suffix = f"::{parts[-1]}"
                    candidate_token_lists.extend(
                        toks for k, toks in entry.functions.items() if k == parts[-1] or k.endswith(suffix)
                    )
                if not candidate_token_lists:
                    return []
                if not any(iid in toks for toks in candidate_token_lists):
                    return []
                return list(dict.fromkeys([f"{tb_file}::{tb_func}", *inv_to_test_funcs.get(iid, [])]))
            if iid in entry.file_tokens:
                return list(dict.fromkeys([tb_file, *inv_to_test_funcs.get(iid, [])]))
            return []

        file_content = str(entry)
        pattern = _inv_token_pattern(iid)
        if tb_func:
            if ast_idx is None:
                from eidos.core.index.ast_indexer import get_ast_indexer

                ast_idx = get_ast_indexer()
            funcs = _filter_valid_test_functions(
                tb_file, file_content, ast_idx.list_test_functions(tb_file, file_content)
            )
            candidate_bodies: list[str] = []
            if tb_func in funcs:
                candidate_bodies.append(funcs[tb_func])
            elif "::" not in tb_func and Path(tb_file).suffix.lower() != ".php":
                suffix = f"::{parts[-1]}"
                candidate_bodies.extend(body for k, body in funcs.items() if k == parts[-1] or k.endswith(suffix))
            if not candidate_bodies:
                return []
            if not any(pattern.search(body) for body in candidate_bodies):
                return []
            return list(dict.fromkeys([f"{tb_file}::{tb_func}", *inv_to_test_funcs.get(iid, [])]))
        if Path(tb_file).suffix.lower() == ".php":
            from eidos.core.index.ast_indexer import extract_test_file_cache_payload

            _, php_tokens, _, _ = extract_test_file_cache_payload(tb_file, file_content, ast_idx)
            return list(dict.fromkeys([tb_file, *inv_to_test_funcs.get(iid, [])])) if iid in php_tokens else []
        cleaned_file_content = _strip_commented_out_code_blocks(file_content, tb_file)
        searchable_content = (
            _strip_ts_disabled_and_suite_calls(cleaned_file_content)
            if Path(tb_file).suffix.lower() in _TS_JS_EXTS
            else cleaned_file_content
        )
        if pattern.search(searchable_content):
            return list(dict.fromkeys([tb_file, *inv_to_test_funcs.get(iid, [])]))
        return []

    matching = list(inv_to_test_funcs.get(iid, []))
    if not matching:
        for tpath, entry in all_tests_content.items():
            if isinstance(entry, _CachedTestFile):
                if iid in entry.file_tokens:
                    matching.append(tpath)
            else:
                if pattern is None:
                    pattern = _inv_token_pattern(iid)
                if Path(tpath).suffix.lower() == ".php":
                    from eidos.core.index.ast_indexer import extract_test_file_cache_payload

                    _, php_tokens, _, _ = extract_test_file_cache_payload(tpath, str(entry), ast_idx)
                    if iid in php_tokens:
                        matching.append(tpath)
                    continue
                cleaned_str = _strip_commented_out_code_blocks(str(entry), tpath)
                searchable = (
                    _strip_ts_disabled_and_suite_calls(cleaned_str)
                    if Path(tpath).suffix.lower() in _TS_JS_EXTS
                    else cleaned_str
                )
                if pattern.search(searchable):
                    matching.append(tpath)
    return matching


def _collect_pre_apply_delta_invariant_ids(eidos_dir: Path | None, repo_root: Path) -> set[str]:
    """Collect INV-* tokens declared in active pre-apply SpecDeltas (proposed | in_review | approved | draft)."""
    from eidos.core.spec.parser import extract_frontmatter, split_frontmatter_and_body

    target_eidos = eidos_dir if eidos_dir is not None else (repo_root / "eidos")
    deltas_dir = target_eidos / "deltas"
    if not deltas_dir.is_dir():
        return set()
    declared_ids: set[str] = set()
    for delta_path in sorted(deltas_dir.glob("*.adoc")):
        if delta_path.name.lower() == "readme.adoc" or delta_path.name.startswith("_") or delta_path.is_symlink():
            continue
        with contextlib.suppress(OSError):
            raw = delta_path.read_text(encoding="utf-8", errors="replace")
            fm_dict, _, _ = extract_frontmatter(raw)
            if not isinstance(fm_dict, dict):
                continue
            status = str(fm_dict.get("status") or "proposed").strip().lower()
            if status in ("proposed", "in_review", "approved", "draft"):
                fm_raw, _ = split_frontmatter_and_body(raw)
                if fm_raw:
                    declared_ids.update(_EXACT_INV_RE.findall(fm_raw))
    return declared_ids


def detect_orphan_invariants(
    repo_root: Path,
    known_invariant_ids: set[str],
    all_tests_content: dict[str, str] | None = None,
    eidos_dir: Path | None = None,
    *,
    cached_tests: dict[str, _CachedTestFile] | None = None,
    repo_config: EidosConfig | None = None,
) -> list[tuple[str, str]]:
    """Find INV-* tokens referenced in tests that do not exist in any living specification."""
    from eidos.core.index.ast_indexer import get_ast_indexer

    effective_known_ids = set(known_invariant_ids) | _collect_pre_apply_delta_invariant_ids(eidos_dir, repo_root)
    orphans: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    if all_tests_content is None:
        if cached_tests is None:
            cached_tests = _load_or_update_test_binding_cache(
                repo_root,
                eidos_dir=eidos_dir,
                repo_config=repo_config,
            )
        for tpath, entry in sorted(cached_tests.items()):
            qualified_invs_by_suffix: dict[str, set[str]] = {}
            for fname, fn_tokens in entry.functions.items():
                if "::" in fname:
                    sfx = fname.rsplit("::", 1)[-1]
                    invs = [m for t in fn_tokens for m in _EXACT_INV_RE.findall(str(t))]
                    qualified_invs_by_suffix.setdefault(sfx, set()).update(invs)
            for fname, fn_tokens in entry.functions.items():
                accounted = qualified_invs_by_suffix.get(fname, set()) if "::" not in fname else set()
                invs = [m for t in fn_tokens for m in _EXACT_INV_RE.findall(str(t))]
                for inv_id in invs:
                    if inv_id in accounted:
                        continue
                    if inv_id not in effective_known_ids and not _NUMERIC_INVOICE_ID_RE.match(inv_id):
                        key = (inv_id, f"{tpath}::{fname}")
                        if key not in seen:
                            seen.add(key)
                            orphans.append(key)
        return orphans

    ast_idx = get_ast_indexer()

    for tpath, tcontent in sorted(all_tests_content.items()):
        cleaned_content = _strip_commented_out_code_blocks(tcontent, tpath)
        has_fixture = "eidos:fixture" in cleaned_content
        funcs = _filter_valid_test_functions(
            tpath, cleaned_content, ast_idx.list_test_functions(tpath, cleaned_content)
        )
        func_invs: dict[str, list[str]] = {}
        for fname, fslice in funcs.items():
            if has_fixture and _has_function_level_fixture(fslice, _EXACT_INV_RE, rel_path=tpath):
                func_invs[fname] = []
                continue
            invs_in_fn: list[str] = []
            for line in fslice.splitlines():
                if has_fixture and "eidos:fixture" in line:
                    continue
                for inv_id in _EXACT_INV_RE.findall(line):
                    if inv_id not in invs_in_fn:
                        invs_in_fn.append(inv_id)
            func_invs[fname] = invs_in_fn
        qualified_invs_by_suffix = {}
        for fname, inv_list in func_invs.items():
            if "::" in fname:
                sfx = fname.rsplit("::", 1)[-1]
                qualified_invs_by_suffix.setdefault(sfx, set()).update(inv_list)
        for fname, inv_list in func_invs.items():
            accounted = qualified_invs_by_suffix.get(fname, set()) if "::" not in fname else set()
            for inv_id in inv_list:
                if inv_id in accounted:
                    continue
                if inv_id not in effective_known_ids and not _NUMERIC_INVOICE_ID_RE.match(inv_id):
                    key = (inv_id, f"{tpath}::{fname}")
                    if key not in seen:
                        seen.add(key)
                        orphans.append(key)

    return orphans


def extract_invariants_and_verify(
    eidos_dir: Path,
    repo_root: Path,
    *,
    cached_tests: dict[str, _CachedTestFile] | None = None,
    repo_config: EidosConfig | None = None,
) -> list[InvariantTrace]:
    """Extract all invariants declared in capabilities, policies, containers, and C4 components, and strictly verify static test bindings."""
    invariants: list[InvariantTrace] = []
    eff_cfg = (
        repo_config
        if repo_config is not None
        else load_repo_config_with_errors(eidos_dir=eidos_dir, repo_root=repo_root)[0]
    )

    if cached_tests is None:
        cached_tests = _load_or_update_test_binding_cache(
            repo_root,
            eidos_dir=eidos_dir,
            repo_config=eff_cfg,
        )

    inv_to_test_funcs: dict[str, list[str]] = {}
    for entry in cached_tests.values():
        for fname, fn_tokens in entry.functions.items():
            ident = f"{entry.file_path}::{fname}"
            for ref in fn_tokens:
                inv_to_test_funcs.setdefault(ref, []).append(ident)

    def _spec_rel(path: Path) -> str:
        return str(path.relative_to(repo_root) if path.is_relative_to(repo_root) else path)

    def _record(inv: Any, spec_path: Path, spec_id: str, doc_status: str = "active") -> None:
        iid = getattr(inv, "id", None) if not isinstance(inv, dict) else inv.get("id")
        if not iid:
            return
        tb = (
            (inv.effective_test_binding() or None)
            if hasattr(inv, "effective_test_binding")
            else inv.get("test_binding")
        )
        rule = (getattr(inv, "rule", None) or "") if not isinstance(inv, dict) else inv.get("rule", "")
        is_pending_draft_tbd = doc_status in ("draft", "planned") and str(tb or "").strip().upper() == "TBD"
        matching = _verify_single_invariant(iid, tb, repo_root, cached_tests, inv_to_test_funcs, repo_config=eff_cfg)
        invariants.append(
            InvariantTrace(
                invariant_id=iid,
                rule=rule,
                spec_path=_spec_rel(spec_path),
                spec_id=spec_id,
                test_binding=tb,
                has_test_coverage=bool(matching) or is_pending_draft_tbd,
                matching_tests=matching,
            )
        )

    resolved_repo_root = repo_root.resolve()
    resolved_eidos_dir = eidos_dir.resolve()
    db_path = resolved_eidos_dir / ".cache" / "index.db"
    cached_rows = load_spec_validation_cache(db_path) if db_path.exists() else {}

    scan_roots: list[tuple[str, tuple[str, ...]]] = [
        ("domains", ("product/capability", "product/domain")),
        ("policies", ("product/policy",)),
        ("architecture", ("tech/component", "tech/container")),
        ("design", ("design/ui-component", "design/system", "design/client", "design/screen", "design/flow")),
    ]
    for sub_dir, doc_types in scan_roots:
        root_dir = eidos_dir / sub_dir
        if not root_dir.exists():
            continue
        for spec_path in sorted(root_dir.rglob("*.adoc")):
            if spec_path.name.lower() == "readme.adoc" or spec_path.name.startswith("_") or spec_path.is_symlink():
                continue
            res_spec = spec_path.resolve()
            rel_key: str | None = None
            for base in (resolved_repo_root, resolved_eidos_dir):
                try:
                    cand = str(res_spec.relative_to(base)).replace("\\", "/")
                    if cand in cached_rows:
                        rel_key = cand
                        break
                except ValueError:
                    continue
            try:
                doc, _, _ = get_cached_spec_document(
                    spec_path,
                    cached_row=cached_rows.get(rel_key) if rel_key else None,
                )
            except OSError:
                continue
            if doc is None:
                continue
            doc_type = doc.doc_type
            doc_id = doc.doc_id
            if doc_type not in doc_types:
                continue
            model = doc.model
            doc_status = str(model.status or "active").strip().lower()
            if doc_status in ("deprecated", "archived", "rejected", "superseded"):
                continue
            inv_list = [*model.invariants, *model.technical.invariants]
            seen_doc_invs: set[str] = set()
            for inv in inv_list:
                iid = getattr(inv, "id", None) if not isinstance(inv, dict) else inv.get("id")
                if iid and iid in seen_doc_invs:
                    continue
                if iid:
                    seen_doc_invs.add(iid)
                _record(inv, spec_path, doc_id, doc_status=doc_status)

    return invariants


def get_living_specs_catalog(eidos_dir: Path, repo_root: Path | None = None) -> dict[str, list[dict]]:
    """Generate a clean, token-efficient catalog of living capabilities, components, and policies for agents."""
    catalog: dict[str, list[dict]] = {
        "capabilities": [],
        "components": [],
        "contracts": [],
        "policies": [],
    }

    effective_root = (repo_root or Path.cwd()).resolve()
    resolved_eidos = (effective_root / eidos_dir).resolve() if not eidos_dir.is_absolute() else eidos_dir.resolve()
    if not resolved_eidos.exists():
        return catalog

    try:
        eidos_prefix = str(resolved_eidos.relative_to(effective_root)).replace("\\", "/").strip("/") or "eidos"
    except ValueError:
        eidos_prefix = resolved_eidos.name or "eidos"

    from eidos.core.index.graph_index import get_architectural_index

    idx = get_architectural_index(repo_root=effective_root, eidos_dir=resolved_eidos)
    entities = idx.get_entities()

    for ent in entities:
        dtype = ent.get("type", "")
        eid = ent.get("id", "")
        title = ent.get("title", "")
        file_p = Path(ent.get("file_path", ""))
        if file_p.is_relative_to(resolved_eidos):
            rel = str(file_p.relative_to(resolved_eidos)).replace("\\", "/")
        elif file_p.is_relative_to(eidos_dir):
            rel = str(file_p.relative_to(eidos_dir)).replace("\\", "/")
        else:
            rel = str(file_p).replace("\\", "/")
        spec_path = f"{eidos_prefix}/{rel}" if not rel.startswith(f"{eidos_prefix}/") else rel

        if dtype == "product/capability":
            catalog["capabilities"].append(
                {
                    "id": eid,
                    "title": title,
                    "domain": ent.get("domain", ""),
                    "jtbd": "",
                    "path": spec_path,
                }
            )
        elif dtype in ("tech/container", "tech/component"):
            catalog["components"].append(
                {
                    "id": eid,
                    "title": ent.get("title", title),
                    "source_path": ent.get("source_path", ""),
                    "runtime": ent.get("runtime", ""),
                    "path": spec_path,
                }
            )
        elif dtype == "tech/contract":
            catalog["contracts"].append(
                {
                    "id": eid,
                    "title": title,
                    "protocol": ent.get("protocol", ""),
                    "container": ent.get("container", ""),
                    "path": spec_path,
                }
            )
        elif dtype == "product/policy":
            catalog["policies"].append(
                {
                    "id": eid,
                    "title": title,
                    "category": ent.get("category", ""),
                    "severity": ent.get("severity", ""),
                    "path": spec_path,
                }
            )

    return catalog


def recommend_invariants_for_unbound_tests(
    index_or_repo_root: Any,
    unbound_tests: list[str | dict[str, Any]] | None = None,
    *,
    eidos_dir: Path | None = None,
    top_k: int = 3,
    use_semantic: bool = True,
) -> dict[str, list[dict[str, Any]]]:
    """Recommend candidate ``INV-*`` bindings for unbound test functions using de-compounded BM25 + optional Hybrid RRF."""
    from eidos.core.index.ast_indexer import INVARIANT_PATTERN
    from eidos.core.index.fts_query import split_identifier
    from eidos.core.index.graph_index import ArchitecturalIndex, get_architectural_index

    if isinstance(index_or_repo_root, ArchitecturalIndex):
        idx = index_or_repo_root
        repo_root = idx.root
        resolved_eidos = idx.eidos_dir
    else:
        repo_root = Path(index_or_repo_root).resolve()
        resolved_eidos = (
            (repo_root / eidos_dir).resolve()
            if eidos_dir is not None and not eidos_dir.is_absolute()
            else (eidos_dir.resolve() if eidos_dir is not None else (repo_root / "eidos").resolve())
        )
        idx = get_architectural_index(repo_root=repo_root, eidos_dir=resolved_eidos)

    test_targets: list[tuple[str, str, str, str]] = []
    if unbound_tests is None:
        from eidos.core.index.ast_indexer import get_ast_indexer

        idx._ensure_synced()
        conn = idx._get_connection()
        ast_idx = get_ast_indexer()
        rows = conn.execute("SELECT file_path, functions_json FROM test_binding_cache ORDER BY file_path;").fetchall()
        if rows:
            for r in rows:
                tpath = str(r[0] or "")
                if not tpath:
                    continue
                try:
                    funcs_map = orjson.loads(r[1] or "{}")
                except (TypeError, ValueError):
                    funcs_map = {}
                abs_test = repo_root / tpath
                raw_funcs: dict[str, str] = {}
                if abs_test.is_file():
                    try:
                        raw_funcs = ast_idx.list_test_functions(
                            tpath, abs_test.read_text(encoding="utf-8", errors="replace")
                        )
                    except OSError:
                        raw_funcs = {}
                candidate_names = sorted(set(raw_funcs.keys()) | set(funcs_map.keys()))
                for fname in candidate_names:
                    if "::" in fname:
                        continue
                    fn_tokens = funcs_map.get(fname, [])
                    if any(INVARIANT_PATTERN.fullmatch(t) for t in fn_tokens):
                        continue
                    test_targets.append((f"{tpath}::{fname}", tpath, fname, ""))
        else:
            cached_tests = _load_or_update_test_binding_cache(repo_root, eidos_dir=resolved_eidos)
            for tpath, entry in sorted(cached_tests.items()):
                abs_test = repo_root / tpath
                raw_funcs = {}
                if abs_test.is_file():
                    try:
                        raw_funcs = ast_idx.list_test_functions(
                            tpath, abs_test.read_text(encoding="utf-8", errors="replace")
                        )
                    except OSError:
                        raw_funcs = {}
                candidate_names = sorted(set(raw_funcs.keys()) | set(entry.functions.keys()))
                for fname in candidate_names:
                    if "::" in fname:
                        continue
                    fn_tokens = entry.functions.get(fname, [])
                    if any(INVARIANT_PATTERN.fullmatch(t) for t in fn_tokens):
                        continue
                    test_targets.append((f"{tpath}::{fname}", tpath, fname, ""))
    else:
        for item in unbound_tests:
            if isinstance(item, str):
                ref = item.strip()
                if "::" in ref:
                    tpath, fname = ref.split("::", 1)
                else:
                    tpath, fname = "", ref
                test_targets.append((ref, tpath, fname, ""))
            elif isinstance(item, dict):
                ref = str(item.get("test_ref") or item.get("id") or item.get("function") or "").strip()
                tpath = str(item.get("file_path") or (ref.split("::", 1)[0] if "::" in ref else "")).strip()
                fname = str(item.get("function") or (ref.split("::", 1)[-1] if "::" in ref else ref)).strip()
                extra = str(item.get("docstring") or item.get("description") or item.get("query") or "").strip()
                if not ref:
                    ref = f"{tpath}::{fname}" if tpath else fname
                test_targets.append((ref, tpath, fname, extra))

    recommendations: dict[str, list[dict[str, Any]]] = {}
    noise_tokens = {"test", "tests", "verify", "check", "assert", "should", "must", "py", "ts", "js"}
    for ref, tpath, fname, extra in test_targets:
        stem = Path(tpath).stem if tpath else ""
        sub_tokens = [
            tok
            for tok in [*split_identifier(fname), *split_identifier(stem), *split_identifier(extra)]
            if tok and tok not in noise_tokens and len(tok) > 1
        ]
        query_text = " ".join(dict.fromkeys([*sub_tokens, *(extra.split() if extra else [])]))
        if not query_text:
            recommendations[ref] = []
            continue

        hits = idx.query_fts(
            query_text,
            limit=max(top_k * 4, 12),
            include_types=("invariant",),
            use_semantic=use_semantic,
        )
        scored: list[tuple[float, dict[str, Any]]] = []
        for rank_idx, hit in enumerate(hits):
            raw_inv_data = hit.get("data")
            inv_data = raw_inv_data if isinstance(raw_inv_data, dict) else {}
            tb_str = str(inv_data.get("test_binding") or "")
            tb_file = tb_str.split("::", 1)[0] if tb_str else ""
            rrf_val = hit.get("rrf_score")
            base_score = float(rrf_val) if rrf_val is not None else (1.0 / (20.0 + rank_idx + 1))
            if tpath and tb_file and tb_file == tpath:
                base_score += 0.02
            scored.append(
                (
                    base_score,
                    {
                        "id": hit["id"],
                        "rule": hit["title"],
                        "source_id": inv_data.get("source_id", ""),
                        "test_binding": tb_str,
                        "score": round(base_score, 6),
                        "match_source": hit.get("match_source", "lexical"),
                    },
                )
            )
        scored.sort(key=lambda item: (-item[0], item[1]["id"]))
        recommendations[ref] = [entry for _, entry in scored[:top_k]]

    return recommendations
