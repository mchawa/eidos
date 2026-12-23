---
type: delta/mutation
id: DLT-2026-201-HARDEN-CLI-JSON-OUTPUT-9557
title: "Harden CLI JSON Output Purity, Portal SSE/IPv6 Server, and SPA Navigation Resilience"
status: applied
intent:
  kind: bug
  bug_classification: spec_gap
  severity: critical
  motivation: "Eliminate ANSI escape corruption in CLI --json outputs under FORCE_COLOR/PTY, fix the permanent 100% CPU SSE socket spin loop, IPv6 binding crash, and %00 NUL-byte ValueError in eidos portal serve, harden PortalGenerator/Mermaid sanitization and -p spec-root resolution, and fix CatalogView 'ALL' filter wipeout, malformed-% URIError crashes, stale chunk-hydration shadowing, BusinessView search guards, and MemoryView quickstart syntax in the Portal SPA."
vcs:
  branch: main
  base_commit: 21454958c11d727699958a425756e66d2b368629
mutations:
  - operation: modify
    target: CMP-CLI-APP
  - operation: modify
    target: CMP-PORTAL-SERVER
  - operation: modify
    target: CMP-PORTAL-GENERATOR
  - operation: modify
    target: CMP-PORTAL-ASSETS
  - operation: modify
    target: CLT-WEB-PORTAL
  - operation: modify
    target: CAP-LIVING-WEB-PORTAL
  - operation: add
    target: INV-PORTAL-AND-CLI-RESILIENCE-HARDENING
---
# SpecDelta: Harden CLI JSON Output Purity, Portal SSE/IPv6 Server, and SPA Navigation Resilience
