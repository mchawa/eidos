---
type: delta/mutation
id: DLT-2026-242-ADD-FIRST-AE21
title: "Add First-Class IaC and YAML Structural Extraction"
status: applied
intent:
  kind: feature
  motivation: "Enable deterministic structural symbol extraction and Spec-to-Code drift detection for OpenTofu/Terraform/Vault HCL (.tf, .tofu, .hcl) and structured YAML (Helm values*.yaml, GitLab/GitHub CI, Docker Compose, and Kubernetes/ArgoCD/Crossplane manifests) using the bundled ast-grep-py hcl and yaml Tree-sitter grammars with zero new dependencies, opt-in drift.structural_globs scoping, and full knowledge-graph indexing."
mutations:
  - operation: modify
    target: CMP-AST-SYMBOL-INDEXER
    details: "Allowlist 'hcl' and 'yaml' in ast/lexers.py::_SUPPORTED_SG_LANGS (preserving existing .yaml hash_comments blanking behavior) and add dedicated <1,200 LOC leaf module src/eidos/core/index/ast/iac.py exporting IAC_CONFIG_SYMBOL_KINDS and extract_iac_config_symbols (HCL block addresses including aliased provider.<name>.<alias>, removed/moved/import target extraction, check/ephemeral blocks, and Vault path + capabilities signatures; plus dual-mode YAML key-addressed + scalar Kubernetes kind/metadata.name extraction rejecting Go-templated unquoted {{ / }} or ERROR documents and degrading bare scalar/symlink strings to []) routed strictly through parse_sg_root, with underscore-prefixed internals and <1,200 LOC facade parity in ast/indexer.py."
    expect:
      frontmatter:
        source_path:
          - "src/eidos/core/index/ast/iac.py"
      body:
        contains:
          - "extract_iac_config_symbols"
          - "IAC_CONFIG_SYMBOL_KINDS"
          - "INV-AST-IAC-CONFIG-EXTRACTION"
  - operation: modify
    target: CMP-AST-DIFF-CLASSIFIER
    details: "Graduate DEC-AST-IAC-CONFIG-STRUCTURAL-BOUNDARY, expose IAC_CONFIG_EXTS / YAML_CONFIG_EXTS / STRUCTURAL_CONFIG_EXTS separate from AST_DIFF_EXTS, exempt IAC_CONFIG_SYMBOL_KINDS from overload canonicalization, and support structural IaC/YAML symbol diffing across public_symbol_map, boundary_symbol_map, diff_public_symbols, and has_structural_changes (keeping non-AST formats like .json/.toml on the any-change fallback)."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-AST-IAC-CONFIG-STRUCTURAL-BOUNDARY"
      body:
        contains:
          - "DEC-AST-IAC-CONFIG-STRUCTURAL-BOUNDARY"
          - "IAC_CONFIG_EXTS"
          - "YAML_CONFIG_EXTS"
          - "STRUCTURAL_CONFIG_EXTS"
          - "boundary_symbol_map"
  - operation: modify
    target: CMP-REPO-CONFIG
    details: "Add drift.structural_globs (glob_list, default []) across DriftConfig, _ALL_LEAF_KEYS, STARTER_CONFIG_YAML, config_validation.py (including 256-expansion brace-glob guard in glob_fields), _build_config_from_dict in config.py, and assets/schemas/config/eidos-config.v1.schema.yaml."
    expect:
      body:
        contains:
          - "structural_globs"
  - operation: modify
    target: CMP-GIT-DIFF-INSPECTOR
    details: "Update classify_changed_files to promote non-test .tf/.tofu/.hcl by default (routing unowned test-directory .tf/.tofu/.hcl fixtures to other_files unless matched by drift.structural_globs or explicit ownership) and .yaml/.yml when matched by drift.structural_globs or by a snapshot-isolated active CMP-*/CNT-* leaf-YAML source_path pattern (excluding coarse directory prefixes), while preserving eidos/**, docs/**, lockfile (_EXCLUDED_FILENAMES e.g. pnpm-lock.yaml), workspace.exclude, drift.ignore_paths, STANDARD_EXCLUDED_DIRS, symlink containment, and vendored exclusions."
    expect:
      body:
        contains:
          - "structural_globs"
          - ".hcl"
          - "pnpm-lock.yaml"
  - operation: modify
    target: CMP-DRIFT-DETECTOR
    details: "Wire structural IaC/YAML symbol maps (including boundary maps) into _SymbolMapCache, pass snapshot-isolated leaf-YAML ownership patterns from detect_drift (honoring eidos_symlink_or_escape and --head eidos.yaml isolation), exempt IAC_CONFIG_SYMBOL_KINDS from _strip_overload_suffix in _clean_symbol_name and _filter_sibling_relocated_symbols so Vault path:secret/data/*, GitLab job:env, and Terraform [0] addresses stay intact, refine is_anchored and has_stale_removed_symbols boundaries for :, /, and - (and add 'tofu' to _STALE_SYMBOL_FILE_EXTS), and keep structural.py and drift_stages.py strictly < 1,200 LOC."
    expect:
      body:
        contains:
          - "INV-DRIFT-IAC-CONFIG-STRUCTURAL"
          - "structural_globs"
          - "IAC_CONFIG_SYMBOL_KINDS"
  - operation: modify
    target: CMP-INCREMENTAL-SYNC-ENGINE
    details: "Add .tf/.tofu/.hcl to _GOVERNED_NON_CODE_EXTS (polyglot_imports.py) and _GOVERNED_TEXT_EXTS (dirty.py); allow explicitly declared/matched dot-prefixed filenames (.gitlab-ci.yml) and dot-directory prefixes (.gitlab/ci/*.yml, excluding .git/.venv/.cache) plus drift.structural_globs scan targets in dirty.py and code_graph.py; thread repo_config from write_phases.py and dirty.py into index_source_file; persist source_path symbol_mappings (index_source_file, restore_code_mappings) and code_symbols for owned governed IaC/YAML files; project IAC_CONFIG_SYMBOL_KINDS into specs_fts.symbols (spec_edges.py); fix reconcile_code_ownership for newly opted-in YAML files; add non-destructive one-time ast_iac_config_indexed backfill preserving spec_embeddings; and keep write_phases.py and dirty.py strictly < 1,200 LOC."
    expect:
      body:
        contains:
          - "INV-AST-IAC-CONFIG-EXTRACTION"
          - "structural_globs"
          - "ast_iac_config_indexed"
  - operation: modify
    target: CMP-GRAPH-TRAVERSAL-ENGINE
    details: "Include IAC_CONFIG_SYMBOL_KINDS in resolve_symbol_or_path_in_db (graph/traversal.py) so bare IaC/YAML symbol addresses resolve to owning CMP-*/CNT-* entities."
    expect:
      body:
        contains:
          - "IAC_CONFIG_SYMBOL_KINDS"
  - operation: modify
    target: CMP-FTS-QUERY-ENGINE
    details: "Exclude IAC_CONFIG_SYMBOL_KINDS from generate_repo_map_from_db (graph/fts_query.py) alongside http_endpoint/http_request so IaC/YAML files never emit empty repo-map headers or inflate INV-INDEX-AI-REPO-MAP-BUDGET while remaining searchable via find_symbol_in_db and specs_fts."
    expect:
      body:
        contains:
          - "IAC_CONFIG_SYMBOL_KINDS"
  - operation: modify
    target: CAP-AST-CODE-GRAPH
    details: "Extend CAP-AST-CODE-GRAPH (1.27.0) with first-class HCL and dual-mode YAML structural extraction, dot-file/dot-dir source_path and drift.structural_globs indexing, ast_iac_config_indexed backfill, and symbol resolution under INV-AST-IAC-CONFIG-EXTRACTION."
    expect:
      frontmatter:
        version: "1.27.0"
        technical.invariants.id:
          - "INV-AST-IAC-CONFIG-EXTRACTION"
      body:
        contains:
          - "INV-AST-IAC-CONFIG-EXTRACTION"
  - operation: add
    target: INV-AST-IAC-CONFIG-EXTRACTION
    details: "Bind INV-AST-IAC-CONFIG-EXTRACTION to tests/test_iac_config_structural.py::test_inv_ast_iac_config_extraction under CAP-AST-CODE-GRAPH."
    expect:
      frontmatter:
        rule: "parse_sg_root"
        test_binding: "tests/test_iac_config_structural.py::test_inv_ast_iac_config_extraction"
  - operation: modify
    target: CAP-DRIFT-DETECTION
    details: "Extend CAP-DRIFT-DETECTION (1.24.0) with IaC/YAML structural drift classification, boundary-map anchoring, overload-safe address preservation, drift.structural_globs config enforcement (with --head snapshot isolation), and leaf-YAML source_path activation under INV-DRIFT-IAC-CONFIG-STRUCTURAL."
    expect:
      frontmatter:
        version: "1.24.0"
        technical.invariants.id:
          - "INV-DRIFT-IAC-CONFIG-STRUCTURAL"
      body:
        contains:
          - "INV-DRIFT-IAC-CONFIG-STRUCTURAL"
  - operation: add
    target: INV-DRIFT-IAC-CONFIG-STRUCTURAL
    details: "Bind INV-DRIFT-IAC-CONFIG-STRUCTURAL to tests/test_iac_config_structural.py::test_inv_drift_iac_config_structural under CAP-DRIFT-DETECTION."
    expect:
      frontmatter:
        rule: "structural_globs"
        test_binding: "tests/test_iac_config_structural.py::test_inv_drift_iac_config_structural"
