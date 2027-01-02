---
name: eidos-spec
description: "Author and edit Eidos living specs (DOM-*, CAP-*, PER-*, POL-*, CNT-*, CMP-*, CTR-*, SEC-*, DEC-*, design/*, and INV-* test bindings) with 18 v1 schemas, eidos spec create/schema, and Public Surface parity. Load when creating or editing living .md specs under eidos/ (excluding deltas/ and memory/) or binding invariants to tests."
license: MIT
metadata:
  author: mchawa
  version: "6.2.0"
  min_cli_version: "1.0.0"
---
# Eidos Specification & Invariant Authoring (`eidos-spec`)

Defines authoring rules, CLI scaffolding, and 18 v1 YAML frontmatter schemas for **Living Specifications** in `eidos/`.

> **Constitutional Rule**: Never create standalone ADRs. Architectural state, product requirements, contracts, security scope, design systems, policies, and decisions (`decisions:`) live inside `eidos/`.

---

## 1. CLI Scaffolding, Graph Inspection & Schema Introspection (`eidos spec` & `eidos index`)

Search existing specs/symbols first (`eidos index search`, `eidos index find-symbol`, `eidos context`), scaffold via `eidos spec create`, and inspect constraints via `eidos spec schema`:

```bash
# Search existing specs, invariants, and code symbols
eidos index search "billing" --json
eidos index find-symbol "UsageEventIngestor" --json
eidos context -c CNT-BILLING-WORKER --tier guardrails --json
eidos index blast-radius CNT-BILLING-WORKER --depth 2 --json

# List, inspect, and introspect all 18 v1 YAML frontmatter schemas
eidos spec list [--type <type>] [--status <status>] [--json]
eidos spec show <ID_OR_PATH>
eidos spec schema
eidos spec schema security
eidos spec schema container --json

# Scaffold drafts across the 16 creatable living spec types:
#   system | architecture | security | domain | capability | persona | policy | exploration |
#   container | component | contract | design-system | ui-component | client | screen | flow
eidos spec create security SEC-BILLING --title "Billing Security Scope"
eidos spec create domain DOM-BILLING --title "Subscription & Usage Billing"
eidos spec create capability CAP-METERED-USAGE --title "Metered Usage Aggregation"
eidos spec create container CNT-BILLING-WORKER --title "Billing Aggregation Worker"
eidos spec create component CMP-USAGE-LEDGER --title "Double-Entry Usage Ledger"
eidos spec create contract CTR-BILLING-API --title "Billing REST API"
eidos spec create policy POL-WEBHOOK-IDEMPOTENCY --title "Idempotent Webhook Processing"
eidos spec create screen SCR-DASHBOARD --title "Main Dashboard" --client CLT-WEB-APP # --client required

# Delete after checking incoming references (run blast-radius first), then validate
eidos spec delete <ID_OR_PATH>
eidos validate eidos --json
```

### 1.1 Frontmatter Guardrails & Common Pitfalls (`additionalProperties: false`)

All 18 Eidos v1 schemas enforce `additionalProperties: false` everywhere. Avoid these mistakes:

