---
type: delta/mutation
id: DLT-2026-241-HARDEN-PORTAL-3DE7
title: "Harden portal drawer handoff, draft frontmatter resilience, chunk hydration, and validation routing"
status: applied
intent:
  kind: enabler
  motivation: "Remediate Wave 3 deep-audit findings P1-P4 across PortalGenerator, Mermaid diagram generation, spec-edge indexing, and the React SPA bundle: preserve in-view Container-to-Contract drawer handoff, coerce malformed draft frontmatter cleanly, separate pure data projection from global spec-chunk registration, and route Validation Issues and missing typed-collection entities to the Catalog Docs Reader."
mutations:
  - target: CMP-PORTAL-GENERATOR
    operation: modify
    details: "Coerce malformed draft frontmatter fields (contracts.provides/consumes, invariants, decisions, variants, states, slots) across generator.py and mermaid.py."
    expect:
      body:
        contains:
          - "guards null or malformed draft frontmatter sub-dicts and collections"
  - target: CMP-INCREMENTAL-SYNC-ENGINE
    operation: modify
    details: "Coerce non-list malformed draft frontmatter fields safely via _as_list in rebuild_spec_edges so get_portal_data index sync never crashes on draft specs."
    expect:
      body:
        contains:
          - "coercing non-list malformed draft frontmatter fields safely via `_as_list`"
  - target: INV-PORTAL-HANDOFF-CHUNKS-AND-DRAFT-RESILIENCE
    operation: add
    details: "Bind Track 3D portal draft frontmatter, drawer handoff, pure chunk hydration, and validation routing invariant to automated tests."
    expect:
      frontmatter:
        test_binding: tests/test_portal_generator_hardening.py::test_inv_portal_handoff_chunks_and_draft_resilience
  - target: CMP-PORTAL-ASSETS
    operation: modify
    details: "Decouple Container-to-Contract drawer handoff from App.selection clearing, split pure projectPortalData from effect-scoped registerSpecChunks, guard frontend arrays/slots, and route Validation Issues and orphan entities to Catalog Docs Reader."
    expect:
      body:
        contains:
          - "isEntityInTabCollection"
          - "pure `projectPortalData` inside lazy"
          - "without clearing `App.selection` during Container-to-Contract handoff"
  - target: CLT-WEB-PORTAL
    operation: modify
    details: "Co-evolve Web Portal client spec for isEntityInTabCollection fallback, pure projectPortalData, Validation Issues reader routing, and Container-to-Contract drawer handoff."
    expect:
      body:
        contains:
          - "isEntityInTabCollection"
          - "projectPortalData"
vcs:
  branch: feat/dlt-2026-241-portal-handoff-chunks-and-routing
  base_commit: e0be86c
---
# SpecDelta: Harden portal drawer handoff, draft frontmatter resilience, chunk hydration, and validation routing

## Problem Statement
Wave 3 deep auditing identified four functional defects in the Living Web Portal backend and SPA (P1–P4):
1. Clicking a Contract pill inside a deep-linked Container Inspector closed the Contract drawer immediately because `onCloseInspector()` cleared `App.selection`.
2. Malformed draft frontmatter (`contracts.provides: null`, scalar/dict items, non-list `invariants`/`decisions`/`variants`/`states`, non-dict `slots`) crashed `get_portal_data()`, `rebuild_spec_edges`, `mermaid.py`, and frontend views.
3. Single-chunk hydration called `hydratePortalData` -> `registerSpecChunks` inside a `setData` updater, bumping `registerGeneration` and cancelling concurrent in-flight chunk fetches.
4. Clicking a broken-type or orphan `CMP-*` spec under HomeView Validation Issues routed blindly by ID prefix instead of opening the Catalog Docs Reader.

## Proposed Specification Changes
Co-evolve `CMP-PORTAL-GENERATOR`, `CMP-INCREMENTAL-SYNC-ENGINE`, `CMP-PORTAL-ASSETS`, and `CLT-WEB-PORTAL`, add `INV-PORTAL-HANDOFF-CHUNKS-AND-DRAFT-RESILIENCE`, and rebuild `assets/portal/bundle.html.gz`.

## Implementation Plan
1. Coerce draft frontmatter collections cleanly in `generator.py`, `mermaid.py`, and `spec_edges.py` and add frontend array/object guards.
2. Close local container inspector state inside `setInspectedContract` in `ArchitectureView.tsx` without clearing `App.selection`.
3. Split pure `projectPortalData` from effect-scoped `registerSpecChunks` in `App.tsx`.
4. Pass `{ mode: "reader" }` in `HomeView.tsx` Validation Issues and verify typed-collection membership via `isEntityInTabCollection` in `App.tsx`.
5. Run Vitest, rebuild `assets/portal/bundle.html.gz`, verify bundle size and zero-remote-URL checks, and run Python portal tests.