vcs:
  branch: feat/dlt-2026-242-iac-yaml-structural-extraction
  base_commit: b09d62b52bbdac233fd4144ae6f8b7c8007c400f
---
# SpecDelta: Add First-Class IaC and YAML Structural Extraction

## Problem Statement
`eidos drift` and the AST code graph currently classify only programming/UI/style extensions (`code_extensions` in `src/eidos/vcs/diff.py` and `AST_LANGUAGE_MAP` / `AST_DIFF_EXTS` in `src/eidos/core/index/`). As a result, OpenTofu/Terraform modules and lifecycle blocks (`.tf`, `.tofu`), Vault HCL policies (`.hcl`), Helm `values*.yaml`, GitLab/GitHub CI pipelines (`.gitlab-ci.yml`, `.gitlab/ci/*.yml`), and plain Kubernetes/ArgoCD manifests route to `other_files` and bypass structural drift detection entirely. Adding or removing a `module`, `resource`, `removed {}` block, Vault `path "..."`, Kubernetes resource, or CI job/`id_tokens:` entry does not flag the owning `CMP-*` as structurally changed.

## Proposed Specification Changes
- **AST Extraction (`CMP-AST-SYMBOL-INDEXER`, `CAP-AST-CODE-GRAPH` `1.27.0`, `INV-AST-IAC-CONFIG-EXTRACTION`)**:
  * Allowlist `"hcl"` and `"yaml"` in `src/eidos/core/index/ast/lexers.py::_SUPPORTED_SG_LANGS` (preserving existing `.yaml` `hash_comments` blanking behavior) so all parsing routes strictly through `parse_sg_root` (`INV-AST-SGROOT-CHOKEPOINT-GUARDRAIL`, `POL-ZERO-AI-CALL-DEPENDENCY`).
  * Add leaf module `src/eidos/core/index/ast/iac.py` (`< 1,200` LOC, underscore-prefixed internal helpers to preserve `DECOMPOSED_FACADE_GROUPS` parity) exporting `IAC_CONFIG_SYMBOL_KINDS` and `extract_iac_config_symbols(file_path, content) -> list[CodeSymbol]` (all emitted symbols have `is_public=True`, `is_boundary_export=True`, and use non-colliding `IAC_CONFIG_SYMBOL_KINDS` so nothing collides with code `'import'` SQL queries or `'variable'` RHS-stripping):
    * **HCL (`.tf`, `.tofu`, `.hcl`)**: Walk top-level `block` nodes under `config_file -> body`:
      * Labeled blocks: `hcl_resource` (`resource.<type>.<name>`), `hcl_data` (`data.<type>.<name>`), `hcl_module` (`module.<name>`, signature captures `source` attribute when present), `hcl_variable` (`variable.<name>`, signature captures `type` when present), `hcl_output` (`output.<name>`), `hcl_provider` (`provider.<name>` or `provider.<name>.<alias>` when `alias` attribute is present), `hcl_check` (`check.<name>`), `hcl_ephemeral` (`ephemeral.<type>.<name>`).
      * State-migration blocks: extract `from`/`to` target expressions inside the block body so multiple blocks never collide (`hcl_removed` -> `removed.<from_addr>`, `hcl_moved` -> `moved.<from_addr>-><to_addr>`, `hcl_import` -> `import.<to_addr>`).
      * Vault HCL policies: `vault_policy_path` (`path:<expr>`, e.g. `path:secret/data/*`) with sorted `capabilities` as signature so permission edits classify as structural signature changes.
    * **Dual-mode YAML (`.yaml`, `.yml`)**: Walk each `document` under `stream`; bail out cleanly (`[]`) on non-mapping documents (including bare symlink `os.readlink` path strings), documents containing Tree-sitter `ERROR` nodes, or documents containing unquoted Go-template `{{` / `}}` tokens (such as Helm `templates/*.yaml`):
      * *Kubernetes-style document* (top-level `apiVersion`, `kind`, and `metadata.name` are all **scalar** AST nodes, supporting both block-style and flow-style `metadata: { name: ..., namespace: ... }`): emit `k8s_resource` (`<kind>.<metadata.name>`, signature capturing `apiVersion` and optional `metadata.namespace`).
      * *Key-addressed document* (`.gitlab-ci.yml`, `.gitlab/ci/*.yml`, `.github/workflows/*.yml`, Helm `values*.yaml`, `docker-compose.yml`): emit `config_key` for top-level mapping keys with sorted immediate child-key names as the `signature` (so adding/removing nested keys like `id_tokens:` inside an existing CI job or `serviceAccount:` inside a Helm section triggers `changed signature`, while editing scalar values, comments, or `script:` bodies stays body-only).
