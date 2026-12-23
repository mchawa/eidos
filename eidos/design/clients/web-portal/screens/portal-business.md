---
type: design/screen
id: SCR-PORTAL-BUSINESS
title: "Business Architecture & Governance View"
route: "/business"
status: active

slots:
  domains_table: "UIC-PORTAL-SHELL"
  capabilities_table: "UIC-PORTAL-SHELL"
  personas_grid: "UIC-PORTAL-SHELL"
  invariants_matrix_table: "UIC-PORTAL-SHELL"

states:
  - name: "loading"
    description: "Skeleton loader displayed during domain retrieval."
  - name: "active"
    description: "Interactive view presenting product domains, capabilities, policies, system rules, and personas with human-readable titles."
  - name: "error"
    description: "Alert state when product specifications are missing or invalid."
---
# Screen: Business Architecture & Governance View

## 1. View Purpose & Business Context
The Business Architecture View (`SCR-PORTAL-BUSINESS`) leads the product-engineering conversation with a clean, de-carded editorial layout using human-readable titles, humanized badges, and plain-language labels (never rendering raw ID slugs, literal backticks, or raw test file paths):
- **Domains & Capabilities**: Divided domain sections with mission statements and indented clickable capability rows (eliminating nested cards), searchable across both domain fields and nested capability titles/IDs/summaries/JTBD via `#businessSearchInput`.
- **Policies**: Scannable divided rows presenting organization-wide compliance constraints with humanized category and severity badges (`Mandatory`, `Warning`, `Advisory`), matching policy-to-capability bindings via boundary-delimited entity references (`matchesEntityRef`) so prefix-overlapping policy IDs never cross-bind.
- **Personas**: Clean divided stakeholder rows listing human and automated actors with archetype badges, roles, and key goals.
- **System Rules & Automated Verification**: Semantic responsive sticky-header table (`#businessRulesTable` inside a keyboard-scrollable `.table-wrapper`) listing verified rules, guarantees, owning sources, and `Test Verified` status.
- **De-Carded Drawers**: Inspection drawers collapse verbose structured metadata into native `<details>` disclosures so full Markdown specification prose leads clearly, paired with `"Open in Full Reader"` escalation.
