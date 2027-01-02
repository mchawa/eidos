---
name: eidos-plan
description: "Planned-mode workflows: technical explorations (EXP-*), SpecDeltas (eidos delta create/verify/audit/apply, expect: post-conditions, tombstones), and 5-dimension architectural reviews. Load when adding/removing containers or components, making breaking contract or cross-domain changes, running spikes, or reviewing deltas/PRs."
license: MIT
metadata:
  author: mchawa
  version: "6.2.0"
  min_cli_version: "1.0.0"
---
# Eidos Planning, SpecDeltas & Architectural Review (`eidos-plan`)

Governs **Planned Mode** workflows:
1. **Explorations (`EXP-*`)**: Hypothesis-driven spikes for uncertain feasibility.
2. **SpecDeltas (`DLT-*`)**: Formal mutations across product, architecture, security, and design specs.
3. **Architectural Review**: 5-dimension audit, YAGNI Zoom-Out gate, and opt-in Zero-Repo Comprehension check.

## 1. Technical Spikes & Feasibility Discovery (`EXP-*`)

Search prior spikes first; create `EXP-*` (`eidos/explorations/exp-yyyy-nnn.md`) when feasibility is uncertain:

```text
proposed ──► in_progress ──► adopted   (Graduates to DLT-* via decision.resulting_deltas)
                         └──► discarded (Kept in Git so agents never repeat failed spikes)
```

```bash
eidos index search "outbox webhook" --json
eidos context -t "webhook dispatch and outbox throughput" --tier deep --json
eidos spec create exploration EXP-2026-001 --title "Evaluate Outbox vs Direct Webhooks"
```

```yaml
---
type: product/exploration
id: EXP-2026-001
title: "Evaluate Outbox vs Direct Webhooks"
status: in_progress # proposed | in_progress | adopted | discarded

decision:
  outcome: adopted # adopted | discarded | pivoted
  resulting_deltas:
    - DLT-2026-015
---
# Exploration: Evaluate Outbox vs Direct Webhooks

## 1. Hypothesis & Exit Criteria
- **Hypothesis**: PostgreSQL `SKIP LOCKED` sustains >=5,000 events/sec at p99 <50ms without Kafka.
- **Exit Criteria**: <=2 days; >=5,000 events/sec, p99 <50ms, zero lost events on worker kill.

## 2. Questions to Answer
- Does `SKIP LOCKED` avoid ledger lock contention and recover after outages?

## 3. Spikes & Prototypes
- **pg-outbox-benchmark**: 4 workers polling 100k billing events.

## 4. Outcome & Learnings
- Batch 250 sustained 6,400 events/sec at p99 18ms, zero duplicates.
```

* **`adopted`**: Run `eidos delta create --title "..." --kind feature` (opt-in `--slug`), set `decision.outcome: adopted` + `decision.resulting_deltas: [<DLT-ID>]`, and record rationale + `rejected_alternatives` in owning `decisions:`.
* **`discarded`**: Set `status: discarded` + `decision.outcome: discarded` with failure reasons for future `eidos index search` queries.

## 2. SpecDelta Mutation Lifecycle (`DLT-*`)

In **Planned Mode**, adding/removing `CNT-*`/`CMP-*`, altering `CTR-*`, extending `CAP-*`, or modifying `POL-*`/`SEC-*` uses a **SpecDelta** (`eidos/deltas/dlt-*.md`; monorepos: `-p <subproject>/eidos`).

### 2.1 End-to-End SpecDelta Workflow

