---
type: tech/component
id: CMP-DOCS-CORE-CONCEPTS
title: CoreConceptsGuides
container: CNT-EIDOS-DOCS
status: active
source_path: docs/concepts
---
# Component: CoreConceptsGuides

## Responsibility
Documents Eidos's architectural foundations, execution pipeline, 18-schema glossary (including `tech/security` and `agent/memory`), SQLite/FTS5 knowledge graph, SpecDelta mutation lifecycle, polyglot test-bound invariants, discovery explorations, and W3C design systems (`docs/concepts/`).

## Key Responsibilities & Collaborators
- **Conceptual & Reference Architecture Guides**: Explains the 7-container architecture, 4-stage execution loop, multi-protocol bidirectional contract parity (including the strict 17-value canonical `tech/contract` protocol enum with conditional `custom_protocol`, `code_interface`, `wsdl`, `avro`, `sql_ddl`, `trpc`, `websocket`, `mcp`, polyglot `cli_args`, OpenAPI 3.1 `webhooks`, bidirectional `json_schema` `$defs`, `asyncapi`, `json_rpc_stdio`, and modern `rest_http` route and opt-in polyglot authorization checks across ASP.NET Core, Spring, NestJS, and FastAPI, excluding legacy code-first `.asmx`/WebForms/Web API 2), Agent Skills onboarding via `npx skills add mchawa/eidos` (or `uvx npx-skills add mchawa/eidos` without Node), root `AGENTS.md` and conditional `CLAUDE.md` managed blocks created by `eidos init`, and bidirectional CLI-to-skill skew detection in `eidos doctor`, and monorepo sub-project boundary isolation (`how-eidos-works.md`), Living Specifications including singleton `eidos/security.md` (`tech/security`, `SEC-*`) (`living-specs.md`), the 19-table + 2-view (`active_entities`, `active_invariants`) `SCHEMA_VERSION` `2.29.0` SQLite Knowledge Graph (including `entities.embed_sha256` with data-derived completeness, `symbol_references` for `find-references` and import-scoped repo-map centrality, `public_surface_cache`, `mermaid_validation_cache`, `memory_freshness_cache`, `git_cochange_state`, `git_file_commits`, `git_cochange_pairs`, `git_cochange` terminal 1-hop blast-radius and budgeted `co_changed_files` context hints, unified polyglot `analysis_coverage` telemetry, and atomic guarded `spec_embeddings` preservation via `EMBEDDING_SCHEMA_VERSION`) decomposed across `CMP-GRAPH-STORAGE`, `CMP-INCREMENTAL-SYNC-ENGINE` (`sync/__init__.py`, `sync/code_graph.py`, `sync/spec_edges.py`, `sync/test_bindings_index.py`, `sync/analysis_coverage.py`, `sync/cochange.py`), `CMP-FTS-QUERY-ENGINE`, `CMP-GRAPH-TRAVERSAL-ENGINE` (including `traversal_impact.py`, `traversal_resolve.py`, `hotspots.py` cross-signal `hotspots` and bidirectional `shadow_boundary_violations`, plus `affected_tests.py` 4-tier diff-scoped `affected_tests` selection), `CMP-TIERED-CONTEXT-COMPRESSOR` (`context/__init__.py`, `context/globs.py`, `context/models.py`, `context/render.py`, `context/memories.py`, `context/security.py`), `CMP-SEMANTIC-EMBEDDING-ENGINE`, `CMP-AST-SYMBOL-INDEXER`, `CMP-HTTP-TOPOLOGY-LINKER`, `CMP-AST-DIFF-CLASSIFIER` (`ast_diff.py`, `ast_diff_members.py`, `languages/`), and `CMP-RETRIEVAL-EVAL-HARNESS` (`architectural-index.md`), SpecDeltas—including the opt-in Zero-Repo Comprehension Check and pre-draft/post-revision YAGNI Zoom-Out Gate alongside the 5-Dimension SpecDelta review (`specdeltas.md`), Invariants (`invariants.md`), Explorations (`explorations.md`), Design Systems (`design.md`), and the canonical 18-schema reference (`schema-glossary.md`, including `tech/security` `SEC-*`/`TRUST-*`/`TB-*`/`OOS-*`, `agent/memory` `MEM-*`, `memory_status`, `import_boundaries`, `import_boundary`, `non_empty_string`, `custom_protocol`, and `platform: cli`).

## Public Surface
- `docs/concepts/how-eidos-works.md`, `docs/concepts/living-specs.md`, `docs/concepts/architectural-index.md`
- `docs/concepts/specdeltas.md`, `docs/concepts/invariants.md`, `docs/concepts/explorations.md`
- `docs/concepts/design.md`, `docs/concepts/schema-glossary.md`

## Design Constraints & Operational Notes
- **Schema Glossary Completeness (`POL-CONTINUOUS-DOCUMENTATION-SYNC`, `INV-DOCS-SYNCHRONIZATION`)**: `tests/test_docs_sync.py` verifies that all 18 v1 schemas (`assets/schemas/v1/**/*.schema.yaml`), their `type` constants, aligned modern `tech/contract` protocol values, and ID prefixes are documented with schema-valid YAML examples in `schema-glossary.md`.
