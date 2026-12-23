---
type: tech/component
id: CMP-DOMAIN-MODELS
title: DomainModels
container: CNT-EIDOS-CORE
status: active
source_path: src/eidos/core/spec/models.py
---
# Component: DomainModels

## Responsibility
Defines the canonical entity prefix registry (`ENTITY_PREFIX_REGISTRY`), typed Pydantic frontmatter models (`FrontmatterModel`), and domain data structures representing parsed living specifications and validation reports.

## Key Responsibilities & Collaborators
- **Single Source of Truth Registry & Parent-First Path Inference**: Maps all 17 v1 document types (`product/*`, `tech/*`, `design/*`, `delta/mutation`, `agent/memory`) to their ID prefixes (`ENTITY_ID_PREFIXES`, including `MEM-` for `agent/memory`), JSON Schema paths (`TYPE_TO_SCHEMA_NAME`), and canonical directory conventions, resolving `infer_entity_type_from_path` via shared subdirectory segment dispatch (`_infer_from_subdir_segments` across `architecture/components`, `architecture/containers`, `architecture/contracts`, `design/flows`, `screens`, `policies`, `personas`, `explorations`, `deltas`, and top-level `memory/` without colliding on `domains/memory/`) ahead of filename stem-prefix fallback so slugs such as `architecture/components/flow-engine.md` resolve cleanly to `CMP-FLOW-ENGINE`.
- **Typed Frontmatter Projection & Non-Blocking Validation Reports (`DEC-CORE-ADVISORY-VALIDATION-WARNINGS`, `DEC-CORE-CANONICAL-CONTRACT-PROTOCOL-ENUM`)**: Normalizes raw YAML frontmatter dicts into immutable-friendly Pydantic models (`FrontmatterModel`, including `protocol` and conditional `custom_protocol`, `InvariantModel`, `DecisionModel`, `DeltaMutationModel`, `ImportBoundaryRuleModel`, `RatchetBaselineEntryModel`, `ArchitectureImportBoundariesModel`) via shared list-coercion helpers (`_coerce_str_list`, `_filter_typed_list`) consumed by `CMP-SPEC-PARSER`, `CMP-SPEC-VALIDATOR`, and `CMP-INCREMENTAL-SYNC-ENGINE`, and exposes `ValidationReport.warnings` as a non-blocking advisory diagnostics list that never alters `ValidationReport.is_clean`.

## Public Surface
- `ENTITY_PREFIX_REGISTRY`, `ENTITY_ID_PREFIXES`, `TYPE_TO_SCHEMA_NAME`, `VALID_SPEC_TYPES`
- `resolve_entity_prefix_meta(target: str)`, `infer_entity_type_from_path(path: str)`
- `FrontmatterModel`, `SpecDocument`, `ValidationReport`, `InvariantModel`, `DecisionModel`, `DeltaMutationModel`, `ImportBoundaryRuleModel`, `RatchetBaselineEntryModel`, `ArchitectureImportBoundariesModel`

## Design Constraints & Operational Notes
- **Lazy Model Construction**: `SpecDocument.model` caches the validated `FrontmatterModel` instance on first access to avoid redundant Pydantic instantiation across validation and indexing passes.
