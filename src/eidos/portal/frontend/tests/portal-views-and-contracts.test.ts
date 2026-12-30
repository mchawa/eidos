// @vitest-environment jsdom
import * as React from "react";
import { act } from "react";
import { afterEach, describe, expect, test, vi } from "vitest";
import { App, projectPortalData } from "@/App";
import { SpecReader } from "@/components/ui/SpecReader";
import { BusinessView, matchesEntityRef } from "@/components/views/BusinessView";
import { CatalogView, findMatchingSpecs } from "@/components/views/CatalogView";
import { DeltasView } from "@/components/views/DeltasView";
import { ExplorationsView } from "@/components/views/ExplorationsView";
import { HomeView } from "@/components/views/HomeView";
import { MemoryView } from "@/components/views/MemoryView";
import { EntityLabelProvider, buildEntityLabelIndex } from "@/lib/presentation";
import { hydrateDeltaMutations, registerSpecChunks } from "@/lib/specChunks";
import { SPEC_NAV_EVENT, type SpecNavDetail } from "@/lib/specNav";
import type { PortalData, SpecDriftStatus } from "@/types";
import {
  makePortalData,
  makeSpecItem,
  mountElement,
  setInputValue,
  unmountAllMounted,
  waitUi,
  type PortalDataOverrides,
} from "./helpers";

vi.mock("@/lib/mermaid", async () => {
  const { createMermaidMockModule } = await import("./helpers");
  return createMermaidMockModule();
});

const invId = (suffix: string) => `${"INV"}-${suffix}`;

