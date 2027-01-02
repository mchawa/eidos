# Architectural Knowledge Graph & Index

Eidos features a built-in, zero-dependency **Architectural Knowledge Graph Index** powered by an embedded SQLite database (`eidos/.cache/index.db`) with full-text search (FTS5) and recursive graph traversals (Common Table Expressions).

The index enables sub-3ms architectural queries, intelligent full-text specification discovery, transitive blast-radius analysis, and token-budgeted 3-tier context slicing for AI coding agents.

```
┌────────────────────────────────────────────────────────┐
│     Living Specs (eidos/) + Polyglot Code & Tests      │
└───────────────────────────┬────────────────────────────┘
                            │  Incremental Dirty Check (mtime_ns + SHA-256, <5ms)
                            ▼
┌────────────────────────────────────────────────────────┐
│       Embedded SQLite Knowledge Graph (eidos/.cache)    │
│  ├── entities (CNT, CMP, CTR, CAP, DOM, POL, INV, …)   │
│  ├── edges (realizes, provides, consumes_api, …)       │
│  ├── indexed_files (mtime, sha256, doc_id tracking)    │
│  ├── symbol_mappings & code_symbols (AST coordinates)  │
│  ├── spec_validation_cache, test_binding_cache,        │
│  │   file_tokens_fts & metadata                        │
│  └── specs_fts (SQLite FTS5 virtual table with BM25)   │
└───────────────┬────────────────────────┬───────────────┘
                │                        │
       CLI Commands               Agent Skills (skills/)
  eidos index repo-map             eidos/SKILL.md (+ setup.md)
  eidos index find-symbol          eidos-spec/SKILL.md
  eidos context --tier anchor      eidos-plan/SKILL.md
  eidos index status               eidos-ops/SKILL.md
  eidos index search               eidos-memory/SKILL.md
  eidos index blast-radius
```

---

## Zero External Database Dependencies

The architectural index requires **zero external database daemons** and **zero third-party vector stores**:

* Built on Python's standard library **`sqlite3`** in WAL (Write-Ahead Logging) mode, utilizing native SQLite 3.x FTS5 and recursive Common Table Expressions (CTEs).
* Decomposed across 11 disjoint C4 Level 3 components in `src/eidos/core/index/` organized into eight component-aligned Python subpackages (`DEC-ARCH-COMPONENT-SUBPACKAGES`, including `languages/` and `remote/`) plus two flat component clusters: `CMP-GRAPH-STORAGE` (`graph/storage.py`, `graph/storage_locks.py`, `graph/storage_schema.py`, `graph/storage_conn.py`, `graph/storage_caches.py`, `graph/graph_index.py`), `CMP-INCREMENTAL-SYNC-ENGINE` (`sync/__init__.py`, `sync/write_phases.py`, `sync/dirty.py`, `sync/code_graph.py`, `sync/ts_config.py`, `sync/polyglot_manifests.py`, `sync/polyglot_imports.py`, `sync/spec_edges.py`, `sync/test_bindings_index.py`, `sync/analysis_coverage.py`, `sync/cochange.py`), `CMP-FTS-QUERY-ENGINE` (`graph/fts_query.py`), `CMP-GRAPH-TRAVERSAL-ENGINE` (`graph/traversal.py`, `graph/traversal_impact.py`, `graph/traversal_resolve.py`, `graph/hotspots.py`, `graph/affected_tests.py` — powering bounded BFS blast-radius, governance health scorecards with unified polyglot `analysis_coverage`, cross-signal 0–100 `hotspots` risk scoring across churn, import-scoped fan-in, direct + capability-exercised invariant coverage, and ratchet debt, bidirectional code-only `shadow_boundary_violations` strictly requiring BOTH `A -> B` and `B -> A` forbidden across `tier_rules` or `import_boundary`, and deterministic 4-tier diff-scoped `affected_tests` selection), `CMP-TIERED-CONTEXT-COMPRESSOR` (`context/__init__.py`, `context/resolve.py`, `context/expand.py`, `context/rank.py`, `context/globs.py`, `context/models.py`, `context/render.py`, `context/memories.py`), `CMP-SEMANTIC-EMBEDDING-ENGINE` (`semantic/__init__.py`, `semantic/model.py`, `semantic/remote.py`, `semantic/sync.py`), `CMP-AST-SYMBOL-INDEXER` (`ast/indexer.py`, `ast/preprocess.py`, `ast/lexers.py`, `ast/signatures.py`, `ast/visibility.py`, `ast/imports.py`, `ast/constants.py`, `ast/references.py`, `ast/test_spans.py`, `ast/php.py`, `ast/iac.py`), `CMP-HTTP-TOPOLOGY-LINKER` (`http/ast_http.py`, `http/expr.py`, `http/frameworks.py`, `http/linker.py`), `CMP-AST-DIFF-CLASSIFIER` (`ast_diff.py`, `ast_diff_members.py`, `languages/`), `CMP-RETRIEVAL-EVAL-HARNESS` (`eval_harness.py`, powering read-only `eidos index eval` Git-history Recall@K, MRR, Hit@Budget, and blind-spot component diagnostics), and `CMP-REMOTE-SNAPSHOT-PULL` (`remote/__init__.py`, `remote/config.py`, `remote/selection.py`, `remote/transport.py`, `remote/install.py`, powering verified `eidos index pull` prebuilt remote SQLite snapshot retrieval, cold-start `auto_seed`, and atomic local installation).
* Stores all relational graph data (including `active_entities` and `active_invariants` SQL views), epistemic `edges.provenance` + `file:line` `evidence` (including `git_cochange` terminal 1-hop `co_changed_with` edges), per-call-site `code_couplings`, AST symbol coordinates (`code_symbols`) and call/instantiation/inheritance reference sites (`symbol_references`, powering `eidos index find-references` and import-scoped `repo-map` centrality), inverted file token FTS tables, incremental Git co-change tables (`git_cochange_state`, `git_file_commits`, `git_cochange_pairs`), optional ONNX semantic embeddings, and validation/test/public-surface/Mermaid/memory-freshness caches inside a single self-contained, 100% stateless derived 19-table + 2-view file: `eidos/.cache/index.db` (canonical `SCHEMA_VERSION = "2.29.0"`).
* Surfaces calibrated non-import sibling file hints (`co_changed_files`) inside `eidos context -f` strictly within Stage-0 remaining token headroom (`anchor: 0`, `guardrails: <= 3`, `deep: <= 5`; configurable via `context.cochange` / `EIDOS_COCHANGE_ENABLED` / `--no-cochange`) without ever displacing primary components, contracts, invariants, policies, or anchored memories, while keeping `git_cochange` edges terminal 1-hop leaf-only in `eidos index blast-radius` and strictly excluded from `code_couplings`, `eidos drift`, `RemovalAuditor`, Portal blast-radius, and `eidos delta conflicts`.
* Automatically performs atomic `BEGIN IMMEDIATE` drop-and-rebuild migration on `SCHEMA_VERSION` upgrades—preserving content-addressed `spec_embeddings` across both `eidos index sync --force` and unrelated `SCHEMA_VERSION` upgrades whenever `EMBEDDING_SCHEMA_VERSION` and column schema match (with completeness derived directly from SQL coverage against persisted `entities.embed_sha256`), while rebuilding cleanly on `EMBEDDING_SCHEMA_VERSION` bumps or database corruption.
* The `eidos/.cache/` directory is isolated via `eidos/.gitignore`, keeping Git repositories pristine.

---

## Automatic Initialization & Lazy Synchronization

You never need to remember to run a manual build command before querying.

