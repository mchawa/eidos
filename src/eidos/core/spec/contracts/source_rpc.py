"""Tree-sitter & Python-AST tRPC, MCP, and JSON-RPC contract parity extractors (CMP-CONTRACT-PARITY-VALIDATOR)."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

from eidos.core.index.ast.preprocess import _parse_python_ast, parse_sg_root
from eidos.core.spec.contracts.schema import (
    check_forward_and_reverse_symbols,
    collect_protocol_source_files,
    format_spec_target_label,
    load_contract_mapping_file,
    strip_markdown_comments,
)
from eidos.core.spec.models import SpecDocument, ValidationReport

_TRPC_EXTS = frozenset({".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"})
_MCP_EXTS = frozenset({".json", ".yaml", ".yml", ".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts"})
_SUPPORTED_RPC_SG_LANGS = frozenset({"typescript", "tsx", "javascript", "python"})
_POLYGLOT_SG_LANG_BY_SUFFIX: dict[str, str] = {
    ".tsx": "tsx",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".cs": "csharp",
}

_TRPC_PROC_VERBS = frozenset({"query", "mutation", "subscription"})
_TRPC_ROUTER_LEAF_RE = re.compile(r"^(?:[A-Za-z_$][A-Za-z0-9_$]*[Rr]outer[A-Za-z0-9_$]*|router)$")
_TRPC_MERGE_LEAF_RE = re.compile(r"^(?:[A-Za-z_$][A-Za-z0-9_$]*[Mm]erge[Rr]outers[A-Za-z0-9_$]*|mergeRouters)$")

_MCP_TOKEN_RE = re.compile(r"^[A-Za-z0-9_./:{}+#?&,*=-]+$")
_JSON_RPC_TOKEN_RE = re.compile(r"^[A-Za-z0-9_./:-]+$")

_MCP_PY_DECORATORS = frozenset({"tool", "resource", "prompt"})
_MCP_PY_REGISTRATIONS = frozenset(
    {"add_tool", "register_tool", "add_resource", "register_resource", "add_prompt", "register_prompt"}
)
_MCP_JS_REGISTRATIONS = frozenset({"tool", "registerTool", "resource", "registerResource", "prompt", "registerPrompt"})

_JSON_RPC_PY_DECORATORS = frozenset({"tool", "method", "rpc_method"})
_JSON_RPC_PY_REGISTRATIONS = frozenset({"register_method", "register_tool", "add_tool"})
_JSON_RPC_JS_REGISTRATIONS = frozenset({"tool", "registerTool", "method", "registerMethod"})


def _sg_lang_for_js_ts(suffix: str) -> str:
    low = suffix.lower()
    if low == ".tsx":
        return "tsx"
    if low in (".ts", ".mts", ".cts"):
        return "typescript"
    return "javascript"


def _sg_parse_rpc_root(raw_text: str, lang: str) -> Any | None:
    """Safely parse ``raw_text`` via ``parse_sg_root`` after verifying ``lang`` against the supported allowlist."""
    if not raw_text or lang not in _SUPPORTED_RPC_SG_LANGS:
        return None
    try:
        return parse_sg_root(raw_text, lang).root()
    except (RuntimeError, ValueError):
        return None


def _sg_tree_has_syntax_error(root: Any) -> bool:
    """Return True if a Tree-sitter AST contains an ``ERROR`` node or missing closing delimiter leaf."""
    if root.find(kind="ERROR") is not None:
        return True
    stack = [root]
    while stack:
        node = stack.pop()
        if node.is_leaf():
            if not node.text() and node.kind() in ("}", ")", "]"):
                return True
        else:
            stack.extend(node.children())
    return False


def _unquote_js_string_node(node: Any) -> str | None:
    """Unquote a JS/TS ``string`` or interpolation-free ``template_string`` AST node."""
    if node is None:
        return None
    kind = node.kind()
    raw = node.text().strip()
    if kind == "string":
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"'):
            try:
                val = ast.literal_eval(raw)
                if isinstance(val, str):
                    return val
            except (SyntaxError, ValueError):
                return raw[1:-1]
    elif kind == "template_string" and len(raw) >= 2 and raw[0] == "`" and raw[-1] == "`":
        if any(ch.kind() == "template_substitution" for ch in node.children()):
            return None
        return raw[1:-1]
    return None


_SG_COMMENT_KINDS = frozenset({"comment", "line_comment", "block_comment"})


def _named_non_comment(node: Any) -> list[Any]:
    return [c for c in node.children() if c.is_named() and c.kind() not in _SG_COMMENT_KINDS]


def _unwrap_ts_expr(node: Any) -> Any:
    """Unwrap TS/JS ``parenthesized_expression``, ``as_expression``, and ``satisfies_expression`` wrappers."""
    cur = node
    while cur is not None:
        kind = cur.kind()
        if kind == "parenthesized_expression":
            named = _named_non_comment(cur)
            if len(named) != 1:
                break
            cur = named[0]
        elif kind in ("as_expression", "satisfies_expression"):
            named = _named_non_comment(cur)
            if not named:
                break
            cur = named[0]
        else:
            break
    return cur


def _ts_call_leaf_name(call_node: Any) -> str:
    """Return the callee leaf identifier for ``router(...)`` or ``t.router(...)`` calls."""
    fn = call_node.field("function")
    if fn is None:
        return ""
    fk = fn.kind()
    if fk == "identifier":
        return fn.text().strip()
    if fk == "member_expression":
        prop = fn.field("property")
        return prop.text().strip() if prop is not None else ""
    return ""


def _is_trpc_merge_helper_name(name: str) -> bool:
    return bool(_TRPC_MERGE_LEAF_RE.fullmatch(name))


def _is_trpc_router_helper_name(name: str) -> bool:
    return not _is_trpc_merge_helper_name(name) and bool(_TRPC_ROUTER_LEAF_RE.fullmatch(name))


def _ts_call_has_closed_args(call_node: Any) -> bool:
    """Reject Tree-sitter calls with unclosed ``arguments`` or ``type_arguments`` error recovery."""
    tp = call_node.field("type_arguments")
    if tp is not None and not tp.text().rstrip().endswith(">"):
        return False
    args = call_node.field("arguments")
    return args is not None and args.text().rstrip().endswith(")")


def _extract_ts_router_objects(
    expr_node: Any,
    *,
    var_router_objs: dict[str, list[Any]] | None = None,
    seen_vars: frozenset[str] = frozenset(),
) -> list[Any]:
    """Return nested router ``object`` AST nodes from a plain object, ``router({...})``, ``mergeRouters(...)``, or bound identifier."""
    node = _unwrap_ts_expr(expr_node)
    if node is None:
        return []
    kind = node.kind()
    if kind == "object":
        return [node]
    if kind == "identifier" and var_router_objs:
        vname = node.text().strip()
        if vname in var_router_objs and vname not in seen_vars:
            return list(var_router_objs[vname])
        return []
    if kind != "call_expression" or not _ts_call_has_closed_args(node):
        return []
    leaf = _ts_call_leaf_name(node)
    args = node.field("arguments")
    named_args = _named_non_comment(args) if args is not None else []
    if _is_trpc_merge_helper_name(leaf):
        objs: list[Any] = []
        for arg in named_args:
            objs.extend(_extract_ts_router_objects(arg, var_router_objs=var_router_objs, seen_vars=seen_vars))
        return objs
    if _is_trpc_router_helper_name(leaf) and named_args:
        first = _unwrap_ts_expr(named_args[0])
        if first is not None and first.kind() == "object":
            return [first]
    return []


def _ts_expr_is_trpc_procedure(expr_node: Any) -> bool:
    """Return True when ``expr_node``'s outer call-chain spine invokes ``.query(...)``, ``.mutation(...)``, or ``.subscription(...)``."""
    cur = _unwrap_ts_expr(expr_node)
    while cur is not None:
        if cur.kind() == "call_expression":
            fn = cur.field("function")
            if fn is not None and fn.kind() == "member_expression":
                prop = fn.field("property")
                if prop is not None and prop.text().strip() in _TRPC_PROC_VERBS:
                    return _ts_call_has_closed_args(cur)
                cur = _unwrap_ts_expr(fn.field("object"))
                continue
        break
    return False


