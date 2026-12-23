---
type: delta/mutation
id: DLT-2026-229-UNIFY-PORTAL-LIVE-ENTITY-BAAC
title: "Unify Portal Live Entity Selection Hook and Backend Mermaid Click Sanitizer Parity"
status: applied
intent:
  kind: enabler
  motivation: "Eliminate stale object-snapshot React drawers, case-sensitive #/design/<id> deep-link failures, stuck overlays on cross-navigation, and backend Mermaid click/click-* diagram node stripping (4 verified portal bugs) by introducing a shared ID-only useSelectedEntity hook for DesignView and BusinessView and aligning backend portal/mermaid.py click directive sanitization with frontend lib/mermaid.ts."
mutations:
  - operation: modify
    target: CMP-PORTAL-ASSETS
    details: "Add shared ID-only frontend selection hook src/eidos/portal/frontend/src/lib/useSelectedEntity.ts (exact-then-case-insensitive matching, useMemo live derivation across SSE reloads, and automatic overlay close on entity deletion or cross-navigation), migrate DesignView.tsx and BusinessView.tsx off object-snapshot React state, rebuild assets/portal/bundle.html.gz within <= 5 MiB, and record DEC-PORTAL-UNIFIED-LIVE-ENTITY-SELECTION."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-PORTAL-UNIFIED-LIVE-ENTITY-SELECTION"
      body:
        contains:
          - "useSelectedEntity"
          - "DEC-PORTAL-UNIFIED-LIVE-ENTITY-SELECTION"
  - operation: modify
    target: CLT-WEB-PORTAL
    details: "Document unified ID-only live entity selection (useSelectedEntity) across BusinessView and DesignView (live SSE drawer refresh, auto-close on deletion/navigation, and case-insensitive #/design/<id> deep-linking) on CLT-WEB-PORTAL so adding src/eidos/portal/frontend/src/lib/useSelectedEntity.ts satisfies ui_contract design-drift coverage."
    expect:
      body:
        contains:
          - "useSelectedEntity"
  - operation: modify
    target: CAP-LIVING-WEB-PORTAL
    details: "Bump CAP-LIVING-WEB-PORTAL from 1.12.0 to 1.13.0 and bind INV-PORTAL-LIVE-SELECTION-AND-MERMAID-CLICK-PARITY."
    expect:
      frontmatter:
        version: "1.13.0"
        technical.invariants.id:
          - "INV-PORTAL-LIVE-SELECTION-AND-MERMAID-CLICK-PARITY"
      body:
        contains:
          - "INV-PORTAL-LIVE-SELECTION-AND-MERMAID-CLICK-PARITY"
  - operation: add
    target: INV-PORTAL-LIVE-SELECTION-AND-MERMAID-CLICK-PARITY
    details: "Bind INV-PORTAL-LIVE-SELECTION-AND-MERMAID-CLICK-PARITY on CAP-LIVING-WEB-PORTAL to tests/test_portal_guardrails.py::test_inv_portal_live_selection_and_mermaid_click_parity."
    expect:
      frontmatter:
        rule: "useSelectedEntity"
        test_binding: "tests/test_portal_guardrails.py::test_inv_portal_live_selection_and_mermaid_click_parity"
vcs:
  branch: fix/dlt-2026-229-portal-live-selection
  base_commit: b18b58d60a555eca1a6ad2ae623d860992ab4c7f
---
# SpecDelta: Unify Portal Live Entity Selection Hook and Backend Mermaid Click Sanitizer Parity

## Problem Statement

A full-codebase functional bug hunt independently reproduced **4 functional portal bugs** across the Python Mermaid backend and React SPA views:

1. **Backend Mermaid sanitizer deletes valid `click` / `click-*` diagram nodes & edges (`src/eidos/portal/mermaid.py:952-975`)**: `_is_unsafe_mermaid_click_statement` matches `^click\b` and strips any non-`href` statement, deleting valid flowchart edges (`click --> submitted`, `click-handler --> api`) and sequence messages (`click->>api: POST`) that frontend `lib/mermaid.ts:106-119` already preserves.
2. **Case-sensitive `#/design/<id>` deep-link failure (`DesignView.tsx:355-391`)**: All five `initialSelectedId` lookups in `DesignView` compare `x.id === initialSelectedId` without the case-insensitive `toUpperCase()` fallback used by every other portal view.
3. **Stuck overlays on Design cross-navigation (`DesignView.tsx:348-405,1586-1610`)**: Consuming a new `initialSelectedId` via `Cmd+K`, URL hash, or in-drawer `xref:`/`<<ID>>` links leaves an open `Sheet` drawer (`inspectingItem`) or `FullscreenDialog` (`fullscreenFlow`) stuck over the newly selected entity.
4. **Stale object snapshots across SSE live reloads & deletions (`BusinessView.tsx:148-197`, `DesignView.tsx:332-405`)**: Unlike `DeltasView`, `ExplorationsView`, `ArchitectureView`, and `MemoryView`, `BusinessView` and `DesignView` store full entity object snapshots in React state, keeping open drawers and full-screen flow modals frozen on stale metadata/prose across `eidos portal serve` live reloads and open after spec deletions.

## Proposed Specification Changes