afterEach(async () => {
  await unmountAllMounted();
  delete window.__EIDOS_DATA__;
  window.history.replaceState(null, "", "#/");
  registerSpecChunks([]);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function makeSchemaConformingPortalData(overrides?: PortalDataOverrides): PortalData {
  const demoAuditId = invId("DEMO-AUDIT");
  return makePortalData({
    overview: {
      system_id: "SYS-DEMO",
      system_title: "Demo Commerce Platform",
      total_specs: 6,
      valid_specs: 6,
      is_clean: true,
      domains_count: 1,
      capabilities_count: 1,
      policies_count: 1,
      personas_count: 1,
      components_count: 1,
      deltas_count: 1,
      invariants_count: 1,
      explorations_count: 1,
      decisions_count: 1,
    },
    validation: { is_clean: true, total_docs: 6, valid_docs: 6 },
    governance_health: {
      source_ownership: { total_code_files: 4, owned_code_files: 4, coverage_pct: 100 },
      public_surface: {
        total_components: 1,
        documented_components: 1,
        total_containers: 1,
        documented_containers: 1,
        total_entities: 2,
        documented_entities: 2,
        coverage_pct: 100,
      },
      capabilities: {
        total_active: 1,
        with_bound_invariants: 1,
        total_invariants: 1,
        bound_invariants: 1,
        coverage_pct: 100,
      },
    },
    edges: [{ source: "CAP-INVOICING", target: "DOM-BILLING", type: "realizes" }],
    components: [
      {
        id: "CNT-CORE",
        title: "Core Billing Service",
        container_type: "service",
        runtime: "Python 3.12",
        source_path: "src/billing/",
        domain: "DOM-BILLING",
        responsibility: "Processes ledger transactions.",
        summary: "Processes ledger transactions.",
        tier: "tier_service",
        tier_name: "Service & Processing Layer",
        internal_components: [],
        dependencies: { internal_containers: [], external_services: [] },
        contracts: { provides: [], consumes: [] },
        invariants: [],
        decisions: [{ id: "DEC-DEMO-LEDGER", title: "101", decision: "true", rationale: "3.14" }],
      },
    ],
    domains: [
      {
        id: "DOM-BILLING",
        title: "101",
        mission: "Handles invoice settlement and tax ledgers.",
        classification: "true",
        capabilities: ["CAP-INVOICING"],
        boundaries: { responsibilities: ["3.14", "Ledger reconciliation"], out_of_scope: ["false"] },
        path: "eidos/domains/billing.md",
      },
    ],
    capabilities: [
      {
        id: "CAP-INVOICING",
        title: "Automated Invoicing",
        domain: "DOM-BILLING",
        summary: "Generate compliant invoices automatically.",
        status: "active",
        version: "1.0.0",
        business: {
          jtbd: "Emit accurate invoices at billing close.",
          personas: ["PER-OPERATOR"],
          policies: ["POL-AUDIT"],
        },
        technical: {
          containers: ["CNT-CORE"],
          components: [],
          contracts: [],
          invariants: [
            { id: demoAuditId, rule: "All ledger postings must be balanced.", test_binding: "tests/test_billing.py::test_balanced" },
          ],
        },
        invariants: [
          { id: demoAuditId, rule: "All ledger postings must be balanced.", test_binding: "tests/test_billing.py::test_balanced" },
        ],
        path: "eidos/domains/billing/capabilities/invoicing.md",
      },
    ],
    personas: [
      {
        id: "PER-OPERATOR",
        title: "Billing Operator",
        role: "Human Operator",
        role_type: "human_operator",
        archetype: "human_operator",
        goals: ["101", "true", "Reconcile invoices"],
        path: "eidos/personas/operator.md",
      },
    ],
    policies: [
      {
        id: "POL-AUDIT",
        title: "Ledger Audit Policy",
        category: "governance",
        severity: "blocking",
        status: "active",
        invariants: [
          { id: demoAuditId, rule: "All ledger postings must be balanced.", test_binding: "tests/test_billing.py::test_balanced" },
        ],
        decisions: [],
        path: "eidos/policies/audit.md",
      },
    ],
    invariants: [
      {
        id: demoAuditId,
        title: "Demo Audit",
        rule: "All ledger postings must be balanced.",
        category: "governance",
        severity: "blocking",
        source_type: "policy (POL-AUDIT)",
        source_title: "Ledger Audit Policy",
        test_binding: "tests/test_billing.py::test_balanced",
      },
    ],
    decisions: [
      {
        id: "DEC-DEMO-LEDGER",
        title: "101",
        decision: "true",
        rationale: "3.14",
        source_entity: "CNT-CORE",
        source_id: "CNT-CORE",
        source_type: "container",
      },
    ],
    deltas: {
      applied: [
        {
          id: "DLT-2026-001",
          title: "Normalize Billing Ledger",
          status: "applied",
          kind: "enabler",
          motivation: "Keep ledger writes deterministic.",
          is_archived: true,
          path: "eidos/deltas/archive/dlt-2026-001.md",
          mutations: [
            {
              operation: "modify",
              target: "CNT-CORE",
              title: "Core Billing Service",
              details: "Enforced strict decimal ledger rounding.",
            },
          ],
          affects: { containers: ["CNT-CORE"] },
          blast_radius: { impacted_containers: ["CNT-CORE"] },
          vcs: { branch: "feat/ledger-rounding" },
        },
      ],
    },
    explorations: [
      {
        id: "EXP-2026-001",
        title: "Batch Settlement Spike",
        status: "adopted",
        is_archived: false,
        hypothesis: "Batching cuts settlement latency.",
        exit_criteria: ["p99 latency under 50ms"],
        findings: "Achieved 18ms p99.",
        recommendation: "Adopt batching in core.",
        resulting_deltas: ["DLT-2026-001"],
        decision: { outcome: "adopted", resulting_deltas: ["DLT-2026-001"] },
        path: "eidos/explorations/exp-2026-001.md",
      },
    ],
    diagrams: {
      c4_context: "graph TD\n  SYS[Demo Commerce Platform]",
      c4_containers: "graph TD\n  CNT_CORE[Core Billing Service]",
      c4_components: { "CNT-CORE": "graph TD\n  mod_CNT_CORE_main[Core Billing Service]" },
    },
    specs: [
      makeSpecItem({ id: "SYS-DEMO", title: "Demo Commerce Platform", type: "product/system", path: "eidos/system.md", body: "# System: Demo Commerce Platform\n" }),
      makeSpecItem({
        id: "CNT-CORE",
        title: "Core Billing Service",
        type: "tech/container",
        path: "eidos/architecture/containers/core.md",
        body: "# Container: Core Billing Service\n\n## Architectural Boundary\nProcesses ledger transactions.\n",
      }),
      makeSpecItem({ id: "DOM-BILLING", title: "101", type: "product/domain", path: "eidos/domains/billing.md", body: "# Domain: 101\n" }),
      makeSpecItem({ id: "CAP-INVOICING", title: "Automated Invoicing", type: "product/capability", path: "eidos/domains/billing/capabilities/invoicing.md", body: "# Capability: Automated Invoicing\n" }),
      makeSpecItem({ id: "PER-OPERATOR", title: "Billing Operator", type: "product/persona", path: "eidos/personas/operator.md", body: "# Persona: Billing Operator\n" }),
      makeSpecItem({
        id: "DLT-2026-001",
        title: "Normalize Billing Ledger",
        type: "delta/mutation",
        path: "eidos/deltas/archive/dlt-2026-001.md",
        frontmatter: {
          type: "delta/mutation",
          id: "DLT-2026-001",
          status: "applied",
          mutations: [
            {
              operation: "modify",
              target: "CNT-CORE",
              title: "Core Billing Service",
              details: "Enforced strict decimal ledger rounding.",
            },
          ],
        },
        body: "# SpecDelta: Normalize Billing Ledger\n\nKeep ledger writes deterministic.\n",
      }),
    ],
    ...overrides,
  });
}

describe("INV-PORTAL-SCHEMA-CONTRACT: portal-data.v1.schema.yaml frontend contract consumption", () => {
  test("renders chunked bootstrap payload and hydrates full frontmatter.mutations[].details from specs/<id>.json", async () => {
    const base = makeSchemaConformingPortalData();
    const chunkedData: PortalData = {
      ...base,
      deltas: {
        ...base.deltas,
        applied: [
          {
            ...base.deltas.applied[0],
            mutations: [{ operation: "modify", target: "CNT-CORE", title: "Core Billing Service" }],
          },
        ],
      },
      specs: base.specs.map((spec) => ({
        ...spec,
        body: "",
        body_chunk: `specs/${spec.id}.json`,
        frontmatter:
          spec.id === "DLT-2026-001"
            ? { type: "delta/mutation", id: "DLT-2026-001", status: "applied" }
            : spec.frontmatter,
      })),
    };

    // Pure projection + hydrateDeltaMutations normalization
    const projected = projectPortalData({
      ...chunkedData,
      specs: chunkedData.specs.map((s) =>
        s.id === "DLT-2026-001"
          ? {
              ...s,
              body: "# SpecDelta: Normalize Billing Ledger\n",
              frontmatter: {
                ...s.frontmatter,
                mutations: [
                  {
                    operation: "modify",
                    target: "CNT-CORE",
                    title: "Core Billing Service",
                    details: "Extracted workspace resolution into dedicated module.",
                  },
                ],
              },
            }
          : s,
      ),
    });
    expect(projected.deltas.applied[0].mutations?.[0].details).toBe(
      "Extracted workspace resolution into dedicated module.",
    );
    expect(hydrateDeltaMutations([], [{ operation: "ADD", target: "CNT-CORE", details: "Added" }])).toEqual([
      { operation: "add", target: "CNT-CORE", details: "Added" },
    ]);

    const chunkPayload = {
      id: "DLT-2026-001",
      body: "# SpecDelta: Normalize Billing Ledger\n\nKeep ledger writes deterministic.\n",
      frontmatter: {
        type: "delta/mutation",
        id: "DLT-2026-001",
        status: "applied",
        mutations: [
          {
            operation: "modify",
            target: "CNT-CORE",
            title: "Core Billing Service",
            details: "Chunk-hydrated archived mutation detail restored from lazy chunk.",
          },
        ],
      },
    };
    const fetchMock = vi.fn(async (url: string) => {
      if (String(url).includes("specs/DLT-2026-001.json")) {
        return { ok: true, json: async () => chunkPayload };
      }
      return { ok: false, status: 404, json: async () => null };
    });
    vi.stubGlobal("fetch", fetchMock);

    window.__EIDOS_DATA__ = chunkedData;
    window.history.replaceState(null, "", "#/deltas/DLT-2026-001");

    const { container } = await mountElement(React.createElement(App));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(container.querySelector('[role="alert"]')).toBeNull();
    expect(fetchMock.mock.calls.some(([u]) => String(u).includes("specs/DLT-2026-001.json"))).toBe(true);
    expect(document.body.textContent).toContain(
      "Chunk-hydrated archived mutation detail restored from lazy chunk.",
    );
    expect(document.body.textContent).not.toContain("= SpecDelta:");
  });

  test("renders single-file deduplicated payload cleanly across App, BusinessView, and projectPortalData", async () => {
    const singleFileData = makeSchemaConformingPortalData();
    const projected = projectPortalData(singleFileData);
    expect(projected.components[0].description).toContain("Processes ledger transactions.");
    expect(projected.deltas.applied[0].body).toMatch(/^# SpecDelta:/);
    expect(projected.deltas.applied[0].mutations?.[0].details).toBe(
      "Enforced strict decimal ledger rounding.",
    );

    window.__EIDOS_DATA__ = singleFileData;
    const { container, rerender } = await mountElement(React.createElement(App));
    expect(container.querySelector('[role="alert"]')).toBeNull();
    expect(container.textContent).toContain("Demo Commerce Platform");

    await rerender(
      React.createElement(EntityLabelProvider, { data: projected }, React.createElement(BusinessView, { data: projected })),
    );
    const searchInput = container.querySelector<HTMLInputElement>("#businessSearchInput")!;
    await act(async () => {
      setInputValue(searchInput, "3.14");
    });
    expect(container.textContent).toContain("101");
    expect(container.querySelector('[role="alert"]')).toBeNull();
  });

  test("archived vs active delta counts stay consistent between HomeView and DeltasView", async () => {
    const mixedDeltasData = makeSchemaConformingPortalData({
      overview: { deltas_count: 6 },
      deltas: {
        proposed: [
          {
            id: "DLT-2026-010",
            title: "Active Proposed Change",
            status: "proposed",
            kind: "feature",
            motivation: "Ship new endpoint.",
            is_archived: false,
            path: "eidos/deltas/dlt-2026-010.md",
            mutations: [],
          },
          {
            id: "DLT-2026-011",
            title: "Archived Proposed Change",
            status: "proposed",
            kind: "feature",
            motivation: "Superseded draft.",
            is_archived: true,
            path: "eidos/deltas/archive/dlt-2026-011.md",
            mutations: [],
          },
        ],
        in_review: [
          {
            id: "DLT-2026-012",
            title: "Active Review Change",
            status: "in_review",
            kind: "enabler",
            motivation: "Refine schema contract.",
            is_archived: false,
            path: "eidos/deltas/dlt-2026-012.md",
            mutations: [],
          },
        ],
        approved: [],
        applied: [
          {
            id: "DLT-2026-013",
            title: "Recent Applied Change",
            status: "applied",
            kind: "bug",
            motivation: "Fix rounding issue.",
            is_archived: false,
            path: "eidos/deltas/dlt-2026-013.md",
            mutations: [],
          },
          {
            id: "DLT-2026-014",
            title: "Archived Applied Change One",
            status: "applied",
            kind: "enabler",
            motivation: "Legacy migration one.",
            is_archived: true,
            path: "eidos/deltas/archive/dlt-2026-014.md",
            mutations: [],
          },
          {
            id: "DLT-2026-015",
            title: "Archived Applied Change Two",
            status: "applied",
            kind: "enabler",
            motivation: "Legacy migration two.",
            is_archived: true,
            path: "eidos/deltas/archive/dlt-2026-015.md",
            mutations: [],
          },
        ],
      },
    });

    const { container, rerender } = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data: mixedDeltasData },
        React.createElement(HomeView, {
          data: mixedDeltasData,
          onNavigateTab: () => {},
          onInspectSpec: () => {},
        }),
      ),
    );
    const activeCard = Array.from(container.querySelectorAll('[role="button"]')).find((el) =>
      el.textContent?.includes("Active Changes"),
    )!;
    expect(activeCard).toBeTruthy();
    expect(activeCard.textContent).toContain("2");
    expect(activeCard.textContent).toContain("1 Applied • 6 Total");
    expect(activeCard.textContent).not.toContain("3 Applied");

    await rerender(
      React.createElement(EntityLabelProvider, { data: mixedDeltasData }, React.createElement(DeltasView, { data: mixedDeltasData })),
    );
    const statusButtonTexts = Array.from(container.querySelectorAll("header button")).map((b) =>
      (b.textContent || "").replace(/\s+/g, " ").trim(),
    );
    expect(statusButtonTexts).toContain("All (6)");
    expect(statusButtonTexts).toContain("Proposed(1)");
    expect(statusButtonTexts).toContain("In Review(1)");
    expect(statusButtonTexts).toContain("Approved(0)");
    expect(statusButtonTexts).toContain("Applied(1)");
    expect(statusButtonTexts).toContain("Archived(3)");
  });
});