def _unquote_ts_prop_key(key_node: Any) -> str:
    if key_node is None:
        return ""
    kind = key_node.kind()
    if kind in ("property_identifier", "identifier", "number"):
        return key_node.text().strip()
    if kind == "string":
        unq = _unquote_js_string_node(key_node)
        return unq if unq is not None else ""
    return ""


def _walk_trpc_object_node(
    container_node: Any,
    prefix: str = "",
    *,
    offset_delta: int = 0,
    visited_router_braces: set[int] | None = None,
    var_router_objs: dict[str, list[Any]] | None = None,
    seen_vars: frozenset[str] = frozenset(),
) -> list[tuple[str, str]]:
    """Walk a TS/JS ``object`` (or recovered ``ERROR`` pair list) returning ``(leaf_name, dotted_path)`` pairs."""
    procs: list[tuple[str, str]] = []
    for child in container_node.children():
        ck = child.kind()
        if ck == "spread_element":
            named = _named_non_comment(child)
            if not named:
                continue
            target_n = _unwrap_ts_expr(named[0])
            if target_n is None:
                continue
            nested_list = _extract_ts_router_objects(
                target_n,
                var_router_objs=var_router_objs,
                seen_vars=seen_vars,
            )
            next_seen = seen_vars
            if target_n.kind() == "identifier":
                vname = target_n.text().strip()
                if var_router_objs and vname in var_router_objs:
                    next_seen = seen_vars | {vname}
            for nested_obj in nested_list:
                abs_brace = nested_obj.range().start.index + offset_delta
                if visited_router_braces is not None:
                    visited_router_braces.add(abs_brace)
                procs.extend(
                    _walk_trpc_object_node(
                        nested_obj,
                        prefix=prefix,
                        offset_delta=offset_delta,
                        visited_router_braces=visited_router_braces,
                        var_router_objs=var_router_objs,
                        seen_vars=next_seen,
                    )
                )
        elif ck == "shorthand_property_identifier" and var_router_objs:
            vname = child.text().strip()
            if vname in var_router_objs and vname not in seen_vars:
                dotted_key = f"{prefix}.{vname}" if prefix else vname
                for nested_obj in var_router_objs[vname]:
                    abs_brace = nested_obj.range().start.index + offset_delta
                    if visited_router_braces is not None:
                        visited_router_braces.add(abs_brace)
                    procs.extend(
                        _walk_trpc_object_node(
                            nested_obj,
                            prefix=dotted_key,
                            offset_delta=offset_delta,
                            visited_router_braces=visited_router_braces,
                            var_router_objs=var_router_objs,
                            seen_vars=seen_vars | {vname},
                        )
                    )
        elif ck == "pair":
            key_n = child.field("key")
            val_n = child.field("value")
            if key_n is None or val_n is None:
                continue
            key_name = _unquote_ts_prop_key(key_n)
            if not key_name or not key_name.strip():
                continue
            dotted_key = f"{prefix}.{key_name}" if prefix else key_name
            unwrapped_val = _unwrap_ts_expr(val_n)
            nested_objs = _extract_ts_router_objects(
                val_n,
                var_router_objs=var_router_objs,
                seen_vars=seen_vars,
            )
            next_seen = seen_vars
            if unwrapped_val is not None and unwrapped_val.kind() == "identifier":
                vname = unwrapped_val.text().strip()
                if var_router_objs and vname in var_router_objs:
                    next_seen = seen_vars | {vname}
            if nested_objs:
                for nested_obj in nested_objs:
                    abs_brace = nested_obj.range().start.index + offset_delta
                    if visited_router_braces is not None:
                        visited_router_braces.add(abs_brace)
                    procs.extend(
                        _walk_trpc_object_node(
                            nested_obj,
                            prefix=dotted_key,
                            offset_delta=offset_delta,
                            visited_router_braces=visited_router_braces,
                            var_router_objs=var_router_objs,
                            seen_vars=next_seen,
                        )
                    )
                continue
            if _ts_expr_is_trpc_procedure(val_n):
                procs.append((key_name, dotted_key))
                if visited_router_braces is not None:
                    for inner_obj in val_n.find_all(kind="object"):
                        visited_router_braces.add(inner_obj.range().start.index + offset_delta)
    return procs


