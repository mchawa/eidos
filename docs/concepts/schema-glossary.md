# Living Specification Schema Glossary

Every specification document in an Eidos repository is an **Markdown (`.md`)** file containing structured **YAML frontmatter**. Frontmatter syntax and cross-references are strictly validated against canonical schemas bundled with the Eidos engine (`assets/schemas/v1/`).

This glossary details all **18 document schemas** (plus shared `$defs` in `common/defs.yaml`), their ID conventions, directory locations, required fields, and architectural intent.

---

## Specification Taxonomy Overview

| Document Type (`type`) | ID Prefix | Default Path in `eidos/` | Canonical Schema | Purpose |
| :--- | :--- | :--- | :--- | :--- |
| `product/system` | `SYS-*` | `system.md` | `product/system.schema.yaml` | Root system identity, archetypes, and technical stack profile. |
| `product/domain` | `DOM-*` | `domains/<domain>/domain.md` | `product/domain.schema.yaml` | DDD bounded context, architectural boundaries, and ownership. |
| `product/capability` | `CAP-*` | `domains/<domain>/capabilities/*.md` | `product/capability.schema.yaml` | Granular product feature bridging user JTBD with test-bound invariants. |
| `product/policy` | `POL-*` | `policies/POL-*.md` | `product/policy.schema.yaml` | Non-negotiable system invariants, compliance rules, and quality gates. |
| `product/persona` | `PER-*` | `personas/*.md` | `product/persona.schema.yaml` | Human and autonomous AI actor roles, goals, and pain points. |
| `product/exploration` | `EXP-*` | `explorations/*.md` (`archive/`) | `product/exploration.schema.yaml` | Technical spikes, hypotheses, and feasibility discovery. |
| `tech/architecture` | `ARCH-*` | `architecture/system-architecture.md` | `tech/architecture.schema.yaml` | Global Arc42 architecture, C4 Level 1-2 container topology. |
| `tech/security` | `SEC-*` | `security.md` | `tech/security.schema.yaml` | Singleton security scope: operating envelope, trust assumptions (`TRUST-*`), trust boundaries (`TB-*`), and out-of-scope threats (`OOS-*`). |
| `tech/container` | `CNT-*` | `architecture/containers/*.md` | `tech/container.schema.yaml` | C4 Level 2 Container manifests, deployables, runtimes, and contracts. |
| `tech/component` | `CMP-*` | `architecture/components/*.md` | `tech/component.schema.yaml` | Standalone C4 Level 3 Component manifests, AST-derived dependencies, and component invariants. |
| `tech/contract` | `CTR-*` | `architecture/contracts/*.md` | `tech/contract.schema.yaml` | Interface protocol contracts (OpenAPI, gRPC, CLI, AsyncAPI, JSON Schema). |
| `design/system` | `DS-*` | `design/systems/<system>/system.md` | `design/system.schema.yaml` | Multi-design system catalog, brand themes, and W3C DTCG tokens. |
| `design/ui-component` | `UIC-*` | `design/systems/<system>/components/*.md` | `design/ui-component.schema.yaml` | UI component contract: variants, states, accessibility, and tests. |
| `design/screen` | `SCR-*` | `design/clients/<client>/screens/*.md` | `design/screen.schema.yaml` | Screen views, routes, layout slots, and interaction state machines. |
| `design/client` | `CLT-*` | `design/clients/<client>/client.md` | `design/client.schema.yaml` | Client application platform, runtime surface, design system binding, and owned screens. |
| `design/flow` | `FLOW-*` | `design/clients/<client>/flows/*.md` | `design/flow.schema.yaml` | Interaction user journeys and cross-client flows with visual Mermaid diagrams. |
| `delta/mutation` | `DLT-*` | `deltas/dlt-*.md` (`archive/`) | `delta/delta.schema.yaml` | Planned Mode semantic mutations, `expect:` post-conditions (including dot-paths), blast radius, and tombstones. |
| `agent/memory` | `MEM-*` | `memory/mem-*.md` (`archive/`) | `agent/memory.schema.yaml` | Git-native, team-scoped advisory engineering memory (`feedback`, `project`, `reference`) shared across coding agents. |

