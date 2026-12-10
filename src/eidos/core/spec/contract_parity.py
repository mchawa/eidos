"""Multi-protocol bidirectional CTR-* interface contract parity validator (CMP-CONTRACT-PARITY-VALIDATOR)."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import ClassVar

from eidos.core.index.ast_http import (
    HttpEndpointMeta,
    _extract_fastapi_auth_deps,
    _parse_cs_authorize_args,
    _parse_nestjs_auth_decorators,
    _parse_spring_auth_annotations,
    collect_aspnet_core_controller_bases,
    extract_http_endpoints_with_metadata,
    normalize_http_route_path,
)
from eidos.core.index.ast_indexer import get_ast_indexer
from eidos.core.spec.cli_contract_parity import _parse_python_ast, verify_cli_contract_commands
from eidos.core.spec.models import SpecDocument, ValidationReport
from eidos.core.spec.parser import strip_asciidoc_comments
from eidos.core.spec.schema_contract_parity import (
    CONTRAST_CUE_RE as _CONTRAST_CUE_RE,
)
from eidos.core.spec.schema_contract_parity import (
    _split_asciidoc_table_cells,
    check_forward_and_reverse_symbols,
    collect_protocol_source_files,
    iter_asciidoc_section_rows,
    iter_contract_interface_sections,
    iter_section_lines_with_auth_column,
    load_contract_mapping_file,
    strip_c_comments,
    verify_avro_contract,
    verify_sql_ddl_contract,
    verify_wsdl_contract,
)
from eidos.core.spec.source_contract_parity import (
    _extract_brace_body,
    extract_json_rpc_methods_from_text,
    find_auth_contradictions,
    verify_code_interface_contract,
    verify_mcp_contract,
    verify_polyglot_cli_contract,
    verify_trpc_contract,
    verify_websocket_contract,
)

_HTTP_VERBS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
_REST_HTTP_SOURCE_EXTS = frozenset(
    {
        ".py",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".mts",
        ".cts",
        ".go",
        ".rs",
        ".java",
        ".kt",
        ".kts",
        ".cs",
    }
)
_AUTH_EXPLICIT_ALLOW_ANON_RE = re.compile(r"(?:\[\s*AllowAnonymous\s*\]|\bAllowAnonymous\b)")
_AUTH_EXPLICIT_AUTHORIZE_RE = re.compile(
    r"(?:\[\s*Authorize(?:\s*\(([^)]*)\))?\s*\]|\b(?:Authorize|RequireAuthorization)\s*\(([^)]*)\))"
)
_AUTH_COL_ANON_RE = re.compile(r"\b(?:anonymous|public|none|unauthenticated|allowanonymous)\b", re.IGNORECASE)
_AUTH_COL_AUTH_RE = re.compile(
    r"\b(?:authorize|authorized|authenticated|protected|required|bearer|jwt)\b", re.IGNORECASE
)
_EXPRESS_OPT_PARAM_RE = re.compile(r"/[:][A-Za-z_][A-Za-z0-9_]*(?:\([^/)]*\))?$")
_REST_ROUTE_PATH_RE = re.compile(r"/[A-Za-z0-9._~/{}:<>\[\]?-]*")
_OPENAPI_ROUTE_PATH_RE = re.compile(r"/[A-Za-z0-9._~/{}:?-]*")


def _strip_route_query_string(raw_path: str) -> str:
    """Strip trailing ``?query`` / ``#fragment`` while preserving ASP.NET ``{id?}`` and Express ``:id?/subpath``."""
    brace_depth = 0
    angle_depth = 0
    bracket_depth = 0
    n = len(raw_path)
    for i, ch in enumerate(raw_path):
        if ch == "{":
            brace_depth += 1
        elif ch == "}" and brace_depth > 0:
            brace_depth -= 1
        elif ch == "<":
            angle_depth += 1
        elif ch == ">" and angle_depth > 0:
            angle_depth -= 1
        elif ch == "[":
            bracket_depth += 1
        elif ch == "]" and bracket_depth > 0:
            bracket_depth -= 1
        elif brace_depth == 0 and angle_depth == 0 and bracket_depth == 0:
            if ch == "#":
                return raw_path[:i]
            if ch == "?":
                is_express_opt = bool(
                    _EXPRESS_OPT_PARAM_RE.search(raw_path[:i]) and (i + 1 == n or raw_path[i + 1] in "/?#")
                )
                if not is_express_opt:
                    return raw_path[:i]
    return raw_path


def _extract_route_path_from_token(raw_token: str, *, allow_brackets: bool = True) -> str | None:
    """Validate a single non-whitespace route token and return its query-stripped path, or None."""
    if not raw_token or not raw_token.startswith("/") or any(c.isspace() for c in raw_token):
        return None
    stripped = _strip_route_query_string(raw_token)
    pat = _REST_ROUTE_PATH_RE if allow_brackets else _OPENAPI_ROUTE_PATH_RE
    return stripped if pat.fullmatch(stripped) else None