| Pitfall / Construct | Correct Schema Placement & Allowed Keys | What Fails Validation |
| :--- | :--- | :--- |
| **`invariants:` placement** | • **`CAP-*`**: `technical.invariants`.<br>• **`POL-*`, `CNT-*`, `CMP-*`, `UIC-*`**: Top-level `invariants:` array.<br>• **`SEC-*`**: `trust_boundaries[].invariants` holds `INV-*` ID references only. | Top-level `invariants:` on `CAP-*`/`SEC-*`, or inline `invariants:` on `DOM-*`, `SYS-*`, `ARCH-*`, `CTR-*`, `PER-*`. |
| **`invariant` item keys** | Exactly `{ id, rule, test_binding }` (`^INV-[A-Z0-9_-]+$` and `rule` required; `test_binding` required on `CAP-*`). | Adding `title`, `description`, `severity`, `category`, or `status`. |
| **`decisions:` item keys** | On living specs (`product/*`, `tech/*`, `design/*`) and `delta/mutation`: `{ id, title, decision, rationale, rejected_alternatives, graduated_from }` (`rejected_alternatives`: `{ option, reason_rejected }`). | Adding `status`, `date`, `consequences`, `context`, or `decisions:` on `EXP-*` (uses singular `decision: { outcome, resulting_deltas }`). |
| **`contracts:` shape** | • **`CNT-*`**: `{ provides: [CTR-*], consumes: [CTR-*] }`.<br>• **`CAP-*`**: `technical.contracts: [CTR-*]`.<br>• **`CMP-*`**: No `contracts:` key. | Flat array on `CNT-*.contracts`, or `contracts:` on `CMP-*`. |
| **`components:` shape** | • **`CAP-*`**: `technical.components: [CMP-*]`.<br>• **`CMP-*`**: Standalone `eidos/architecture/components/<slug>.md` with `container: CNT-*`. | Adding `components:` to `CNT-*`. |
| **`status` enum values** | • **Living specs (`SYS-*`, `DOM-*`, `CAP-*`, `POL-*`, `PER-*`, `ARCH-*`, `SEC-*`, `CNT-*`, `CMP-*`, `CTR-*`, `DS-*`, `UIC-*`, `SCR-*`, `CLT-*`, `FLOW-*`)**: `draft \| planned \| active \| deprecated \| retired`.<br>• **`EXP-*`**: `proposed \| in_progress \| adopted \| discarded`.<br>• **`DLT-*`**: `proposed \| in_review \| approved \| applied \| rejected`.<br>• **`MEM-*`**: `active \| draft \| archived \| promoted`. | Using `proposed`/`applied` on a living spec, or `active`/`draft` on `EXP-*`/`DLT-*`. |
| **Prose-only sections** | `## Responsibility`, JTBD, requirements, ubiquitous language, and Arc42 narratives belong in the **Markdown body**, never as custom YAML keys. | Custom YAML keys like `responsibility:`, `jtbd:`, `requirements:`, `summary:`, `description:`, or `owners:` outside `DOM-*`. |

> **Strict Eidos Markdown (`drift.checks.markdown_dialect`)**: Use CommonMark + GFM tables/strikethrough + fenced `mermaid`/code blocks + ATX headings (`#`/`##`) + relative `.md` links + top-level alerts (`> [!NOTE]`, `TIP`, `IMPORTANT`, `WARNING`, `CAUTION`). Raw HTML/JSX (except `<!-- ... -->`), Setext headings, indented code blocks, wikilinks (`[[...]]`), `!!!`, `:::`, and footnotes fail validation.

---

## 2. Product Layer (`SYS-*`, `DOM-*`, `CAP-*`, `PER-*`)

### 2.1 System Context (`eidos/system.md`)
`type: product/system` (`SYS-*`). Required: `type`, `id`, `title`, `status`, `archetypes` (non-empty slugs); optional `version`, `decisions`. Vision and technical profile live in the body.

```yaml
---
type: product/system
id: SYS-BILLING-PLATFORM
title: "Enterprise Usage Billing Platform"
status: active
archetypes:
  - backend-service
  - event-driven-pipeline
---
# System: Enterprise Usage Billing Platform
```

### 2.2 Bounded Context Domains (`eidos/domains/<slug>/domain.md`)

```yaml
---
type: product/domain
id: DOM-BILLING
title: "Subscription & Usage Billing"
status: active
classification: core # core | supporting | generic
owners:
  - "Revenue Platform Team"
---
# Domain: Subscription & Usage Billing
```

### 2.3 Functional Capabilities (`eidos/domains/<slug>/capabilities/<cap>.md`)

Binds `personas`/`policies` to `CNT-*`, `CMP-*`, `CTR-*`, optional `experience: { clients, design_systems, screens, flows, ui_components }`, and `INV-*`.

