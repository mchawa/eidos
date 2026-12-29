---
type: tech/component
id: CMP-REPO-CONFIG
title: RepoConfig
container: CNT-EIDOS-CORE
status: active
source_path:
  - src/eidos/core/workspace/config.py
  - src/eidos/core/workspace/config_models.py
  - src/eidos/core/workspace/config_validation.py
---
# Component: RepoConfig

## Responsibility
Owns optional, project-scoped repository configuration (`<eidos_dir>/eidos.yaml`) under `CNT-EIDOS-CORE` (`DEC-CORE-REPO-CONFIG-YAML-BOUNDARY`), providing immutable typed `EidosConfig` dataclasses and constants (`config_models.py`), fail-closed Draft 2020-12 JSON Schema validation against `assets/schemas/config/eidos-config.v1.schema.yaml`, path containment, HTTP(S)-only mirror URL enforcement, and deterministic `EIDOS_*` environment variable precedence with per-key source attribution (`config_validation.py`), alongside facade loading, starter file scaffolding, and offline schema introspection (`config.py`).

## Key Responsibilities & Collaborators
- **Project-Scoped Discovery & Zero-Config Defaults (`config.py`, `config_models.py`)**: Locates `<eidos_dir>/eidos.yaml` strictly inside the active specification directory (`find_config_file`) with zero outer repository-root lookup and zero cross-subproject inheritance (`DEC-CORE-MONOREPO-ISOLATED-SUBPROJECTS`), returning immutable `DEFAULT_CONFIG` when absent.
- **Fail-Closed Validation, Outermost-`.git` Containment, Integer Bounds, Brace-Glob Primitives & Upgrade Hints (`config_validation.py`, `DEC-WORKSPACE-OUTERMOST-GIT-SYMLINK-CONTAINMENT`, `INV-WORKSPACE-OUTERMOST-GIT-CONTAINMENT`)**: Validates `eidos/eidos.yaml` via `_read_and_validate_config_file` against `assets/schemas/config/eidos-config.v1.schema.yaml` resolved via `CMP-ASSET-LOCATOR` (`get_config_schema_path`) and YAML/schema helpers in `CMP-SPEC-PARSER` (`safe_load_yaml`, `resolve_local_schema_ref`), enforces outermost-`.git` symlink containment in `_find_symlink_below_git_root`, `_find_tainted_pwd_symlink_for_path`, `_ambient_stop_ancestors`, and `_find_symlink_parent_for_config` (suppressing `ValueError` on NUL-byte paths cleanly and blocking `$PWD`/`Path.cwd()` ambient-stop escapes and in-repo symlinks even when targeting nested `.git` directories), exposes canonical brace-glob parsing and bounded iterative expansion (`parse_first_brace_group`, `has_brace_glob`, `expand_brace_globs`), governs `drift.checks` severities (`mermaid`, `markdown_dialect`, `import_boundaries`, `public_surface`, `contract_parity`, `deprecated_references`, `spec_coverage` across `error | warn | off`, with `markdown_dialect` and `spec_coverage` defaulting to `error` across `DriftChecksConfig`, `_ALL_LEAF_KEYS`, `STARTER_CONFIG_YAML`, `_build_config_from_dict`, and `eidos-config.v1.schema.yaml`), rejects option-like leading `-` and whitespace/control Git refs on `drift.base_ref` in both YAML and `EIDOS_DRIFT_BASE_REF`, and enforces `additionalProperties: false`, `version: 1` upgrade hints for newer schema versions or unrecognized keys, safe integer `maximum: 9007199254740991` caps across positive/non-negative knobs (`maximum: 36500` on `memory.default_expiry_days`), strict 256-expansion brace-glob limits across `workspace.*`, `drift.ignore_paths`, and `drift.structural_globs` (registered in `DriftConfig`, `_ALL_LEAF_KEYS`, `STARTER_CONFIG_YAML`, and `_build_config_from_dict`), strict repo-root containment on `portal.build.out_dir` (rejecting `.`, absolute paths, `..`, and symlink escapes), non-negative bounded integers (`0..9007199254740991`, default `10`, bounding digit length `<= 16` before `int()` to defeat Python's 4,300-digit conversion limit on `EIDOS_SEMANTIC_MAX_INLINE_REFRESH`) on `context.semantic.max_inline_refresh`, and HTTP(S)-only non-credential URLs on `context.semantic.model_mirror_url`.
- **Deterministic Precedence, Permission-Preserving Scaffolding & Introspection (`config.py`, `config_validation.py`)**: Resolves `EIDOS_*` environment variables (`EIDOS_DRIFT_BASE_REF`, `EIDOS_DRIFT_STRICT`, `EIDOS_DRIFT_WARN_ONLY`, `EIDOS_DRIFT_FAIL_ON_WARNINGS`, `EIDOS_CONTEXT_TIER`, `EIDOS_SEMANTIC_ENABLED`, `EIDOS_SEMANTIC_VARIANT`, `EIDOS_SEMANTIC_MIRROR_URL`, `EIDOS_SEMANTIC_MAX_INLINE_REFRESH`, `EIDOS_COCHANGE_ENABLED`, `EIDOS_NO_UPDATE_CHECK`, `EIDOS_FORCE_UPDATE_CHECK`) deterministically over `eidos/eidos.yaml` and built-in defaults (`load_repo_config`, `load_repo_config_with_errors`, `load_repo_config_with_sources`), failing closed to `doctor.updates_check = False` whenever `EIDOS_NO_UPDATE_CHECK` is truthy or malformed (preventing `EIDOS_FORCE_UPDATE_CHECK=1` from overriding an opt-out or invalid flag), scaffolds commented schema-validated starter configs (`init_config_file`, preserving existing file permissions or applying umask-compatible `0o666` defaults instead of `0o600`), and serves offline schema metadata (`get_config_schema_info`) to `CMP-CLI-CONFIG-COMMANDS`.

## Public Surface
- `CONFIG_FILENAME`, `CONFIG_SCHEMA_VERSION`, `CHECK_SEVERITIES`, `CONTEXT_TIERS`, `SEMANTIC_VARIANTS`, `CONFIG_ENV_VARS`, `STARTER_CONFIG_YAML`, `DEFAULT_CONFIG`
- `ConfigValidationError`
- `EidosConfig`, `WorkspaceConfig`, `WorkspaceTestsConfig`, `DriftConfig`, `DriftChecksConfig`, `ContextConfig`, `ContextBudgetsConfig`, `SemanticConfig`, `CochangeConfig`, `MemoryConfig`, `MemoryTierCapsConfig`, `LifecycleConfig`, `LifecycleArchiveConfig`, `DoctorConfig`, `PortalConfig`, `PortalServeConfig`, `PortalBuildConfig`
- `parse_first_brace_group(pattern: str, start: int = 0) -> tuple[int, int, list[str]] | None`, `has_brace_glob(pattern: str) -> bool`, `expand_brace_globs(pattern: str, max_expansions: int = 256) -> list[str]`
- `find_config_file(eidos_dir: Path | None = None, *, repo_root: Path | None = None) -> Path | None`
- `validate_config_data(data: Any, *, repo_root: Path | None = None) -> list[str]`, `validate_config_file(config_path: Path, *, repo_root: Path | None = None) -> list[str]`
- `parse_config_yaml_text(raw_text: str, *, repo_root: Path | None = None, env: Mapping[str, str] | None = None) -> tuple[EidosConfig, list[str], dict[str, str]]`
- `load_repo_config(eidos_dir: Path | None = None, *, repo_root: Path | None = None, env: Mapping[str, str] | None = None) -> EidosConfig`
- `load_repo_config_with_errors(eidos_dir: Path | None = None, *, repo_root: Path | None = None, env: Mapping[str, str] | None = None) -> tuple[EidosConfig, list[str]]`
- `load_repo_config_with_sources(eidos_dir: Path | None = None, *, repo_root: Path | None = None, env: Mapping[str, str] | None = None) -> tuple[EidosConfig, Path | None, dict[str, str]]`
- `init_config_file(eidos_dir: Path, *, force: bool = False) -> Path`
- `get_config_schema_info() -> dict[str, Any]`

## Design Constraints & Operational Notes
- **Acyclic Core Layering (`INV-CORE-MODULAR-COMPONENT-COHESION`)**: Imports only `CMP-ASSET-LOCATOR` and `CMP-SPEC-PARSER` (never `CMP-PROJECT-RESOLVER`, `CNT-EIDOS-INDEX`, `CNT-EIDOS-VCS`, or `CNT-EIDOS-CLI`).
- **Architectural Truth Isolation (`DEC-CORE-REPO-CONFIG-YAML-BOUNDARY`)**: Governs operational engine knobs only; excludes credentials, LLM provider keys (`POL-ZERO-AI-CALL-DEPENDENCY`), and architectural declarations (`POL-GIT-SOURCE-OF-TRUTH`).