> [!NOTE]
> **Shared Definitions (`assets/schemas/v1/common/defs.yaml`) & CLI Schema Introspection**: Reusable definitions for `#/$defs/non_empty_string` (`minLength: 1`, `pattern: "\\S"`, forbidding blank or whitespace-only prose/identifiers/paths), `#/$defs/decision` (`DEC-*`, with optional `graduated_from` accepting `EXP-*`, `DLT-*`, or `MEM-*`), `#/$defs/invariant` (`INV-*` with `test_binding`), `#/$defs/lifecycle_status`, `#/$defs/delta_status`, `#/$defs/exploration_status`, `#/$defs/memory_status`, `#/$defs/code_paths` (`minItems: 1` non-whitespace paths or `{a,b}` brace globs), `#/$defs/boundary_entity_ref`, `#/$defs/security_ref`, `#/$defs/security_target_ref`, `#/$defs/invariant_ref`, `#/$defs/container_import_boundary`, `#/$defs/component_import_boundary`, `#/$defs/contracts_block`, `#/$defs/external_design_references`, and `x-eidos-ref` entity references are automatically injected across schemas by `SpecValidator`. Each specification's JSON Schema path is automatically derived from `type`. Run `eidos spec schema [type] [--json]` at any time to inspect required/optional keys, nested sub-schemas, and valid YAML frontmatter templates across all 18 schemas.

---

## 1. Product & Business Layer

### `product/system`
* **Schema**: `schemas/v1/product/system.schema.yaml`
* **ID Convention**: `SYS-<NAME>` (e.g., `SYS-EIDOS`)
* **Location**: `eidos/system.md`
* **Required Properties**: `type`, `id`, `title`, `status`, `archetypes`
* **Intent**: Anchors the root system identity and archetypes in YAML frontmatter while product vision, target users, value proposition, and technical stack profile live in the Markdown prose body.

```yaml
---
type: product/system
id: SYS-EIDOS
title: "Eidos: Agent-Agnostic Git-Native Development Ecosystem"
status: active
archetypes:
  - framework
  - cli_tool
---
```

---

### `product/domain`
* **Schema**: `schemas/v1/product/domain.schema.yaml`
* **ID Convention**: `DOM-<NAME>` (e.g., `DOM-SPEC-ENGINE`, `DOM-AUTH`)
* **Location**: `eidos/domains/<domain-name>/domain.md`
* **Required Properties**: `type`, `id`, `title`, `status`, `classification`
* **Intent**: Implements Domain-Driven Design (DDD) bounded contexts. Classifies domains as `core`, `supporting`, or `generic`, with architectural boundaries and ubiquitous language glossary documented in the Markdown body.

```yaml
---
type: product/domain
id: DOM-SPEC-ENGINE
title: "Specification Engine Domain"
status: active # draft | planned | active | deprecated | retired
classification: core # core | supporting | generic
owners:
  - "Core Architecture Team"
---
```

---

### `product/capability`
* **Schema**: `schemas/v1/product/capability.schema.yaml`
* **ID Convention**: `CAP-<NAME>` (e.g., `CAP-LIVING-SPEC-ENGINE`, `CAP-USER-AUTH`)
* **Location**: `eidos/domains/<domain-name>/capabilities/<name>.md`
* **Required Properties**: `type`, `id`, `title`, `domain`, `status`, `technical`
* **Intent**: The core building block of functionality. Bridges human personas and policies with technical containers, components, contracts, and test-bound invariants (`INV-*`).

```yaml
---
type: product/capability
id: CAP-LIVING-SPEC-ENGINE
title: "Living Baseline Specification Engine"
domain: DOM-SPEC-ENGINE
status: active # draft | planned | active | deprecated | retired
version: "1.5.0"

business:
  personas:
    - eidos/personas/product-lead.md
  policies:
    - eidos/policies/git-source-of-truth.md

technical:
  containers:
    - "CNT-EIDOS-CORE"
  components:
    - "CMP-SPEC-PARSER"
    - "CMP-SPEC-VALIDATOR"
  contracts:
    - "CTR-EIDOS-CLI"
  invariants:
    - id: INV-SPEC-VALIDATION
      rule: "Every .md file with YAML frontmatter must validate against schema."
      test_binding: "tests/test_validator.py::test_validate_eidos_specifications"
---
```

---

