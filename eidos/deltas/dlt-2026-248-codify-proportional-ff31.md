---
type: delta/mutation
id: DLT-2026-248-CODIFY-PROPORTIONAL-FF31
title: Codify Proportional Security Model and Explicit Security Non-Goals
status: applied
intent:
  kind: enabler
  motivation: "Codify Eidos's proportional security threat model and explicit security non-goals in SYS-EIDOS (eidos/system.md) via DEC-SYS-PROPORTIONAL-SECURITY-ENVELOPE so future audits, bug hunts, and adversarial diff reviews protect real Git-repo/CI/portal trust boundaries without accumulating high-complexity defenses for out-of-envelope local-attacker or custom-WAF scenarios."
mutations:
  - operation: modify
    target: SYS-EIDOS
    details: "Add DEC-SYS-PROPORTIONAL-SECURITY-ENVELOPE and expand Operating Envelope & Non-Goals in eidos/system.md with explicit in-scope security trust boundaries and out-of-scope security non-goals."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-SYS-PROPORTIONAL-SECURITY-ENVELOPE"
      body:
        contains:
          - "In-Scope Security Trust Boundaries"
          - "Explicit Security Non-Goals"
          - "DEC-SYS-PROPORTIONAL-SECURITY-ENVELOPE"
vcs:
  branch: feat/proportional-security-envelope
  base_commit: 62d36bb50f955f373ff7c1349a4ff9eda9263254
---
# SpecDelta: Codify Proportional Security Model and Explicit Security Non-Goals

## Problem Statement
Eidos is a deterministic CLI and static/local portal meant to live inside a developer-controlled Git repository (`SYS-EIDOS`). Without explicit security boundaries and non-goals in `eidos/system.md`, adversarial reviews and bug-hunt waves treat Eidos like a multi-tenant network service or setuid binary, accumulating thousands of lines of maintenance-heavy defenses (local same-user TOCTOU races, `$PWD` taint heuristics, and custom dual-language Mermaid/CSS WAFs) that sit far outside Eidos's real deployment model.

## Proposed Specification Changes
- Record `DEC-SYS-PROPORTIONAL-SECURITY-ENVELOPE` in `SYS-EIDOS` (`eidos/system.md`) defining Eidos's proportional security posture, rejected extremes, and transition rule for pre-existing legacy hardening invariants.
- Expand `## Operating Envelope & Non-Goals` in `eidos/system.md` with explicit **In-Scope Security Trust Boundaries** (fork-PR CI lint safety, localhost/shared-origin portal hygiene, and Eidos's own distribution supply chain), **Explicit Security Non-Goals** (local concurrent same-user TOCTOU races, adversarial `$PWD`/shell-state smuggling, custom parser-level WAFs beyond Mermaid `securityLevel: "strict"` + `DOMPurify`, and multi-tenant host/sandbox isolation), and a legacy-hardening transition note.

## Non-Goals
- No production Python/TypeScript code deletions, invariant retirements, or test removals in this delta; any follow-up code simplification will be governed by separate, scoped SpecDeltas after review.

## Implementation Plan
1. Update `eidos/system.md` (`SYS-EIDOS`) with `DEC-SYS-PROPORTIONAL-SECURITY-ENVELOPE`, explicit security trust boundaries and non-goals, and the legacy-hardening transition rule under `## Operating Envelope & Non-Goals`.
2. Verify with `eidos delta verify DLT-2026-248 --json`, `eidos validate eidos --fail-on-warnings --json`, `eidos drift --uncommitted --json`, and live `eidos/system.md` tests (`tests/test_validator.py::test_validate_eidos_specifications`, `tests/test_portal.py`, and `src/eidos/portal/frontend/tests/markdown.test.ts`).
3. Perform a fresh-context adversarial diff review, apply `DLT-2026-248`, and run a final post-apply `eidos drift --uncommitted --json`.
