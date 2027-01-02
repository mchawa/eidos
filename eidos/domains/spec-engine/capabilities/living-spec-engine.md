---
type: product/capability
id: CAP-LIVING-SPEC-ENGINE
title: "Living Baseline Specification Engine"
domain: DOM-SPEC-ENGINE
status: active
version: "1.37.0"

business:
  personas:
    - eidos/personas/software-architect.md
    - eidos/personas/software-engineer.md
    - eidos/personas/product-lead.md
    - eidos/personas/autonomous-agent.md
  policies:
    - eidos/policies/git-source-of-truth.md
    - eidos/policies/continuous-documentation-sync.md

experience:
  clients:
    - "eidos/design/clients/web-portal/client.md"
  design_systems:
    - "eidos/design/systems/core/system.md"
  screens:
    - "eidos/design/clients/web-portal/screens/portal-home.md"
    - "eidos/design/clients/web-portal/screens/portal-business.md"
    - "eidos/design/clients/web-portal/screens/portal-architecture.md"
    - "eidos/design/clients/web-portal/screens/portal-design.md"
    - "eidos/design/clients/web-portal/screens/portal-deltas.md"
    - "eidos/design/clients/web-portal/screens/portal-explorations.md"
    - "eidos/design/clients/web-portal/screens/portal-memory.md"
    - "eidos/design/clients/web-portal/screens/portal-catalog.md"
  flows:
    - "eidos/design/clients/web-portal/flows/spec-exploration.md"
    - "eidos/design/flows/cli-serve-and-browse.md"
  ui_components:
    - "eidos/design/systems/core/components/portal-shell.md"
    - "eidos/design/systems/core/components/portal-sidebar.md"
    - "eidos/design/systems/core/components/portal-metric-card.md"
    - "eidos/design/systems/core/components/portal-reader.md"

