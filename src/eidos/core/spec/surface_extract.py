"""Path resolution, symbol cache serialization, and Markdown surface span extractors (CMP-ARCHITECTURE-BOUNDARY-VALIDATOR)."""

from __future__ import annotations

import ast
import os
import re
from pathlib import Path
from typing import Any

import orjson

from eidos.core.index.ast_diff import AST_DIFF_EXTS
from eidos.core.spec.contracts.schema import (
    iter_markdown_section_rows,
    split_markdown_table_cells,
    strip_fenced_code_blocks,
)
from eidos.core.spec.models import ENTITY_ID_PREFIXES
from eidos.core.workspace.project import (
    STANDARD_EXCLUDED_DIRS,
    _glob_with_py312_recursive_star,
    _safe_resolve_or_none,
    expand_brace_globs,
    is_dotnet_bin_dir,
)

PUBLIC_SURFACE_EXTRACTOR_VERSION = "12"


def _is_unsafe_relative_path_pattern(pattern: str) -> bool:
    """Return True if ``pattern`` is empty, NUL-containing, absolute/anchored, or contains ``..`` traversal."""
    if not pattern or "\x00" in pattern:
        return True
    norm = pattern.replace("\\", "/")
    if (
        norm.startswith("/")
        or pattern.startswith(("/", "\\"))
        or Path(pattern).is_absolute()
        or Path(norm).is_absolute()
        or bool(Path(pattern).anchor)
        or bool(Path(norm).anchor)
        or (len(norm) >= 2 and norm[0].isalpha() and norm[1] == ":")
    ):
        return True
    return ".." in Path(norm).parts


def _is_within_allowed_roots(candidate: Path, allowed_roots: tuple[Path, ...]) -> bool:
    """Return True iff ``candidate`` safely resolves inside at least one root in ``allowed_roots``."""
    if not allowed_roots:
        return False
    resolved_cand = _safe_resolve_or_none(candidate)
    if resolved_cand is None:
        return False
    return any(resolved_cand.is_relative_to(root) for root in allowed_roots)


def _safe_glob(
    base: Path,
    pattern: str,
    allowed_roots: tuple[Path, ...] | None = None,
) -> list[Path]:
    """Safely expand a relative glob pattern contained within ``allowed_roots`` (or ``base``) without crashing or escaping via symlinks/``..``."""
    if _is_unsafe_relative_path_pattern(pattern):
        return []
    resolved_base = _safe_resolve_or_none(base)
    if resolved_base is None:
        return []
    if allowed_roots is None:
        roots = (resolved_base,)
    else:
        roots = tuple(r for root in allowed_roots if (r := _safe_resolve_or_none(root)) is not None)
        if not roots:
            return []
    matches = _glob_with_py312_recursive_star(base, pattern)
    if not matches and "[" in pattern and any(ch in pattern for ch in ("*", "?")):
        matches = _glob_with_py312_recursive_star(base, pattern.replace("[", "[[]"))
    return [m for m in matches if _is_within_allowed_roots(m, roots)]


def _iter_module_scope_stmts(stmts: list[ast.stmt]):
    """Yield module-scope Python AST statements without entering function or class bodies."""
    for stmt in stmts:
        if isinstance(stmt, ast.If):
            yield from _iter_module_scope_stmts(stmt.body)
            yield from _iter_module_scope_stmts(stmt.orelse)
        elif isinstance(stmt, (ast.Try, ast.TryStar)):
            yield from _iter_module_scope_stmts(stmt.body)
            for handler in stmt.handlers:
                yield from _iter_module_scope_stmts(handler.body)
            yield from _iter_module_scope_stmts(stmt.orelse)
            yield from _iter_module_scope_stmts(stmt.finalbody)
        elif isinstance(stmt, (ast.With, ast.AsyncWith)):
            yield from _iter_module_scope_stmts(stmt.body)
        elif isinstance(stmt, ast.Match):
            for m_case in stmt.cases:
                yield from _iter_module_scope_stmts(m_case.body)
        else:
            yield stmt