def _extract_trpc_procedures_with_paths(
    chunk: str,
    prefix: str = "",
    *,
    base_offset: int = 0,
    visited_router_braces: set[int] | None = None,
) -> list[tuple[str, str]]:
    """Extract ``(leaf_name, dotted_path)`` tRPC procedures across plain-object, ``router({...})``, and ``mergeRouters(...)`` sub-routers via ``SgRoot``."""
    if not chunk or not chunk.strip():
        return []
    wrapped = "({" + chunk + "})"
    root = _sg_parse_rpc_root(wrapped, "typescript")
    if root is None:
        return []
    outer_obj = root.find(kind="object")
    if outer_obj is not None and outer_obj.range().start.index == 1:
        return _walk_trpc_object_node(
            outer_obj,
            prefix=prefix,
            offset_delta=base_offset - 2,
            visited_router_braces=visited_router_braces,
        )
    # Recover pairs when the object chunk contains a trailing syntax error
    for err in root.find_all(kind="ERROR"):
        if any(c.kind() in ("pair", "spread_element") for c in err.children()):
            return _walk_trpc_object_node(
                err,
                prefix=prefix,
                offset_delta=base_offset - 2,
                visited_router_braces=visited_router_braces,
            )
    return []


def _extract_trpc_procedures_from_chunk(chunk: str) -> list[str]:
    """Extract tRPC procedure names from a router object body via ``SgRoot``."""
    return [leaf for leaf, _dotted in _extract_trpc_procedures_with_paths(chunk)]