technical:
  containers:
    - "CNT-EIDOS-CORE"
    - "CNT-EIDOS-INDEX"
  components:
    - "CMP-SPEC-PARSER"
    - "CMP-SPEC-VALIDATOR"
    - "CMP-MERMAID-VALIDATOR"
    - "CMP-CONTRACT-PARITY-VALIDATOR"
    - "CMP-ARCHITECTURE-BOUNDARY-VALIDATOR"
    - "CMP-AST-SYMBOL-INDEXER"
    - "CMP-GRAPH-STORAGE"
    - "CMP-INCREMENTAL-SYNC-ENGINE"
    - "CMP-FTS-QUERY-ENGINE"
    - "CMP-GRAPH-TRAVERSAL-ENGINE"
    - "CMP-LIFECYCLE-SCAFFOLDER"
    - "CMP-MEMORY-ENGINE"
    - "CMP-DOMAIN-MODELS"
    - "CMP-PROJECT-RESOLVER"
    - "CMP-REPO-CONFIG"
    - "CMP-CLI-CONFIG-COMMANDS"
  contracts:
    - "CTR-EIDOS-CLI"
  invariants:
    - id: INV-SPEC-VALIDATION
      rule: "Every .md file with a YAML frontmatter across all 17 living specification types (including agent/memory) must extract frontmatter cleanly across YAML block scalars containing embedded horizontal rules ('---') and trailing document-end markers, surface invalid UTF-8 files cleanly on UnicodeDecodeError without crashing project loads, serialize safely via safe_dump_yaml, and validate against its type-derived JSON/YAML schema (enforcing non-whitespace minLength: 1 strings, minItems: 1 code_paths arrays, required top-level status, optional #/$defs/semver version, and declarative ARCH-*.import_boundaries and CNT-*/CMP-*.import_boundary constraints with disjoint allow/deny sets and resolved tier_rules)."
      test_binding: "tests/test_validator.py::test_validate_eidos_specifications"
    - id: INV-SPEC-GRAPH-INTEGRITY
      rule: "All cross-document references and entity IDs (containers, components, contracts, policies, domains, deltas, decisions) must resolve to valid catalog entity IDs with zero collisions, infer path-derived entity types from canonical parent directories before stem prefixes, strictly match the target entity prefix and type declared by x-eidos-ref, resolve declared container and component source_path (including {a,b} brace globs), optional contract specification_file, UI component invariants[].test_binding, and concrete active invariant test_binding (file::func) file and AST-backed polyglot test symbol references on disk (including parameterized TS/JS test.each/it.each/describe.each and Deno.test, Go t.Run subtests, Rust #[tokio::test]/#[rstest]/#[test_case]/#[async_std::test] attributes, and C# [Fact]/[Theory]/[TestCase]/[TestMethod] attributes while rejecting disabled .skip/.todo/.fixme/[Ignore] tests and comment or string-literal false positives), verify backticked Public Surface code symbols (including :: qualified names, generics, multi-keyword headers, C# properties/records/events, polyglot ':'/'implements' inheritance, and strict public CNT-* vs internal/package-scoped CMP-* visibility via mtime_ns LRU caching while filtering prose tokens and artifact extensions) in active CMP-* and CNT-* specifications against AST symbols in their declared source_path, and enforce bidirectional multi-protocol contract parity across cli_args (including imported Typer sub-apps), boundary-scoped openapi, rest_http, protobuf (RPC, message, and enum), graphql, asyncapi, json_rpc_stdio, json_schema, and python_protocol CTR-* specifications."
      test_binding: "tests/test_validator.py::test_validate_eidos_specifications"
    - id: INV-KNOWLEDGE-GRAPH-CATALOG
      rule: "The core engine must maintain an embedded SQLite knowledge graph indexing all living specifications (including C4 Level 1 ARCH-*/SYS-* and exploration EXP-* relational edges), schemas, relational edges, recursively indexed AST code symbols, AST-derived component and container dependency edges, and AST test-to-invariant assertion edges with sub-2ms dirty checking and query resolution (resolving canonical entity IDs, specification paths, source file paths, and AST code symbols in k-hop blast-radius traversals)."
      test_binding: "tests/test_graph_index.py::test_spike_a_schema_initialization_and_sync"
    - id: INV-LIVING-PORTAL-VISUALIZATION
      rule: "The system must generate an interactive web portal and static site visualizing C4 architecture, domains, and SpecDeltas without external Node.js dependencies."
      test_binding: "tests/test_portal.py::test_portal_data_generation"
    - id: INV-DOCS-SYNCHRONIZATION
      rule: "All 17 living specification schemas, CLI command interfaces, and C4 components must be accurately documented in docs/ and pass strict static site compilation."
      test_binding: "tests/test_docs_sync.py::test_documentation_and_schemas_in_sync"
    - id: INV-COMPONENT-CENTRALIZATION-MANDATE
      rule: "Every tech/component specification (CMP-*) MUST reside centrally as a standalone specification within eidos/architecture/components/, never inline in container manifests or in source code directories (src/)."
      test_binding: "tests/test_colocated_components.py::test_spike_1_centralization_mandate_enforcement"
    - id: INV-COMPONENT-CONTAINER-AFFINITY
      rule: "Every CMP-* specification must declare a container: CNT-* property binding to an existing Level 2 container."
      test_binding: "tests/test_colocated_components.py::test_spike_1_container_affinity_enforcement"
    - id: INV-INTERFACE-BOUNDARY-GOVERNANCE
      rule: "Boundary Protocol Contracts (CTR-*) must be owned by Containers (CNT-*), never by in-process Components (CMP-*)."
      test_binding: "tests/test_colocated_components.py::test_spike_1_interface_boundary_governance_enforcement"
    - id: INV-ENGINE-GENERICITY
      rule: "The Eidos runtime (src/eidos/, including dynamic SYS-* project titles in changelog generation and catalog-resolved blueprint references in scaffolder), portal frontend views (src/eidos/portal/frontend/src/), bundled v1 schemas (assets/schemas/), and canonical Agent Skills (skills/) must remain 100% project-agnostic with zero hardcoded Eidos-self entity IDs or repository paths."
      test_binding: "tests/test_scaffolder.py::test_engine_genericity_zero_self_references"
    - id: INV-FOREIGN-REPO-E2E
      rule: "Any external polyglot repository initialized with eidos init must support the complete Eidos lifecycle (spec create, validate, index sync, context, drift, and portal build) with clean validation and drift detection regardless of parent checkout path (including ~/.agents/ checkouts), Git-tracked source subdirectories named target/build/site/vendor, or custom spec root directory (--path)."
      test_binding: "tests/test_scaffolder.py::test_foreign_repo_end_to_end_workflow"
    - id: INV-DEVCONTAINER-FEATURE-CONFORMANCE
      rule: "The OCI Dev Container Feature under devcontainer-features/src/eidos/ must maintain a schema-valid devcontainer-feature.json (exposing version, semantic, and pythonVersion options), an executable syntax-valid install.sh provisioning eidos-ai system-wide via uv with multi-distro prerequisite checks and Python <3.15 semantic guardrails, automated test scenarios under devcontainer-features/test/eidos/, sdist exclusion in pyproject.toml, and GHCR release automation in .github/workflows/release.yml."
      test_binding: "tests/test_devcontainer_feature.py::test_devcontainer_feature_manifest_and_installer_conformance"
    - id: INV-CORE-MODULAR-COMPONENT-COHESION
      rule: "Active tech/component specifications in Eidos must maintain mutually disjoint source_path bindings on disk, intra-container submodule dependencies must remain acyclic without inverting C4 Level 3 dependency directions, and refactored facade modules must preserve backward-compatible public symbol imports."
      test_binding: "tests/test_modular_architecture.py::test_modular_component_boundaries_and_facade_parity"
    - id: INV-CONTRACT-PROTOCOL-SCHEMA-SYNC
      rule: "tech/contract must enforce a strict canonical 17-value protocol enum (openapi, rest_http, protobuf, graphql, asyncapi, json_schema, json_rpc_stdio, python_protocol, cli_args, code_interface, wsdl, avro, sql_ddl, trpc, websocket, mcp, other) with conditional custom_protocol (required iff protocol == 'other', forbidden otherwise) synchronized across assets/schemas/v1/tech/contract.schema.yaml, ContractParityValidator, skills/eidos-spec/SKILL.md, and docs/concepts/schema-glossary.md."
      test_binding: "tests/test_validator_contracts_and_boundaries.py::test_contract_protocol_schema_and_grpc_proto_parity"
    - id: INV-CONTRACT-REST-HTTP-PARITY
      rule: "Active rest_http CTR-* contracts whose specification_file points to modern REST source file(s), directories, or glob/brace-glob patterns must enforce bidirectional (METHOD, normalized_path) route parity (with a zero-route fallback skipping reverse scans on custom/stdlib servers) and opt-in contradiction-only ASP.NET Core [Authorize]/[Authorize(Roles/Policy=...)]/[AllowAnonymous] and Minimal API .RequireAuthorization()/.AllowAnonymous() verification via CMP-CONTRACT-PARITY-VALIDATOR and CMP-HTTP-TOPOLOGY-LINKER, intentionally excluding legacy SOAP/WCF and Web API 2."
      test_binding: "tests/test_contract_parity.py::test_rest_http_bidirectional_route_and_authorize_parity"
    - id: INV-VALIDATION-ADVISORY-WARNINGS
      rule: "ValidationReport.warnings must emit non-blocking advisory diagnostics (surfaced in eidos validate --json as warnings and in DriftCheckResult / eidos drift --json as validation_warnings without failing is_clean or exit code 0) for over-scoped code-bearing CMP-*.source_path entries (directories or standalone files with 0 Public Surface symbols, no intra-component import linkage, and no body citation) and unmatched explicit prose code references (Type.member, Type::member, func_name(...)) outside ## Public Surface while producing zero false warnings on Eidos's own specification catalog."
      test_binding: "tests/test_validator_surface_and_bindings.py::test_advisory_warnings_overscoped_source_path_and_prose_symbols"
    - id: INV-LIFECYCLE-AND-TIER-GUARDRAIL-WARNINGS
      rule: "SpecValidator and validate_import_boundary_declarations must emit non-blocking ValidationReport.warnings whenever an active non-delta/non-exploration living specification references a deprecated or retired entity via x-eidos-ref or whenever an active CNT-* container declares a tier slug absent from configured ARCH-*.import_boundaries.tier_rules, while producing zero false warnings on Eidos's own specification catalog."
      test_binding: "tests/test_validator_contracts_and_boundaries.py::test_active_to_deprecated_and_undeclared_tier_warnings"
    - id: INV-OVERLAPPING-SOURCE-PATH-AND-BASE-CONTROLLER-PARITY
      rule: "PublicSurfaceValidator must emit non-blocking ValidationReport.warnings whenever two active CMP-* components claim overlapping source_path code files, and CMP-HTTP-TOPOLOGY-LINKER / CMP-CONTRACT-PARITY-VALIDATOR must resolve cross-file ASP.NET Core base-controller [Route] and [Authorize]/[AllowAnonymous] inheritance across multi-file rest_http specification_file targets."
      test_binding: "tests/test_contract_parity.py::test_overlapping_component_source_paths_and_base_controller_inheritance"
    - id: INV-CONTRACT-ASYNCAPI-AND-JSONRPC-PARITY
      rule: "ContractParityValidator must enforce bidirectional parity for asyncapi (2.x and 3.x YAML/JSON channels and operations) and json_rpc_stdio (OpenRPC/JSON-RPC/MCP YAML/JSON manifests and Python/TypeScript handler sources with zero-method fallback) while reporting malformed schema files cleanly."
      test_binding: "tests/test_contract_parity.py::test_asyncapi_and_json_rpc_stdio_bidirectional_parity"
    - id: INV-CONTRACT-POLYGLOT-AUTH-PARITY
      rule: "extract_http_endpoints_with_metadata and ContractParityValidator._verify_rest_http_contract must extract and verify opt-in contradiction-only authorization metadata across Java/Kotlin Spring (@PreAuthorize, @Secured, @RolesAllowed, @PermitAll), TypeScript NestJS (@UseGuards, @Roles, @Public), and Python FastAPI (Security, Depends) alongside ASP.NET Core without affecting plain route tables."
      test_binding: "tests/test_contract_parity.py::test_polyglot_rest_http_authorization_parity_spring_nestjs_fastapi"
    - id: INV-BROWNFIELD-DETERMINISTIC-DISCOVERY
      rule: "discover_repository_blueprint and eidos spec discover [--path] [--json] must deterministically scan polyglot workspace manifests (using service-first container_type precedence that prioritizes web frameworks and discovered HTTP routes ahead of [project.scripts] and package.json bin), interface schemas (including .wsdl as wsdl, .avsc/.avdl as avro, .prisma and canonical schema .sql files as sql_ddl while excluding numbered migration/seed scripts), and test roots with zero AI calls, prune excluded and .NET bin/obj directories, and report candidate containers, contracts, already_mapped ownership flags, and unmapped source_path gaps."
      test_binding: "tests/test_scaffolder.py::test_spec_discover_polyglot_brownfield_blueprint"
    - id: INV-INIT-CI-WORKFLOW-TEMPLATES
      rule: "init_repository(..., ci=...) and eidos init --ci github|gitlab must scaffold valid, project-agnostic YAML CI workflow templates (.github/workflows/eidos-drift.yml or .gitlab-ci.eidos.yml) running eidos validate and eidos drift with full Git history, preserve existing workflow files unless --force is supplied, and reject unsupported --ci providers."
      test_binding: "tests/test_scaffolder.py::test_init_repository_ci_workflow_templates"
    - id: INV-VALIDATION-WARNINGS-PORTAL-AND-CI-ESCALATION
      rule: "Living Web Portal (/api/data, /api/validate, and HomeView) must surface non-blocking advisory validation warnings and warning_count without altering is_clean, while eidos validate --fail-on-warnings and eidos drift --fail-on-warnings must escalate non-empty advisory warnings to exit code 1 (respecting --warn-only on drift) while keeping default runs exit code 0."
      test_binding: "tests/test_portal_static_and_cli.py::test_validation_warnings_in_portal_and_cli_fail_on_warnings"
    - id: INV-MARKDOWN-DIALECT-ENFORCEMENT
      rule: "All active living specifications under eidos/**/*.md must conform strictly to portable Eidos Markdown (CommonMark 0.31.2 + GFM pipe tables + strikethrough + fenced code/mermaid blocks + ATX headings + relative .md links + pure HTML comments + top-level GitHub/GitLab 5 alerts) enforced by lint_markdown_dialect (drift.checks.markdown_dialect: error | warn | off, default error) and mirrored by the Portal markdown-it renderer (src/eidos/portal/frontend/tests/markdown.test.ts), portal Vite 8 config must use ESM import.meta.dirname instead of __dirname, and tests/test_context.py::test_cli_index_commands must invoke eidos index sync with --no-semantic so local suites never stall on CPU ONNX embedding."
      test_binding: "tests/test_markdown_dialect.py::test_inv_markdown_dialect_enforcement"
    - id: INV-BROWNFIELD-REST-CONTROLLER-DISCOVERY
      rule: "discover_repository_blueprint and eidos spec discover must scan non-test polyglot source files via CMP-HTTP-TOPOLOGY-LINKER (supporting FastAPI @*.api_route, dotted decorator targets, keyword path=, f-string/concat paths, imperative add_api_route/add_route, and case-sensitive camelCase test-filename filtering) to emit grouped protocol: 'rest_http' contract candidates (suggested_id, specification_file, route_count, already_mapped) for modern code-first REST controller/router roots while deduplicating containers already covered by active or co-located OpenAPI contracts and honoring DEC-CORE-MODERN-REST-PARITY-ONLY."
      test_binding: "tests/test_scaffolder.py::test_spec_discover_code_first_rest_http_controllers"
    - id: INV-MERMAID-SPEC-VALIDATION
      rule: "SpecValidator and CMP-MERMAID-VALIDATOR must extract embedded fenced ```mermaid and ~~~mermaid blocks (skipping HTML comments and historical applied/rejected SpecDeltas), validate syntax in-process via thread-safe quickjs-ng mermaid.parse() (securityLevel: 'strict') against pinned assets/mermaid/mermaid.min.js.gz with stateless SHA-256 mermaid_validation_cache caching and pure-Python structural-v1 fallback when quickjs-ng is unavailable, and report blocking schema_errors with lazily resolved 1-based .md line offsets."
      test_binding: "tests/test_mermaid_validator.py::test_mermaid_spec_validation_and_cache_lifecycle"
    - id: INV-CONTRACT-EXTENDED-PROTOCOLS-PARITY
      rule: "ContractParityValidator (via contracts/schema.py and contracts/source_parity.py) must enforce deterministic static bidirectional parity, malformed-schema diagnostics, zero-symbol fallbacks, and curated portal protocol labels across code_interface, wsdl, avro, sql_ddl, trpc, websocket, and mcp."
      test_binding: "tests/test_contract_parity.py::test_extended_contract_protocols_bidirectional_parity"
    - id: INV-CONTRACT-CLI-OPENAPI-JSONSCHEMA-PARITY
      rule: "ContractParityValidator must enforce bidirectional polyglot cli_args parity across Go cobra, Rust clap, Node/TS commander/yargs, and C# System.CommandLine (safely handling Python directories and non-.py targets), bidirectional OpenAPI 3.1 webhooks parity alongside paths, and bidirectional json_schema $defs/definitions and recursive bare-identifier reverse phantom property parity."
      test_binding: "tests/test_contract_parity.py::test_polyglot_cli_openapi_webhooks_and_json_schema_parity"
    - id: INV-AGENT-MEMORY-SCHEMA-ISOLATION
      rule: "agent/memory (MEM-*) specifications must validate strictly against assets/schemas/v1/agent/memory.schema.yaml (shared #/$defs/memory_status, team categories feedback/project/reference excluding personal user, conditional promoted_to when status == promoted), allow decision.graduated_from to reference MEM-* in defs.yaml, reject direct creation in create_spec redirecting to 'eidos memory add', resolve parent-first eidos/memory/ paths without colliding on domains/memory/, and exempt agent/memory targets and promoted_to from SpecValidator broken_references and ValidationReport.warnings so stale advisory targets never fail --fail-on-warnings."
      test_binding: "tests/test_validator.py::test_agent_memory_schema_defs_and_nonblocking_isolation"
    - id: INV-MEMORY-LIFECYCLE-AND-SANITIZER
      rule: "CMP-MEMORY-ENGINE must generate collision-resistant word-boundary MEM-<SLUG>-<4HEX> IDs across active and archived directories, deterministically auto-derive concise summaries (<= 220 chars) from guidance or title when omitted, auto-infer owning CMP-*/CNT-* entity anchors from file paths/globs via infer_memory_entities_for_paths when auto_entities=True, support lossless in-place editing and re-verification of active/draft memories via update_memory (rejecting archived/promoted entries and category user), normalize agent prose via sanitize_memory_markdown_body into strict Eidos Markdown (normalizing fenced blocks, headings, horizontal rules, list indents, and raw HTML outside backticks), detect duplicate memories and formal POL-*/INV-* spec overlaps via calibrated BM25 (13.5/26.0) or pre-computed spec_embeddings Harrier cosine (0.56/0.59, never re-embedding the corpus on the fly), verify standalone (POL-*) and child (INV-*, embedded DEC-*) promotion targets before setting status: promoted, and report non-blocking freshness and overlap audits."
      test_binding: "tests/test_memory.py::test_memory_lifecycle_sanitizer_overlap_and_promotion"
    - id: INV-REPO-CONFIG-SCHEMA-AND-PRECEDENCE
      rule: "Optional repository configuration (<eidos_dir>/eidos.yaml, CMP-REPO-CONFIG, CMP-CLI-CONFIG-COMMANDS) must validate fail-closed against assets/schemas/config/eidos-config.v1.schema.yaml (isolated outside assets/schemas/v1/) with version/unknown-key upgrade hints, portal.build.out_dir repo-root containment, HTTP(S)-only non-credential/non-query/non-fragment/non-control URL enforcement across model_mirror_url, context.index.remote_url, and context.semantic.remote_embed_url (checking C0/C1 control chars on raw URL env vars before whitespace stripping), strict ^[A-Z_][A-Z0-9_]*$ context.index.token_env validation, nullable positive int context.index.repo_id, encoding enum (zstd|gzip), and boolean auto_seed/remote_embed_docs defaults, enforce deterministic CLI > EIDOS_* env (including EIDOS_INDEX_REMOTE_URL, EIDOS_INDEX_REMOTE_REPO_ID, EIDOS_INDEX_AUTO_SEED, EIDOS_SEMANTIC_REMOTE_EMBED_URL, and EIDOS_SEMANTIC_REMOTE_EMBED_DOCS) > eidos/eidos.yaml > defaults precedence with per-key source attribution, preserve strict monorepo sub-project isolation and workspace.subprojects_exclude filtering, and leave eidos init 100% zero-config while preserving any pre-existing eidos/eidos.yaml."
      test_binding: "tests/test_config.py::test_repo_config_schema_precedence_and_subproject_isolation"
    - id: INV-SPEC-CREATE-DESIGN-SYSTEM-FLAG
      rule: "eidos spec create must accept optional --design-system / -d (DS-* ID, path, or slug) for ui-component and client blueprints, sanitizing and validating the design_system slug and DS-* identifier in CMP-DESIGN-ENGINE before directory creation so traversal, empty, or malformed values fail closed without creating orphan directories while omitting the flag auto-resolves the first DS-*."
      test_binding: "tests/test_cli_json.py::test_cli_contract_json_and_create_flags"
    - id: INV-SPEC-VALIDATION-AND-PARITY-HARDENING
      rule: "SpecValidator, PublicSurfaceValidator, ArchitectureBoundaryValidator, MermaidValidator, ContractParityValidator, SpecParser, and DomainModels must execute SignalR attribute matching in linear time, restrict Python top-level Public Surface symbols to module-scope statements (never function locals or private-class methods), strip comments without truncating URLs inside string literals, aggregate multi-file Python cli_args contracts before reverse verification, resolve literal bracket paths ([id]) and reject absolute Path.glob patterns without crashing, resolve doc-relative .md import_boundary references, compute exact Markdown line offsets in MermaidValidator, strip CRLF newlines cleanly in dump_spec_document, and anchor infer_entity_type_from_path to spec-root-relative segments."
      test_binding: "tests/test_spec_lifecycle_invariants.py::test_inv_spec_validation_and_parity_hardening"
    - id: INV-CORE-SHARED-PRIMITIVES-DEDUP
      rule: "SpecParser, DomainModels, RepoConfig, ProjectResolver, SpecValidator, PublicSurfaceValidator, and ContractParityValidator must share single canonical implementations of root system.md detection (including memory/ and nested design/systems/*/system.md exclusions), brace-glob parsing/expansion, cycle-safe local #/$defs schema reference resolution, fence-aware Markdown comment/section scanning, ENTITY_ID_PREFIXES-derived prose prefix recognition (including MEM), single-H2-safe contract interface section splitting, test-pruned rest_http directory scanning, and headerless-table-safe auth contradiction verification."
      test_binding: "tests/test_spec_lifecycle_invariants.py::test_inv_core_shared_primitives_dedup"
    - id: INV-WORKSPACE-CONTEXT-BOUNDARY
      rule: "WorkspaceContext (constructed via resolve_workspace_context in src/eidos/core/workspace/workspace_context.py with zero eidos.vcs.* imports) and canonical validate_contained_path must serve as the single fail-closed choke point for symlink containment, monorepo nested_prefixes isolation, eidos.yaml config validation, and explicit head_ref/base_ref scoping across CMP-PROJECT-RESOLVER, CMP-SPEC-VALIDATOR, and CMP-DRIFT-DETECTOR."
      test_binding: "tests/test_workspace_context_invariants.py::test_inv_workspace_context_single_choke_point"
    - id: INV-CANONICAL-CROSS-CUTTING-PRIMITIVES
      rule: "Cross-cutting backend primitives for literal-route/brace/char-class glob matching (project_globs.py), symlink-safe path containment (workspace_context.py), and polyglot Rust/TS visibility and module scoping (ast/visibility.py) must reside in single canonical modules with exact identity re-exports on legacy facades and pass Hypothesis property-based invariant suites."
      test_binding: "tests/test_property_invariants.py::test_inv_canonical_cross_cutting_primitives_and_properties"
    - id: INV-CONTRACT-PARITY-RPC-CLI-AST-DECOMPOSITION
      rule: "CMP-CONTRACT-PARITY-VALIDATOR must extract tRPC, MCP, and JSON-RPC contracts via ast-grep-py SgRoot / Python AST in src/eidos/core/spec/contracts/source_rpc.py and polyglot Go/Rust/Node/C# CLI contracts via SgRoot in src/eidos/core/spec/contracts/source_cli.py with zero string/comment spoofing, keeping contracts/source_parity.py, contracts/source_rpc.py, and contracts/source_cli.py strictly acyclic, < 1,200 LOC each, and 100% re-export identical on the facade."
      test_binding: "tests/test_source_contract_rpc_cli_ast.py::test_inv_contract_parity_rpc_cli_ast_decomposition"
    - id: INV-CONTRACT-DSL-TOKENIZING-PARSERS
      rule: "CMP-CONTRACT-PARITY-VALIDATOR must parse Protobuf (.proto), GraphQL SDL (.graphql), SQL DDL (.sql), Prisma (.prisma), and Avro IDL (.avdl) declarations exclusively through the pure-stdlib acyclic leaf module src/eidos/core/spec/contracts/dsl_parsers.py (keeping contracts/dsl_parsers.py, contracts/schema.py, and contracts/parity.py strictly < 1,200 LOC each), honoring SQL single-quoted/dollar-quoted body isolation, GraphQL schema/extend schema custom root overrides, Protobuf depth-0 service and in-service rpc scoping, Prisma depth-0 string-safe declarations, and Avro IDL token-level namespaces/records/enums/messages."
      test_binding: "tests/test_contract_dsl_parsers.py::test_inv_contract_dsl_tokenizing_parsers"
    - id: INV-SPEC-VALIDATOR-MODULAR-DECOMPOSITION
      rule: "CMP-SPEC-VALIDATOR must split cross-reference/schema-reference/placement validation into src/eidos/core/spec/references.py and polyglot test_binding/source-path validation into src/eidos/core/spec/test_bindings.py with zero reverse imports into src/eidos/core/spec/validator.py, keeping all three modules strictly < 1,200 LOC with exact facade re-export identity and keeping every Python function in CMP-SPEC-VALIDATOR, ast/indexer.py, portal/generator.py, and http/ast_http.py strictly < 500 LOC."
      test_binding: "tests/test_pipeline_facade_parity.py::test_inv_spec_validator_modular_decomposition"
    - id: INV-SAFE-FS-ATOMIC-WRITE-GUARDRAIL
      rule: "Every workspace and output writer under src/eidos/ outside src/eidos/core/workspace/safe_fs.py and the explicit 9-module cache/temp/build allowlist (graph_index.py, storage_locks.py, storage_conn.py, semantic/model.py, semantic/sync.py, mermaid_validator.py, snapshot.py, drift_stages.py, build_assets.py) must route directory creation, file writes, unlinks, and recursive directory removals exclusively through safe_fs primitives (safe_mkdir, safe_write_bytes, safe_write_text, atomic_write_bytes, safe_unlink, safe_rmtree) — banning raw writes, copy/move/makedirs/remove/touch/Path.open write modes, and raw shutil.rmtree via an AST static guardrail."
      test_binding: "tests/test_safe_fs_guardrail.py::test_inv_safe_fs_atomic_write_guardrail"
    - id: INV-BOUNDARY-PARSER-PROPERTY-FUZZING
      rule: "Deterministic Hypothesis property-based fuzzing (derandomize=True) must continuously verify validate_contained_path against an independent step-by-step lstat oracle on nested symlink/mount/dotdot trees and normalize_repo_rel_path and glob matching FutureWarning-free equivalence."
      test_binding: "tests/test_boundary_property_fuzz.py::test_inv_boundary_parser_property_fuzzing"
    - id: INV-SURFACE-VALIDATOR-SGROOT-AST-EXTRACTION
      rule: "CMP-ARCHITECTURE-BOUNDARY-VALIDATOR must extract polyglot inheritance base classes and TS/JS/Rust re-export scopes exclusively via ast-grep-py SgRoot AST traversal in acyclic < 1,200 LOC leaf module src/eidos/core/spec/surface_ast.py (with zero reverse imports into surface_validator.py, universal comment/*_comment node filtering including multiline_comment, zero raw full-source extends regex fallback, AST comment-stripped Rust visibility normalization, and PUBLIC_SURFACE_EXTRACTOR_VERSION >= '11')."
      test_binding: "tests/test_surface_ast_extraction.py::test_inv_surface_validator_sgroot_ast_extraction"
    - id: INV-CLI-WORKSPACE-SPEC-ROOT-AND-CONTAINMENT
      rule: "CliWorkspace must split governing spec_root from scoped validation target_dir with marker-gated child eidos/ discovery and brace-glob monorepo routing, normalize_repo_rel_path must enforce glob-aware '..' refusal (preserving literal [id]/[...slug] routes) and contained-symlink preservation across relative and absolute inputs, strip_markdown_fenced_blocks must serve as the single Markdown fenced-code chokepoint, lifecycle audit/changelog/scaffolder must anchor roots via resolve_spec_and_repo_roots and validate_contained_path, and contract parity must preserve nested Click groups, --flag=value positionals, method-scoped RPC dispatch, Rust cfg(test)/private-mod filtering, reverse table-row backtick fallthrough, and T-SQL CREATE OR ALTER declarations."
      test_binding: "tests/test_cli_workspace_spec_root_guardrail.py::test_inv_cli_workspace_spec_root_and_containment"
    - id: INV-CONTRACT-AND-SURFACE-HARDENING
      rule: "CMP-CONTRACT-PARITY-VALIDATOR must consolidate local JSON Pointer/$ref, composed JSON Schema property collection, OpenAPI basePath/servers prefix extraction, comment-stripped UTF-16/UTF-8 XML probing, JS regex-literal scanning, and delimiter-aware HTTP route-token normalization in pure-stdlib acyclic < 1,200 LOC leaf module src/eidos/core/spec/contracts/schema_ref.py while enforcing OpenAPI HTTP-method parity, JSON Schema allOf/oneOf/anyOf/$ref and Draft-07 dependencies, AsyncAPI/OpenRPC $ref resolution, dotted gRPC service/rpc parity, Python Protocol private-base filtering and transitive subclasses, REST HTTP negated-auth and path-column scoping, hardened SQL DDL/GraphQL/WSDL/JS-template/tRPC/MCP/Python-CLI extractors, and canonical GFM pipe-table, bold-list, namespace-qualified, cross-component-inheritance, and TS/CJS/UMD Public Surface verification in CMP-ARCHITECTURE-BOUNDARY-VALIDATOR."
      test_binding: "tests/test_contract_and_surface_hardening.py::test_inv_contract_and_surface_hardening"
    - id: INV-VALIDATE-VS-DRIFT-PARITY
      rule: "SpecValidator.validate_directory MUST agree identically with detect_drift on import_boundaries and ratchet_baseline verdicts, and validate_config_data MUST agree identically with load_repo_config_with_errors across valid and invalid eidos/eidos.yaml configurations."
      test_binding: "tests/test_equivalence_invariants.py::test_inv_validate_vs_drift_parity"
