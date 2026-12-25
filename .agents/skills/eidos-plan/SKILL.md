---
name: eidos-plan
description: "Planned-mode workflows: technical explorations (EXP-*), SpecDeltas (eidos delta create/verify/audit/apply, expect: post-conditions, tombstones), and 5-dimension architectural reviews. Load when adding/removing containers or components, making breaking contract or cross-domain changes, running spikes, or reviewing deltas/PRs."
license: MIT
metadata:
  author: mchawa
  version: "6.0.1"
  min_cli_version: "1.0.0"
---
# Eidos Planning, SpecDeltas & Architectural Review (`eidos-plan`)

Governs **Planned Mode** workflows in Eidos:
1. **Technical Explorations (`EXP-*`)**: Hypothesis-driven spikes when feasibility is uncertain.
2. **SpecDelta Lifecycle (`DLT-*`)**: Formal architectural mutations across product, architecture, and design specs.
3. **Staff Architectural Review**: 5-dimension audit of SpecDeltas, PR diffs, and blast radius.

## 1. Technical Spikes & Feasibility Discovery (`EXP-*`)

Search prior spikes first; start an **Exploration** (`eidos/explorations/exp-yyyy-nnn.md`) when feasibility is uncertain:

```text
proposed ──► in_progress ──► adopted   (Graduates to DLT-* via decision.resulting_deltas)
                         └──► discarded (Kept in Git so agents never repeat failed spikes)
```

```bash
eidos index search "outbox webhook" --json
eidos context -t "webhook dispatch and outbox throughput" --tier deep --json
eidos spec create exploration EXP-2026-001 --title "Evaluate Outbox Pattern vs Direct Webhook Dispatch"
```

```yaml
---
type: product/exploration
id: EXP-2026-001
title: "Evaluate Transactional Outbox vs Direct Webhook Dispatch"
status: in_progress # proposed | in_progress | adopted | discarded

decision:
  outcome: adopted # adopted | discarded | pivoted
  resulting_deltas:
    - DLT-2026-015
---
# Exploration: Evaluate Transactional Outbox vs Direct Webhook Dispatch

## 1. Hypothesis & Exit Criteria
- **Hypothesis**: PostgreSQL `SKIP LOCKED` outbox polling sustains >=5,000 events/sec at p99 <50ms without Kafka.
- **Exit Criteria**: Max 2 days; >=5,000 events/sec, p99 <50ms, zero lost events on worker kill.

## 2. Questions to Answer
- Does `SKIP LOCKED` batch polling avoid ledger lock contention and recover after endpoint outages?

## 3. Spikes & Prototypes
- **pg-outbox-benchmark**: 4 workers polling 100k queued billing events.

## 4. Outcome & Learnings
- Batch size 250 sustained 6,400 events/sec at p99 18ms with zero duplicates.
```

* **If `adopted`**: Scaffold a SpecDelta (`eidos delta create --title "..." --kind feature`; opt-in `--slug` for a longer slug), set `decision.outcome: adopted` + `decision.resulting_deltas: [<DLT-ID>]`, and record rationale + `rejected_alternatives` in the owning spec's `decisions:`.
* **If `discarded`**: Set `status: discarded` + `decision.outcome: discarded`, recording empirical failure reasons for future `eidos index search` queries.

## 2. SpecDelta Mutation Lifecycle (`DLT-*`)

In **Planned Mode**, adding/removing `CNT-*`/`CMP-*`, altering `CTR-*`, adding/extending `CAP-*`, or modifying `POL-*` is governed by a **SpecDelta** (`eidos/deltas/dlt-*.md`; in monorepos, pass `-p <subproject>/eidos` or run inside `<subproject>`).

### 2.1 End-to-End SpecDelta Workflow