```bash
# 1. Discover affected entities & blast radius BEFORE authoring
eidos context -t "webhook signature verification" --tier deep --json
eidos index search "webhook signature" --json
eidos index find-symbol "WebhookSignatureVerifier" --json
eidos index blast-radius CNT-BILLING-API --depth 2 --json

# 2. Scaffold SpecDelta (auto-ID + 4-hex suffix + vcs; opt-in --slug; short prefixes work)
eidos delta create --title "Add Webhook Signature Verification Contract" --kind feature

# 3. Inspect active SpecDeltas, conflicts, status
eidos delta list --status active --json
eidos delta conflicts --json
eidos delta show DLT-2026-015 --json
eidos delta status DLT-2026-015 in_review

# 4. Author mutations + Implementation Plan; slice EVERY planned file/QUOTED glob bottom-up
#    (eidos spec schema delta; §3 5-Dimension Review + YAGNI Zoom-Out BEFORE presenting)
eidos context -f "apps/*/Dockerfile" --tier guardrails --json
eidos context -f src/billing/verifier.py,src/billing/routes.py --tier guardrails --json

# 5. Implement (fresh builder from approved DLT-*; refresh stale vcs.base_commit),
#    verify/audit, diff review & fixes BEFORE apply, then apply + post-apply drift
eidos index affected-tests --uncommitted --json
eidos delta verify DLT-2026-015 --json
eidos delta audit DLT-2026-015 --strict --json
git diff
eidos delta apply DLT-2026-015
eidos drift --uncommitted --json
eidos delta changelog
eidos delta archive --keep-recent 15 --dry-run --json
```

> **`eidos delta apply` Semantics**: Edit code/specs *before* `verify`/`apply`—`apply` verifies post-conditions and stamps `status: applied`. For follow-ups on an uncommitted applied delta, reset `status: proposed` before re-running.

### 2.2 SpecDelta Frontmatter, Plan Reconciliation & Schema Rules

> **Critical Authoring & Schema Rules (`delta.schema.yaml`)**:
> 1. **Composable `operation` + `target` Only**: Use `operation: add | modify | remove | deprecate` + `target: <ENTITY-ID>` (`CNT-*`, `CMP-*`, `CTR-*`, `CAP-*`, `INV-*`, `DOM-*`, `PER-*`, `POL-*`, `SEC-*`, `DS-*`/`UIC-*`/`CLT-*`/`SCR-*`/`FLOW-*`); never `parent:`, `affects:`, or `blast_radius:` (`additionalProperties: false`).
> 2. **Closed `expect:` Schema**: Only `body:`/`frontmatter:` sub-blocks (§2.3); flat keys fail.
> 3. **Bottom-Up `## Implementation Plan` Reconciliation**: Slice every file or **quoted** glob (`eidos context -f "apps/*/Dockerfile" --tier guardrails --json` or `-f a,b`; never unquoted). Declare 1-hop owners (`CMP-*`, parent `CNT-*`, bound `CTR-*`/`CAP-*`) on structural/boundary edits, plus `DS-*`/`CLT-*`/`UIC-*`/`SCR-*`/`FLOW-*` on design-token/`ui_contract` edits. `SYS-*`/`ARCH-*` cover *unmapped* files only.
> 4. **Avoid `UNMODIFIED` Catch-22s**: Only list a `CNT-*`/`CMP-*` in `mutations:` if its `.md` changes (`eidos delta verify` rejects unchanged specs as `UNMODIFIED`). Annotate unchanged parent/non-structural files inline in `## Implementation Plan` as `(covered via parent CNT-*)` or `(body-only; no spec mutation)` (`eidos drift --strict` still requires test edits on body-only changes).
> 5. **Pre-Draft YAGNI, `INV-*` Pairing & Review**: Before drafting `mutations:`, run a **Pre-Draft YAGNI / Zoom-Out** check (verify no existing `CNT-*`/`CMP-*` or library solves it, scope `## Non-Goals`, record rejected options in `decisions[].rejected_alternatives`). Pair tests/rules with `INV-*` (`expect.frontmatter: { rule, test_binding }` + parent `invariants.id`/`technical.invariants.id`), cite `INV-*`/`POL-*` limits (word ceilings, coverage, snapshots), verify CLI flags, paths/symlinks, and templates live, and run §3's 5-Dimension Review + Zoom-Out (plus opt-in Zero-Repo Comprehension) before presenting.

