---
type: product/domain
id: DOM-EXPERIENCE-PORTAL
title: "Multi-Design Systems & Living Web Portal"
status: active
classification: supporting
---
# Domain: Multi-Design Systems & Living Web Portal

## Domain Vision
This domain empowers product managers, architects, design technologists, and stakeholders to explore, inspect, and experience living specifications through an interactive visual interface. It seamlessly unites W3C design tokens, client application surfaces, interaction flow diagrams, and C4 architecture models without external build tooling or runtime dependencies.

## Boundaries & Scope

- **Responsibilities**:
  - Catalog and organize multi-design systems (`DS-*`) conforming to W3C Design Tokens Community Group (DTCG) standards.
  - Manage client applications (`CLT-*`), screen state machines (`SCR-*`), UI components (`UIC-*`), and interaction flows (`FLOW-*`).
  - Serve an embedded, zero-dependency living web documentation portal (`eidos portal serve`) visualizing architecture, specs, and tokens.
  - Compile and export static documentation portals (`eidos portal build`) for CI/CD hosting on GitHub/GitLab Pages.
  - Render interactive C4 Mermaid diagrams, dependency graphs, and SpecDelta Kanban boards.
- **Out of Scope**:
  - Parsing and validating AST schemas (delegated to `DOM-SPEC-ENGINE`).
  - Git drift detection and VCS reconciliation (delegated to `DOM-VCS-LIFECYCLE`).
  - Agent plugin packaging, skills, and intelligence adapters (delegated to `DOM-AGENT-INTELLIGENCE`).
