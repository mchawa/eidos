"""Tree-sitter polyglot CLI contract parity extractors for Go, Rust, Node/TS, C#, and Python (CMP-CONTRACT-PARITY-VALIDATOR)."""

from __future__ import annotations

import ast
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from eidos.core.index.ast.preprocess import parse_sg_root
from eidos.core.spec.contracts.cli import (
    verify_cli_contract_commands,
    verify_cli_contract_commands_multi,
)
from eidos.core.spec.contracts.cli_python import _report_python_cli_parse_errors
from eidos.core.spec.contracts.dsl_parsers import (
    GraphqlDeclarations,
    ProtoDeclarations,
    parse_graphql_declarations,
    parse_prisma_declarations,
    parse_proto_declarations,
    parse_sql_ddl_declarations,
)
from eidos.core.spec.contracts.schema import (
    CONTRAST_CUE_RE,
    _check_dsl_lexical_and_balance_errors,
    check_forward_and_reverse_symbols,
    collect_protocol_source_files,
    format_spec_target_label,
    iter_contract_interface_sections,
    strip_markdown_comments,
)
from eidos.core.spec.contracts.sql_lexer import match_dollar_quote_delim, scan_doubled_quote, tokenize_sql
from eidos.core.spec.models import SpecDocument, ValidationReport