class ContractParityValidator:
    """Verifies bidirectional parity between CTR-* contract specs and specification_file targets across all 16 verifiable canonical protocols."""

    def _verify_cli_contract_commands(self, doc: SpecDocument, cli_file: Path, report: ValidationReport) -> None:
        verify_cli_contract_commands(doc, cli_file, report)

    @staticmethod
    def _strip_asciidoc_comments(body: str) -> str:
        """Strip AsciiDoc block comments (//// ... ////) and single-line comments (// ...) from contract body."""
        return strip_asciidoc_comments(body)

    def _verify_python_protocol_contract(self, doc: SpecDocument, spec_file: Path, report: ValidationReport) -> None:
        """Verify bidirectional parity between Python Protocol / ABC classes/methods in specification_file and the contract (DLT-2026-082)."""
        if spec_file.suffix != ".py":
            return
        try:
            tree = _parse_python_ast(spec_file.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, ValueError):
            return

        protocol_symbols: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                is_proto = any(
                    (isinstance(b, ast.Name) and b.id in ("Protocol", "ABC"))
                    or (isinstance(b, ast.Attribute) and b.attr in ("Protocol", "ABC"))
                    or (
                        isinstance(b, ast.Subscript)
                        and (
                            (isinstance(b.value, ast.Name) and b.value.id in ("Protocol", "ABC"))
                            or (isinstance(b.value, ast.Attribute) and b.value.attr in ("Protocol", "ABC"))
                        )
                    )
                    for b in node.bases
                )
                if is_proto:
                    protocol_symbols.append(node.name)
                    for item in node.body:
                        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and not item.name.startswith("_"):
                            protocol_symbols.append(item.name)

        protocol_symbols = list(dict.fromkeys(protocol_symbols))
        body = self._strip_asciidoc_comments(doc.body or "")
        for sym in protocol_symbols:
            if not re.search(rf"(?:`|\b){re.escape(sym)}\b", body):
                report.broken_references.append(
                    f"Contract drift in {doc.file_path.name}: Python protocol symbol '{sym}' defined in '{spec_file.name}' is not documented in contract '{doc.doc_id}'"
                )

        if protocol_symbols:
            proto_set = set(protocol_symbols)
            seen_doc_syms: set[str] = set()
            proto_doc_re = re.compile(
                r"`(?:(?:async\s+)?def\s+([A-Za-z_][A-Za-z0-9_]*)\s*\([^`]*\)|([A-Za-z_][A-Za-z0-9_]*)\s*\(\s*(?:self\b|[A-Za-z_][A-Za-z0-9_]*\s*:\s*[A-Za-z_])[^`]*\))`"
            )
            for sec_chunk in self._iter_contract_interface_sections(body):
                for raw_line in sec_chunk.splitlines():
                    for m in proto_doc_re.finditer(raw_line):
                        prefix_before = re.split(r"(?<!\\)\|", raw_line[: m.start()])[-1]
                        clause_before = re.split(r"[.;!?]", prefix_before)[-1]
                        if _CONTRAST_CUE_RE.search(clause_before):
                            continue
                        doc_sym = m.group(1) or m.group(2)
                        if doc_sym and doc_sym not in proto_set and doc_sym not in seen_doc_syms:
                            seen_doc_syms.add(doc_sym)
                            report.broken_references.append(
                                f"Contract drift in {doc.file_path.name}: documented Python protocol symbol '{doc_sym}' in contract '{doc.doc_id}' does not exist in '{spec_file.name}'"
                            )

    def _verify_rest_openapi_contract(self, doc: SpecDocument, spec_file: Path, report: ValidationReport) -> None:
        """Verify bidirectional parity between OpenAPI specification_file paths/webhooks and documented routes in the contract."""
        data = load_contract_mapping_file(doc, spec_file, "OpenAPI", report)
        if data is None:
            return
        paths = data.get("paths")
        webhooks = data.get("webhooks")
        has_paths = isinstance(paths, dict) and bool(paths)
        has_webhooks = isinstance(webhooks, dict) and bool(webhooks)
        if not has_paths and not has_webhooks:
            return
        body = self._strip_asciidoc_comments(doc.body or "")
        if has_paths:
            defined_routes = {str(k) for k in paths if str(k).startswith("/")}
            for route in sorted(defined_routes):
                if not re.search(rf"(?<![A-Za-z0-9_./:~-]){re.escape(route)}(?=$|[\s`\"'|),;\]>?])", body):
                    report.broken_references.append(
                        f"Contract drift in {doc.file_path.name}: OpenAPI path '{route}' defined in '{spec_file.name}' is not documented in contract '{doc.doc_id}'"
                    )

            sections_to_scan = self._iter_contract_interface_sections(body)

            doc_route_candidates: list[str] = []
            for sec_chunk in sections_to_scan:
                for raw_line, cells, _in_delimited, _is_first_row in iter_asciidoc_section_rows(sec_chunk):
                    if cells is not None:
                        has_verb = any(c.upper() in _HTTP_VERBS for c in cells)
                        for cell in cells:
                            if has_verb:
                                stripped_p = _extract_route_path_from_token(cell, allow_brackets=False)
                                if stripped_p is not None:
                                    doc_route_candidates.append(stripped_p)
                                    continue
                            m_comb = re.fullmatch(
                                r"(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+(/\S*)",
                                cell,
                            )
                            if m_comb:
                                stripped_c = _extract_route_path_from_token(m_comb.group(1), allow_brackets=False)
                                if stripped_c is not None:
                                    doc_route_candidates.append(stripped_c)
                    for m in re.finditer(
                        r"`\s*(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+(/[^\s`\r\n]*)(?:\s[^`\r\n]*)?`",
                        raw_line,
                    ):
                        prefix_before = raw_line[: m.start()]
                        if cells is not None:
                            prefix_before = re.split(r"(?<!\\)\|", prefix_before)[-1]
                        clause_before = re.split(r"[.;!?]", prefix_before)[-1]
                        if _CONTRAST_CUE_RE.search(clause_before):
                            continue
                        stripped_bt = _extract_route_path_from_token(m.group(1), allow_brackets=False)
                        if stripped_bt is not None:
                            doc_route_candidates.append(stripped_bt)

            seen_doc_routes: set[str] = set()
            for doc_route in doc_route_candidates:
                if "..." in doc_route or "*" in doc_route:
                    continue
                if doc_route not in defined_routes and doc_route not in seen_doc_routes:
                    seen_doc_routes.add(doc_route)
                    report.broken_references.append(
                        f"Contract drift in {doc.file_path.name}: documented OpenAPI path '{doc_route}' in contract '{doc.doc_id}' does not exist in '{spec_file.name}'"
                    )

        if has_webhooks:
            defined_webhooks = sorted(str(k) for k in webhooks)
            check_forward_and_reverse_symbols(
                doc,
                spec_file.name,
                body,
                defined_webhooks,
                entity_label="OpenAPI webhook",
                table_header_re=r"\bwebhook\b",
                backtick_prefixes=("webhook",),
                report=report,
            )

    @staticmethod
    def _collect_json_schema_allowed_names(node: object, out: set[str]) -> None:
        if isinstance(node, list):
            for item in node:
                ContractParityValidator._collect_json_schema_allowed_names(item, out)
            return
        if not isinstance(node, dict):
            return
        props = node.get("properties")
        if isinstance(props, dict):
            for k, v in props.items():
                out.add(str(k))
                ContractParityValidator._collect_json_schema_allowed_names(v, out)
        for def_key in ("$defs", "definitions"):
            defs = node.get(def_key)
            if isinstance(defs, dict):
                for k, v in defs.items():
                    out.add(str(k))
                    ContractParityValidator._collect_json_schema_allowed_names(v, out)
        for sub_key in ("items", "additionalProperties", "allOf", "anyOf", "oneOf", "then", "else"):
            if sub_key in node:
                ContractParityValidator._collect_json_schema_allowed_names(node[sub_key], out)

    def _verify_json_schema_contract(self, doc: SpecDocument, spec_file: Path, report: ValidationReport) -> None:
        """Verify bidirectional JSON Schema parity across top-level properties, $defs/definitions, and nested sub-schema properties."""
        data = load_contract_mapping_file(doc, spec_file, "JSON Schema", report)
        if data is None:
            return
        props = data.get("properties")
        has_props = isinstance(props, dict) and bool(props)
        defs_names: list[str] = []
        for def_key in ("$defs", "definitions"):
            raw_defs = data.get(def_key)
            if isinstance(raw_defs, dict):
                defs_names.extend(str(k) for k in raw_defs)
        defs_names = list(dict.fromkeys(defs_names))

        if not has_props and not defs_names:
            return

        body = self._strip_asciidoc_comments(doc.body or "")
        if has_props:
            raw_req = data.get("required")
            req_source = raw_req if (isinstance(raw_req, list) and len(raw_req) > 0) else props.keys()
            forward_targets = list(dict.fromkeys(str(p) for p in req_source if str(p) in props))
            entity_label = "JSON Schema property"
        else:
            forward_targets = defs_names
            entity_label = "JSON Schema definition"

        allowed_names: set[str] = set()
        self._collect_json_schema_allowed_names(data, allowed_names)

        check_forward_and_reverse_symbols(
            doc,
            spec_file.name,
            body,
            forward_targets,
            allowed_symbols=allowed_names,
            entity_label=entity_label,
            table_header_re=r"\b(?:property|field|definition)\b",
            backtick_prefixes=("property", "field", "def"),
            token_pattern=r"[A-Za-z_$][A-Za-z0-9_$-]*",
            report=report,
        )

    @staticmethod
    def _blank_proto_string_literals(text: str) -> str:
        """Blank single- and double-quoted string literal contents in comment-stripped ``.proto`` text."""
        if not text or ('"' not in text and "'" not in text):
            return text
        out: list[str] = []
        i = 0
        n = len(text)
        while i < n:
            ch = text[i]
            if ch in ('"', "'"):
                q = ch
                out.append(q)
                i += 1
                while i < n:
                    c = text[i]
                    if c == "\\" and i + 1 < n:
                        if text[i + 1] == "\n":
                            out.append("\n")
                        i += 2
                        continue
                    if c == q:
                        out.append(q)
                        i += 1
                        break
                    if c == "\n":
                        out.append("\n")
                    i += 1
                continue
            out.append(ch)
            i += 1
        return "".join(out)

    @staticmethod
    def _extract_proto_messages_and_enums(stripped_text: str) -> tuple[list[str], set[str]]:
        """Return (top_level_types, all_defined_types) for message and enum declarations in a .proto file."""
        cleaned_text = ContractParityValidator._blank_proto_string_literals(stripped_text)
        top_level: list[str] = []
        all_types: set[str] = set()
        depth = 0
        token_re = re.compile(r"\b(message|enum)\s+([A-Za-z_][A-Za-z0-9_]*)\b|[{}]")
        for tok in token_re.finditer(cleaned_text):
            raw = tok.group(0)
            if raw == "{":
                depth += 1
            elif raw == "}":
                depth = max(0, depth - 1)
            else:
                name = tok.group(2)
                if name:
                    all_types.add(name)
                    if depth == 0 and name not in top_level:
                        top_level.append(name)
        return top_level, all_types

    def _verify_grpc_proto_contract(self, doc: SpecDocument, spec_file: Path, report: ValidationReport) -> None:
        """Verify bidirectional parity between gRPC/Protobuf declarations in .proto specification_file and the contract (DLT-2026-082, DLT-2026-135)."""
        try:
            text = spec_file.read_text(encoding="utf-8")
        except OSError:
            return
        stripped_text = self._blank_proto_string_literals(strip_c_comments(text))
        services = re.findall(r"\bservice\s+([A-Za-z_][A-Za-z0-9_]*)\b", stripped_text)
        rpcs = re.findall(r"\brpc\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(", stripped_text)
        ordered_syms = list(dict.fromkeys([*services, *rpcs]))
        defined_syms = set(ordered_syms)
        body = self._strip_asciidoc_comments(doc.body or "")
        for sym in ordered_syms:
            if not re.search(rf"(?:`|\b){re.escape(sym)}\b", body):
                report.broken_references.append(
                    f"Contract drift in {doc.file_path.name}: gRPC symbol '{sym}' defined in '{spec_file.name}' is not documented in contract '{doc.doc_id}'"
                )

        iface_sections = self._iter_contract_interface_sections(body)
        grpc_doc_re = re.compile(r"`\s*(?:rpc|service)\s+([A-Za-z_][A-Za-z0-9_]*)\b")
        seen_doc_syms: set[str] = set()
        for sec_chunk in iface_sections:
            for raw_line in sec_chunk.splitlines():
                for m in grpc_doc_re.finditer(raw_line):
                    prefix_before = re.split(r"(?<!\\)\|", raw_line[: m.start()])[-1]
                    clause_before = re.split(r"[.;!?]", prefix_before)[-1]
                    if _CONTRAST_CUE_RE.search(clause_before):
                        continue
                    doc_sym = m.group(1)
                    if doc_sym not in defined_syms and doc_sym not in seen_doc_syms:
                        seen_doc_syms.add(doc_sym)
                        report.broken_references.append(
                            f"Contract drift in {doc.file_path.name}: documented gRPC symbol '{doc_sym}' in contract '{doc.doc_id}' does not exist in '{spec_file.name}'"
                        )

        top_proto_types, all_proto_types = self._extract_proto_messages_and_enums(stripped_text)
        for p_sym in top_proto_types:
            if not re.search(rf"(?:`|\b){re.escape(p_sym)}\b", body):
                report.broken_references.append(
                    f"Contract drift in {doc.file_path.name}: Protobuf symbol '{p_sym}' defined in '{spec_file.name}' is not documented in contract '{doc.doc_id}'"
                )
        proto_type_doc_re = re.compile(r"`\s*(?:message|enum)\s+([A-Za-z_][A-Za-z0-9_]*)\b")
        seen_proto_doc: set[str] = set()
        for sec_chunk in iface_sections:
            for raw_line in sec_chunk.splitlines():
                for pm in proto_type_doc_re.finditer(raw_line):
                    prefix_before = re.split(r"(?<!\\)\|", raw_line[: pm.start()])[-1]
                    clause_before = re.split(r"[.;!?]", prefix_before)[-1]
                    if _CONTRAST_CUE_RE.search(clause_before):
                        continue
                    doc_p_sym = pm.group(1)
                    if doc_p_sym not in all_proto_types and doc_p_sym not in seen_proto_doc:
                        seen_proto_doc.add(doc_p_sym)
                        report.broken_references.append(
                            f"Contract drift in {doc.file_path.name}: documented Protobuf symbol '{doc_p_sym}' in contract '{doc.doc_id}' does not exist in '{spec_file.name}'"
                        )

    @staticmethod
    def _strip_graphql_strings_and_comments(text: str) -> str:
        """Strip GraphQL ``\"\"\"...\"\"\"`` block strings, ``\"...\"`` strings, and ``#`` comments in one pass."""
        out: list[str] = []
        i = 0
        n = len(text)
        while i < n:
            if text.startswith('"""', i):
                i += 3
                nl_cnt = 0
                while i < n:
                    if text.startswith('\\"""', i):
                        i += 4
                    elif text.startswith('"""', i):
                        i += 3
                        break
                    else:
                        if text[i] == "\n":
                            nl_cnt += 1
                        i += 1
                out.append('""' + ("\n" * nl_cnt))
                continue
            ch = text[i]
            if ch == '"':
                i += 1
                nl_cnt = 0
                while i < n:
                    c = text[i]
                    if c == "\\" and i + 1 < n:
                        if text[i + 1] == "\n":
                            nl_cnt += 1
                        i += 2
                    elif c == '"':
                        i += 1
                        break
                    else:
                        if c == "\n":
                            nl_cnt += 1
                        i += 1
                out.append('""' + ("\n" * nl_cnt))
                continue
            if ch == "#":
                i += 1
                while i < n and text[i] not in "\r\n":
                    i += 1
                continue
            out.append(ch)
            i += 1
        return "".join(out)

    @staticmethod
    def _extract_graphql_block_fields(block: str) -> list[str]:
        """Extract field names at depth 0 inside a comment/string-stripped GraphQL type/interface/input block."""
        fields: list[str] = []
        i = 0
        n = len(block)
        p_depth = 0
        b_depth = 0
        k_depth = 0
        while i < n:
            ch = block[i]
            if ch == "(":
                p_depth += 1
                i += 1
                continue
            if ch == ")":
                if p_depth > 0:
                    p_depth -= 1
                i += 1
                continue
            if ch == "{":
                b_depth += 1
                i += 1
                continue
            if ch == "}":
                if b_depth > 0:
                    b_depth -= 1
                i += 1
                continue
            if ch == "[":
                k_depth += 1
                i += 1
                continue
            if ch == "]":
                if k_depth > 0:
                    k_depth -= 1
                i += 1
                continue
            if p_depth > 0 or b_depth > 0 or k_depth > 0:
                i += 1
                continue
            if ch == "@":
                m_dir = re.match(r"@[A-Za-z_][A-Za-z0-9_]*", block[i:])
                i += m_dir.end() if m_dir else 1
                continue
            if ch.isalpha() or ch == "_":
                m_id = re.match(r"[A-Za-z_][A-Za-z0-9_]*", block[i:])
                if m_id is not None:
                    name = m_id.group(0)
                    j = i + m_id.end()
                    while j < n and block[j] in " \t\r\n":
                        j += 1
                    if j < n and block[j] in ("(", ":"):
                        fields.append(name)
                    i += m_id.end()
                    continue
            i += 1
        return fields

    def _verify_graphql_contract(self, doc: SpecDocument, spec_file: Path, report: ValidationReport) -> None:
        """Verify bidirectional parity between root Query/Mutation/Subscription fields in GraphQL specification_file and the contract (DLT-2026-082)."""
        try:
            text = spec_file.read_text(encoding="utf-8")
        except OSError:
            return
        cleaned_sdl = self._strip_graphql_strings_and_comments(text)
        gql_top_keywords = frozenset(
            {"type", "extend", "input", "interface", "union", "enum", "scalar", "directive", "schema"}
        )
        operations: list[str] = []
        non_root_fields: set[str] = set()
        for hdr_match in re.finditer(
            r"\b(?:extend\s+)?(type|interface|input)\s+([A-Za-z_][A-Za-z0-9_]*)\b",
            cleaned_sdl,
        ):
            decl_kind = hdr_match.group(1)
            type_name = hdr_match.group(2)
            pos = hdr_match.end()
            n_sdl = len(cleaned_sdl)
            p_depth = 0
            in_implements = False
            expect_iface_name = False
            open_idx = -1
            while pos < n_sdl:
                ch = cleaned_sdl[pos]
                if p_depth > 0:
                    if ch == "(":
                        p_depth += 1
                    elif ch == ")":
                        p_depth -= 1
                    pos += 1
                    continue
                if ch in " \t\r\n,":
                    pos += 1
                    continue
                if ch == "(":
                    p_depth += 1
                    pos += 1
                    continue
                if ch == "{":
                    open_idx = pos
                    break
                if ch in (";", "}"):
                    break
                if ch == "@":
                    in_implements = False
                    expect_iface_name = False
                    m_dir = re.match(r"@[A-Za-z_][A-Za-z0-9_]*", cleaned_sdl[pos:])
                    if not m_dir:
                        break
                    pos += m_dir.end()
                    continue
                if ch == "&" and in_implements:
                    expect_iface_name = True
                    pos += 1
                    continue
                m_word = re.match(r"[A-Za-z_][A-Za-z0-9_]*", cleaned_sdl[pos:])
                if m_word:
                    word = m_word.group(0)
                    if word == "implements" and not in_implements:
                        in_implements = True
                        expect_iface_name = True
                        pos += len(word)
                        continue
                    if word in gql_top_keywords:
                        break
                    if expect_iface_name:
                        expect_iface_name = False
                        pos += len(word)
                        continue
                break
            if open_idx == -1:
                continue
            block = _extract_brace_body(cleaned_sdl, open_idx)
            block_fields = self._extract_graphql_block_fields(block)
            if decl_kind == "type" and type_name in ("Query", "Mutation", "Subscription"):
                operations.extend(block_fields)
            else:
                non_root_fields.update(block_fields)
        operations = list(dict.fromkeys(operations))
        body = self._strip_asciidoc_comments(doc.body or "")
        defined_ops = set(operations)
        for op in operations:
            if not re.search(rf"(?:`|\b){re.escape(op)}\b", body):
                report.broken_references.append(
                    f"Contract drift in {doc.file_path.name}: GraphQL operation '{op}' defined in '{spec_file.name}' is not documented in contract '{doc.doc_id}'"
                )

        allowed_reverse_ops = defined_ops | non_root_fields
        gql_keywords = {"type", "query", "mutation", "subscription", "input", "enum", "scalar", "interface", "union"}
        seen_doc_ops: set[str] = set()
        gql_backtick_re = re.compile(
            r"`((?:query|mutation|subscription)\s+([A-Za-z_][A-Za-z0-9_]*)\b[^`]*|([A-Za-z_][A-Za-z0-9_]*)\s*\(\s*[A-Za-z_][A-Za-z0-9_]*\s*:\s*[A-Za-z_\[][^`]*\)(?:\s*:\s*[A-Za-z_\[][^`]*)?|([A-Za-z_][A-Za-z0-9_]*)\s*\([^`]*\)\s*:\s*[A-Za-z_\[][^`]*)`"
        )
        for sec_chunk in self._iter_contract_interface_sections(body):
            for raw_line in sec_chunk.splitlines():
                for m in gql_backtick_re.finditer(raw_line):
                    clause_before = re.split(r"[.;!?]", raw_line[: m.start()])[-1]
                    if _CONTRAST_CUE_RE.search(clause_before):
                        continue
                    full_span = m.group(1)
                    if m.group(2) is not None and ("{" in full_span or "$" in full_span):
                        continue
                    doc_op = m.group(2) or m.group(3) or m.group(4)
                    if (
                        doc_op
                        and doc_op.lower() not in gql_keywords
                        and doc_op not in allowed_reverse_ops
                        and doc_op not in seen_doc_ops
                    ):
                        seen_doc_ops.add(doc_op)
                        report.broken_references.append(
                            f"Contract drift in {doc.file_path.name}: documented GraphQL operation '{doc_op}' in contract '{doc.doc_id}' does not exist in '{spec_file.name}'"
                        )

    @staticmethod
    def _iter_contract_interface_sections(body: str) -> list[str]:
        """Strip fenced code blocks and non-interface/contrastive H2 sections from a contract body."""
        return iter_contract_interface_sections(body)

    @staticmethod
    def _collect_rest_http_source_files(spec_target: Path | list[Path]) -> list[Path]:
        """Expand a file, directory, or path list into deduplicated non-test REST HTTP source files."""
        return collect_protocol_source_files(spec_target, _REST_HTTP_SOURCE_EXTS, skip_tests=True)

    @staticmethod
    def _parse_doc_auth_expectation(
        text: str,
        auth_cell: str = "",
    ) -> tuple[str, tuple[str, ...], tuple[str, ...]] | None:
        """Extract opt-in polyglot auth requirement (mode, policies, roles) from a contract route row or line."""

        def _extract_explicit(
            snippet: str,
            *,
            require_auth_name: bool,
        ) -> tuple[str, tuple[str, ...], tuple[str, ...]] | None:
            if _AUTH_EXPLICIT_ALLOW_ANON_RE.search(snippet):
                return ("allow_anonymous", (), ())

            # Spring annotations (@PermitAll, @PreAuthorize, @Secured, @RolesAllowed)
            sp_anon, sp_auth, sp_pols, sp_roles = _parse_spring_auth_annotations(snippet)
            if sp_anon:
                return ("allow_anonymous", (), ())
            if sp_auth:
                return ("authorize", tuple(sp_pols), tuple(sp_roles))

            # NestJS decorators (@Public(), @UseGuards(...), @Roles(...))
            ns_pub, ns_auth, ns_guards, ns_roles = _parse_nestjs_auth_decorators(snippet)
            if ns_pub:
                return ("allow_anonymous", (), ())
            if ns_auth:
                return ("authorize", tuple(ns_guards), tuple(ns_roles))

            # FastAPI Security(...) / Depends(...)
            fa_deps = _extract_fastapi_auth_deps(snippet, require_auth_name=require_auth_name)
            if fa_deps:
                return ("authorize", tuple(fa_deps), ())

            # ASP.NET Core [Authorize(...)] / RequireAuthorization(...)
            auth_matches = list(_AUTH_EXPLICIT_AUTHORIZE_RE.finditer(snippet))
            if auth_matches:
                policies: list[str] = []
                roles: list[str] = []
                for m in auth_matches:
                    args_str = m.group(1) or m.group(2) or ""
                    if args_str.strip():
                        p_list, r_list = _parse_cs_authorize_args(args_str)
                        policies.extend(p_list)
                        roles.extend(r_list)
                return ("authorize", tuple(dict.fromkeys(policies)), tuple(dict.fromkeys(roles)))
            return None

        if auth_cell:
            cell_explicit = _extract_explicit(auth_cell, require_auth_name=False)
            if cell_explicit is not None:
                return cell_explicit
            if _AUTH_COL_ANON_RE.search(auth_cell):
                return ("allow_anonymous", (), ())
            if _AUTH_COL_AUTH_RE.search(auth_cell):
                row_explicit = _extract_explicit(text, require_auth_name=True)
                if row_explicit is not None and row_explicit[0] == "authorize":
                    return row_explicit
                return ("authorize", (), ())
        return _extract_explicit(text, require_auth_name=True)

    def _extract_documented_rest_http_routes(
        self,
        body: str,
    ) -> dict[tuple[str, str], tuple[str, tuple[str, ...], tuple[str, ...]] | None]:
        """Parse documented (METHOD, normalized_path) routes and opt-in auth expectations from a CTR-* body."""
        documented: dict[tuple[str, str], tuple[str, tuple[str, ...], tuple[str, ...]] | None] = {}

        def _record(
            method: str,
            raw_path: str,
            auth_exp: tuple[str, tuple[str, ...], tuple[str, ...]] | None,
        ) -> None:
            if "..." in raw_path or "*" in raw_path:
                return
            norm_p = normalize_http_route_path(raw_path)
            if not norm_p:
                return
            key = (method.upper(), norm_p)
            if key not in documented or (documented[key] is None and auth_exp is not None):
                documented[key] = auth_exp

        def _is_route_row(clean_cells: list[str], stripped_line: str) -> bool:
            return any(_extract_route_path_from_token(c) is not None for c in clean_cells) or bool(
                re.search(r"\b(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+/", stripped_line)
            )

        backtick_route_re = re.compile(
            r"`\s*(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+(/[^\s`\r\n]*)(?:\s[^`\r\n]*)?`"
        )
        for sec_chunk in self._iter_contract_interface_sections(body):
            for raw_line, clean_cells, auth_cell in iter_section_lines_with_auth_column(sec_chunk, _is_route_row):
                if clean_cells is not None:
                    row_auth = self._parse_doc_auth_expectation(raw_line.strip(), auth_cell)
                    row_methods: list[str] = []
                    row_paths: list[str] = []
                    has_wildcard_path = False
                    matched_primary = False
                    for cell in clean_cells:
                        m_combined = re.fullmatch(
                            r"(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+(/\S*)",
                            cell,
                        )
                        if m_combined:
                            raw_comb_path = m_combined.group(2)
                            stripped_comb = _extract_route_path_from_token(raw_comb_path)
                            if stripped_comb is not None:
                                _record(m_combined.group(1), stripped_comb, row_auth)
                                matched_primary = True
                                continue
                            if "*" in raw_comb_path or "..." in raw_comb_path:
                                matched_primary = True
                                continue
                        stripped_cell_p = _extract_route_path_from_token(cell)
                        if stripped_cell_p is not None:
                            row_paths.append(stripped_cell_p)
                            continue
                        if (
                            cell.startswith("/")
                            and ("*" in cell or "..." in cell)
                            and not any(c.isspace() for c in cell)
                        ):
                            has_wildcard_path = True
                            continue
                        cell_words = re.findall(r"[A-Za-z]+", cell)
                        if (
                            cell_words
                            and all(w in _HTTP_VERBS for w in cell_words)
                            and re.fullmatch(r"[A-Za-z,\s/`*]+", cell)
                        ):
                            row_methods.extend(cell_words)
                    if row_methods and (row_paths or has_wildcard_path):
                        matched_primary = True
                        for verb in row_methods:
                            for path_val in row_paths:
                                _record(verb, path_val, row_auth)
                    if not matched_primary:
                        raw_cells = _split_asciidoc_table_cells(raw_line.strip(), strip_trailing_empty=False)
                        for raw_cell in raw_cells:
                            cell_matched = False
                            for m in backtick_route_re.finditer(raw_cell):
                                clause_before = re.split(r"[.;!?]", raw_cell[: m.start()])[-1]
                                if _CONTRAST_CUE_RE.search(clause_before):
                                    continue
                                raw_bt_path = m.group(2)
                                stripped_bt = _extract_route_path_from_token(raw_bt_path)
                                if stripped_bt is not None:
                                    _record(m.group(1), stripped_bt, row_auth)
                                    cell_matched = True
                                elif "*" in raw_bt_path or "..." in raw_bt_path:
                                    cell_matched = True
                            if cell_matched:
                                break
                    continue

                matches = list(backtick_route_re.finditer(raw_line))
                for idx_m, m in enumerate(matches):
                    clause_before = re.split(r"[.;!?]", raw_line[: m.start()])[-1]
                    if _CONTRAST_CUE_RE.search(clause_before):
                        continue
                    stripped_bt = _extract_route_path_from_token(m.group(2))
                    if stripped_bt is None:
                        continue
                    next_start = matches[idx_m + 1].start() if idx_m + 1 < len(matches) else len(raw_line)
                    auth_snippet = raw_line[m.end() : next_start]
                    m_contrast = _CONTRAST_CUE_RE.search(auth_snippet)
                    if m_contrast:
                        auth_snippet = auth_snippet[: m_contrast.start()]
                    line_auth = self._parse_doc_auth_expectation(auth_snippet)
                    _record(m.group(1), stripped_bt, line_auth)
        return documented

    def _verify_rest_http_contract(
        self,
        doc: SpecDocument,
        spec_target: Path | list[Path],
        report: ValidationReport,
    ) -> None:
        """Verify bidirectional (METHOD, path) and opt-in ASP.NET Core auth parity for rest_http / http_json contracts (DLT-2026-142)."""
        source_files = self._collect_rest_http_source_files(spec_target)
        if not source_files:
            return
        display_label = (
            spec_target.name
            if isinstance(spec_target, Path)
            else str(doc.model.specification_file or source_files[0].name)
        )
        indexer = get_ast_indexer()
        file_contents: list[tuple[Path, str]] = []
        for sf in source_files:
            try:
                content = sf.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            file_contents.append((sf, content))

        cs_files = [(sf, content) for sf, content in file_contents if sf.suffix.lower() == ".cs"]
        cs_bases = collect_aspnet_core_controller_bases(cs_files) if cs_files else None

        code_endpoints: dict[tuple[str, str], list[HttpEndpointMeta]] = {}
        for sf, content in file_contents:
            for ep in extract_http_endpoints_with_metadata(indexer, sf, content, base_controllers=cs_bases):
                code_endpoints.setdefault((ep.method, ep.path), []).append(ep)

        # Zero-route fallback: skip reverse scans when 0 framework endpoints are extracted (e.g. custom/stdlib servers).
        if not code_endpoints:
            return

        body = self._strip_asciidoc_comments(doc.body or "")
        doc_routes = self._extract_documented_rest_http_routes(body)

        for method, norm_path in sorted(code_endpoints):
            if (method, norm_path) not in doc_routes:
                report.broken_references.append(
                    f"Contract drift in {doc.file_path.name}: REST HTTP endpoint '{method} {norm_path}' defined in '{display_label}' is not documented in contract '{doc.doc_id}'"
                )

        for method, norm_path in doc_routes:
            if (method, norm_path) not in code_endpoints:
                report.broken_references.append(
                    f"Contract drift in {doc.file_path.name}: documented REST HTTP endpoint '{method} {norm_path}' in contract '{doc.doc_id}' does not exist in '{display_label}'"
                )

        for route_key, auth_exp in doc_routes.items():
            if auth_exp is None or route_key not in code_endpoints:
                continue
            method, norm_path = route_key
            cs_eps = [ep for ep in code_endpoints[route_key] if ep.auth_mode is not None]
            if not cs_eps:
                continue
            ep = cs_eps[0]
            assert ep.auth_mode is not None
            for kind, val in find_auth_contradictions(auth_exp, ep.auth_mode, ep.auth_policies, ep.auth_roles):
                if kind == "expected_authorize":
                    report.broken_references.append(
                        f"Contract drift in {doc.file_path.name}: REST HTTP endpoint '{method} {norm_path}' in contract '{doc.doc_id}' documents [Authorize] but code in '{display_label}' has effective auth '{val}'"
                    )
                elif kind == "missing_policy":
                    report.broken_references.append(
                        f"Contract drift in {doc.file_path.name}: REST HTTP endpoint '{method} {norm_path}' in contract '{doc.doc_id}' documents [Authorize(Policy = \"{val}\")] not matched in '{display_label}'"
                    )
                elif kind == "missing_role":
                    report.broken_references.append(
                        f"Contract drift in {doc.file_path.name}: REST HTTP endpoint '{method} {norm_path}' in contract '{doc.doc_id}' documents [Authorize(Roles = \"{val}\")] not matched in '{display_label}'"
                    )
                elif kind == "expected_anonymous":
                    report.broken_references.append(
                        f"Contract drift in {doc.file_path.name}: REST HTTP endpoint '{method} {norm_path}' in contract '{doc.doc_id}' documents [AllowAnonymous] but code in '{display_label}' enforces [Authorize]"
                    )

    def _verify_asyncapi_contract(self, doc: SpecDocument, spec_file: Path, report: ValidationReport) -> None:
        """Verify bidirectional parity between AsyncAPI 2.x/3.x channels & operations and the contract (DLT-2026-147)."""
        data = load_contract_mapping_file(doc, spec_file, "AsyncAPI", report)
        if data is None:
            return

        channels_raw = data.get("channels")
        operations_raw = data.get("operations")
        defined_channels: list[tuple[str, str]] = []  # (canonical_display, alt_key)
        defined_ops: list[str] = []
        valid_channel_tokens: set[str] = set()

        if isinstance(channels_raw, dict):
            for ch_key, ch_val in channels_raw.items():
                key_s = str(ch_key).strip()
                if not key_s or key_s.startswith("x-"):
                    continue
                addr_s = (
                    str(ch_val.get("address")).strip()
                    if isinstance(ch_val, dict) and isinstance(ch_val.get("address"), str) and ch_val["address"].strip()
                    else key_s
                )
                defined_channels.append((addr_s, key_s))
                valid_channel_tokens.add(addr_s)
                valid_channel_tokens.add(key_s)
                if isinstance(ch_val, dict):
                    for verb_k in ("publish", "subscribe"):
                        verb_obj = ch_val.get(verb_k)
                        if isinstance(verb_obj, dict) and isinstance(verb_obj.get("operationId"), str):
                            op_id = verb_obj["operationId"].strip()
                            if op_id:
                                defined_ops.append(op_id)

        if isinstance(operations_raw, dict):
            for op_key in operations_raw:
                op_s = str(op_key).strip()
                if op_s and not op_s.startswith("x-"):
                    defined_ops.append(op_s)

        defined_ops = list(dict.fromkeys(defined_ops))
        if not defined_channels and not defined_ops:
            return

        body = self._strip_asciidoc_comments(doc.body or "")
        for addr_s, key_s in defined_channels:
            matched = bool(
                re.search(rf"(?<![A-Za-z0-9_./:-]){re.escape(addr_s)}(?![A-Za-z0-9_./:-])", body)
                or (
                    key_s != addr_s and re.search(rf"(?<![A-Za-z0-9_./:-]){re.escape(key_s)}(?![A-Za-z0-9_./:-])", body)
                )
            )
            if not matched:
                report.broken_references.append(
                    f"Contract drift in {doc.file_path.name}: AsyncAPI channel '{addr_s}' defined in '{spec_file.name}' is not documented in contract '{doc.doc_id}'"
                )

        for op_name in defined_ops:
            if not re.search(rf"(?<![A-Za-z0-9_./:-]){re.escape(op_name)}(?![A-Za-z0-9_./:-])", body):
                report.broken_references.append(
                    f"Contract drift in {doc.file_path.name}: AsyncAPI operation '{op_name}' defined in '{spec_file.name}' is not documented in contract '{doc.doc_id}'"
                )

        defined_op_set = set(defined_ops)
        seen_phantom_ch: set[str] = set()
        seen_phantom_op: set[str] = set()
        for sec_chunk in self._iter_contract_interface_sections(body):
            for raw_line in sec_chunk.splitlines():
                for m_ch in re.finditer(
                    r"`\s*(?:channel|publish|subscribe|send|receive)\s+([A-Za-z0-9_./{}-]+)\s*`",
                    raw_line,
                    re.IGNORECASE,
                ):
                    clause_before = re.split(r"[.;!?]", raw_line[: m_ch.start()])[-1]
                    if _CONTRAST_CUE_RE.search(clause_before):
                        continue
                    cand = m_ch.group(1).strip()
                    if cand not in valid_channel_tokens and cand not in defined_op_set and cand not in seen_phantom_ch:
                        seen_phantom_ch.add(cand)
                        report.broken_references.append(
                            f"Contract drift in {doc.file_path.name}: documented AsyncAPI channel '{cand}' in contract '{doc.doc_id}' does not exist in '{spec_file.name}'"
                        )
                for m_op in re.finditer(
                    r"`\s*operation\s+([A-Za-z0-9_.-]+)\s*`",
                    raw_line,
                    re.IGNORECASE,
                ):
                    clause_before = re.split(r"[.;!?]", raw_line[: m_op.start()])[-1]
                    if _CONTRAST_CUE_RE.search(clause_before):
                        continue
                    cand = m_op.group(1).strip()
                    if cand not in defined_op_set and cand not in seen_phantom_op:
                        seen_phantom_op.add(cand)
                        report.broken_references.append(
                            f"Contract drift in {doc.file_path.name}: documented AsyncAPI operation '{cand}' in contract '{doc.doc_id}' does not exist in '{spec_file.name}'"
                        )

    def _verify_json_rpc_stdio_contract(self, doc: SpecDocument, spec_file: Path, report: ValidationReport) -> None:
        """Verify bidirectional parity between OpenRPC/JSON-RPC/MCP manifests or handler sources and the contract (DLT-2026-147)."""
        suffix = spec_file.suffix.lower()
        defined_methods: list[str] = []

        if suffix in (".yaml", ".yml", ".json"):
            data = load_contract_mapping_file(doc, spec_file, "JSON-RPC", report)
            if data is None:
                return
            raw_methods = data.get("methods")
            if isinstance(raw_methods, list):
                for entry in raw_methods:
                    if isinstance(entry, dict) and isinstance(entry.get("name"), str) and entry["name"].strip():
                        defined_methods.append(entry["name"].strip())
                    elif isinstance(entry, str) and entry.strip():
                        defined_methods.append(entry.strip())
            elif isinstance(raw_methods, dict):
                defined_methods.extend(str(k).strip() for k in raw_methods if str(k).strip())
            raw_tools = data.get("tools")
            if isinstance(raw_tools, list):
                for entry in raw_tools:
                    if isinstance(entry, dict) and isinstance(entry.get("name"), str) and entry["name"].strip():
                        defined_methods.append(entry["name"].strip())
        elif suffix in (".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts"):
            from eidos.core.index.ast_preprocess import blank_comments_outside_strings

            try:
                raw_text = spec_file.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return
            text = blank_comments_outside_strings(raw_text, suffix)
            defined_methods.extend(extract_json_rpc_methods_from_text(suffix, text))
        else:
            return

        defined_methods = list(dict.fromkeys(defined_methods))
        # Zero-method fallback for custom dispatchers
        if not defined_methods:
            return

        body = self._strip_asciidoc_comments(doc.body or "")
        for meth in defined_methods:
            if not re.search(rf"(?<![A-Za-z0-9_./:-]){re.escape(meth)}(?![A-Za-z0-9_./:-])", body):
                report.broken_references.append(
                    f"Contract drift in {doc.file_path.name}: JSON-RPC method '{meth}' defined in '{spec_file.name}' is not documented in contract '{doc.doc_id}'"
                )

        defined_set = set(defined_methods)
        seen_phantom: set[str] = set()
        for sec_chunk in self._iter_contract_interface_sections(body):
            method_col_idx: int | None = None
            for raw_line, cells, in_delimited, is_first_row in iter_asciidoc_section_rows(sec_chunk):
                if cells is not None:
                    if in_delimited and is_first_row:
                        method_col_idx = None
                        for idx, c in enumerate(cells):
                            if re.search(r"\b(?:method|tool|rpc)\b", c, re.IGNORECASE):
                                method_col_idx = idx
                                break
                        continue
                    if not in_delimited:
                        method_col_idx = None
                    if method_col_idx is not None and method_col_idx < len(cells):
                        cand = cells[method_col_idx].strip()
                        if (
                            re.fullmatch(r"[A-Za-z_][A-Za-z0-9_./:-]*", cand)
                            and cand not in defined_set
                            and cand not in seen_phantom
                        ):
                            seen_phantom.add(cand)
                            report.broken_references.append(
                                f"Contract drift in {doc.file_path.name}: documented JSON-RPC method '{cand}' in contract '{doc.doc_id}' does not exist in '{spec_file.name}'"
                            )
                    continue

                method_col_idx = None
                for m_doc in re.finditer(
                    r"`\s*(?:method|rpc|tool)\s+([A-Za-z_][A-Za-z0-9_./:-]*)\s*`",
                    raw_line,
                    re.IGNORECASE,
                ):
                    clause_before = re.split(r"[.;!?]", raw_line[: m_doc.start()])[-1]
                    if _CONTRAST_CUE_RE.search(clause_before):
                        continue
                    cand = m_doc.group(1).strip()
                    if cand not in defined_set and cand not in seen_phantom:
                        seen_phantom.add(cand)
                        report.broken_references.append(
                            f"Contract drift in {doc.file_path.name}: documented JSON-RPC method '{cand}' in contract '{doc.doc_id}' does not exist in '{spec_file.name}'"
                        )

    def _verify_wsdl_contract(self, doc: SpecDocument, spec_file: Path, report: ValidationReport) -> None:
        verify_wsdl_contract(doc, spec_file, report)

    def _verify_avro_contract(self, doc: SpecDocument, spec_file: Path, report: ValidationReport) -> None:
        verify_avro_contract(doc, spec_file, report)

    def _verify_sql_ddl_contract(
        self, doc: SpecDocument, spec_file: Path | list[Path], report: ValidationReport
    ) -> None:
        verify_sql_ddl_contract(doc, spec_file, report)

    def _verify_code_interface_contract(
        self, doc: SpecDocument, spec_file: Path | list[Path], report: ValidationReport
    ) -> None:
        verify_code_interface_contract(doc, spec_file, report)

    def _verify_trpc_contract(self, doc: SpecDocument, spec_file: Path | list[Path], report: ValidationReport) -> None:
        verify_trpc_contract(doc, spec_file, report)

    def _verify_websocket_contract(
        self, doc: SpecDocument, spec_file: Path | list[Path], report: ValidationReport
    ) -> None:
        verify_websocket_contract(doc, spec_file, report, parse_doc_auth=self._parse_doc_auth_expectation)

    def _verify_mcp_contract(self, doc: SpecDocument, spec_file: Path | list[Path], report: ValidationReport) -> None:
        verify_mcp_contract(doc, spec_file, report)

    _CONTRACT_PROTOCOL_VERIFIERS: ClassVar[dict[str, str]] = {
        "cli_args": "_verify_cli_contract_commands",
        "python_protocol": "_verify_python_protocol_contract",
        "openapi": "_verify_rest_openapi_contract",
        "rest_http": "_verify_rest_http_contract",
        "json_schema": "_verify_json_schema_contract",
        "protobuf": "_verify_grpc_proto_contract",
        "graphql": "_verify_graphql_contract",
        "asyncapi": "_verify_asyncapi_contract",
        "json_rpc_stdio": "_verify_json_rpc_stdio_contract",
        "code_interface": "_verify_code_interface_contract",
        "wsdl": "_verify_wsdl_contract",
        "avro": "_verify_avro_contract",
        "sql_ddl": "_verify_sql_ddl_contract",
        "trpc": "_verify_trpc_contract",
        "websocket": "_verify_websocket_contract",
        "mcp": "_verify_mcp_contract",
    }

    def _verify_contract_protocol(
        self,
        protocol: str,
        doc: SpecDocument,
        spec_file: Path | list[Path],
        report: ValidationReport,
    ) -> None:
        """Dispatch contract-to-specification_file verification via _CONTRACT_PROTOCOL_VERIFIERS."""
        method_name = self._CONTRACT_PROTOCOL_VERIFIERS.get(protocol)
        if not method_name:
            return
        if protocol == "cli_args":
            if isinstance(spec_file, Path) and spec_file.is_file() and spec_file.suffix == ".py":
                verify_cli_contract_commands(doc, spec_file, report)
            else:
                verify_polyglot_cli_contract(doc, spec_file, report)
            return
        verifier = getattr(self, method_name, None)
        if callable(verifier):
            verifier(doc, spec_file, report)