```yaml
---
type: delta/mutation
id: DLT-2026-015
title: "Add Webhook Signature Verification"
status: proposed # proposed | in_review | approved | applied | rejected
vcs:
  branch: feat/webhook-signatures
intent:
  kind: feature # feature | enabler | bug (bug requires bug_classification + severity)
  motivation: "Block spoofed billing webhooks via HMAC-SHA256 signature verification."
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
    details: "Require X-Webhook-Signature/Timestamp on POST /v1/usage/webhooks (1.2.0)."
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
# SpecDelta: Add Webhook Signature Verification

## Problem Statement
Block spoofed billing webhooks via timestamped HMAC-SHA256 verification.

## Proposed Specification Changes
- Add `CMP-WEBHOOK-VERIFIER` (`src/billing/verifier.py`) under `CNT-BILLING-API`.
- Require `X-Webhook-Signature`/`X-Webhook-Timestamp` on `POST /v1/usage/webhooks` (`CTR-BILLING-API` `1.2.0`).
- Add `INV-BILL-WEBHOOK-SIG` to `CAP-METERED-USAGE` (`1.1.0`).

## Implementation Plan
1. **Verifier**: Implement `WebhookSignatureVerifier` in `src/billing/verifier.py` (constant-time HMAC-SHA256, 5-min replay window).
2. **Route & Contract**: Wire into `POST /v1/usage/webhooks`, update `CTR-BILLING-API` (`CNT-BILLING-API` covered via `CMP-WEBHOOK-VERIFIER`).
3. **Verification**: Add `tests/billing/test_webhooks.py::test_webhook_hmac_signature` (`INV-BILL-WEBHOOK-SIG`); run `eidos delta verify`, diff review, `eidos delta apply`, and `eidos drift`.
```

### 2.3 Composable `operation` + `target` & `expect:` Post-Conditions

Entities support `add | modify | deprecate | remove` (`SYS-*`/`ARCH-*`/`SEC-*`: `add`, `modify`; `INV-*`: `add`, `modify`, `remove`). `eidos delta verify` checks baseline edits (refresh stale `vcs.base_commit`) and `expect:`:
* **`expect.frontmatter`**: Match `version`, `status`, `severity`, `category`, `source_path`, `rule` (substring), `test_binding` (`file::func`, `TBD` pre-apply), `null` (deleted), or nested paths (`technical.components`, `decisions.id`, `invariants.id`).
* **`expect.body`** (comment-stripped): `contains`/`not_contains` (string/list). Prefer stable IDs, SemVer, `source_path`, and contract ops over fragile prose.
* **`tombstone:` (`remove`/`deprecate`)**: `tombstone: { search_tokens: ["LegacySymbol", "legacy.key", "old cmd", "assets/legacy"], allowed_reasons: [{ path: "CHANGELOG.md", reason: "Historical" }] }` for `eidos delta audit <ID> --strict`; keep negative assertions single-line.

## 3. Staff Systems Architect 5-Dimension Review (`eidos-review`)

Run **autonomously** before presenting a SpecDelta and on `git diff` *before* `eidos delta apply` (prefer fresh read-only subagent with operating envelope/non-goals via `eidos context --envelope --uncommitted --json`, no prompt rationale; else self-review without rationalizing; require concrete in-scope trigger paths—`0` findings is valid; fix `BLOCKER`s + reachable `WARNING`s or dismiss out-of-scope `WARNING`s with spec evidence in author/builder context, fresh fixer only if stuck/bloated; `NIT`s optional; re-review `BLOCKER` fixes fresh, then `apply` + post-apply `eidos drift`):

```bash
eidos drift --uncommitted --json
eidos context --envelope --uncommitted --json
eidos delta conflicts --json
eidos context -f "<PLANNED_FILE_OR_QUOTED_GLOB>" --tier guardrails --json
eidos context -c <TARGET_ENTITY_ID> --tier deep --json
eidos index blast-radius <TARGET_ENTITY_ID> --depth 2 --json
eidos index find-references <MODIFIED_SYMBOL> --json
eidos delta verify <DLT-ID> --json
eidos delta audit <DLT-ID> --strict --json
```

