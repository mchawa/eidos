---
type: tech/container
id: CNT-EIDOS-INDEX
title: "Eidos Architectural Knowledge Graph & Retrieval Index"
status: active
container_type: "library"
runtime: "Python 3.12 / SQLite3 / FTS5 / CTE / orjson"
source_path: "src/eidos/core/index"

domain: DOM-SPEC-ENGINE
tier: persistence

contracts:
  provides: []
  consumes: []

decisions:
  - id: DEC-INDEX-SQLITE-WAL
    title: "Use Embedded SQLite WAL + FTS5 Instead of External Vector DB"
    decision: "Store the architectural knowledge graph and lexical index in local SQLite3 with WAL mode and FTS5 BM25."
    rationale: "Guarantees zero external runtime dependencies (Python stdlib), sub-2ms local queries, and 100% deterministic offline operation under POL-ZERO-AI-CALL-DEPENDENCY."
    rejected_alternatives:
      - option: "ChromaDB / LanceDB Vector Store"
        reason_rejected: "Requires embedding model weights or external API calls, violating POL-ZERO-AI-CALL-DEPENDENCY and bloating installation size."
    graduated_from: EXP-2026-002
  - id: DEC-INDEX-FTS-RETRIEVAL-HYGIENE
    title: "Lexical FTS Hygiene & Two-Stage Truncation"
    decision: "Index INV-* nodes in specs_fts, de-compound tokens, use BM25 weights (0, 4, 2, 1, 2, 2), and apply two-stage eviction."
    rationale: "Reaches 94.4% DEV / 92.9% HOLD guardrails recall in <=3.8 ms without vector BLOBs."
    rejected_alternatives:
      - option: "Statistical/vector engine"
        reason_rejected: "Stdlib FTS exceeds >=90% recall without sync staleness."
    graduated_from: EXP-2026-006
  - id: DEC-INDEX-UNIFIED-SPEC-CACHE
    title: "Unified storage.py Cache & FrontmatterModel"
    decision: "Centralize cache DDL (2.14.0) and SpecDocument cache helpers in storage.py with FrontmatterModel."
    rationale: "Eliminates duplicate DDL and triple file parsing across catalog, validator, and sync."
    rejected_alternatives:
      - option: "Per-module caches"
        reason_rejected: "Redundant disk I/O and schema drift."
    graduated_from: DLT-2026-086
  - id: DEC-INDEX-STATELESS-DERIVED-CACHE
    title: "Remove Stateful delta_baselines Table in Favor of Pure Git Baselines"
    decision: "Remove the delta_baselines table from eidos/.cache/index.db and _snapshot_delta_baselines from create_delta, resolving pre-delta modification baselines strictly from Git (vcs.base_commit and commit history via _resolve_git_baseline_sha) alongside declarative expect post-conditions."
    rationale: "Makes eidos/.cache/index.db a 100% stateless, derived cache that can be dropped and rebuilt identically on any machine or CI runner (POL-GIT-SOURCE-OF-TRUTH), eliminates full-catalog file hashing on every eidos delta create, and speeds up multi-mutation eidos delta verify via memoized Git blob resolution."
    rejected_alternatives:
      - option: "Retain delta_baselines in eidos/.cache/index.db as a fallback beside Git baselines"
        reason_rejected: "Preserves non-portable local state in a gitignored cache, requires special-case table retention during schema migrations, and incurs unnecessary full-catalog disk I/O during create_delta."
    graduated_from: DLT-2026-095
  - id: DEC-INDEX-HYBRID-SEMANTIC-RRF
    title: "Two-Tier Lexical + Opt-In Harrier ONNX Hybrid RRF Retrieval"
    decision: "Combine FTS5 BM25 and direct-over-1-hop slice prioritization with an opt-in Harrier ONNX semantic index (CMP-SEMANTIC-EMBEDDING-ENGINE, right-padded sentence_embedding, HARRIER_DOC_MAX_LENGTH=4096, disk-backed pruning of dead GQA present_k_dummy/present_v_dummy outputs, enable_cpu_mem_arena=False, length-sorted dynamic batching, sts_query prefix, spec_embeddings BLOBs, and gated Hybrid RRF k0=20, w_sem=0.50, tau_min=0.50)."
    rationale: "Restores 94.4% DEV and 92.9% HOLD recall in <=3.8ms with zero dependencies, while opt-in Harrier ONNX + gated Hybrid RRF adds +12.5% conceptual slice recall (HOLD_V2) and +4.4% Top-1 unbound test-to-INV-* accuracy with 0.0% DEV/HOLD regression, 100% lossless full-text coverage across all sliceable specs, bounded ~556-585MB sync RSS, and 0.22ms SQLite BLOB + NumPy BLAS scanning."
    rejected_alternatives:
      - option: "Defaulting to onnx/model_fp16.onnx on x86_64 CPUExecutionProvider"
        reason_rejected: "Incurs 572.4ms p50 query emulation overhead under ORT_ENABLE_BASIC or 2,830.8ms session init latency under ORT_ENABLE_ALL on CPUs without AVX-512 FP16."
      - option: "4-bit Quantized ONNX (onnx/model_q4.onnx / model_q4f16.onnx)"
        reason_rejected: "Drops embedding cosine parity against FP32 reference to 0.983595 (min 0.981123), failing the >=0.995 numerical fidelity threshold."
      - option: "Custom Software-Architecture Query Instruction Prefix (Option B)"
        reason_rejected: "Causes instruction distribution shift against Harrier's pre-trained instruction prompts, regressing HOLD slice recall by -7.2% (92.9% -> 85.7%)."
      - option: "Ungated High-Weight Semantic RRF (w_sem >= 1.0) or Mandatory Synchronous Embedding"
        reason_rejected: "Crowds out exact identifier matches under the 1,000-token guardrails budget (-11.1% DEV regression) and adds 452-1,070ms session init overhead per CLI call."
      - option: "Unbounded 32,768-token document encoding with fixed alphabetical batch_size=8 and unpruned GQA present_k/v outputs"
        reason_rejected: "Causes 6.5-42+ GB RAM spikes during eidos index semantic sync by padding 8 items to 2,665-17,326 tokens and retaining 56 dead present_k_dummy/present_v_dummy KV-cache outputs across all 28 layers."
    graduated_from: EXP-2026-009
  - id: DEC-INDEX-CPP-MACRO-NORMALIZATION
    title: "Length-Preserving In-Memory Macro Blanking for C/C++ AST Extraction"
    decision: "Blank C/C++ declaration-site export and calling-convention macros (e.g. *_API, *_EXPORT, *_DLL, and uppercase macro identifiers between class/struct/union/enum and the type identifier) with equal-length ASCII spaces prior to Tree-sitter SgRoot parsing."
    rationale: "Preserves 100% exact 1-based line numbers (line_start, line_end) and byte/column offsets in sub-millisecond time with zero external C++ compiler or header dependencies."
    rejected_alternatives:
      - option: "Invoke external C preprocessor (clang -E / gcc -E) or libclang before indexing"
        reason_rejected: "Requires a host C/C++ toolchain and compile_commands.json include paths, fails when third-party SDK headers (e.g. Vulkan, Slang) are absent in CI, and shifts line numbers by expanding #include directives."
    graduated_from: DLT-2026-119-SUPPORT-EXPORT-52BD
  - id: DEC-INDEX-FLOCK-WAL-AND-PINNED-ONNX
    title: "Enforce Exclusive File-Locked WAL Recovery Without mmap and Pin Immutable SHA-256 Verified ONNX Revisions"
    decision: "Serialize SQLite cache schema initialization and corruption recovery on eidos/.cache/index.db.lock via OS advisory file locks (fcntl.flock / msvcrt), disable PRAGMA mmap_size on multi-writer WAL caches, unlink index.db* sidecars only when SQLITE_CORRUPT / SQLITE_NOTADB is confirmed under an exclusive non-contended lock, use per-thread sqlite3 connections in ArchitecturalIndex, and require immutable HuggingFace commit SHAs plus Content-Length and SHA-256 verification before promoting downloaded Harrier ONNX artifacts."
    rationale: "Unlinking active WAL/SHM sidecars on transient 'database schema has changed' errors severs POSIX shared-memory locks across parallel subagents, portal serve, and background semantic workers while mmap_size = 256MB exposes peer processes to SIGBUS on file truncation. Similarly, unpinned '/resolve/main' downloads without Content-Length or SHA-256 checks permanently cache truncated 600 MB weights on dropped connections."
    rejected_alternatives:
      - option: "Keep PRAGMA mmap_size = 268435456 and unlink index.db on any non-busy DatabaseError"
        reason_rejected: "Causes silent WAL split-brain corruption and potential SIGBUS crashes under multi-agent concurrency."
      - option: "Download Harrier ONNX weights from mutable branch refs ('main') checking only st_size > 0"
        reason_rejected: "Vulnerable to upstream supply-chain mutation and permanently caches partially downloaded .onnx_data files."
    graduated_from: DLT-2026-133-HARDEN-SQLITE-187E
  - id: DEC-INDEX-SERIALIZED-SYNC-AND-CSHARP-NAMESPACES
    title: "Serialize sync_index Under Re-Entrant Advisory Locks, Derive C# Namespace/ProjectReference Edges, and Serialize Foreground Semantic Sync"
    decision: "Wrap sync_index (and non-blocking check_index_dirty mtime updates) in re-entrant OS advisory file locks (index.db.lock) and explicit BEGIN IMMEDIATE transactions with PRAGMA data_version stale-dirty checks, index declared C#/Java/Kotlin namespaces and .csproj ProjectReference links alongside .NET test project detection, and serialize foreground sync_spec_embeddings on semantic_sync.lock with post-lock SHA-256 re-verification (the original auto_semantic=False CLI suppression clause is superseded by DEC-INDEX-QUERY-TIME-SEMANTIC-SYNC, under which sync_index never spawns background ONNX workers)."
    rationale: "Deferred SQLite transactions allow concurrent CLI processes to pass pre-write collision queries before throwing UNIQUE constraint failed on entities.id; file-stem import maps miss C# dotted namespaces and MSBuild ProjectReference links; and foreground semantic sync without lock re-verification races with detached ONNX workers."
    rejected_alternatives:
      - option: "Catch sqlite3.IntegrityError in sync_index and retry the full pass"
        reason_rejected: "Races still corrupt partial edge/FTS state or waste CPU re-parsing instead of preventing concurrent write overlap via advisory locking and BEGIN IMMEDIATE."
      - option: "Derive C# imports solely from folder structure without indexing declared namespaces or .csproj references"
        reason_rejected: "C# namespaces routinely differ from folder hierarchy and C# 10+ implicit/global usings cross assemblies via ProjectReference."
    graduated_from: DLT-2026-138-FIX-SQLITE-SYNC-CONCURRENCY-5FB4
  - id: DEC-INDEX-HTTP-LINKING-AND-PROVENANCE
    title: "Static Polyglot HTTP Client-to-Endpoint Auto-Linking and 3-Tier Epistemic Provenance Tags"
    decision: "Extend SCHEMA_VERSION to 2.20.0 with explicit edges(provenance, evidence) precedence upserts (declared_spec > ast_import > ast_http > ast_symbol > inferred_ownership) and a derived code_couplings table preserving every cross-boundary ast_import and ast_http call site, extract polyglot http_endpoint and http_request AST symbols (excluding test files and synthetic method/repo-map projections), match client calls against server endpoints and OpenAPI/http_json CTR-* contracts, and project 3-tier epistemic certainty (observed, derived, inferred) across k-hop blast-radius (--min-confidence), search/symbol lookups, and guardrails/deep context slices."
    rationale: "Deterministically closes cross-runtime frontend-to-backend visibility blind spots with zero runtime LLM calls (POL-ZERO-AI-CALL-DEPENDENCY), prevents declared_spec edges from masking raw code couplings during import-boundary enforcement, and lets agents filter speculative hops during high-stakes impact analysis."
    rejected_alternatives:
      - option: "Use an LLM or runtime proxy trace to infer frontend-to-backend HTTP dependencies"
        reason_rejected: "Violates POL-ZERO-AI-CALL-DEPENDENCY (zero runtime LLM calls) and requires executing user application servers during static indexing."
      - option: "Count cross-container couplings only on the collapsed edges table without a separate code_couplings table"
        reason_rejected: "Precedence upserts on edges collapse declared_spec CTR-* links over ast_import/ast_http and deduplicate multiple call sites into one row, breaking max_imports ratchet counting."
    graduated_from: DLT-2026-137-ADD-STATIC-FRONTEND-TO-A4CB
  - id: DEC-INDEX-STRICT-FRESHNESS-LOCK-DIAGNOSTICS
    title: "Non-Blocking Opportunistic Cache Persistence with Strict-Freshness Wait and Holder-PID Diagnostics"
    decision: "Make opportunistic cache writes (save_spec_validation_cache, save_test_binding_cache) non-blocking via _advisory_db_lock(..., non_blocking=True) with short SQLite busy timeouts and allow cache loads to fall back directly to live disk parsing when index.db is missing or mid-DDL (allow_ddl=False), while requiring freshness-critical operations (sync_index, dirty evaluate_import_boundaries, DDL) to wait via OS kernel flock on index.db.lock with holder PID metadata and sys.stderr wait notices (and no arbitrary short timeout)."
    rationale: "Skipping contended opportunistic cache persistence has zero staleness impact because callers already hold live disk-parsed results and future runs verify (mtime_ns, sha256), whereas evaluating import_boundaries against an outdated WAL snapshot during an active sync could silently return stale verdicts. Because OS advisory locks (fcntl.flock / msvcrt) are released automatically by the kernel on process exit or crash, waiting cleanly with stderr holder-PID visibility prevents both silent perceived hangs and false timeouts during legitimate large-repo cold syncs."
    rejected_alternatives:
      - option: "Evaluate import_boundaries against a potentially stale committed WAL snapshot when index.db.lock is held"
        reason_rejected: "Allows stale boundary verdicts during concurrent edits and violates strict freshness guarantees."
      - option: "Enforce a short hard lock timeout (e.g. 30s) that fails waiting readers with TimeoutError"
        reason_rejected: "Causes false failures during legitimate >30s cold AST syncs on large brownfield repositories while OS flock already auto-releases on crashed processes."
      - option: "Remove index.db.lock and rely only on SQLite busy_timeout"
        reason_rejected: "Reintroduces multi-process IntegrityError and DDL races in sync_index."
    graduated_from: DLT-2026-141-ELIMINATE-EXCLUSIVE-INDEX-LOCK-53FD
  - id: DEC-INDEX-PERSISTENT-PUBLIC-SURFACE-CACHE
    title: "Persist Public Surface AST Symbol Cache Non-Blockingly in SQLite Index"
    decision: "Add a stateless public_surface_cache SQLite table (SCHEMA_VERSION 2.21.0, 13 tables) keyed by (file_path, mtime_ns, st_size, extractor_version) storing orjson-serialized public and component-scoped AST symbol summaries, batch-hydrated via non-blocking load_public_surface_cache (allow_ddl=False) and opportunistically flushed via save_public_surface_cache (_advisory_db_lock(..., non_blocking=True))."
    rationale: "Eliminates cold per-process AST re-parsing across repeated eidos validate invocations on large polyglot repositories while guaranteeing immediate stat/version invalidation and zero blocking under index.db.lock contention."
    rejected_alternatives:
      - option: "Use blocking exclusive lock writes to persist public_surface_cache"
        reason_rejected: "Reintroduces multi-agent lock stalls during concurrent validation and indexing runs (DEC-INDEX-STRICT-FRESHNESS-LOCK-DIAGNOSTICS)."
      - option: "Cache public surface symbols by file path alone without mtime_ns, st_size, and extractor_version"
        reason_rejected: "Risks serving stale symbol summaries after edits or extractor upgrades."
    graduated_from: DLT-2026-145-PERSIST-PUBLIC-SURFACE-AST-8EFC
  - id: DEC-INDEX-MEMORY-FRESHNESS-AND-SECONDARY-SLICING
    title: "Unified Active-Only Memory FTS Projection, HEAD-Keyed memory_freshness_cache, and Stage 0 Context Pruning"
    decision: "Store all agent/memory (MEM-*) documents in entities with anchors_entity and promoted_to graph edges, project only active non-archived memories into specs_fts (automatically scoping spec_embeddings), cache Git/target freshness verdicts non-blockingly in a stateless 15th table memory_freshness_cache (SCHEMA_VERSION 2.23.0) keyed by (memory_id, head_sha, mem_sha256, checked_at) with merge-base ancestor checks for shallow-clone/squash/rebase safety, and attach memories in CMP-TIERED-CONTEXT-COMPRESSOR (context_memories.py) via a secondary budgeted pass with Stage 0 memory-first pruning."
    rationale: "Avoids linear per-memory git rev-list latency (608 ms at N=100 down to <2 ms warm), prevents archived/promoted memories from polluting search or embeddings, prevents mass false-stale warnings on rebased or shallow repos, and guarantees team memories never evict governing C4 components, contracts, capabilities, or invariants under tight context token budgets."
    rejected_alternatives:
      - option: "Compute live git rev-list --count per memory on every eidos context invocation"
        reason_rejected: "Degrades linearly to >600 ms at N=100 memories, breaking Eidos's sub-10ms context slicing budget."
      - option: "Include agent/memory inside TASK_SLICE_ENTITY_TYPES primary FTS retrieval"
        reason_rejected: "Risks displacing primary architectural entities and invariants in top-k task retrieval slots."
    graduated_from: EXP-2026-012
  - id: DEC-INDEX-PRESERVE-EMBEDDINGS-ON-SCHEMA-MIGRATION
    title: "Preserve Compatible spec_embeddings Atomically Across SCHEMA_VERSION Bumps via Independent EMBEDDING_SCHEMA_VERSION"
    decision: "Track an independent storage.py-only EMBEDDING_SCHEMA_VERSION in metadata['embedding_schema_ver'] (without re-exporting it on ArchitecturalIndex), validate full spec_embeddings column schema (name, type, NOT NULL, PRIMARY KEY) via PRAGMA table_info, execute all schema migrations atomically inside _immediate_write_transaction via per-statement _CACHE_SCHEMA_STATEMENTS (never conn.executescript), stamp embedding_schema_ver non-destructively on current-SCHEMA_VERSION databases when strictly absent, preserve spec_embeddings rows and normalized metadata['semantic_sync_complete'] across unrelated SCHEMA_VERSION migrations when embedding_schema_ver and schema match, and fail closed (dropping spec_embeddings and clearing semantic_sync_complete) on EMBEDDING_SCHEMA_VERSION mismatch, incompatible schema, unversioned partial-table or legacy migrations, or DB corruption. Bump EMBEDDING_SCHEMA_VERSION whenever spec_embeddings DDL, HARRIER_MODEL_ID, HARRIER_HF_REVISION, HARRIER_EMBEDDING_DIM, HARRIER_DOC_MAX_LENGTH, HARRIER_STS_INSTRUCTION, normalization/dtype, or breaking specs_fts text projection changes. (The metadata['semantic_sync_complete'] preservation clause is superseded by DEC-INDEX-FOREGROUND-AND-INLINE-SEMANTIC-SYNC.)"
    rationale: "Avoids wiping 90-220s of precomputed Harrier ONNX embeddings whenever unrelated SQLite cache tables are added (e.g. 2.21.0-2.23.0), eliminates non-transactional executescript crash and WAL-concurrency hazards, preserves INV-SEMANTIC-COMPLETE-RRF-GATE across migrations, and keeps storage.py decoupled from semantic.py."
    rejected_alternatives:
      - option: "Skip DROP TABLE spec_embeddings unconditionally on every SCHEMA_VERSION bump without an independent format version or column check"
        reason_rejected: "Loses metadata['semantic_sync_complete'] = '0' on interrupted syncs (breaking INV-SEMANTIC-COMPLETE-RRF-GATE), risks column/PK drift breaking INSERT OR REPLACE, and silently mixes vector spaces across model/prompt/truncation changes."
      - option: "Split spec_embeddings into a separate SQLite database file (eidos/.cache/embeddings.db)"
        reason_rejected: "Introduces a second WAL/advisory-lock lifecycle and prevents single-connection SQL JOINs against entities/specs_fts and atomic orphan pruning without ATTACH DATABASE overhead."
      - option: "Continue dropping spec_embeddings on every SCHEMA_VERSION bump"
        reason_rejected: "Forces 90-220s CPU re-embedding on every minor Eidos upgrade adding unrelated validation or freshness caches."
    graduated_from: DLT-2026-179-PRESERVE-SPEC-3056
  - id: DEC-INDEX-QUERY-TIME-SEMANTIC-SYNC
    title: "Consolidate Automatic Semantic Embedding Sync at Query-Time Boundary and Keep sync_index Strictly Structural"
    decision: "Keep sync_index and ArchitecturalIndex.sync strictly structural/AST/FTS5 (plus synchronous orphan spec_embeddings pruning) with zero background ONNX worker spawning and no auto_semantic parameter. Consolidate semantic embedding synchronization into two explicit boundaries: (1) explicit foreground CLI sync ('eidos index sync' / 'eidos index semantic sync') under semantic_sync.lock, and (2) query-time lazy sync inside execute_fts_query (use_semantic=True, query_embedding=None, eidos_dir!=None), which refreshes 1-10 stale specs inline synchronously when is_semantic_index_complete(conn) is True (explicit use_semantic=True overrides context.semantic.enabled: false for inline refresh, matching '--semantic' CLI override precedence) and spawns a lock-deduplicated detached background worker (_spawn_detached_semantic_worker -> _run_detached_semantic_worker) when >10 specs are stale or the index is incomplete (gated on context.semantic.enabled, PRAGMA query_only=OFF, and falling back deterministically to FTS5 BM25 on incomplete indexes). Supersedes the auto_semantic=False suppression clause of DEC-INDEX-SERIALIZED-SYNC-AND-CSHARP-NAMESPACES. (The detached background worker clause is superseded by DEC-INDEX-FOREGROUND-AND-INLINE-SEMANTIC-SYNC.)"
    rationale: "Only semantic text queries consume spec_embeddings. Spawning background ONNX workers inside sync_index forced five production callers and eleven test suites to scatter auto_semantic=False suppression flags, produced inconsistent drift behavior on spec-only vs code+spec edits, and burned CPU on edited specs never queried semantically. Query-time inline refresh (1-10 specs) reuses the already-loading Harrier session with zero extra init cost, while background catch-up handles large (>10) pulls or interrupted runs without blocking queries."
    rejected_alternatives:
      - option: "Retain dual sync_index + query-time semantic triggers with auto_semantic=False suppression across callers"
        reason_rejected: "Spreads opt-out plumbing across unrelated containers, creates inconsistent drift/validate side effects, and duplicates trigger paths."
      - option: "Trigger background semantic workers exclusively from sync_index without query-time self-healing"
        reason_rejected: "Fails to recover after interrupted workers or --no-semantic runs until another spec is edited and wastes CPU on unqueried specs."
      - option: "Remove detached background catch-up workers altogether and require manual CLI sync when >10 specs change"
        reason_rejected: "Forces manual 'eidos index semantic sync' intervention after every >10-spec git pull or branch switch."
    graduated_from: DLT-2026-187-DECOUPLE-STRUCTURAL-3B4A
  - id: DEC-INDEX-PHP-STATIC-SEMANTICS
    title: "Modular Static PHP AST, Declarative Composer Resolution, and Enabled-Only Test Traceability"
    decision: "Isolate PHP-specific Tree-sitter extraction in ast_php.py (under CMP-AST-SYMBOL-INDEXER, backed by ast-grep-py>=0.51.2) for namespace-qualified PHP 7.4-8.5 declarations, normalized declaration-level API fingerprints, resolved imports/literal includes, and enabled/unique PHPUnit/Pest test discovery; integrate repository-contained declarative composer.json autoload resolution into code_graph.py emitting standard code_couplings and ast_import edges, bump SCHEMA_VERSION to 2.24.0 (preserving spec_embeddings), and support :: member lookup in fts_query.py and storage.py."
    rationale: "Provides dependable static navigation, dependency edges, Public Surface parity, structural drift, and invariant traceability for PHP without executing untrusted PHP/Composer code or cluttering generic polyglot indexer code."
    rejected_alternatives:
      - option: "Invoke PHP or Composer subprocesses for autoload and symbol reflection"
        reason_rejected: "Executes untrusted project code, requires a local PHP runtime, and violates POL-ZERO-AI-CALL-DEPENDENCY offline determinism."
      - option: "Inline 500+ lines of PHP-specific logic into ast_indexer.py and sync.py"
        reason_rejected: "Violates DEC-ARCH-MODULAR-COMPONENT-COHESION and bypasses code_graph.py code_couplings and upsert_edge provenance pipelines."
    graduated_from: DLT-2026-188-COMPREHENSIVE-STATIC-6B7C
  - id: DEC-INDEX-GIT-COCHANGE-COUPLING
    title: "Incremental Git Co-Change Coupling with Direct .git/HEAD Short-Circuit and Terminal 1-Hop Leaf Isolation"
    decision: "Persist deterministic, recency-weighted Git co-change statistics in three stateless SQLite cache tables (git_cochange_state, git_file_commits, git_cochange_pairs; SCHEMA_VERSION 2.25.0, 18 managed tables preserving spec_embeddings) synced incrementally via zero-subprocess .git/HEAD + linked-worktree commondir + find_git_root ref resolution (< 1 ms clean-HEAD skip, HEAD-advance dirty check in check_index_dirty) with monorepo path scoping, K=30 commit cap, 90d exponential decay, and singleton pruning on full rebuilds; project deduplicated component-level co_changed_with edges via _CodeOwnershipResolver under the lowest inferred provenance tier (git_cochange, rank 0) with terminal 1-hop leaf blast-radius traversal (gw.walk_prov != 'git_cochange' AND (e.provenance != 'git_cochange' OR gw.depth = 0)) and strict isolation from code_couplings, eidos drift, RemovalAuditor (execute_incoming_references), PortalGenerator, and detect_delta_conflicts."
    rationale: "EXP-2026-014 walk-forward backtests across 386 commits proved calibrated co-change achieves Precision@5 = 0.519 on non-edge cross-component predictions (+17.8% relative recall lift) and Precision@5 = 0.570-0.579 on non-import cross-layer file pairs (e.g. backend JSON <-> frontend TS, CLI <-> docs) in 57 ms cold, 2.1 ms incremental, and 0.023 ms clean-HEAD skip, while terminal 1-hop leaf semantics eliminate 100% of depth-2 EXP-*/DOM-* bridge hairballs."
    rejected_alternatives:
      - option: "Invoke git rev-parse HEAD subprocess on every warm dirty check"
        reason_rejected: "Measured p95 = 1.365 ms in EXP-2026-014 Spike 2, intermittently violating Eidos's < 1 ms clean-HEAD overhead budget compared to 0.023 ms direct .git/HEAD resolution."
      - option: "Insert co-change pairs into code_couplings or surface statistical co-change warnings in eidos drift"
        reason_rejected: "Pollutes deterministic import-boundary ratchet checks (CMP-ARCHITECTURE-BOUNDARY-VALIDATOR) and introduces heuristic noise into deterministic drift gates."
      - option: "Allow unrestricted k-hop traversal across git_cochange edges in execute_k_hop_traversal"
        reason_rejected: "Causes depth-2 transitive bridges into unrelated EXP-* and DOM-* neighborhoods (EXP-2026-014 Spike 3)."
    graduated_from: EXP-2026-014
  - id: DEC-INDEX-GIT-REPLAY-RETRIEVAL-EVAL
    title: "Read-Only Git-History Commit Replay as an Upper-Bound Retrieval Vocabulary-Alignment Diagnostic"
    decision: "Implement deterministic retrieval self-evaluation (`eidos index eval`) in standalone CMP-RETRIEVAL-EVAL-HARNESS (`eval_harness.py`) by replaying recent local non-merge Git commit subjects against the current synced SQLite index over an isolated `PRAGMA query_only = ON` connection (suppressing background semantic worker spawns via `eidos_dir=None`, suppressing `memory_freshness_cache` writes via `persist_memory_freshness=False`, excluding `delta/mutation`, `agent/memory`, and `product/exploration` from FTS search scoring, and encoding each commit query once when `--compare-semantic` is enabled)."
    rationale: "Provides every Eidos repository an instant, zero-AI-call (`POL-ZERO-AI-CALL-DEPENDENCY`) Recall@K, MRR, Hit@Budget, and blind-spot component scorecard in seconds without maintaining synthetic golden datasets; explicitly framing single-index replay as an upper-bound vocabulary-alignment diagnostic avoids overclaiming leak-free pre-commit forecasting while strictly guaranteeing zero `index.db` or working-tree mutations during replay."
    rejected_alternatives:
      - option: "Require external LLM judges or manually curated golden Q&A datasets per repository"
        reason_rejected: "Violates POL-ZERO-AI-CALL-DEPENDENCY and imposes unsustainable maintenance overhead on adopting teams."
      - option: "Re-checkout and re-index every historical Git commit tree before scoring each commit"
        reason_rejected: "Requires 100x full Git checkouts and SQLite rebuilds (minutes per run) and risks mutating the developer working tree."
    graduated_from: DLT-2026-193-ADD-DETERMINISTIC-4F6F
  - id: DEC-INDEX-SYMBOL-REFERENCE-GRAPH
    title: "Lightweight Polyglot AST Symbol Reference Graph Without LSP Daemons"
    decision: "Persist AST-extracted call, instantiation, and inheritance/type reference sites across all 17 supported languages in a new `symbol_references` SQLite table (`SCHEMA_VERSION` 2.26.0, 19 managed tables preserving `spec_embeddings` across migration), filtering `<3`-char names and ubiquitous language builtins with a deterministic per-file cap (`max_refs_per_file = 500`), registering `ast_reference: 'derived'` strictly in `PROVENANCE_TO_CONFIDENCE` without altering `edges` provenance precedence sets, powering `eidos index find-references`, import-scoped `log1p`-weighted `repo-map` centrality, and higher-precision `untouched_consumers` without dropping module constants or bare callbacks."
    rationale: "Replaces noisy grep fan-out for caller discovery with exact sub-millisecond `file:line` call sites and owning `CMP-*` entities while staying 100% deterministic, offline, and free of per-language LSP daemons or heavy type-checker processes."
    rejected_alternatives:
      - option: "Embed or spawn language-specific LSP servers (pyright, tsserver, gopls, rust-analyzer)"
        reason_rejected: "Introduces multi-second startup latency, runtime toolchain dependencies, and daemon lifecycle complexity incompatible with Eidos's zero-dependency local CLI design."
      - option: "Index every identifier token in the AST without builtin filtering or per-file caps"
        reason_rejected: "Bloats `index.db` 5-10x with noisy builtins (`len`, `str`, `get`, `map`) and degrades cold sync performance."
    graduated_from: DLT-2026-194-ADD-POLYGLOT-19C9
  - id: DEC-INDEX-SHADOW-BOUNDARY-ADVISORY-ONLY
    title: "Advisory-Only Governance Hotspots and Bidirectional Code-Only Shadow Boundary Violations"
    decision: "Compute deterministic 0..100 component governance risk hotspots (`compute_architectural_hotspots`: 35% normalized `git_file_commits` churn + 30% normalized `code_couplings` distinct fan-in plus import-scoped `log1p(symbol_references)` weight + 20% effective `INV-*` coverage gap `1 / (1 + invariant_count)` counting direct `CMP-*` invariants plus `CAP-*` invariants bound via `implements` or test-file imports + 15% normalized `ratchet_baseline` debt) and bidirectional code-only Shadow Boundary Violations (`detect_shadow_boundary_violations`: flagging unordered `_CODE_EXTS` container pairs strictly when BOTH `A -> B` and `B -> A` are forbidden across `ARCH-*.import_boundaries.tier_rules.{deny,allow}` or `CNT-*.import_boundary.{deny,allow}`, excluding pairs with static `ast_import`/`ast_http` couplings or `ratchet_baseline` entries) inside `CMP-GRAPH-TRAVERSAL-ENGINE` (`hotspots.py` + `traversal.py`), surfacing them exclusively as strictly non-blocking advisory outputs in `eidos index health` and Portal `governance_health` (refining `DEC-INDEX-GIT-COCHANGE-COUPLING` so top-level `portal_data['edges']` remains 100% free of `git_cochange` edges) while never failing `eidos drift` or `eidos validate`."
    rationale: "Requiring bidirectional isolation (`A -> B` AND `B -> A` forbidden) over governed `_CODE_EXTS` files eliminates false positives on legal vertical co-evolution (e.g., `presentation <-> core`) and documentation containers, while counting capability-exercised invariants prevents unfair penalties on capability-governed components and keeping signals strictly advisory preserves deterministic CI gates."
    rejected_alternatives:
      - option: "Flag one-way forbidden container pairs (only `B -> A` forbidden while `A -> B` is legal) as shadow boundary violations"
        reason_rejected: "Triggers chronic false positives whenever presentation/CLI layers legitimately co-evolve alongside core domain modules they depend on."
      - option: "Gate `eidos drift` or `eidos validate` exit codes on hotspot risk scores or shadow boundary co-change counts"
        reason_rejected: "Introduces statistical Git-history heuristics into deterministic CI compliance gates."
    graduated_from: DLT-2026-195-ADD-ARCHITECTURAL-84C8
  - id: DEC-INDEX-AFFECTED-TEST-SELECTION-BOUNDARY
    title: "Static 4-Tier Diff-Scoped Affected Test Selection Free of VCS Imports and Test-Runner Execution"
    decision: "Implement deterministic diff-scoped affected test selection in `src/eidos/core/index/affected_tests.py` (under `CMP-GRAPH-TRAVERSAL-ENGINE`, exposed on `ArchitecturalIndex.get_affected_tests` and `eidos index affected-tests`) strictly free of `eidos.vcs.*` imports so `CNT-EIDOS-INDEX` maintains acyclic container boundaries with `CNT-EIDOS-VCS`, ranking targets across four provenance tiers (`direct_invariant` via owning `CMP-*`/`CNT-*` and directly linked `CAP-*`/`POL-*`, `ast_test_consumer` over `code_symbols WHERE kind='import' AND is_test=1` plus scoped `symbol_references WHERE is_test=1`, `downstream_invariant` over 1-hop `min_confidence='derived'` downstream dependents, and 2-step `git_cochange_sibling_tests` over `query_cochanged_files` production siblings mapped to their direct `INV-*` bindings and reverse-importing test files) and formatting runner-ready invocations (`json`, `paths`, `pytest`, `vitest`, `go`) while surfacing strictly non-blocking advisory `affected_tests` in `eidos drift` without ever executing project test runners."
    rationale: "Keeping `affected_tests.py` strictly inside `CNT-EIDOS-INDEX` prevents circular container dependencies with `CNT-EIDOS-VCS` (Git diff resolution lives in `eidos.cli` and `eidos.vcs.drift`), the 2-step co-change bridge reuses `cochange.py` without polluting `git_cochange_pairs` with test files, and staying strictly static preserves `DEC-POL-STATIC-TRACEABILITY-BOUNDARY`."
    rejected_alternatives:
      - option: "Invoke pytest/vitest/go test subprocesses or ingest JUnit/CTRF test execution reports inside Eidos"
        reason_rejected: "Violates DEC-POL-STATIC-TRACEABILITY-BOUNDARY, couples Eidos to language-specific test runners and report schemas, and introduces slow, non-deterministic execution side effects."
      - option: "Import eidos.vcs.diff.get_git_diff_files inside src/eidos/core/index/affected_tests.py"
        reason_rejected: "Creates a forbidden circular dependency between CNT-EIDOS-INDEX (tier: persistence) and CNT-EIDOS-VCS (tier: service)."
    graduated_from: DLT-2026-196-ADD-DIFF-3702
  - id: DEC-INDEX-FOREGROUND-AND-INLINE-SEMANTIC-SYNC
    title: "Simplify Semantic Sync to Foreground CLI + Configurable Inline Query Refresh with Data-Derived Completeness"
    decision: "Remove detached background semantic catch-up workers, cross-platform parent-to-child lock handoff, PID liveness probes, stderr log file truncation, global callback/suppression state, and the mutable semantic sync completion flag. Persist spec-only embed_sha256 digests on entities (SCHEMA_VERSION 2.27.0 while keeping EMBEDDING_SCHEMA_VERSION='1' so warm spec_embeddings survive migration intact), derive is_semantic_index_complete(conn, *, model_id=None) purely from SQL coverage decoupled from max_inline_refresh (covered == total, or missing <= 10 and covered / total >= 0.85), expose context.semantic.max_inline_refresh (default 10, minimum 0, env EIDOS_SEMANTIC_MAX_INLINE_REFRESH) in eidos/eidos.yaml strictly to bound synchronous query-time inline refresh when use_semantic=True, keep _semantic_sync_lock solely around ONNX encoding (with Windows LK_NBLCK retry loop for blocking waits), and wrap each short SQLite batch upsert/prune in _advisory_db_lock + _immediate_write_transaction. Supersedes the detached-worker clause of DEC-INDEX-QUERY-TIME-SEMANTIC-SYNC and the completion-flag preservation clause of DEC-INDEX-PRESERVE-EMBEDDINGS-ON-SCHEMA-MIGRATION."
    rationale: "Detached background worker spawning from read queries introduced ~400 LOC of fragile OS-specific lock handoff, Windows trampoline PID mismatch, recycled-PID lock poisoning, WinError 32 log unlink races, and PYTEST_CURRENT_TEST production guards; flipping a global completion flag to '0' before encoding 1 edited spec poisoned concurrent readers and Ctrl+C runs; bare deferred SQLite commits risked SQLITE_BUSY races against sync_index; and full-corpus Python SHA-256 hashing repeated work on every status/query/sync call. Persisting embed_sha256 during structural sync and decoupling data-derived completeness from max_inline_refresh makes semantic synchronization deterministic, fast (<0.1 ms staleness check), and consistent across index search, index status, index eval, and memory audit."
    rejected_alternatives:
      - option: "Retain detached background workers with child-self-locking python -m worker and atomic error sidecar file"
        reason_rejected: "Still spawns detached processes from read queries, requires process-lifecycle/reaper handling and background error reporting across CLI/doctor, and adds operational complexity when configurable inline refresh plus explicit 'eidos index sync' / 'eidos index semantic sync' already covers both daily edits and large pulls deterministically."
      - option: "Couple is_semantic_index_complete missing-gap tolerance to context.semantic.max_inline_refresh"
        reason_rejected: "Setting max_inline_refresh: 0 would disable Hybrid RRF across an entire 100-spec repository after 1 new spec is added and would diverge from eval_harness.py and memory/overlaps.py."
      - option: "Keep a mutable metadata completion flag alongside SQL coverage checks"
        reason_rejected: "A global mutable flag is poisoned by Ctrl+C or concurrent 1-spec updates and can falsely mark stale snapshots complete if specs change mid-sync."
    graduated_from: DLT-2026-230-SIMPLIFY-SEMANTIC-EMBEDDING-SYNC-3E77
  - id: DEC-INDEX-REMOTE-SNAPSHOT-AND-EMBED
    title: "Opt-In Stdlib Remote Index Snapshot Warm-Start, Content-Hash Public Surface Cache, and Shared Harrier Embed Worker"
    decision: "Add stdlib-only CMP-REMOTE-INDEX-CLIENT (src/eidos/core/index/remote.py) for SHA-256-verified zstd/gzip remote snapshot pulls (`eidos index pull`) and fail-open cold auto-seeding (`context.index.{remote_url, repo_id, auto_seed}`), bump SQLite SCHEMA_VERSION to 2.28.0 (preserving EMBEDDING_SCHEMA_VERSION='1' and adding sha256 to public_surface_cache so fresh clones reuse AST summaries across checkout mtimes), add --model-dir / EIDOS_SEMANTIC_MODEL_DIR override plus persistent stdio `eidos index embed-worker` (semantic/worker.py), and support opt-in self-hosted remote `POST /v1/embed` encoding (`context.semantic.{remote_embed_url, remote_embed_docs}`, semantic/remote.py) with 100% deterministic fallback to local indexing and FTS5 BM25."
    rationale: "Eliminates repeated cold AST/FTS5/embedding builds and 716 MB per-sandbox ONNX weight downloads on fresh developer checkouts and ephemeral workers while keeping zero third-party HTTP dependencies, zero tokens persisted in eidos.yaml, and full offline determinism under POL-ZERO-AI-CALL-DEPENDENCY."
    rejected_alternatives:
      - option: "Add httpx or requests as a core runtime dependency for remote snapshot and embedding HTTP calls"
        reason_rejected: "Expands core runtime supply-chain surface unnecessarily when stdlib urllib.request (already used by DEC-CLI-DOCTOR-UPDATE-CHECK) covers HTTP(S), redirects, streaming, and Bearer auth with zero new dependencies."
      - option: "Require remote servers to import onnxruntime/tokenizers directly or download Harrier weights inside every repository cache"
        reason_rejected: "Duplicates 716 MB weight caches per repository and forces ML dependencies into thin server environments instead of isolating ONNX inference behind a single persistent `eidos index embed-worker --model-dir <PATH>` subprocess."
    graduated_from: DLT-2026-244-SUPPORT-REMOTE-E18E
