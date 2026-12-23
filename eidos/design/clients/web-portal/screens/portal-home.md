---
type: design/screen
id: SCR-PORTAL-HOME
title: "Portal Executive Dashboard & Home View"
route: "/"
status: active

slots:
  hero_archetype_banner: "UIC-PORTAL-SHELL"
  hero_stat_grid: "UIC-PORTAL-METRIC-CARD"
  quick_navigation_cards: "UIC-PORTAL-METRIC-CARD"
  recent_deltas_stream: "UIC-PORTAL-SHELL"

states:
  - name: "loading"
    description: "Skeleton loader displayed during /api/data initial load."
  - name: "active"
    description: "Interactive dashboard displaying system metrics, archetype summary, and recent mutation feeds."
  - name: "error"
    description: "Graceful error alert when specifications or API payload fails to load."
---
# Screen: Portal Executive Dashboard & Home View

## 1. View Layout & Visual Hierarchy
The Home View (`SCR-PORTAL-HOME`) serves as the central landing page and executive dashboard of the Eidos Living Web Portal with human-readable titles and plain-language labels throughout:
- **System Overview Banner**: Summarizes the system title, plain-language overview, specification validation health (`Up to Date`, `Sync Needed`, and `Live` real-time status), and a clickable amber badge whenever non-blocking advisory validation `warnings` are present, without raw system ID slugs or methodology jargon.
- **KPI Metrics Grid**: Surfaces critical system figures at a glance: Specifications, Domains, Capabilities, System Containers, Active Changes, and Automated Checks.
- **Governance Health Scorecard**: Displays deterministic repository coverage metrics across Source Ownership %, Public Surfaces %, Verified Contracts %, Verified Capabilities %, Advisory Warnings, and Import Boundary Debt.
- **Quick Navigation & How Documentation Stays Current**: Direct entry points to Business & Domains, Architecture, Design Systems, and Changes alongside plain-language guidance cards (Routine Updates, Planned Changes, Living Decisions).
- **Validation & Governance Diagnostics**: Collapsible static/live diagnostics drawer surfacing validation issues, broken links, a collapsible amber advisory `warnings` list, and real-time uncommitted drift with human-readable document and component titles linked directly to the corresponding specification reader.
- **Recent Changes Feed & System Rules**: Summarizes recent change proposals and verified rules using humanized titles and plain `Test Verified` indicators.