### 1. Automatic On-Demand Bootstrapping
The first time any command requiring architectural context is invoked (`eidos context`, `eidos index`, `eidos spec list`, or agent skills), Eidos automatically:
1. Creates `eidos/.cache/` if it does not exist.
2. Initializes the 15 SQLite tables (`entities`, `edges`, `code_couplings`, `indexed_files`, `symbol_mappings`, `code_symbols`, `spec_validation_cache`, `test_binding_cache`, `public_surface_cache`, `mermaid_validation_cache`, `memory_freshness_cache`, `spec_embeddings`, `specs_fts`, `file_tokens_fts`, and `metadata`).
3. Indexes all living specifications, AST code symbols (including `http_endpoint` and `http_request` symbols), governed file tokens, and test bindings in ~100ms.

### 2. Zero-Drift Freshness (`_ensure_synced`)
Before answering any query, search, or context extraction request, the index runs a lazy two-tier freshness check (`check_index_dirty()`):
* Compares nanosecond file modification timestamps (`mtime_ns`) against `indexed_files` across `eidos/`, `tests/`, and every container/component's declared `source_path`.
* If `mtime_ns` changed, computes the file's `SHA-256` digest; if the content hash is unchanged, refreshes `mtime_ns` in-place without re-parsing.
* Executes in **<5ms** on clean working trees.
* If any `.md` spec, source file, or test file was edited, added, or deleted (or if a specification ID was renamed in-place), Eidos evicts stale entities by the previous `doc_id` stored in `indexed_files` and incrementally re-indexes only the modified files.

---

## Manual Index Management

While synchronization is completely automatic, developers and CI/CD pipelines can inspect or manage the index directly via the CLI:

### Inspect Index Status & AST Telemetry
View database size, schema version, health, total entities, edges, indexed files, AST parser engine telemetry, symbol breakdown by syntax kind, and test invariant assertions:

```bash
# Rich visual panel and tables:
eidos index status

# Machine-readable JSON output for AI agent tool calling:
eidos index status --json
```

Output:
```text
╭───────────────── Eidos Architectural Knowledge Graph Index ──────────────────╮
│        Database Path:  /path/to/project/eidos/.cache/index.db                │
│       Schema Version:  2.19.0                                                │
│           Cache Size:  5308.0 KB                                             │
│               Status:  SYNCED (Clean) (1.76ms check)                         │
│       Total Entities:  208                                                   │
│          Total Edges:  811                                                   │
│        Indexed Files:  312                                                   │
│           AST Engine:  ast-grep (Native AST)                                 │
│          AST Symbols:  1227 (49 classes, 374 funcs, 361 methods, 59 test     │
│                        bindings)                                             │
│ Invariant Assertions:  113 assertions across 45 invariants                   │
╰──────────────────────────────────────────────────────────────────────────────╯
       Entities by Type        
┏━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━┓
┃ Type                ┃ Count ┃
┡━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━┩
│ delta/mutation      │   108 │
│ invariant           │    45 │
│ product/capability  │     8 │
│ tech/container      │     7 │
│ ...                 │   ... │
└─────────────────────┴───────┘
      AST Code Symbols &      
         Traceability         
┏━━━━━━━━━━━━━━━━━━━━┳━━━━━━━┓
┃ Syntax Kind        ┃ Count ┃
┡━━━━━━━━━━━━━━━━━━━━╇━━━━━━━┩
│ class              │    49 │
│ function           │   374 │
│ method             │   361 │
│ test_binding       │    59 │
│ ...                 │   ... │
└────────────────────┴───────┘
```

### Force Index Rebuild
To force a clean rebuild of the SQLite database and FTS5 search index:

```bash
eidos index sync --force
```

---

## The 3-Tier Architectural Context Model

When AI agents work on software engineering tasks, providing entire specification files consumes excessive context window tokens and dilutes model attention. Eidos introduces a **rank-ordered, token-budgeted 3-tier compression model** enforced across both Markdown and JSON outputs:

| Tier | Flag / Param | Token Budget Ceiling | Typical Size | Content Included | Recommended Use Case |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Tier 1: Anchor** | `--tier anchor` | **`<= 300 tokens`** | ~140 tokens | Owning `CNT-*` / `CMP-*`, container type, runtime, `source_path`, bound domain, direct `CTR-*` signatures, compact 1-line `DEC-*` decision summaries. | Fast, single-file edits, routine bug fixes, syntax changes. |
| **Tier 2: Guardrails** *(Default)* | `--tier guardrails` | **`<= 1,000 tokens`** | ~300–900 tokens | Anchor content + domain capabilities (`CAP-*`), active invariants (`INV-*`) with `test_binding`, governing policies (`POL-*`), and full `DEC-*` rationale + rejected alternatives. | Standard feature development, refactorings, policy verification. |
| **Tier 3: Deep** | `--tier deep` | **`<= 2,500 tokens`** | ~500–1,500 tokens | Guardrails content + C4 Level 3 standalone component details, contract schemas, and downstream dependents. | Complex multi-module features, architecture reviews, SpecDeltas. |

### CLI Usage:

```bash
# Lightweight anchor context
eidos context -c CNT-EIDOS-CORE --tier anchor

# Default guardrails with invariants, policies, and decisions
eidos context -f src/eidos/cli/main.py --tier guardrails

# Deep architectural context including C4 internal building blocks
eidos context -c CNT-EIDOS-CORE --tier deep

# Slice context from a natural-language task prompt
eidos context -t "rate limiting and token expiration" --tier guardrails --json
```

---

## Architectural Search & Blast-Radius Analysis

### Full-Text Architectural Search (BM25)
Quickly discover containers, components, contracts, capabilities, and invariants matching concepts, requirements, or keywords:

```bash
eidos index search "FTS5" --limit 5
```

Output:
```text
              Architectural Search Results for 'FTS5' (4 matches)               
┏━━━━━━━┳━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━┓
┃  Rank ┃ Entity ID      ┃ Type            ┃ Title           ┃ Domain          ┃
┡━━━━━━━╇━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━┩
│ -2.79 │ EXP-2026-002   │ product/explor… │ Embedded Graph  │ —               │
│ -2.78 │ DLT-2026-011   │ delta/mutation  │ Integrate Graph │ —               │
│ -2.21 │ CNT-EIDOS-CORE │ tech/container  │ Core Engine     │ DOM-SPEC-ENGINE │
│ -0.83 │ CTR-EIDOS-CLI  │ tech/contract   │ CLI Contract    │ —               │
└───────┴────────────────┴─────────────────┴─────────────────┴─────────────────┘
```

How lexical retrieval works (`INV-AGENT-TASK-RETRIEVAL-COVERAGE`):

