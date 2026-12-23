---
type: tech/component
id: CMP-LIFECYCLE-SCAFFOLDER
title: LifecycleScaffolder
container: CNT-EIDOS-CORE
status: active
source_path:
  - src/eidos/core/lifecycle/scaffolder.py
  - src/eidos/core/lifecycle/spec_schema_info.py
  - src/eidos/core/lifecycle/blueprint_discovery.py
  - src/eidos/core/lifecycle/catalog.py
decisions:
  - id: DEC-CORE-DISCOVER-OPENAPI-DEDUP-AND-SERVICE-PRECEDENCE
    title: "Deduplicate OpenAPI-Covered rest_http Candidates and Prioritize Web Services Over Script Entrypoints in Brownfield Discovery"
    decision: "Suppress redundant code-first rest_http candidates in discover_repository_blueprint whenever their routes fall under a container already covered by an active protocol: openapi contract (via CTR-*.provider or CNT-*/CMP-*.contracts.provides) or a co-located openapi file inside the same non-root container directory (preserving explicitly mapped rest_http contracts), prioritize web-service frameworks and discovered HTTP routes ahead of [project.scripts]/package.json bin when inferring container_type, and match camelCase Test/Tests filenames case-sensitively."
    rationale: "Eliminates false-positive unmapped rest_http noise on OpenAPI-first repositories, prevents Python FastAPI and Node Express/NestJS services with launcher entrypoints from being misclassified as cli containers, and avoids skipping legitimate non-test Python source modules such as latest.py or attest.py."
    rejected_alternatives:
      - option: "Emit both openapi and sibling rest_http candidates with already_mapped: false for every service"
        reason_rejected: "Inflates contracts_unmapped on OpenAPI-first repositories where every route is already governed by the container's OpenAPI contract."
      - option: "Classify any pyproject.toml containing [project.scripts] as cli before inspecting web framework dependencies or discovered HTTP routes"
        reason_rejected: "Standard Python FastAPI/uvicorn services routinely expose console startup scripts under [project.scripts] and were misclassified as cli."
    graduated_from: DLT-2026-168-DEDUPLICATE-OPENAPI-6A4E
---
# Component: LifecycleScaffolder

## Responsibility
Scaffolds minimal, schema-valid draft blueprints across all 15 living specification types (`scaffolder.py`), introspects v1 JSON Schemas (`spec_schema_info.py`: `get_spec_schema_info`), deterministically scans polyglot repositories for brownfield onboarding (`blueprint_discovery.py`: `discover_repository_blueprint`), resolves catalog entities, and performs reference-safe specification deletion (`catalog.py`).