---
# Container: Architectural Knowledge Graph & Retrieval Index (C4 Level 2 Container)

## Architectural Boundary
This container represents the embedded relational, lexical, and optional semantic indexing engine under `src/eidos/core/index/`, organized into six component-aligned Python subpackages (`DEC-ARCH-COMPONENT-SUBPACKAGES`) alongside three single-file components. `ArchitecturalIndex` in `graph/graph_index.py` acts as a thin facade delegating to 11 disjoint C4 Level 3 components (`DEC-ARCH-MODULAR-COMPONENT-COHESION`): `CMP-GRAPH-STORAGE` (`graph/storage.py`, `graph/graph_index.py`), `CMP-REMOTE-INDEX-CLIENT` (`remote.py`), `CMP-INCREMENTAL-SYNC-ENGINE` (`sync/__init__.py`, `sync/dirty.py`, `sync/code_graph.py`, `sync/spec_edges.py`, `sync/cochange.py`), `CMP-FTS-QUERY-ENGINE` (`graph/fts_query.py`), `CMP-GRAPH-TRAVERSAL-ENGINE` (`graph/traversal.py`, `graph/hotspots.py`, `graph/affected_tests.py`), `CMP-TIERED-CONTEXT-COMPRESSOR` (`context/__init__.py`, `context/globs.py`, `context/models.py`, `context/memories.py`), `CMP-SEMANTIC-EMBEDDING-ENGINE` (`semantic/__init__.py`, `semantic/model.py`, `semantic/sync.py`, `semantic/remote.py`, `semantic/worker.py`), `CMP-AST-SYMBOL-INDEXER` (`ast/indexer.py`, `ast/preprocess.py`, `ast/lexers.py`, `ast/signatures.py`, `ast/visibility.py`, `ast/imports.py`, `ast/constants.py`, `ast/references.py`, `ast/test_spans.py`, `ast/php.py`), `CMP-HTTP-TOPOLOGY-LINKER` (`http/ast_http.py`, `http/expr.py`, `http/frameworks.py`, `http/linker.py`), `CMP-AST-DIFF-CLASSIFIER` (`ast_diff.py`), and `CMP-RETRIEVAL-EVAL-HARNESS` (`eval_harness.py`). It persists and manages the local SQLite knowledge graph (`eidos/.cache/index.db`) via per-thread `threading.local()` connections, re-entrant advisory lockfile coordination (`index.db.lock`), and `BEGIN IMMEDIATE` write transactions (`DEC-INDEX-SERIALIZED-SYNC-AND-CSHARP-NAMESPACES`), providing sub-millisecond catalog lookups, optional fail-open remote snapshot seeding, incremental zero-drift synchronization, AST/namespace/ProjectReference and static client-to-endpoint HTTP (`ast_http`) dependency graphs, explicit epistemic `provenance` and 3-tier certainty (`observed`, `derived`, `inferred`), FTS5 BM25 + optional local or remote Harrier Hybrid RRF search, recursive CTE blast-radius traversal, and tiered context slicing for AI coding agents and CLI commands.