_CLI_EXTS = frozenset({".py", ".go", ".rs", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts", ".cs"})
_BUILTIN_CLI_FLAGS = frozenset({"--help", "-h", "--version", "-V"})
_SUPPORTED_CLI_SG_LANGS = frozenset({"go", "rust", "typescript", "tsx", "javascript", "csharp"})

_CLI_CMD_TOKEN_RE = re.compile(r"^[A-Za-z0-9_:-]+$")
_SG_COMMENT_KINDS = frozenset({"comment", "line_comment", "block_comment"})


def _named_non_comment_children(node: Any) -> list[Any]:
    return [c for c in node.children() if c.is_named() and c.kind() not in _SG_COMMENT_KINDS]


_CLI_FLAG_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_CLI_LONG_FLAG_RE = re.compile(r"--([A-Za-z0-9_-]+)")
_CS_FLAG_TOKEN_RE = re.compile(r"^--?[A-Za-z0-9_-]+$")


def _camel_to_kebab(name: str) -> str:
    s1 = re.sub(r"([a-z0-9])([A-Z])", r"\1-\2", name)
    return re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1-\2", s1).lower()


def _sg_parse_cli_root(raw_text: str, lang: str) -> Any | None:
    if not raw_text or lang not in _SUPPORTED_CLI_SG_LANGS:
        return None
    try:
        return parse_sg_root(raw_text, lang).root()
    except (RuntimeError, ValueError):
        return None


def _unquote_quoted_literal(raw: str) -> str:
    """Safely unquote a standard single/double-quoted string literal token."""
    try:
        val = ast.literal_eval(raw)
        if isinstance(val, str):
            return val
    except (SyntaxError, ValueError):
        pass
    return raw[1:-1]


def _unquote_go_string(node: Any) -> str | None:
    if node is None:
        return None
    kind = node.kind()
    raw = node.text().strip()
    if kind == "interpreted_string_literal" and len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
        return _unquote_quoted_literal(raw)
    if kind == "raw_string_literal" and len(raw) >= 2 and raw[0] == "`" and raw[-1] == "`":
        return raw[1:-1]
    return None


def _extract_go_cobra_cli_ast(raw_text: str) -> tuple[list[str], list[str]]:
    """Extract Go Cobra commands (``Use: "..."``) and ``Flags()`` / ``PersistentFlags()`` long flags via ``SgRoot``."""
    root = _sg_parse_cli_root(raw_text, "go")
    if root is None:
        return [], []
    commands: list[str] = []
    flags: list[str] = []

    for comp in root.find_all(kind="composite_literal"):
        lit_val = comp.field("body") or next((c for c in comp.children() if c.kind() == "literal_value"), None)
        if lit_val is None:
            continue
        for elem in lit_val.children():
            if elem.kind() != "keyed_element":
                continue
            named = _named_non_comment_children(elem)
            if len(named) < 2:
                continue
            key_txt = named[0].text().strip()
            if key_txt != "Use":
                continue
            val_node = named[-1]
            if val_node.kind() == "literal_element":
                inner = next(iter(_named_non_comment_children(val_node)), None)
                val_node = inner if inner is not None else val_node
            use_val = _unquote_go_string(val_node)
            if use_val:
                parts = use_val.strip().split()
                if parts and _CLI_CMD_TOKEN_RE.fullmatch(parts[0]):
                    commands.append(parts[0])

    for call in root.find_all(kind="call_expression"):
        fn = call.field("function")
        if fn is None or fn.kind() != "selector_expression":
            continue
        recv = fn.field("operand")
        if recv is None or recv.kind() != "call_expression":
            continue
        recv_fn = recv.field("function")
        if recv_fn is None:
            continue
        flag_accessor = ""
        if recv_fn.kind() == "selector_expression":
            fld = recv_fn.field("field")
            flag_accessor = fld.text().strip() if fld is not None else ""
        elif recv_fn.kind() == "identifier":
            flag_accessor = recv_fn.text().strip()
        if flag_accessor not in ("Flags", "PersistentFlags"):
            continue
        args = call.field("arguments")
        if args is None:
            continue
        named_args = _named_non_comment_children(args)
        if not named_args:
            continue
        name_val = _unquote_go_string(named_args[0])
        if (
            name_val is None
            and len(named_args) >= 2
            and named_args[0].kind() == "unary_expression"
            and named_args[0].text().lstrip().startswith("&")
        ):
            name_val = _unquote_go_string(named_args[1])
        if name_val and _CLI_FLAG_NAME_RE.fullmatch(name_val):
            flags.append(f"--{name_val}")

    return commands, flags


def _unquote_rust_string(node: Any) -> str | None:
    if node is None:
        return None
    kind = node.kind()
    raw = node.text().strip()
    if kind == "string_literal" and len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
        return _unquote_quoted_literal(raw)
    if kind == "raw_string_literal":
        m = re.fullmatch(r'r(#*)"(.*)"\1', raw, re.DOTALL)
        if m:
            return m.group(2)
    return None


def _rust_attr_name_and_tree(attr_item: Any) -> tuple[str, Any | None]:
    """Return ``(attr_leaf_name, token_tree)`` for an error-free Rust ``attribute_item``."""
    if attr_item.find(kind="ERROR") is not None:
        return "", None
    attr = next((c for c in attr_item.children() if c.kind() == "attribute"), None)
    if attr is None:
        return "", None
    name_n = next((c for c in attr.children() if c.kind() in ("identifier", "scoped_identifier")), None)
    if name_n is None:
        return "", None
    leaf = name_n.text().strip().rsplit("::", 1)[-1]
    tt = next((c for c in attr.children() if c.kind() == "token_tree"), None)
    return leaf, tt


def _rust_split_token_tree_commas(tt: Any) -> list[list[Any]]:
    """Split direct tokens inside a parenthesized Rust ``token_tree`` on top-level commas."""
    children = tt.children()
    if len(children) < 2 or children[0].text() != "(" or children[-1].text() != ")":
        return []
    groups: list[list[Any]] = []
    cur: list[Any] = []
    for ch in children[1:-1]:
        if ch.kind() in ("line_comment", "block_comment"):
            continue
        if not ch.is_named() and ch.text() == ",":
            if cur:
                groups.append(cur)
                cur = []
        else:
            cur.append(ch)
    if cur:
        groups.append(cur)
    return groups


def _rust_following_field_name(attr_item: Any) -> str | None:
    """Resolve the field identifier targeted by a Rust ``#[arg(long)]`` attribute."""
    sib = attr_item.next()
    while sib is not None and sib.kind() in ("attribute_item", "line_comment", "block_comment"):
        sib = sib.next()
    if sib is None:
        return None
    if sib.kind() == "field_declaration":
        fn = sib.field("name")
        if fn is not None and fn.text().strip():
            return fn.text().strip().removeprefix("r#")
    elif sib.kind() == "ERROR":
        # Recover bare `pub field_name: Type,` fragments outside a struct declaration
        ch_list = [c for c in sib.children() if c.kind() not in ("line_comment", "block_comment")]
        idx = 0
        if idx < len(ch_list) and ch_list[idx].kind() == "visibility_modifier":
            idx += 1
        if (
            idx + 1 < len(ch_list)
            and ch_list[idx].kind() in ("identifier", "field_identifier")
            and ch_list[idx + 1].text() == ":"
        ):
            return ch_list[idx].text().strip().removeprefix("r#")
    return None


def _in_rust_cfg_test_scope(node: Any) -> bool:
    """Return True if ``node`` or any enclosing Rust item/module carries ``#[cfg(test)]`` or ``#![cfg(test)]``."""
    from eidos.core.index.ast.preprocess import _has_rust_cfg_test_attr, _is_rust_cfg_test_attr_text

    if node.kind() == "attribute_item":
        nxt = node.next()
        while nxt is not None:
            nk = nxt.kind()
            if nk in ("line_comment", "block_comment"):
                nxt = nxt.next()
                continue
            if nk == "attribute_item":
                if _is_rust_cfg_test_attr_text(nxt.text()):
                    return True
                nxt = nxt.next()
                continue
            break

    cur = node
    while cur is not None:
        if _has_rust_cfg_test_attr(cur):
            return True
        if cur.kind() in ("mod_item", "declaration_list", "source_file"):
            body = cur.field("body") if cur.kind() == "mod_item" else cur
            if body is not None:
                for ch in body.children():
                    if ch.kind() == "inner_attribute_item" and _is_rust_cfg_test_attr_text(ch.text()):
                        return True
        cur = cur.parent()
    return False


def _extract_rust_clap_arg_flags(text: str) -> list[str]:
    """Extract Clap ``--flag`` names from Rust ``#[arg(...)]`` attributes via ``SgRoot``."""
    root = _sg_parse_cli_root(text, "rust")
    if root is None:
        return []
    flags_out: list[str] = []
    for attr_item in root.find_all(kind="attribute_item"):
        if _in_rust_cfg_test_scope(attr_item):
            continue
        name, tt = _rust_attr_name_and_tree(attr_item)
        if name != "arg" or tt is None:
            continue
        has_bare_long = False
        explicit_long: str | None = None
        for group in _rust_split_token_tree_commas(tt):
            if not group or group[0].kind() != "identifier" or group[0].text().strip() != "long":
                continue
            if len(group) == 1:
                has_bare_long = True
            elif len(group) == 3 and group[1].text() == "=":
                val_node = group[2]
                if val_node.kind() == "boolean_literal" and val_node.text().strip() == "true":
                    has_bare_long = True
                else:
                    s_val = _unquote_rust_string(val_node)
                    if s_val and _CLI_FLAG_NAME_RE.fullmatch(s_val):
                        explicit_long = s_val
            elif len(group) == 2 and group[1].kind() == "token_tree":
                sub_children = group[1].children()
                if len(sub_children) >= 2 and sub_children[0].text() == "(" and sub_children[-1].text() == ")":
                    inner = [c for c in sub_children[1:-1] if c.kind() not in ("line_comment", "block_comment")]
                    if len(inner) == 1:
                        s_val = _unquote_rust_string(inner[0])
                        if s_val and _CLI_FLAG_NAME_RE.fullmatch(s_val):
                            explicit_long = s_val

        if explicit_long:
            flags_out.append(f"--{explicit_long.lstrip('-')}")
        elif has_bare_long:
            field_name = _rust_following_field_name(attr_item)
            if field_name:
                flags_out.append(f"--{field_name.replace('_', '-')}")
    return flags_out


def _extract_rust_clap_cli_ast(raw_text: str) -> tuple[list[str], list[str]]:
    """Extract Rust Clap subcommand enum variants, ``Command::new(...)`` commands, and ``#[arg(...)]`` flags via ``SgRoot``."""
    root = _sg_parse_cli_root(raw_text, "rust")
    if root is None:
        return [], []
    commands: list[str] = []
    seen_enum_offsets: set[int] = set()

    for attr_item in root.find_all(kind="attribute_item"):
        name, tt = _rust_attr_name_and_tree(attr_item)
        if name != "derive" or tt is None:
            continue
        if not any(ident.text().strip() == "Subcommand" for ident in tt.find_all(kind="identifier")):
            continue
        sib = attr_item.next()
        while sib is not None and sib.kind() in ("attribute_item", "line_comment", "block_comment"):
            sib = sib.next()
        if sib is None or sib.kind() != "enum_item" or _in_rust_cfg_test_scope(sib):
            continue
        enum_off = sib.range().start.index
        if enum_off in seen_enum_offsets:
            continue
        seen_enum_offsets.add(enum_off)
        body = sib.field("body") or next((c for c in sib.children() if c.kind() == "enum_variant_list"), None)
        if body is None:
            continue
        for ch in body.children():
            if ch.kind() != "enum_variant" or _in_rust_cfg_test_scope(ch):
                continue
            v_name = ch.field("name") or next((c for c in ch.children() if c.kind() == "identifier"), None)
            if v_name is not None and v_name.text().strip():
                commands.append(_camel_to_kebab(v_name.text().strip().removeprefix("r#")))

    for call in root.find_all(kind="call_expression"):
        if _in_rust_cfg_test_scope(call):
            continue
        fn = call.field("function")
        if fn is None or fn.kind() != "scoped_identifier":
            continue
        fn_txt = fn.text().strip()
        if fn_txt != "Command::new" and not fn_txt.endswith("::Command::new"):
            continue
        args = call.field("arguments")
        if args is None:
            continue
        first_arg = next(iter(_named_non_comment_children(args)), None)
        val = _unquote_rust_string(first_arg)
        if val and _CLI_FLAG_NAME_RE.fullmatch(val):
            commands.append(val)

    return commands, _extract_rust_clap_arg_flags(raw_text)


def _unquote_js_cli_string(node: Any) -> str | None:
    if node is None:
        return None
    kind = node.kind()
    raw = node.text().strip()
    if kind == "string" and len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"'):
        return _unquote_quoted_literal(raw)
    if kind == "template_string" and len(raw) >= 2 and raw[0] == "`" and raw[-1] == "`":
        if any(c.kind() == "template_substitution" for c in node.children()):
            return None
        return raw[1:-1]
    return None


def _extract_js_ts_cli_ast(raw_text: str, suffix: str) -> tuple[list[str], list[str]]:
    """Extract Node/TS Commander/Yargs ``.command(...)`` and ``.option(...)``/``.requiredOption(...)`` via ``SgRoot``."""
    lang = "tsx" if suffix == ".tsx" else ("typescript" if suffix in (".ts", ".mts", ".cts") else "javascript")
    root = _sg_parse_cli_root(raw_text, lang)
    if root is None:
        return [], []
    commands: list[str] = []
    flags: list[str] = []

    raw_matches: list[tuple[int, str, str]] = []
    for call in root.find_all(kind="call_expression"):
        fn = call.field("function")
        if fn is None or fn.kind() != "member_expression":
            continue
        prop = fn.field("property")
        method = prop.text().strip() if prop is not None else ""
        if method not in ("command", "option", "requiredOption"):
            continue
        args = call.field("arguments")
        first_arg = next(iter(_named_non_comment_children(args)), None) if args is not None else None
        val = _unquote_js_cli_string(first_arg)
        if val and prop is not None:
            raw_matches.append((prop.range().start.index, method, val))

    raw_matches.sort(key=lambda item: item[0])
    for _, method, val in raw_matches:
        if method == "command":
            parts = val.strip().split()
            if parts and _CLI_CMD_TOKEN_RE.fullmatch(parts[0]):
                commands.append(parts[0])
        else:
            for m_long in _CLI_LONG_FLAG_RE.finditer(val):
                flags.append(f"--{m_long.group(1)}")

    return commands, flags


def _unquote_cs_cli_string(node: Any) -> str | None:
    if node is None:
        return None
    raw = node.text().strip()
    if raw.startswith('@"') and raw.endswith('"') and len(raw) >= 3:
        return raw[2:-1].replace('""', '"')
    if raw.startswith('"') and raw.endswith('"') and len(raw) >= 2:
        q = 0
        while q < len(raw) and raw[q] == '"':
            q += 1
        if q >= 3 and raw.endswith('"' * q) and len(raw) >= 2 * q:
            return raw[q:-q].strip("\r\n").strip()
        return _unquote_quoted_literal(raw)
    return None


def _cs_creation_type_leaf(type_node: Any) -> str:
    cur = type_node
    while cur is not None:
        k = cur.kind()
        if k == "identifier":
            return cur.text().strip()
        if k == "generic_name":
            ident = next((c for c in cur.children() if c.kind() == "identifier"), None)
            return ident.text().strip() if ident is not None else ""
        if k in ("qualified_name", "alias_qualified_name"):
            cur = cur.field("name") or next((c for c in reversed(cur.children()) if c.is_named()), None)
            continue
        break
    return ""


def _extract_cs_cli_ast(raw_text: str) -> tuple[list[str], list[str]]:
    """Extract C# ``System.CommandLine`` ``new Command(...)`` / ``new RootCommand(...)`` and ``new Option<T>(...)`` via ``SgRoot``."""
    root = _sg_parse_cli_root(raw_text, "csharp")
    if root is None:
        return [], []
    commands: list[str] = []
    flags: list[str] = []

    for obj in root.find_all(kind="object_creation_expression"):
        type_n = obj.field("type") or next(
            (c for c in obj.children() if c.kind() in ("identifier", "generic_name", "qualified_name")),
            None,
        )
        leaf = _cs_creation_type_leaf(type_n)
        if leaf not in ("Command", "RootCommand", "Option"):
            continue
        arg_list = obj.field("arguments") or next((c for c in obj.children() if c.kind() == "argument_list"), None)
        if arg_list is None:
            continue
        arg_nodes = [c for c in arg_list.children() if c.kind() == "argument"]
        if not arg_nodes:
            continue
        expr = None
        for arg_n in arg_nodes:
            raw_children = [c for c in arg_n.children() if c.kind() not in _SG_COMMENT_KINDS]
            colon_idx = next((i for i, c in enumerate(raw_children) if c.text() == ":"), -1)
            if colon_idx > 0:
                arg_label = raw_children[colon_idx - 1].text().strip().lower()
                if arg_label == "name":
                    expr = next((c for c in raw_children[colon_idx + 1 :] if c.is_named()), None)
                    break
        if expr is None:
            first_raw = [c for c in arg_nodes[0].children() if c.kind() not in _SG_COMMENT_KINDS]
            if not any(c.text() == ":" for c in first_raw):
                expr = next((c for c in first_raw if c.is_named()), None)
        val = _unquote_cs_cli_string(expr)
        if not val:
            continue
        if leaf in ("Command", "RootCommand"):
            if _CLI_CMD_TOKEN_RE.fullmatch(val):
                commands.append(val)
        elif _CS_FLAG_TOKEN_RE.fullmatch(val):
            flags.append(val)

    return commands, flags


def _sg_cli_lang_for_suffix(suffix: str) -> str | None:
    if suffix == ".go":
        return "go"
    if suffix == ".rs":
        return "rust"
    if suffix == ".cs":
        return "csharp"
    if suffix == ".tsx":
        return "tsx"
    if suffix in (".ts", ".mts", ".cts"):
        return "typescript"
    if suffix in (".js", ".jsx", ".mjs", ".cjs"):
        return "javascript"
    return None


def verify_polyglot_cli_contract(doc: SpecDocument, spec_file: Path | list[Path], report: ValidationReport) -> None:
    """Verify cli_args contracts across Python and Go (cobra), Rust (clap), Node/TS (commander/yargs), and C# (System.CommandLine) via ``SgRoot``."""
    from eidos.core.spec.contracts.source_rpc import _report_missing_spec_targets

    _report_missing_spec_targets(doc, spec_file, "CLI", report)
    source_files = collect_protocol_source_files(spec_file, _CLI_EXTS)
    if not source_files:
        return

    py_files = [p for p in source_files if p.suffix.lower() == ".py"]
    other_files = [p for p in source_files if p.suffix.lower() != ".py"]

    if py_files:
        _report_python_cli_parse_errors(doc, py_files, report)
        if len(py_files) == 1:
            verify_cli_contract_commands(doc, py_files[0], report)
        else:
            verify_cli_contract_commands_multi(
                doc,
                py_files,
                report,
                target_label=format_spec_target_label(spec_file),
            )

    if not other_files:
        return

    commands: list[str] = []
    flags: list[str] = []

    for path in other_files:
        suffix = path.suffix.lower()
        try:
            raw_text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            report.broken_references.append(
                f"Invalid CLI specification_file in {doc.file_path.name}: '{path.name}' failed to read ({exc})"
            )
            continue
        if suffix == ".go":
            cmds, flgs = _extract_go_cobra_cli_ast(raw_text)
        elif suffix == ".rs":
            cmds, flgs = _extract_rust_clap_cli_ast(raw_text)
        elif suffix in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts"):
            cmds, flgs = _extract_js_ts_cli_ast(raw_text, suffix)
        elif suffix == ".cs":
            cmds, flgs = _extract_cs_cli_ast(raw_text)
        else:
            continue
        if not cmds and not flgs:
            sg_lang = _sg_cli_lang_for_suffix(suffix)
            root = _sg_parse_cli_root(raw_text, sg_lang) if sg_lang else None
            if root is not None and root.find(kind="ERROR") is not None:
                report.broken_references.append(
                    f"Invalid CLI specification_file in {doc.file_path.name}: '{path.name}' contains syntax errors and yielded no CLI commands or flags"
                )
        commands.extend(cmds)
        flags.extend(flgs)

    commands = list(dict.fromkeys(commands))
    flags = list(dict.fromkeys(flags))
    if not commands and not flags:
        return

    target_label = format_spec_target_label(spec_file)
    body = strip_markdown_comments(doc.body or "")
    if commands:
        allowed = set(commands) | set(flags) | _BUILTIN_CLI_FLAGS
        check_forward_and_reverse_symbols(
            doc,
            target_label,
            body,
            commands,
            allowed_symbols=allowed,
            entity_label="CLI command",
            table_header_re=r"\b(?:command|subcommand)\b",
            backtick_prefixes=("command", "subcommand"),
            report=report,
        )

    for flg in flags:
        if not re.search(rf"(?<![A-Za-z0-9_-]){re.escape(flg)}(?![A-Za-z0-9_-])", body):
            report.broken_references.append(
                f"Contract drift in {doc.file_path.name}: CLI flag '{flg}' defined in '{target_label}' "
                f"is not documented in contract '{doc.doc_id}'"
            )
    if flags:
        flag_set = set(flags) | _BUILTIN_CLI_FLAGS
        seen_bad_flag: set[str] = set()
        for sec_chunk in iter_contract_interface_sections(body):
            for raw_line in sec_chunk.splitlines():
                for m_flg in re.finditer(r"`(--[A-Za-z][A-Za-z0-9_-]*)`", raw_line):
                    clause_before = re.split(r"[.;!?]", raw_line[: m_flg.start()])[-1]
                    if CONTRAST_CUE_RE.search(clause_before):
                        continue
                    cand_flg = m_flg.group(1)
                    if cand_flg not in flag_set and cand_flg not in seen_bad_flag:
                        seen_bad_flag.add(cand_flg)
                        report.broken_references.append(
                            f"Contract drift in {doc.file_path.name}: documented CLI flag '{cand_flg}' in contract '{doc.doc_id}' "
                            f"does not exist in '{target_label}'"
                        )


def _read_dsl_contract_text(
    doc: SpecDocument, spec_file: Path, protocol_label: str, report: ValidationReport
) -> tuple[str | None, UnicodeDecodeError | None]:
    """Read a contract DSL file fail-closed on OSError and binary non-UTF-8; preserve latin-1 comment recovery when valid declarations exist."""
    try:
        raw_bytes = spec_file.read_bytes()
    except OSError as exc:
        report.broken_references.append(
            f"Invalid {protocol_label} specification_file in {doc.file_path.name}: '{spec_file.name}' failed to read ({exc})"
        )
        return None, None
    try:
        return raw_bytes.decode("utf-8"), None
    except UnicodeDecodeError as exc:
        if b"\x00" in raw_bytes:
            report.broken_references.append(
                f"Invalid {protocol_label} specification_file in {doc.file_path.name}: '{spec_file.name}' is not valid UTF-8 ({exc})"
            )
            return None, exc
        return raw_bytes.decode("utf-8", errors="replace"), exc


def _check_balanced_dsl_tokens(tokens: Sequence[Any], pairs: tuple[tuple[str, str], ...]) -> str | None:
    """Verify balanced punctuation pairs across tokenized non-string/non-comment DSL tokens."""
    for open_ch, close_ch in pairs:
        depth = 0
        for tok in tokens:
            if tok.kind == "punct":
                if tok.text == open_ch:
                    depth += 1
                elif tok.text == close_ch:
                    depth -= 1
                    if depth < 0:
                        return f"unmatched '{close_ch}'"
        if depth != 0:
            return f"unclosed '{open_ch}'"
    return None


def _validate_mapping_fields(
    doc: SpecDocument,
    spec_file: Path,
    protocol_label: str,
    data: dict[str, Any],
    field_types: Sequence[tuple[str, type | tuple[type, ...], str]],
    report: ValidationReport,
) -> bool:
    """Fail closed when explicitly declared mapping/list contract fields have invalid types; return True if invalid."""
    invalid = False
    for key, expected_type, type_label in field_types:
        val = data.get(key)
        if val is not None and not isinstance(val, expected_type):
            report.broken_references.append(
                f"Invalid {protocol_label} specification_file in {doc.file_path.name}: '{spec_file.name}' field '{key}' must be a {type_label}"
            )
            invalid = True
    return invalid


def _ensure_spec_bytes_readable(
    doc: SpecDocument, spec_file: Path, protocol_label: str, report: ValidationReport
) -> bool:
    """Verify ``spec_file`` is readable on disk; report OSError fail-closed and return False on failure."""
    try:
        spec_file.read_bytes()
    except OSError as exc:
        report.broken_references.append(
            f"Invalid {protocol_label} specification_file in {doc.file_path.name}: '{spec_file.name}' failed to read ({exc})"
        )
        return False
    return True


def _parse_proto_file_checked(doc: SpecDocument, spec_file: Path, report: ValidationReport) -> ProtoDeclarations | None:
    """Read, delimiter/lexical-check, and parse a ``.proto`` specification file fail-closed."""
    text, decode_err = _read_dsl_contract_text(doc, spec_file, "Protobuf", report)
    if text is None:
        return None
    bal_err = _check_dsl_lexical_and_balance_errors(
        text,
        (("{", "}"), ("(", ")")),
        line_comments=("//",),
        block_comments=True,
        double_quotes=True,
        single_quotes=True,
    )
    if bal_err:
        report.broken_references.append(
            f"Invalid Protobuf specification_file in {doc.file_path.name}: '{spec_file.name}' failed to parse ({bal_err})"
        )
        return None
    proto = parse_proto_declarations(text)
    if decode_err is not None and not (proto.services or proto.rpcs or proto.top_level_types):
        report.broken_references.append(
            f"Invalid Protobuf specification_file in {doc.file_path.name}: '{spec_file.name}' is not valid UTF-8 ({decode_err})"
        )
        return None
    return proto


def _parse_graphql_file_checked(
    doc: SpecDocument, spec_file: Path, report: ValidationReport
) -> GraphqlDeclarations | None:
    """Read, delimiter/lexical-check, and parse a GraphQL SDL specification file fail-closed."""
    text, decode_err = _read_dsl_contract_text(doc, spec_file, "GraphQL", report)
    if text is None:
        return None
    bal_err = _check_dsl_lexical_and_balance_errors(
        text,
        (("{", "}"), ("(", ")"), ("[", "]")),
        line_comments=("#",),
        block_comments=False,
        double_quotes=True,
        single_quotes=False,
        block_strings=True,
    )
    if bal_err:
        report.broken_references.append(
            f"Invalid GraphQL specification_file in {doc.file_path.name}: '{spec_file.name}' failed to parse ({bal_err})"
        )
        return None
    gql = parse_graphql_declarations(text)
    if decode_err is not None and not (gql.operations or gql.non_root_fields):
        report.broken_references.append(
            f"Invalid GraphQL specification_file in {doc.file_path.name}: '{spec_file.name}' is not valid UTF-8 ({decode_err})"
        )
        return None
    return gql


def _has_unclosed_block_comment(tail: str) -> bool:
    """Return True if ``tail`` contains an unclosed ``/* ... */`` SQL block comment outside line comments."""
    depth = 0
    i = 0
    n = len(tail)
    while i < n:
        pair = tail[i : i + 2]
        if depth == 0 and (pair == "--" or tail[i] == "#"):
            nl = tail.find("\n", i + 1)
            i = n if nl == -1 else nl + 1
            continue
        if pair == "/*":
            depth += 1
            i += 2
        elif pair == "*/" and depth > 0:
            depth -= 1
            i += 2
        else:
            i += 1
    return depth > 0


def _validate_sql_ddl_file(doc: SpecDocument, path: Path, report: ValidationReport) -> None:
    """Fail closed on unreadable, non-UTF-8, or structurally corrupt SQL DDL / Prisma contract files."""
    text, decode_err = _read_dsl_contract_text(doc, path, "SQL/DDL", report)
    if text is None:
        return
    if path.suffix.lower() == ".prisma":
        bal_err = _check_dsl_lexical_and_balance_errors(
            text,
            (("{", "}"), ("(", ")")),
            line_comments=("//",),
            block_comments=True,
            double_quotes=True,
            single_quotes=False,
        )
        if bal_err:
            report.broken_references.append(
                f"Invalid SQL/DDL specification_file in {doc.file_path.name}: '{path.name}' failed to parse ({bal_err})"
            )
            return
        if decode_err is not None and not parse_prisma_declarations(text):
            report.broken_references.append(
                f"Invalid SQL/DDL specification_file in {doc.file_path.name}: '{path.name}' is not valid UTF-8 ({decode_err})"
            )
        return

    sql_tokens = tokenize_sql(text)
    bal_err = _check_balanced_dsl_tokens(sql_tokens, (("(", ")"),))
    if bal_err:
        report.broken_references.append(
            f"Invalid SQL/DDL specification_file in {doc.file_path.name}: '{path.name}' failed to parse ({bal_err})"
        )
        return
    if sql_tokens:
        last = sql_tokens[-1]
        if last.end == len(text):
            raw = text[last.start : last.end]
            unterminated: str | None = None
            if last.kind == "string":
                if raw.startswith("'"):
                    _, end_pos, _ = scan_doubled_quote(
                        raw + "\n", 1, "'", allow_backslash=True, smart_sql_backslash=True
                    )
                    if end_pos > len(raw):
                        unterminated = "unterminated string literal"
                elif raw[:2] in ("E'", "e'"):
                    _, end_pos, _ = scan_doubled_quote(raw + "\n", 2, "'", allow_backslash=True)
                    if end_pos > len(raw):
                        unterminated = "unterminated escape string literal"
                elif raw.startswith("$"):
                    delim = match_dollar_quote_delim(text, last.start)
                    if delim is not None and (len(raw) < 2 * len(delim) or not raw.endswith(delim)):
                        unterminated = "unterminated dollar-quoted string"
            elif last.kind == "quoted_ident" and raw[:1] in ('"', "`"):
                _, end_pos, _ = scan_doubled_quote(raw + "\n", 1, raw[0])
                if end_pos > len(raw):
                    unterminated = "unterminated quoted identifier"
            if unterminated:
                report.broken_references.append(
                    f"Invalid SQL/DDL specification_file in {doc.file_path.name}: '{path.name}' failed to parse ({unterminated})"
                )
                return
        tail = text[last.end :]
    else:
        tail = text
    if _has_unclosed_block_comment(tail):
        report.broken_references.append(
            f"Invalid SQL/DDL specification_file in {doc.file_path.name}: '{path.name}' failed to parse (unclosed block comment)"
        )
        return
    if decode_err is not None and not parse_sql_ddl_declarations(text):
        report.broken_references.append(
            f"Invalid SQL/DDL specification_file in {doc.file_path.name}: '{path.name}' is not valid UTF-8 ({decode_err})"
        )