describe("Portal views: HomeView, BusinessView, DeltasView, CatalogView, MemoryView & ExplorationsView", () => {
  test("HomeView deduplicates drift files, displays driftStatus errors/live sections in Diagnostics drawer, and renders Governance Scorecard badges & Test Verified counts", async () => {
    const data = makePortalData({
      overview: { system_id: "SYS-ACME", system_title: "Acme Billing Suite", invariants_count: 2 },
      invariants: [
        {
          id: invId("AUTH-001"),
          title: "Signed Session Tokens",
          rule: "All session tokens must be signed.",
          category: "security",
          source_type: "policy (POL-SEC)",
          source_title: "Security Policy",
          test_binding: "tests/test_auth.py::test_signed",
        },
        {
          id: invId("AUTH-002"),
          title: "Pending Rule",
          rule: "Pending test verification rule.",
          category: "security",
          source_type: "policy (POL-SEC)",
          source_title: "Security Policy",
          test_binding: "  tbd  ",
        },
      ],
    });

    // 1. Deduplicated changed_files + unmapped_files -> "2 changed files", not "3"
    const { container: cDedup } = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data },
        React.createElement(HomeView, {
          data,
          isLiveMode: true,
          driftStatus: {
            is_clean: false,
            drift_detected: true,
            changed_files: ["src/api/billing.py", "src/unmapped.py"],
            unmapped_files: ["src/unmapped.py"],
            touched_components: ["CMP-BILLING"],
          } as SpecDriftStatus,
          onNavigateTab: vi.fn(),
          onInspectSpec: vi.fn(),
        }),
      ),
    );
    expect(cDedup.textContent).toContain("2 changed files");
    expect(cDedup.textContent).not.toContain("3 changed files");
    await unmountAllMounted();

    // 2. Live drift check error -> drawer shows error alert and NEVER shows Healthy
    const { container: cErr } = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data },
        React.createElement(HomeView, {
          data,
          driftStatus: { is_clean: false, drift_detected: true, error: "git diff failed: corrupt index" },
          isLiveMode: true,
          onNavigateTab: vi.fn(),
          onInspectSpec: vi.fn(),
        }),
      ),
    );
    await act(async () => {
      Array.from(cErr.querySelectorAll("#workspaceDriftCard button")).find((b) => b.textContent?.trim() === "Details")!.click();
    });
    expect(document.body.textContent).toContain("git diff failed: corrupt index");
    expect(document.body.textContent).toContain("Check Failed");
    expect(document.body.textContent).not.toContain("All Documents & Links Verified");
    expect(document.body.textContent).not.toContain("Zero Validation Issues & Zero Broken Links");
    await unmountAllMounted();

    // 3. Uncovered + orphan invariants with 0 changed files
    const { container: cInv } = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data },
        React.createElement(HomeView, {
          data,
          driftStatus: {
            is_clean: false,
            drift_detected: true,
            changed_files: [],
            touched_components: [],
            unmapped_files: [],
            uncovered_invariants: [invId("AUTH-001")],
            orphan_invariants: [{ invariant_id: invId("ORPHAN-99"), test_id: "tests/test_old.py::test_x" }],
            remediation_suggestions: [`Bind ${invId("AUTH-001")} to a passing test.`],
          },
          isLiveMode: true,
          onNavigateTab: vi.fn(),
          onInspectSpec: vi.fn(),
        }),
      ),
    );
    const cardText2 = cInv.querySelector("#workspaceDriftCard")!.textContent || "";
    expect(cardText2).not.toContain("0 changed files across 0 areas");
    expect(cardText2).toContain("1 uncovered rule");
    expect(cardText2).toContain("1 orphan rule reference");
    await act(async () => {
      Array.from(cInv.querySelectorAll("#workspaceDriftCard button")).find((b) => b.textContent?.trim() === "Details")!.click();
    });
    const liveSection = document.getElementById("liveDriftDiagnosticsSection")!;
    expect(liveSection.textContent).toContain("Signed Session Tokens");
    expect(liveSection.textContent).toContain(invId("ORPHAN-99"));
    expect(liveSection.textContent).toContain("tests/test_old.py::test_x");
    expect(liveSection.textContent).toContain(`Bind ${invId("AUTH-001")} to a passing test.`);
    await unmountAllMounted();

    // 4. Changed unmapped file with 0 touched components
    const { container: cUnmap } = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data },
        React.createElement(HomeView, {
          data,
          driftStatus: {
            is_clean: false,
            drift_detected: true,
            changed_files: ["src/unmapped_mod.py"],
            unmapped_files: ["src/unmapped_mod.py"],
            touched_components: [],
            remediation_suggestions: ["Map src/unmapped_mod.py to a container."],
          },
          isLiveMode: true,
          onNavigateTab: vi.fn(),
          onInspectSpec: vi.fn(),
        }),
      ),
    );
    const cardText3 = cUnmap.querySelector("#workspaceDriftCard")!.textContent || "";
    expect(cardText3).not.toContain("across 0 areas");
    expect(cardText3).toContain("1 changed file (1 unmapped) needs documentation updates.");
    await act(async () => {
      Array.from(cUnmap.querySelectorAll("#workspaceDriftCard button")).find((b) => b.textContent?.trim() === "Details")!.click();
    });
    const liveSection3 = document.getElementById("liveDriftDiagnosticsSection")!;
    expect(liveSection3.textContent).toContain("Live Changed Files (1)");
    expect(liveSection3.textContent).toContain("Unmapped Source Files (1)");
    expect(liveSection3.textContent).toContain("src/unmapped_mod.py");
    await unmountAllMounted();

    // 5. Governance Scorecard error & warning badges + HomeView placeholder test_binding count
    const errData = makePortalData({
      invariants: data.invariants,
      governance_health: { validation: { is_clean: false, error_count: 2, warning_count: 0 } },
    });
    const { container: cHomeErr } = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data: errData },
        React.createElement(HomeView, { data: errData, onNavigateTab: vi.fn(), onInspectSpec: vi.fn() }),
      ),
    );
    const govCardErr = cHomeErr.querySelector("#governanceHealthCard")!;
    expect(govCardErr.textContent).toContain("2 Validation Errors");
    expect(govCardErr.textContent).not.toContain("Zero Advisory Warnings");
    expect(govCardErr.innerHTML).toContain("bg-red-500/15");
    expect((cHomeErr.textContent || "").match(/Test Verified/g)?.length).toBe(1);
    await unmountAllMounted();

    const warnData = makePortalData({
      governance_health: { validation: { is_clean: true, error_count: 0, warning_count: 3 } },
    });
    const { container: cHomeWarn } = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data: warnData },
        React.createElement(HomeView, { data: warnData, onNavigateTab: vi.fn(), onInspectSpec: vi.fn() }),
      ),
    );
    const govCardWarn = cHomeWarn.querySelector("#governanceHealthCard")!;
    expect(govCardWarn.textContent).toContain("3 Advisory Warnings");
    expect(govCardWarn.innerHTML).toContain("bg-amber-500/15");
    await unmountAllMounted();

    // 6. SpecReader rejects TBD / none / N/A placeholder bindings (F7)
    const { container: cSpec } = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data },
        React.createElement(SpecReader, {
          spec: {
            id: "CAP-READER-RULES",
            title: "Reader Rules Spec",
            type: "product/capability",
            path: "eidos/domains/billing/capabilities/reader.md",
            body: "",
            frontmatter: {
              invariants: [
                { id: invId("SR-REAL"), rule: "Real spec binding.", test_binding: "tests/test_sr.py::test_ok" },
                { id: invId("SR-TBD"), rule: "Placeholder TBD.", test_binding: "TBD" },
                { id: invId("SR-NONE"), rule: "Placeholder none.", test_binding: "none" },
                { id: invId("SR-NA"), rule: "Placeholder N/A.", test_binding: "N/A" },
              ],
            },
          },
        }),
      ),
    );
    expect((cSpec.textContent || "").match(/Test Verified/g)?.length).toBe(1);
  });

  test("BusinessView search filters domains by capability fields, enforces matchesEntityRef boundaries, renders orphan capabilities & interaction_modes without stray '0'", async () => {
    const polAuth = { id: "POL-AUTH", path: "eidos/policies/pol-auth.md" };
    const polAuthSession = { id: "POL-AUTH-SESSION", path: "eidos/policies/pol-auth-session.md" };
    expect(matchesEntityRef("POL-AUTH", polAuth)).toBe(true);
    expect(matchesEntityRef("POL-AUTH-SESSION", polAuth)).toBe(false);
    expect(matchesEntityRef("POL-AUTH_V2", polAuth)).toBe(false);
    expect(matchesEntityRef("../../policies/pol-auth-session.md", polAuth)).toBe(false);
    expect(matchesEntityRef("../../policies/pol-auth.md", polAuth)).toBe(true);
    expect(matchesEntityRef("POL-AUTH (blocking)", polAuth)).toBe(true);
    expect(matchesEntityRef("POL-AUTH-SESSION", polAuthSession)).toBe(true);
    expect(matchesEntityRef("../../policies/pol-auth-session.md", polAuthSession)).toBe(true);

    const data = makePortalData({
      domains: [
        {
          id: "DOM-COMMERCE",
          title: "Commerce Operations",
          mission: "Handles order settlement and accounting workflows.",
          classification: "core",
          capabilities: ["CAP-INVOICE", "CAP-REFUND"],
          boundaries: { responsibilities: [], out_of_scope: [] },
          path: "eidos/domains/commerce/domain.md",
        },
        {
          id: "DOM-IDENTITY",
          title: "Identity Access",
          mission: "Controls user authentication and tenant sessions.",
          classification: "supporting",
          capabilities: ["CAP-SSO"],
          path: "eidos/domains/identity/domain.md",
        },
      ],
      capabilities: [
        {
          id: "CAP-INVOICE",
          title: "Invoice Export",
          domain: "DOM-COMMERCE",
          summary: "Generates downloadable PDF statements for enterprise accounts.",
          status: "active",
          business: { policies: [] },
          invariants: [
            { id: invId("CAP-REAL"), rule: "Invoice totals match line items.", test_binding: "tests/test_inv.py::test_sum" },
            { id: invId("CAP-TBD"), rule: "Placeholder test binding.", test_binding: "TBD" },
          ],
        },
        {
          id: "CAP-REFUND",
          title: "Refund Processing",
          domain: "DOM-COMMERCE",
          summary: "Issues partial or full charge reversals.",
          status: "beta",
          business: { policies: [] },
        },
        {
          id: "CAP-SSO",
          title: "Single Sign-On",
          domain: "DOM-IDENTITY",
          summary: "Federated SAML and OIDC enterprise sign-in.",
          status: "active",
          business: { policies: ["POL-AUTH-SESSION"] },
        },
        {
          id: "CAP-ORPHAN",
          title: "Standalone Audit Export",
          domain: "DOM-MISSING",
          summary: "Exports standalone compliance audit archives.",
          status: "active",
        },
      ],
      policies: [
        {
          id: "POL-AUTH",
          title: "Core Auth Policy",
          category: "security",
          severity: "blocking",
          path: "eidos/policies/pol-auth.md",
          invariants: [
            { id: invId("POL-NONE"), rule: "Placeholder policy binding.", test_binding: "none" },
            { id: invId("POL-REAL"), rule: "Real policy binding.", test_binding: "tests/test_sec.py::test_tls" },
          ],
        },
        {
          id: "POL-AUTH-SESSION",
          title: "Session Timeout Policy",
          category: "security",
          severity: "blocking",
          path: "eidos/policies/pol-auth-session.md",
          invariants: [],
        },
      ],
      invariants: [
        {
          id: invId("AUTH-001"),
          title: "Signed Session Tokens",
          rule: "All session tokens must be signed.",
          category: "security",
          source_type: "policy (POL-AUTH)",
          source_title: "Core Auth Policy",
          test_binding: "tests/test_auth.py::test_signed",
        },
        {
          id: invId("AUTH-002"),
          title: "Pending Rule",
          rule: "Pending test verification rule.",
          category: "security",
          source_type: "policy (POL-AUTH)",
          source_title: "Core Auth Policy",
          test_binding: "  tbd  ",
        },
      ],
      personas: [
        {
          id: "PER-EMPTY",
          title: "Empty Persona",
          role: "End User",
          role_type: "end_user",
          archetype: "end_user",
          goals: [],
          pain_points: [],
          interaction_modes: [],
          body: "# Empty Persona",
        },
        {
          id: "PER-MODES",
          title: "CLI Persona",
          role: "Developer",
          role_type: "developer",
          archetype: "developer",
          goals: [],
          pain_points: [],
          interaction_modes: ["CLI", "IDE"],
          body: "# CLI Persona",
        },
      ],
    });

    const labelIndex = buildEntityLabelIndex(data);
    const { container, rerender } = await mountElement(
      React.createElement(EntityLabelProvider, { value: labelIndex }, React.createElement(BusinessView, { data })),
    );

    // Search filtering by capability title, summary, status, id, and domain
    const searchInput = container.querySelector<HTMLInputElement>("#businessSearchInput")!;
    const domainsSec = () => container.querySelector("#businessDomainsSection")!;
    for (const [query, mustContain, mustExclude] of [
      ["invoice", ["Commerce Operations", "Invoice Export"], ["Refund Processing", "Identity Access"]],
      ["PDF statements", ["Invoice Export"], ["Refund Processing"]],
      ["beta", ["Commerce Operations", "Refund Processing"], ["Invoice Export"]],
      ["CAP-SSO", ["Identity Access", "Single Sign-On"], ["Commerce Operations"]],
      ["commerce", ["Invoice Export", "Refund Processing"], []],
      ["", ["Commerce Operations", "Identity Access"], []],
    ] as const) {
      await act(async () => {
        setInputValue(searchInput, query);
      });
      for (const s of mustContain) expect(domainsSec().textContent).toContain(s);
      for (const s of mustExclude) expect(domainsSec().textContent).not.toContain(s);
    }

    // Policy token boundaries: POL-AUTH -> System-wide, POL-AUTH-SESSION -> 1 capability
    const policyButtons = Array.from(container.querySelector("#businessPoliciesSection")!.querySelectorAll("button"));
    const coreAuthBtn = policyButtons.find((b) => b.textContent?.includes("Core Auth Policy"))!;
    const sessionAuthBtn = policyButtons.find((b) => b.textContent?.includes("Session Timeout Policy"))!;
    expect(coreAuthBtn.textContent).toContain("System-wide");
    expect(coreAuthBtn.textContent).not.toContain("1 capability");
    expect(sessionAuthBtn.textContent).toContain("1 capability");

    await act(async () => {
      coreAuthBtn.click();
    });
    expect(document.body.textContent).not.toContain("Related Capabilities");
    await act(async () => {
      sessionAuthBtn.click();
    });
    expect(document.body.textContent).toContain("Related Capabilities (1)");
    expect(document.body.textContent).toContain("Single Sign-On");

    // Orphan capabilities section
    const orphanSec = container.querySelector("#businessOrphanCapabilities")!;
    expect(orphanSec.textContent).toContain("Other Capabilities");
    expect(orphanSec.textContent).toContain("Standalone Audit Export");

    // Case-insensitive selection & Test Verified counts (Bug 69)
    await rerender(
      React.createElement(
        EntityLabelProvider,
        { value: labelIndex },
        React.createElement(BusinessView, { data, initialSelectedId: "pol-auth", initialSelectedNonce: 1 }),
      ),
    );
    expect(document.body.textContent).toContain("Enforced Policy Rules (2)");
    expect(container.querySelector("#businessRulesTable")!.textContent?.match(/Test Verified/g)?.length).toBe(1);
    expect(container.querySelector("#businessRulesTable")!.textContent).toContain("Declared");
    expect((document.body.textContent || "").match(/Test Verified/g)?.length).toBe(2);

    await rerender(
      React.createElement(
        EntityLabelProvider,
        { value: labelIndex },
        React.createElement(BusinessView, { data, initialSelectedId: "cap-invoice", initialSelectedNonce: 2 }),
      ),
    );
    expect(document.body.textContent).toContain("Verified Rules (2)");
    expect((document.body.textContent || "").match(/Test Verified/g)?.length).toBe(2);

    await rerender(
      React.createElement(
        EntityLabelProvider,
        { value: labelIndex },
        React.createElement(BusinessView, { data, initialSelectedId: invId("AUTH-002").toLowerCase(), initialSelectedNonce: 3 }),
      ),
    );
    expect(document.body.textContent).toContain("Pending test verification rule.");
    expect((document.body.textContent || "").match(/Test Verified/g)?.length).toBe(1);

    // Bug #25: No stray literal '0' in Domain/Persona drawers and interaction_modes rendered
    const findDrawerBody = (needle: string) =>
      Array.from(document.body.querySelectorAll("div.space-y-5")).find((el) =>
        el.textContent?.includes(needle),
      ) as HTMLElement | undefined;

    await rerender(
      React.createElement(
        EntityLabelProvider,
        { value: labelIndex },
        React.createElement(BusinessView, { data, initialSelectedId: "DOM-COMMERCE", initialSelectedNonce: 4 }),
      ),
    );
    const domDrawer = findDrawerBody("Handles order settlement")!;
    expect(Array.from(domDrawer.childNodes).filter((n) => n.nodeType === Node.TEXT_NODE && n.textContent?.trim() === "0")).toEqual([]);

    await rerender(
      React.createElement(
        EntityLabelProvider,
        { value: labelIndex },
        React.createElement(BusinessView, { data, initialSelectedId: "PER-EMPTY", initialSelectedNonce: 5 }),
      ),
    );
    const perEmptyDrawer = findDrawerBody("Persona Profile")!;
    expect(Array.from(perEmptyDrawer.childNodes).filter((n) => n.nodeType === Node.TEXT_NODE && n.textContent?.trim() === "0")).toEqual([]);

    await rerender(
      React.createElement(
        EntityLabelProvider,
        { value: labelIndex },
        React.createElement(BusinessView, { data, initialSelectedId: "PER-MODES", initialSelectedNonce: 6 }),
      ),
    );
    const perModesDrawer = findDrawerBody("Persona Profile")!;
    expect(perModesDrawer.textContent).toContain("Interaction Modes");
    expect(perModesDrawer.textContent).toContain("CLI");
    expect(perModesDrawer.textContent).toContain("IDE");
  });

  test("DeltasView renders impacted_design_systems, impacted_screens, and impacted_personas as clickable pills", async () => {
    const data = makePortalData({
      design_systems: [{ id: "DS-ACME", title: "Acme Design System", tokens: {} }],
      screens: [{ id: "SCR-DASHBOARD", title: "Billing Dashboard", client: "CLT-WEB", route: "/dashboard" }],
      personas: [{ id: "PER-ADMIN", title: "Platform Admin", role: "Administrator", archetype: "admin" }],
      deltas: {
        proposed: [
          {
            id: "DLT-2026-001",
            title: "Refresh Checkout Theme",
            kind: "feature",
            status: "proposed",
            motivation: "Align dashboard visuals with updated tokens.",
            mutations: [{ operation: "modify", target: "SCR-DASHBOARD" }],
            blast_radius: {
              impact_level: "medium",
              impacted_containers: ["CNT-BILLING"],
              impacted_components: ["CMP-LEDGER"],
              impacted_design_systems: ["DS-ACME"],
              impacted_screens: ["SCR-DASHBOARD"],
              impacted_personas: ["PER-ADMIN"],
            },
          },
        ],
      },
    });

    const navEvents: SpecNavDetail[] = [];
    const onNav = (ev: Event) => navEvents.push((ev as CustomEvent<SpecNavDetail>).detail);
    window.addEventListener(SPEC_NAV_EVENT, onNav);

    try {
      const { rerender } = await mountElement(
        React.createElement(
          EntityLabelProvider,
          { data },
          React.createElement(DeltasView, { data, initialDeltaId: "DLT-2026-001", initialDeltaNonce: 1 }),
        ),
      );

      for (const [nonce, label, expectedTarget] of [
        [1, "Acme Design System", "DS-ACME"],
        [2, "Billing Dashboard", "SCR-DASHBOARD"],
        [3, "Platform Admin", "PER-ADMIN"],
      ] as const) {
        if (nonce > 1) {
          await rerender(
            React.createElement(
              EntityLabelProvider,
              { data },
              React.createElement(DeltasView, { data, initialDeltaId: "DLT-2026-001", initialDeltaNonce: nonce }),
            ),
          );
        }
        const blastDetails = Array.from(document.querySelectorAll("details")).find((d) =>
          d.textContent?.includes("Affected Areas & Blast Radius"),
        )!;
        blastDetails.open = true;
        if (nonce === 1) {
          expect(blastDetails.textContent).toContain("Design Systems:");
          expect(blastDetails.textContent).toContain("Screens:");
          expect(blastDetails.textContent).toContain("Personas:");
        }
        const btn = Array.from(blastDetails.querySelectorAll("button")).find(
          (b) => b.textContent?.trim() === label,
        )!;
        expect(btn).toBeDefined();
        await act(async () => {
          btn.click();
        });
        expect(navEvents).toContainEqual({ target: expectedTarget });
      }
    } finally {
      window.removeEventListener(SPEC_NAV_EVENT, onNav);
    }
  });

  test("findMatchingSpecs enforces segment boundaries and never falls through on multi-segment explicit relative or root-escaping ../ paths", () => {
    const domains = [
      { id: "DOM-BILLING", path: "eidos/domains/billing/domain.md" },
      { id: "DOM-IDENTITY", path: "eidos/domains/identity/domain.md" },
    ];
    expect(findMatchingSpecs("../domain.md", domains, "eidos/domains/billing/capabilities/invoice.md").map((m) => m.id)).toEqual(["DOM-BILLING"]);
    expect(findMatchingSpecs("domains/billing/domain.md", domains, "eidos/domains/billing/capabilities/tax.md").map((m) => m.id)).toEqual(["DOM-BILLING"]);

    const screens = [
      { id: "SCR-DASHBOARD", path: "eidos/design/clients/screens/dashboard.md" },
      { id: "SCR-WELCOME-HOME", path: "eidos/design/other/welcome-home.md" },
    ];
    expect(findMatchingSpecs("home.md", screens, "eidos/design/clients/portal.md")).toEqual([]);
    expect(findMatchingSpecs("./screens/dashboard.md", screens, "eidos/design/clients/portal.md").map((m) => m.id)).toEqual(["SCR-DASHBOARD"]);

    const candidates = [
      { id: "SCR-MOBILE-SETTINGS", path: "eidos/design/clients/mobile/screens/settings.md" },
      { id: "SCR-ROOT-SETTINGS", path: "screens/settings.md" },
    ];
    expect(findMatchingSpecs("../../../../../../screens/settings.md", candidates, "eidos/design/clients/web/client.md")).toEqual([]);
    expect(findMatchingSpecs("../settings.md", candidates, "client.md")).toEqual([]);
    expect(findMatchingSpecs("./screens/settings.md", candidates, "eidos/design/clients/web/client.md")).toEqual([]);
    expect(
      findMatchingSpecs(
        "./screens/settings.md",
        [...candidates, { id: "SCR-WEB-SETTINGS", path: "eidos/design/clients/web/screens/settings.md" }],
        "eidos/design/clients/web/client.md",
      ).map((c) => c.id),
    ).toEqual(["SCR-WEB-SETTINGS"]);
    expect(
      findMatchingSpecs("../flows/checkout.md", [{ id: "FLOW-OTHER", path: "eidos/design/other/flows/checkout.md" }], "eidos/design/clients/web/client.md"),
    ).toEqual([]);
    expect(
      findMatchingSpecs("../screens/settings.md", [...candidates, { id: "SCR-EIDOS-SETTINGS", path: "eidos/screens/settings.md" }], "eidos/client.md"),
    ).toEqual([]);
    expect(
      findMatchingSpecs("./screens/settings.md", [{ id: "SCR-MOBILE-SETTINGS", path: "eidos/design/clients/mobile/screens/settings.md" }], "client.md"),
    ).toEqual([]);
    expect(findMatchingSpecs("./screens/settings.md", candidates, "client.md").map((c) => c.id)).toEqual(["SCR-ROOT-SETTINGS"]);
  });

  test("CatalogView collapses subgroups on first click & Collapse All, deduplicates cross-client branch counts, shows Unclassified/Archived branches, and resolves relative focusSpecId", async () => {
    const data = makePortalData({
      specs: [
        makeSpecItem({ id: "SYS-ACME", title: "Acme Platform", type: "product/system", path: "eidos/system.md", body: "# Acme Platform\n\nSee [Invoicing](domains/billing/capabilities/invoice.md#rules).\n" }),
        makeSpecItem({ id: "DOM-BILLING", title: "Billing Operations", type: "product/domain", path: "eidos/domains/billing/domain.md" }),
        makeSpecItem({ id: "CAP-INVOICE", title: "Invoice Export", type: "product/capability", path: "eidos/domains/billing/capabilities/invoice.md", frontmatter: { domain: "../domain.md" } }),
        makeSpecItem({ id: "CAP-TAX", title: "Tax Calculation", type: "product/capability", path: "eidos/domains/billing/capabilities/tax.md", frontmatter: { domain: "domains/billing/domain.md" } }),
        makeSpecItem({ id: "POL-COMPLIANCE", title: "Tax Compliance Policy", type: "product/policy", path: "eidos/policies/compliance.md", body: "# Tax Compliance Policy\n\nRetain tax records for 7 years.\n" }),
        makeSpecItem({ id: "DS-ACME", title: "Acme Design System", type: "design/system", path: "eidos/design/systems/acme/system.md" }),
        makeSpecItem({ id: "CLT-WEB", title: "Web Client", type: "design/client", path: "eidos/design/clients/portal.md", frontmatter: { screens: ["./screens/dashboard.md"], flows: ["../flows/sync.md"] } }),
        makeSpecItem({ id: "CLT-CLI", title: "CLI Client", type: "design/client", path: "eidos/design/clients/cli.md", frontmatter: { screens: [], flows: ["../flows/sync.md"] } }),
        makeSpecItem({ id: "SCR-DASHBOARD", title: "Billing Dashboard", type: "design/screen", path: "eidos/design/clients/screens/dashboard.md" }),
        makeSpecItem({ id: "SCR-WELCOME", title: "Welcome Screen", type: "design/screen", path: "eidos/design/other/welcome.md" }),
        makeSpecItem({
          id: "FLOW-SYNC",
          title: "Cross-Client Sync",
          type: "design/flow",
          path: "eidos/design/flows/sync.md",
          frontmatter: { flow_type: "cross_client", steps: [{ step: 1, client: "CLT-WEB" }, { step: 2, client: "CLT-CLI" }] },
        }),
        makeSpecItem({ id: "MEM-CACHE-1234", title: "Avoid Stale Cache", type: "agent/memory", path: "eidos/memory/mem-cache-1234.md", frontmatter: { status: "promoted", category: "feedback" } }),
        makeSpecItem({ id: "CUSTOM-UNKNOWN", title: "Legacy Artifact", type: "custom/legacy", path: "eidos/legacy/custom.md", is_valid: false }),
      ],
    });

    const { container, rerender } = await mountElement(
      React.createElement(EntityLabelProvider, { data }, React.createElement(CatalogView, { data })),
    );
    await waitUi(40);

    const aside = container.querySelector("aside")!;
    expect(aside.textContent).toContain("Billing Operations");
    expect(aside.textContent).toContain("Invoice Export");
    expect(aside.textContent).toContain("Tax Calculation");
    expect(aside.textContent).not.toContain("Other Capabilities");
    expect(aside.textContent).toContain("Archived & Promoted Notes");
    expect(aside.textContent).toContain("Unclassified / Invalid");

    // Design branch deduplicates FLOW-SYNC across CLT-WEB & CLT-CLI -> count 6, not 7
    const designBranchBtn = Array.from(aside.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Design Systems & Experience"),
    )!;
    expect(designBranchBtn.textContent).toContain("6");
    expect(designBranchBtn.textContent).not.toContain("7");

    // Reader mode subgroup toggle collapses on first click and expands on second
    const toggleBtn = container.querySelector<HTMLButtonElement>('button[aria-label="Toggle Billing Operations"]')!;
    expect(toggleBtn.getAttribute("aria-expanded")).toBe("true");
    await act(async () => {
      toggleBtn.click();
    });
    expect(toggleBtn.getAttribute("aria-expanded")).toBe("false");
    expect(aside.textContent).not.toContain("Invoice Export");
    await act(async () => {
      toggleBtn.click();
    });
    expect(toggleBtn.getAttribute("aria-expanded")).toBe("true");
    expect(aside.textContent).toContain("Invoice Export");

    // Relative ../../../ focusSpecId resolves cleanly
    await rerender(
      React.createElement(
        EntityLabelProvider,
        { data },
        React.createElement(CatalogView, { data, focusSpecId: "../../../policies/compliance.md", focusNonce: 10 }),
      ),
    );
    await waitUi(40);
    expect(container.textContent).toContain("Retain tax records for 7 years.");

    // Tree mode: Collapse All keeps subgroups collapsed when parent branch re-expands
    await act(async () => {
      Array.from(container.querySelectorAll("button")).find((b) => b.textContent?.includes("Tree"))!.click();
    });
    await act(async () => {
      Array.from(container.querySelectorAll("button")).find((b) => b.textContent?.includes("Collapse All"))!.click();
    });
    await act(async () => {
      Array.from(container.querySelectorAll("button")).find((b) => b.textContent?.includes("Domains & Capabilities"))!.click();
    });
    const tableSubgroupToggle = container.querySelector<HTMLButtonElement>('button[aria-label="Toggle Billing Operations"]')!;
    expect(tableSubgroupToggle.getAttribute("aria-expanded")).toBe("false");
    expect(container.querySelector("#specsTreeGridBody")?.textContent || "").not.toContain("Invoice Export");
    await act(async () => {
      tableSubgroupToggle.click();
    });
    expect(tableSubgroupToggle.getAttribute("aria-expanded")).toBe("true");
    expect(container.querySelector("#specsTreeGridBody")?.textContent || "").toContain("Invoice Export");
  });

  test("CatalogView survives non-string delta status, prevents design/client duplication, expands branch on xref, and isolates explicit/multi-owner design children when filtered", async () => {
    const data = makePortalData({
      specs: [
        makeSpecItem({ id: "DS-ALPHA", title: "Alpha System SharedTag", type: "design/system", path: "eidos/design/system-a.md" }),
        makeSpecItem({ id: "DS-BETA", title: "Beta System Hidden", type: "design/system", path: "eidos/design/system-b.md" }),
        makeSpecItem({ id: "UIC-BETA-BTN", title: "Beta Button SharedTag", type: "design/ui-component", path: "eidos/design/components/btn.md", frontmatter: { design_system: "DS-BETA" } }),
        makeSpecItem({ id: "UIC-UNBOUND", title: "Unbound Card SharedTag", type: "design/ui-component", path: "eidos/design/components/card.md" }),
        makeSpecItem({ id: "CLT-WEB", title: "Web App SharedTag", type: "design/client", path: "eidos/design/clients/web.md" }),
        makeSpecItem({ id: "CLT-IOS", title: "iOS App Hidden", type: "design/client", path: "eidos/design/clients/ios.md" }),
        makeSpecItem({ id: "SCR-IOS", title: "iOS Home SharedTag", type: "design/screen", path: "eidos/design/clients/screens/home.md", frontmatter: { client: "CLT-IOS" } }),
        makeSpecItem({ id: "FLOW-IOS", title: "iOS Login SharedTag", type: "design/flow", path: "eidos/design/clients/flows/login.md", frontmatter: { steps: [{ client: "CLT-IOS", action: "Sign in" }] } }),
        makeSpecItem({ id: "CMP-CORE", title: "Core Engine", type: "tech/component", path: "eidos/architecture/components/core.md" }),
        makeSpecItem({
          id: "DLT-2026-BAD",
          title: "Malformed Status Delta",
          type: "delta/mutation",
          path: "eidos/deltas/dlt-2026-bad.md",
          is_valid: false,
          frontmatter: { status: true as unknown as string },
        }),
      ],
    });

    const { container, rerender } = await mountElement(
      React.createElement(EntityLabelProvider, { data }, React.createElement(CatalogView, { data })),
    );

    // UIC-BETA-BTN appears once in sidebar nav (under DS-BETA only)
    const sidebar = container.querySelector("aside, nav") || container;
    expect((sidebar.textContent || "").split("Beta Button SharedTag").length - 1).toBe(1);

    // Filter to SharedTag -> DS-BETA & CLT-IOS hidden -> their children must fall under "Other Design Documents"
    const searchInput = container.querySelector<HTMLInputElement>("#catalogSearchInput")!;
    await act(async () => {
      setInputValue(searchInput, "SharedTag");
    });
    const filteredText = sidebar.textContent || "";
    const otherIdx = filteredText.indexOf("Other Design Documents");
    expect(otherIdx).toBeGreaterThan(-1);
    expect(filteredText.indexOf("Beta Button SharedTag")).toBeGreaterThan(otherIdx);
    expect(filteredText.indexOf("Unbound Card SharedTag")).toBeGreaterThan(otherIdx);
    expect(filteredText.indexOf("iOS Home SharedTag")).toBeGreaterThan(otherIdx);
    expect(filteredText.indexOf("iOS Login SharedTag")).toBeGreaterThan(otherIdx);

    // Focus SpecDelta filtered out by search -> clears/expands cleanly
    await act(async () => {
      setInputValue(searchInput, "Core Engine");
    });
    await rerender(
      React.createElement(
        EntityLabelProvider,
        { data },
        React.createElement(CatalogView, { data, focusSpecId: "DLT-2026-BAD", focusNonce: 1 }),
      ),
    );
    expect(container.textContent).toContain("Malformed Status Delta");
  });

  test("MemoryView & ExplorationsView render expires_at footer without stray dot and resolve lowercase initialSelectedId", async () => {
    const data = makePortalData({
      explorations: [
        { id: "EXP-001", title: "Caching Investigation", status: "adopted", hypothesis: "Local caching reduces latency.", path: "eidos/explorations/exp-001.md" },
      ],
      memories: [
        {
          id: "MEM-EXPIRES-ONLY",
          title: "Freeze Window Note",
          category: "project",
          status: "active",
          summary: "Hold migrations during Q4 freeze.",
          targets: { entities: [], paths: [] },
          expires_at: "2026-12-31",
          freshness: "fresh",
          path: "eidos/memory/mem-expires-only.md",
        },
        {
          id: "MEM-WITH-TARGET",
          title: "Auth Token Quirk",
          category: "feedback",
          status: "active",
          summary: "Refresh keys before integration tests.",
          targets: { entities: ["CNT-APP"], paths: [] },
          expires_at: "2027-01-15",
          freshness: "fresh",
          path: "eidos/memory/mem-with-target.md",
        },
      ],
    });

    const { container: cMem } = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data },
        React.createElement(MemoryView, { data, initialSelectedId: "mem-expires-only", initialSelectedNonce: 1 }),
      ),
    );
    const expiresOnlyCard = cMem.querySelector('[data-memory-card="MEM-EXPIRES-ONLY"]')!;
    expect(expiresOnlyCard.textContent).toContain("Expires 2026-12-31");
    expect(expiresOnlyCard.textContent).not.toContain("• Expires 2026-12-31");
    expect(cMem.querySelector('[data-memory-card="MEM-WITH-TARGET"]')!.textContent).toContain("• Expires 2027-01-15");
    expect(document.body.textContent).toContain("Hold migrations during Q4 freeze.");

    await unmountAllMounted();
    await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data },
        React.createElement(ExplorationsView, { data, initialSelectedId: "exp-001", initialSelectedNonce: 1 }),
      ),
    );
    expect(document.body.textContent).toContain("Local caching reduces latency.");
  });
});