```bash
# 1. Discover affected entities, symbols, and blast radius BEFORE authoring mutations
eidos context -t "webhook signature verification" --tier deep --json
eidos index search "webhook signature" --json
eidos index find-symbol "WebhookSignatureVerifier" --json
eidos index blast-radius CNT-BILLING-API --depth 2 --json

# 2. Scaffold SpecDelta (auto-generates ID, 4-hex suffix, vcs.branch/base_commit;
#    pass opt-in --slug for a longer title slug; commands accept short prefixes)
eidos delta create --title "Add Webhook Signature Verification Contract" --kind feature

# 3. Inspect active SpecDeltas, check target/blast-radius collisions, or transition status
eidos delta list --status active --json
eidos delta conflicts --json
eidos delta show DLT-2026-015 --json
eidos delta status DLT-2026-015 in_review

# 4. Populate mutations + Implementation Plan, then slice EVERY planned file or QUOTED glob bottom-up
#    (Schema: `eidos spec schema delta`; §3 5-Dimension Review fresh BEFORE presenting)
eidos context -f "apps/*/Dockerfile" --tier guardrails --json
eidos context -f src/billing/verifier.py,src/billing/routes.py --tier guardrails --json

# 5. Implement code, specs & unit/INV-* tests (prefer fresh builder from approved DLT-*; refresh vcs.base_commit if stale),
#    run affected tests, verify/audit, diff review & fixes BEFORE apply, then apply + post-apply drift
eidos index affected-tests --uncommitted --json
eidos delta verify DLT-2026-015 --json
eidos delta audit DLT-2026-015 --strict --json
git diff
eidos delta apply DLT-2026-015
eidos drift --uncommitted --json
eidos delta changelog
eidos delta archive --keep-recent 15 --dry-run --json
```

> **`eidos delta apply` Semantics**: Edit code/specs *before* `delta verify`/`apply`—`apply` only verifies post-conditions and stamps `status: applied` (never edits other specs). For follow-ups on an uncommitted applied delta, reset `status: proposed` before `verify` -> `apply`.

### 2.2 SpecDelta Frontmatter, Plan Reconciliation & Schema Rules

> **Critical Authoring & Schema Rules (`delta.schema.yaml`)**:
> 1. **Composable `operation` + `target` Only**: Declare `operation: add | modify | remove | deprecate` and `target: <ENTITY-ID>` (`CNT-*`, `CMP-*`, `CTR-*`, `CAP-*`, `INV-*`, `DOM-*`, `PER-*`, `POL-*`, `DS-*`/`UIC-*`/`CLT-*`/`SCR-*`/`FLOW-*`). Never add `parent:`, `affects:`, or `blast_radius:` (`additionalProperties: false`).
> 2. **Closed `expect:` Schema**: Only `body:`/`frontmatter:` sub-blocks (§2.3); flat keys fail validation.
> 3. **Bottom-Up `## Implementation Plan` Reconciliation**: Slice every file or **quoted** glob (`eidos context -f "apps/*/Dockerfile" --tier guardrails --json` or `-f a,b`; never unquoted shell globs). Declare 1-hop owners (`CMP-*`, parent `CNT-*`, or bound `CTR-*`/`CAP-*`) for structural/boundary changes, plus `DS-*`/`CLT-*`/`UIC-*`/`SCR-*`/`FLOW-*` on design-token or `ui_contract` edits. `SYS-*` and `ARCH-*` cover *unmapped* files only.
> 4. **Avoid `UNMODIFIED` Catch-22s**: Never list a `CNT-*`/`CMP-*` in `mutations:` unless its `.md` changes on disk (`eidos delta verify` rejects unchanged specs as `UNMODIFIED`). Annotate unchanged parent-covered or non-structural files inline in `## Implementation Plan` as `(covered via parent CNT-*)` or `(body-only; no spec mutation)` (`eidos drift --strict` still requires test updates on body-only edits).
> 5. **`INV-*` Pairing, Live Grounding & Review**: Pair planned/modified tests or rules with `INV-*` (`expect.frontmatter: { rule, test_binding }` + parent `invariants.id`/`technical.invariants.id`), cite concrete `INV-*`/`POL-*` limits (word ceilings, coverage, snapshots), verify CLI flags, paths/symlinks, and templates against the live repo, and run §3's 5-Dimension Review autonomously (prefer fresh, no prompt rationale) before presenting.