def _is_spec_md_path(raw_path: str, resolved_repo: Path | None, resolved_root: Path | None) -> bool:
    """Return True if ``raw_path`` points to an Eidos ``.md`` specification rather than a repo source file."""
    low = raw_path.replace("\\", "/").strip().lower()
    if not low.endswith(".md"):
        return False
    norm = low
    while norm.startswith("./"):
        norm = norm[2:]
    if norm.startswith(("eidos/", ".spec/")):
        return True
    if resolved_root is not None and resolved_repo is not None and resolved_root != resolved_repo:
        cand_repo = _safe_resolve_or_none(resolved_repo / raw_path)
        if cand_repo is not None and cand_repo.is_relative_to(resolved_root):
            return True
        if cand_repo is None or not cand_repo.is_file():
            cand_root = _safe_resolve_or_none(resolved_root / raw_path)
            if cand_root is not None and cand_root.is_relative_to(resolved_root) and cand_root.is_file():
                return True
    return False


def resolve_all_source_paths(repo_root: Path, root_dir: Path, raw_path: str) -> list[Path]:
    """Resolve a non-spec source path or glob pattern (including ``{a,b}`` brace globs) within repository roots."""
    p = raw_path.strip()
    if not p or p.upper() in ("N/A", "TBD", "NONE") or "\x00" in p:
        return []
    resolved_repo = _safe_resolve_or_none(repo_root)
    resolved_root = _safe_resolve_or_none(root_dir)
    if _is_spec_md_path(p, resolved_repo, resolved_root):
        return []
    allowed_roots_list: list[Path] = []
    if resolved_repo is not None:
        allowed_roots_list.append(resolved_repo)
    if resolved_root is not None and (resolved_repo is None or not resolved_root.is_relative_to(resolved_repo)):
        allowed_roots_list.append(resolved_root)
    allowed_roots = tuple(allowed_roots_list)
    if not allowed_roots:
        return []

    resolved: list[Path] = []
    seen: set[Path] = set()
    for expanded in expand_brace_globs(p):
        if _is_unsafe_relative_path_pattern(expanded):
            continue
        if not any(ch in expanded for ch in ("*", "?")):
            matched_literal = False
            for base in (repo_root, root_dir):
                cand = base / expanded
                if cand.exists() and _is_within_allowed_roots(cand, allowed_roots):
                    if cand not in seen:
                        seen.add(cand)
                        resolved.append(cand)
                    matched_literal = True
                    break
            if matched_literal:
                continue
        if any(ch in expanded for ch in ("*", "?", "[")):
            matches = _safe_glob(repo_root, expanded, allowed_roots=allowed_roots) or _safe_glob(
                root_dir, expanded, allowed_roots=allowed_roots
            )
            for m in matches:
                if _is_within_allowed_roots(m, allowed_roots) and m not in seen:
                    seen.add(m)
                    resolved.append(m)
    return resolved


def resolve_source_path(repo_root: Path, root_dir: Path, raw_path: str) -> Path | None:
    """Resolve a non-spec source path or glob pattern against ``repo_root`` or ``root_dir``."""
    matches = resolve_all_source_paths(repo_root, root_dir, raw_path)
    return matches[0] if matches else None


