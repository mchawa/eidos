---
type: tech/component
id: CMP-AST-DIFF-CLASSIFIER
title: AstDiffClassifier
container: CNT-EIDOS-INDEX
status: active
source_path:
  - src/eidos/core/index/ast_diff.py
  - src/eidos/core/index/ast_diff_members.py
  - src/eidos/core/index/languages
decisions:
  - id: DEC-AST-IAC-CONFIG-STRUCTURAL-BOUNDARY
    title: "Extract HCL and Dual-Mode YAML Structural Symbols Behind Dedicated Extension/Kind Sets and Leaf-Scoped drift.structural_globs"
    decision: "Implement HCL (.tf, .tofu, .hcl) and YAML (.yaml, .yml) structural extraction in a dedicated <1,200 LOC leaf module src/eidos/core/index/ast/iac.py routed strictly through parse_sg_root(source, 'hcl'|'yaml') in ast/lexers.py; keep IAC_CONFIG_EXTS and YAML_CONFIG_EXTS separate from AST_DIFF_EXTS and _CODE_EXTS; emit dedicated non-colliding IAC_CONFIG_SYMBOL_KINDS with is_boundary_export=True exempted from overload-suffix stripping and constant RHS normalization; support both key-addressed YAML (with sorted immediate child-key-set signatures) and multi-document Kubernetes-style YAML (scalar apiVersion + kind + metadata.name -> <kind>.<metadata.name>, skipping Go-templated unquoted {{ / }} or ERROR documents); wire STRUCTURAL_CONFIG_EXTS across public_symbol_map, boundary_symbol_map, diff_public_symbols, and has_structural_changes while keeping non-AST formats (.json, .toml) on the any-change fallback; govern non-test .tf/.tofu/.hcl by default and activate .yaml/.yml strictly via drift.structural_globs or active CMP-*/CNT-* leaf-YAML source_path patterns."
    rationale: "Reuses bundled ast-grep-py Tree-sitter grammars with zero new dependencies, avoids breaking PublicSurfaceValidator/consumers/hotspots/test-discovery invariants tied to AST_DIFF_EXTS and _CODE_EXTS, prevents 'import'/'variable' collisions and coarse-directory YAML floods, preserves 1-hop is_anchored enforcement via boundary_symbol_map, and keeps decomposed orchestrator modules strictly < 1,200 LOC."
    rejected_alternatives:
      - option: "Add .tf, .hcl, .yaml, and .yml directly to AST_LANGUAGE_MAP and AST_DIFF_EXTS"
        reason_rejected: "Couples non-code IaC/YAML files into PublicSurfaceValidator, reverse-import consumers, hotspot scoring, and polyglot test discovery."
      - option: "Reuse CodeSymbol kinds 'import' and 'variable' for HCL blocks"
        reason_rejected: "Collides with SQLite code_symbols import queries and ast_diff constant RHS stripping."
      - option: "Auto-activate YAML extraction for coarse container/component directory source_path prefixes"
        reason_rejected: "Floods code_files with unrelated schema and fixture YAML files."
    graduated_from: DLT-2026-242-ADD-FIRST-AE21
---
# Component: AstDiffClassifier

## Responsibility
Classifies structural public/boundary code symbol diffs (`PublicSymbolDiff`, `has_structural_changes`), structural IaC/YAML config diffs (`STRUCTURAL_CONFIG_EXTS`), and frontend design token / UI contract changes (`classify_design_changes`) across polyglot file revisions (`ast_diff.py` facade + `ast_diff_members.py` leaf, both strictly `< 1,200` LOC), and owns the canonical polyglot `LanguageAdapter` registry (`src/eidos/core/index/languages/`: `base.py`, `registry.py`, and nine ecosystem adapter descriptors `python.py`, `js_ts.py`, `go.py`, `rust.py`, `jvm.py`, `dotnet.py`, `php.py`, `ruby.py`, `iac.py`) powering structural member extraction, import classification, and capability tier telemetry across `CNT-EIDOS-INDEX` and `CNT-EIDOS-VCS`.

