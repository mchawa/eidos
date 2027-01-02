---
type: delta/mutation
id: DLT-2027-001-ADD-FIRST-7F89
title: "Add First-Class Security Scope Specification and Envelope Slicing"
status: applied
vcs:
  branch: feat/security-scope-spec
  base_commit: 3610de0aad54d6a0ec854a0a1709926ce9ba42b3
intent:
  kind: feature
  motivation: "Introduce a first-class singleton security scope specification (eidos/security.md, type: tech/security, id: SEC-*) defining structured operating_envelope, trusted assumptions (TRUST-*), in-scope trust boundaries (TB-*), and out-of-scope threat classes (OOS-*), backed by an elaborate 9-section Markdown template scaffolded by default on eidos init, graph indexing, budget-safe eidos context integration plus dedicated auditor eidos context --envelope mode, non-blocking eidos drift security_impact advisories, minimal Portal compatibility, dogfooded SEC-EIDOS, and calibrated Agent Skills to systematically eliminate false-positive AI security findings."
mutations:
  - operation: add
    target: eidos/security.md
    details: "Dogfood Eidos's first-class singleton security scope specification (SEC-EIDOS) at eidos/security.md (path target used here to bootstrap pre-implementation validation before delta.schema.yaml adds SEC-*), migrating and expanding DEC-SYS-PROPORTIONAL-SECURITY-ENVELOPE from SYS-EIDOS with structured operating_envelope, trusted (TRUST-*), trust_boundaries (TB-*), out_of_scope (OOS-*), and the full 9-section Markdown body."
    expect:
      frontmatter:
        type: "tech/security"
        id: "SEC-EIDOS"
        status: "active"
        version: "1.0.0"
        decisions.id:
          - "DEC-SYS-PROPORTIONAL-SECURITY-ENVELOPE"
        trusted.id:
          - "TRUST-DEVELOPER-WORKSTATION"
          - "TRUST-SAME-USER-PROCESSES"
          - "TRUST-HOST-ENVIRONMENT"
          - "TRUST-CONTAINER-ORCHESTRATOR"
        trust_boundaries.id:
          - "TB-FORK-PR-CI-INPUTS"
          - "TB-PORTAL-LOCALHOST-HTTP"
          - "TB-STATIC-PORTAL-XSS"
          - "TB-SUPPLY-CHAIN-RELEASE"
        out_of_scope.id:
          - "OOS-SAME-USER-TOCTOU"
          - "OOS-SHELL-PWD-SMUGGLING"
          - "OOS-CUSTOM-PARSER-WAFS"
          - "OOS-MULTI-TENANT-SANDBOXING"
      body:
        contains:
          - "ENVELOPE-CHALLENGE"
          - "Trust Boundary Architecture"
          - "Adversarial Review Calibration"
  - operation: modify
    target: SYS-EIDOS
    details: "Migrate DEC-SYS-PROPORTIONAL-SECURITY-ENVELOPE out of SYS-EIDOS.decisions into SEC-EIDOS (preventing duplicate DEC-* IDs) and replace inline security subsections in eidos/system.md with a concise pointer to security.md (SEC-EIDOS)."
    expect:
      body:
        contains:
          - "security.md"
          - "SEC-EIDOS"
  - operation: modify
    target: CNT-EIDOS-CORE
    details: "Add the 18th canonical v1 schema assets/schemas/v1/tech/security.schema.yaml and elaborate 9-section template assets/schemas/v1/tech/security.template.md, add security_ref/security_target_ref/invariant_ref $defs in assets/schemas/v1/common/defs.yaml, extend assets/schemas/v1/delta/delta.schema.yaml to permit SEC-* (tech/security) mutation targets, and record DEC-CORE-FIRST-CLASS-SECURITY-SCOPE-SPEC in CNT-EIDOS-CORE.decisions."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-CORE-FIRST-CLASS-SECURITY-SCOPE-SPEC"
      body:
        contains:
          - "tech/security"
          - "DEC-CORE-FIRST-CLASS-SECURITY-SCOPE-SPEC"
  - operation: modify
    target: CMP-DOMAIN-MODELS
    details: "Register 'SEC-': ('security', 'tech/security', 'tech/security.schema.yaml') in ENTITY_PREFIX_REGISTRY (20 prefixes, 18 schemas), infer root-only security.md (stem_upper == 'SECURITY' and not dir_parts) in infer_entity_type_from_path, and add typed OperatingEnvelopeModel, TrustedAssumptionModel, TrustBoundaryModel, and OutOfScopeThreatModel models on FrontmatterModel in src/eidos/core/spec/models.py."
    expect:
      body:
        contains:
          - "tech/security"
          - "OperatingEnvelopeModel"
          - "TrustBoundaryModel"
  - operation: modify
    target: CMP-ASSET-LOCATOR
    details: "Register 'tech/security' and 'security' -> 'tech/security.template.md' in _TEMPLATE_PATHS_BY_TYPE in src/eidos/core/workspace/assets.py."
    expect:
      body:
        contains:
          - "tech/security"
          - "security.template.md"
  - operation: modify
    target: CMP-SPEC-VALIDATOR
    details: "Enforce singleton eidos/security.md placement and at-most-one tech/security document per spec root, unique TRUST-*/TB-*/OOS-* IDs (both document-local and catalog-wide without altering entity_index cardinality), x-eidos-ref validation, 7 tech/security prose keys in _PROSE_FM_KEYS, and delta/mutation rejection of remove/deprecate on SEC-* or eidos/security.md in src/eidos/core/spec/references.py."
    expect:
      body:
        contains:
          - "tech/security"
          - "TRUST-*"
          - "TB-*"
          - "OOS-*"
  - operation: modify
    target: CMP-LIFECYCLE-SCAFFOLDER
    details: "Support 'security' / 'tech/security' singleton creation at eidos/security.md in create_spec (scaffolder.py, 16 creatable living spec types) and update get_spec_schema_info (spec_schema_info.py) across all 18 v1 schemas."
    expect:
      body:
        contains:
          - "tech/security"
          - "18 v1"
  - operation: modify
    target: CMP-REPO-INITIALIZER
    details: "Scaffold eidos/security.md (tech/security, status: draft, elaborate 9-section template) by default on init_repository (both with and without --title, preserving pre-existing security.md on --force without --title, with in-memory pre-validation and full atomic rollback) in src/eidos/core/lifecycle/initializer.py."
    expect:
      body:
        contains:
          - "security.md"
          - "tech/security"
  - operation: modify
    target: CMP-DELTA-ENGINE
    details: "Add 'security.md' to _EIDOS_ROOT_SPEC_FILES (delta_baseline.py), add 'tech/security' to excluded_neighbor_types in detect_delta_conflicts, and allow composable add/modify mutations on SEC-* or eidos/security.md targets with expect.frontmatter while rejecting remove/deprecate with UNSUPPORTED_ACTION (delta_verifier.py)."
    expect:
      body:
        contains:
          - "security.md"
          - "SEC-*"
  - operation: modify
    target: CMP-INCREMENTAL-SYNC-ENGINE
    details: "Add _build_security_fts_fields in src/eidos/core/index/sync/spec_edges.py (invoked from write_phases.py in <= 7 net lines to stay < 1,200 LOC) and materialize 4 distinct declared_spec rel_types for tech/security (secures_boundary, trusts_scope, enforces_policy, enforces_invariant) with incremental eviction parity."
    expect:
      body:
        contains:
          - "secures_boundary"
          - "trusts_scope"
          - "enforces_policy"
          - "enforces_invariant"
  - operation: modify
    target: CMP-GRAPH-TRAVERSAL-ENGINE
    details: "Add 'tech/security' to stop_expand_types in execute_k_hop_traversal (src/eidos/core/index/graph/traversal_impact.py) so singleton SEC-* never fans out hop >= 2 blast-radius traversals across unrelated containers or components."
    expect:
      body:
        contains:
          - "SEC-*"
          - "tech/security"
  - operation: modify
    target: CMP-TIERED-CONTEXT-COMPRESSOR
    details: "Add acyclic < 1,200 LOC leaf src/eidos/core/index/context/security.py to source_path, wire attach_security_context into rank.py and explicit SEC-*/eidos/security.md seed handling into resolve.py (keeping resolve.py < 1,200 LOC) plus Stage-0/headroom-only budget pruning in models.py/render.py with 0% primary invariant displacement, and expose SecurityEnvelopeSlice, build_security_envelope_slice, and shared target expansion helpers on context/__init__.py."
    expect:
      frontmatter:
        source_path:
          - "src/eidos/core/index/context/security.py"
      body:
        contains:
          - "SecurityEnvelopeSlice"
          - "build_security_envelope_slice"
          - "context/security.py"
  - operation: modify
    target: CMP-DRIFT-DETECTOR
    details: "Add acyclic < 1,200 LOC leaf src/eidos/vcs/security_impact.py to source_path, expose strictly non-blocking advisory DriftCheckResult.security_impact via compute_security_impact (drift.py) and Rich formatting via format_security_impact_lines (report.py), keeping eidos/security.md excluded from SYSTEM_LEVEL_SPEC_PATHS."
    expect:
      frontmatter:
        source_path:
          - "src/eidos/vcs/security_impact.py"
      body:
        contains:
          - "security_impact"
          - "compute_security_impact"
  - operation: modify
    target: CMP-CLI-CONTEXT-COMMAND
    details: "Expose --envelope flag on eidos context in src/eidos/cli/context_command.py delegating directly to build_security_envelope_slice across bare invocations, --file, --component, --task, --uncommitted, --base/--head, --json, --path, and monorepo auto-routing."
    expect:
      body:
        contains:
          - "--envelope"
          - "build_security_envelope_slice"
  - operation: modify
    target: CMP-CLI-DRIFT-COMMANDS
    details: "Emit security_impact in _build_drift_json_payload and monorepo aggregation and render concise advisory security-impact output via format_security_impact_lines in src/eidos/cli/drift_commands.py (staying < 1,200 LOC)."
    expect:
      body:
        contains:
          - "security_impact"
  - operation: modify
    target: CMP-CLI-SPEC-COMMANDS
    details: "Update eidos spec create (16 creatable living spec types including security) and eidos spec schema (18 bundled v1 schemas) help text and documentation in src/eidos/cli/spec_commands.py."
    expect:
      body:
        contains:
          - "16"
          - "18"
          - "security"
  - operation: modify
    target: CMP-CLI-INIT-COMMAND
    details: "Update eidos init next-step guidance in src/eidos/cli/init_command.py to surface scaffolded eidos/security.md alongside eidos/system.md."
    expect:
      body:
        contains:
          - "security.md"
  - operation: modify
    target: CTR-EIDOS-CLI
    details: "Bump CTR-EIDOS-CLI MINOR version from 4.5.0 to 4.6.0 and document eidos context --envelope, eidos drift security_impact, eidos spec create security (16 creatable living types) / schema (18 bundled schemas), and default eidos/security.md scaffolding in eidos init."
    expect:
      frontmatter:
        version: "4.6.0"
      body:
        contains:
          - "--envelope"
          - "security_impact"
          - "eidos/security.md"
  - operation: modify
    target: CMP-PORTAL-GENERATOR
    details: "Collect decisions from ('tech/security', 'security') in _collect_portal_decisions (generator.py) and recognize SEC|TRUST|TB|OOS prefixes in mermaid.py across all 18 v1 specification types."
    expect:
      body:
        contains:
          - "tech/security"
          - "18"
  - operation: modify
    target: CMP-PORTAL-ASSETS
    details: "Categorize 'tech/security' under 'governance' ('Overview & Policies' -> 'Security Scope' subgroup between System Overview and Governance Policies) in catalogTree.ts, add 'tech/security': 'Security Scope' and SEC|TRUST|TB|OOS humanization in presentation.ts, and rebuild assets/portal/bundle.html.gz (<= 5 MiB uncompressed)."
    expect:
      body:
        contains:
          - "tech/security"
          - "Security Scope"
  - operation: modify
    target: SCR-PORTAL-CATALOG
    details: "Document the Security Scope subgroup under Overview & Policies in eidos/design/clients/web-portal/screens/portal-catalog.md."
    expect:
      body:
        contains:
          - "Security Scope"
  - operation: modify
    target: CNT-EIDOS-PLUGIN
    details: "Record DEC-PLUGIN-SECURITY-ENVELOPE-CALIBRATION, update skills/{eidos,eidos-spec,eidos-plan}/SKILL.md and assets/onboarding/agents-md.md with SEC-*, eidos context --envelope, the TB-* citation rule, and non-blocking [ENVELOPE-CHALLENGE] protocol within INV-PLUGIN-SKILL-SIZE-CEILING, bump assets/onboarding/VERSION and all 5 skills/*/SKILL.md metadata.version from 6.1.0 to 6.2.0, and sync .agents/skills/ and root AGENTS.md."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-PLUGIN-SECURITY-ENVELOPE-CALIBRATION"
      body:
        contains:
          - "DEC-PLUGIN-SECURITY-ENVELOPE-CALIBRATION"
          - "6.2.0"
          - "ENVELOPE-CHALLENGE"
  - operation: modify
    target: CMP-DOCS-CORE-CONCEPTS
    details: "Update docs/concepts/schema-glossary.md (18 schemas + tech/security taxonomy and schema-valid YAML example) and docs/concepts/living-specs.md for eidos/security.md."
    expect:
      body:
        contains:
          - "18-schema"
          - "tech/security"
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
    details: "Update docs/guides/cli.md with eidos context --envelope, eidos drift security_impact, eidos init security.md scaffolding, and eidos spec create security (16 creatable types) / schema (18 bundled schemas)."
    expect:
      body:
        contains:
          - "--envelope"
          - "security_impact"
  - operation: modify
    target: CAP-LIVING-SPEC-ENGINE
    details: "Bump CAP-LIVING-SPEC-ENGINE from 1.37.0 to 1.38.0, register INV-SECURITY-SPEC-SCHEMA-AND-SINGLETON, and update INV-SPEC-VALIDATION and INV-DOCS-SYNCHRONIZATION from 17 to 18 schemas."
    expect:
      frontmatter:
        version: "1.38.0"
        technical.invariants.id:
          - "INV-SECURITY-SPEC-SCHEMA-AND-SINGLETON"
      body:
        contains:
          - "INV-SECURITY-SPEC-SCHEMA-AND-SINGLETON"
  - operation: add
    target: INV-SECURITY-SPEC-SCHEMA-AND-SINGLETON
    details: "Bind INV-SECURITY-SPEC-SCHEMA-AND-SINGLETON on CAP-LIVING-SPEC-ENGINE to tests/test_security_spec.py::test_security_spec_schema_singleton_init_scaffolding_and_delta_mutations."
    expect:
      frontmatter:
        rule: "tech/security"
        test_binding: "tests/test_security_spec.py::test_security_spec_schema_singleton_init_scaffolding_and_delta_mutations"
  - operation: modify
    target: INV-SPEC-VALIDATION
    details: "Update INV-SPEC-VALIDATION schema count from 17 to 18 specification types (16 creatable living types plus delta/mutation and agent/memory)."
    expect:
      frontmatter:
        rule: "18"
  - operation: modify
    target: INV-DOCS-SYNCHRONIZATION
    details: "Update INV-DOCS-SYNCHRONIZATION schema count from 17 to 18 bundled v1 schemas."
    expect:
      frontmatter:
        rule: "18"
  - operation: modify
    target: CAP-AST-CODE-GRAPH
    details: "Bump CAP-AST-CODE-GRAPH from 1.29.0 to 1.30.0 and register INV-SECURITY-GRAPH-CONTEXT-AND-ENVELOPE."
    expect:
      frontmatter:
        version: "1.30.0"
        technical.invariants.id:
          - "INV-SECURITY-GRAPH-CONTEXT-AND-ENVELOPE"
      body:
        contains:
          - "INV-SECURITY-GRAPH-CONTEXT-AND-ENVELOPE"
  - operation: add
    target: INV-SECURITY-GRAPH-CONTEXT-AND-ENVELOPE
    details: "Bind INV-SECURITY-GRAPH-CONTEXT-AND-ENVELOPE on CAP-AST-CODE-GRAPH to tests/test_security_context.py::test_security_graph_edges_context_budget_and_envelope_mode."
    expect:
      frontmatter:
        rule: "secures_boundary"
        test_binding: "tests/test_security_context.py::test_security_graph_edges_context_budget_and_envelope_mode"
  - operation: modify
    target: CAP-DRIFT-DETECTION
    details: "Bump CAP-DRIFT-DETECTION from 1.26.0 to 1.27.0 and register INV-DRIFT-SECURITY-IMPACT-ADVISORY."
    expect:
      frontmatter:
        version: "1.27.0"
        technical.invariants.id:
          - "INV-DRIFT-SECURITY-IMPACT-ADVISORY"
      body:
        contains:
          - "INV-DRIFT-SECURITY-IMPACT-ADVISORY"
  - operation: add
    target: INV-DRIFT-SECURITY-IMPACT-ADVISORY
    details: "Bind INV-DRIFT-SECURITY-IMPACT-ADVISORY on CAP-DRIFT-DETECTION to tests/test_security_drift.py::test_drift_security_impact_advisory_and_snapshot_isolation."
    expect:
      frontmatter:
        rule: "security_impact"
        test_binding: "tests/test_security_drift.py::test_drift_security_impact_advisory_and_snapshot_isolation"
  - operation: modify
    target: CAP-LIVING-WEB-PORTAL
    details: "Bump CAP-LIVING-WEB-PORTAL from 1.15.0 to 1.16.0 and register INV-PORTAL-SECURITY-SPEC-COMPATIBILITY."
    expect:
      frontmatter:
        version: "1.16.0"
        technical.invariants.id:
          - "INV-PORTAL-SECURITY-SPEC-COMPATIBILITY"
      body:
        contains:
          - "INV-PORTAL-SECURITY-SPEC-COMPATIBILITY"
  - operation: add
    target: INV-PORTAL-SECURITY-SPEC-COMPATIBILITY
    details: "Bind INV-PORTAL-SECURITY-SPEC-COMPATIBILITY on CAP-LIVING-WEB-PORTAL to tests/test_portal.py::test_portal_security_spec_decisions_and_catalog_compatibility."
    expect:
      frontmatter:
        rule: "Security Scope"
        test_binding: "tests/test_portal.py::test_portal_security_spec_decisions_and_catalog_compatibility"
  - operation: modify
    target: CAP-AGENT-ADAPTER
    details: "Bump CAP-AGENT-ADAPTER from 3.4.0 to 3.5.0 and register INV-PLUGIN-SKILL-SECURITY-ENVELOPE-PROTOCOL."
    expect:
      frontmatter:
        version: "3.5.0"
        technical.invariants.id:
          - "INV-PLUGIN-SKILL-SECURITY-ENVELOPE-PROTOCOL"
      body:
        contains:
          - "INV-PLUGIN-SKILL-SECURITY-ENVELOPE-PROTOCOL"
  - operation: add
    target: INV-PLUGIN-SKILL-SECURITY-ENVELOPE-PROTOCOL
    details: "Bind INV-PLUGIN-SKILL-SECURITY-ENVELOPE-PROTOCOL on CAP-AGENT-ADAPTER to tests/test_plugin.py::test_skill_security_envelope_and_challenge_protocol."
    expect:
      frontmatter:
        rule: "ENVELOPE-CHALLENGE"
        test_binding: "tests/test_plugin.py::test_skill_security_envelope_and_challenge_protocol"
