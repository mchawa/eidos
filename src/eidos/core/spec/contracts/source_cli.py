"""Tree-sitter polyglot CLI contract parity extractors for Go, Rust, Node/TS, C#, and Python (CMP-CONTRACT-PARITY-VALIDATOR)."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

from ast_grep_py import SgRoot

from eidos.core.spec.contracts.cli import (
    verify_cli_contract_commands,
    verify_cli_contract_commands_multi,
)
from eidos.core.spec.contracts.schema import (
    CONTRAST_CUE_RE,
    _match_triple_or_raw_quote_end,
    check_forward_and_reverse_symbols,
    collect_protocol_source_files,
    format_spec_target_label,
    iter_contract_interface_sections,
    strip_asciidoc_comments,
)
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


def _normalize_cs_empty_raw_strings(raw_text: str) -> str:
    """Replace empty C# 3-quote raw strings with same-length ``""    `` to avoid tree-sitter-c-sharp's 6-quote bug."""
    if '""""""' not in raw_text:
        return raw_text
    out: list[str] = []
    i = 0
    n = len(raw_text)
    while i < n:
        if raw_text[i] == '"' and raw_text.startswith('""""""', i) and (i == 0 or raw_text[i - 1] != '"'):
            end = _match_triple_or_raw_quote_end(raw_text, i, is_raw_triple=True, allow_multi_quote_raw=True)
            if end == i + 6:
                out.append('""    ')
                i = end
                continue
            if end > i + 6:
                out.append(raw_text[i:end])
                i = end
                continue
        out.append(raw_text[i])
        i += 1
    return "".join(out)


def _sg_parse_cli_root(raw_text: str, lang: str) -> Any | None:
    if not raw_text or lang not in _SUPPORTED_CLI_SG_LANGS:
        return None
    parse_text = _normalize_cs_empty_raw_strings(raw_text) if lang == "csharp" else raw_text
    try:
        return SgRoot(parse_text, lang).root()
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
            if ch.kind() != "enum_variant":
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


def verify_polyglot_cli_contract(doc: SpecDocument, spec_file: Path | list[Path], report: ValidationReport) -> None:
    """Verify cli_args contracts across Python and Go (cobra), Rust (clap), Node/TS (commander/yargs), and C# (System.CommandLine) via ``SgRoot``."""
    source_files = collect_protocol_source_files(spec_file, _CLI_EXTS)
    if not source_files:
        return

    py_files = [p for p in source_files if p.suffix.lower() == ".py"]
    other_files = [p for p in source_files if p.suffix.lower() != ".py"]

    if len(py_files) == 1:
        verify_cli_contract_commands(doc, py_files[0], report)
    elif len(py_files) > 1:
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
            raw_text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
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
        commands.extend(cmds)
        flags.extend(flgs)

    commands = list(dict.fromkeys(commands))
    flags = list(dict.fromkeys(flags))
    if not commands:
        return

    target_label = format_spec_target_label(spec_file)
    body = strip_asciidoc_comments(doc.body or "")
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
