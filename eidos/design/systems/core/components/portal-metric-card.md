---
type: design/ui-component
id: UIC-PORTAL-METRIC-CARD
title: "Dashboard Metric Card"
design_system: "DS-CORE"
status: active
category: data_display

variants:
  - name: "standard"
    description: "Compact KPI card displaying count value, label, and category accent indicator."
  - name: "actionable"
    description: "Clickable card that navigates directly to the corresponding portal section."

states:
  - default
  - hover
  - active
---
# UI Component: Dashboard Metric Card

## 1. Visual Presentation
The Dashboard Metric Card (`UIC-PORTAL-METRIC-CARD`) displays high-level system indicators using plain human terminology (e.g. Specifications, Domains, Capabilities, System Containers, Active Changes, and Automated Checks).
Each card features:
- Numeric metric value with high visual weight.
- Categorical uppercase subtitle label.
- Subtle colored accent border on hover.

## 2. Accessibility & Verification
- **WCAG Conformance**: Level AA (`aria-role: region`).
- **Keyboard Navigation**: When clickable, Enter or Space activates navigation to the linked view.
- **Automated Verification**: Exercised by `tests/test_portal.py::test_portal_data_generation`.