## Internal Structure & Key Mechanisms
- **Embedded SQLite WAL + FTS5 Knowledge Graph (`DEC-INDEX-SQLITE-WAL`, `DEC-INDEX-FLOCK-WAL-AND-PINNED-ONNX`, `DEC-INDEX-HTTP-LINKING-AND-PROVENANCE`, `DEC-INDEX-PERSISTENT-PUBLIC-SURFACE-CACHE`, `DEC-INDEX-MEMORY-FRESHNESS-AND-SECONDARY-SLICING`, `DEC-INDEX-PRESERVE-EMBEDDINGS-ON-SCHEMA-MIGRATION`, `DEC-INDEX-FOREGROUND-AND-INLINE-SEMANTIC-SYNC`, `DEC-INDEX-PHP-STATIC-SEMANTICS`, `DEC-INDEX-GIT-COCHANGE-COUPLING`, `DEC-INDEX-SYMBOL-REFERENCE-GRAPH`, `DEC-INDEX-REMOTE-SNAPSHOT-AND-EMBED`)**: Persists living specification entities (`entities`, including `agent/memory` `MEM-*` and spec-only `embed_sha256` digests), typed directed relationships (`edges` with `provenance`, `file:line` `evidence`, `anchors_entity`, `promoted_to`, and `co_changed_with` under `git_cochange`), per-call-site cross-boundary couplings (`code_couplings`), governed file digests (`indexed_files`), ownership rules (`symbol_mappings`), polyglot AST symbols (`code_symbols`, including `http_endpoint`, `http_request`, class `method` entries, and `is_test = 1` automated test symbols), AST symbol reference sites (`symbol_references` for calls, instantiations, and inheritance), weighted lexical search (`specs_fts`), inverted token index (`file_tokens_fts`), validation/test/public-surface/Mermaid/memory-freshness caches (`spec_validation_cache`, `test_binding_cache`, `public_surface_cache` including `sha256` content digests for snapshot warm-start across fresh clone mtimes, `mermaid_validation_cache`, `memory_freshness_cache`), incremental Git co-change statistics (`git_cochange_state`, `git_file_commits`, `git_cochange_pairs`), and content-addressed dense embeddings (`spec_embeddings`) in a 19-table local SQLite WAL database (`SCHEMA_VERSION` `2.28.0`, independent `EMBEDDING_SCHEMA_VERSION` `"1"`) without `PRAGMA mmap_size`.
- **Incremental Synchronization, Static HTTP Auto-Linking & Polyglot AST Extraction (`DEC-INDEX-CPP-MACRO-NORMALIZATION`, `DEC-INDEX-HTTP-LINKING-AND-PROVENANCE`)**: Performs single-pass `os.scandir` mtime and SHA-256 dirty checks (debounced via `_last_synced_check`) across `eidos/`, governed `source_path` trees, and test suites, extracting polyglot symbols, interface/trait member signatures, overload-disambiguated symbol keys, Rust/C# trait/interface public items, server HTTP routes (`http_endpoint`), client HTTP calls (`http_request`, matched non-test-only against endpoints and OpenAPI/`rest_http` `CTR-*` contracts as `ast_http` edges), and cross-file imports across 17 languages via `ast-grep-py` (`SgRoot`).
- **Two-Tier Retrieval, Remote Snapshot Warm-Start & Shared Harrier Embeddings (`DEC-INDEX-FTS-RETRIEVAL-HYGIENE`, `DEC-INDEX-HYBRID-SEMANTIC-RRF`, `DEC-INDEX-FLOCK-WAL-AND-PINNED-ONNX`, `DEC-INDEX-FOREGROUND-AND-INLINE-SEMANTIC-SYNC`, `DEC-INDEX-GIT-REPLAY-RETRIEVAL-EVAL`, `DEC-INDEX-SHADOW-BOUNDARY-ADVISORY-ONLY`, `DEC-INDEX-REMOTE-SNAPSHOT-AND-EMBED`)**: Combines column-weighted FTS5 BM25 ranking, `{a,b}` brace-glob file resolution, optional remote snapshot pull/cold-seeding (`CMP-REMOTE-INDEX-CLIENT`), and optional gated Harrier-OSS-v1-0.6B ONNX Hybrid RRF (supporting local ONNX with `--model-dir` / `EIDOS_SEMANTIC_MODEL_DIR`, persistent stdio `eidos index embed-worker`, and optional user-configured `remote_embed_url` / `remote_embed_docs` over HTTP with deterministic BM25 fallback) with calibrated token-budget compression (`anchor` <=300, `guardrails` <=1000, `deep` <=2500 tokens), read-only Git-history commit replay evaluation (`CMP-RETRIEVAL-EVAL-HARNESS`), and strictly advisory `hotspots` + bidirectional `shadow_boundary_violations` analytics (`hotspots.py`) plus 4-tier diff-scoped affected test selection (`affected_tests.py`, `DEC-INDEX-AFFECTED-TEST-SELECTION-BOUNDARY`) in `CMP-GRAPH-TRAVERSAL-ENGINE`.