## Key Responsibilities & Collaborators
- **Overload-Safe Public & Boundary Symbol Diffing (`ast_diff.py`, `ast_diff_members.py`, `INV-VCS-DRIFT-CONTAINMENT-AND-AST-PARITY`, `INV-DRIFT-TS-CONSUMER-PRECISION`, `INV-DECOMPOSED-CORE-PIPELINE-FACADES`)**: Decomposes structural member extraction and frontend design token/UI contract scanning into acyclic `< 1,200` LOC leaf `ast_diff_members.py` (re-exported with exact identity on `ast_diff.py`); builds overload-disambiguated `(kind, parent_symbol, name) -> signature` maps (`public_symbol_map`, `boundary_symbol_map`, including explicit named/aliased/type and wildcard re-exports across all JS/TS modules `.ts`/`.tsx`/`.mts`/`.cts`/`.js`/`.jsx`/`.mjs`/`.cjs` alongside Python `from <mod> import *` and Rust scoped-list `pub use <prefix>::{*};` barrel declarations) across 17 languages (`AST_DIFF_EXTS`), normalizes prose-only CLI help keyword string literals (`help`, `rich_help_panel`, `short_help`, `epilog`) inside Python Typer/Click descriptors (`Option`, `Argument`, `command`, `callback`, `group`) via Python AST before comparing signatures so wording-only CLI help edits classify as body-only while flag/default/parameter edits remain structural, computes added/removed/changed/boundary-export deltas (`diff_symbol_maps`, `diff_public_symbols`), and determines whether a file edit alters public structural surface vs. body-only implementation (`has_structural_changes`).
- **Polyglot `LanguageAdapter` Registry & Capability Tiers (`src/eidos/core/index/languages/`)**: Centralizes ecosystem metadata, `CapabilityTier` (`tier1_semantic` vs. `tier2_syntactic`), `LanguageCapabilities` flags, `ImportKind` classification, barrel filename detection, and structural member extractors behind `LanguageAdapter` / `LanguageAdapterSpec` (`languages/base.py`, `languages/registry.py`, and nine ecosystem modules `python.py`, `js_ts.py`, `go.py`, `rust.py`, `jvm.py`, `dotnet.py`, `php.py`, `ruby.py`, `iac.py`), exposing `list_language_adapters`, `get_language_adapter`, `get_language_adapter_by_name`, and `summarize_language_capabilities` consumed by `ast_diff_members.py`, `CMP-INCREMENTAL-SYNC-ENGINE` (`analysis_coverage.py`), and `CMP-CLI-DRIFT-COMMANDS`.
- **First-Class IaC & YAML Structural Config Diffing (`ast_diff.py`, `DEC-AST-IAC-CONFIG-STRUCTURAL-BOUNDARY`, `INV-AST-IAC-CONFIG-EXTRACTION`)**: Exposes `IAC_CONFIG_EXTS` (`.tf`, `.tofu`, `.hcl`), `YAML_CONFIG_EXTS` (`.yaml`, `.yml`), and `STRUCTURAL_CONFIG_EXTS` disjoint from `AST_DIFF_EXTS`, exempts `IAC_CONFIG_SYMBOL_KINDS` from `_canonicalize_overload_maps_for_diff`, and diffs extracted HCL/YAML symbols across `public_symbol_map`, `boundary_symbol_map`, `diff_public_symbols`, and `has_structural_changes` while retaining the any-change fallback for non-AST config extensions (`.json`, `.toml`).
- **Frontend Design Token & UI Contract Classification (`ast_diff_members.py`)**: Inspects CSS/SCSS/Sass/Less/TSX/JSX/Vue/Svelte revisions (`STYLE_EXTS`, `UI_COMPONENT_EXTS`, `DESIGN_EXTS`) via `classify_design_changes` with quote- and parenthesis-aware custom-property and preprocessor-variable scanning (preserving semicolons inside CSS data-URI values and supporting semicolon-free indented `.sass` token declarations) to distinguish design token edits (`token`), exported component prop/route/slot contract edits (`ui_contract`), and non-structural edits (`body_only`).

## Public Surface
- `AST_DIFF_EXTS`, `IAC_CONFIG_EXTS`, `YAML_CONFIG_EXTS`, `STRUCTURAL_CONFIG_EXTS`, `STYLE_EXTS`, `UI_COMPONENT_EXTS`, `DESIGN_EXTS`, `PublicSymbolDiff`
- `public_symbol_map(content: str | None, file_path: Path | str, *, _symbols: list[CodeSymbol] | None = None) -> dict[tuple[str, str, str], str]`
- `boundary_symbol_map(content: str | None, file_path: Path | str, *, _symbols: list[CodeSymbol] | None = None) -> dict[tuple[str, str, str], str]`
- `diff_symbol_maps(old_map: dict[tuple[str, str, str], str], new_map: dict[tuple[str, str, str], str], *, old_boundary_map: dict[tuple[str, str, str], str] | None = None, new_boundary_map: dict[tuple[str, str, str], str] | None = None) -> PublicSymbolDiff`
- `diff_public_symbols(old_content: str | None, new_content: str | None, file_path: Path | str) -> PublicSymbolDiff`
- `has_structural_changes(old_content: str | None, new_content: str | None, file_path: Path | str) -> tuple[bool, list[str]]`
- `classify_design_changes(old_content: str | None, new_content: str | None, file_path: Path | str) -> tuple[str, list[str]]`
- `CapabilityTier`, `ImportKind`, `LanguageCapabilities`, `LanguageAdapter`, `LanguageAdapterSpec`, `normalize_extension`, `clean_member_text`, `parse_tree_root`
- `list_language_adapters() -> tuple[LanguageAdapterSpec, ...]`, `get_language_adapter(path_or_ext: str | Path) -> LanguageAdapterSpec | None`, `get_language_adapter_by_name(name: str) -> LanguageAdapterSpec | None`, `summarize_language_capabilities(rel_paths: Iterable[str | Path]) -> dict[str, Any]`

## Design Constraints & Operational Notes
- **Acyclic Index Directionality (`DEC-ARCH-MODULAR-COMPONENT-COHESION`)**: Depends unidirectionally on `CMP-AST-SYMBOL-INDEXER` (`ast/indexer.py` / `ast/preprocess.py` / `ast/lexers.py` / `ast/iac.py`) for symbol extraction and `parse_sg_root` without introducing reverse static imports back into `CMP-AST-SYMBOL-INDEXER`.