_PUBLIC_SURFACE_SKIP_EXTENSIONS: tuple[str, ...] = (
    ".md",
    ".toml",
    ".adoc",
    ".json",
    ".yaml",
    ".yml",
    ".py",
    ".ts",
    ".tsx",
    ".mts",
    ".cts",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".rs",
    ".go",
    ".cs",
    ".csproj",
    ".fsproj",
    ".vbproj",
    ".sln",
    ".props",
    ".targets",
    ".config",
    ".xml",
    ".xsd",
    ".wsdl",
    ".svc",
    ".aspx",
    ".ascx",
    ".ashx",
    ".asmx",
    ".cshtml",
    ".razor",
    ".rdlc",
    ".resx",
    ".dll",
    ".exe",
    ".pdb",
    ".proto",
    ".graphql",
    ".gql",
    ".java",
    ".kt",
    ".kts",
    ".c",
    ".cpp",
    ".h",
    ".hpp",
    ".rb",
    ".php",
    ".swift",
    ".vue",
    ".svelte",
    ".sql",
    ".sh",
    ".ps1",
    ".bat",
    ".cmd",
    ".css",
    ".scss",
    ".html",
    ".svg",
    ".png",
    ".pdf",
    ".lock",
    ".env",
    ".ini",
    ".cfg",
    ".txt",
    ".csv",
    ".db",
    ".sqlite",
    ".onnx",
)

_PUBLIC_SURFACE_NON_SYMBOL_KEYWORDS: frozenset[str] = frozenset(
    {
        "true",
        "false",
        "null",
        "None",
        "True",
        "False",
        "void",
        "bool",
        "boolean",
        "int",
        "int8",
        "int16",
        "int32",
        "int64",
        "uint",
        "uint32",
        "uint64",
        "long",
        "short",
        "byte",
        "sbyte",
        "float",
        "double",
        "decimal",
        "string",
        "str",
        "char",
        "object",
        "dynamic",
        "any",
        "never",
        "unknown",
        "undefined",
        "self",
        "cls",
        "this",
        "GET",
        "POST",
        "PUT",
        "PATCH",
        "DELETE",
        "HEAD",
        "OPTIONS",
        "SOAP",
        "REST",
        "HTTP",
        "HTTPS",
        "JSON",
        "XML",
        "GRPC",
        "WCF",
    }
)


def _serialize_public_surface_entry(
    pub_result: tuple[set[str], set[str], set[str], dict[str, set[str]], dict[str, set[str]]],
    cmp_result: tuple[set[str], set[str], set[str], dict[str, set[str]], dict[str, set[str]]],
) -> str:
    def _pack(
        entry: tuple[set[str], set[str], set[str], dict[str, set[str]], dict[str, set[str]]],
    ) -> list[Any]:
        syms, clss, meths, cls_meths, bases = entry
        return [
            sorted(syms),
            sorted(clss),
            sorted(meths),
            {k: sorted(v) for k, v in sorted(cls_meths.items())},
            {k: sorted(v) for k, v in sorted(bases.items())},
        ]

    return orjson.dumps([_pack(pub_result), _pack(cmp_result)]).decode("utf-8")


def _deserialize_public_surface_entry(
    payload_json: str,
) -> (
    tuple[
        tuple[set[str], set[str], set[str], dict[str, set[str]], dict[str, set[str]]],
        tuple[set[str], set[str], set[str], dict[str, set[str]], dict[str, set[str]]],
    ]
    | None
):
    try:
        raw = orjson.loads(payload_json)
        if not isinstance(raw, list) or len(raw) != 2:
            return None

        def _unpack(
            arr: Any,
        ) -> tuple[set[str], set[str], set[str], dict[str, set[str]], dict[str, set[str]]]:
            syms, clss, meths, cls_meths, bases = arr
            return (
                set(syms),
                set(clss),
                set(meths),
                {str(k): set(v) for k, v in cls_meths.items()},
                {str(k): set(v) for k, v in bases.items()},
            )

        return _unpack(raw[0]), _unpack(raw[1])
    except (ValueError, TypeError, AttributeError):
        return None