---
# SpecDelta: Add First-Class Security Scope Specification and Envelope Slicing

## Problem Statement

AI coding agents and automated diff reviewers routinely generate high-volume false-positive security findings—treating local developer CLIs as multi-tenant network services, demanding same-user kernel TOCTOU choreography, or proposing custom parser WAFs—because repository security boundaries, trust assumptions, and out-of-scope threat classes are either undocumented or buried in unstructured prose inside `eidos/system.md`.

Even after `DEC-SYS-PROPORTIONAL-SECURITY-ENVELOPE` was added as prose in `eidos/system.md`, the Eidos engine lacks a machine-validated schema, graph edges, budget-safe context slicing, independent auditor envelope mode, and diff-time boundary crossing detection to propagate security scope deterministically to every agent and reviewer.

## Proposed Specification Changes

### 1. First-Class Singleton Security Specification (`tech/security`, `SEC-*`, `CNT-EIDOS-CORE`)

- **Taxonomy Clarity**: Eidos now ships **18 bundled v1 schemas** (16 creatable living specification types via `eidos spec create`, plus `delta/mutation` via `eidos delta create` and `agent/memory` via `eidos memory add`) and **20 prefixes** in `ENTITY_PREFIX_REGISTRY` (18 schema-backed + `INV-` + `DEC-`).
- **Canonical File & Singleton Rule**: `eidos/security.md` (`type: tech/security`, `id: SEC-*`, e.g., `SEC-EIDOS`), strictly singleton per spec root (mirroring `eidos/system.md`).
- **Strict v1 Schema (`assets/schemas/v1/tech/security.schema.yaml`)**: `additionalProperties: false` everywhere:
  - Required top-level keys: `type` (`const: "tech/security"`), `id` (`^SEC-[A-Z0-9_-]+$`), `title` (`non_empty_string`), `status` (`lifecycle_status`), `operating_envelope`, `trusted`, `trust_boundaries`, `out_of_scope`. Optional: `version` (`semver`), `decisions` (`array<decision>`).
  - `operating_envelope` (`additionalProperties: false`, required: `[deployment_model, privilege_model]`):
    - `deployment_model`: non-empty array (`minItems: 1`) of slugs (`^[a-z0-9_-]+$`)
    - `privilege_model`: `non_empty_string`
    - `multi_tenant` (optional): `boolean`
    - `network_exposure` (optional): slug (`^[a-z0-9_-]+$`)
  - `trusted` (empty `[]` permitted across all `lifecycle_status` values so `status: draft` init and boundary-free libraries validate cleanly): items (`additionalProperties: false`, required: `[id, subject, precondition]`):
    - `id` (`^TRUST-[A-Z0-9_-]+$`), `subject` (`non_empty_string`), `precondition` (`non_empty_string`), optional `scope` (`array<security_target_ref>`). Omitted or empty `scope` means **system-wide global assumption**.
  - `trust_boundaries` (empty `[]` permitted across all `lifecycle_status` values): items (`additionalProperties: false`, required: `[id, title, untrusted_inputs, targets, controls]`):
    - `id` (`^TB-[A-Z0-9_-]+$`), `title` (`non_empty_string`), `untrusted_inputs` (`minItems: 1` `non_empty_string`), `targets` (`minItems: 1` `security_target_ref`), `controls` (`non_empty_string`), optional `policies` (`array<policy_ref>`), optional `invariants` (`array<invariant_ref>`).
  - `out_of_scope` (empty `[]` permitted across all `lifecycle_status` values): items (`additionalProperties: false`, required: `[id, threat, reason]`):
    - `id` (`^OOS-[A-Z0-9_-]+$`), `threat` (`non_empty_string`), `reason` (`non_empty_string`), optional `delegated_to` (`non_empty_string`).
