---
type: delta/mutation
id: DLT-2026-235-HARDEN-CATALOG-03F4
title: "Harden Catalog, Scaffolder, Spec Mermaid Validator, and Cross-Reference Parity"
status: applied
intent:
  kind: enabler
  motivation: "Eliminate 11 verified Wave 2 audit defects across LifecycleScaffolder, SpecValidator, and MermaidValidator: exact doc_id shadowing in find_spec_by_id_or_path, UnicodeDecodeError and absolute-path/archive bugs in find_references_to_spec, silent YAML '#' truncation in _set_frontmatter_scalar, unpruned monorepo subprojects in discover_repository_blueprint, divergent SpecDelta .adoc exemptions between check_eidos_ref and check_dict_references, placement invariant bypass and 'src'-subdir false positive, duplicated AsciiDoc fence/Mermaid fallback lexers in mermaid_validator.py, stray .cache/ creation and safe_fs bypass, and duplicate batch from_cache inaccuracy."
mutations:
  - operation: modify
    target: CMP-MERMAID-VALIDATOR
    details: "Extract shared pure-stdlib core/spec/mermaid_syntax.py leaf, align extract_mermaid_blocks with spec/parser.py, align _validate_mermaid_structural with Mermaid 12.1.0, write QuickJS bytecode via safe_fs, keep duplicate uncached batch blocks from_cache=False, and bind INV-CATALOG-SCAFFOLDER-AND-MERMAID-VALIDATOR-PARITY."
    expect:
      frontmatter:
        source_path:
          - "src/eidos/core/spec/mermaid_validator.py"
          - "src/eidos/core/spec/mermaid_syntax.py"
        invariants.id:
          - "INV-CATALOG-SCAFFOLDER-AND-MERMAID-VALIDATOR-PARITY"
      body:
        contains:
          - "split_mermaid_statements"
          - "mermaid_syntax.py"
  - operation: modify
    target: CMP-LIFECYCLE-SCAFFOLDER
    details: "Prioritize exact doc_id ahead of filename stems in find_spec_by_id_or_path, harden find_references_to_spec and _set_frontmatter_scalar value fidelity, prune nested monorepo eidos/ subprojects in discover_repository_blueprint, and harden create_spec git_stop/slug/glob handling."
    expect:
      body:
        contains:
          - "discover_nested_subproject_prefixes"
          - "INV-CATALOG-SCAFFOLDER-AND-MERMAID-VALIDATOR-PARITY"
  - operation: modify
    target: CMP-SPEC-VALIDATOR
    details: "Unify SpecDelta .adoc exemption and deduplication across check_eidos_ref and check_dict_references, fix screen/component placement invariants and resolved_repo_root error keying, and resolve spec_root/.cache in validate_document."
    expect:
      body:
        contains:
          - "INV-CATALOG-SCAFFOLDER-AND-MERMAID-VALIDATOR-PARITY"
  - operation: modify
    target: CMP-PORTAL-GENERATOR
    details: "Reuse core/spec/mermaid_syntax.py downward from portal/mermaid_sanitize.py to eliminate duplicated Mermaid statement splitting."
    expect:
      body:
        contains:
          - "core/spec/mermaid_syntax.py"
  - operation: add
    target: INV-CATALOG-SCAFFOLDER-AND-MERMAID-VALIDATOR-PARITY
    details: "Bind INV-CATALOG-SCAFFOLDER-AND-MERMAID-VALIDATOR-PARITY to tests/test_catalog_scaffolder_validator_hardening.py::test_inv_catalog_scaffolder_and_mermaid_validator_parity."
    expect:
      frontmatter:
        rule: "mermaid_syntax.py"
        test_binding: "tests/test_catalog_scaffolder_validator_hardening.py::test_inv_catalog_scaffolder_and_mermaid_validator_parity"
vcs:
  branch: feat/dlt-2026-235-catalog-scaffolder-validator-hardening
  base_commit: 95e2913c111e19343e7f6c252cd6caa587ffe199
---
# SpecDelta: Harden Catalog, Scaffolder, Spec Mermaid Validator, and Cross-Reference Parity

## Problem Statement
Wave 2 deep auditing of `CMP-LIFECYCLE-SCAFFOLDER`, `CMP-SPEC-VALIDATOR`, and `CMP-MERMAID-VALIDATOR` exposed 11 verified functional bugs driven by duplicated AsciiDoc/Mermaid mini-parsers, split SpecDelta `.adoc` reference exemptions, eager stem-before-`doc_id` lookups, and missing monorepo subproject pruning in brownfield discovery.

## Proposed Specification Changes
- Extract pure-stdlib `src/eidos/core/spec/mermaid_syntax.py` under `CMP-MERMAID-VALIDATOR` and reuse it downward in `CMP-PORTAL-GENERATOR` (`src/eidos/portal/mermaid_sanitize.py`).
- Align `extract_mermaid_blocks` with `CMP-SPEC-PARSER` (`match_markdown_fence_open`, closed `////` comments, Asciidoctor `[[anchor]]` / `[mermaid#id]` / `[,mermaid]`), align `_validate_mermaid_structural` with Mermaid 12.1.0, write QuickJS bytecode via `safe_fs`, and fix duplicate batch `from_cache=False`.
- Harden `CMP-LIFECYCLE-SCAFFOLDER` (`catalog.py`, `scaffolder.py`) for exact-`doc_id`-first resolution, non-UTF-8 / spec-relative `deltas/` / `archive/` reference scanning, single-quoted-token YAML value-fidelity verification, monorepo subproject pruning, ambient-stop `git_stop`, and `cmp-` numeric slugs.
- Harden `CMP-SPEC-VALIDATOR` (`references.py`, `validator.py`) with unified SpecDelta `.adoc` exemptions, deduplicated broken-reference diagnostics, strict `INV-DESIGN-SCREEN-CLIENT-OWNERSHIP` & `INV-COMPONENT-CENTRALIZATION-MANDATE` checks, `resolved_repo_root` error keying, and `spec_root`-anchored Mermaid cache resolution.
- Bind `INV-CATALOG-SCAFFOLDER-AND-MERMAID-VALIDATOR-PARITY` on `CMP-MERMAID-VALIDATOR`.

## Implementation Plan
1. **Shared Mermaid Syntax Leaf & Validator Alignment**: Create `src/eidos/core/spec/mermaid_syntax.py`, rewire `src/eidos/portal/mermaid_sanitize.py` and `src/eidos/core/spec/mermaid_validator.py`, and fix `validate_document` cache resolution in `src/eidos/core/spec/validator.py`.
2. **Catalog, Scaffolder & Reference Parity**: Update `src/eidos/core/lifecycle/catalog.py`, `src/eidos/core/lifecycle/scaffolder.py`, and `src/eidos/core/spec/references.py`.
3. **Spec Co-Evolution, Memory Refresh & Bound Tests**: Co-evolve `CMP-MERMAID-VALIDATOR`, `CMP-LIFECYCLE-SCAFFOLDER`, `CMP-SPEC-VALIDATOR`, `CMP-PORTAL-GENERATOR`, and `MEM-USE-MERMAID-V12-NUMERIC-ENTITIES-IN-EFF5` (non-blocking team memory anchor refresh; no spec mutation), add `tests/test_catalog_scaffolder_validator_hardening.py`, and run `eidos delta verify`, `eidos delta apply`, `eidos validate --fail-on-warnings`, and `eidos drift`.