## Quality Attributes & Operational Policies
- **Sub-10ms Query & Sync Latency & Strict-Freshness Lock Diagnostics (`INV-AGENT-GRAPH-INDEX-FRESHNESS`, `INV-INDEX-FRESHNESS-AND-LOCK-DIAGNOSTICS`)**: Warm dirty checks and incremental single-file syncs complete in <5ms; recursive CTE blast-radius, FTS5 queries, and `spec_embeddings` BLAS cosine scans (`0.22ms`) execute in sub-millisecond to <4ms latency. Opportunistic cache reads/writes never stall on `index.db.lock`, while freshness-critical waits emit `sys.stderr` holder-PID notices before waiting cleanly for the active writer to commit.
- **Stateless Derived Cache & Atomic Embedding-Preserving Migrations (`DEC-INDEX-STATELESS-DERIVED-CACHE`, `DEC-INDEX-PRESERVE-EMBEDDINGS-ON-SCHEMA-MIGRATION`, `DEC-INDEX-FOREGROUND-AND-INLINE-SEMANTIC-SYNC`, `POL-GIT-SOURCE-OF-TRUTH`)**: `eidos/.cache/index.db` contains zero unrecoverable state and executes drop-and-rebuild migrations atomically inside `BEGIN IMMEDIATE` whenever `SCHEMA_VERSION` changes, preserving compatible `spec_embeddings` rows whenever `EMBEDDING_SCHEMA_VERSION` and column schema match (with completeness derived purely from SQL coverage) while still dropping them on `EMBEDDING_SCHEMA_VERSION` bumps, incompatible schemas, unversioned partial-table or legacy migrations, or database corruption recovery.
- **Offline Determinism & Opt-In Local/Remote Semantic Indexing (`POL-ZERO-AI-CALL-DEPENDENCY`, `INV-AGENT-HYBRID-SEMANTIC-FALLBACK`, `INV-REMOTE-INDEX-SNAPSHOT-PULL-AND-SEED`, `INV-REMOTE-EMBED-CLIENT-AND-WORKER`)**: Core CLI workflows use stdlib `sqlite3` and deterministic AST/BM25 algorithms with zero required model weights or network connectivity, while optional local `eidos-ai[semantic]` and optional user-configured self-hosted remote snapshot/embedding endpoints fall back 100% deterministically to local indexing and FTS5 BM25 when absent or unreachable.