- **Structural Diff Classification (`CMP-AST-DIFF-CLASSIFIER`, `DEC-AST-IAC-CONFIG-STRUCTURAL-BOUNDARY`)**:
  * Define `IAC_CONFIG_EXTS = frozenset({".tf", ".tofu", ".hcl"})`, `YAML_CONFIG_EXTS = frozenset({".yaml", ".yml"})`, and `STRUCTURAL_CONFIG_EXTS = IAC_CONFIG_EXTS | YAML_CONFIG_EXTS` separately from `AST_DIFF_EXTS` / `_CODE_EXTS` so `PublicSurfaceValidator`, `consumers.py`, `hotspots.py`, and test discovery remain unaffected.
  * Exempt `IAC_CONFIG_SYMBOL_KINDS` from `_canonicalize_overload_maps_for_diff` (alongside `http_endpoint`/`http_request`).
  * Update `public_symbol_map`, `boundary_symbol_map`, `diff_public_symbols`, and `has_structural_changes` to extract and diff `STRUCTURAL_CONFIG_EXTS` into `PublicSymbolDiff` (preserving 1-hop `is_anchored` enforcement via `boundary_symbol_map` and keeping non-AST formats like `.json`/`.toml` on the any-change fallback; reconcile `tests/test_ast_indexer.py::test_has_structural_changes_unchanged_after_refactor`).