### `product/policy`
* **Schema**: `schemas/v1/product/policy.schema.yaml`
* **ID Convention**: `POL-<NAME>` (e.g., `POL-GIT-SOURCE-OF-TRUTH`)
* **Location**: `eidos/policies/<slug>.md`
* **Required Properties**: `type`, `id`, `title`, `status`, `category`, `invariants`
* **Intent**: Declarative system-wide governance laws (governance, architectural, security, compliance, testing) enforced via test-bound invariants (`INV-*`).

```yaml
---
type: product/policy
id: POL-INVARIANT-TEST-ENFORCEMENT
title: "Mandatory Invariant Test Binding"
status: active # draft | planned | active | deprecated | retired
category: testing # governance | architectural | security | compliance | testing
severity: blocking # blocking | warning | advisory
invariants:
  - id: INV-POL-INVARIANT-TEST-ENFORCEMENT
    rule: "Every active invariant (INV-*) MUST declare a test_binding that resolves to an existing test function."
    test_binding: "tests/test_validator.py::test_validate_eidos_specifications"
---
```

---

### `product/persona`
* **Schema**: `schemas/v1/product/persona.schema.yaml`
* **ID Convention**: `PER-<NAME>` (e.g., `PER-PRODUCT-LEAD`, `PER-AUTONOMOUS-AGENT`)
* **Location**: `eidos/personas/*.md`
* **Required Properties**: `type`, `id`, `title`, `status`, `role_type`
* **Intent**: Captures the role type (`role_type`) of human users and autonomous AI coding agents in frontmatter, with goals and pain points documented in the Markdown prose body.

```yaml
---
type: product/persona
id: PER-AUTONOMOUS-AGENT
title: "Autonomous AI Coding Agent"
status: active # draft | planned | active | deprecated | retired
role_type: autonomous_agent # end_user | admin | human_engineer | autonomous_agent
---
```

---

### `product/exploration`
* **Schema**: `schemas/v1/product/exploration.schema.yaml`
* **ID Convention**: `EXP-<YEAR>-<NUMBER>` (e.g., `EXP-2026-002`)
* **Location**: `eidos/explorations/*.md`
* **Required Properties**: `type`, `id`, `title`, `status`
* **Intent**: Formalizes technical spikes and feasibility studies. Prevents prototype code from leaking into production by recording hypotheses, exit criteria, and empirical learnings in the Markdown body and a structured `decision` (`adopted`, `discarded`, or `pivoted`, with `resulting_deltas` linking to graduated `DLT-*` mutations) in frontmatter.

```yaml
---
type: product/exploration
id: EXP-2026-002
title: "Embedded SQLite Knowledge Graph & FTS5 Retrieval"
status: adopted # proposed | in_progress | adopted | discarded
decision:
  outcome: adopted # adopted | discarded | pivoted
  resulting_deltas:
    - DLT-2026-011
---
```

---

## 2. Technical & Architecture Layer

### `tech/architecture`
* **Schema**: `schemas/v1/tech/architecture.schema.yaml`
* **ID Convention**: `ARCH-<NAME>` (e.g., `ARCH-EIDOS`)
* **Location**: `eidos/architecture/system-architecture.md`
* **Required Properties**: `type`, `id`, `title`, `status`, `c4_context`
* **Optional Governance**: `import_boundaries` (`tier_rules`, `enforce_declared_containers`, and brownfield `ratchet_baseline` with monotonically shrinking `max_imports >= 1` ceilings enforced across `ast_import` and `ast_http` couplings by `eidos validate` and `eidos drift`)
* **Intent**: Global architectural baseline combining Arc42 (Sections 1–12) in the Markdown prose body with C4 Level 1 System Context (`c4_context`), executable `import_boundaries`, and system-wide `decisions:` (`DEC-*`) in frontmatter (C4 Level 2 container topology is derived automatically from `CNT-*` specs). **Strictly replaces ADRs**.

```yaml
---
type: tech/architecture
id: ARCH-EIDOS
title: "Eidos Global System Architecture"
status: active
c4_context:
  actors:
    - "eidos/personas/product-lead.md"
    - "eidos/personas/autonomous-agent.md"
  external_systems:
    - name: "Git Repository & CI/CD Pipeline"
      role: "Local and remote Git version control and CI verification gates"
      protocol: "Git CLI / Subprocess"
import_boundaries:
  tier_rules:
    core:
      deny: ["presentation"]
    persistence:
      deny: ["presentation", "extensibility"]
---
```

