---
type: product/capability
id: CAP-EXPLORATION-DISCOVERY
title: "Product Exploration & Hypothesis Spikes"
domain: DOM-SPEC-ENGINE
status: active
version: "1.2.0"

business:
  personas:
    - eidos/personas/software-architect.md
    - eidos/personas/software-engineer.md
    - eidos/personas/product-lead.md
    - eidos/personas/autonomous-agent.md
  policies:
    - eidos/policies/git-source-of-truth.md

technical:
  containers:
    - "CNT-EIDOS-CORE"
  contracts:
    - "CTR-EIDOS-CLI"
  invariants:
    - id: INV-SPIKE-ISOLATION
      rule: "Exploration spikes must execute on isolated Git branches and never mutate production specifications directly."
      test_binding: "tests/test_scaffolder.py::test_scaffold_all_spec_types"
---
# Capability: Product Exploration & Hypothesis Spikes

## Job To Be Done (JTBD)
Investigate early ideas, technical feasibility, and architectural benchmarks in sandboxed spikes before committing to formal specifications.

## Intent
Allows product managers and engineers to conduct high-uncertainty research without being burdened by strict acceptance criteria prematurely. When an exploration validates its hypothesis, it graduates into a formal `SpecDelta`. If discarded or adopted, older terminal explorations beyond the `keep_recent` window are partitioned and slimmed into `eidos/explorations/archive/` (`== Core Hypothesis` and `== Findings & Learnings`) via `eidos delta archive` while preserving `graduated_from` and `decision.resulting_deltas` traceability.