- **Shared Schema `$defs` (`assets/schemas/v1/common/defs.yaml`)**: Add `security_ref` (`SEC-*` / `tech/security`), `security_target_ref` (`SYS|ARCH|DOM|CAP|CNT|CMP|CTR|DS|UIC|SCR|CLT|FLOW` / `.md`), and `invariant_ref` (`^INV-[A-Z0-9_-]+$` with `x-eidos-ref: { target_types: [invariant], prefixes: [INV-], entity_label: invariant }`; `references.py::index_catalog_and_sibling_entities` already populates all `INV-*` into `catalog_ids` with `entity_types[inv.id] = "invariant"`).
- **Elaborate 9-Section Body Template (`assets/schemas/v1/tech/security.template.md`)**: Single-pass `{heading}` placeholder (`render_spec_template("tech/security", heading=sec_heading)`), strictly compliant with Eidos Markdown dialect (`markdown_dialect`) and QuickJS `mermaid_validator`, 100% project-agnostic (`INV-ENGINE-GENERICITY`; add `SEC-EIDOS(?:-\d+)?` to `tests/test_scaffolder.py::test_engine_genericity_zero_self_references`), scaffolded **by default** on `eidos init` and via `eidos spec create security SEC-<NAME> --title "..."`:
  1. Security Posture & Deployment Reality (execution/privilege model, privilege equivalence principle, proportionality standard)
  2. Trust Boundary Architecture & Validation Chokepoints (valid Mermaid v12 `flowchart LR` + Single-Chokepoint Rule)
  3. Actor & Principal Trust Matrix (GFM table)
  4. Input, Asset & Surface Classification (GFM table covering all 8 classic false-positive surfaces: filesystem/paths/symlinks, env/shell/CLI args, network/HTTP/browser/localhost, serialization/markup/parsers, subprocesses, persistence/caches/state, secrets/credentials, build/CI/supply chain)
  5. In-Scope Trust Boundaries (`TB-*`)
  6. Explicit Trust Assumptions (`TRUST-*`) & Invalidation Preconditions
  7. Out-of-Scope Threat Classes (`OOS-*`) & Delegated Controls
  8. Adversarial Review Calibration: Report vs. Do Not Report (GFM table + explicit `TB-*` citation rule + non-blocking `[ENVELOPE-CHALLENGE]` `> [!IMPORTANT]` callout)
  9. Scope-Change Triggers & Maintenance