---

### `tech/security`
* **Schema**: `schemas/v1/tech/security.schema.yaml`
* **ID Convention**: `SEC-<NAME>` (e.g., `SEC-EIDOS`)
* **Location**: `eidos/security.md` (strictly singleton per spec root; scaffolded by default on `eidos init`)
* **Required Properties**: `type`, `id`, `title`, `status`, `operating_envelope`, `trusted`, `trust_boundaries`, `out_of_scope`
* **Optional Properties**: `version`, `decisions`
* **Intent**: Defines the repository's proportional security operating envelope, explicit trust assumptions (`TRUST-*`), in-scope trust boundaries (`TB-*`), and out-of-scope threat classes (`OOS-*`) alongside an elaborate 9-section Markdown template (`tech/security.template.md`). Indexed into the knowledge graph with four `declared_spec` edge types (`secures_boundary`, `trusts_scope`, `enforces_policy`, `enforces_invariant`), attached budget-safely to `eidos context`, isolated for read-only code-bug auditors via `eidos context --envelope`, and surfaced as strictly non-blocking `security_impact` advisories in `eidos drift`.

```yaml
---
type: tech/security
id: SEC-EIDOS
title: "Eidos Security Scope & Proportional Threat Model"
status: active # draft | planned | active | deprecated | retired
version: "1.0.0"
operating_envelope:
  deployment_model:
    - local-cli
    - ci-runner
  privilege_model: "Unprivileged local OS developer or CI runner user with repository read/write access."
  multi_tenant: false
  network_exposure: loopback-only
trusted:
  - id: TRUST-DEVELOPER-WORKSTATION
    subject: "Local developer workstation and OS user"
    precondition: "Single-user local development where code and tests already run under the same UID."
    scope:
      - SYS-EIDOS
trust_boundaries:
  - id: TB-FORK-PR-CI-INPUTS
    title: "Untrusted Fork PR Repository Inputs in Lint CI"
    untrusted_inputs:
      - "Fork PR Markdown specs, YAML frontmatter, symlinks, and Git refs"
    targets:
      - CNT-EIDOS-CORE
      - CNT-EIDOS-VCS
    controls: "Fail-closed repo-root containment, safe_load_yaml, linear-time Markdown scanning, and --end-of-options Git ref guards."
    policies:
      - POL-GIT-SOURCE-OF-TRUTH
    invariants:
      - INV-SPEC-VALIDATION
out_of_scope:
  - id: OOS-SAME-USER-TOCTOU
    threat: "Local concurrent same-user filesystem TOCTOU races"
    reason: "Same-user processes already hold equivalent OS privilege over the workspace."
    delegated_to: "Host OS user/UID filesystem permissions"
---
```

---

### `tech/container`
* **Schema**: `schemas/v1/tech/container.schema.yaml`
* **ID Convention**: `CNT-<NAME>` (e.g., `CNT-EIDOS-CORE`, `CNT-EIDOS-CLI`)
* **Location**: `eidos/architecture/containers/<name>.md`
* **Required Properties**: `type`, `id`, `title`, `status`, `container_type`, `runtime`, `source_path`
* **Optional Governance**: `tier`, `import_boundary` (`{ allow: [CNT-*...], deny: [CNT-*...] }`, disjoint sets enforced against cross-container `ast_import` and `ast_http` couplings)
* **Intent**: C4 Level 2 Container manifest (deployable unit, library, service, or CLI). Declares provided/consumed interface contracts (`CTR-*`), optional `import_boundary` rules, container invariants (`INV-*`), and embedded architectural decisions (`DEC-*`). Standalone C4 Level 3 components (`eidos/architecture/components/*.md`) link bottom-up via their own `container: CNT-*` property.