def _strip_public_surface_generics(expr: str) -> str:
    """Strip generic type parameter brackets (<...>, ::<...>, and [...]) from the leading symbol path before '(' or ':' or '='."""
    out: list[str] = []
    i = 0
    n = len(expr)
    while i < n:
        ch = expr[i]
        if ch in ("(", "=") or ch.isspace():
            out.append(expr[i:])
            break
        if ch == ":" and not (i + 1 < n and expr[i + 1] == ":"):
            out.append(expr[i:])
            break
        if ch == ":" and i + 2 < n and expr[i + 1] == ":" and expr[i + 2] == "<":
            depth = 1
            j = i + 3
            while j < n and depth > 0:
                if expr[j] == "<":
                    depth += 1
                elif expr[j] == ">":
                    depth -= 1
                j += 1
            if depth == 0:
                i = j
                continue
        if ch == "<":
            depth = 1
            j = i + 1
            while j < n and depth > 0:
                if expr[j] == "<":
                    depth += 1
                elif expr[j] == ">":
                    depth -= 1
                j += 1
            if depth == 0:
                i = j
                continue
        elif ch == "[":
            inner_start = i + 1
            while inner_start < n and expr[inner_start].isspace():
                inner_start += 1
            if inner_start < n and expr[inner_start] not in (
                "'",
                '"',
                "0",
                "1",
                "2",
                "3",
                "4",
                "5",
                "6",
                "7",
                "8",
                "9",
            ):
                depth = 1
                j = i + 1
                while j < n and depth > 0:
                    if expr[j] == "[":
                        depth += 1
                    elif expr[j] == "]":
                        depth -= 1
                    j += 1
                if depth == 0:
                    i = j
                    continue
        out.append(ch)
        i += 1
    return "".join(out)


def _iter_public_surface_code_files(
    directory: Path,
    allowed_roots: tuple[Path, ...] | None = None,
) -> list[Path]:
    """Walk ``directory`` returning AST source files while pruning build/cache/venv outputs and escaping symlinks."""
    roots = allowed_roots
    if roots is None:
        res_dir = _safe_resolve_or_none(directory)
        roots = (res_dir,) if res_dir is not None else ()
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(str(directory)):
        dirnames[:] = sorted(
            d
            for d in dirnames
            if d not in STANDARD_EXCLUDED_DIRS
            and not d.startswith(".")
            and not (Path(dirpath) / d).is_symlink()
            and not is_dotnet_bin_dir(Path(dirpath) / d)
        )
        for fn in sorted(filenames):
            fp = Path(dirpath) / fn
            if fp.suffix.lower() not in AST_DIFF_EXTS:
                continue
            if roots:
                if not _is_within_allowed_roots(fp, roots):
                    continue
            elif fp.is_symlink():
                continue
            if fp.is_symlink() and not fp.is_file():
                continue
            found.append(fp)
    return found


def _split_list_item_head_and_prose(item_body: str) -> tuple[str, str]:
    """Split a list item into declaration head and trailing prose tail without matching separators inside backticks."""
    in_bt = False
    n = len(item_body)
    i = 0
    while i < n:
        ch = item_body[i]
        if ch == "`":
            in_bt = not in_bt
            i += 1
            continue
        if not in_bt and item_body.startswith((" \u2014 ", " \u2013 ", " -- ", " - ", ": "), i):
            return item_body[:i], item_body[i:]
        i += 1
    return item_body, ""


def _is_explicit_code_span(s: str) -> bool:
    """Return True if a backtick span carries explicit code syntax rather than a bare single-word prose token."""
    if any(ch in s for ch in ("(", "<", "[", "=", ">")) or "::" in s:
        return True
    if "." in s and not s.lower().endswith(_PUBLIC_SURFACE_SKIP_EXTENSIONS):
        return True
    return bool(
        re.match(
            r"^(?:pub(?:\s*\([^)]*\))?|export|default|async|unsafe|const|static|abstract|readonly|override|virtual|inline|def|class|fn|func|function|struct|enum|trait|interface|type|let|var|impl|public|internal)\s+",
            s,
        )
    )


def _split_definition_list_term(line: str) -> tuple[str, str] | None:
    """Split a term-definition item (`term:: desc` or `term;; desc`) outside backticks."""
    in_bt = False
    n = len(line)
    i = 0
    while i < n:
        ch = line[i]
        if ch == "`":
            in_bt = not in_bt
            i += 1
            continue
        if not in_bt and i > 0:
            m_delim = re.match(r"^(?::{2,4}|;;)(?:\s+(.*)|$)", line[i:])
            if m_delim:
                term = line[:i].strip()
                if term:
                    return term, (m_delim.group(1) or "").strip()
        i += 1
    return None