### 1. Shared ID-Only Live Entity Selection Hook (`CMP-PORTAL-ASSETS`, `CLT-WEB-PORTAL`, `DEC-PORTAL-UNIFIED-LIVE-ENTITY-SELECTION`)
- Create `src/eidos/portal/frontend/src/lib/useSelectedEntity.ts` (zero new npm dependencies, air-gapped bundle `<= 5 MiB` under `INV-PORTAL-AIR-GAPPED-BUNDLE`):
  * Provides canonical exact-then-case-insensitive entity lookup (`findEntityById`) and ID-only selection state derived live from the current `data` collections via `useMemo`.
  * Automatically clears selection (invoking `onClearSelected`) when the referenced entity disappears from `data` after an SSE live reload.
- Migrate `src/eidos/portal/frontend/src/components/views/DesignView.tsx` (`inspectingItem` -> `{ kind, id }`, `fullscreenFlow` -> `fullscreenFlowId`, all 5 `initialSelectedId` lookups -> `findEntityById`, clearing both `fullscreenFlowId` and `inspectingItem` on every consumed navigation) and `src/eidos/portal/frontend/src/components/views/BusinessView.tsx` (`selectedEntity` -> `{ type, id }`) onto `useSelectedEntity.ts`.
- Update `eidos/design/clients/web-portal/client.adoc` (`CLT-WEB-PORTAL`) to document unified ID-only live entity selection across `DesignView` and `BusinessView` (satisfying `ui_contract` design-drift coverage when adding `useSelectedEntity.ts`).
- Rebuild `assets/portal/bundle.html.gz` via `python src/eidos/portal/frontend/scripts/build_assets.py` (`--check` passing `<= 5 MiB` and zero remote URLs).

### 2. Backend Mermaid `click` Sanitizer Parity (`src/eidos/portal/mermaid.py`, body-only)
- Align `_is_unsafe_mermaid_click_statement` in `src/eidos/portal/mermaid.py` `(body-only; no spec mutation)` with frontend `src/eidos/portal/frontend/src/lib/mermaid.ts:106-119`: require whitespace after `click` (`^click\s+`) and exclude Mermaid diagram edge/arrow/message operators (`-->`, `==>`, `-.->`, `->>`, `-->>`, etc.) so valid `click` and `click-*` nodes/participants are preserved while `click <id> call ...` and unsafe `javascript:`/`data:`/`vbscript:` URIs remain stripped. Keep any added helper strictly `_`-prefixed.

### 3. Capability Invariant & Dual Regression Suites (`CAP-LIVING-WEB-PORTAL` `1.13.0`, `INV-PORTAL-LIVE-SELECTION-AND-MERMAID-CLICK-PARITY`)
- Add Vitest regressions in `src/eidos/portal/frontend/tests/portal-live-selection.test.ts` testing case-insensitive `#/design/<lowercase-id>` deep-links, overlay clearing on cross-navigation, SSE live-reload refresh, and auto-close on deletion across `DesignView` and `BusinessView`.
- Bind `INV-PORTAL-LIVE-SELECTION-AND-MERMAID-CLICK-PARITY` (`tests/test_portal_guardrails.py::test_inv_portal_live_selection_and_mermaid_click_parity`) verifying backend Mermaid `click`/`click-*` node preservation vs. unsafe `click call`/`javascript:` stripping, presence/usage of `useSelectedEntity.ts` in `DesignView.tsx` and `BusinessView.tsx`, and air-gapped bundle parity (`POL-STATEMENT-TEST-COVERAGE` `> 90.0%` on `mermaid.py`).

## Implementation Plan

1. **Shared Live Selection Hook & View Migration (`CMP-PORTAL-ASSETS`, `CLT-WEB-PORTAL`)**:
   * Create `src/eidos/portal/frontend/src/lib/useSelectedEntity.ts` with `findEntityById` and ID-only live selection hooks.
   * Migrate `src/eidos/portal/frontend/src/components/views/{DesignView,BusinessView}.tsx` onto `useSelectedEntity.ts`, clearing open drawers/modals on cross-navigation and deriving live objects from `data`.
   * Add Vitest tests in `src/eidos/portal/frontend/tests/portal-live-selection.test.ts` and rebuild `assets/portal/bundle.html.gz` via `python src/eidos/portal/frontend/scripts/build_assets.py`.
2. **Backend Mermaid Click Parity (body-only)**:
   * Tighten `_is_unsafe_mermaid_click_statement` in `src/eidos/portal/mermaid.py` `(body-only; no spec mutation)` to match frontend `lib/mermaid.ts` without changing public signatures.
3. **Specs, Invariant Tests & Verification (`CMP-PORTAL-ASSETS`, `CLT-WEB-PORTAL`, `CAP-LIVING-WEB-PORTAL`)**:
   * Add `tests/test_portal_guardrails.py::test_inv_portal_live_selection_and_mermaid_click_parity`, update `eidos/architecture/components/portal-assets.adoc`, `eidos/design/clients/web-portal/client.adoc`, and `eidos/domains/experience-portal/capabilities/living-web-portal.adoc` (`1.13.0`), then run `pnpm --dir src/eidos/portal/frontend test -- --run`, `uv run pytest --cov=src/eidos tests/test_portal_guardrails.py tests/test_portal.py`, `uv run ruff check src/ tests/`, `uv run ty check src/`, `uv run eidos delta verify DLT-2026-229-UNIFY-PORTAL-LIVE-ENTITY-BAAC --json`, `uv run eidos delta apply DLT-2026-229-UNIFY-PORTAL-LIVE-ENTITY-BAAC`, and `uv run eidos drift --uncommitted --json`.