```yaml
---
type: product/capability
id: CAP-METERED-USAGE
title: "Metered Usage Aggregation"
domain: DOM-BILLING
status: active # draft | planned | active | deprecated | retired
version: "1.0.0"

business:
  personas:
    - eidos/personas/finance-admin.md
  policies:
    - eidos/policies/webhook-idempotency.md

technical:
  containers:
    - "CNT-BILLING-WORKER"
  components:
    - "CMP-BILLING-INGESTOR"
  contracts:
    - "CTR-BILLING-API"
  invariants:
    - id: INV-BILL-IDEMPOTENCY
      rule: "Duplicate usage events with the same idempotency_key must deduplicate without double-charging."
      test_binding: "tests/billing/test_ledger.py::test_duplicate_usage_event_idempotency"
---
# Capability: Metered Usage Aggregation
```

### 2.4 Actor Personas (`eidos/personas/<slug>.md`)

```yaml
---
type: product/persona
id: PER-FINANCE-ADMIN
title: "Enterprise Finance Administrator"
status: active
role_type: "admin" # end_user | admin | human_engineer | autonomous_agent
---
# Persona: Enterprise Finance Administrator
```

---

## 3. Arc42, C4 Architecture & Security Scope (`ARCH-*`, `CNT-*`, `CMP-*`, `CTR-*`, `SEC-*`, `DEC-*`)

### 3.1 Arc42 Master Architecture (`eidos/architecture/system-architecture.md`)
`type: tech/architecture` (`ARCH-*`). Required: `type`, `id`, `title`, `status`, `c4_context: { actors, external_systems }`; optional `version`, `import_boundaries`, `decisions`.

```yaml
---
type: tech/architecture
id: ARCH-BILLING-PLATFORM
title: "Billing Platform System Architecture"
status: active
c4_context:
  actors:
    - PER-FINANCE-ADMIN
  external_systems:
    - name: "Stripe Payment Gateway"
      role: "External payment processor receiving finalized invoice charges."
---
# Architecture: Billing Platform System Architecture
```

### 3.2 C4 Level 2 Containers (`eidos/architecture/containers/<name>.md`)

```yaml
---
type: tech/container
id: CNT-BILLING-WORKER
title: "Billing Aggregation Worker"
status: active
container_type: "background_worker" # service | library | cli_app | web_app | background_worker | ml_pipeline | daemon | database | driver
runtime: "Python 3.12 / FastAPI"
source_path: "src/billing"
domain: DOM-BILLING
tier: service # presentation | service | core | persistence | extensibility
contracts:
  provides:
    - "CTR-BILLING-API"
  consumes: []
decisions:
  - id: DEC-INVOICE-ADVISORY-LOCKS
    title: "Use PostgreSQL Advisory Locks for Invoice Finalization"
    decision: "Acquire transaction-scoped PostgreSQL advisory locks per account before finalizing invoices."
    rationale: "Prevents concurrent worker double-finalization without an external Redis lock manager."
    rejected_alternatives:
      - option: "Distributed Redis Redlock"
        reason_rejected: "Adds operational infrastructure for a low-contention periodic batch job."
---
# Container: Billing Aggregation Worker

## Architectural Boundary
Describe the C4 Level 2 container boundary, runtime unit, and domain ownership.
```

### 3.3 C4 Level 3 Components (`eidos/architecture/components/<slug>.md`)

Standalone `tech/component` specs link bottom-up via `container: CNT-*`; intra-container `CMP-*` edges are AST-derived.

> **`## Public Surface` AST Parity (`eidos validate` & `eidos drift`)**: Every backticked token under `## Public Surface` in active `CMP-*`/`CNT-*` specs is checked against AST symbols, module assignments, `__all__`, or `TYPE_CHECKING` stubs in `source_path`. List only exact source symbols (no prose, flags, or file paths) and prune removed symbols (`stale_removed_symbol`).