```yaml
---
type: tech/container
id: CNT-EIDOS-CORE
title: "Eidos Core Engine"
status: active # draft | planned | active | deprecated | retired
container_type: library # service | library | cli_app | web_app | worker | daemon
runtime: "Python 3.12+"
source_path: "src/eidos/core"
domain: DOM-SPEC-ENGINE
contracts:
  provides:
    - "CTR-EIDOS-CLI"
  consumes: []
decisions:
  - id: DEC-INDEX-SQLITE-WAL
    title: "Use Embedded SQLite WAL + FTS5 Instead of External Vector DB"
    decision: "Store the architectural knowledge graph and lexical index in local SQLite3 with WAL mode and FTS5 BM25."
    rationale: "Guarantees zero external runtime dependencies and sub-2ms local queries."
    rejected_alternatives:
      - option: "ChromaDB / LanceDB Vector Store"
        reason_rejected: "Requires external model weights or API calls, violating POL-ZERO-AI-CALL-DEPENDENCY."
    graduated_from: EXP-2026-002
---
```

---

### `tech/component`
* **Schema**: `schemas/v1/tech/component.schema.yaml`
* **ID Convention**: `CMP-<NAME>` (e.g., `CMP-SPEC-VALIDATOR`, `CMP-AUTH-TOKEN-MGR`)
* **Location**: Centralized in `eidos/architecture/components/<component>.md` (`INV-COMPONENT-CENTRALIZATION-MANDATE`; never placed inside `src/`)
* **Required Properties**: `type`, `id`, `title`, `container`, `status`
* **Optional Governance**: `import_boundary` (`{ allow: [CNT-*|CMP-*...], deny: [CNT-*|CMP-*...] }`, disjoint sets enforced against cross-component/container couplings)
* **Intent**: Standalone C4 Level 3 Component specification in the Centralized C4 Architecture. Binds to its parent `CNT-*` container (`INV-COMPONENT-CONTAINER-AFFINITY`), maps to implementation files via `source_path` (intra-container `CMP-*` -> `CMP-*` dependencies are derived automatically via AST import and static HTTP analysis), documents its responsibility in the `## Responsibility` Markdown section, and declares optional `import_boundary`, component invariants (`INV-*`), and embedded decisions (`DEC-*`).

```yaml
---
type: tech/component
id: CMP-SPEC-VALIDATOR
title: "Specification & Schema Validator"
container: CNT-EIDOS-CORE
status: active # draft | planned | active | deprecated | retired
source_path: "src/eidos/core/spec/validator.py"
domain: DOM-SPEC-ENGINE
invariants:
  - id: INV-COMPONENT-CENTRALIZATION-MANDATE
    rule: "Every dedicated tech/component specification MUST reside centrally within eidos/architecture/components/."
    test_binding: "tests/test_colocated_components.py::test_spike_1_centralization_mandate_enforcement"
---
```

---

### `tech/contract`
* **Schema**: `schemas/v1/tech/contract.schema.yaml`
* **ID Convention**: `CTR-<NAME>` (e.g., `CTR-EIDOS-CLI`, `CTR-EIDOS-PORTAL`)
* **Location**: `eidos/architecture/contracts/<name>.md`
* **Required Properties**: `type`, `id`, `title`, `status`, `protocol`, `container` (plus `custom_protocol` when `protocol: other`; `custom_protocol` is forbidden on all standard protocol values)
* **Intent**: Formal interface protocol boundary contract owned by a C4 Level 2 Container (`CNT-*`, `INV-INTERFACE-BOUNDARY-GOVERNANCE`). Binds APIs, CLI signatures, or RPC services to concrete schemas or implementation entrypoints.

```yaml
---
type: tech/contract
id: CTR-EIDOS-CLI
title: "Eidos CLI Interface Contract"
status: active # draft | planned | active | deprecated | retired
protocol: cli_args # openapi | rest_http | protobuf | graphql | asyncapi | json_schema | json_rpc_stdio | python_protocol | cli_args | code_interface | wsdl | avro | sql_ddl | trpc | websocket | mcp | other
# custom_protocol: "nats_jetstream" # Required iff protocol == "other"; forbidden otherwise
container: "CNT-EIDOS-CLI"
specification_file: "src/eidos/cli/main.py"
---
```

---

## 3. Design System & UI/UX Layer

### `design/system`
* **Schema**: `schemas/v1/design/system.schema.yaml`
* **ID Convention**: `DS-<NAME>` (e.g., `DS-CORE`, `DS-ACME`)
* **Location**: `eidos/design/systems/<system>/system.md`
* **Required Properties**: `type`, `id`, `title`, `status`, `tokens`
* **Intent**: Defines brand identity, token manifest path, and multi-brand inheritance (`extends`, `override_mode`).