def _extract_trpc_file_procedures_ast(raw_text: str, suffix: str) -> list[tuple[str, str]]:
    """Extract ``(leaf_name, dotted_path)`` tRPC procedures from a JS/TS source file via ``SgRoot``."""
    root = _sg_parse_rpc_root(raw_text, _sg_lang_for_js_ts(suffix))
    if root is None:
        return []

    var_router_objs: dict[str, list[Any]] = {}
    var_obj_positions: dict[str, set[int]] = {}
    var_val_call_positions: dict[str, int] = {}
    var_decls: list[tuple[str, Any]] = []
    for decl in root.find_all(kind="variable_declarator"):
        name_n = decl.field("name")
        val_n = decl.field("value")
        if name_n is None or val_n is None or name_n.kind() != "identifier":
            continue
        var_decls.append((name_n.text().strip(), val_n))

    for _ in range(max(1, len(var_decls))):
        progressed = False
        for vname, val_n in var_decls:
            objs = _extract_ts_router_objects(
                val_n,
                var_router_objs=var_router_objs,
                seen_vars=frozenset({vname}),
            )
            if objs:
                new_pos = {o.range().start.index for o in objs}
                if var_obj_positions.get(vname) != new_pos:
                    var_router_objs[vname] = objs
                    var_obj_positions[vname] = new_pos
                    unwrapped_val = _unwrap_ts_expr(val_n)
                    if unwrapped_val is not None and unwrapped_val.kind() == "call_expression":
                        var_val_call_positions[vname] = unwrapped_val.range().start.index
                    progressed = True
        if not progressed:
            break

    referenced_vars: set[str] = set()
    if var_router_objs:
        router_obj_nodes: list[Any] = [o for objs in var_router_objs.values() for o in objs]
        for call in root.find_all(kind="call_expression"):
            leaf = _ts_call_leaf_name(call)
            if _is_trpc_merge_helper_name(leaf):
                args_n = call.field("arguments")
                if args_n is not None:
                    for arg in _named_non_comment(args_n):
                        unwrapped_arg = _unwrap_ts_expr(arg)
                        if (
                            unwrapped_arg is not None
                            and unwrapped_arg.kind() == "identifier"
                            and unwrapped_arg.text().strip() in var_router_objs
                        ):
                            referenced_vars.add(unwrapped_arg.text().strip())
                        else:
                            router_obj_nodes.extend(_extract_ts_router_objects(arg, var_router_objs=var_router_objs))
            elif _is_trpc_router_helper_name(leaf):
                router_obj_nodes.extend(_extract_ts_router_objects(call, var_router_objs=var_router_objs))
        seen_scan_pos: set[int] = set()
        for obj_n in router_obj_nodes:
            pos_id = obj_n.range().start.index
            if pos_id in seen_scan_pos:
                continue
            seen_scan_pos.add(pos_id)
            for pair in obj_n.find_all(kind="pair"):
                vn = _unwrap_ts_expr(pair.field("value"))
                if vn is not None and vn.kind() == "identifier" and vn.text().strip() in var_router_objs:
                    referenced_vars.add(vn.text().strip())
            for sh in obj_n.find_all(kind="shorthand_property_identifier"):
                if sh.text().strip() in var_router_objs:
                    referenced_vars.add(sh.text().strip())
            for sp in obj_n.find_all(kind="spread_element"):
                named = _named_non_comment(sp)
                if named:
                    unwrapped_sp = _unwrap_ts_expr(named[0])
                    if (
                        unwrapped_sp is not None
                        and unwrapped_sp.kind() == "identifier"
                        and unwrapped_sp.text().strip() in var_router_objs
                    ):
                        referenced_vars.add(unwrapped_sp.text().strip())

    deferred_positions: set[int] = set()
    deferred_call_positions: set[int] = set()
    for rv in referenced_vars:
        deferred_positions.update(var_obj_positions.get(rv, set()))
        if rv in var_val_call_positions:
            deferred_call_positions.add(var_val_call_positions[rv])

    file_pairs: list[tuple[str, str]] = []
    visited_router_braces: set[int] = set()

    # 1. Recover outer router({...}) calls broken by a local syntax error inside the object body
    for err in root.find_all(kind="ERROR"):
        children = err.children()
        has_brace = any(not c.is_named() and c.text() == "{" for c in children)
        if not has_brace or not any(c.kind() in ("pair", "spread_element") for c in children):
            continue
        prev = err.prev()
        if prev is None:
            continue
        prev_txt = prev.text().strip()
        tail_ident = prev_txt.rsplit(".", 1)[-1].rsplit("=", 1)[-1].strip()
        if _is_trpc_router_helper_name(tail_ident):
            file_pairs.extend(
                _walk_trpc_object_node(
                    err,
                    visited_router_braces=visited_router_braces,
                    var_router_objs=var_router_objs,
                )
            )

    # 2. Standard router({...}) and mergeRouters(...) call expressions in pre-order
    for call in root.find_all(kind="call_expression"):
        if call.range().start.index in deferred_call_positions:
            continue
        if not _ts_call_has_closed_args(call):
            continue
        leaf = _ts_call_leaf_name(call)
        is_merge = _is_trpc_merge_helper_name(leaf)
        if not (_is_trpc_router_helper_name(leaf) or is_merge):
            continue
        objs_to_walk = list(_extract_ts_router_objects(call, var_router_objs=var_router_objs))
        for obj in objs_to_walk:
            pos = obj.range().start.index
            if pos in visited_router_braces or (not is_merge and pos in deferred_positions):
                continue
            visited_router_braces.add(pos)
            file_pairs.extend(
                _walk_trpc_object_node(
                    obj,
                    visited_router_braces=visited_router_braces,
                    var_router_objs=var_router_objs,
                )
            )

    if file_pairs:
        return file_pairs

    # 3. Fallback: plain exported/returned/custom-wrapped object literals containing procedure chains
    visited_fallback: set[int] = set()
    for obj in root.find_all(kind="object"):
        pos = obj.range().start.index
        if pos in visited_fallback or pos in deferred_positions:
            continue
        visited_fallback.add(pos)
        file_pairs.extend(
            _walk_trpc_object_node(obj, visited_router_braces=visited_fallback, var_router_objs=var_router_objs)
        )
    return file_pairs


def _read_rpc_source_text(doc: SpecDocument, path: Path, protocol_label: str, report: ValidationReport) -> str | None:
    """Strictly read a UTF-8 contract source file, reporting unreadable or invalid-UTF-8 files fail-closed."""
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        report.broken_references.append(
            f"Invalid {protocol_label} specification_file in {doc.file_path.name}: '{path.name}' failed to read ({exc})"
        )
        return None


def _check_rpc_source_syntax_if_empty(
    doc: SpecDocument,
    path: Path,
    suffix: str,
    raw_text: str,
    protocol_label: str,
    report: ValidationReport,
) -> None:
    """Fail closed when a source file yields zero contract symbols due to syntax errors."""
    low = suffix.lower()
    if low == ".py":
        try:
            _parse_python_ast(raw_text)
        except (SyntaxError, ValueError) as exc:
            report.broken_references.append(
                f"Invalid {protocol_label} specification_file in {doc.file_path.name}: '{path.name}' failed to parse ({exc})"
            )
        return
    sg_lang = _POLYGLOT_SG_LANG_BY_SUFFIX.get(low)
    if not sg_lang or not raw_text:
        return
    try:
        root = parse_sg_root(raw_text, sg_lang).root()
    except (RuntimeError, ValueError):
        return
    if _sg_tree_has_syntax_error(root):
        report.broken_references.append(
            f"Invalid {protocol_label} specification_file in {doc.file_path.name}: '{path.name}' contains syntax errors and yielded no symbols"
        )


