---
type: delta/mutation
id: DLT-2026-237-HARDEN-SEMANTIC-8464
title: "Harden Semantic Model Provisioning, Portal Scroll/Route/Flow UX, and Supply-Chain Workflows"
status: applied
intent:
  kind: enabler
  motivation: "Remediate Wave 2 deep-audit Track 2C findings (C1-C12): serialize semantic model provisioning under an OS advisory lock with on-disk SHA-256 verification and full pruned-graph/session/custom-encoder cache invalidation, coordinate portal body scroll locking via ref-counted useBodyScrollLock with bidirectional route-to-drawer sync, multi-client flow reachability, CommandDialog UX fixes, and ArchitectureView inspector cleanup, and harden Dependabot/DevContainer supply-chain workflows."
mutations:
  - operation: modify
    target: CMP-SEMANTIC-EMBEDDING-ENGINE
    details: "Serialize setup_semantic_model on model_setup.lock with unique staged .part files verified on disk, atomic .manifest.json merge/write, force/refresh eviction of *.pruned.onnx and _SESSION_CACHE, and _CUSTOM_ENCODE_FNS cleanup on encode_fn=None."
    expect:
      body:
        contains:
          - "DEC-SEMANTIC-LOCKED-MODEL-SETUP-AND-CACHE-INVALIDATION"
          - "INV-SEMANTIC-PORTAL-AND-WORKFLOW-HARDENING"
          - "model_setup.lock"
  - operation: modify
    target: CMP-PORTAL-ASSETS
    details: "Introduce ref-counted useBodyScrollLock across Sheet and Full-Page C4, keep #designClientSelect accessible on the User Flows tab with FLOW-* client switching, close route-opened drawers when initialSelectedId clears across all 6 views, harden CommandDialog trim/clamp/Cmd+K/scrollIntoView, and clear inspectedComponentId on ArchitectureView close."
    expect:
      body:
        contains:
          - "DEC-PORTAL-REFCOUNTED-SCROLL-LOCK-AND-ROUTE-SYNC"
          - "useBodyScrollLock"
  - operation: modify
    target: CLT-WEB-PORTAL
    details: "Co-evolve Web Living Documentation Portal client specification with ref-counted useBodyScrollLock, bidirectional route-to-drawer clear sync, multi-client Flows selector/deep-link switching, CommandDialog UX fixes, and ArchitectureView close cleanup."
    expect:
      body:
        contains:
          - "useBodyScrollLock"
          - "designClientSelect"
vcs:
  branch: feat/dlt-2026-237-semantic-portal-workflow-hardening
  base_commit: 95e2913c111e19343e7f6c252cd6caa587ffe199
---
# SpecDelta: Harden Semantic Model Provisioning, Portal Scroll/Route/Flow UX, and Supply-Chain Workflows

## Problem Statement
Wave 2 deep auditing of Eidos `v0.45.0` uncovered 12 verified functional and security findings across three subsystems:

1. **Semantic Model Provisioning & Cache Invalidation (C1–C3)**: `setup_semantic_model` lacked an OS advisory lock, staged downloads to a deterministic `.part` path while hashing only in-memory HTTP chunks, wrote `.manifest.json` non-atomically, left stale `*.pruned.onnx` graphs and `_SESSION_CACHE` entries behind on `force=True`, and `sync_spec_embeddings(..., encode_fn=None)` left stale `_CUSTOM_ENCODE_FNS` entries active.
2. **Portal DOM & Route State Coordination (C4–C8)**: `<Sheet>` clobbered `document.body.style.overflow` even when mounted closed (`open=false`), `#designClientSelect` was unmounted on the `"flows"` tab while `FLOW-*` deep links failed to switch `selectedClientId`, clearing `#/<tab>/<id>` back to `#/<tab>` left drawers stuck open across all 6 entity views, `CommandDialog` failed to trim queries, clamp `selectedIndex`, toggle on `Cmd+K`, or scroll active items into view, and closing `ArchitectureView`'s Container Inspector leaked `inspectedComponentId`.
3. **Auxiliary Workflow & Dev Container Supply-Chain Security (C9–C12)**: `dependabot-auto-merge.yml` checked only HEAD commit author while `dependabot-portal-bundle.yml` stacked a `github-actions[bot]` commit without checking prior PR commits, `dependabot-auto-merge.yml` lacked `blocked`/`behind`/`CHANGES_REQUESTED` guards, `devcontainer-features/src/eidos/install.sh` piped a floating unpinned `https://astral.sh/uv/install.sh` script as root, and `with_semantic.sh` never verified `[semantic]` imports nor ran before GHCR publish in `release.yml`.

## Proposed Specification Changes
- Co-evolve `CMP-SEMANTIC-EMBEDDING-ENGINE` with `DEC-SEMANTIC-LOCKED-MODEL-SETUP-AND-CACHE-INVALIDATION` and bound invariant `INV-SEMANTIC-PORTAL-AND-WORKFLOW-HARDENING`.
- Co-evolve `CMP-PORTAL-ASSETS` with `DEC-PORTAL-REFCOUNTED-SCROLL-LOCK-AND-ROUTE-SYNC` and rebuild `assets/portal/bundle.html.gz`.

## Implementation Plan
1. Harden `src/eidos/core/index/semantic/model.py` and `sync.py` (C1–C3).
2. Add `src/eidos/portal/frontend/src/hooks/useBodyScrollLock.ts` and harden `sheet.tsx`, `command.tsx`, `ArchitectureView.tsx` (`< 750` LOC), `DesignView.tsx`, `MemoryView.tsx`, `DeltasView.tsx`, `ExplorationsView.tsx`, and `BusinessView.tsx` (C4–C8), then rebuild `assets/portal/bundle.html.gz`.
3. Harden `.github/workflows/dependabot-auto-merge.yml`, `.github/workflows/dependabot-portal-bundle.yml`, `.github/workflows/release.yml`, `devcontainer-features/src/eidos/install.sh`, and `devcontainer-features/test/eidos/with_semantic.sh` (C9–C12).
4. Verify with Vitest (`portal-scroll-route-flow-hardening.test.ts`), pytest (`tests/test_semantic_portal_workflow_hardening.py` + full affected suites), `ruff`, `ty`, `build_assets.py --check`, `eidos delta verify/apply`, `eidos validate --fail-on-warnings`, and Stage 2 adversarial diff review.