- **Models, Validation, Scaffolding, Init & Delta Mutations**:
  - `CMP-DOMAIN-MODELS` (`src/eidos/core/spec/models.py`): Register `"SEC-": ("security", "tech/security", "tech/security.schema.yaml")` in `ENTITY_PREFIX_REGISTRY` (20 prefixes, 18 schemas). In `infer_entity_type_from_path`, guard root-only strictly with `if stem_upper == "SECURITY" and not dir_parts: return ("SEC-", "tech/security", "SEC-SECURITY")` so nested files such as `eidos/design/security.md` are never misclassified. Add typed Pydantic models `OperatingEnvelopeModel`, `TrustedAssumptionModel`, `TrustBoundaryModel`, and `OutOfScopeThreatModel` onto `FrontmatterModel`.
  - `CMP-ASSET-LOCATOR` (`src/eidos/core/workspace/assets.py`): Register `"tech/security"` and `"security"` -> `"tech/security.template.md"`.
  - `CMP-SPEC-VALIDATOR` (`src/eidos/core/spec/references.py`):
    - Add the 7 new `tech/security` prose keys (`privilege_model`, `subject`, `precondition`, `untrusted_inputs`, `controls`, `threat`, `delegated_to`) to `_PROSE_FM_KEYS` so `.md` globs or filenames in security prose (e.g., `untrusted_inputs: ["eidos/**/*.md"]`, `delegated_to: "SECURITY.md"`) never false-positive in `check_dict_references`.
    - In `validate_architectural_invariants`: (1) for `dtype == "tech/security"`, enforce canonical singleton placement `rel_to_spec == ("security.md",)` when `doc.file_path.suffix.lower() == ".md" and root_dir is not None` and `res_doc.is_relative_to(res_spec_root)` (blocking error via `_record_err`), and enforce document-local uniqueness across `trusted[].id`, `trust_boundaries[].id`, and `out_of_scope[].id` (blocking error via `_record_err`); (2) for `dtype == "delta/mutation"`, enforce an **intentional singleton `tech/security` guard** rejecting `operation in ("remove", "deprecate")` whenever `effective_target_upper.startswith("SEC-")` (covering both `SEC-*` IDs and path targets resolving to `eidos/security.md` via `infer_entity_type_from_path`).
    - In `index_catalog_and_sibling_entities`: enforce at most one `tech/security` document per spec root (blocking error in `report.broken_references`), and register `TRUST-*`/`TB-*`/`OOS-*` IDs in `catalog_ids` (checking global uniqueness without polluting `report.entity_index`).
  - `CMP-LIFECYCLE-SCAFFOLDER` (`scaffolder.py`, `spec_schema_info.py`):
    - Support `create_spec("security", ...)` writing singleton `eidos/security.md` (`dest_dir_resolved == eidos_resolved`, rejecting duplicate `tech/security` specs) with `status: "draft"`, default `operating_envelope: {"deployment_model": ["service"], "privilege_model": "TBD — define execution user, IAM/OS privilege model, and privilege equivalence before marking active."}`, `trusted: []`, `trust_boundaries: []`, `out_of_scope: []`, and rendered `tech/security.template.md`.
    - Update `get_spec_schema_info` across all 18 v1 schemas (`_synthesize_example_value` synthesizes schema-valid `SEC-EXAMPLE`, `TRUST-EXAMPLE`, `TB-EXAMPLE`, `OOS-EXAMPLE`, `CNT-EXAMPLE`).
  - `CMP-REPO-INITIALIZER` (`src/eidos/core/lifecycle/initializer.py`):
    - Default `operating_envelope` matches `create_spec("security", ...)` (`deployment_model: ["service"]`, `privilege_model: "TBD — define execution user, IAM/OS privilege model, and privilege equivalence before marking active."`, empty `trusted: []`, `trust_boundaries: []`, `out_of_scope: []`).
    - Matrix across `--title` and `--force`:
      - Fresh repo **with** `--title`: creates `system.md` (`SYS-<SLUG>`) and `security.md` (`SEC-<SLUG>`, stripping leading `SYS-`/`SEC-` from `<SLUG>`, title `"<title> Security Scope"`).
      - Fresh repo **without** `--title`: creates 0-byte `system.md` and populated `security.md` (`SEC-<REPO_DIR_SLUG>` where `<REPO_DIR_SLUG>` = `re.sub(r"[^A-Z0-9_-]+", "-", repo_root.name.upper()).strip("-_") or "SYSTEM"`, stripping leading `SYS-`/`SEC-`; title `"<safe_repo_name> Security Scope"` where `<safe_repo_name>` = `" ".join(re.sub(r"[^A-Za-z0-9 _.-]+", " ", repo_root.name).split()) or "System"`).
      - Existing repo **without** `--force`: fails closed (existing `non_cache_entries` check rejects re-init).
      - Existing repo **with** `--force` and **without** `--title`: preserves pre-existing `system.md` AND preserves pre-existing `security.md` untouched (scaffolding `security.md` only if missing and tracking it in `newly_created_files` for full atomic rollback on failure).
      - Existing repo **with** `--force` **with** `--title`: overwrites both `system.md` and `security.md` with the new titled drafts.
    - Pre-validate `sec_file` in memory via `validate_document(..., check_mermaid=False)` before mutating disk (avoiding 2x QuickJS startup overhead per `init_repository` call while `validate_directory(eidos_dir)` still executes full QuickJS Mermaid verification immediately after write and rolls back atomically on any failure).
  - `CMP-DELTA-ENGINE` (`delta_baseline.py`, `delta_verifier.py`) + `assets/schemas/v1/delta/delta.schema.yaml`:
    - Add `SEC` / `tech/security` / `SEC-` to `delta.schema.yaml` `mutations[].target`; both `SEC-*` IDs and `eidos/security.md` paths are supported for `add | modify` with `expect.frontmatter`.
    - Add `"security.md"` to `_EIDOS_ROOT_SPEC_FILES` in `delta_baseline.py`.
    - In `delta_verifier.py`: (1) reject `op in ("remove", "deprecate")` when `entity_kind == "security"` (including path targets resolving to `eidos/security.md` via `infer_entity_type_from_path`) with `status = "UNSUPPORTED_ACTION"`; (2) add `"tech/security"` to `excluded_neighbor_types` in `detect_delta_conflicts` so unrelated concurrent SpecDeltas touching two targets of `SEC-EIDOS` never false-positive collide on 1-hop `SEC-EIDOS`.
  - `CNT-EIDOS-CORE`: Record `DEC-CORE-FIRST-CLASS-SECURITY-SCOPE-SPEC` documenting singleton `eidos/security.md`, distinct security edge `rel_type`s, and why `SEC-*` stays out of `SYSTEM_LEVEL_SPEC_PATHS`, `PRIMARY_TASK_SLICE_ENTITY_TYPES`, and `detect_delta_conflicts` 1-hop neighbors.

### 2. Knowledge Graph Sync, Context Slicing & `--envelope` Auditor Mode (`CNT-EIDOS-INDEX`, `CNT-EIDOS-CLI`)

- **Knowledge Graph & Sync (`CMP-INCREMENTAL-SYNC-ENGINE`, `CMP-GRAPH-TRAVERSAL-ENGINE`)**:
  - `spec_edges.py`: Add private helper `_build_security_fts_fields(fm: dict[str, Any]) -> tuple[str, str]` returning `(jtbd_or_rule_text, keywords_text)` where `jtbd_or_rule_text` joins `operating_envelope.privilege_model`, `trust_boundaries[].{title,controls}`, `trusted[].{subject,precondition}`, and `out_of_scope[].{threat,reason}`, and `keywords_text` joins `TRUST-*`/`TB-*`/`OOS-*` IDs + `operating_envelope.{deployment_model,network_exposure}` + `trust_boundaries[].untrusted_inputs` + `out_of_scope[].delegated_to`. Call it from `write_phases.py::_build_spec_fts_fields` in `<= 7` net lines so `write_phases.py` (currently 1,191 LOC) remains strictly `< 1,200` LOC.
  - `spec_edges.py::rebuild_spec_edges`: Emit 4 distinct `declared_spec` edge `rel_type`s (never reusing `asserts` or `governed_by`, naturally deduplicated per `(source_id, target_id, rel_type)` upsert): `secures_boundary` (`trust_boundaries[].targets`), `trusts_scope` (`trusted[].scope`), `enforces_policy` (`trust_boundaries[].policies`), and `enforces_invariant` (`trust_boundaries[].invariants`). Add all 4 to incremental eviction `rel_type IN (...)` lists and add `'tech/security'` to `WHERE type IN ('design/client', 'tech/architecture', 'tech/security')`.
  - `traversal_impact.py`: Add `"tech/security"` to `stop_expand_types` in `execute_k_hop_traversal` so singleton `SEC-*` never fans out depth >= 2 blast-radius traversals across unrelated containers/components (while `execute_incoming_references` keeps `SEC-*` edges visible to `RemovalAuditor`).
  - `fts_query.py` and `storage_schema.py`: Unchanged (`fts_query.py` auto-inherits `SEC-` via `ENTITY_PREFIX_REGISTRY` while keeping `"tech/security"` out of `PRIMARY_TASK_SLICE_ENTITY_TYPES`; `storage_schema.py` indexes `eidos/security.md` via mtime/SHA-256 sync with zero migration).
- **Shared Target Expansion & Boundary Matching (`src/eidos/core/index/context/security.py`)**:
  - Define canonical helpers `expand_security_scope_targets(conn, seed_entity_ids)` and `match_security_boundaries(sec_doc, expanded_targets)` in `src/eidos/core/index/context/security.py` (reused identically by `attach_security_context`, `build_security_envelope_slice`, and `src/eidos/vcs/security_impact.py`):
    - Given seed entity IDs across any of the 12 `security_target_ref` prefixes (`SYS|ARCH|DOM|CAP|CNT|CMP|CTR|DS|UIC|SCR|CLT|FLOW`), expand upward via indexed `entities`/`edges`: `CMP-*` -> owning `CNT-*`, `DOM-*`, implementing `CAP-*`, and parent `CNT-*`'s provided/consumed `CTR-*`; `CNT-*` -> `DOM-*`, provided/consumed `CTR-*`, and referencing `CAP-*`; `UIC-*`/`SCR-*`/`FLOW-*`/`CLT-*`/`DS-*` -> owning `DS-*`/`CLT-*`/`CNT-*`; plus active root `SYS-*`/`ARCH-*` whenever `seed_entity_ids` is non-empty.
    - A `TB-*` boundary matches when `set(tb.targets) & expanded_targets` is non-empty (recording sorted `matched_targets`). A `TRUST-*` entry matches when `tb.scope` is omitted/empty (global assumption) OR `set(trust.scope) & expanded_targets` is non-empty.