---
# Capability: Living Baseline Specification Engine

## Job To Be Done (JTBD)
Maintain an accurate, non-drifting representation of what the software product currently does across both business and technical dimensions.

## Intent
Traditional product requirements documents (PRDs) quickly become obsolete. This capability ensures that the `eidos/` directory is treated as living code: every document has an explicit type and JSON/YAML schema, is validated continuously across `CMP-SPEC-VALIDATOR`, `CMP-CONTRACT-PARITY-VALIDATOR`, and `CMP-ARCHITECTURE-BOUNDARY-VALIDATOR` while preserving disjoint, acyclic component boundaries (`INV-CORE-MODULAR-COMPONENT-COHESION`), and forms an in-memory knowledge graph that AI agents and developer tools can query to understand the system state.

Through an embedded SQLite Knowledge Graph (`eidos/.cache/index.db`), Eidos bridges human-readable strict Eidos Markdown specifications with sub-millisecond relational queries, full-text lexical search (FTS5 BM25), and zero-drift incremental indexing.

## Key Responsibilities
- **Living Specification Parsing, Blueprint Scaffolding, Schema Introspection, Brownfield Discovery (`INV-BROWNFIELD-DETERMINISTIC-DISCOVERY`, `INV-BROWNFIELD-REST-CONTROLLER-DISCOVERY`), Turnkey CI Templates (`INV-INIT-CI-WORKFLOW-TEMPLATES`) & Typed `FrontmatterModel`**: Robust extraction of YAML frontmatter (including trailing `---` markers and structured `UnicodeDecodeError` diagnostics) combined with strict Eidos Markdown technical specifications (`markdown-it-py`), catalog-aware blueprint scaffolding (`eidos spec create <TYPE> <ID> --title <TITLE> [--client <CLIENT>] [--design-system <DS>] [--path <PATH>]`, `INV-SPEC-CREATE-DESIGN-SYSTEM-FLAG`) across all 15 declarative specification & discovery blueprint types (`system`, `architecture`, `domain`, `capability`, `policy`, `persona`, `exploration`, `container`, `component`, `contract`, `design-system`, `ui-component`, `screen`, `client`, `flow`), dynamic v1 schema introspection (`eidos spec schema [TYPE] [--json]` via `get_spec_schema_info`), deterministic zero-AI polyglot brownfield blueprint discovery (`eidos spec discover [--path PATH] [--json]` via `discover_repository_blueprint`), opt-in turnkey CI workflow scaffolding (`eidos init --ci github|gitlab`), parent-directory-first entity type inference, and Pydantic `FrontmatterModel` (`SpecDocument.model`) normalization across parser, validator, catalog, and indexing pipelines.
- **Optional Repository Configuration (`CMP-REPO-CONFIG`, `CMP-CLI-CONFIG-COMMANDS`, `DEC-CORE-REPO-CONFIG-YAML-BOUNDARY`, `INV-REPO-CONFIG-SCHEMA-AND-PRECEDENCE`)**: Optional, fail-closed Draft 2020-12 schema-validated `<eidos_dir>/eidos.yaml` (`assets/schemas/config/eidos-config.v1.schema.yaml`, strictly isolated outside the 17 canonical living-spec schemas in `assets/schemas/v1/`) with `CLI > EIDOS_* env > eidos/eidos.yaml > defaults` precedence, monorepo sub-project isolation (`<subproject>/eidos/eidos.yaml` and `workspace.subprojects_exclude`), zero-config `eidos init` preservation, and ergonomic `eidos config init`, `eidos config show`, and `eidos config schema` commands.
- **Schema Validation, Strict Eidos Markdown Dialect (`DEC-SPEC-STRICT-EIDOS-MARKDOWN`, `INV-MARKDOWN-DIALECT-ENFORCEMENT`), Declarative Import Boundaries, Non-Whitespace `$defs` (`assets/schemas/v1/common/defs.yaml`), Scoped `Public Surface`, Team Memory Schema Isolation (`DEC-CORE-AGENT-MEMORY-SCHEMA-ISOLATION`, `INV-AGENT-MEMORY-SCHEMA-ISOLATION`) & Bidirectional Contract Integrity (`DEC-CORE-SCOPED-PUBLIC-SURFACE-AND-LRU-CACHE`, `DEC-CORE-DECLARATIVE-IMPORT-BOUNDARIES`, `DEC-CORE-MODERN-REST-PARITY-ONLY`, `DEC-CORE-CANONICAL-CONTRACT-PROTOCOL-ENUM`, `DEC-CORE-ADVISORY-VALIDATION-WARNINGS`, `INV-CONTRACT-PROTOCOL-SCHEMA-SYNC`, `INV-CONTRACT-REST-HTTP-PARITY`, `INV-VALIDATION-ADVISORY-WARNINGS`, `INV-LIFECYCLE-AND-TIER-GUARDRAIL-WARNINGS`, `INV-OVERLAPPING-SOURCE-PATH-AND-BASE-CONTROLLER-PARITY`, `INV-CONTRACT-ASYNCAPI-AND-JSONRPC-PARITY`, `INV-CONTRACT-POLYGLOT-AUTH-PARITY`, `INV-VALIDATION-WARNINGS-PORTAL-AND-CI-ESCALATION`, `INV-SPEC-VALIDATION-AND-PARITY-HARDENING`, `INV-CORE-SHARED-PRIMITIVES-DEDUP`, `INV-SPEC-VALIDATOR-MODULAR-DECOMPOSITION`, `INV-CONTRACT-AND-SURFACE-HARDENING`)**: Schema resolution, Draft 2020-12 validation across all 17 specification schemas (including team-scoped `agent/memory` `MEM-*` with non-blocking advisory target exemptions) and shared non-whitespace `$defs` (`non_empty_string`, `memory_status`, `minItems: 1` `code_paths`, `boundary_entity_ref`, `container_import_boundary`, `component_import_boundary`, strict canonical `tech/contract` `protocol` enum + conditional `custom_protocol`, and `platform: cli` in `client.schema.yaml`), strict Eidos Markdown dialect linting (`lint_markdown_dialect`, `drift.checks.markdown_dialect`), executable `ARCH-*.import_boundaries` and `CNT-*/CMP-*.import_boundary` validation (`evaluate_import_boundaries`, including doc-relative `.md` references), literal bracket (`[id]`) and safe relative `{a,b}` brace-glob `source_path` ownership resolution, independent monorepo sub-project `eidos/` root resolution (`DEC-CORE-MONOREPO-ISOLATED-SUBPROJECTS`), AST-backed polyglot `test_binding` and module-scoped `## Public Surface` symbol verification (`::` qualified symbols, module/namespace-qualified symbols, generics, Rust `impl<T>`, return-typed C#/Java/C++ methods, GFM pipe tables, bold lists, C# properties/records/events, polyglot `:` inheritance, container-public vs component-scoped visibility, prose/artifact skip-lists, and 8,192-entry `mtime_ns` LRU caching), and bidirectional multi-protocol contract parity verification (`INV-CONTRACT-EXTENDED-PROTOCOLS-PARITY`, `INV-CONTRACT-CLI-OPENAPI-JSONSCHEMA-PARITY`, `INV-CONTRACT-PARITY-RPC-CLI-AST-DECOMPOSITION`, `INV-CONTRACT-DSL-TOKENIZING-PARSERS`, `INV-CONTRACT-AND-SURFACE-HARDENING`: aggregated multi-file Python and AST-backed polyglot `cli_args` in `contracts/source_cli.py`, `python_protocol`, method- and prefix-aware `openapi` including OpenAPI 3.1 `webhooks`, modern `rest_http` across files/directories/globs with opt-in polyglot auth checks, tokenizing recursive-descent `protobuf`, `graphql`, `avro`, and `sql_ddl`/Prisma parsers in `contracts/dsl_parsers.py`, shared `$ref`/XML/JS-regex/route-token helpers in `contracts/schema_ref.py`, composed bidirectional `json_schema` with `$defs`, `$ref`-resolving `asyncapi` and `json_rpc_stdio`, `code_interface`, `wsdl`, AST-backed `trpc` and `mcp` in `contracts/source_rpc.py`, and linear-time SignalR `websocket`) detecting both undocumented code operations and phantom contract entries removed from code.
- **Team Operational Memory Lifecycle (`CMP-MEMORY-ENGINE`, `DEC-CORE-MEMORY-ENGINE-SANITIZER-AND-OVERLAP`, `DEC-MEMORY-CAPTURE-ERGONOMICS-AND-ADVISORY-SURFACING`, `INV-MEMORY-LIFECYCLE-AND-SANITIZER`)**: Creates, updates (`update_memory`), lists, searches, verifies, archives, audits, and promotes Git-native `agent/memory` (`MEM-*`) files under `eidos/memory/` with collision-resistant IDs, optional auto-derived summaries, deterministic path-to-entity auto-anchoring (`infer_memory_entities_for_paths`), strict Eidos Markdown sanitization (`sanitize_memory_markdown_body`), calibrated BM25 / pre-computed Harrier overlap detection, and verified standalone/embedded graduation into `DEC-*`, `INV-*`, or `POL-*`.
- **Unified SQLite & In-Memory Cache (`storage_locks.py`, `storage_schema.py`, `storage_conn.py`, `storage_caches.py`, `storage.py`, `CMP-MERMAID-VALIDATOR`, `INV-MERMAID-SPEC-VALIDATION`, `INV-INDEX-MEMORY-GRAPH-AND-FRESHNESS-CACHE`, `INV-SQLITE-CONNECT-CHOKEPOINT`, `INV-STORAGE-CHOKEPOINT-DECOMPOSITION`)**: Centralized `SCHEMA_VERSION` (`2.28.0`, 19 tables + `active_entities`/`active_invariants` views) schema management (`ensure_cache_schema`, `open_cache_connection` / `open_validated_cache_connection` routed through sole `sqlite3.connect(...)` module `storage_conn.py` with `ValidatedCacheDb` and advisory `index.db.lock` WAL protection in `storage_locks.py`) and shared `get_cached_spec_document` / `load_spec_validation_cache` / `load_test_binding_cache` / `load_public_surface_cache` / `load_mermaid_validation_cache` / `load_memory_freshness_cache` helpers eliminating duplicate inline DDL and redundant multi-pass YAML parsing while caching in-process QuickJS `mermaid.parse()` verdicts per diagram SHA-256 and `HEAD`-keyed team memory freshness verdicts.
- **Embedded Knowledge Graph**: Relational indexing linking Personas, Domains, Capabilities, Invariants, Components, Contracts, and SpecDeltas into `eidos/.cache/index.db`.
- **Zero-Drift Incremental Sync**: Single-pass recursive `os.scandir` mtime and SHA-256 dirty checking (`check_index_dirty`) with pre-filtered `top_code_dirs` boundary checks and nested child sub-project exclusion (`discover_nested_subproject_roots`) that keeps the SQLite graph continuously synchronized with the working tree in under 2ms.
- **Sub-Millisecond Catalog Resolution**: Powering `eidos spec list`, `eidos spec show`, and CLI inspection commands with instant relational queries rather than linear disk scans.
- **Recursive Blast-Radius & Search**: SQLite recursive Common Table Expressions (CTEs) traversing k-hop impact boundaries and FTS5 full-text search over titles, descriptions, and keywords.
- **Validated `WorkspaceContext` Choke Point, `CliWorkspace.spec_root`/`target_dir` Split, `safe_fs` Contained Atomic Write & `safe_rmtree` Guardrail, `SgRoot`-Native Surface Extraction & Boundary Parser Fuzzing (`INV-WORKSPACE-CONTEXT-BOUNDARY`, `INV-CLI-WORKSPACE-SPEC-ROOT-AND-CONTAINMENT`, `INV-CANONICAL-CROSS-CUTTING-PRIMITIVES`, `INV-SAFE-FS-ATOMIC-WRITE-GUARDRAIL`, `INV-SURFACE-VALIDATOR-SGROOT-AST-EXTRACTION`, `INV-BOUNDARY-PARSER-PROPERTY-FUZZING`)**: Centralizes fail-closed symlink/containment checks (`validate_contained_path`), explicit `CliWorkspace.spec_root` vs. `CliWorkspace.target_dir` routing, marker-gated child `eidos/` discovery, glob-aware `<glob>/..` refusal and contained-symlink preservation (`normalize_repo_rel_path`), canonical `strip_markdown_fenced_blocks`, monorepo `nested_prefixes` isolation, `eidos.yaml` config loading, and explicit `head_ref`/`base_ref` scoping in immutable `WorkspaceContext` (`workspace_context.py`, threaded into `SpecValidator.validate_directory` and `detect_drift`), routes all workspace writers and recursive directory removals through `safe_fs.py` (`safe_mkdir`, `safe_write_bytes`, `safe_write_text`, `atomic_write_bytes`, `safe_unlink`, `safe_rmtree`) backed by an AST CI guardrail banning raw writes and `shutil.rmtree`, extracts 13-language polyglot inheritance and TS/JS/Rust re-exports strictly via `SgRoot` AST traversal in acyclic `surface_ast.py`, unifies repo-relative path normalization behind `normalize_repo_rel_path` (`project_paths.py`), consolidates canonical glob/literal-route matching (`project_globs.py`) and polyglot Rust/TS visibility (`ast/visibility.py`) into single-source modules with exact facade re-export identity, and guards adversarial boundary parsers and containment oracles with deterministic dev-only Hypothesis property suites (`tests/test_property_invariants.py`, `tests/test_boundary_property_fuzz.py`).
- **OCI Dev Container Feature Distribution (`ghcr.io/mchawa/eidos/eidos`, `INV-DEVCONTAINER-FEATURE-CONFORMANCE`)**: Declarative Dev Container Feature provisioning `eidos-ai` (and optional `[semantic]` extras) system-wide via `uv` across containerized development environments (VS Code Dev Containers, GitHub Codespaces, DevPod).