_BOLD_LABEL_BACKTICK_LIST_RE: re.Pattern[str] = re.compile(
    r"^`[^`]+`(?:\s*(?:,|;|/|&|\band\b)\s*`[^`]+`)*(?:\s*\([^)]*\))?\.?$"
)
_NEUTRAL_BASES: frozenset[str] = frozenset(
    {
        "object",
        "ABC",
        "Protocol",
        "Generic",
        "Object",
        "IDisposable",
        "IAsyncDisposable",
        "IEquatable",
        "IComparable",
        "ICloneable",
        "Exception",
        "BaseException",
        "Attribute",
        "Send",
        "Sync",
        "Sized",
        "Copy",
        "Clone",
        "Debug",
        "Default",
        "Serializable",
        "Comparable",
        "AutoCloseable",
        "TypedDict",
        "NamedTuple",
    }
)


def _iter_public_surface_candidate_spans(section_body: str) -> list[str]:
    """Extract symbol candidate backtick spans from '## Public Surface', filtering narrative prose tokens."""
    stripped_blocks = strip_fenced_code_blocks(section_body)
    candidates: list[str] = []
    bt_re = re.compile(r"`([^`]+)`")

    def _maybe_add(raw_span: str, *, require_code_syntax: bool) -> None:
        s = raw_span.strip()
        has_non_php_backslash = "\\" in s and (
            bool(re.match(r"^[A-Za-z]:\\", s))
            or not bool(
                re.match(
                    r"^(?:(?:public|protected|private|static|final|abstract|readonly|const|function|class|interface|trait|enum)\s+)*"
                    r"\\?[A-Za-z_\x80-\xff][\w\x80-\xff\\]*(?:::\$?[\w\x80-\xff]+)?(?:\s*(?:\(|:(?!:)|=|$))",
                    s,
                )
            )
        )
        if (
            not s
            or "/" in s
            or has_non_php_backslash
            or s.startswith(("[", "-", '"', "'", "$", "@", "<"))
            or s in _PUBLIC_SURFACE_NON_SYMBOL_KEYWORDS
        ):
            return
        if "(" not in s and "::" not in s and s.lower().endswith(_PUBLIC_SURFACE_SKIP_EXTENSIONS):
            return
        if require_code_syntax and not _is_explicit_code_span(s) and "\\" not in s:
            return
        candidates.append(s)

    for raw_line, table_cells, _in_table, _is_first in iter_markdown_section_rows(stripped_blocks):
        line = raw_line.strip()
        if not line:
            continue
        if table_cells is not None:
            cells = split_markdown_table_cells(line)
            if cells:
                for m in bt_re.finditer(cells[0]):
                    _maybe_add(m.group(1), require_code_syntax=False)
                for cell in cells[1:]:
                    for m in bt_re.finditer(cell):
                        _maybe_add(m.group(1), require_code_syntax=True)
            continue
        if re.match(r"^###+\s+", line):
            for m in bt_re.finditer(line):
                _maybe_add(m.group(1), require_code_syntax=False)
            continue
        list_m = re.match(r"^(?:[*+-]+|\d+\.)\s+(.*)$", line)
        if list_m:
            head, tail = _split_list_item_head_and_prose(list_m.group(1))
            if not bt_re.search(head) and tail.startswith(": "):
                after_colon = tail[2:].strip()
                sub_head, sub_tail = _split_list_item_head_and_prose(after_colon)
                if _BOLD_LABEL_BACKTICK_LIST_RE.fullmatch(sub_head.strip()):
                    for m in bt_re.finditer(sub_head):
                        _maybe_add(m.group(1), require_code_syntax=False)
                    if sub_tail:
                        for m in bt_re.finditer(sub_tail):
                            _maybe_add(m.group(1), require_code_syntax=True)
                    continue
            for m in bt_re.finditer(head):
                _maybe_add(m.group(1), require_code_syntax=False)
            if tail:
                for m in bt_re.finditer(tail):
                    _maybe_add(m.group(1), require_code_syntax=True)
            continue
        def_split = _split_definition_list_term(line)
        if def_split is not None:
            term_head, term_desc = def_split
            for m in bt_re.finditer(term_head):
                _maybe_add(m.group(1), require_code_syntax=False)
            if term_desc:
                for m in bt_re.finditer(term_desc):
                    _maybe_add(m.group(1), require_code_syntax=True)
            continue
        for m in bt_re.finditer(line):
            _maybe_add(m.group(1), require_code_syntax=True)

    return candidates