```yaml
---
type: delta/mutation
id: DLT-2026-015
title: "Add Webhook Signature Verification Contract and Ingestor Component"
status: proposed # proposed | in_review | approved | applied | rejected
vcs:
  branch: feat/webhook-signatures
intent:
  kind: feature # feature | enabler | bug (bug requires bug_classification + severity)
  motivation: "Prevent spoofed billing webhooks via HMAC-SHA256 timestamped signature verification."
mutations:
  - operation: add
    target: CMP-WEBHOOK-VERIFIER
    details: "Introduce WebhookSignatureVerifier in src/billing/verifier.py."
    expect:
      frontmatter:
        source_path: "src/billing/verifier.py"
      body:
        contains:
          - "HMAC-SHA256 signature verification"
  - operation: modify
    target: CTR-BILLING-API
    details: "Require X-Webhook-Signature and X-Webhook-Timestamp headers on POST /v1/usage/webhooks (1.2.0)."
    expect:
      frontmatter:
        version: "1.2.0"
      body:
        contains:
          - "X-Webhook-Signature"
  - operation: modify
    target: CAP-METERED-USAGE
    details: "Extend CAP-METERED-USAGE (1.1.0) with INV-BILL-WEBHOOK-SIG."
    expect:
      frontmatter:
        version: "1.1.0"
        technical.invariants.id:
          - "INV-BILL-WEBHOOK-SIG"
      body:
        contains:
          - "INV-BILL-WEBHOOK-SIG"
  - operation: add
    target: INV-BILL-WEBHOOK-SIG
    details: "Bind INV-BILL-WEBHOOK-SIG to tests/billing/test_webhooks.py::test_webhook_hmac_signature."
    expect:
      frontmatter:
        rule: "HMAC-SHA256"
        test_binding: "tests/billing/test_webhooks.py::test_webhook_hmac_signature"
---
# SpecDelta: Add Webhook Signature Verification Contract and Ingestor Component

## Problem Statement
Prevent spoofed billing webhooks via HMAC-SHA256 timestamped signature verification at ingestion.

## Proposed Specification Changes
- Introduce `CMP-WEBHOOK-VERIFIER` (`WebhookSignatureVerifier` in `src/billing/verifier.py`) under `CNT-BILLING-API`.
- Require `X-Webhook-Signature` and `X-Webhook-Timestamp` on `POST /v1/usage/webhooks` in `CTR-BILLING-API` (`1.2.0`).
- Extend `CAP-METERED-USAGE` (`1.1.0`) with `INV-BILL-WEBHOOK-SIG`.

## Implementation Plan
1. **Core Verifier Component**: Implement `WebhookSignatureVerifier` in `src/billing/verifier.py` with constant-time HMAC-SHA256 and 5-minute replay window checks.
2. **Route & Contract Integration**: Wire `WebhookSignatureVerifier` into `POST /v1/usage/webhooks` and update `CTR-BILLING-API` (`CNT-BILLING-API` covered via `CMP-WEBHOOK-VERIFIER`).
3. **Invariant & Test Verification**: Add `tests/billing/test_webhooks.py::test_webhook_hmac_signature` referencing `INV-BILL-WEBHOOK-SIG`, run `eidos delta verify`, diff review, `eidos delta apply`, and `eidos drift`.
```

### 2.3 Composable `operation` + `target` & `expect:` Post-Conditions

Every entity supports `operation: add | modify | deprecate | remove`, except `SYS-*`/`ARCH-*` (`add`, `modify` only) and `INV-*` (`add`, `modify`, `remove`). `eidos delta verify` checks baseline digest modification (for `modify`; refresh `vcs.base_commit` if authored on an earlier commit) and `expect:` assertions:
* **`expect.frontmatter`**: Match `version` (SemVer), `status`, `severity`, `category`, `source_path` (path/list subset), `rule` (substring), `test_binding` (exact `file::func` on active specs, `TBD` pre-apply), `null` (deleted key), or any nested path (e.g., `technical.components`, `decisions.id`, `invariants.id`).
* **`expect.body`** (comment-stripped Markdown): `contains` and `not_contains` (string or list). Avoid asserting internal helper filenames or fragile prose snippets in `expect.body.contains` or `expect.frontmatter.rule`; prefer stable entity IDs, SemVer versions, `source_path`, and contract operations so later refactors do not break historical deltas.
* **`tombstone:` (Optional top-level block on `remove`/`deprecate`)**: `tombstone: { search_tokens: ["LegacySymbol", "legacy.config_key", "old cli cmd", "assets/legacy"], allowed_reasons: [{ path: "CHANGELOG.md", reason: "Historical note" }] }`. Include retired config keys, CLI phrases, and deleted asset paths in `search_tokens` (not just removed IDs) for `eidos delta audit <ID> --strict`, and keep negative test assertions single-line without repeating tombstoned tokens in wrapped assertion messages (avoids false `active_code_leak` matches).

