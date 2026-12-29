"""Multi-protocol bidirectional CTR-* interface contract parity validator."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import ClassVar

from eidos.core.index.ast.indexer import get_ast_indexer
from eidos.core.index.http.ast_http import (
    HttpEndpointMeta,
    _extract_fastapi_auth_deps,
    _parse_cs_authorize_args,
    _parse_nestjs_auth_decorators,
    _parse_spring_auth_annotations,
    collect_aspnet_core_controller_bases,
    extract_http_endpoints_with_metadata,
    normalize_http_route_path,
)
from eidos.core.spec.contracts.cli import _parse_python_ast, verify_cli_contract_commands
from eidos.core.spec.contracts.cli_python import _report_python_cli_parse_errors
from eidos.core.spec.contracts.schema import (
    CONTRAST_CUE_RE as _CONTRAST_CUE_RE,
)
from eidos.core.spec.contracts.schema import (
    check_forward_and_reverse_symbols,
    collect_protocol_source_files,
    iter_contract_interface_sections,
    iter_markdown_section_rows,
    load_contract_mapping_file,
    split_markdown_table_cells,
    verify_avro_contract,
    verify_sql_ddl_contract,
    verify_wsdl_contract,
)
from eidos.core.spec.contracts.schema_ref import (
    _OPENAPI_METHOD_COL_HEADER_RE,
    _OPENAPI_PATH_COL_HEADER_RE,
    _extract_openapi_table_row_candidates,
    _is_openapi_op_documented,
    _is_openapi_route_documented,
    _is_openapi_route_row,
    collect_composed_object_properties,
    extract_openapi_base_prefixes,
    resolve_schema_node,
)
from eidos.core.spec.contracts.schema_ref import (
    extract_route_path_from_token as _extract_route_path_from_token,
)
from eidos.core.spec.contracts.schema_ref import (
    has_bare_route_wildcard as _has_bare_route_wildcard,
)
from eidos.core.spec.contracts.schema_ref import (
    is_multi_verb_backtick_match as _is_multi_verb_backtick_match,
)
from eidos.core.spec.contracts.schema_ref import (
    strip_route_query_string as _strip_route_query_string,
)
from eidos.core.spec.contracts.source_cli import (
    _ensure_spec_bytes_readable,
    _parse_graphql_file_checked,
    _parse_proto_file_checked,
    _validate_mapping_fields,
    _validate_sql_ddl_file,
)
from eidos.core.spec.contracts.source_parity import (
    extract_json_rpc_methods_from_text,
    find_auth_contradictions,
    verify_code_interface_contract,
    verify_mcp_contract,
    verify_polyglot_cli_contract,
    verify_trpc_contract,
    verify_websocket_contract,
)
from eidos.core.spec.contracts.source_rpc import (
    _check_rpc_source_syntax_if_empty,
    _read_rpc_source_text,
    _report_missing_spec_targets,
)
from eidos.core.spec.models import SpecDocument, ValidationReport
from eidos.core.spec.parser import strip_markdown_comments

_HTTP_VERBS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
_OPENAPI_HTTP_VERBS = frozenset({"get", "post", "put", "patch", "delete", "head", "options", "trace"})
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
_AUTH_COL_NOT_ANON_RE = re.compile(
    r"\b(?:no|not)\s+[\[`'\"@ ]*(?:anonymous|public|unauthenticated|allowanonymous)\b[\]`'\"()]*",
    re.IGNORECASE,
)
_NEGATED_EXPLICIT_ANON_RE = re.compile(
    r"\b(?:no|not)\s+[\[`'\"@ ]*(?:allowanonymous|permitall|public)\b[\]`'\"()]*",
    re.IGNORECASE,
)
_AUTH_COL_ANON_RE = re.compile(
    r"\b(?:anonymous|public|none|unauthenticated|allowanonymous|"
    r"not\s+(?:required|authenticated|protected|authorized)|"
    r"no\s+(?:auth(?:entication|orization)?(?:\s+required)?|bearer|jwt))\b",
    re.IGNORECASE,
)
_AUTH_COL_AUTH_RE = re.compile(
    r"\b(?:authorize|authorized|authenticated|protected|required|bearer|jwt)\b", re.IGNORECASE
)
_REST_PATH_COL_HEADER_RE = _OPENAPI_PATH_COL_HEADER_RE
_AUTH_COL_HEADER_RE = re.compile(r"\b(?:auth|authorization|authentication|access|security|permission)\b", re.IGNORECASE)

_ = _strip_route_query_string


class ContractParityValidator:
    """Verifies bidirectional parity between CTR-* contract specs and specification_file targets across all 16 verifiable canonical protocols."""

    def _verify_cli_contract_commands(self, doc: SpecDocument, cli_file: Path, report: ValidationReport) -> None:
        _report_python_cli_parse_errors(doc, [cli_file], report)
        verify_cli_contract_commands(doc, cli_file, report)

    @staticmethod
    def _strip_markdown_comments(body: str) -> str:
        """Strip HTML comments (``<!-- ... -->``) outside code spans and fences from contract body."""
        return strip_markdown_comments(body)

    def _verify_python_protocol_contract(self, doc: SpecDocument, spec_file: Path, report: ValidationReport) -> None:
        """Verify bidirectional parity between Python Protocol / ABC classes/methods in specification_file and the contract (DLT-2026-082)."""
        if spec_file.suffix != ".py":
            return
        try:
            tree = _parse_python_ast(spec_file.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, SyntaxError, ValueError) as exc:
            report.broken_references.append(
                f"Invalid Python protocol specification_file in {doc.file_path.name}: '{spec_file.name}' failed to read/parse ({exc})"
            )
            return

        def _base_leaf_name(expr: ast.expr) -> str | None:
            if isinstance(expr, ast.Subscript):
                expr = expr.value
            if isinstance(expr, ast.Name):
                return expr.id
            if isinstance(expr, ast.Attribute):
                return expr.attr
            return None

        classes = [node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)]
        proto_class_names: set[str] = set()
        for node in classes:
            is_direct = any(_base_leaf_name(b) in ("Protocol", "ABC") for b in node.bases) or any(
                kw.arg == "metaclass" and _base_leaf_name(kw.value) == "ABCMeta" for kw in node.keywords
            )
            if is_direct:
                proto_class_names.add(node.name)

        changed = True
        while changed:
            changed = False
            for node in classes:
                if node.name in proto_class_names:
                    continue
                if any(_base_leaf_name(b) in proto_class_names for b in node.bases):
                    proto_class_names.add(node.name)
                    changed = True

        protocol_symbols: list[str] = []
        allowed_dunders: set[str] = set()
        class_by_name = {node.name: node for node in classes}
        public_proto_ancestors: set[str] = set()
        for node in classes:
            if node.name not in proto_class_names or node.name.startswith("_"):
                continue
            stack = [bn for b in node.bases if (bn := _base_leaf_name(b)) is not None]
            while stack:
                anc_name = stack.pop()
                if anc_name in public_proto_ancestors:
                    continue
                public_proto_ancestors.add(anc_name)
                anc_node = class_by_name.get(anc_name)
                if anc_node is not None:
                    stack.extend(bn for b in anc_node.bases if (bn := _base_leaf_name(b)) is not None)
        for node in classes:
            if node.name not in proto_class_names:
                continue
            if node.name.startswith("_"):
                if node.name in public_proto_ancestors:
                    for item in node.body:
                        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and not item.name.startswith("_"):
                            allowed_dunders.add(item.name)
                continue
            protocol_symbols.append(node.name)
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if not item.name.startswith("_"):
                        protocol_symbols.append(item.name)
                    elif item.name.startswith("__") and item.name.endswith("__"):
                        allowed_dunders.add(item.name)

        protocol_symbols = list(dict.fromkeys(protocol_symbols))
        body = self._strip_markdown_comments(doc.body or "")
        for sym in protocol_symbols:
            if not re.search(rf"(?:`|\b){re.escape(sym)}\b", body):
                report.broken_references.append(
                    f"Contract drift in {doc.file_path.name}: Python protocol symbol '{sym}' defined in '{spec_file.name}' is not documented in contract '{doc.doc_id}'"
                )

        if protocol_symbols:
            proto_set = set(protocol_symbols) | allowed_dunders
            seen_doc_syms: set[str] = set()
            proto_doc_re = re.compile(
                r"`(?:(?:async\s+)?def\s+([A-Za-z_][A-Za-z0-9_]*)\s*\([^`]*\)|([A-Za-z_][A-Za-z0-9_]*)\s*\(\s*(?:self\b|[A-Za-z_][A-Za-z0-9_]*\s*:\s*[A-Za-z_])[^`]*\))(?:\s*->[^`]*)?`"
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
        """Verify bidirectional parity between OpenAPI specification_file paths/methods/webhooks and documented routes in the contract."""
        data = load_contract_mapping_file(doc, spec_file, "OpenAPI", report)
        if data is None:
            return
        if _validate_mapping_fields(
            doc, spec_file, "OpenAPI", data, (("paths", dict, "mapping"), ("webhooks", dict, "mapping")), report
        ):
            return
        paths = data.get("paths")
        webhooks = data.get("webhooks")
        has_paths = isinstance(paths, dict) and bool(paths)
        has_webhooks = isinstance(webhooks, dict) and bool(webhooks)
        if not has_paths and not has_webhooks:
            return
        body = self._strip_markdown_comments(doc.body or "")
        if has_paths:
            base_prefixes = extract_openapi_base_prefixes(data)
            defined_routes: set[str] = set()
            defined_path_methods: dict[str, set[str]] = {}
            valid_route_map: dict[str, str] = {}
            for raw_k, raw_item in paths.items():
                route = str(raw_k)
                if not route.startswith("/"):
                    continue
                defined_routes.add(route)
                valid_route_map[route] = route
                resolved_item = resolve_schema_node(data, raw_item)
                if isinstance(resolved_item, dict):
                    methods_here = {str(mk).upper() for mk in resolved_item if str(mk).lower() in _OPENAPI_HTTP_VERBS}
                    if methods_here:
                        defined_path_methods[route] = methods_here
                for bp in base_prefixes:
                    prefixed = bp if route == "/" else f"{bp}{route}"
                    valid_route_map.setdefault(prefixed, route)
                    if route == "/":
                        valid_route_map.setdefault(f"{bp}/", route)

            sections_to_scan = self._iter_contract_interface_sections(body)
            doc_route_candidates: list[tuple[str | None, str]] = []
            for sec_chunk in sections_to_scan:
                method_col_idx: int | None = None
                path_col_idx: int | None = None
                for raw_line, cells, in_delimited, is_first_row in iter_markdown_section_rows(sec_chunk):
                    if cells is not None:
                        if in_delimited and is_first_row:
                            method_col_idx = path_col_idx = None
                            if not _is_openapi_route_row(cells, raw_line.strip()):
                                for ci, hdr in enumerate(cells):
                                    if method_col_idx is None and _OPENAPI_METHOD_COL_HEADER_RE.search(hdr):
                                        method_col_idx = ci
                                    if path_col_idx is None and _REST_PATH_COL_HEADER_RE.search(hdr):
                                        path_col_idx = ci
                                continue
                        elif not in_delimited:
                            method_col_idx = path_col_idx = None
                        doc_route_candidates.extend(
                            _extract_openapi_table_row_candidates(cells, method_col_idx, path_col_idx)
                        )
                    else:
                        method_col_idx = path_col_idx = None
                    for m in re.finditer(
                        r"`\s*(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS|TRACE)\s+(/[^\s`\r\n]*)(?:\s[^`\r\n]*)?`",
                        raw_line,
                    ):
                        if _is_multi_verb_backtick_match(m.group(0), m.group(2)):
                            continue
                        prefix_before = raw_line[: m.start()]
                        if cells is not None:
                            prefix_before = re.split(r"(?<!\\)\|", prefix_before)[-1]
                        clause_before = re.split(r"[.;!?]", prefix_before)[-1]
                        if _CONTRAST_CUE_RE.search(clause_before):
                            continue
                        stripped_bt = _extract_route_path_from_token(m.group(2), allow_brackets=False)
                        if stripped_bt is not None:
                            doc_route_candidates.append((m.group(1), stripped_bt))

            documented_ops_by_route: dict[str, set[str]] = {}
            has_documented_ops = False
            for doc_method, doc_route in doc_route_candidates:
                if doc_method is not None:
                    has_documented_ops = True
                    if (canon_op := valid_route_map.get(doc_route)) is not None:
                        documented_ops_by_route.setdefault(canon_op, set()).add(doc_method)

            for route in sorted(defined_routes):
                if not _is_openapi_route_documented(body, route, base_prefixes):
                    report.broken_references.append(
                        f"Contract drift in {doc.file_path.name}: OpenAPI path '{route}' defined in '{spec_file.name}' is not documented in contract '{doc.doc_id}'"
                    )
                    continue
                methods_for_route = sorted(defined_path_methods.get(route, ()))
                route_doc_ops = documented_ops_by_route.get(route, set())
                if methods_for_route and (
                    has_documented_ops
                    or any(
                        _is_openapi_op_documented(body, m, route, base_prefixes, route_doc_ops)
                        for m in methods_for_route
                    )
                ):
                    for method in methods_for_route:
                        if not _is_openapi_op_documented(body, method, route, base_prefixes, route_doc_ops):
                            report.broken_references.append(
                                f"Contract drift in {doc.file_path.name}: OpenAPI operation '{method} {route}' defined in '{spec_file.name}' is not documented in contract '{doc.doc_id}'"
                            )

            seen_missing_paths: set[str] = set()
            seen_missing_ops: set[tuple[str, str]] = set()
            for doc_method, doc_route in doc_route_candidates:
                if "..." in doc_route or "*" in doc_route:
                    continue
                canonical_route = valid_route_map.get(doc_route)
                if canonical_route is None:
                    if doc_route not in seen_missing_paths:
                        seen_missing_paths.add(doc_route)
                        report.broken_references.append(
                            f"Contract drift in {doc.file_path.name}: documented OpenAPI path '{doc_route}' in contract '{doc.doc_id}' does not exist in '{spec_file.name}'"
                        )
                    continue
                if doc_method is not None:
                    allowed_methods = defined_path_methods.get(canonical_route)
                    if allowed_methods and doc_method not in allowed_methods:
                        op_key = (doc_method, doc_route)
                        if op_key not in seen_missing_ops:
                            seen_missing_ops.add(op_key)
                            report.broken_references.append(
                                f"Contract drift in {doc.file_path.name}: documented OpenAPI operation '{doc_method} {doc_route}' in contract '{doc.doc_id}' does not exist in '{spec_file.name}'"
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
        for map_key in ("patternProperties", "dependentSchemas"):
            sub_map = node.get(map_key)
            if isinstance(sub_map, dict):
                for v in sub_map.values():
                    ContractParityValidator._collect_json_schema_allowed_names(v, out)
        deps = node.get("dependencies")
        if isinstance(deps, dict):
            for k, v in deps.items():
                out.add(str(k))
                if isinstance(v, dict):
                    ContractParityValidator._collect_json_schema_allowed_names(v, out)
                elif isinstance(v, list):
                    for dep_name in v:
                        if isinstance(dep_name, str) and dep_name:
                            out.add(dep_name)
        dep_req = node.get("dependentRequired")
        if isinstance(dep_req, dict):
            for k, v in dep_req.items():
                out.add(str(k))
                if isinstance(v, list):
                    for dep_name in v:
                        if isinstance(dep_name, str) and dep_name:
                            out.add(dep_name)
        for sub_key in (
            "items",
            "prefixItems",
            "additionalProperties",
            "contains",
            "allOf",
            "anyOf",
            "oneOf",
            "if",
            "then",
            "else",
        ):
            if sub_key in node:
                ContractParityValidator._collect_json_schema_allowed_names(node[sub_key], out)

    def _verify_json_schema_contract(self, doc: SpecDocument, spec_file: Path, report: ValidationReport) -> None:
        """Verify bidirectional JSON Schema parity across top-level/composed properties, root $ref, $defs/definitions, and nested sub-schema properties."""
        data = load_contract_mapping_file(doc, spec_file, "JSON Schema", report)
        if data is None:
            return
        if _validate_mapping_fields(
            doc,
            spec_file,
            "JSON Schema",
            data,
            (("properties", dict, "mapping"), ("$defs", dict, "mapping"), ("definitions", dict, "mapping")),
            report,
        ):
            return
        composed_props, composed_req = collect_composed_object_properties(data, data)
        has_props = bool(composed_props)
        defs_names: list[str] = []
        for def_key in ("$defs", "definitions"):
            raw_defs = data.get(def_key)
            if isinstance(raw_defs, dict):
                defs_names.extend(str(k) for k in raw_defs)
        defs_names = list(dict.fromkeys(defs_names))

        if not has_props and not defs_names:
            return

        body = self._strip_markdown_comments(doc.body or "")
        if has_props:
            req_source = composed_req if composed_req else composed_props.keys()
            forward_targets = list(dict.fromkeys(str(p) for p in req_source if str(p) in composed_props))
            if not forward_targets:
                forward_targets = list(dict.fromkeys(str(p) for p in composed_props))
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

    def _verify_grpc_proto_contract(self, doc: SpecDocument, spec_file: Path, report: ValidationReport) -> None:
        """Verify bidirectional parity between gRPC/Protobuf declarations in .proto specification_file and the contract (DLT-2026-082, DLT-2026-135, DLT-2026-219)."""
        proto = _parse_proto_file_checked(doc, spec_file, report)
        if proto is None:
            return
        ordered_syms = list(dict.fromkeys([*proto.services, *proto.rpcs]))
        service_set = set(proto.services)
        rpc_set = set(proto.rpcs)
        body = self._strip_markdown_comments(doc.body or "")
        for sym in ordered_syms:
            if not re.search(rf"(?:`|\b){re.escape(sym)}\b", body):
                report.broken_references.append(
                    f"Contract drift in {doc.file_path.name}: gRPC symbol '{sym}' defined in '{spec_file.name}' is not documented in contract '{doc.doc_id}'"
                )

        iface_sections = self._iter_contract_interface_sections(body)
        grpc_doc_re = re.compile(r"`\s*(rpc|service)\s+([A-Za-z_][A-Za-z0-9_.]*)")
        seen_doc_syms: set[str] = set()
        for sec_chunk in iface_sections:
            for raw_line in sec_chunk.splitlines():
                for m in grpc_doc_re.finditer(raw_line):
                    prefix_before = re.split(r"(?<!\\)\|", raw_line[: m.start()])[-1]
                    clause_before = re.split(r"[.;!?]", prefix_before)[-1]
                    if _CONTRAST_CUE_RE.search(clause_before):
                        continue
                    kind = m.group(1)
                    doc_sym = m.group(2).rstrip(".")
                    leaf = doc_sym.rsplit(".", 1)[-1]
                    target_set = service_set if kind == "service" else rpc_set
                    if leaf not in target_set and doc_sym not in seen_doc_syms:
                        seen_doc_syms.add(doc_sym)
                        report.broken_references.append(
                            f"Contract drift in {doc.file_path.name}: documented gRPC symbol '{doc_sym}' in contract '{doc.doc_id}' does not exist in '{spec_file.name}'"
                        )

        top_proto_types = proto.top_level_types
        all_proto_types = proto.all_types
        for p_sym in top_proto_types:
            if not re.search(rf"(?:`|\b){re.escape(p_sym)}\b", body):
                report.broken_references.append(
                    f"Contract drift in {doc.file_path.name}: Protobuf symbol '{p_sym}' defined in '{spec_file.name}' is not documented in contract '{doc.doc_id}'"
                )
        proto_type_doc_re = re.compile(r"`\s*(?:message|enum)\s+([A-Za-z_][A-Za-z0-9_.]*)")
        seen_proto_doc: set[str] = set()
        for sec_chunk in iface_sections:
            for raw_line in sec_chunk.splitlines():
                for pm in proto_type_doc_re.finditer(raw_line):
                    prefix_before = re.split(r"(?<!\\)\|", raw_line[: pm.start()])[-1]
                    clause_before = re.split(r"[.;!?]", prefix_before)[-1]
                    if _CONTRAST_CUE_RE.search(clause_before):
                        continue
                    doc_p_sym = pm.group(1).rstrip(".")
                    leaf_p = doc_p_sym.rsplit(".", 1)[-1]
                    if (
                        doc_p_sym not in all_proto_types
                        and leaf_p not in all_proto_types
                        and doc_p_sym not in seen_proto_doc
                    ):
                        seen_proto_doc.add(doc_p_sym)
                        report.broken_references.append(
                            f"Contract drift in {doc.file_path.name}: documented Protobuf symbol '{doc_p_sym}' in contract '{doc.doc_id}' does not exist in '{spec_file.name}'"
                        )

    def _verify_graphql_contract(self, doc: SpecDocument, spec_file: Path, report: ValidationReport) -> None:
        """Verify bidirectional parity between root GraphQL operations in specification_file and the contract (DLT-2026-082, DLT-2026-219)."""
        gql = _parse_graphql_file_checked(doc, spec_file, report)
        if gql is None:
            return
        operations = list(gql.operations)
        non_root_fields = gql.non_root_fields
        body = self._strip_markdown_comments(doc.body or "")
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
                    prefix_before = re.split(r"(?<!\\)\|", raw_line[: m.start()])[-1]
                    clause_before = re.split(r"[.;!?]", prefix_before)[-1]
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
            cleaned_snippet = _NEGATED_EXPLICIT_ANON_RE.sub("", snippet)
            if _AUTH_EXPLICIT_ALLOW_ANON_RE.search(cleaned_snippet):
                return ("allow_anonymous", (), ())

            # Spring annotations (@PermitAll, @PreAuthorize, @Secured, @RolesAllowed)
            sp_anon, sp_auth, sp_pols, sp_roles = _parse_spring_auth_annotations(cleaned_snippet)
            if sp_anon:
                return ("allow_anonymous", (), ())
            if sp_auth:
                return ("authorize", tuple(sp_pols), tuple(sp_roles))

            # NestJS decorators (@Public(), @UseGuards(...), @Roles(...))
            ns_pub, ns_auth, ns_guards, ns_roles = _parse_nestjs_auth_decorators(cleaned_snippet)
            if ns_pub:
                return ("allow_anonymous", (), ())
            if ns_auth:
                return ("authorize", tuple(ns_guards), tuple(ns_roles))

            # FastAPI Security(...) / Depends(...)
            fa_deps = _extract_fastapi_auth_deps(cleaned_snippet, require_auth_name=require_auth_name)
            if fa_deps:
                return ("authorize", tuple(fa_deps), ())

            # ASP.NET Core [Authorize(...)] / RequireAuthorization(...)
            auth_matches = list(_AUTH_EXPLICIT_AUTHORIZE_RE.finditer(cleaned_snippet))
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
            if _AUTH_COL_NOT_ANON_RE.search(auth_cell):
                cell_explicit = _extract_explicit(auth_cell, require_auth_name=False)
                if cell_explicit is not None and cell_explicit[0] == "authorize":
                    return cell_explicit
                row_explicit = _extract_explicit(text, require_auth_name=True)
                if row_explicit is not None and row_explicit[0] == "authorize":
                    return row_explicit
                return ("authorize", (), ())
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
            if _has_bare_route_wildcard(raw_path):
                return
            norm_p = normalize_http_route_path(raw_path)
            if not norm_p:
                return
            key = (method.upper(), norm_p)
            if key not in documented or (documented[key] is None and auth_exp is not None):
                documented[key] = auth_exp

        def _strip_row_contrast_clauses(row_text: str) -> str:
            parts = split_markdown_table_cells(row_text)
            cleaned_parts: list[str] = []
            for part in parts:
                m_c = _CONTRAST_CUE_RE.search(part)
                cleaned_parts.append(part[: m_c.start()] if m_c else part)
            return " | ".join(cleaned_parts)

        def _is_route_row(clean_cells: list[str], stripped_line: str) -> bool:
            return any(_extract_route_path_from_token(c) is not None for c in clean_cells) or bool(
                re.search(r"\b(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+/", stripped_line)
            )

        backtick_route_re = re.compile(
            r"`\s*(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+(/[^\s`\r\n]*)(?:\s[^`\r\n]*)?`"
        )
        for sec_chunk in self._iter_contract_interface_sections(body):
            auth_col_idx: int | None = None
            path_col_idx: int | None = None
            for raw_line, clean_cells, in_delimited, is_first_row in iter_markdown_section_rows(sec_chunk):
                if clean_cells is None:
                    auth_col_idx = None
                    path_col_idx = None
                    if not raw_line.strip():
                        continue
                else:
                    if in_delimited and is_first_row:
                        auth_col_idx = None
                        path_col_idx = None
                        if not _is_route_row(clean_cells, raw_line.strip()):
                            for ci, hdr in enumerate(clean_cells):
                                if auth_col_idx is None and _AUTH_COL_HEADER_RE.search(hdr):
                                    auth_col_idx = ci
                                if path_col_idx is None and _REST_PATH_COL_HEADER_RE.search(hdr):
                                    path_col_idx = ci
                            continue
                    auth_cell = (
                        clean_cells[auth_col_idx]
                        if auth_col_idx is not None and auth_col_idx < len(clean_cells)
                        else ""
                    )
                    row_auth = self._parse_doc_auth_expectation(
                        _strip_row_contrast_clauses(raw_line.strip()), auth_cell
                    )
                    row_methods: list[str] = []
                    row_paths: list[str] = []
                    has_wildcard_path = False
                    matched_primary = False
                    for ci, cell in enumerate(clean_cells):
                        m_combined = re.fullmatch(
                            r"(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+(/\S*)",
                            cell,
                        )
                        if m_combined:
                            raw_comb_path = m_combined.group(2)
                            stripped_comb = _extract_route_path_from_token(raw_comb_path)
                            if stripped_comb is not None and not _has_bare_route_wildcard(stripped_comb):
                                _record(m_combined.group(1), stripped_comb, row_auth)
                                matched_primary = True
                                continue
                            if _has_bare_route_wildcard(raw_comb_path):
                                matched_primary = True
                                continue
                        if path_col_idx is None or ci == path_col_idx:
                            stripped_cell_p = _extract_route_path_from_token(cell)
                            if stripped_cell_p is not None and not _has_bare_route_wildcard(stripped_cell_p):
                                row_paths.append(stripped_cell_p)
                                continue
                            if (
                                cell.startswith("/")
                                and _has_bare_route_wildcard(cell)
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
                        raw_cells = split_markdown_table_cells(raw_line.strip())
                        for raw_cell in raw_cells:
                            cell_matched = False
                            for m in backtick_route_re.finditer(raw_cell):
                                if _is_multi_verb_backtick_match(m.group(0), m.group(2)):
                                    continue
                                clause_before = re.split(r"[.;!?]", raw_cell[: m.start()])[-1]
                                if _CONTRAST_CUE_RE.search(clause_before):
                                    continue
                                raw_bt_path = m.group(2)
                                stripped_bt = _extract_route_path_from_token(raw_bt_path)
                                if stripped_bt is not None and not _has_bare_route_wildcard(stripped_bt):
                                    _record(m.group(1), stripped_bt, row_auth)
                                    cell_matched = True
                                elif _has_bare_route_wildcard(raw_bt_path):
                                    cell_matched = True
                            if cell_matched:
                                break
                    continue

                matches = list(backtick_route_re.finditer(raw_line))
                for idx_m, m in enumerate(matches):
                    if _is_multi_verb_backtick_match(m.group(0), m.group(2)):
                        continue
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
        _report_missing_spec_targets(doc, spec_target, "REST HTTP", report)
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
            content = _read_rpc_source_text(doc, sf, "REST HTTP", report)
            if content is not None:
                file_contents.append((sf, content))

        cs_files = [(sf, content) for sf, content in file_contents if sf.suffix.lower() == ".cs"]
        cs_bases = collect_aspnet_core_controller_bases(cs_files) if cs_files else None

        code_endpoints: dict[tuple[str, str], list[HttpEndpointMeta]] = {}
        for sf, content in file_contents:
            sf_eps = extract_http_endpoints_with_metadata(indexer, sf, content, base_controllers=cs_bases)
            sf_suf = sf.suffix.lower()
            if not sf_eps and sf_suf in _REST_HTTP_SOURCE_EXTS:
                _check_rpc_source_syntax_if_empty(doc, sf, sf_suf, content, "REST HTTP", report)
            for ep in sf_eps:
                code_endpoints.setdefault((ep.method, ep.path), []).append(ep)

        # Zero-route fallback: skip reverse scans when 0 framework endpoints are extracted (e.g. custom/stdlib servers).
        if not code_endpoints:
            return

        body = self._strip_markdown_comments(doc.body or "")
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
        if _validate_mapping_fields(
            doc, spec_file, "AsyncAPI", data, (("channels", dict, "mapping"), ("operations", dict, "mapping")), report
        ):
            return

        channels_raw = data.get("channels")
        operations_raw = data.get("operations")
        defined_channels: list[tuple[str, str]] = []  # (canonical_display, alt_key)
        defined_ops: list[str] = []
        valid_channel_tokens: set[str] = set()

        if isinstance(channels_raw, dict):
            for ch_key, raw_ch_val in channels_raw.items():
                key_s = str(ch_key).strip()
                if not key_s or key_s.startswith("x-"):
                    continue
                ch_val = resolve_schema_node(data, raw_ch_val)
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
                        verb_obj = resolve_schema_node(data, ch_val.get(verb_k))
                        if isinstance(verb_obj, dict) and isinstance(verb_obj.get("operationId"), str):
                            op_id = verb_obj["operationId"].strip()
                            if op_id:
                                defined_ops.append(op_id)

        if isinstance(operations_raw, dict):
            for op_key, raw_op_val in operations_raw.items():
                op_s = str(op_key).strip()
                if op_s and not op_s.startswith("x-"):
                    defined_ops.append(op_s)
                    op_val = resolve_schema_node(data, raw_op_val)
                    if isinstance(op_val, dict) and isinstance(op_val.get("operationId"), str):
                        op_id = op_val["operationId"].strip()
                        if op_id:
                            defined_ops.append(op_id)

        defined_ops = list(dict.fromkeys(defined_ops))
        if not defined_channels and not defined_ops:
            return

        body = self._strip_markdown_comments(doc.body or "")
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
                    r"`\s*(?:channel|publish|subscribe|send|receive)\s+([A-Za-z0-9_./:{}-]+)\s*`",
                    raw_line,
                    re.IGNORECASE,
                ):
                    prefix_before = re.split(r"(?<!\\)\|", raw_line[: m_ch.start()])[-1]
                    clause_before = re.split(r"[.;!?]", prefix_before)[-1]
                    if _CONTRAST_CUE_RE.search(clause_before):
                        continue
                    cand = m_ch.group(1).strip()
                    if cand not in valid_channel_tokens and cand not in defined_op_set and cand not in seen_phantom_ch:
                        seen_phantom_ch.add(cand)
                        report.broken_references.append(
                            f"Contract drift in {doc.file_path.name}: documented AsyncAPI channel '{cand}' in contract '{doc.doc_id}' does not exist in '{spec_file.name}'"
                        )
                for m_op in re.finditer(
                    r"`\s*operation\s+([A-Za-z0-9_.:-]+)\s*`",
                    raw_line,
                    re.IGNORECASE,
                ):
                    prefix_before = re.split(r"(?<!\\)\|", raw_line[: m_op.start()])[-1]
                    clause_before = re.split(r"[.;!?]", prefix_before)[-1]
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
            if _validate_mapping_fields(
                doc,
                spec_file,
                "JSON-RPC",
                data,
                (("methods", (list, dict), "list or mapping"), ("tools", list, "list")),
                report,
            ):
                return
            raw_methods = data.get("methods")
            if isinstance(raw_methods, list):
                for raw_entry in raw_methods:
                    entry = resolve_schema_node(data, raw_entry)
                    if isinstance(entry, dict) and isinstance(entry.get("name"), str) and entry["name"].strip():
                        defined_methods.append(entry["name"].strip())
                    elif isinstance(entry, str) and entry.strip():
                        defined_methods.append(entry.strip())
            elif isinstance(raw_methods, dict):
                defined_methods.extend(str(k).strip() for k in raw_methods if str(k).strip())
            raw_tools = data.get("tools")
            if isinstance(raw_tools, list):
                for raw_entry in raw_tools:
                    entry = resolve_schema_node(data, raw_entry)
                    if isinstance(entry, dict) and isinstance(entry.get("name"), str) and entry["name"].strip():
                        defined_methods.append(entry["name"].strip())
        elif suffix in (".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts"):
            from eidos.core.index.ast.preprocess import blank_comments_outside_strings

            raw_text = _read_rpc_source_text(doc, spec_file, "JSON-RPC", report)
            if raw_text is None:
                return
            text = blank_comments_outside_strings(raw_text, suffix)
            defined_methods.extend(extract_json_rpc_methods_from_text(suffix, text))
            if not defined_methods:
                _check_rpc_source_syntax_if_empty(doc, spec_file, suffix, raw_text, "JSON-RPC", report)
        else:
            return

        defined_methods = list(dict.fromkeys(defined_methods))
        # Zero-method fallback for custom dispatchers
        if not defined_methods:
            return

        body = self._strip_markdown_comments(doc.body or "")
        for meth in defined_methods:
            if not re.search(rf"(?<![A-Za-z0-9_./:-]){re.escape(meth)}(?![A-Za-z0-9_./:-])", body):
                report.broken_references.append(
                    f"Contract drift in {doc.file_path.name}: JSON-RPC method '{meth}' defined in '{spec_file.name}' is not documented in contract '{doc.doc_id}'"
                )

        defined_set = set(defined_methods)
        seen_phantom: set[str] = set()
        for sec_chunk in self._iter_contract_interface_sections(body):
            method_col_idx: int | None = None
            for raw_line, cells, in_delimited, is_first_row in iter_markdown_section_rows(sec_chunk):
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
                        cand = cells[method_col_idx].strip().split("(", 1)[0].strip().strip("`*")
                        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_./:-]*", cand):
                            if cand not in defined_set and cand not in seen_phantom:
                                seen_phantom.add(cand)
                                report.broken_references.append(
                                    f"Contract drift in {doc.file_path.name}: documented JSON-RPC method '{cand}' in contract '{doc.doc_id}' does not exist in '{spec_file.name}'"
                                )
                            continue
                else:
                    method_col_idx = None

                for m_doc in re.finditer(
                    r"`\s*(?:method|rpc|tool)\s+([A-Za-z_][A-Za-z0-9_./:-]*)\s*`",
                    raw_line,
                    re.IGNORECASE,
                ):
                    prefix_before = re.split(r"(?<!\\)\|", raw_line[: m_doc.start()])[-1]
                    clause_before = re.split(r"[.;!?]", prefix_before)[-1]
                    if _CONTRAST_CUE_RE.search(clause_before):
                        continue
                    cand = m_doc.group(1).strip()
                    if cand not in defined_set and cand not in seen_phantom:
                        seen_phantom.add(cand)
                        report.broken_references.append(
                            f"Contract drift in {doc.file_path.name}: documented JSON-RPC method '{cand}' in contract '{doc.doc_id}' does not exist in '{spec_file.name}'"
                        )

    def _verify_wsdl_contract(self, doc: SpecDocument, spec_file: Path, report: ValidationReport) -> None:
        if _ensure_spec_bytes_readable(doc, spec_file, "WSDL", report):
            verify_wsdl_contract(doc, spec_file, report)

    def _verify_avro_contract(self, doc: SpecDocument, spec_file: Path, report: ValidationReport) -> None:
        if _ensure_spec_bytes_readable(doc, spec_file, "Avro", report):
            verify_avro_contract(doc, spec_file, report)

    def _verify_sql_ddl_contract(
        self, doc: SpecDocument, spec_file: Path | list[Path], report: ValidationReport
    ) -> None:
        _report_missing_spec_targets(doc, spec_file, "SQL/DDL", report)
        for path in collect_protocol_source_files(spec_file, frozenset({".sql", ".prisma"})):
            _validate_sql_ddl_file(doc, path, report)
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
                self._verify_cli_contract_commands(doc, spec_file, report)
            else:
                verify_polyglot_cli_contract(doc, spec_file, report)
            return
        verifier = getattr(self, method_name, None)
        if callable(verifier):
            verifier(doc, spec_file, report)