_PROSE_CONTRAST_CUE_RE: re.Pattern[str] = re.compile(
    r"\b(?:replaces?|replaced|removed|renamed|instead\s+of|rather\s+than|unlike|deprecated|legacy|rejected|formerly|e\.g\.|for\s+example|such\s+as|never|does\s+not|not\s+exist)\b",
    re.IGNORECASE,
)
_PROSE_ENTITY_PREFIXES: frozenset[str] = frozenset(p.rstrip("-") for p in ENTITY_ID_PREFIXES)
_PROSE_EXTERNAL_TYPES: frozenset[str] = frozenset(
    {
        "Path",
        "Console",
        "Math",
        "Object",
        "String",
        "Date",
        "DateTime",
        "Task",
        "Guid",
        "Results",
        "HttpContext",
        "JsonSerializer",
        "Window",
        "Document",
        "Promise",
        "Array",
        "Map",
        "Set",
        "Error",
        "Response",
        "Request",
        "URL",
        "Process",
        "File",
        "Directory",
        "Environment",
        "Enum",
        "Protocol",
        "ABC",
        "Deno",
        "Router",
        "WebApplication",
        "BaseHTTPRequestHandler",
        "ThreadingHTTPServer",
        "EventSource",
        "URLSearchParams",
        "FormData",
        "JSON",
        "HashMap",
        "BTreeMap",
        "HashSet",
        "BTreeSet",
        "Vec",
        "VecDeque",
        "Option",
        "Result",
        "Arc",
        "Rc",
        "Box",
        "Mutex",
        "RwLock",
        "RefCell",
        "Cell",
        "PathBuf",
        "OsString",
        "Collections",
        "Arrays",
        "Objects",
        "Optional",
        "Stream",
        "CompletableFuture",
        "Executors",
        "Files",
        "Paths",
        "Decimal",
        "UUID",
        "Buffer",
        "Symbol",
        "BigInt",
        "Proxy",
        "Reflect",
        "Intl",
        "Number",
        "Boolean",
        "RegExp",
        "AbortController",
        "Headers",
        "ReadableStream",
        "WritableStream",
        "TextEncoder",
        "TextDecoder",
        "Crypto",
        "Performance",
        "TimeSpan",
        "Regex",
        "Encoding",
        "Enumerable",
        "StringBuilder",
        "MemoryStream",
        "HttpClient",
        "JsonDocument",
        "JsonNode",
    }
)
_PROSE_BUILTIN_CALLS: frozenset[str] = frozenset(
    {
        "print",
        "len",
        "str",
        "int",
        "float",
        "bool",
        "list",
        "dict",
        "set",
        "tuple",
        "open",
        "range",
        "type",
        "isinstance",
        "getattr",
        "setattr",
        "hasattr",
        "super",
        "next",
        "iter",
        "sorted",
        "min",
        "max",
        "sum",
        "any",
        "all",
        "zip",
        "map",
        "filter",
        "enumerate",
        "format",
        "repr",
        "fetch",
        "require",
        "import",
        "export",
        "bm25",
        "Ok",
        "BadRequest",
        "NotFound",
        "Route",
        "Blueprint",
        "APIRouter",
        "FastAPI",
    }
)