```yaml
---
type: tech/component
id: CMP-USAGE-LEDGER
title: "Double-Entry Usage Ledger"
container: CNT-BILLING-WORKER
status: active
source_path: "src/billing/ledger.py"
domain: DOM-BILLING
---
# Component: Double-Entry Usage Ledger

## Responsibility
Appends immutable credit/debit usage entries and computes account balances.

## Public Surface
- `UsageLedger.append_entry(event: UsageEvent) -> LedgerEntry`
- `UsageLedger.get_balance(account_id: str) -> Decimal`
```

### 3.4 Interface Contracts (`eidos/architecture/contracts/<name>.md`)

`eidos validate` enforces **bidirectional contract parity** against `specification_file` across all 16 verifiable protocols. Use `protocol: other` with `custom_protocol: "<name>"` (forbidden on standard values) for custom protocols.

```yaml
---
type: tech/contract
id: CTR-BILLING-API
title: "Billing Usage Ingestion REST Contract"
status: active
version: "1.1.0"
container: CNT-BILLING-WORKER
specification_file: "src/billing/openapi.yaml"
protocol: openapi # openapi | rest_http | protobuf | graphql | asyncapi | json_schema | json_rpc_stdio | python_protocol | cli_args | code_interface | wsdl | avro | sql_ddl | trpc | websocket | mcp | other
---
# Contract: Billing Usage Ingestion REST Contract
```

### 3.5 Embedded Architectural Decisions (`decisions:` Frontmatter Block)

Record trade-offs in `decisions:` on living specs: required `id` (`DEC-*`), `title`, `decision`, `rationale`; optional `rejected_alternatives` (`[{ option, reason_rejected }]`) and `graduated_from` (`EXP-*`, `DLT-*`, `MEM-*`).

### 3.6 Singleton Security Scope (`eidos/security.md`)

`type: tech/security` (`SEC-*`), strictly singleton at `eidos/security.md` (scaffolded by default on `eidos init`, or via `eidos spec create security`). Required: `operating_envelope: { deployment_model, privilege_model, multi_tenant?, network_exposure? }`, `trusted` (`TRUST-*`), `trust_boundaries` (`TB-*`), `out_of_scope` (`OOS-*`); optional `version`, `decisions`. Empty arrays are valid (e.g., `draft`). Queried by auditors via `eidos context --envelope --json` for `TB-*` citations and non-blocking `[ENVELOPE-CHALLENGE]` calibration.

```yaml
---
type: tech/security
id: SEC-BILLING
title: "Billing Platform Security Scope"
status: active
version: "1.0.0"
operating_envelope:
  deployment_model:
    - service
  privilege_model: "Unprivileged container user with scoped IAM role."
  multi_tenant: true
  network_exposure: public-internet
trusted:
  - id: TRUST-VPC-TLS
    subject: "Ingress TLS termination"
    precondition: "All public traffic terminates TLS at managed load balancer."
trust_boundaries:
  - id: TB-BILLING-WEBHOOKS
    title: "External Payment Webhook Ingestion"
    untrusted_inputs:
      - "External HTTP webhook payloads"
    targets:
      - CNT-BILLING-WORKER
    controls: "Verify HMAC-SHA256 signatures and idempotency keys."
    policies:
      - POL-WEBHOOK-IDEMPOTENCY
    invariants:
      - INV-BILL-IDEMPOTENCY
out_of_scope:
  - id: OOS-HOST-KERNEL
    threat: "Host kernel compromise"
    reason: "Isolated at infrastructure layer."
    delegated_to: "Managed container runtime and cloud IAM"
---
# Security Scope: Billing Platform Security Scope
```

---

## 4. Multi-Design Systems & Client UX (`DS-*`, `UIC-*`, `CLT-*`, `SCR-*`, `FLOW-*`)

Model UX specs under `eidos/design/` referenced from `product/capability.experience` and `design/client`:

| Type & ID Prefix | Canonical Path | Required Keys | Key Optional Properties |
| :--- | :--- | :--- | :--- |
| **`design/system` (`DS-*`)** | `eidos/design/systems/<slug>/system.md` | `type`, `id`, `title`, `status`, `tokens: { spec_format: "w3c_design_tokens", manifest: "tokens.json" }` | `brand_name`, `extends`, `override_mode`, `theme_capabilities`, `external_references`, `decisions` |
| **`design/ui-component` (`UIC-*`)** | `eidos/design/systems/<slug>/components/<comp>.md` | `type`, `id`, `title`, `design_system` (`DS-*`), `status` | `category`, `implements`, `variants`, `states`, `invariants`, `external_references`, `decisions` |
| **`design/client` (`CLT-*`)** | `eidos/design/clients/<app>/client.md` | `type`, `id`, `title`, `status`, `platform` (`web`, `mobile-ios`, `mobile-android`, `desktop`, `cli`, `tui`, `multi-platform`), `design_system` | `container`, `screens`, `flows`, `decisions` |
| **`design/screen` (`SCR-*`)** | `eidos/design/clients/<app>/screens/<screen>.md` | `type`, `id`, `title`, `route`, `status` | `slots`, `states`, `external_references`, `decisions` |
| **`design/flow` (`FLOW-*`)** | `eidos/design/flows/<flow>.md` | `type`, `id`, `title`, `status`, `steps: [{step, title, screen, client, action, outcome}]` | `flow_type` (`client_internal`, `cross_client`), `decisions` |

---

## 5. Governance Policies & Polyglot Invariant Traceability (`POL-*`, `INV-*`)

### 5.1 System Policies (`eidos/policies/<slug>.md`)

```yaml
---
type: product/policy
id: POL-WEBHOOK-IDEMPOTENCY
title: "Idempotent External Webhook Processing"
status: active
category: architectural # governance | architectural | security | compliance | testing | performance | lifecycle
severity: blocking # blocking | warning | advisory
invariants:
  - id: INV-WEBHOOK-IDEMPOTENCY
    rule: "External webhook handlers must deduplicate deliveries by provider event ID."
    test_binding: "tests/billing/test_webhooks.py::test_webhook_idempotency"
---
# Policy: Idempotent External Webhook Processing
```

### 5.2 Polyglot Invariant Test Bindings

Every `INV-[A-Z0-9_-]+` MUST declare `test_binding: "<file>::<func_or_Class::method>"` and mention its `INV-*` ID in the test's docstring, comment, assertion, or display name:

| Language | `test_binding` Format | How to Reference `INV-*` in Test Source |
| :--- | :--- | :--- |
| **Python (`pytest`)** | `tests/test_auth.py::test_token_expiry` | Docstring (`"""Verify INV-AUTH-EXPIRY..."""`) or comment. |
| **TypeScript / JS (`vitest`/`jest`)** | `tests/auth.test.ts::test_token_expiry` | `describe`/`it`/`test` title or comment. |
| **Go (`go test`)** | `pkg/auth/auth_test.go::TestTokenExpiry` | `// INV-AUTH-EXPIRY` on or inside `TestTokenExpiry`. |
| **Rust (`cargo test`)** | `tests/auth_test.rs::test_token_expiry` | `// INV-AUTH-EXPIRY` on or inside `#[test]`. |
| **Java / Kotlin (`JUnit`)** | `src/test/java/AuthTest.java::testTokenExpiry` | `// INV-AUTH-EXPIRY` or `@DisplayName("INV-AUTH-EXPIRY: ...")`. |

*(AST/diff indexing also supports C/C++, C#, Ruby, PHP, Swift, Vue, and Svelte.)*

---

## 6. Cross-Reference Integrity Rules

* **File Path References** (`personas`, `policies`, `screens`, `flows`, `clients`): Repo-relative paths (`eidos/...`) or entity IDs pointing to existing `.md` files.
* **Entity ID References** (`domain`, `container`, `containers`, `components`, `contracts`, `provides`, `consumes`, `extends`, `implements`, `design_system`, `targets`, `scope`, `invariants` on `TB-*`): Exact `id:` declared in target frontmatter.
