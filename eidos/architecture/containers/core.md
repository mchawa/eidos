---
type: tech/container
id: CNT-EIDOS-CORE
title: "Eidos Living Specification & Design Core Engine"
status: active
container_type: "library"
runtime: "Python 3.12 / Hatchling / fastyaml-rs / markdown-it-py / orjson / jsonschema / quickjs-ng"
source_path:
  - "src/eidos/core"
  - "assets/schemas"
  - "assets/mermaid"

domain: DOM-SPEC-ENGINE
tier: core

decisions:
  - id: DEC-CORE-STRUCTURED-EXPECT-SCHEMA
    title: "Enforce Structured body/frontmatter Schema on SpecDelta mutations[].expect"
    decision: "Define mutations[].expect in delta.schema.yaml permitting only structured 'body' (contains, not_contains) and 'frontmatter' assertion blocks."
    rationale: "Separating AsciiDoc body substring assertions from YAML frontmatter property assertions eliminates semantic conflation and avoids ambiguity between frontmatter keys and raw file text."
    rejected_alternatives:
      - option: "Retain flat top-level mutations[].expect keys"
        reason_rejected: "Conflates body substring assertions with frontmatter key assertions."
      - option: "Hybrid schema permitting both structured body/frontmatter and flat top-level legacy keys"
        reason_rejected: "Perpetuates dual-syntax ambiguity and conflates top-level body.contains semantics with raw frontmatter+body text matching."
    graduated_from: DLT-2026-079
  - id: DEC-CORE-COMPOSABLE-DELTA-MUTATIONS
    title: "Orthogonal Composable SpecDelta Mutation Schema (operation + target)"
    decision: "Define SpecDelta mutations exclusively via composable operation (add | modify | remove | deprecate) and prefix-resolved target via normalize_delta_mutation and declarative-only verification in apply_delta."
    rationale: "Replaces the 44 verb-noun action enum, 15 target_* keys, and mechanical YAML string-splicing execution with orthogonal prefix-driven dispatch and declarative post-condition verification."
    rejected_alternatives:
      - option: "Continue expanding the 44-value verb-noun action enum or dual anyOf schema"
        reason_rejected: "Requires O(verbs * entity_types) schema and consumer branches for every entity."
    graduated_from: DLT-2026-087
  - id: DEC-AUDIT-INDEX-SCOPED-DISCOVERY
    title: "Drive SpecDelta Deletion Auditing Exclusively from index.db Governed Files"
    decision: "Maintain an inverted FTS5 token table (file_tokens_fts) in eidos/.cache/index.db across all files tracked in indexed_files and query it in AuditEngine._scan_and_classify_references instead of shelling out to git ls-files or walking unowned repository directories."
    rationale: "Eliminates Git subprocess dependencies and O(N) full-repo file reads during deletion audits, honors POL-GIT-SOURCE-OF-TRUTH by scoping leak detection strictly to files governed by eidos/ specifications (eidos/, container source_path, contract specification_file, and test suites), and classifies code vs. spec leaks accurately across polyglot directory layouts without hardcoded src/ or docs/ path prefixes."
    rejected_alternatives:
      - option: "Shell out to git grep or git ls-files (get_tracked_files)"
        reason_rejected: "Couples AuditEngine to Git subprocesses and scans unowned files outside the living specification boundary."
      - option: "Hardcode docs/ and README.md leak classifications in AuditEngine"
        reason_rejected: "Leaks Eidos's own dogfooded repository structure into the core engine instead of deriving governance from declared container source_path entries."
    graduated_from: DLT-2026-107-INDEX-DRIVEN
  - id: DEC-CORE-MONOREPO-ISOLATED-SUBPROJECTS
    title: "Independent Single-Scope Sub-Project Eidos Directories in Monorepos"
    decision: "Treat each sub-project eidos/ directory in a monorepo (e.g. packages/api/eidos/) as a self-contained Eidos project whose owning project root (repo_root) is the parent directory of that eidos/ directory, while resolving Git operations against the enclosing .git worktree root (find_git_root) scoped to the sub-project's relative path prefix, always sharing a single gitignored Harrier ONNX model cache at <git_root>/eidos/.cache/models/harrier-oss-v1-0.6b, and always installing Eidos Agent Skills (.agents/skills/) and AGENTS.md / CLAUDE.md at <git_root>."
    rationale: "Keeping each sub eidos/ directory self-contained with strictly sub-project-relative source_path, specification_file, and test_binding paths, its own eidos/.cache/index.db, and its own standalone portal preserves zero-configuration simplicity and fast O(subproject) indexing/drift checks without cross-project coupling, while centralizing the multi-hundred-MB Harrier ONNX model weights at <git_root>/eidos/.cache/models/harrier-oss-v1-0.6b and Agent Skills / AGENTS.md at <git_root> eliminates redundant disk/RAM usage and duplicate agent instruction files across sub-projects."
    rejected_alternatives:
      - option: "Merge all sub eidos/ folders into a single shared root index.db knowledge graph"
        reason_rejected: "Couples independent monorepo services/packages into a global namespace, requires cross-project ID disambiguation, and forces full-monorepo re-indexing on localized sub-project edits."
      - option: "Require source_path and test_binding inside sub eidos/ specs to be relative to the monorepo .git root"
        reason_rejected: "Breaks sub-project portability, leaks monorepo directory structure into every component/capability spec, and prevents moving or extracting a sub-project without rewriting all specs."
      - option: "Allow cross-scope entity reference inheritance between root eidos/ and sub eidos/ directories"
        reason_rejected: "Violates self-contained catalog validation and makes sub-project validation dependent on external parent/sibling directories."
      - option: "Download a separate Harrier ONNX model copy or install duplicate .agents/skills/ and AGENTS.md into every sub-project"
        reason_rejected: "Duplicates 600MB-2.4GB of identical read-only ONNX model weights, in-memory ONNX Runtime sessions, and agent skill/instruction files across every sub-project in the monorepo."
    graduated_from: DLT-2026-123-SUPPORT-INDEPENDENT-1928
  - id: DEC-CORE-STRICT-DELTA-AND-SURFACE-VERIFICATION
    title: "Enforce Non-Empty Mutation Verification, Parent-First Path Inference, and Brace-Glob Workspace Ownership"
    decision: "Reject empty mutations: [] lists in verify_delta_mutations and apply_delta, evaluate expect: post-conditions across all four composable operations (add, modify, deprecate, remove) with exact test_binding matching and null key-deletion assertions, resolve infer_entity_type_from_path from canonical parent directories ahead of filename stem prefixes, preserve Git-tracked source files regardless of STANDARD_EXCLUDED_DIRS segment names, and support {a,b} brace expansion uniformly across source_path validation, ownership regexes, and context slicing."
    rationale: "Allowing 0-mutation SpecDeltas to verify as True undermines Planned Mode auditability, stem-first path inference misclassifies components like CMP-FLOW-ENGINE (flow-engine.md) as design/flow, dropping Git-tracked files under packages/site/ or compiler/target/ blinds indexing and drift, and inconsistent brace-glob support breaks TypeScript/React multi-extension source_path patterns."
    rejected_alternatives:
      - option: "Allow mutations: [] on applied SpecDeltas for documentation-only changes"
        reason_rejected: "Documentation-only edits belong in Direct Mode; SpecDeltas exist specifically to govern declarative catalog mutations."
      - option: "Keep filename stem prefix matching ahead of directory layout in infer_entity_type_from_path"
        reason_rejected: "scaffolder.py strips 'cmp-' from component filenames under eidos/architecture/components/, guaranteeing collisions whenever a component slug starts with flow-, scr-, cap-, or dom-."
    graduated_from: DLT-2026-135-FIX-CONTRACT-6A95
  - id: DEC-CORE-NON-EMPTY-SCHEMA-STRINGS-AND-DELTA-SHOW
    title: "Enforce Non-Whitespace String & Non-Empty Array Constraints in v1 Schemas and Expose eidos delta show"
    decision: "Define reusable non_empty_string (minLength: 1, pattern: '\\S') and non-empty code_paths (minItems: 1) definitions in assets/schemas/v1/common/defs.yaml referenced across all 16 v1 schemas, add 'cli' to design/client.schema.yaml platform enum, expose 'eidos delta show <ID_OR_PATH> [--json] [--path]' in CMP-CLI-DELTA-COMMANDS while keeping 'eidos spec' and 'eidos delta' disjoint, and verify per-file coverage (>90.0% on every src/eidos/**/*.py module) in test_pol_statement_test_coverage and CI."
    rationale: "Allowing title: '', rule: '   ', or source_path: [] passes JSON Schema validation while producing vacuous governance artifacts; omitting 'cli' contradicts client.schema.yaml's own description; providing 'eidos delta show' eliminates raw file-read fallbacks without muddying 'eidos spec'; and aggregate-only coverage (fail_under = 90) allows individual modules to fall below 90% in violation of POL-STATEMENT-TEST-COVERAGE."
    rejected_alternatives:
      - option: "Weaken POL-STATEMENT-TEST-COVERAGE from per-file >90% to aggregate >90%"
        reason_rejected: "Aggregate coverage lets large high-coverage modules mask low-coverage CLI, VCS, or portal modules—the exact failure mode POL-STATEMENT-TEST-COVERAGE was authored to prevent."
      - option: "Overload eidos spec show to accept DLT-* SpecDeltas directly"
        reason_rejected: "Breaks CNT-EIDOS-CLI's intentional disjoint boundary between living catalog specifications (eidos spec) and mutation plans (eidos delta)."
    graduated_from: DLT-2026-136-ENFORCE-NON-3715
  - id: DEC-CORE-SCOPED-PUBLIC-SURFACE-AND-LRU-CACHE
    title: "Enforce Scoped Public Surface Visibility, Polyglot Inheritance, Prose Filtering, and mtime_ns LRU Caching"
    decision: "Enforce strict public visibility on CNT-* containers and public-plus-internal/package-scoped visibility on CMP-* components (rejecting private, protected, and leading-underscore symbols everywhere), extract polyglot ':'/'implements'/'<' base classes, skip artifact extensions and bare prose backticks, scope OpenAPI reverse route scanning away from boundary/contrastive prose, and replace the 512-entry full-clear symbol cache with an 8,192-entry (path, mtime_ns, st_size) LRU cache backed by pruned os.walk file enumeration."
    rationale: "Strict container visibility prevents leaking internal implementation details at Level 2 while allowing internal/package-scoped symbols on internal Level 3 components; mtime_ns-first LRU caching eliminates full-flush thrashing and redundant SHA-256 reads across >1,000-file .NET solutions."
    rejected_alternatives:
      - option: "Enforce strict public-only visibility identically on both CNT-* and CMP-* specs"
        reason_rejected: "Internal C4 components legitimately document assembly-internal (C# internal) and package-scoped building blocks."
      - option: "Keep 512-entry dict.clear() cache keyed by SHA-256 bytes read"
        reason_rejected: "Wipes the entire cache mid-container on large polyglot solutions and re-reads/hashes every source file even on warm hits."
    graduated_from: DLT-2026-138-FIX-SQLITE-SYNC-CONCURRENCY-5FB4
  - id: DEC-CORE-DECLARATIVE-IMPORT-BOUNDARIES
    title: "Declarative Architectural Import Boundaries and Monotonic Ratchet Baselines in v1 Schemas"
    decision: "Expose optional import_boundaries ({ tier_rules, enforce_declared_containers, ratchet_baseline }) on tech/architecture.schema.yaml, container_import_boundary on tech/container.schema.yaml, and component_import_boundary on tech/component.schema.yaml via shared common/defs.yaml boundary_entity_ref definitions, and validate disjoint allow/deny sets, declared tier names, and synced code_couplings via evaluate_import_boundaries in CMP-SPEC-VALIDATOR."
    rationale: "Turns passive C4 container tiers and contract declarations into executable static constraints across AST imports and HTTP calls while allowing brownfield repositories to onboard legacy cross-boundary debt under monotonically shrinking ratchet_baseline[].max_imports ceilings."
    rejected_alternatives:
      - option: "Require third-party language-specific linter configs (import-linter, eslint-plugin-boundaries) outside eidos/"
        reason_rejected: "Fragments architectural layering rules across language-specific config files and cannot govern cross-language frontend-to-backend HTTP couplings from a single C4 source of truth."
      - option: "Use a single untyped import_boundary $def permitting CMP-* references on CNT-* container manifests"
        reason_rejected: "Allows C4 Level 2 containers to couple directly to internal Level 3 components of peer containers, violating C4 abstraction boundaries."
    graduated_from: DLT-2026-137-ADD-STATIC-FRONTEND-TO-A4CB
  - id: DEC-CORE-MODERN-REST-PARITY-ONLY
    title: "Enforce Bidirectional Modern REST HTTP Contract Parity and Opt-In ASP.NET Core Authorization Checks Without Legacy SOAP/WCF Support"
    decision: "Support bidirectional (METHOD, normalized_path) contract parity for modern rest_http and http_json contracts in CMP-CONTRACT-PARITY-VALIDATOR backed by CMP-HTTP-TOPOLOGY-LINKER across single-file, directory, and glob/brace-glob specification_file targets (skipping reverse phantom-route scans when 0 framework endpoints are extracted so custom/stdlib servers do not false-positive) plus opt-in contradiction-only ASP.NET Core [Authorize]/[Authorize(Roles/Policy=...)]/[AllowAnonymous] and Minimal API .RequireAuthorization()/.AllowAnonymous() verification, while explicitly excluding legacy SOAP/WCF and .NET Framework Web API 2 / WebForms."
    rationale: "Modern ASP.NET Core controllers, Minimal APIs, and polyglot REST frameworks expose deterministic static route and authorization declarations that catch real endpoint and security drift in eidos validate without runtime execution (POL-ZERO-AI-CALL-DEPENDENCY), whereas investing parser complexity in legacy SOAP/WCF (.svc/.wsdl/.asmx, [ServiceContract]/[OperationContract]) and .NET Framework Web API 2 / WebForms ([RoutePrefix], [AcceptVerbs], IHttpHandler) adds maintenance burden for deprecated stacks."
    rejected_alternatives:
      - option: "Add SOAP/WCF (soap_wcf, [ServiceContract]/[OperationContract], .svc/.wsdl/.asmx) and legacy .NET Framework Web API 2 / WebForms parity verifiers"
        reason_rejected: "Legacy WCF/SOAP and .NET Framework Web API 2 / WebForms are explicitly out of scope for Eidos's modern REST parity engine."
      - option: "Require mandatory [Authorize] documentation on every REST HTTP route row regardless of contract format"
        reason_rejected: "Breaks valid existing http_json/rest_http contracts that document routes in plain Method/Path/Description tables without an Auth column."
    graduated_from: DLT-2026-142-ADD-MODERN-REST-HTTP-7095
  - id: DEC-CORE-ADVISORY-VALIDATION-WARNINGS
    title: "Introduce Non-Blocking ValidationReport.warnings Channel with High-Precision Guardrails"
    decision: "Add a non-blocking warnings: list[str] channel on ValidationReport (surfaced in eidos validate --json as warnings and in DriftCheckResult / eidos drift --json as validation_warnings without altering is_clean or exit code 0) for (1) multi-entry CMP-*.source_path code-bearing entries (directories or standalone files) that contribute zero == Public Surface symbols, lack bidirectional intra-component import linkage, and are uncited in the spec body, and (2) high-precision explicit prose code references (PascalType.member, PascalType::member, and func_name(...)) outside == Public Surface resolved lazily in two tiers against the repo-wide AST catalog."
    rationale: "Provides deterministic visibility into over-scoped source_path declarations and stale prose symbol citations (POL-ZERO-AI-CALL-DEPENDENCY) without breaking existing valid specs that legitimately list internal helper submodules (DEC-ARCH-MODULAR-COMPONENT-COHESION) or cite third-party frameworks/tools in backticks, while 2-tier lazy resolution avoids unnecessary cold AST scans when references resolve from already-parsed == Public Surface files."
    rejected_alternatives:
      - option: "Make zero-Public-Surface-contribution source_path entries a blocking validation error"
        reason_rejected: "Breaks valid multi-file components whose internal helper submodules are imported by the component facade rather than re-exported in == Public Surface."
      - option: "Flag bare backticked PascalCase words in narrative prose outside == Public Surface"
        reason_rejected: "Produces false positives on third-party libraries, tools, and product names (e.g. Pydantic, AsciiDoc, PostgreSQL, MediatR) unless backed by an unbounded, brittle allowlist."
    graduated_from: DLT-2026-143-ADD-ADVISORY-VALIDATION-WARNINGS-943B
  - id: DEC-CORE-CANONICAL-CONTRACT-PROTOCOL-ENUM
    title: "Enforce Strict Canonical tech/contract Protocol Enum with Conditional custom_protocol"
    decision: "Restrict tech/contract protocol in assets/schemas/v1/tech/contract.schema.yaml to a strict 10-value canonical enum (openapi, rest_http, protobuf, graphql, asyncapi, json_schema, json_rpc_stdio, python_protocol, cli_args, other), require non-empty custom_protocol via Draft 2020-12 if/then/else strictly when protocol == 'other' and forbid custom_protocol on all standard enum values, and remove redundant runtime protocol aliases (rest_openapi, http_json, grpc_proto) across ContractParityValidator, SpecValidator, and HttpTopologyLinker."
    rationale: "Leaving protocol as an open free-text string lets typos and ad-hoc names pass schema validation while silently bypassing bidirectional ContractParityValidator checks, whereas a strict canonical enum with an explicit other + custom_protocol escape hatch guarantees deterministic parity dispatch without locking out niche protocols."
    rejected_alternatives:
      - option: "Retain open free-text protocol strings with runtime aliases"
        reason_rejected: "Allows misspelled protocols to silently bypass contract parity verification and creates ambiguous schema/doc/portal alias sprawl."
      - option: "Encode custom protocols as inline 'other:<name>' compound strings"
        reason_rejected: "Requires ad-hoc string splitting in every consumer and weakens static JSON Schema validation."
    graduated_from: DLT-2026-151-ENFORCE-CANONICAL-CONTRACT-PROTOCOL-9342
  - id: DEC-CORE-IN-PROCESS-QUICKJS-MERMAID-VALIDATION
    title: "Validate Embedded AsciiDoc Mermaid Blocks In-Process via QuickJS-ng mermaid.parse() and SHA-256 SQLite Caching"
    decision: "Validate [mermaid] and [source,mermaid] AsciiDoc blocks inside SpecValidator via standalone CMP-MERMAID-VALIDATOR running mermaid.parse() (securityLevel: 'strict') in a dedicated lock-serialized quickjs-ng worker thread against pinned assets/mermaid/mermaid.min.js.gz with QuickJS bytecode caching and stateless mermaid_validation_cache (SCHEMA_VERSION 2.22.0), falling back to structural-v1 when quickjs-ng is unavailable."
    rationale: "Delivers exact Mermaid Jison grammar diagnostics across C4Context, flowchart, sequenceDiagram, stateDiagram-v2, classDiagram, and erDiagram in ~5-12ms per changed diagram and 0ms on warm cache hits with zero Node.js, headless browser, or external network dependencies (POL-ZERO-AI-CALL-DEPENDENCY), while keeping CMP-MERMAID-VALIDATOR fully decoupled from CNT-EIDOS-PORTAL."
    rejected_alternatives:
      - option: "Invoke mermaid-cli (mmdc) or Headless Chromium via subprocess"
        reason_rejected: "Requires Node.js and Chromium with 1-3s startup overhead and hundreds of MB RAM."
      - option: "Use mermaidx SVG rasterizer (novasvg)"
        reason_rejected: "Executes full SVG layout and rasterization (~100-180ms/diagram) rather than parse-only syntax validation."
      - option: "Use a pure-Python regex or Tree-sitter Mermaid parser exclusively"
        reason_rejected: "Diverges from Mermaid's actual Jison grammars on C4Context and flowchart syntax, risking false positives."
    graduated_from: DLT-2026-158-ADD-FAST-0169
  - id: DEC-CORE-EXTENDED-CONTRACT-PROTOCOLS
    title: "Expand Canonical Contract Protocol Enum to 17 Values with Focused Schema and Source Parity Leaf Modules"
    decision: "Expand assets/schemas/v1/tech/contract.schema.yaml to 17 canonical protocol values by adding code_interface, wsdl, avro, sql_ddl, trpc, websocket, and mcp (retaining conditional custom_protocol iff protocol == 'other'), decompose new verifiers across two focused stdlib-only leaf modules (schema_contract_parity.py and source_contract_parity.py) under CMP-CONTRACT-PARITY-VALIDATOR, extend cli_args for Go cobra, Rust clap, Node/TS commander/yargs, and C# System.CommandLine, add OpenAPI 3.1 webhooks parity and bidirectional json_schema $defs/definitions parity, generalize multi-target specification_file resolution in CMP-SPEC-VALIDATOR, and amend DEC-CORE-MODERN-REST-PARITY-ONLY strictly for stdlib XML WSDL 1.1/2.0 while continuing to exclude legacy code-first .asmx/WebForms/Web API 2."
    rationale: "Closes contract drift blind spots across polyglot SDK interfaces, XML WSDL services, Avro/SQL/Prisma schemas, tRPC, WebSocket/SignalR, transport-agnostic MCP, polyglot CLIs, OpenAPI 3.1 webhooks, and JSON Schema $defs using deterministic zero-network stdlib parsing (POL-ZERO-AI-CALL-DEPENDENCY) while preserving acyclic modular cohesion (INV-CORE-MODULAR-COMPONENT-COHESION) and >90% per-file statement coverage (POL-STATEMENT-TEST-COVERAGE)."
    rejected_alternatives:
      - option: "Fold all 7 new protocols into protocol: other with custom_protocol heuristics"
        reason_rejected: "Re-introduces silent typo bypasses rejected in DEC-CORE-CANONICAL-CONTRACT-PROTOCOL-ENUM."
      - option: "Concentrate all 8 new verifiers in a single catch-all module"
        reason_rejected: "Undermines INV-CORE-MODULAR-COMPONENT-COHESION and complicates per-file statement coverage maintenance under POL-STATEMENT-TEST-COVERAGE."
      - option: "Add third-party XML/SQL/Avro parser dependencies"
        reason_rejected: "Violates deterministic stdlib-first static verification under POL-ZERO-AI-CALL-DEPENDENCY."
    graduated_from: DLT-2026-166-EXPAND-CANONICAL-5F92
  - id: DEC-CORE-AGENT-MEMORY-SCHEMA-ISOLATION
    title: "Add Team-Scoped agent/memory Schema with Non-Blocking Advisory Targets and Disjoint Creation Guard"
    decision: "Define agent/memory (MEM-*) as the 17th canonical v1 schema in assets/schemas/v1/agent/memory.schema.yaml with shared #/$defs/memory_status (draft, active, promoted, archived) and team-only categories (feedback, project, reference; excluding personal user preferences), extend decision.graduated_from in common/defs.yaml to accept MEM-*, reject direct memory creation in create_spec in favor of eidos memory add, and exempt agent/memory targets and promoted_to from SpecValidator._check_dict_references and _warn_if_deprecated_dependency so memory staleness never enters blocking broken_references or ValidationReport.warnings."
    rationale: "Keeping shared team memory Git-tracked under eidos/memory/ satisfies POL-GIT-SOURCE-OF-TRUTH while preventing split-brain with personal client-native memory; isolating advisory memory target staleness from ValidationReport.warnings prevents --fail-on-warnings CI pipelines (INV-VALIDATION-WARNINGS-PORTAL-AND-CI-ESCALATION) from breaking when code evolves or TTL notes expire; and rejecting eidos spec create memory mirrors delta/mutation so verified_at/verified_commit stamping, Markdown dialect sanitization, and duplicate checks cannot be bypassed."
    rejected_alternatives:
      - option: "Route broken agent/memory targets or expired TTLs into ValidationReport.warnings"
        reason_rejected: "Breaks CI pipelines running eidos validate --fail-on-warnings or eidos drift --fail-on-warnings whenever an anchored file is refactored or an ephemeral project memory expires."
      - option: "Include personal 'user' memory category inside Git-tracked eidos/memory/"
        reason_rejected: "Pollutes shared Git history with individual developer style preferences and collides with client-native personal memory."
    graduated_from: EXP-2026-012
  - id: DEC-CORE-MEMORY-ENGINE-SANITIZER-AND-OVERLAP
    title: "Centralize Team Memory Sanitization, Pre-Computed Harrier/BM25 Overlap Detection, and Promotion Resolution in CMP-MEMORY-ENGINE"
    decision: "Implement team memory CRUD, collision-resistant MEM-<SLUG>-<4HEX> ID generation, deterministic Eidos Markdown sanitization (normalizing code fences, headings, --- dividers, nested bullets, escaping raw HTML, and neutralizing legacy preprocessor/table directives), calibrated overlap detection (BM25 13.5/26.0 and pre-computed spec_embeddings Harrier 0.56/0.59 without re-embedding the corpus on the fly), and standalone/embedded promotion resolution (POL-*, INV-*, DEC-*) in standalone CMP-MEMORY-ENGINE (src/eidos/core/lifecycle/memory/)."
    rationale: "Guarantees zero Markdown dialect lint errors on agent-written memory prose (INV-MARKDOWN-DIALECT-ENFORCEMENT), keeps eidos memory add sub-5ms on BM25 and ~340ms with pre-computed Harrier instead of >180s full-corpus CPU re-embedding, and prevents dangling promoted_to pointers by verifying target specs before archiving."
    rejected_alternatives:
      - option: "Re-embed all living specifications on CPU inside eidos memory add"
        reason_rejected: "Measured >180 seconds on CPU Harrier INT8 in EXP-2026-012 Spike 3, making interactive capture unusable."
      - option: "Allow raw unsanitized agent prose directly into .md memory files without dialect normalization"
        reason_rejected: "Triggers raw HTML, broken fence, heading-level, and legacy directive violations under INV-MARKDOWN-DIALECT-ENFORCEMENT."
    graduated_from: EXP-2026-012
  - id: DEC-CORE-REPO-CONFIG-YAML-BOUNDARY
    title: "Keep Optional Repository Configuration Strictly Inside eidos/eidos.yaml with Closed Non-Spec Schema and Fail-Closed Boundaries"
    decision: "Place optional repository configuration strictly inside the active specification directory at <eidos_dir>/eidos.yaml (self-contained per monorepo sub-project with zero cross-subproject inheritance per DEC-CORE-MONOREPO-ISOLATED-SUBPROJECTS, keeping repository roots uncluttered and eidos init zero-config while offering opt-in scaffolding via eidos config init), isolate its closed Draft 2020-12 v1 schema at assets/schemas/config/eidos-config.v1.schema.yaml outside assets/schemas/v1/, enforce additionalProperties: false with upgrade hints, portal.build.out_dir repo-root containment, HTTP(S)-only model_mirror_url checks, deterministic CLI > EIDOS_* env > eidos/eidos.yaml > built-in defaults precedence in CMP-REPO-CONFIG, route eidos/eidos.yaml strictly to other_files (never spec_files) in CMP-GIT-DIFF-INSPECTOR, split plugin.hooks.install (default false) from plugin.hooks.enabled (default true), keep eidos plugin uninstall <TARGET> required, and forbid credentials or LLM provider keys."
    rationale: "Keeps host repository roots clean, eliminates circular specs_dir bootstrap discovery, preserves the 17 canonical living-spec schemas under assets/schemas/v1/ (INV-SPEC-VALIDATION) and architectural truth strictly in eidos/*.md (POL-GIT-SOURCE-OF-TRUTH), prevents typos or untrusted PR configs from silently weakening CI gates or escaping workspace containment, and preserves POL-ZERO-AI-CALL-DEPENDENCY."
    rejected_alternatives:
      - option: "Place .eidos.yaml or eidos.toml at the outer repository root or merge configuration into pyproject.toml"
        reason_rejected: "Clutters host repository roots, breaks language-agnostic monorepo sub-project isolation, and introduces circular specs_dir discovery."
      - option: "Place eidos-config.v1.schema.yaml inside assets/schemas/v1/ alongside living specification schemas"
        reason_rejected: "Conflates operational engine configuration with living architecture specifications and breaks the 17-schema canonical v1 catalog enforced by INV-SPEC-VALIDATION."
      - option: "Use a single plugin.hooks.enabled flag for both hook installation and runtime execution, or allow unknown keys with warnings"
        reason_rejected: "Conflating install opt-in with runtime kill-switching breaks zero-config hook opt-in safety, and ignoring unknown keys lets typos silently weaken drift checks."
    graduated_from: DLT-2026-178-ADD-OPTIONAL-REPOSITORY-CONFIGURATION-1073
  - id: DEC-CORE-FIRST-CLASS-SECURITY-SCOPE-SPEC
    title: "Introduce First-Class Singleton tech/security Specification (eidos/security.md, SEC-*) with Isolated Graph and Conflict Boundaries"
    decision: "Define tech/security (SEC-*) as the 18th canonical v1 schema in assets/schemas/v1/tech/security.schema.yaml paired with an elaborate project-agnostic 9-section template (assets/schemas/v1/tech/security.template.md) scaffolded by default at singleton eidos/security.md on eidos init, add security_ref, security_target_ref, and invariant_ref $defs in common/defs.yaml, extend delta.schema.yaml for SEC-* add/modify mutations while rejecting remove/deprecate, emit 4 distinct declared_spec graph rel_types (secures_boundary, trusts_scope, enforces_policy, enforces_invariant), and keep tech/security strictly out of SYSTEM_LEVEL_SPEC_PATHS, PRIMARY_TASK_SLICE_ENTITY_TYPES, and detect_delta_conflicts 1-hop neighbors."
    rationale: "Structured operating_envelope, TRUST-*, TB-*, and OOS-* metadata gives coding agents and adversarial diff reviewers deterministic security boundaries without prose ambiguity; distinct edge rel_types prevent security references from colliding with invariant/policy semantics; and excluding singleton SEC-* from SYSTEM_LEVEL_SPEC_PATHS, primary task seeds, and delta conflict 1-hop neighbors prevents edits to eidos/security.md from falsely covering code drift or causing unrelated SpecDeltas to collide."
    rejected_alternatives:
      - option: "Embed security scope as free-form prose subsections inside eidos/system.md"
        reason_rejected: "Lacks machine-validated TB-*/TRUST-*/OOS-* structure, graph indexing, budget-safe context slicing, and diff-time boundary crossing detection."
      - option: "Include eidos/security.md in SYSTEM_LEVEL_SPEC_PATHS or detect_delta_conflicts 1-hop neighbors"
        reason_rejected: "Allows security doc edits to mask code-to-spec drift and causes unrelated parallel SpecDeltas touching distinct targets of SEC-* to report false-positive conflicts."
    graduated_from: DLT-2027-001-ADD-FIRST-7F89