```yaml
---
type: design/system
id: DS-ACME
title: "Acme Enterprise Theme"
status: active # draft | planned | active | deprecated | retired
extends: "DS-CORE"
override_mode: "token_and_component" # token_only | token_and_component | standalone
tokens:
  spec_format: "w3c_design_tokens"
  manifest: "tokens.json"
---
```

---

### `design/ui-component`
* **Schema**: `schemas/v1/design/ui-component.schema.yaml`
* **ID Convention**: `UIC-<SYSTEM>-<NAME>` (e.g., `UIC-CORE-BUTTON`)
* **Location**: `eidos/design/systems/<system>/components/<name>.md`
* **Required Properties**: `type`, `id`, `title`, `design_system`, `status`
* **Intent**: Visual UI component specification. Defines visual variants, interactive states, base component overrides (`implements`), and test-bound invariants (`invariants`), with accessibility criteria (WCAG, ARIA) in the Markdown body.

```yaml
---
type: design/ui-component
id: UIC-CORE-BUTTON
title: "Action Button"
design_system: "DS-CORE"
status: active # draft | planned | active | deprecated | retired
category: inputs
variants:
  - name: "primary"
    description: "High-emphasis action."
invariants:
  - id: INV-UIC-BUTTON-A11Y
    rule: "Action Button must support keyboard activation."
    test_binding: "packages/ui/src/Button.test.tsx::test_button_keyboard_activation"
---
```

---

### `design/screen`
* **Schema**: `schemas/v1/design/screen.schema.yaml`
* **ID Convention**: `SCR-<NAME>` (e.g., `SCR-CHECKOUT`, `SCR-PORTAL-HOME`)
* **Location**: `eidos/design/clients/<client>/screens/<name>.md`
* **Required Properties**: `type`, `id`, `title`, `route`, `status`
* **Intent**: Pure user-facing view/screen definition declaring URL routes, component layout slots, and state machines (`loading`, `empty`, `active`, `error`). Referenced from outside by `design/client.screens`, `design/flow.steps[].screen`, and `product/capability.experience.screens`.

```yaml
---
type: design/screen
id: SCR-CHECKOUT
title: "Order Checkout Screen"
route: "/checkout"
status: active # draft | planned | active | deprecated | retired
slots:
  payment_form: "UIC-*-PAYMENT-FORM"
states:
  - name: "loading"
    description: "Skeleton placeholder."
  - name: "active"
    description: "Interactive payment form."
---
```

---

### `design/client`
* **Schema**: `schemas/v1/design/client.schema.yaml`
* **ID Convention**: `CLT-<NAME>` (e.g., `CLT-WEB-PORTAL`, `CLT-MOBILE-APP`)
* **Location**: `eidos/design/clients/<client-name>/client.md`
* **Required Properties**: `type`, `id`, `title`, `status`, `platform`, `design_system`
* **Intent**: Client application platform or tenant surface manifest. Encapsulates runtime platform (`web`, `mobile-ios`, `mobile-android`, `desktop`, `tui`, `cli`, `multi-platform`), binds primary design systems and themes, links to C4 containers (`CNT-*`), and organizes owned screens and interaction flows. Referenced from outside by `product/capability.experience.clients`.

```yaml
---
type: design/client
id: CLT-WEB-PORTAL
title: "Web Living Documentation Portal"
status: active # draft | planned | active | deprecated | retired
platform: "web"
design_system: "DS-CORE"
container: "CNT-EIDOS-PORTAL"
screens:
  - "eidos/design/clients/web-portal/screens/portal-home.md"
  - "eidos/design/clients/web-portal/screens/portal-catalog.md"
flows:
  - "eidos/design/clients/web-portal/flows/spec-exploration.md"
---
```

---