- **Repository Configuration (`CMP-REPO-CONFIG`, `CNT-EIDOS-CORE` schema)**:
  * Add `drift.structural_globs: tuple[str, ...] = ()` across `DriftConfig`, `_ALL_LEAF_KEYS`, `STARTER_CONFIG_YAML`, `config_validation.py` (adding `("drift.structural_globs", ...)` to `glob_fields` for the 256-expansion brace-glob DoS guard), `_build_config_from_dict` in `config.py`, and `assets/schemas/config/eidos-config.v1.schema.yaml` (`glob_list`, default `[]`), honoring `INV-CORE-MODULAR-COMPONENT-COHESION` and `INV-DRIFT-CONFIG-ENFORCEMENT-AND-SNAPSHOT-ISOLATION`.
- **Drift Classification, Ownership & Coverage (`CMP-GIT-DIFF-INSPECTOR`, `CMP-DRIFT-DETECTOR`, `CAP-DRIFT-DETECTION` `1.24.0`, `INV-DRIFT-IAC-CONFIG-STRUCTURAL`)**:
  * In `classify_changed_files`:
    * Promote `.tf`/`.tofu`/`.hcl` into `code_files` by default, **except** `.tf`/`.tofu`/`.hcl` files inside test directories (`_is_test_dir_segment`) route to `other_files` unless matched by `drift.structural_globs` or explicitly owned by an active `CMP-*`/`CNT-*` `source_path`.
    * Promote `.yaml`/`.yml` into `code_files` strictly when matched by `cfg.drift.structural_globs` **or** by an active `CMP-*`/`CNT-*` `source_path` pattern whose leaf explicitly targets `.yaml`/`.yml` (e.g., `values.yaml`, `.gitlab/ci/*.yml`, `**/*.{yaml,yml}` — never coarse directory prefixes such as `src/` or `assets/schemas/`).
    * Always preserve `eidos/**`, `docs/**`, lockfile (`_EXCLUDED_FILENAMES` e.g. `pnpm-lock.yaml`), `workspace.exclude`, `drift.ignore_paths`, `STANDARD_EXCLUDED_DIRS`, symlink containment, and vendored/generated exclusions.
    * Accept optional pre-discovered `owned_yaml_patterns` from `detect_drift` (sourced strictly from `eval_eidos` and suppressed when `eidos_symlink_or_escape` is `True`).
  * In `src/eidos/vcs/structural.py` and `src/eidos/vcs/drift_stages.py` (kept strictly `< 1,200` LOC per `INV-ORCHESTRATOR-TYPED-PIPELINE-STAGES` by delegating IaC/YAML matching helpers to `ast/iac.py` / `ast_diff.py`):
    * Wire `STRUCTURAL_CONFIG_EXTS` into `_SymbolMapCache` (`supports`, `get_raw_symbols`, `get`, `get_boundary`).
    * Exempt `IAC_CONFIG_SYMBOL_KINDS` from `_strip_overload_suffix` in `_clean_symbol_name` and `_filter_sibling_relocated_symbols` so Vault `path:secret/data/*`, GitLab `build:docker`, and Terraform `removed.aws_s3_bucket.old[0]` never collapse or false-match.
    * Refine `is_anchored` and `has_stale_removed_symbols` boundaries to handle `:`, `/`, and `-` without short YAML keys (`build`) false-matching hyphenated prose (`build-system`), and add `"tofu"` to `_STALE_SYMBOL_FILE_EXTS`.