* **Every entity & code symbol is searchable (`DLT-2026-078`, `DLT-2026-106`)**: child invariants (`INV-*`) across capabilities (`CAP-*`), policies (`POL-*`), containers (`CNT-*`), and standalone components (`CMP-*`) get their own `specs_fts` row (rule text, parent title, test binding), embedded `DEC-*` decisions are indexed alongside their owning container or component, and primary AST `code_symbols` (`class`, `function`, `interface`, `struct`, `enum`) are projected directly into `specs_fts.symbols` (while archived SpecDeltas under `eidos/deltas/archive/` are excluded from `specs_fts` to keep search results focused on active architecture and recent changes).
* **Identifier de-compounding & Two-Tier FTS Precision (`DLT-2026-083`)**: `camelCase` / `snake_case` identifiers are split on both index and query sides — `ArchitecturalIndex` is indexed as `architectural index` too, and multi-word queries prioritize high-precision multi-term `AND` conjunction matches before falling back to `OR` expansion.
* **Column-weighted BM25**: Positional weights `(0, 4, 2, 1, 2, 2)` rank `title` (4) > `jtbd_or_rule` / `keywords` / `symbols` (2) > `body_text` (1), with `0` assigned to the `UNINDEXED` `entity_id` placeholder column.
* **Deterministic Architectural Synonym Expansion & Opt-In Hybrid RRF (`DLT-2026-115`)**: Zero-keyword-overlap conceptual queries expand through deterministic architectural synonyms (`expand_architectural_synonyms`) and, when the optional Harrier-OSS-v1-0.6B semantic index (`eidos-ai[semantic]` local ONNX via `eidos index semantic setup`/`sync`, or opt-in self-hosted remote HTTP `POST /v1/embed`) is present, fuse FTS5 BM25 with cosine-gated semantic similarity via Weighted Reciprocal Rank Fusion using the `sts_query` prompt prefix (`"Instruct: Retrieve semantically similar text\nQuery: "`). Exact entity ID pinning and 100% deterministic fallback to FTS5 BM25 (`--no-semantic` or when `spec_embeddings` is empty/incomplete) are preserved (`INV-AGENT-HYBRID-SEMANTIC-FALLBACK`).
* **Slice-scoped candidates, Calibrated Token Budgets & Honest Empty Slices**: `eidos context --task` filters sliceable types (containers, components, contracts, capabilities, policies, invariants, domains, design systems) *inside SQL before `LIMIT`*, so historical SpecDeltas and explorations never consume top-k slots. Direct container hits are prioritized ahead of 1-hop domain/design-system container expansions (`INV-AGENT-TASK-RETRIEVAL-COVERAGE`). Token budgets are enforced using structure-calibrated token estimation (`~3` chars/token for YAML/JSON/code/paths vs `~4` chars/token for prose). If an explicit query matches zero entities, Eidos returns an honest empty slice rather than injecting unrelated alphabetical fallbacks.

### Blast-Radius Impact Analysis & Epistemic Provenance Filtering
Before modifying an interface, container, component, symbol, or file, compute the transitive blast radius using delimiter-anchored, hub-scoped recursive CTE graph traversals (`DLT-2026-114`, `DLT-2026-137`):

```bash
eidos index blast-radius CNT-EIDOS-CORE --depth 2
# Filter edges to observed specs + derived AST/HTTP couplings (excluding inferred ownership):
eidos index blast-radius CNT-EIDOS-CORE --depth 2 --min-confidence derived
# Or pass an AST code symbol, specification path, or source file path directly:
eidos index blast-radius detect_drift --depth 2
eidos index blast-radius src/eidos/vcs/drift.py --depth 2
```

Every edge in `edges` carries an explicit epistemic `provenance` tag governed by precedence upserts (`declared_spec > ast_import > ast_http > ast_symbol > inferred_ownership`) and mapped to 3-tier `confidence` (`observed`, `derived`, `inferred`), alongside a `code_couplings` table preserving every individual `ast_import` and `ast_http` call site. `resolve_blast_radius_targets` resolves canonical entity IDs, `.md` specification paths, source file paths, and AST code symbols (`class`, `function`, `method`, `interface`, `struct`, `enum`, `http_endpoint`, `http_request`), filtering multi-match symbol/path resolutions to `tech/component` (`CMP-*`) seeds at `depth = 0` so ancestor `CNT-*` containers and shared `CTR-*` contracts appear at their true 1-hop distance.

---

## Polyglot AST Code Indexing, Static HTTP Auto-Linking & Code Graph

In addition to living specifications (`eidos/*.md`), Eidos indexes source code and test suites across polyglot projects using structural Abstract Syntax Trees (AST):