def _report_missing_spec_targets(
    doc: SpecDocument, spec_file: Path | list[Path], protocol_label: str, report: ValidationReport
) -> None:
    """Report non-existent or broken-symlink contract specification targets fail-closed."""
    targets = [spec_file] if isinstance(spec_file, Path) else list(spec_file)
    for target in targets:
        if not target.exists():
            report.broken_references.append(
                f"Invalid {protocol_label} specification_file in {doc.file_path.name}: '{target.name}' does not exist"
            )


def verify_trpc_contract(doc: SpecDocument, spec_file: Path | list[Path], report: ValidationReport) -> None:
    """Verify bidirectional parity for TypeScript/JavaScript tRPC router procedures via ``SgRoot``."""
    _report_missing_spec_targets(doc, spec_file, "tRPC", report)
    source_files = collect_protocol_source_files(spec_file, _TRPC_EXTS)
    if not source_files:
        return

    proc_pairs: list[tuple[str, str]] = []
    for path in source_files:
        raw_text = _read_rpc_source_text(doc, path, "tRPC", report)
        if raw_text is None:
            continue
        suffix = path.suffix.lower()
        file_procs = _extract_trpc_file_procedures_ast(raw_text, suffix)
        if not file_procs:
            _check_rpc_source_syntax_if_empty(doc, path, suffix, raw_text, "tRPC", report)
        proc_pairs.extend(file_procs)

    unique_pairs = list(dict.fromkeys(proc_pairs))
    if not unique_pairs:
        return

    body = strip_markdown_comments(doc.body or "")
    allowed_symbols: set[str] = set()
    suffix_counts: dict[str, int] = {}
    pair_suffixes: list[tuple[str, str, list[str]]] = []
    for leaf, dotted in unique_pairs:
        parts = dotted.split(".")
        suffixes = [".".join(parts[idx_p:]) for idx_p in range(len(parts))]
        pair_suffixes.append((leaf, dotted, suffixes))
        for sym in suffixes:
            allowed_symbols.add(sym)
            suffix_counts[sym] = suffix_counts.get(sym, 0) + 1

    def _doc_mentions(sym: str) -> bool:
        return bool(re.search(rf"(?<![A-Za-z0-9_./:-]){re.escape(sym)}(?![A-Za-z0-9_./:-])", body))

    forward_procedures: list[str] = []
    for leaf, dotted, suffixes in pair_suffixes:
        candidate_syms = [s for s in suffixes if suffix_counts[s] == 1]
        if dotted not in candidate_syms:
            candidate_syms.insert(0, dotted)
        if not any(_doc_mentions(sym) for sym in candidate_syms):
            forward_procedures.append(dotted if suffix_counts[leaf] > 1 else leaf)

    check_forward_and_reverse_symbols(
        doc,
        format_spec_target_label(spec_file),
        body,
        forward_procedures,
        allowed_symbols=allowed_symbols,
        entity_label="tRPC procedure",
        table_header_re=r"\b(?:procedure|endpoint|query|mutation|subscription)\b",
        backtick_prefixes=("query", "mutation", "subscription", "procedure"),
        report=report,
    )


def _py_is_method_expr(node: ast.AST) -> bool:
    if isinstance(node, ast.Name):
        return node.id == "method"
    if isinstance(node, ast.Attribute):
        return node.attr == "method"
    return False


def _py_const_str_matching(node: ast.AST, token_re: re.Pattern[str]) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str) and token_re.fullmatch(node.value):
        return node.value
    return None


def _py_extract_decorator_name_ast(call: ast.Call, *, allow_uri: bool, token_re: re.Pattern[str]) -> str | None:
    allowed_kw = ("name", "uri") if allow_uri else ("name",)
    for kw in call.keywords:
        if kw.arg in allowed_kw:
            val = _py_const_str_matching(kw.value, token_re)
            if val is not None:
                return val
    if call.args:
        return _py_const_str_matching(call.args[0], token_re)
    return None