- **Knowledge Graph Sync, Traversal & FTS (`CMP-INCREMENTAL-SYNC-ENGINE`, `CMP-GRAPH-TRAVERSAL-ENGINE`, `CMP-FTS-QUERY-ENGINE`)**:
  * Add `.tf`/`.tofu`/`.hcl` to `_GOVERNED_NON_CODE_EXTS` (`sync/polyglot_imports.py`, preventing `.tf` from shadowing `.ts` in `build_module_to_file_map`) and `_GOVERNED_TEXT_EXTS` (`sync/dirty.py`).
  * Allow explicitly declared/matched dot-prefixed filenames (`.gitlab-ci.yml`) and explicit dot-directory prefixes (`.gitlab/ci/*.yml`, excluding `.git`, `.venv`, `.cache`) plus `cfg.drift.structural_globs` scan targets in `sync/dirty.py` and `sync/code_graph.py`.
  * Thread `repo_config` from `sync/write_phases.py` and `sync/dirty.py` into `index_source_file`; persist `symbol_mappings(kind='source_path')` (in `index_source_file` and `restore_code_mappings`) and `code_symbols` for **owned** governed IaC/YAML files; fix `reconcile_code_ownership` so newly opted-in YAML files with empty stored `code_symbols` are re-indexed on `config_changed`; add non-destructive one-time metadata backfill `ast_iac_config_indexed` (mirroring `ast_constants_indexed` without bumping `SCHEMA_VERSION` or dropping `spec_embeddings`).
  * Include `IAC_CONFIG_SYMBOL_KINDS` in `_DEFINED_FTS_SYMBOL_KINDS` (`sync/spec_edges.py`) and `resolve_symbol_or_path_in_db` (`graph/traversal.py`), and exclude `IAC_CONFIG_SYMBOL_KINDS` from `generate_repo_map_from_db` (`graph/fts_query.py`) alongside `http_endpoint`/`http_request` to prevent empty file headers and preserve `INV-INDEX-AI-REPO-MAP-BUDGET`.