1. **Blast Radius & 1-Hop Boundaries**: Every structural file/glob in `## Implementation Plan` and `git diff` resolves via `eidos context -f` to `mutations[].target` or its 1-hop neighborhood (`CMP-*`, parent `CNT-*`, bound `CTR-*`/`CAP-*`, plus `DS-*`/`CLT-*`/`UIC-*`/`SCR-*`/`FLOW-*` on design/`ui_contract` edits; `SYS-*`/`ARCH-*` cover unmapped files only), with unchanged parent/non-structural edits annotated inline (`(covered via parent CNT-*)` / `(body-only; no spec mutation)`) to avoid `UNMODIFIED`.
2. **Contract & Surface Parity (`CTR-*`, `CMP-*`, `CNT-*`)**: Sync flags/endpoints/RPCs in `CTR-*` with SemVer bumps; match `## Public Surface` to AST symbols with zero `stale_removed_symbol`.
3. **Policies, Security Scope & Invariants (`POL-*`, `SEC-*`, `INV-*`)**: Cite active `POL-*`/`INV-*` limits (word ceilings, `>90%` coverage) and pair tests/rules with `INV-*` (`expect.frontmatter: { rule, test_binding }`). Security `BLOCKER`/`WARNING` findings MUST cite an exact in-scope `TB-*` ID from `eidos/security.md` (`eidos context --envelope`) with a reachable trigger path; never file active `TRUST-*`/`OOS-*` threats as blockers/warnings—emit a non-blocking `[ENVELOPE-CHALLENGE]` note naming the `TRUST-*`/`OOS-*` ID to recommend updating `eidos/security.md`.
4. **Verification & Grounding**: `add`/`modify` targets declare stable `expect: { frontmatter, body }`; CLI flags, snapshots, paths/symlinks, and templates match live repo.
5. **Spec Purity & Decisions (`DEC-*`)**: Zero ADRs; trade-offs/`rejected_alternatives` live in `decisions:`; standalone `CMP-*` reside in `eidos/architecture/components/` with `container: CNT-*`.

### 3.1 Complementary Lenses: Zero-Repo Comprehension & YAGNI Zoom-Out

* **Opt-In Zero-Repo Comprehension Check** *(large, cross-container, breaking-contract, or high-ambiguity `DLT-*`s)*: Pass **strictly the `dlt-*.md` file alone** to a fresh read-only subagent with **zero repo files, zero `eidos context` slices, and zero conversation history** to paraphrase intended behavior and list every unstated assumption, undefined edge case, and ambiguous term (fallback: explicit zero-context self-read pass when subagents are unavailable).
* **YAGNI / Zoom-Out Gate** *(pre-draft necessity check + post-revision anti-bloat pass after fixing 5-Dimension critic findings)*: Challenge whether the change is needed at all or solvable by an existing `CNT-*`/`CMP-*`/library; after revisions, audit only newly introduced complexity/abstractions—pruning speculative bloat or recording rejected options in `decisions[].rejected_alternatives` / `## Non-Goals`.

### Review Report Template

```markdown
## Architectural Review: <Target DLT-ID or Branch>
**Verdict**: ✅ APPROVED | ⚠️ APPROVED WITH REVISIONS | ❌ CHANGES REQUESTED

### Automated Gate Status
- **Spec Validation (`eidos validate`)**: PASS / FAIL
- **Drift Gate (`eidos drift`)**: CLEAN / DRIFT DETECTED
- **Delta Verification (`eidos delta verify`)**: PASS / FAIL
- **Comprehension & Zoom-Out** *(optional)*: PASS / SKIPPED / PRUNED

### Findings by Severity
- **[BLOCKER]**: Reachable in-scope failure—must fix (security findings must cite `TB-*`).
- **[WARNING]**: Reachable smell, missing `DEC-*`, or SemVer gap (security findings must cite `TB-*`).
- **[ENVELOPE-CHALLENGE]** *(non-blocking)*: Stale `TRUST-*`/`OOS-*` precondition—recommend updating `eidos/security.md`.
- **[NIT]**: Optional low-risk polish.
- **[Suggested Memory]** *(optional)*: Non-obvious trap (`eidos memory add`).
```