def _scan_python_handlers_stdlib_ast(
    tree: ast.AST,
    *,
    py_decorators: frozenset[str],
    py_registrations: frozenset[str],
    allow_uri: bool,
    token_re: re.Pattern[str],
    include_dispatch: bool,
) -> tuple[list[tuple[str, str]], list[str]]:
    """Walk Python stdlib AST in source order for MCP/JSON-RPC decorators, registration calls, and dispatch comparisons."""
    registered: list[tuple[str, str]] = []
    dispatched: list[str] = []

    def _visit(node: ast.AST) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                if isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute):
                    if dec.func.attr in py_decorators:
                        explicit = _py_extract_decorator_name_ast(dec, allow_uri=allow_uri, token_re=token_re)
                        registered.append((dec.func.attr, explicit if explicit else node.name))
                elif isinstance(dec, ast.Attribute) and dec.attr in py_decorators:
                    registered.append((dec.attr, node.name))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in py_registrations:
                val = _py_extract_decorator_name_ast(node, allow_uri=allow_uri, token_re=token_re)
                if val is None:
                    fn_arg: ast.AST | None = (
                        node.args[0]
                        if node.args
                        else next((kw.value for kw in node.keywords if kw.arg in ("fn", "func", "function")), None)
                    )
                    if isinstance(fn_arg, ast.Name) and token_re.fullmatch(fn_arg.id):
                        val = fn_arg.id
                    elif isinstance(fn_arg, ast.Attribute) and token_re.fullmatch(fn_arg.attr):
                        val = fn_arg.attr
                if val is not None:
                    registered.append((node.func.attr, val))
        elif include_dispatch and isinstance(node, ast.Compare):
            if len(node.ops) == 1 and isinstance(node.ops[0], ast.Eq) and len(node.comparators) == 1:
                left, right = node.left, node.comparators[0]
                if _py_is_method_expr(left):
                    val = _py_const_str_matching(right, token_re)
                    if val is not None:
                        dispatched.append(val)
                elif _py_is_method_expr(right):
                    val = _py_const_str_matching(left, token_re)
                    if val is not None:
                        dispatched.append(val)
        elif include_dispatch and isinstance(node, ast.Match) and _py_is_method_expr(node.subject):
            for case_item in node.cases:
                for pat_node in ast.walk(case_item.pattern):
                    if isinstance(pat_node, ast.MatchValue):
                        val = _py_const_str_matching(pat_node.value, token_re)
                        if val is not None:
                            dispatched.append(val)

        for child in ast.iter_child_nodes(node):
            _visit(child)

    _visit(tree)
    return registered, dispatched


def _py_sg_unquote_string(node: Any, token_re: re.Pattern[str]) -> str | None:
    if node is None or node.kind() != "string":
        return None
    try:
        val = ast.literal_eval(node.text().strip())
    except (SyntaxError, ValueError):
        return None
    if isinstance(val, str) and token_re.fullmatch(val):
        return val
    return None


def _py_sg_extract_decorator_name(args_node: Any, *, allow_uri: bool, token_re: re.Pattern[str]) -> str | None:
    if args_node is None:
        return None
    allowed_kw = ("name", "uri") if allow_uri else ("name",)
    first_pos: Any | None = None
    first_seen = False
    for ch in args_node.children():
        if not ch.is_named() or ch.kind() in _SG_COMMENT_KINDS:
            continue
        ck = ch.kind()
        if ck == "keyword_argument":
            k_n = ch.field("name")
            v_n = ch.field("value")
            if k_n is not None and k_n.text().strip() in allowed_kw:
                val = _py_sg_unquote_string(v_n, token_re)
                if val is not None:
                    return val
        elif not first_seen:
            first_pos = ch
        first_seen = True
    return _py_sg_unquote_string(first_pos, token_re)


def _scan_python_handlers_sg_fallback(
    text: str,
    *,
    py_decorators: frozenset[str],
    py_registrations: frozenset[str],
    allow_uri: bool,
    token_re: re.Pattern[str],
    include_dispatch: bool,
) -> tuple[list[tuple[str, str]], list[str]]:
    """Tree-sitter Python error-recovering AST fallback when ``_parse_python_ast`` hits a local syntax error."""
    root = _sg_parse_rpc_root(text, "python")
    if root is None:
        return [], []
    registered: list[tuple[str, str]] = []
    dispatched: list[str] = []

    for dec_def in root.find_all(kind="decorated_definition"):
        fn_node = next((c for c in dec_def.children() if c.kind() == "function_definition"), None)
        if fn_node is None:
            continue
        fn_name_n = fn_node.field("name")
        if fn_name_n is None or not fn_name_n.text().strip():
            continue
        fn_name = fn_name_n.text().strip()
        for dec in (c for c in dec_def.children() if c.kind() == "decorator"):
            # Reject decorators with trailing garbage / ERROR children on the decorator line
            if any(c.kind() == "ERROR" for c in dec.children()):
                continue
            named = _named_non_comment(dec)
            if len(named) != 1:
                continue
            expr = named[0]
            if expr.kind() == "call":
                fn_attr = expr.field("function")
                if fn_attr is None or fn_attr.kind() != "attribute":
                    continue
                verb_n = fn_attr.field("attribute")
                verb = verb_n.text().strip() if verb_n is not None else ""
                if verb in py_decorators:
                    args_n = expr.field("arguments")
                    if args_n is None or not args_n.text().rstrip().endswith(")"):
                        continue
                    explicit = _py_sg_extract_decorator_name(args_n, allow_uri=allow_uri, token_re=token_re)
                    registered.append((verb, explicit if explicit else fn_name))
            elif expr.kind() == "attribute":
                verb_n = expr.field("attribute")
                verb = verb_n.text().strip() if verb_n is not None else ""
                if verb in py_decorators:
                    registered.append((verb, fn_name))

    for call in root.find_all(kind="call"):
        fn_attr = call.field("function")
        if fn_attr is None or fn_attr.kind() != "attribute":
            continue
        verb_n = fn_attr.field("attribute")
        verb = verb_n.text().strip() if verb_n is not None else ""
        if verb not in py_registrations:
            continue
        args_n = call.field("arguments")
        if args_n is None:
            continue
        val = _py_sg_extract_decorator_name(args_n, allow_uri=allow_uri, token_re=token_re)
        if val is None:
            first_arg = next(iter(_named_non_comment(args_n)), None)
            if first_arg is not None and first_arg.kind() == "identifier":
                cand = first_arg.text().strip()
                if token_re.fullmatch(cand):
                    val = cand
            elif first_arg is not None and first_arg.kind() == "attribute":
                attr_n = first_arg.field("attribute")
                if attr_n is not None and token_re.fullmatch(attr_n.text().strip()):
                    val = attr_n.text().strip()
        if val is not None:
            registered.append((verb, val))

    if include_dispatch:
        for cmp_n in root.find_all(kind="comparison_operator"):
            if not any(not c.is_named() and c.text() == "==" for c in cmp_n.children()):
                continue
            named = _named_non_comment(cmp_n)
            if len(named) != 2:
                continue
            left_s, right_s = named[0].text().strip(), named[1].text().strip()
            if left_s == "method" or left_s.endswith(".method"):
                val = _py_sg_unquote_string(named[1], token_re)
                if val is not None:
                    dispatched.append(val)
            elif right_s == "method" or right_s.endswith(".method"):
                val = _py_sg_unquote_string(named[0], token_re)
                if val is not None:
                    dispatched.append(val)
        for match_n in root.find_all(kind="match_statement"):
            subj_n = match_n.field("subject")
            subj_s = subj_n.text().strip() if subj_n is not None else ""
            if subj_s != "method" and not subj_s.endswith(".method"):
                continue
            body_n = match_n.field("body")
            if body_n is None:
                continue
            for case_n in (c for c in body_n.children() if c.kind() == "case_clause"):
                for pat_n in (c for c in case_n.children() if c.kind() == "case_pattern"):
                    for str_n in pat_n.find_all(kind="string"):
                        val = _py_sg_unquote_string(str_n, token_re)
                        if val is not None:
                            dispatched.append(val)

    return registered, dispatched