## Implementation Plan
1. **HCL & Dual-Mode YAML AST Extractor (`CMP-AST-SYMBOL-INDEXER`)**:
   * Update `src/eidos/core/index/ast/lexers.py` to add `"hcl"` and `"yaml"` to `_SUPPORTED_SG_LANGS` (preserving `.yaml` `hash_comments` blanking and single `SgRoot` chokepoint `INV-AST-SGROOT-CHOKEPOINT-GUARDRAIL`).
   * Create `src/eidos/core/index/ast/iac.py` (`< 1,200` LOC, underscore-prefixed helpers) exporting `IAC_CONFIG_SYMBOL_KINDS`, `extract_iac_config_symbols`, and IaC/YAML anchor/stale-symbol matching helpers (HCL blocks + `provider.<name>.<alias>` + `removed`/`moved`/`import`/`check`/`ephemeral` + Vault `path` + `capabilities`; dual-mode YAML with scalar K8s check, flow/block `metadata`, Go-template `{{`/`}}` + `ERROR` bailout, and bare-scalar/symlink `[]` safety).
   * Expose `extract_iac_config_symbols` and `IAC_CONFIG_SYMBOL_KINDS` (plus lazy `IAC_CONFIG_EXTS`/`YAML_CONFIG_EXTS`/`STRUCTURAL_CONFIG_EXTS`) via `src/eidos/core/index/ast/indexer.py` using `_LAZY_AST_DIFF_EXPORTS` / import compaction so `indexer.py` remains strictly `< 1,200` LOC (`MAX_DECOMPOSED_LOC = 1200`).
2. **Structural Diff Classifier (`CMP-AST-DIFF-CLASSIFIER`)**:
   * Update `src/eidos/core/index/ast_diff.py` to define `IAC_CONFIG_EXTS`, `YAML_CONFIG_EXTS`, and `STRUCTURAL_CONFIG_EXTS` (disjoint from `AST_DIFF_EXTS`), exempt `IAC_CONFIG_SYMBOL_KINDS` from `_canonicalize_overload_maps_for_diff`, and wire `extract_iac_config_symbols` into `public_symbol_map`, `boundary_symbol_map`, `diff_public_symbols`, and `has_structural_changes`.
3. **Repository Configuration (`CMP-REPO-CONFIG`)**:
   * Update `src/eidos/core/workspace/config_models.py` (`DriftConfig`, `_ALL_LEAF_KEYS`, `STARTER_CONFIG_YAML`), `src/eidos/core/workspace/config_validation.py` (`glob_fields` 256-expansion DoS guard), `src/eidos/core/workspace/config.py` (`_build_config_from_dict`), and `assets/schemas/config/eidos-config.v1.schema.yaml` (covered via parent `CNT-EIDOS-CORE`) to add and validate `drift.structural_globs`.
4. **Git Diff Classification & Drift Evaluation (`CMP-GIT-DIFF-INSPECTOR`, `CMP-DRIFT-DETECTOR`)**:
   * Update `src/eidos/vcs/diff.py::classify_changed_files` to promote non-test `.tf`/`.tofu`/`.hcl` by default, route unowned test-dir `.tf`/`.tofu`/`.hcl` fixtures to `other_files`, promote `.yaml`/`.yml` on `drift.structural_globs` or leaf-YAML `CMP-*`/`CNT-*` `source_path` patterns (via snapshot-isolated `owned_yaml_patterns` with containment guards), and exclude `_EXCLUDED_FILENAMES` (`pnpm-lock.yaml`).
   * Update `src/eidos/vcs/drift.py` (pass snapshot-isolated `owned_yaml_patterns` respecting `eidos_symlink_or_escape`), `src/eidos/vcs/structural.py`, and `src/eidos/vcs/drift_stages.py` via thin delegation to `ast/iac.py` / `ast_diff.py` (keeping `structural.py` and `drift_stages.py` strictly `< 1,200` LOC per `INV-ORCHESTRATOR-TYPED-PIPELINE-STAGES`) for `_SymbolMapCache`, overload-strip exemption on `IAC_CONFIG_SYMBOL_KINDS`, refined `is_anchored`/`has_stale_removed_symbols` (`:`, `/`, `-`, `"tofu"`), and `--head` snapshot `eidos.yaml` isolation.