- **Budget-Safe `eidos context` (`CMP-TIERED-CONTEXT-COMPRESSOR`)**:
  - Wire `attach_security_context(...)` inside `src/eidos/core/index/context/rank.py::_assemble_and_rank_context_slice` (417 LOC) right alongside `attach_context_memories`.
  - Wire explicit `-c SEC-*` and `-f eidos/security.md` seed handling in `src/eidos/core/index/context/resolve.py` (keeping `resolve.py < 1,200` LOC via a helper call into `context/security.py`).
  - **Implicit vs. Explicit Attachment & `status: draft` Skip Rule**:
    - On **implicit** queries (`attach_security_context`): omit `security` on `anchor` tier, on Honest Empty Slices (`not has_arch_matches`), AND whenever the repo's `tech/security` doc has `status != "active"` with empty `trusted`, `trust_boundaries`, and `out_of_scope` (so fresh `eidos init` empty draft stubs never pollute implicit `eidos context` slices or existing `test_context.py` fixtures). On `guardrails`/`deep` with an active (or populated draft) `SEC-*`, attach `security` **even when `crossed_boundaries` is empty** so `operating_envelope` and `out_of_scope` still suppress false positives.
    - On **explicit** `-c SEC-*` or `-f eidos/security.md` queries: ALWAYS attach `security` (including `draft` specs and `anchor` tier, bypassing the Honest Empty Slice gate).
  - **Exact `TieredContextSlice.security` Payload & Stage-0 Budget Precedence**:
    - Full (`_compact_security = False`): `{"id": str, "status": str, "file_path": str, "operating_envelope": dict, "crossed_boundaries": [{"id", "title", "matched_targets", "controls"}], "out_of_scope": [{"id", "threat"} on guardrails; {"id", "threat", "reason", "delegated_to"?} on deep], "trusted" (deep/explicit only): [{"id", "subject", "precondition"}]}`.
    - Compact (`_compact_security = True`, Stage-0 downgrade): `{"id": str, "file_path": str, "operating_envelope": dict, "crossed_boundaries": [{"id", "title", "matched_targets"}], "out_of_scope_ids": list[str]}`.
    - Track `security` and `_compact_security` in `TieredContextSlice._state_signature()`; omit `"security"` in `to_dict()` and `to_markdown()` when `None`; render compact `## Security Scope (<id>)` in `to_markdown()` when present.
    - In `render.py::enforce_token_budget`: Stage 0 downgrades `_compact_security = True` and if still over budget temporarily stashes `security = None` BEFORE evicting any primary component, `INV-*`, `POL-*`, or anchored `MEM-*`; after Stage 3 settles, backfills full (else compact) `security` strictly if remaining headroom fits inside `tier_budget` (ahead of `co_changed_files`), guaranteeing **0% displacement** of primary components/invariants/policies/anchored memories.
- **Independent Auditor Mode `eidos context --envelope` (`CMP-TIERED-CONTEXT-COMPRESSOR`, `CMP-CLI-CONTEXT-COMMAND`, `CTR-EIDOS-CLI`)**:
  - Invoked directly via `build_security_envelope_slice(idx, files=..., component=..., task=..., diff_label=...)` from `context_command.py` (keeping `CMP-GRAPH-STORAGE` / `graph_index.py` unchanged).
  - **Exact `SecurityEnvelopeSlice` JSON Contract** (zero component design prose, `DEC-*`, `capabilities`, `contracts` bodies, `memories`, or `co_changed_files`):
    - `query`: `{"files": list[str] | None, "component": str | None, "task": str | None}` (plus `"diff": str` on `--uncommitted`/`--base`)
    - `security_spec`: `{"id": str, "title": str, "status": str, "file_path": str} | None`
    - `security_spec_path`: `str | None`
    - `operating_envelope`: `{"deployment_model": list[str], "privilege_model": str, "multi_tenant"?: bool, "network_exposure"?: str} | None`
    - `touched_entities`: `list[{"id": str, "type": str, "title": str, "container"?: str}]`
    - `crossed_boundaries`: `list[{"id": str, "title": str, "untrusted_inputs": list[str], "targets": list[str], "matched_targets": list[str], "controls": str, "policies": list[str], "invariants": list[str]}]`
    - `trusted`: `list[{"id": str, "subject": str, "precondition": str, "scope": list[str]}]`
    - `out_of_scope`: `list[{"id": str, "threat": str, "reason": str, "delegated_to"?: str}]`
    - `policies`: `list[{"id": str, "title": str, "severity": str, "file_path": str}]` (resolved from `crossed_boundaries[].policies`, deduplicated, sorted by `id`)
    - `invariants`: `list[{"id": str, "rule": str, "test_binding": str | None, "owner_id": str}]` (resolved from `crossed_boundaries[].invariants`, deduplicated, sorted by `id`)
  - **Exact Markdown Contract (`to_markdown()`)**: Sections `# Security Envelope: <id> (<status>)` (or `No security specification (eidos/security.md) found.`), `## Operating Envelope`, `## Touched Entities`, `## Crossed Trust Boundaries (TB-*)`, `## Explicit Trust Assumptions (TRUST-*)`, `## Out-of-Scope Threats (OOS-*)`, `## Bound Security Policies & Invariants`, and `> Source: <security_spec_path>`.
  - **Edge-Case Semantics**:
    - Missing `eidos/security.md` (or clean rootless monorepo): exit 0, `security_spec: None`, `security_spec_path: None`, `operating_envelope: None`, empty lists.
    - Bare `eidos context --envelope` (no `-f/-c/-t/-u/-b`): exit 0, returns full repo envelope (`touched_entities: []`, all `TB-*` with `matched_targets: []`, all `TRUST-*`, all `OOS-*`, plus all `policies`/`invariants` referenced by those `TB-*`).
    - Clean single-repo `--uncommitted` / `--base` diff: loads `idx` and returns `SecurityEnvelopeSlice` (never `TieredContextSlice`) with the repo's `security_spec`, `operating_envelope`, unscoped `trusted`, `out_of_scope`, and `touched_entities: []` / `crossed_boundaries: []`.
    - `--base`/`--head`: collects diff files via `get_git_diff_files` and evaluates against working-tree `idx` (same as standard `eidos context --base`).
    - Multi-subproject monorepo: follows `context_command.py` routing (auto-routes single dirty subproject, fails closed with `discovered_subprojects` when `-f`/`-u`/`-b` spans multiple subprojects).
    - `--tier`, `--semantic/--no-semantic`, `--cochange/--no-cochange`: accepted and ignored in `--envelope` mode (never truncates `crossed_boundaries` or `out_of_scope`).
  - Bump `CTR-EIDOS-CLI` MINOR version from `4.5.0` to `4.6.0` and regenerate `tests/fixtures/cli_command_tree.json`.

### 3. Drift Engine Advisory `security_impact` (`CNT-EIDOS-VCS`, `CNT-EIDOS-CLI`)

- Add acyclic `< 1,200` LOC leaf `src/eidos/vcs/security_impact.py` (`compute_security_impact`, added to `CMP-DRIFT-DETECTOR.source_path`) reusing `expand_security_scope_targets` and `match_security_boundaries` from `eidos.core.index.context.security` inside snapshot-isolated `eval_eidos`/`idx` (`INV-DRIFT-SHALLOW-AND-COMMIT-TREE-FIDELITY`, `INV-DRIFT-LIVE-VS-SNAPSHOT-EQUIVALENCE`).
- **Exact `DriftCheckResult.security_impact` Schema**:
  - Present whenever a `tech/security` spec exists in `eval_eidos`: `{"security_spec": str, "security_spec_path": str, "security_spec_modified": bool, "crossed_boundaries": [{"id": str, "title": str, "matched_targets": list[str], "controls": str}]}`.
  - When `eidos/security.md` is absent in `eval_eidos` AND NOT deleted in the diff: `None` (serialized as `"security_impact": null` in `_build_drift_json_payload`).
  - When the diff **deletes** `eidos/security.md`: `{"security_spec": None, "security_spec_path": "<rel_path>", "security_spec_modified": True, "crossed_boundaries": []}`.
- **Quiet Rich Output (`format_security_impact_lines` in `src/eidos/vcs/report.py`)**: Emits `[]` (prints nothing) when `security_impact is None` OR when `crossed_boundaries` is empty AND `security_spec_modified` is `False`; prints concise advisory lines when boundaries are crossed or `eidos/security.md` was modified/deleted (keeps `drift_commands.py` strictly `< 1,200` LOC).
- **Monorepo Aggregation (`drift_commands.py`)**: Each `monorepo_projects[]` item carries its project-prefixed `security_impact`; top-level `"security_impact"` is `None` if all projects are `None`, else `{"security_spec_modified": bool, "crossed_boundaries": [...]}` with `project_root` path-prefixed items.
- **Strictly Non-Blocking & Drift-Isolated**: Never flips `is_clean`, `drift_detected`, or `--fail-on-warnings`; `eidos/security.md` remains excluded from `SYSTEM_LEVEL_SPEC_PATHS` (`structural.py` unchanged).

### 4. Minimal First-Class Portal Compatibility (`CNT-EIDOS-PORTAL`, `SCR-PORTAL-CATALOG`)

- `CMP-PORTAL-GENERATOR`: Add `("tech/security", "security")` to `_collect_portal_decisions` (`generator.py`) and add `SEC|TRUST|TB|OOS` to `_ENTITY_PREFIX_RE` and `_RAW_INLINE_ID_RE` (`mermaid.py`, strictly for ID-stripping/humanization, never creating broken page links for sub-IDs).
- `CMP-PORTAL-ASSETS` + `SCR-PORTAL-CATALOG`:
  - `catalogTree.ts`: Add `"tech/security"` to `SPEC_CATEGORIES` `"governance"` (`Overview & Policies`), AND explicitly filter `const securitySpecs = catSpecs.filter((s) => s.type === "tech/security")` inside `buildCatalogHierarchy`'s `cat.id === "governance"` branch to emit a `"Security Scope"` parent-spec subgroup (`ShieldCheck` icon, badge `"Security Scope"`, `parentSpec: sec`, `specs: []`) ordered between `System Overview` (`product/system`) and `Governance Policies` (`product/policy`) so `eidos/security.md` is visible in the Docs Reader sidebar and never lands in `"Unclassified / Invalid"`.
  - `presentation.ts`: Add `"tech/security": "Security Scope"` to `SPEC_TYPE_LABELS` and add `SEC|TRUST|TB|OOS` to `ENTITY_PREFIX_RE`, `RAW_ENTITY_ID_RE`, and `EMBEDDED_ENTITY_ID_RE` (pure humanization; no broken page links).
  - Rebuild `assets/portal/bundle.html.gz` (`<= 5 MiB` uncompressed; marked `linguist-generated=true`, so `CNT-EIDOS-PORTAL` needs no mutation). Zero changes to `portal-data.v1.schema.yaml` or `CTR-EIDOS-PORTAL`.

