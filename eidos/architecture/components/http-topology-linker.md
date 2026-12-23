---
type: tech/component
id: CMP-HTTP-TOPOLOGY-LINKER
title: HttpTopologyLinker
container: CNT-EIDOS-INDEX
status: active
source_path:
  - src/eidos/core/index/http/ast_http.py
  - src/eidos/core/index/http/expr.py
  - src/eidos/core/index/http/frameworks.py
  - src/eidos/core/index/http/linker.py
decisions:
  - id: DEC-AST-TREESITTER-EXTRACTOR-MIGRATION
    title: "Migrate HTTP Endpoint, Auth, and Contract Extractors to Direct Tree-Sitter SgRoot AST Queries"
    decision: "Replace regex and character-by-character quote/brace/angle-bracket scanners across ast_http.py, ast_http_expr.py, ast_http_frameworks.py, and code_interface/SignalR extractors in source_contract_parity.py with direct ast-grep-py SgRoot Tree-sitter AST queries while keeping every decomposed HTTP module strictly < 1,200 LOC (INV-DECOMPOSED-CORE-PIPELINE-FACADES) and zero LLM runtime dependencies (POL-ZERO-AI-CALL-DEPENDENCY)."
    rationale: "Eliminates decorator/route spoofing inside comments and string literals, C# primary-constructor and where-clause misparsing, Kotlin/Java annotation boundary bleed, and catastrophic regex backtracking across all supported languages using the Tree-sitter grammars already bundled with ast-grep-py."
    rejected_alternatives:
      - option: "Retain layered regexes and manual quote/angle/brace scanners with incremental language-specific patches"
        reason_rejected: "Patches for one language repeatedly collided with another (e.g. Rust lifetimes vs. single-quoted strings, nested C# records vs. SignalR methods, long TypeScript extends headers) while duplicating parser logic Tree-sitter already solves natively."
      - option: "Route source_contract_parity.py through CMP-AST-SYMBOL-INDEXER instead of calling SgRoot directly"
        reason_rejected: "Would couple CNT-EIDOS-CORE contract validation unnecessarily to CNT-EIDOS-INDEX symbol indexing models and cache lifecycles."
    graduated_from: DLT-2026-212-HARDEN-ARCHITECTURE-WITH-WORKSPACECONTEXT-346E
---
# Component: HttpTopologyLinker

## Responsibility
Extracts polyglot server HTTP route declarations (`http_endpoint`, including ASP.NET Core controller/Minimal API route and `[Authorize]` / `[AllowAnonymous]` metadata) and frontend/SDK client HTTP calls (`http_request`) statically from source files across three acyclic extraction modules (`http/ast_http.py` primary facade & client/generic route extraction, `http/expr.py` URL expression evaluation & route normalization, and `http/frameworks.py` ASP.NET Core / Spring / NestJS / FastAPI auth & endpoint extractors) and links cross-runtime client calls to server endpoints and canonical `openapi`/`rest_http` `CTR-*` contracts as provenance-tagged `ast_http` graph edges and `code_couplings` (`http/linker.py`).

## Key Responsibilities & Collaborators
- **Polyglot Static HTTP Endpoint, Auth Metadata & Request Extraction (`http/ast_http.py`, `http/expr.py`, `http/frameworks.py`, `DEC-AST-TREESITTER-EXTRACTOR-MIGRATION`, `DEC-INDEX-HTTP-LINKING-AND-PROVENANCE`, `DEC-CORE-MODERN-REST-PARITY-ONLY`, `INV-CONTRACT-POLYGLOT-AUTH-PARITY`, `INV-TREESITTER-HTTP-AND-CONTRACT-EXTRACTORS`)**: Extracts server route definitions, client HTTP calls, and polyglot authorization metadata directly via `ast-grep-py` (`SgRoot`) Tree-sitter AST queries across Python FastAPI/Flask/Starlette (`decorator`, `decorated_definition`, `call`, `assignment`, `APIRouter`/`Blueprint`/`Route`/`add_api_route`, `Security`/`Depends` auth dependencies), TypeScript/JS Express/Fastify/Hono/Koa/NestJS (`class_declaration`, `export_statement` decorators, `class_body` method decorator groups, `@UseGuards`/`@Roles`/`@Public`, `axios.create`/`ky.extend` factory chains, `as`/`satisfies` expression unwrapping)/Next.js App Router, Go (`net/http`, Gin, Echo, Chi), Rust (`axum` `call_expression`, `actix-web` `attribute_item`), Java/Kotlin Spring (`modifiers` annotations `@RequestMapping`/`@*Mapping`/`@PreAuthorize`/`@Secured`/`@RolesAllowed`/`@PermitAll`), and modern C# ASP.NET Core (`class_declaration`/`record_declaration` `base_list`, `attribute_list`, `preproc_if_in_attribute_list`, `method_declaration`, cross-file base controller inheritance via `collect_aspnet_core_controller_bases`, Minimal API `MapGroup`/fluent `.RequireAuthorization()`/`.AllowAnonymous()` chains via `extract_http_endpoints_with_metadata` / `HttpEndpointMeta`, strictly excluding legacy SOAP/WCF and Web API 2), plus client HTTP calls across `fetch`, `EventSource`, `axios`, `ky`, Angular `this.http`, and Python `requests`/`httpx`, normalizing dynamic route segments to `{*}` via `normalize_http_route_path` while keeping all three modules strictly `< 1,200` LOC.
- **Cross-Runtime Route & Contract Matching (`http/linker.py`)**: Matches non-test (`is_test = 0`) client `http_request` symbols from both `CMP-*` and container-direct `CNT-*` files—delegating comment blanking to C#-verbatim-safe `blank_comments_outside_strings`, stripping Markdown line/block comments via `strip_markdown_comments` before scanning `CTR-*` route tables and backticks, deserializing OpenAPI YAML contracts via `safe_load_yaml` (`YamlError` suppression), reusing `parse_json_dict` and `resolve_repo_root_from_conn`, and applying segment-aware parameter matching plus single-candidate base-path suffix disambiguation deduplicated at container granularity—against server `http_endpoint` symbols and canonical `openapi` / `rest_http` `CTR-*` routes, persisting `ast_http` `consumes_api`/`depends_on` edges with `file:line` `evidence` and per-call-site `code_couplings` rows.

## Public Surface
- `normalize_http_route_path(raw_path: str) -> str`
- `HttpEndpointMeta`
- `collect_aspnet_core_controller_bases(cs_files_content: list[tuple[Path, str]]) -> dict[str, dict[str, Any]]`
- `extract_http_endpoints_with_metadata(indexer: Any, p: Path, content: str, *, _symbols: list[CodeSymbol] | None = None, base_controllers: dict[str, dict[str, Any]] | None = None) -> list[HttpEndpointMeta]`

## Design Constraints & Operational Notes
- **Zero Runtime Server Execution (`POL-ZERO-AI-CALL-DEPENDENCY`)**: Derives cross-runtime frontend-to-backend topology strictly via static AST/text inspection without launching application servers or making LLM calls.