5. **Incremental Sync, Traversal & FTS (`CMP-INCREMENTAL-SYNC-ENGINE`, `CMP-GRAPH-TRAVERSAL-ENGINE`, `CMP-FTS-QUERY-ENGINE`)**:
   * Update `src/eidos/core/index/sync/polyglot_imports.py` (`_GOVERNED_NON_CODE_EXTS`), `src/eidos/core/index/sync/dirty.py` (`_GOVERNED_TEXT_EXTS`, explicit dot-files `.gitlab-ci.yml` & dot-dirs `.gitlab/`, `drift.structural_globs` scan roots, `reconcile_code_ownership` empty-`stored` fix, `ast_iac_config_indexed` dirty check; kept `< 1,200` LOC), `src/eidos/core/index/sync/write_phases.py` (thread `repo_config` + `ast_iac_config_indexed` backfill; kept `< 1,200` LOC), `src/eidos/core/index/sync/code_graph.py` (`index_source_file`, `restore_code_mappings`), and `src/eidos/core/index/sync/spec_edges.py` (`_DEFINED_FTS_SYMBOL_KINDS`).
   * Update `src/eidos/core/index/graph/traversal.py` (`resolve_symbol_or_path_in_db`) and `src/eidos/core/index/graph/fts_query.py` (`generate_repo_map_from_db` exclusion of `IAC_CONFIG_SYMBOL_KINDS`).
6. **Living Specs, Invariants & Tests (`POL-STATEMENT-TEST-COVERAGE` `>90%` per file)**:
   * Co-evolve `CMP-AST-SYMBOL-INDEXER`, `CMP-AST-DIFF-CLASSIFIER`, `CMP-REPO-CONFIG`, `CMP-GIT-DIFF-INSPECTOR`, `CMP-DRIFT-DETECTOR`, `CMP-INCREMENTAL-SYNC-ENGINE`, `CMP-GRAPH-TRAVERSAL-ENGINE`, `CMP-FTS-QUERY-ENGINE`, `CAP-AST-CODE-GRAPH` (`1.27.0`), and `CAP-DRIFT-DETECTION` (`1.24.0`), graduating `DEC-AST-IAC-CONFIG-STRUCTURAL-BOUNDARY` into `CMP-AST-DIFF-CLASSIFIER`.
   * Reconcile `tests/test_ast_indexer.py::test_has_structural_changes_unchanged_after_refactor` for structural YAML diffing while preserving `.json`/`.toml` non-AST fallback coverage.
   * Add `tests/test_iac_config_structural.py` binding `INV-AST-IAC-CONFIG-EXTRACTION` (`test_inv_ast_iac_config_extraction`) and `INV-DRIFT-IAC-CONFIG-STRUCTURAL` (`test_inv_drift_iac_config_structural`) covering HCL blocks (`provider.<name>.<alias>`, `removed {}`/`moved {}`/`import {}`/`check`/`ephemeral`, Vault `path` + `capabilities`), GitLab CI jobs (`build:docker`, nested `id_tokens:`), Helm `values.yaml` vs Go-templated `templates/*.yaml` (`name: {{ .Release.Name }}`), multi-doc block/flow K8s `kind`/`metadata.name`, `drift.structural_globs` + `--head` snapshot isolation + `pnpm-lock.yaml` exclusion, leaf-only YAML ownership vs coarse-dir immunity (`assets/schemas/`), test-dir `.tf` fixture immunity, `.gitlab-ci.yml` + `.gitlab/ci/*.yml` sync/backfill/`find-symbol`/`specs_fts`/repo-map budget, 1-hop `is_anchored` + `stale_removed_symbol` (`path:secret/data/*`, `build:docker`, `[0]`), and symlink readlink degradation.
   * Run `ruff`, `ty`, `pytest --cov` (`>90%` per file), `eidos delta verify DLT-2026-242-ADD-FIRST-AE21 --json`, `eidos delta apply DLT-2026-242-ADD-FIRST-AE21`, `eidos drift --uncommitted --json`, and fresh-context adversarial diff review.