### 5. Dogfooding (`SEC-EIDOS`), Review Calibration Protocol, Agent Skills & Docs

- **Exact `TB-*` Citation Rule & `[ENVELOPE-CHALLENGE]` Protocol** (codified in `security.template.md` §8, `SEC-EIDOS`, `skills/eidos/SKILL.md`, and `skills/eidos-plan/SKILL.md`):
  - **`TB-*` Citation Rule**: Every security `[BLOCKER]` or `[WARNING]` in an adversarial review MUST cite the exact in-scope `TB-*` ID from `eidos/security.md` (`eidos context --envelope`) and demonstrate a concrete, reachable trigger path crossing that boundary. Threats covered by an active `TRUST-*` assumption or `OOS-*` exclusion MUST NOT be filed as `[BLOCKER]` or `[WARNING]`.
  - **`[ENVELOPE-CHALLENGE]` Protocol**: When an auditor believes a real vulnerability is masked by a stale `TRUST-*` assumption or overly broad `OOS-*` exclusion (e.g., a diff adds a network listener or multi-tenant surface), emit a strictly **non-blocking** `[ENVELOPE-CHALLENGE]` note naming the `TRUST-*` or `OOS-*` ID, the invalidated precondition or new attack surface, and recommending an update to `eidos/security.md` for human/architect review.
- **Exact Dogfood `SEC-EIDOS` Frontmatter (`eidos/security.md`)**:
  - `id: SEC-EIDOS`, `type: tech/security`, `title: "Eidos Security Scope & Proportional Threat Model"`, `status: active`, `version: "1.0.0"`.
  - `operating_envelope`: `deployment_model: [local-cli, devcontainer, ci-runner, static-portal]`, `privilege_model: "Single local OS developer or CI runner user with full repository read/write access; Eidos runs unprivileged with zero setuid/daemon privilege escalation."`, `multi_tenant: false`, `network_exposure: loopback-only`.
  - `trusted`: `TRUST-DEVELOPER-WORKSTATION` (scope: `[SYS-EIDOS]`), `TRUST-SAME-USER-PROCESSES` (scope: `[CNT-EIDOS-CORE, CNT-EIDOS-INDEX, CNT-EIDOS-VCS]`), `TRUST-HOST-ENVIRONMENT` (scope: `[CMP-PROJECT-RESOLVER, CMP-REPO-CONFIG]`), `TRUST-CONTAINER-ORCHESTRATOR` (scope: `[SYS-EIDOS]`).
  - `trust_boundaries`:
    - `TB-FORK-PR-CI-INPUTS`: targets `[CNT-EIDOS-CORE, CNT-EIDOS-VCS, CNT-EIDOS-INDEX]`, policies `[POL-GIT-SOURCE-OF-TRUTH]`, invariants `[INV-SPEC-VALIDATION, INV-WORKSPACE-CONTEXT-BOUNDARY, INV-MARKDOWN-LINEAR-TIME-SCANNING, INV-VCS-DRIFT-CONTAINMENT-AND-AST-PARITY]`.
    - `TB-PORTAL-LOCALHOST-HTTP`: targets `[CMP-PORTAL-SERVER, CTR-EIDOS-PORTAL]`, invariants `[INV-PORTAL-XSS-AND-SERVER-ISOLATION]`.
    - `TB-STATIC-PORTAL-XSS`: targets `[CMP-PORTAL-BUILDER, CMP-PORTAL-ASSETS, CMP-PORTAL-GENERATOR]`, invariants `[INV-PORTAL-XSS-AND-SERVER-ISOLATION, INV-PORTAL-DOCUMENT-MERMAID-RENDERING, INV-PORTAL-SAFE-BUILD-AND-MERMAID-FUZZ]`.
    - `TB-SUPPLY-CHAIN-RELEASE`: targets `[CNT-EIDOS-PLUGIN, CNT-EIDOS-CORE]`, policies `[POL-ZERO-AI-CALL-DEPENDENCY]`, invariants `[INV-DEVCONTAINER-FEATURE-CONFORMANCE]`.
  - `out_of_scope`: `OOS-SAME-USER-TOCTOU`, `OOS-SHELL-PWD-SMUGGLING`, `OOS-CUSTOM-PARSER-WAFS`, `OOS-MULTI-TENANT-SANDBOXING` (each with concrete `delegated_to`).
  - `decisions`: `[DEC-SYS-PROPORTIONAL-SECURITY-ENVELOPE]` (migrated out of `SYS-EIDOS`).
- **Skills & Onboarding (`CNT-EIDOS-PLUGIN`)**:
  - Update `skills/{eidos,eidos-spec,eidos-plan}/SKILL.md` and `assets/onboarding/agents-md.md` strictly within existing `INV-PLUGIN-SKILL-SIZE-CEILING` budgets — tighten existing prose in place on BOTH `skills/eidos-spec/SKILL.md` (currently 2,225/2,250 words) AND `assets/onboarding/agents-md.md` (currently 247/250 words, <= 320 rendered with monorepo paths).
  - Bump `assets/onboarding/VERSION` and all 5 `skills/*/SKILL.md` `metadata.version` from `6.1.0` to `6.2.0`, mirror `skills/` -> `.agents/skills/`, refresh root `AGENTS.md` via `project_agents_md_block`, and record `DEC-PLUGIN-SECURITY-ENVELOPE-CALIBRATION` on `CNT-EIDOS-PLUGIN`.
- **Docs (`CMP-DOCS-CORE-CONCEPTS`, `CMP-DOCS-USER-GUIDES`)**: Update `docs/concepts/schema-glossary.md` (18 schemas + `tech/security` YAML example), `docs/concepts/living-specs.md`, and `docs/guides/cli.md` (`POL-CONTINUOUS-DOCUMENTATION-SYNC`).

## Non-Goals

- **No dedicated top-level Portal Security tab/view (`#/security`) or `portal-data.v1.schema.yaml` / `CTR-EIDOS-PORTAL` wire expansion**: `CatalogView` Docs Reader already renders the 9-section Markdown and embedded Mermaid diagrams cleanly.
- **No SQLite `SCHEMA_VERSION` bump or `spec_embeddings` rebuild**: Incremental mtime/SHA-256 sync automatically indexes new or edited `eidos/security.md` files on warm caches while preserving `spec_embeddings` (`INV-INDEX-EMBEDDINGS-SCHEMA-PRESERVATION`).
- **No blocking drift failures on crossed trust boundaries**: `eidos drift` `security_impact` is strictly advisory.
- **No `INV-PLUGIN-SKILL-SIZE-CEILING` limit increases**: All skill and `agents-md.md` updates stay strictly inside existing ceilings via in-place prose tightening.
- **No runtime LLM calls (`POL-ZERO-AI-CALL-DEPENDENCY`)** and **no loosening of `POL-STATEMENT-TEST-COVERAGE`** (`> 90.0%` statement coverage per file under `src/eidos/`).
- **Facade Parity Guardrail (`INV-DECOMPOSED-CORE-PIPELINE-FACADES`)**: Every new top-level helper added to any `DECOMPOSED_FACADE_GROUPS` submodule (`references.py`, `write_phases.py`, `resolve.py`, `rank.py`, `render.py`, `delta_baseline.py`, `traversal_impact.py`, `spec_schema_info.py`) must either be `_`-prefixed or re-exported identically on its primary facade, and every decomposed module must stay strictly `< 1,200` LOC.

## Parallel Wave Ownership & Disjoint File Matrix