contracts:
  provides: []
  consumes: []
---
# Container: Eidos Living Specification Core Engine (C4 Level 2 Container)

## Architectural Boundary
This container represents the foundational library under `src/eidos/core/` (`spec/`, `lifecycle/`, and `workspace/` subpackages), bundled schemas and strict Eidos Markdown templates under `assets/schemas/`, and the standalone compressed Mermaid parser bundle under `assets/mermaid/`. It owns all specification parsing (`markdown-it-py`), JSON Schema validation across all 18 canonical v1 schemas (including singleton `tech/security` at `eidos/security.md`, `DEC-CORE-FIRST-CLASS-SECURITY-SCOPE-SPEC`), strict Markdown dialect linting (`markdown_dialect.py`, `DEC-SPEC-STRICT-EIDOS-MARKDOWN`), in-process QuickJS Mermaid syntax validation (`CMP-MERMAID-VALIDATOR`, `DEC-CORE-IN-PROCESS-QUICKJS-MERMAID-VALIDATION`), optional project-scoped repository configuration (`eidos/eidos.yaml`, `CMP-REPO-CONFIG`, `DEC-CORE-REPO-CONFIG-YAML-BOUNDARY`), zero-config project and monorepo sub-project path resolution, minimal blueprint scaffolding across all 16 living specification types, W3C token management, SpecDelta lifecycle state machines, and reference checking. It explicitly excludes SQLite persistence and lexical/AST indexing (delegated to `CNT-EIDOS-INDEX`), Git diff and drift evaluation (delegated to `CNT-EIDOS-VCS`), CLI presentation (`CNT-EIDOS-CLI`), and web portal rendering (`CNT-EIDOS-PORTAL`).