def _scan_js_ts_handlers_ast(
    suffix: str,
    text: str,
    *,
    js_registrations: frozenset[str],
    token_re: re.Pattern[str],
    include_dispatch: bool,
) -> tuple[list[tuple[str, str]], list[str]]:
    """Scan JS/TS handler registrations and JSON-RPC dispatch via ``SgRoot``."""
    root = _sg_parse_rpc_root(text, _sg_lang_for_js_ts(suffix))
    if root is None:
        return [], []
    registered: list[tuple[str, str]] = []
    dispatched: list[str] = []

    for call in root.find_all(kind="call_expression"):
        fn = call.field("function")
        if fn is None or fn.kind() != "member_expression":
            continue
        prop = fn.field("property")
        verb = prop.text().strip() if prop is not None else ""
        if verb not in js_registrations:
            continue
        args = call.field("arguments")
        if args is None:
            continue
        first_arg = next(iter(_named_non_comment(args)), None)
        val = _unquote_js_string_node(first_arg)
        if val is not None and token_re.fullmatch(val):
            registered.append((verb, val))

    if include_dispatch:

        def _js_is_method_node(n: Any) -> bool:
            if n is None:
                return False
            cur = n
            while cur is not None and cur.kind() == "parenthesized_expression":
                inner = _named_non_comment(cur)
                cur = inner[0] if len(inner) == 1 else None
            if cur is None:
                return False
            return (cur.kind() == "identifier" and cur.text().strip() == "method") or (
                cur.kind() == "member_expression"
                and cur.field("property") is not None
                and cur.field("property").text().strip() == "method"
            )

        for bin_n in root.find_all(kind="binary_expression"):
            op_n = bin_n.field("operator")
            if op_n is None or op_n.text().strip() not in ("==", "==="):
                continue
            left_n = bin_n.field("left")
            right_n = bin_n.field("right")
            if left_n is None or right_n is None:
                continue
            if _js_is_method_node(left_n):
                val = _unquote_js_string_node(right_n)
                if val is not None and token_re.fullmatch(val):
                    dispatched.append(val)
            elif _js_is_method_node(right_n):
                val = _unquote_js_string_node(left_n)
                if val is not None and token_re.fullmatch(val):
                    dispatched.append(val)
        for sw_n in root.find_all(kind="switch_statement"):
            if not _js_is_method_node(sw_n.field("value")):
                continue
            body_n = sw_n.field("body")
            if body_n is None:
                continue
            for case_n in (c for c in body_n.children() if c.kind() == "switch_case"):
                val = _unquote_js_string_node(case_n.field("value"))
                if val is not None and token_re.fullmatch(val):
                    dispatched.append(val)

    return registered, dispatched


def _scan_registered_handlers_ast(
    suffix: str,
    text: str,
    *,
    py_decorators: frozenset[str],
    py_registrations: frozenset[str],
    js_registrations: frozenset[str],
    allow_uri: bool,
    token_re: re.Pattern[str],
    include_dispatch: bool = False,
) -> tuple[list[tuple[str, str]], list[str]]:
    if suffix.lower() == ".py":
        try:
            tree: ast.AST | None = _parse_python_ast(text)
        except (SyntaxError, ValueError):
            tree = None
        if tree is not None:
            return _scan_python_handlers_stdlib_ast(
                tree,
                py_decorators=py_decorators,
                py_registrations=py_registrations,
                allow_uri=allow_uri,
                token_re=token_re,
                include_dispatch=include_dispatch,
            )
        return _scan_python_handlers_sg_fallback(
            text,
            py_decorators=py_decorators,
            py_registrations=py_registrations,
            allow_uri=allow_uri,
            token_re=token_re,
            include_dispatch=include_dispatch,
        )
    return _scan_js_ts_handlers_ast(
        suffix,
        text,
        js_registrations=js_registrations,
        token_re=token_re,
        include_dispatch=include_dispatch,
    )