| Wave | Builder Slice | Owned Code / Asset / Test Paths (Disjoint) | Owning Specs Mutated |
| :--- | :--- | :--- | :--- |
| **Wave 1** | Core Schema, Validation, Lifecycle & Delta | `assets/schemas/v1/common/defs.yaml`, `assets/schemas/v1/tech/security.schema.yaml` (new), `assets/schemas/v1/tech/security.template.md` (new), `assets/schemas/v1/delta/delta.schema.yaml`, `src/eidos/core/workspace/assets.py`, `src/eidos/core/spec/models.py`, `src/eidos/core/spec/references.py`, `src/eidos/core/lifecycle/scaffolder.py`, `src/eidos/core/lifecycle/spec_schema_info.py`, `src/eidos/core/lifecycle/initializer.py`, `src/eidos/core/lifecycle/delta_baseline.py`, `src/eidos/core/lifecycle/delta_verifier.py`, `tests/test_security_spec.py` (new), `tests/test_validator.py`, `tests/test_scaffolder.py`, `tests/test_context.py` (registry count test only) | `CNT-EIDOS-CORE`, `CMP-DOMAIN-MODELS`, `CMP-ASSET-LOCATOR`, `CMP-SPEC-VALIDATOR`, `CMP-LIFECYCLE-SCAFFOLDER`, `CMP-REPO-INITIALIZER`, `CMP-DELTA-ENGINE`, `CAP-LIVING-SPEC-ENGINE`, `INV-SECURITY-SPEC-SCHEMA-AND-SINGLETON`, `INV-SPEC-VALIDATION`, `INV-DOCS-SYNCHRONIZATION` |
| **Wave 2A** | Index Sync & Blast-Radius Isolation | `src/eidos/core/index/sync/spec_edges.py`, `src/eidos/core/index/sync/write_phases.py`, `src/eidos/core/index/graph/traversal_impact.py`, `tests/test_security_graph_sync.py` (new) | `CMP-INCREMENTAL-SYNC-ENGINE`, `CMP-GRAPH-TRAVERSAL-ENGINE` (`CNT-EIDOS-INDEX` covered via child `CMP-*`) |
| **Wave 2B** | Context Slicing & `--envelope` Engine | `src/eidos/core/index/context/security.py` (new), `src/eidos/core/index/context/models.py`, `src/eidos/core/index/context/render.py`, `src/eidos/core/index/context/rank.py`, `src/eidos/core/index/context/resolve.py`, `src/eidos/core/index/context/__init__.py`, `tests/test_security_context.py` (new) | `CMP-TIERED-CONTEXT-COMPRESSOR`, `CAP-AST-CODE-GRAPH`, `INV-SECURITY-GRAPH-CONTEXT-AND-ENVELOPE` |
| **Wave 2C** | Drift `security_impact` Advisory (depends on Wave 2B's `context/security.py` helpers, or runs in parallel using the pinned helper signature) | `src/eidos/vcs/security_impact.py` (new), `src/eidos/vcs/drift.py`, `src/eidos/vcs/report.py`, `tests/test_security_drift.py` (new) | `CMP-DRIFT-DETECTOR`, `CAP-DRIFT-DETECTION`, `INV-DRIFT-SECURITY-IMPACT-ADVISORY` (`CNT-EIDOS-VCS` covered via child `CMP-*`) |
| **Wave 2D** | Minimal Portal Compatibility | `src/eidos/portal/generator.py`, `src/eidos/portal/mermaid.py`, `src/eidos/portal/frontend/src/components/views/catalog/catalogTree.ts`, `src/eidos/portal/frontend/src/lib/presentation.ts`, `assets/portal/bundle.html.gz` (`linguist-generated=true`), `src/eidos/portal/frontend/tests/presentation.test.ts`, `tests/test_portal.py` | `CMP-PORTAL-GENERATOR`, `CMP-PORTAL-ASSETS`, `SCR-PORTAL-CATALOG`, `CAP-LIVING-WEB-PORTAL`, `INV-PORTAL-SECURITY-SPEC-COMPATIBILITY` (`CNT-EIDOS-PORTAL` covered via child `CMP-*`) |
| **Wave 3** | CLI Integration, Contract & Command Tree | `src/eidos/cli/context_command.py`, `src/eidos/cli/drift_commands.py`, `src/eidos/cli/spec_commands.py`, `src/eidos/cli/init_command.py`, `tests/fixtures/cli_command_tree.json`, `tests/test_security_cli.py` (new) | `CMP-CLI-CONTEXT-COMMAND`, `CMP-CLI-DRIFT-COMMANDS`, `CMP-CLI-SPEC-COMMANDS`, `CMP-CLI-INIT-COMMAND`, `CTR-EIDOS-CLI` (`4.5.0 -> 4.6.0`; `CNT-EIDOS-CLI` covered via child `CMP-*`) |
| **Wave 4** | Dogfood `SEC-EIDOS`, Skills, Docs & Final Gate | `eidos/security.md` (new), `eidos/system.md`, `skills/{eidos,eidos-spec,eidos-plan,eidos-ops,eidos-memory}/SKILL.md`, `.agents/skills/**`, `assets/onboarding/VERSION`, `assets/onboarding/agents-md.md`, `AGENTS.md`, `docs/concepts/schema-glossary.md`, `docs/concepts/living-specs.md`, `docs/guides/cli.md`, `tests/test_plugin.py`, `tests/test_docs_sync.py` | `eidos/security.md` (`SEC-EIDOS`), `SYS-EIDOS`, `CNT-EIDOS-PLUGIN`, `CMP-DOCS-CORE-CONCEPTS`, `CMP-DOCS-USER-GUIDES`, `CAP-AGENT-ADAPTER`, `INV-PLUGIN-SKILL-SECURITY-ENVELOPE-PROTOCOL` (`CNT-EIDOS-DOCS` covered via child `CMP-*`) |

## Implementation Plan

1. **Wave 1 — Core Schema, Template, Models, Validator, Scaffolder, Initializer & Delta (`CNT-EIDOS-CORE`)**:
   - Add `security_ref`, `security_target_ref`, and `invariant_ref` to `assets/schemas/v1/common/defs.yaml` (covered via parent `CNT-EIDOS-CORE`).
   - Author `assets/schemas/v1/tech/security.schema.yaml` (`additionalProperties: false`, empty `trusted`/`trust_boundaries`/`out_of_scope` allowed) and elaborate 9-section `assets/schemas/v1/tech/security.template.md` (strict Eidos Markdown dialect + QuickJS-verified Mermaid v12 `flowchart LR` + all 8 classic false-positive surfaces + `TB-*` citation rule + `[ENVELOPE-CHALLENGE]` callout; zero Eidos-self IDs per `INV-ENGINE-GENERICITY`; covered via parent `CNT-EIDOS-CORE`).
   - Extend `assets/schemas/v1/delta/delta.schema.yaml` (`target` pattern, `x-eidos-ref.target_types`, `x-eidos-ref.prefixes`) with `SEC-*` / `tech/security` (covered via parent `CNT-EIDOS-CORE`).
   - Update `src/eidos/core/workspace/assets.py` (`CMP-ASSET-LOCATOR`) with `tech/security` and `security` template mappings.
   - Update `src/eidos/core/spec/models.py` (`CMP-DOMAIN-MODELS`) with `SEC-` in `ENTITY_PREFIX_REGISTRY` (20 prefixes, 18 schemas), root-only `stem_upper == "SECURITY" and not dir_parts` check in `infer_entity_type_from_path`, and `OperatingEnvelopeModel`, `TrustedAssumptionModel`, `TrustBoundaryModel`, `OutOfScopeThreatModel` on `FrontmatterModel`.
   - Update `src/eidos/core/spec/references.py` (`CMP-SPEC-VALIDATOR`, `< 1,200` LOC, private `_` helpers or facade re-exports) to add the 7 `tech/security` prose keys to `_PROSE_FM_KEYS`, enforce singleton `eidos/security.md` placement (when `root_dir is not None`) and at-most-one `tech/security` doc per spec root, enforce document-local and catalog-wide `TRUST-*`/`TB-*`/`OOS-*` ID uniqueness (without polluting `report.entity_index`), and enforce the singleton `tech/security` guard rejecting `remove`/`deprecate` on `SEC-*` or `eidos/security.md` targets in `delta/mutation`.
   - Update `src/eidos/core/lifecycle/scaffolder.py` and `src/eidos/core/lifecycle/spec_schema_info.py` (`CMP-LIFECYCLE-SCAFFOLDER`) for `create_spec("security", ...)` (singleton `eidos/security.md`, 16 creatable living spec types) and 18-schema introspection.
   - Update `src/eidos/core/lifecycle/initializer.py` (`CMP-REPO-INITIALIZER`) to scaffold `eidos/security.md` (`status: draft`, 9-section template) by default across the `--title`/`--force` matrix (pre-validating in-memory with `check_mermaid=False` to avoid duplicate QuickJS parses while `validate_directory` still enforces full Mermaid validation with atomic rollback).
   - Update `src/eidos/core/lifecycle/delta_baseline.py` (`_EIDOS_ROOT_SPEC_FILES`) and `src/eidos/core/lifecycle/delta_verifier.py` (`CMP-DELTA-ENGINE`) to reject `remove`/`deprecate` on `SEC-*` / `eidos/security.md` with `UNSUPPORTED_ACTION` and add `"tech/security"` to `excluded_neighbor_types` in `detect_delta_conflicts`.
   - Add `tests/test_security_spec.py::test_security_spec_schema_singleton_init_scaffolding_and_delta_mutations` (`INV-SECURITY-SPEC-SCHEMA-AND-SINGLETON`) and update `tests/test_validator.py`, `tests/test_scaffolder.py` (including `SEC-EIDOS(?:-\d+)?` in `test_engine_genericity_zero_self_references` and `system.md` + `security.md` init expectations), and `tests/test_context.py` (`17 -> 18`, `19 -> 20`).
   - Update living specs: `CNT-EIDOS-CORE` (`DEC-CORE-FIRST-CLASS-SECURITY-SCOPE-SPEC`), `CMP-DOMAIN-MODELS`, `CMP-ASSET-LOCATOR`, `CMP-SPEC-VALIDATOR`, `CMP-LIFECYCLE-SCAFFOLDER`, `CMP-REPO-INITIALIZER`, `CMP-DELTA-ENGINE`, and `CAP-LIVING-SPEC-ENGINE` (`1.37.0 -> 1.38.0`).
2. **Wave 2A — Knowledge Graph Sync & Blast-Radius Isolation (`CMP-INCREMENTAL-SYNC-ENGINE`, `CMP-GRAPH-TRAVERSAL-ENGINE`; `CNT-EIDOS-INDEX` covered via child `CMP-*`)**:
   - Add `_build_security_fts_fields(fm)` in `src/eidos/core/index/sync/spec_edges.py` and invoke it from `src/eidos/core/index/sync/write_phases.py` (`<= 7` net lines; strictly `< 1,200` LOC). Emit `secures_boundary`, `trusts_scope`, `enforces_policy`, and `enforces_invariant` edges in `rebuild_spec_edges` with matching eviction and `WHERE type IN ('design/client', 'tech/architecture', 'tech/security')`.
   - Add `"tech/security"` to `stop_expand_types` in `src/eidos/core/index/graph/traversal_impact.py` (`fts_query.py` and `storage_schema.py` unchanged).
   - Add `tests/test_security_graph_sync.py` and update `CMP-INCREMENTAL-SYNC-ENGINE` and `CMP-GRAPH-TRAVERSAL-ENGINE`.
3. **Wave 2B — Context Slicing & `--envelope` Engine (`CMP-TIERED-CONTEXT-COMPRESSOR`; `CNT-EIDOS-INDEX` covered via child `CMP-*`)**:
   - Create acyclic `< 1,200` LOC leaf `src/eidos/core/index/context/security.py` exposing `expand_security_scope_targets`, `match_security_boundaries`, `SecurityEnvelopeSlice`, `build_security_envelope_slice`, and `attach_security_context`.
   - Wire `attach_security_context` in `src/eidos/core/index/context/rank.py`, explicit `-c SEC-*`/`-f eidos/security.md` handling in `src/eidos/core/index/context/resolve.py` (`< 1,200` LOC), `security`/`_compact_security` in `models.py` (`_state_signature`, `to_dict`, `to_markdown`), Stage-0/post-Stage-3 headroom backfill in `render.py`, and re-exports on `context/__init__.py`.
   - Add `tests/test_security_context.py::test_security_graph_edges_context_budget_and_envelope_mode` (`INV-SECURITY-GRAPH-CONTEXT-AND-ENVELOPE`) covering graph edges, `status: draft` empty-stub skip vs explicit `SEC-*` query, Stage-0 0% invariant displacement, and `--envelope` JSON/Markdown contracts.
   - Update `CMP-TIERED-CONTEXT-COMPRESSOR` (`source_path` + `## Public Surface`) and `CAP-AST-CODE-GRAPH` (`1.29.0 -> 1.30.0`).
4. **Wave 2C — Drift `security_impact` Advisory (`CMP-DRIFT-DETECTOR`; `CNT-EIDOS-VCS` covered via child `CMP-*`)**:
   - Create acyclic `< 1,200` LOC leaf `src/eidos/vcs/security_impact.py` (`compute_security_impact`, reusing `expand_security_scope_targets` and `match_security_boundaries` inside snapshot-isolated `eval_eidos`/`idx`).
   - Add `security_impact: dict[str, Any] | None = None` to `DriftCheckResult` in `src/eidos/vcs/drift.py` (`< 1,200` LOC, `detect_drift < 300` LOC) and `format_security_impact_lines` in `src/eidos/vcs/report.py` (`structural.py` unchanged).
   - Add `tests/test_security_drift.py::test_drift_security_impact_advisory_and_snapshot_isolation` (`INV-DRIFT-SECURITY-IMPACT-ADVISORY`) covering boundary crossing, snapshot isolation, `security.md` deletion, non-blocking semantics, quiet Rich output, and `SYSTEM_LEVEL_SPEC_PATHS` exclusion.
   - Update `CMP-DRIFT-DETECTOR` (`source_path` + `## Public Surface`) and `CAP-DRIFT-DETECTION` (`1.26.0 -> 1.27.0`).
5. **Wave 2D — Minimal Portal Compatibility (`CMP-PORTAL-GENERATOR`, `CMP-PORTAL-ASSETS`, `SCR-PORTAL-CATALOG`; `CNT-EIDOS-PORTAL` covered via child `CMP-*`)**:
   - Update `src/eidos/portal/generator.py` (`_collect_portal_decisions`) and `src/eidos/portal/mermaid.py` (`SEC|TRUST|TB|OOS`).
   - Update `src/eidos/portal/frontend/src/components/views/catalog/catalogTree.ts` (`"governance"` types + explicit `securitySpecs` `"Security Scope"` subgroup between System Overview and Governance Policies) and `src/eidos/portal/frontend/src/lib/presentation.ts` (`"tech/security": "Security Scope"` and `SEC|TRUST|TB|OOS`).
   - Run `pnpm exec tsc --noEmit && pnpm test && pnpm run build:assets` inside `src/eidos/portal/frontend` to refresh `assets/portal/bundle.html.gz` (`<= 5 MiB`, `linguist-generated=true`).
   - Add `tests/test_portal.py::test_portal_security_spec_decisions_and_catalog_compatibility` (`INV-PORTAL-SECURITY-SPEC-COMPATIBILITY`) and Vitest coverage in `src/eidos/portal/frontend/tests/presentation.test.ts`.
   - Update `CMP-PORTAL-GENERATOR`, `CMP-PORTAL-ASSETS`, `SCR-PORTAL-CATALOG`, and `CAP-LIVING-WEB-PORTAL` (`1.15.0 -> 1.16.0`).
6. **Wave 3 — CLI Integration, Contract & Command-Tree Snapshot (`CMP-CLI-CONTEXT-COMMAND`, `CMP-CLI-DRIFT-COMMANDS`, `CMP-CLI-SPEC-COMMANDS`, `CMP-CLI-INIT-COMMAND`, `CTR-EIDOS-CLI`; `CNT-EIDOS-CLI` covered via child `CMP-*`)**:
   - Add `--envelope` in `src/eidos/cli/context_command.py` (including bare `--envelope`, clean single-repo diff returning `SecurityEnvelopeSlice`, and rootless monorepo handling), wire `"security_impact"` JSON/monorepo aggregation and `format_security_impact_lines` in `src/eidos/cli/drift_commands.py` (`< 1,200` LOC), update help text in `src/eidos/cli/spec_commands.py`, and add `eidos/security.md` next-step line in `src/eidos/cli/init_command.py`.
   - Regenerate `tests/fixtures/cli_command_tree.json` (`test_cli_command_tree_unchanged`).
   - Add `tests/test_security_cli.py` exercising all new CLI flags, monorepo routing, and JSON/Rich outputs.
   - Update `CMP-CLI-CONTEXT-COMMAND`, `CMP-CLI-DRIFT-COMMANDS`, `CMP-CLI-SPEC-COMMANDS`, `CMP-CLI-INIT-COMMAND`, and `CTR-EIDOS-CLI` (`4.5.0 -> 4.6.0`).
7. **Wave 4 — Dogfood `SEC-EIDOS`, Skills, Docs & Full Verification (`SEC-EIDOS`, `SYS-EIDOS`, `CNT-EIDOS-PLUGIN`, `CMP-DOCS-CORE-CONCEPTS`, `CMP-DOCS-USER-GUIDES`, `CAP-AGENT-ADAPTER`)**:
   - Create `eidos/security.md` (`SEC-EIDOS`) with the pinned frontmatter and 9-section Markdown body + QuickJS-valid Mermaid diagram; remove migrated `DEC-SYS-PROPORTIONAL-SECURITY-ENVELOPE` from `eidos/system.md` (`SYS-EIDOS`) and link to `security.md`.
   - Update `skills/{eidos,eidos-spec,eidos-plan}/SKILL.md` (tightening `skills/eidos-spec/SKILL.md` in place `<= 2,250` words; keeping `eidos <= 2,050`, `eidos-plan <= 1,650`, descriptions `<= 400` chars) and tighten `assets/onboarding/agents-md.md` in place (`<= 250` template / `<= 320` monorepo rendered words), bump `assets/onboarding/VERSION` and all 5 `skills/*/SKILL.md` `metadata.version` from `6.1.0` to `6.2.0`, mirror `skills/` -> `.agents/skills/`, and refresh root `AGENTS.md` via `project_agents_md_block`.
   - Add `tests/test_plugin.py::test_skill_security_envelope_and_challenge_protocol` (`INV-PLUGIN-SKILL-SECURITY-ENVELOPE-PROTOCOL`).
   - Update `docs/concepts/schema-glossary.md` (18 schemas + `tech/security` YAML example), `docs/concepts/living-specs.md`, and `docs/guides/cli.md` (keeping bash fences free of nested `--flag` tokens inside quotes), and update `tests/test_docs_sync.py` (`17 -> 18` schemas).
   - Update `CNT-EIDOS-PLUGIN` (`DEC-PLUGIN-SECURITY-ENVELOPE-CALIBRATION`), `CMP-DOCS-CORE-CONCEPTS`, `CMP-DOCS-USER-GUIDES`, and `CAP-AGENT-ADAPTER` (`3.4.0 -> 3.5.0`).
8. **Final Pre-Apply Verification & Adversarial Review Gates**:
   - Run full `pytest --cov=src/eidos --cov-report=json:coverage.json` (`POL-STATEMENT-TEST-COVERAGE` `> 90.0%` on every Python file including `context/security.py` and `vcs/security_impact.py`), `test_pipeline_facade_parity.py` (`MAX_DECOMPOSED_LOC = 1200`), `test_cli_json.py`, `test_plugin.py`, `test_docs_sync.py` (`zensical build --strict`), and frontend `pnpm exec tsc --noEmit && pnpm test`.
   - Run `eidos validate eidos --fail-on-warnings --json`, `eidos delta verify DLT-2027-001-ADD-FIRST-7F89 --json`, `eidos drift --uncommitted --json`, independent adversarial `git diff` review (using `eidos context --envelope --uncommitted --json`!), `eidos delta apply DLT-2027-001-ADD-FIRST-7F89`, and final post-apply `eidos drift --uncommitted --json`.