### `design/flow`
* **Schema**: `schemas/v1/design/flow.schema.yaml`
* **ID Convention**: `FLOW-<NAME>` (e.g., `FLOW-PORTAL-EXPLORATION`, `FLOW-CLI-SERVE-AND-BROWSE`)
* **Location**: `eidos/design/clients/<client>/flows/<name>.md` (client-internal) or `eidos/design/flows/<name>.md` (cross-client omnichannel)
* **Required Properties**: `type`, `id`, `title`, `status`, `steps`
* **Intent**: Pure multi-step user journey or interaction flow definition connecting screens and actions across client surfaces. Referenced from outside by `design/client.flows` and `product/capability.experience.flows`. Features visual Mermaid flowcharts or sequence diagrams.

```yaml
---
type: design/flow
id: FLOW-PORTAL-EXPLORATION
title: "Specification Discovery & Inspection Flow"
status: active # draft | planned | active | deprecated | retired
flow_type: client_internal # client_internal | cross_client
steps:
  - step: 1
    title: "Access Dashboard"
    screen: "eidos/design/clients/web-portal/screens/portal-home.md"
    action: "User accesses root portal URL"
  - step: 2
    title: "Navigate to Master Catalog"
    screen: "eidos/design/clients/web-portal/screens/portal-catalog.md"
    action: "User clicks Quick Nav card or Living Specs Catalog in sidebar"
---
```

---

## 4. Evolution & Mutation Layer

### `delta/mutation`
* **Schema**: `schemas/v1/delta/delta.schema.yaml`
* **ID Convention**: `DLT-<YEAR>-<NUMBER>` (e.g., `DLT-2026-005`)
* **Location**: `eidos/deltas/dlt-*.md` (or `eidos/deltas/archive/dlt-*.md` after archiving)
* **Required Properties**: `type`, `id`, `title`, `status`, `intent`, `mutations`
* **Intent**: Declarative mutation artifact for Planned Mode. Documents planned architectural changes (`intent.kind`: `feature`, `enabler`, or `bug`), composable `mutations[].operation` (`add | modify | remove | deprecate`) paired with prefix-validated `target`, and optional `expect:` post-conditions (supporting nested dot-path `frontmatter:` keys and comment-stripped `body:` assertions), plus `tombstone` deletion audit exemptions (while `affects` and `blast_radius` are derived automatically from the knowledge graph). Reconciled in-place upon completion (`status: applied`) and slimmed into `eidos/deltas/archive/` via `eidos delta archive --keep-recent 15`.

```yaml
---
type: delta/mutation
id: DLT-2026-005
title: "Add Spec-to-Code Drift Detection Command"
status: applied # proposed | in_review | approved | applied | rejected
intent:
  kind: feature # feature | enabler | bug
  motivation: "Enable automated verification of spec-to-code synchronization in local workflows and CI."
mutations:
  - operation: modify
    target: "CTR-EIDOS-CLI"
    details: "Add eidos drift CLI command"
    expect:
      body:
        contains: "eidos drift"
---
```

---

## 5. Agent Operational Memory Layer

### `agent/memory`
* **Schema**: `schemas/v1/agent/memory.schema.yaml`
* **ID Convention**: `MEM-<SLUG>-<4HEX>` (e.g., `MEM-REAL-SQLITE-TESTS-A3F9`)
* **Location**: `eidos/memory/mem-*.md` (or `eidos/memory/archive/mem-*.md` after archiving or promotion)
* **Required Properties**: `type`, `id`, `title`, `category`, `status`, `summary`, `verified_at`
* **Intent**: Git-native, team-scoped advisory engineering memory (`feedback`, `project`, or `reference`; personal `user` preferences are excluded). Captures recurring engineering corrections and toolchain quirks, time-bounded project context (`expires_at`), and external operational pointers optionally anchored via `targets: { entities, paths }`. Advisory target staleness is isolated from blocking `SpecValidator` `broken_references` and `ValidationReport.warnings`, and top-level `eidos/memory/**` edits are isolated into `ChangedFilesClassification.memory_files`.

```yaml
---
type: agent/memory
id: MEM-REAL-SQLITE-TESTS-A3F9
title: "Never mock SQLite in index integration tests"
category: feedback # feedback | project | reference
status: active # draft | active | promoted | archived
summary: "Always use tmp_path SQLite DBs; mocked cursors mask FTS5 trigger bugs."
targets:
  entities:
    - CMP-GRAPH-STORAGE
  paths:
    - tests/test_graph_index.py
verified_at: "2026-11-24"
verified_commit: "4f8c21a"
expires_at: null
promoted_to: null
---
```