## 3. Staff Systems Architect 5-Dimension Review (`eidos-review`)

Run **autonomously** before presenting a SpecDelta and on `git diff` *before* `eidos delta apply` (prefer fresh read-only subagent, no prompt rationale; else self-review without rationalizing; fix every finding in author/builder context, fresh fixer only if stuck/bloated; re-review `BLOCKER` fixes fresh, then `apply` + post-apply `eidos drift`):

```bash
eidos drift --uncommitted --json
eidos delta conflicts --json
eidos context -f "<PLANNED_FILE_OR_QUOTED_GLOB>" --tier guardrails --json
eidos context -c <TARGET_ENTITY_ID> --tier deep --json
eidos index blast-radius <TARGET_ENTITY_ID> --depth 2 --json
eidos index find-references <MODIFIED_SYMBOL> --json
eidos delta verify <DLT-ID> --json
eidos delta audit <DLT-ID> --strict --json
```

1. **Blast Radius & 1-Hop Boundary Integrity**: Every structural file/glob in `## Implementation Plan` and `git diff` resolves via `eidos context -f` to `mutations[].target` or its 1-hop neighborhood (`CMP-*`, parent `CNT-*`, bound `CTR-*`/`CAP-*`, plus `DS-*`/`CLT-*`/`UIC-*`/`SCR-*`/`FLOW-*` on design/`ui_contract` edits; `SYS-*`/`ARCH-*` cover unmapped files only), with unchanged parent/non-structural edits annotated inline (`(covered via parent CNT-*)` / `(body-only; no spec mutation)`) to avoid `UNMODIFIED`.
2. **Contract & Public Surface Parity (`CTR-*`, `CMP-*`, `CNT-*`)**: Flags, endpoints, and RPCs are bidirectionally synchronized in `CTR-*` with SemVer bumps; `## Public Surface` matches exact AST symbols with zero `stale_removed_symbol`.
3. **Policies & Invariant Pairing (`POL-*`, `INV-*`)**: Active `POL-*`/`INV-*` limits (word ceilings, `>90%` per-file coverage) are cited concretely, and every new/modified test or rule pairs with an `INV-*` mutation (`expect.frontmatter: { rule, test_binding }`).
4. **Verification Rigor & Live Grounding**: `add`/`modify` targets declare stable `expect: { frontmatter, body }` post-conditions; CLI flags, snapshots, paths/symlinks, and skill templates match the live repo.
5. **Spec Purity & Decisions (`DEC-*`)**: Zero standalone ADRs; trade-offs and `rejected_alternatives` live in `decisions:`; standalone `CMP-*` specs reside in `eidos/architecture/components/` with `container: CNT-*`.

### Review Report Template

```markdown
## Architectural Review: <Target DLT-ID or Branch>
**Verdict**: ✅ APPROVED | ⚠️ APPROVED WITH REVISIONS | ❌ CHANGES REQUESTED

### Automated Gate Status
- **Spec Validation (`eidos validate`)**: PASS / FAIL
- **Drift Gate (`eidos drift`)**: CLEAN / DRIFT DETECTED
- **Delta Verification (`eidos delta verify`)**: PASS / FAIL

### Findings by Severity
- **[BLOCKER]**: Must fix before applying/merging (schema errors, broken invariants, missing `expect:`, unauthorized blast radius).
- **[WARNING]**: Architectural smell, missing `DEC-*` rationale, or incomplete SemVer bump.
- **[NIT]**: Minor clarity or naming improvement.
```