def extract_mcp_symbols_from_text(suffix: str, text: str) -> tuple[list[str], list[str], list[str]]:
    """Extract ``(tools, resources, prompts)`` from Python or JS/TS MCP server source code via AST."""
    tools: list[str] = []
    resources: list[str] = []
    prompts: list[str] = []
    registered, _ = _scan_registered_handlers_ast(
        suffix,
        text,
        py_decorators=_MCP_PY_DECORATORS,
        py_registrations=_MCP_PY_REGISTRATIONS,
        js_registrations=_MCP_JS_REGISTRATIONS,
        allow_uri=True,
        token_re=_MCP_TOKEN_RE,
        include_dispatch=False,
    )
    for verb, sym in registered:
        v_low = verb.lower()
        if "tool" in v_low:
            tools.append(sym)
        elif "resource" in v_low:
            resources.append(sym)
        else:
            prompts.append(sym)
    return tools, resources, prompts


def extract_json_rpc_methods_from_text(suffix: str, text: str) -> list[str]:
    """Extract JSON-RPC / MCP stdio method & tool names from Python or JS/TS handler source code via AST."""
    registered, dispatched = _scan_registered_handlers_ast(
        suffix,
        text,
        py_decorators=_JSON_RPC_PY_DECORATORS,
        py_registrations=_JSON_RPC_PY_REGISTRATIONS,
        js_registrations=_JSON_RPC_JS_REGISTRATIONS,
        allow_uri=False,
        token_re=_JSON_RPC_TOKEN_RE,
        include_dispatch=True,
    )
    return [sym for _verb, sym in registered] + dispatched


def verify_mcp_contract(doc: SpecDocument, spec_file: Path | list[Path], report: ValidationReport) -> None:
    """Verify transport-agnostic MCP contracts across JSON/YAML manifests and Python/TypeScript servers."""
    _report_missing_spec_targets(doc, spec_file, "MCP", report)
    source_files = collect_protocol_source_files(spec_file, _MCP_EXTS)
    if not source_files:
        return

    is_multi_target = (isinstance(spec_file, Path) and spec_file.is_dir()) or (
        isinstance(spec_file, list) and (len(spec_file) > 1 or any(p.is_dir() for p in spec_file))
    )
    all_symbols: list[str] = []
    deferred_manifest_errors: list[str] = []
    for path in source_files:
        suffix = path.suffix.lower()
        if suffix in (".json", ".yaml", ".yml"):
            if is_multi_target:
                from eidos.core.spec.parser import YamlError, safe_load_yaml

                raw_txt = _read_rpc_source_text(doc, path, "MCP", report)
                if raw_txt is None:
                    continue
                try:
                    if suffix == ".json":
                        import orjson

                        parsed = orjson.loads(raw_txt)
                    else:
                        parsed = safe_load_yaml(raw_txt)
                except (ValueError, TypeError, YamlError) as exc:
                    deferred_manifest_errors.append(
                        f"Invalid MCP specification_file in {doc.file_path.name}: '{path.name}' failed to parse ({exc})"
                    )
                    continue
                if not isinstance(parsed, dict) or not any(k in parsed for k in ("tools", "resources", "prompts")):
                    continue
                data = parsed
            else:
                data = load_contract_mapping_file(doc, path, "MCP", report)
                if data is None:
                    return
            for section, name_keys in (
                ("tools", ("name",)),
                ("resources", ("uri", "name")),
                ("prompts", ("name",)),
            ):
                entries = data.get(section)
                if entries is not None and not isinstance(entries, list):
                    report.broken_references.append(
                        f"Invalid MCP specification_file in {doc.file_path.name}: '{path.name}' field '{section}' must be a list"
                    )
                    continue
                if isinstance(entries, list):
                    for entry in entries:
                        if isinstance(entry, dict):
                            for nk in name_keys:
                                val = entry.get(nk)
                                if isinstance(val, str) and val.strip():
                                    all_symbols.append(val.strip())
                                    break
        else:
            raw_text = _read_rpc_source_text(doc, path, "MCP", report)
            if raw_text is None:
                continue
            tools, resources, prompts = extract_mcp_symbols_from_text(suffix, raw_text)
            if not (tools or resources or prompts):
                _check_rpc_source_syntax_if_empty(doc, path, suffix, raw_text, "MCP", report)
            all_symbols.extend([*tools, *resources, *prompts])

    all_symbols = list(dict.fromkeys(all_symbols))
    if not all_symbols:
        if deferred_manifest_errors:
            report.broken_references.extend(deferred_manifest_errors)
        return

    body = strip_markdown_comments(doc.body or "")
    check_forward_and_reverse_symbols(
        doc,
        format_spec_target_label(spec_file),
        body,
        all_symbols,
        entity_label="MCP capability",
        table_header_re=r"\b(?:tool|resource|prompt|method|capability)\b",
        backtick_prefixes=("tool", "resource", "prompt"),
        token_pattern=r"[A-Za-z0-9_./:{}+#?&,*=-]+",
        report=report,
    )