## Internal Structure & Key Mechanisms
`CNT-EIDOS-CORE` exposes PEP 562 lazy top-level package re-exports in `src/eidos/core/__init__.py` (`__getattr__`) so importing any focused `eidos.core.*` submodule never eagerly loads `context`, `code_graph`, `SpecValidator`, or `jsonschema`, and is structured into three internal subpackages plus the packaged `assets/schemas/v1/` living specification schema bundle and the isolated `assets/schemas/config/eidos-config.v1.schema.yaml` configuration schema:

- **Specification Parsing, Validation & Architectural Conformance (`src/eidos/core/spec/`, `DEC-SPEC-STRICT-EIDOS-MARKDOWN`, `DEC-CORE-NON-EMPTY-SCHEMA-STRINGS-AND-DELTA-SHOW`, `DEC-CORE-STRICT-DELTA-AND-SURFACE-VERIFICATION`, `DEC-CORE-SCOPED-PUBLIC-SURFACE-AND-LRU-CACHE`, `DEC-CORE-DECLARATIVE-IMPORT-BOUNDARIES`, `DEC-CORE-MODERN-REST-PARITY-ONLY`, `DEC-CORE-CANONICAL-CONTRACT-PROTOCOL-ENUM`, `DEC-CORE-EXTENDED-CONTRACT-PROTOCOLS`, `DEC-CORE-AGENT-MEMORY-SCHEMA-ISOLATION`, `DEC-CORE-FIRST-CLASS-SECURITY-SCOPE-SPEC`, `DEC-ARCH-MODULAR-COMPONENT-COHESION`, `DEC-ARCH-COMPONENT-SUBPACKAGES`, `INV-MARKDOWN-LINEAR-TIME-SCANNING`, `INV-VALIDATE-VS-DRIFT-PARITY`, `INV-CONTRACTS-AND-DELTAS-FAIL-CLOSED`, `INV-SECURITY-SPEC-SCHEMA-AND-SINGLETON`)**: Parses strict Eidos Markdown documents with YAML frontmatter via Rust-backed `fastyaml-rs`, `markdown-it-py`, and unified linear-time CommonMark block/code-span scanning (`markdown_blocks.py`), validates all 18 v1 document types (including singleton `tech/security` `SEC-*` specifications backed by `assets/schemas/v1/tech/security.schema.yaml`, `assets/schemas/v1/tech/security.template.md`, and `security_ref`/`security_target_ref`/`invariant_ref` in `common/defs.yaml`, plus team-scoped `agent/memory` `MEM-*` specifications with non-blocking advisory target exemptions) against JSON Schema Draft 2020-12 (including the strict canonical 17-value `tech/contract` `protocol` enum `openapi`, `rest_http`, `protobuf`, `graphql`, `asyncapi`, `json_schema`, `json_rpc_stdio`, `python_protocol`, `cli_args`, `code_interface`, `wsdl`, `avro`, `sql_ddl`, `trpc`, `websocket`, `mcp`, and `other` with conditionally required `custom_protocol`, plus directory and glob `specification_file` targets for multi-target source-backed protocols), hosts the Draft 2020-12 Living Web Portal payload contract schema (`assets/schemas/portal/portal-data.v1.schema.yaml`, `INV-PORTAL-SCHEMA-CONTRACT`), validates optional `eidos/eidos.yaml` fail-closed and honors `drift.checks` severities (`mermaid`, `markdown_dialect`, `import_boundaries`, `public_surface`, `contract_parity`, `deprecated_references`) (`CMP-SPEC-VALIDATOR`: `validator.py`, `references.py`, `test_bindings.py`, `design_validation.py`, `markdown_dialect.py`), verifies bidirectional fail-closed multi-protocol `CTR-*` contract parity across polyglot `cli_args`, `python_protocol`, `openapi` (including OpenAPI 3.1 `webhooks`), modern `rest_http` (excluding legacy code-first `.asmx`/WebForms and Web API 2), `protobuf`, `graphql`, bidirectional `json_schema` (including `$defs`/`definitions`), `asyncapi`, `json_rpc_stdio`, `code_interface`, `wsdl`, `avro`, `sql_ddl` (backed by unified `contracts/sql_lexer.py`), `trpc`, `websocket`, and `mcp` (`CMP-CONTRACT-PARITY-VALIDATOR`: `contracts/parity.py`, `contracts/cli.py`, `contracts/schema.py`, `contracts/dsl_parsers.py`, `contracts/sql_lexer.py`, `contracts/source_parity.py`, `contracts/source_rpc.py`, `contracts/source_cli.py`), and enforces scoped `## Public Surface` AST parity, non-blocking `ValidationReport.warnings` (over-scoped and overlapping `CMP-*.source_path` entries, 2-tier lazy prose symbol drift via `DEC-CORE-ADVISORY-VALIDATION-WARNINGS`, active-to-`deprecated`/`retired` `x-eidos-ref` dependency warnings, and undeclared `CNT-*.tier` warnings against configured `ARCH-*.import_boundaries.tier_rules` via `INV-LIFECYCLE-AND-TIER-GUARDRAIL-WARNINGS`), plus executable `import_boundaries` / `ratchet_baseline` evaluation (`CMP-ARCHITECTURE-BOUNDARY-VALIDATOR`: `surface_validator.py`, `boundary_validator.py`).
- **Specification, Team Memory & SpecDelta Lifecycle (`src/eidos/core/lifecycle/`, `DEC-CORE-STRICT-DELTA-AND-SURFACE-VERIFICATION`, `DEC-CORE-MEMORY-ENGINE-SANITIZER-AND-OVERLAP`, `DEC-CORE-FIRST-CLASS-SECURITY-SCOPE-SPEC`, `DEC-ARCH-COMPONENT-SUBPACKAGES`, `INV-CONTRACTS-AND-DELTAS-FAIL-CLOSED`)**: Orchestrates greenfield repository initialization (`init_repository`, scaffolding default `eidos/security.md` alongside `eidos/system.md` with in-memory pre-validation and full atomic rollback via `safe_rmtree`/`safe_unlink` on validation failure while preserving any pre-existing `eidos/eidos.yaml` untouched), live catalog-aware blueprint generation across 16 living specification types, quote-safe YAML scalar updates, ambiguity-checked ID lookups, Git-native team memory CRUD, strict Eidos Markdown sanitization (delegating block/code-span scanning to `markdown_blocks.py`), overlap detection, auditing, and verified promotion (`memory/__init__.py`, `memory/format.py`, `memory/overlaps.py`), cross-branch collision-free SpecDelta CRUD (`delta_engine.py`), fail-closed stateless Git-baseline and declarative non-empty `expect:` post-condition verification (`delta_verifier.py`, `delta_expectations.py`, paired with `assets/schemas/v1/delta/delta.schema.yaml` supporting `SEC-*` / `tech/security` `add`/`modify` targets and enforcing `minProperties: 1` on `expect`, `expect.body`, and `expect.frontmatter`), lossless two-tier SpecDelta and Exploration archiving (`archiver.py`), tombstone pattern auditing, and dynamic `SYS-*` Keep a Changelog compilation.
- **Workspace, Repository Configuration & Asset Resolution (`src/eidos/core/workspace/`, `DEC-CORE-REPO-CONFIG-YAML-BOUNDARY`)**: Owns optional project-scoped `eidos/eidos.yaml` schema validation (`assets/schemas/config/eidos-config.v1.schema.yaml`, enforcing safe integer `maximum: 9007199254740991` caps across positive/non-negative knobs and `maximum: 36500` on `memory.default_expiry_days` while defining `context.index` (`remote_url`, `repo_id`, `token_env` matching `^[A-Z_][A-Z0-9_]*$`, `encoding`, `auto_seed`), `context.semantic` (`enabled`, `variant`, `model_mirror_url`, `max_inline_refresh`, `remote_embed_url`, `remote_embed_docs`), `context.cochange` (`enabled`, `window_commits`, `max_files_per_commit`, `half_life_days`), and `doctor.updates_check`), `EIDOS_*` environment variable precedence (including `EIDOS_INDEX_REMOTE_URL`, `EIDOS_INDEX_REMOTE_REPO_ID`, `EIDOS_INDEX_AUTO_SEED`, `EIDOS_SEMANTIC_REMOTE_EMBED_URL`, and `EIDOS_SEMANTIC_REMOTE_EMBED_DOCS` with pre-strip C0/C1 control-character rejection on URL overrides), scaffolding, and offline introspection (`CMP-REPO-CONFIG`: `config.py`, `config_models.py`, `config_validation.py`), resolves repository roots (`eidos/`), enclosing `.git` worktree roots (`find_git_root`), immutable `ContainedPath` containment tokens (`resolve_contained_path`), unified `RepoFileFilter` exclusions, cached `.gitignore`-aware monorepo sub-project boundaries (`discover_nested_subproject_roots`), `{a,b}` brace-glob `source_path` ownership rules, Git-tracked file preservation inside excluded directory names, repo-relative `.agents` filtering (`CMP-PROJECT-RESOLVER`: `project.py`, `workspace_context.py`, `project_paths.py`), and bundled schema/config/template assets (`CMP-ASSET-LOCATOR`: `assets.py`).

## Quality Attributes & Operational Policies
- **Stateless Git-Native Execution (`POL-GIT-SOURCE-OF-TRUTH`)**: Operates statelessly over the Git working tree and commit graph; `eidos/.cache/index.db` is strictly an ephemeral, disposable acceleration cache.
- **Deterministic Validation & Serialization**: Schema validation, reference resolution, and `orjson` report serialization produce deterministic ordering and exit codes with zero external network or AI API calls (`POL-ZERO-AI-CALL-DEPENDENCY`).
- **Zero Legacy Shims**: Enforces `additionalProperties: false` across all 18 v1 schemas and the isolated `assets/schemas/config/eidos-config.v1.schema.yaml` schema, deriving living-spec schema paths 1:1 from `type`.
