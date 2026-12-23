---
type: product/capability
id: CAP-MULTI-DESIGN-SYSTEMS
title: "Multi-Design Systems, W3C Tokens & Client Surface Management"
domain: DOM-EXPERIENCE-PORTAL
status: active
version: "1.4.0"

business:
  personas:
    - eidos/personas/design-engineer.md
    - eidos/personas/software-engineer.md
    - eidos/personas/product-lead.md
    - eidos/personas/autonomous-agent.md
  policies:
    - eidos/policies/git-source-of-truth.md
    - eidos/policies/continuous-documentation-sync.md

experience:
  clients:
    - "eidos/design/clients/web-portal/client.md"
  design_systems:
    - "eidos/design/systems/core/system.md"
  screens:
    - "eidos/design/clients/web-portal/screens/portal-design.md"
  flows:
    - "eidos/design/clients/web-portal/flows/spec-exploration.md"

technical:
  containers:
    - "CNT-EIDOS-PORTAL"
    - "CNT-EIDOS-CORE"
  contracts:
    - "CTR-EIDOS-CLI"
  invariants:
    - id: INV-W3C-DTCG-COMPLIANCE
      rule: "Design tokens must adhere to W3C Design Tokens Community Group ($value, $type, $description) standard structure in an existing tokens.manifest JSON file verified via is_relative_to(repo_root) path containment, and design system extends chains across DS-* specifications must remain acyclic."
      test_binding: "tests/test_validator.py::test_validate_eidos_specifications"
    - id: INV-CLIENT-DESIGN-BINDING
      rule: "Every client manifest (CLT-*) across web, mobile-ios, mobile-android, desktop, tui, cli, and multi-platform targets must explicitly reference a valid design system (DS-*) and container manifest (CNT-*)."
      test_binding: "tests/test_validator.py::test_validate_eidos_specifications"
    - id: INV-DESIGN-SCREEN-CLIENT-OWNERSHIP
      rule: "Every design/screen (SCR-*) specification must be scaffolded with explicit --client into and reside strictly under eidos/design/clients/<client>/screens/<screen>.md, and every status: active design/screen must be referenced in screens: of at least one design/client (CLT-*) specification."
      test_binding: "tests/test_validator.py::test_design_screen_client_path_and_ownership_enforcement"
---
# Capability: Multi-Design Systems, W3C Tokens & Client Surface Management

## Job To Be Done (JTBD)
Govern brand tokens, multi-client application targets, UI component contracts, and interaction flows as first-class living specifications synchronized with code.

## Intent
Visual design systems, component state machines, and client runtimes frequently suffer from token drift and undocumented edge cases. This capability elevates frontend design into a first-class living specification pillar, enabling multi-client applications (`CLT-*`), canonical UI component contracts (`UIC-*`), screen state machines (`SCR-*`), and interaction flows (`FLOW-*`) directly inside Git.

## Key Responsibilities
- Cataloging base and branded design systems (`DS-*`) with `extends` inheritance chains, repository-contained `tokens.manifest` path verification (`is_relative_to`), and interactive recursive W3C DTCG token tree inspection.
- Mapping client targets (`web`, `mobile-ios`, `mobile-android`, `desktop`, `tui`, `cli`, `multi-platform`) to their bound design systems, C4 containers, and client-owned screens (`eidos/design/clients/<client>/screens/<screen>.md`, `INV-DESIGN-SCREEN-CLIENT-OWNERSHIP`).
- Formalizing multi-step user interaction flows with visual state-transition diagrams.