* **Unified 17-Language `AstGrepIndexer` (`DLT-2026-096`)**: Powered by core dependency `ast-grep-py` (`SgRoot`), providing unified Tree-sitter AST symbol, import (`extract_imports`), HTTP endpoint/request (`extract_http_endpoints`, `extract_http_requests`), and signature extraction across **17 languages**: **Python (`.py`), TypeScript (`.ts`), TSX (`.tsx`), JavaScript (`.js`), JSX (`.jsx`), Go (`.go`, including `type_spec` and receiver methods), Rust (`.rs`), Java (`.java`), Kotlin (`.kt`, `.kts`), C (`.c`), C++ (`.cpp`, `.h`, `.hpp`), C# (`.cs`), Ruby (`.rb`), PHP (`.php`), Swift (`.swift`), Vue (`.vue`), and Svelte (`.svelte`)**.
* **Static Frontend-to-Backend HTTP Auto-Linking (`ast_http`, `POL-ZERO-AI-CALL-DEPENDENCY`)**: Extracts server `http_endpoint` routes across FastAPI/Flask/Starlette, Express/Fastify/Hono/Koa/NestJS/Next.js App Router, Go, Rust (`axum`, `actix-web`), Spring, and ASP.NET Core, and links non-test (`is_test = 0`) client `http_request` calls (`fetch`, `EventSource`, `axios`, `ky`, Angular `this.http`, Python `requests`/`httpx`) to backend endpoints and `openapi`/`rest_http` `CTR-*` contracts (complementing Eidos's 17-value canonical `tech/contract` parity across `code_interface`, `wsdl`, `avro`, `sql_ddl`, `trpc`, `websocket`, `mcp`, polyglot `cli_args`, OpenAPI 3.1 `webhooks`, and bidirectional `json_schema` `$defs` parity) by normalizing dynamic parameters (`:id`, `{id}`, `<int:id>`, `[id]`, `${expr}`) to `{*}`.
* **Persisted Symbol Coordinates (`code_symbols`) & AST-Derived Dependencies**: Extracts classes, structs, enums, interfaces, functions, and methods with exact `line_start`, `line_end`, decorator-prefixed signatures, and primary owner flags, mapping them directly to C4 Level 2 containers (`CNT-*`) and C4 Level 3 components (`CMP-*`) in `eidos/.cache/index.db` and automatically deriving intra-container `consumes_api` and inter-container `depends_on` edges from source imports.
* **Syntax-Aware Invariant Test Traceability (`POL-INVARIANT-TEST-ENFORCEMENT`)**: Binds capability, policy, container, and component invariants (`INV-*`) to both bare test functions (`tests/test_file.py::test_func`) and class-qualified test methods (`tests/test_file.py::TestClass::test_method`) via `test_binding_cache`.

---

## Token-Budgeted AI Repo Map (`eidos index repo-map`)

AI coding agents struggle with whole-codebase awareness: sending thousands of raw code files exceeds LLM context windows, dilutes attention, and explodes cost.

Eidos provides the **Repo Map Engine** (`eidos index repo-map`), which compiles a high-signal, token-budgeted structural outline of the entire codebase directly from persisted `code_symbols`:

```bash
# Generate structural repo map with default budget (1500 tokens)
eidos index repo-map

# Or customize token budget:
eidos index repo-map --max-tokens 800

# Output as structured JSON:
eidos index repo-map --json
```

### High-Density Compression (~98% Token Reduction)
The repo map summarizes files by their declared classes, methods, and functions without internal implementation boilerplate:

```text
# 🗺️ Structural Code Graph (Repo Map)

`src/eidos/core/index/ast/indexer.py`:
  ├── class CodeSymbol (L122-L148)
  │     ├── def to_dict (L137)
  ├── class BaseAstIndexer (L178-L453)
  │     ├── def extract_symbols (L181)
  │     ├── def extract_test_bindings (L186)
  │     ├── def generate_repo_map (L414)
  ├── class AstGrepIndexer (L479-L1307)
  │     ├── def extract_symbols (L1151)
  │     ├── def extract_test_bindings (L1285)
  ├── def get_ast_indexer (L2003)

`src/eidos/core/index/graph/graph_index.py`:
  ├── class ArchitecturalIndex (L109-L403)
  │     ├── def sync (L171)
  │     ├── def find_symbol (L213)
  │     ├── def get_repo_map (L218)
```

In benchmarks, 50,000+ tokens of raw source code compress into **under 1,000 tokens** (98.18% compression ratio) while retaining full structural navigability for LLM planning.

---

## Fast Symbol Discovery (`eidos index find-symbol`)

Developers and AI agents can query any symbol (class name, function name, API route) to find its exact source location and governing living specification:

```bash
eidos index find-symbol "ArchitecturalIndex"
```

Output:
```text
           Symbol Search Results for 'ArchitecturalIndex' (2 matches)           
┏━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━┓
┃ Symbol             ┃ Kind     ┃ File                       ┃ Spec Entity     ┃
┡━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━┩
│ ArchitecturalIndex │ class    │ src/eidos/core/graph_inde… │ CNT-EIDOS-INDEX │
│ get_architectural… │ function │ src/eidos/core/graph_inde… │ CNT-EIDOS-INDEX │
└────────────────────┴──────────┴────────────────────────────┴─────────────────┘
```

---

## Remote Snapshot Pull, Cold-Start Auto-Seed & Remote HTTP Embedding

For large repositories, ephemeral CI runners, and thin developer workstations without local ONNX weights, Eidos supports zero-extra-dependency remote index bootstrapping and opt-in self-hosted HTTP embedding while preserving `POL-ZERO-AI-CALL-DEPENDENCY` (zero generative LLM SDKs or LLM inference calls, 100% deterministic offline FTS5 BM25 fallback):

### 1. Verified Remote SQLite Snapshot Pull (`eidos index pull`)
`CMP-REMOTE-SNAPSHOT-PULL` (`src/eidos/core/index/remote/`) downloads, verifies, and atomically installs prebuilt `eidos/.cache/index.db` snapshots from a configured remote snapshot server (`CLI flags > EIDOS_INDEX_REMOTE_{URL,REPO_ID} > context.index.*` in `eidos/eidos.yaml`, reading read-only Bearer tokens from `os.environ[token_env]`, default `EIDOS_INDEX_REMOTE_TOKEN`):

* **Conditional Caching & No-Auth Presigned Redirects**: Sends `If-None-Match` (`304 Not Modified` short-circuit unless `--force`) and intercepts `302` presigned object-storage redirects manually—blocking HTTPS-to-HTTP downgrades, credentials, control characters, and redirect loops, stripping `Authorization` and `If-None-Match`, and preserving `X-Eidos-*` verification headers.
* **4-Step Closest Merge-Base Resolution (`404`)**: Resolves local Git context (`HEAD`, default branch, merge-base, first-parent ancestry, shallow status) to pick the closest schema-compatible snapshot (`exact_match` -> `newest_cached_ancestor` -> `oldest_compatible_retained` -> `shallow_clone_fallback`) with `GET /v1/repos` fallback, failing closed with `RemotePullError` if compatible candidates vanish.
* **Streaming Integrity & Atomic Installation**: Verifies streaming wire SHA-256 (`zstd` with clean `gzip` fallback), bounded decompression-bomb limits, uncompressed SHA-256, SQLite magic header, `PRAGMA quick_check`, and `SCHEMA_VERSION` via `storage_conn.py` (`INV-SQLITE-CONNECT-CHOKEPOINT`), cleans up staged WAL/SHM/journal sidecars, closes cached handles via `close_cached_index`, atomically replaces `eidos/.cache/index.db` under advisory lock, and runs incremental local `sync_index` catch-up (unless `--no-sync`).

### 2. Cold-Start Fail-Open Auto-Seed (`context.index.auto_seed` / `EIDOS_INDEX_AUTO_SEED`)
When `context.index.auto_seed: true` (or `EIDOS_INDEX_AUTO_SEED=1`) is enabled alongside `remote_url`, `repo_id`, and a non-empty Bearer token in `os.environ[token_env]`, `ArchitecturalIndex` automatically attempts a single fail-open seed (`pull_remote_index(..., sync_after=False, skip_if_exists=True)`) strictly before SQLite creates an empty `eidos/.cache/index.db`:

* Runs at most once per instance and only on a missing standard `<eidos_dir>/.cache/index.db` (never `:memory:`, custom paths, or existing DBs).
* Emits zero stdout, redacts secrets in logs, and degrades silently to normal local indexing when offline or when the token env var is unset (keeping CI builders 100% local).

### 3. Opt-In Self-Hosted Remote HTTP Embedding (`POST /v1/embed`)
`CMP-SEMANTIC-EMBEDDING-ENGINE` (`src/eidos/core/index/semantic/remote.py`) supports a self-hosted deterministic Harrier HTTP embedding service (`context.semantic.remote_embed_url` / `EIDOS_SEMANTIC_REMOTE_EMBED_URL`, or derived `{context.index.remote_url}/v1/embed`) with zero extra PyPI dependencies:

* **Document Sync Priority (`remote_embed_docs=True`, Fail-Closed)**: When `context.semantic.remote_embed_docs: true` (or `EIDOS_SEMANTIC_REMOTE_EMBED_DOCS=1`) and a remote endpoint are configured, `eidos index semantic sync`, `eidos index sync`, and bounded inline query refresh prioritize remote HTTP `POST /v1/embed` over local ONNX (zero local ONNX weights required; 1–16 texts/request, `<= 16,384` chars/text, `<= 256 KiB` JSON batches, no HTTP 3xx redirects) and fail closed on transport, auth, or response validation errors.
* **Query Encoding (Local-First, Fail-Open)**: Query encoding (`eidos index search`, `eidos context -t`) prioritizes local ONNX when installed and falls back fail-open to remote HTTP `POST /v1/embed` (`is_query: true`) when local ONNX is absent, degrading deterministically to FTS5 BM25 on timeouts, `401`/`403`/`429`/`503`, or network failures.
* **Token Precedence**: Reads the Bearer token from `os.environ[context.index.token_env]` (default `EIDOS_INDEX_REMOTE_TOKEN`). When both `EIDOS_SEMANTIC_REMOTE_EMBED_URL` and `EIDOS_INDEX_REMOTE_TOKEN` are set (e.g., server-side `worker-indexer` overrides), `EIDOS_INDEX_REMOTE_TOKEN` takes precedence over repo `context.index.token_env`.

---

## Python API Usage

The knowledge graph index can also be integrated directly into custom Python tools or automation scripts:

```python
from eidos.core.index.graph.graph_index import get_architectural_index

# Lazily initializes or loads cached index
index = get_architectural_index()

# 1. Tiered context slice (~2ms)
context = index.get_tiered_context_slice(
    component="CNT-EIDOS-CORE",
    tier="guardrails",
)
print(f"Tokens: ~{context.token_estimate}")
print(context.to_markdown())

# 2. BM25 hybrid full-text search
results = index.query_fts("SQLite knowledge graph", limit=5)
for r in results:
    print(f"[{r['type']}] {r['id']}: {r['title']} (Rank: {r['rank']:.2f})")

# 3. Transitive blast-radius analysis
neighbors = index.get_k_hop_neighborhood("CNT-EIDOS-CORE", max_depth=2)
for n in neighbors:
    print(f"Hop {n['depth']}: {n['id']} ({n['type']})")

# 4. AI Repo Map generation
repo_map = index.get_repo_map(max_tokens=1500)
print(repo_map)

# 5. Reverse symbol resolution
symbols = index.find_symbol("AstGrepIndexer", limit=5)
for sym in symbols:
    print(f"{sym['symbol']} ({sym['kind']}) -> {sym['entity_id']} in {sym['file_path']}")
```