## Key Responsibilities & Collaborators
- **Generic Catalog-Aware Blueprint Scaffolding (`scaffolder.py`, `INV-LIFECYCLE-AND-DELTA-HARDENING`, `INV-CATALOG-SCAFFOLDER-AND-MERMAID-VALIDATOR-PARITY`)**: Generates schema-valid `.md` blueprints (`create_spec`) using `CMP-ASSET-LOCATOR` templates (`*.template.md`) and `CMP-DESIGN-ENGINE` for `design/*` specs (enforcing strict `^[A-Z]+-[A-Z0-9_-]+$` entity IDs, non-empty post-prefix slugs, ambient-stop-aware `git_stop` containment within `eidos_dir`, escaped-symlink skipping in `_scan_live_specs_by_id`, sorted domain fallback globs, and in-memory schema validation before creating any directories or files; requiring an explicit `client` argument for `screen` blueprints with no silent default so screens are placed under `eidos/design/clients/<client>/screens/`, and accepting an optional `design_system` argument for `ui-component` and `client` blueprints while auto-resolving the first live `DS-*` when omitted), emits clean prefix-stripped filenames for non-numeric living specs (`cap-`, `pol-`, `cnt-`, `ctr-`, `per-`, `cmp-`, `dom-`, and `design/*`, preserving prefixes on purely numeric slugs across all types including `component`), and resolves parent domain/container/persona/design-system references strictly from live catalog entities (or omitting optional reference fields rather than injecting nonexistent placeholder IDs).
- **Dynamic Schema Introspection (`spec_schema_info.py`)**: Flattens all 17 v1 JSON Schemas (including `agent/memory`) and `$defs` (`get_spec_schema_info`, delegating local `#/$defs/...` resolution to `resolve_local_schema_ref`) to synthesize required/optional key metadata and valid YAML frontmatter examples using non-numbered semantic living-spec IDs (`<PREFIX>EXAMPLE`, preserving chronological `EXP-2026-001`/`DLT-2026-001` and hash-suffixed `MEM-EXAMPLE-A1B2`) for `eidos spec schema`.
- **Deterministic Brownfield Discovery (`blueprint_discovery.py`, `DEC-CORE-DISCOVER-OPENAPI-DEDUP-AND-SERVICE-PRECEDENCE`, `INV-BROWNFIELD-DETERMINISTIC-DISCOVERY`, `INV-BROWNFIELD-REST-CONTROLLER-DISCOVERY`)**: Scans polyglot build/package manifests (`.csproj`/`.fsproj`, `pyproject.toml`, `package.json`, `go.mod`, `Cargo.toml`, `pom.xml`, `build.gradle`, skipping broken symlink manifests and unreadable files cleanly) with service-first `container_type` precedence (prioritizing web frameworks and discovered HTTP routes ahead of `[project.scripts]` / `package.json` `bin`), schema-first interface contract artifacts (OpenAPI/Swagger, AsyncAPI, Protobuf `.proto`, GraphQL `.graphql`/`.gql`, OpenRPC, WSDL `.wsdl` as `wsdl`, Avro `.avsc`/`.avdl` as `avro`, Prisma `.prisma` and canonical schema `.sql` files such as `schema.sql`/`ddl.sql`/`*schema*.sql` as `sql_ddl`, excluding numbered migration/seed `.sql` scripts), code-first modern REST controller/router roots (`protocol: "rest_http"` with `route_count` via `CMP-HTTP-TOPOLOGY-LINKER`, deduplicating containers already covered by active or co-located OpenAPI contracts, filtering test modules via `is_polyglot_test_file`, and honoring `DEC-CORE-MODERN-REST-PARITY-ONLY`), and test directories (`discover_repository_blueprint`) with zero AI calls, pruning `STANDARD_EXCLUDED_DIRS`, `.NET` `bin/`/`obj/` outputs, and nested monorepo subprojects owning their own `eidos/` directory (`discover_nested_subproject_prefixes`), and cross-referencing existing active `CNT-*`/`CMP-*`/`CTR-*` specs to report proposed containers, contracts, `already_mapped` status, and unmapped code roots.
- **Quote-Safe YAML Scalar Updates, Archive Destination Resolution & Reference-Safe Unlinking (`catalog.py`)**: Updates top-level YAML scalars via node-boundary-aware `_set_frontmatter_scalar` backed by `split_yaml_inline_comment` (verifying single-token quoting to prevent `#` comment truncation, handling tagged/anchored block scalars, and asserting round-tripped scalar value/type fidelity before accepting in-place rewrites), resolves symlink-guarded collision-disambiguated archive destinations (`resolve_safe_archive_dest`, accepting `reserved_dests` to prevent in-batch filename collisions across concurrent archive items), and resolves entities via `find_spec_by_id_or_path` (ignoring `.md` directories, prioritizing exact `doc_id` matches across the catalog ahead of filename-stem fallback, enforcing containment on explicit paths without falling back to basename `DLT-*` prefix matching, sorting active specs ahead of archived specs using `eidos_dir`-relative `"archive"` path checks, supporting `include_archived`, rejecting bare `DLT-YYYY` year-only prefixes, and raising explicit `ValueError` diagnostics when a prefix matches multiple colliding candidates) before deleting specifications (`delete_spec`, delegating non-UTF-8-safe, spec-relative `deltas/`-aware, `archive/`-skipping reference checks in `find_references_to_spec` and empty-parent pruning to `unlink_spec_with_ref_check_and_prune_parent`).

## Public Surface
- `create_spec(eidos_dir: Path, doc_type_key: str, raw_id: str, title: str, *, client: str | None = None, design_system: str | None = None) -> Path`
- `delete_spec(eidos_dir: Path, target_id_or_path: str, force: bool = False) -> tuple[bool, str, list[str]]`
- `list_specs(eidos_dir: Path, type_filter: str | None, status_filter: str | None, include_archived: bool) -> list[dict]`
- `get_spec_schema_info(spec_type: str | None = None) -> dict[str, Any]`
- `discover_repository_blueprint(repo_root: Path, eidos_dir: Path | None = None) -> dict[str, Any]`
- `find_spec_by_id_or_path(eidos_dir: Path, target: str)`, `find_references_to_spec(eidos_dir: Path, doc_id: str, rel_path: str)`
- `resolve_safe_archive_dest`, `unlink_spec_with_ref_check_and_prune_parent`

## Design Constraints & Operational Notes
- **Disjoint SpecDelta & Team Memory Boundary**: `create_spec`, `delete_spec`, and `list_specs` explicitly reject `delta/mutation` (`DLT-*`, managed exclusively by `CMP-DELTA-ENGINE`), and `create_spec` rejects `agent/memory` (`MEM-*`) with a redirect to `eidos memory add` (`DEC-CORE-AGENT-MEMORY-SCHEMA-ISOLATION`) while excluding top-level `eidos/memory/` from parent-spec live lookup (`_scan_live_specs_by_id`).
