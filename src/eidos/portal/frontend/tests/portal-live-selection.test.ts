import * as React from "react";
import { afterEach, describe, expect, test, vi } from "vitest";
import { App } from "@/App";
import { SpecReader, type SpecReaderItem } from "@/components/ui/SpecReader";
import { ArchitectureView } from "@/components/views/ArchitectureView";
import { BusinessView } from "@/components/views/BusinessView";
import { DeltasView } from "@/components/views/DeltasView";
import { DesignView } from "@/components/views/DesignView";
import { ExplorationsView } from "@/components/views/ExplorationsView";
import { MemoryView } from "@/components/views/MemoryView";
import { EntityLabelProvider, buildEntityLabelIndex } from "@/lib/presentation";
import { registerSpecChunks, useResolvedSpecBody } from "@/lib/specChunks";
import { SPEC_NAV_EVENT } from "@/lib/specNav";
import { findEntityById } from "@/lib/useSelectedEntity";
import type { PortalData } from "@/types";
import {
  makePortalData,
  makeSpecItem,
  mountElement,
  unmountAllMounted,
  waitUi,
  type PortalDataOverrides,
} from "./helpers";

vi.mock("@/lib/mermaid", async () => {
  const { createMermaidMockModule } = await import("./helpers");
  return createMermaidMockModule({
    svg: '<svg viewBox="0 0 200 100"><g class="node" id="flowchart-CNT_ALPHA-0"><text>Alpha</text></g></svg>',
  });
});

afterEach(async () => {
  vi.useRealTimers();
  await unmountAllMounted();
  window.history.replaceState(null, "", "#/");
  delete window.__EIDOS_DATA__;
  registerSpecChunks([]);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function buildFixtureData(overrides?: PortalDataOverrides): PortalData {
  return makePortalData({
    overview: {
      system_id: "SYS-DEMO",
      system_title: "Demo System",
      total_specs: 8,
      valid_specs: 8,
      domains_count: 1,
      capabilities_count: 1,
      policies_count: 1,
      personas_count: 1,
    },
    specs: [
      makeSpecItem({ id: "POL-AUTH", path: "eidos/policies/auth.md", title: "Auth Policy", type: "business/policy" }),
      makeSpecItem({ id: "UIC-BTN", path: "eidos/design/systems/demo/components/btn.md", title: "Primary Button", type: "design/ui-component" }),
      makeSpecItem({ id: "FLOW-CHECKOUT", path: "eidos/design/clients/web/flows/checkout.md", title: "Checkout Journey", type: "design/flow" }),
    ],
    domains: [
      {
        id: "DOM-CORE",
        title: "Core Domain",
        classification: "core",
        mission: "Original domain mission",
        body: "# Core Domain\n\nOriginal domain prose.",
      },
    ],
    policies: [
      {
        id: "POL-AUTH",
        title: "Auth Policy v1",
        category: "security",
        severity: "blocking",
        body: "# Auth Policy v1\n\nOriginal policy guidance.",
      },
    ],
    design_systems: [
      {
        id: "DS-DEMO",
        title: "Core Design System",
        tokens: { color: { primary: { $value: "#112233", $type: "color" } } },
      },
    ],
    clients: [
      {
        id: "CLT-WEB",
        title: "Web Client",
        platform: "web",
        design_system: "DS-DEMO",
        screens: ["SCR-HOME"],
      },
    ],
    screens: [
      {
        id: "SCR-HOME",
        title: "Home Screen",
        client: "CLT-WEB",
        route: "/",
        body: "# Home Screen\n\nHome screen prose.",
      },
    ],
    ui_components: [
      {
        id: "UIC-BTN",
        title: "Primary Button v1",
        category: "action",
        design_system: "DS-DEMO",
        body: "# Primary Button v1\n\nOriginal button spec.",
      },
    ],
    flows: [
      {
        id: "FLOW-CHECKOUT",
        title: "Checkout Journey v1",
        flow_type: "user",
        description: "Original flow description",
        steps: [{ step: 1, screen: "SCR-HOME", action: "Start" }],
        body: "# Checkout Journey v1\n\nOriginal flow spec.",
      },
    ],
    ...overrides,
  });
}

describe("INV-PORTAL-LIVE-SELECTION-AND-MERMAID-CLICK-PARITY: live selection hook & view parity", () => {
  test("findEntityById matches exact ID first and falls back case-insensitively", () => {
    const list = [{ id: "UIC-BTN" }, { id: "FLOW-CHECKOUT" }];
    expect(findEntityById(list, "UIC-BTN")?.id).toBe("UIC-BTN");
    expect(findEntityById(list, "uic-btn")?.id).toBe("UIC-BTN");
    expect(findEntityById(list, "  flow-checkout  ")?.id).toBe("FLOW-CHECKOUT");
    expect(findEntityById(list, "missing")).toBeUndefined();
  });

  test("DesignView resolves lowercase deep links, refreshes open drawer live across SSE reloads, clears overlays on cross-navigation, and auto-closes on deletion", async () => {
    const onClear = vi.fn();
    const dataV1 = buildFixtureData();

    // 1. Lowercase deep-link to UIC-BTN opens the inspector drawer
    const { container, rerender } = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data: dataV1 },
        React.createElement(DesignView, {
          data: dataV1,
          initialSelectedId: "uic-btn",
          initialSelectedNonce: 1,
          onClearSelected: onClear,
        }),
      ),
    );
    expect(document.body.textContent).toContain("Primary Button v1");

    // 2. SSE live reload updates the open drawer content in-place without stale snapshots
    const dataV2 = buildFixtureData({
      ui_components: [
        {
          id: "UIC-BTN",
          title: "Primary Button v2 Live",
          category: "action",
          design_system: "DS-DEMO",
          body: "# Primary Button v2 Live\n\nUpdated button spec after reload.",
        },
      ],
    });
    await rerender(
      React.createElement(
        EntityLabelProvider,
        { data: dataV2 },
        React.createElement(DesignView, {
          data: dataV2,
          initialSelectedId: "uic-btn",
          initialSelectedNonce: 1,
          onClearSelected: onClear,
        }),
      ),
    );
    expect(document.body.textContent).toContain("Primary Button v2 Live");

    // 3. Cross-navigation to lowercase client ID closes the previously open drawer overlay
    await rerender(
      React.createElement(
        EntityLabelProvider,
        { data: dataV2 },
        React.createElement(DesignView, {
          data: dataV2,
          initialSelectedId: "clt-web",
          initialSelectedNonce: 2,
          onClearSelected: onClear,
        }),
      ),
    );
    expect(document.body.textContent).not.toContain("Updated button spec after reload.");
    expect(container.textContent).toContain("Web Client");

    // 4. Open flow drawer via lowercase ID, then delete the flow in an SSE reload -> drawer auto-closes & calls onClearSelected
    await rerender(
      React.createElement(
        EntityLabelProvider,
        { data: dataV2 },
        React.createElement(DesignView, {
          data: dataV2,
          initialSelectedId: "flow-checkout",
          initialSelectedNonce: 3,
          onClearSelected: onClear,
        }),
      ),
    );
    expect(document.body.textContent).toContain("Checkout Journey v1");

    const dataDeleted = buildFixtureData({ flows: [] });
    await rerender(
      React.createElement(
        EntityLabelProvider,
        { data: dataDeleted },
        React.createElement(DesignView, {
          data: dataDeleted,
          initialSelectedId: "flow-checkout",
          initialSelectedNonce: 3,
          onClearSelected: onClear,
        }),
      ),
    );
    expect(onClear).toHaveBeenCalled();
  });

  test("BusinessView derives selected entity live across SSE reloads and auto-closes on deletion", async () => {
    const onClear = vi.fn();
    const dataV1 = buildFixtureData();

    const { rerender } = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data: dataV1 },
        React.createElement(BusinessView, {
          data: dataV1,
          initialSelectedId: "pol-auth",
          initialSelectedNonce: 1,
          onClearSelected: onClear,
        }),
      ),
    );
    expect(document.body.textContent).toContain("Auth Policy v1");

    // SSE live reload updates the policy title/body live in the open drawer
    const dataV2 = buildFixtureData({
      policies: [
        {
          id: "POL-AUTH",
          title: "Auth Policy v2 Refreshed",
          category: "security",
          severity: "warning",
          body: "# Auth Policy v2 Refreshed\n\nRefreshed SSE guidance.",
        },
      ],
    });
    await rerender(
      React.createElement(
        EntityLabelProvider,
        { data: dataV2 },
        React.createElement(BusinessView, {
          data: dataV2,
          initialSelectedId: "pol-auth",
          initialSelectedNonce: 1,
          onClearSelected: onClear,
        }),
      ),
    );
    expect(document.body.textContent).toContain("Auth Policy v2 Refreshed");

    // Deletion in SSE reload auto-closes drawer and invokes onClearSelected
    const dataDeleted = buildFixtureData({ policies: [] });
    await rerender(
      React.createElement(
        EntityLabelProvider,
        { data: dataDeleted },
        React.createElement(BusinessView, {
          data: dataDeleted,
          initialSelectedId: "pol-auth",
          initialSelectedNonce: 1,
          onClearSelected: onClear,
        }),
      ),
    );
    expect(onClear).toHaveBeenCalled();
  });

  test("clears MemoryView selection and invokes onClearSelected on SSE deletion", async () => {
    const { MemoryView } = await import("../src/components/views/MemoryView");
    const onClear = vi.fn();
    const dataWithMem = buildFixtureData({
      memories: [
        {
          id: "MEM-DEMO-1",
          title: "Demo Gotcha",
          category: "gotcha",
          status: "active",
          summary: "Avoid stale cache",
          file_path: "eidos/memory/mem-demo-1.md",
          body: "# Demo Gotcha",
        } as never,
      ],
    });
    const { rerender } = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data: dataWithMem },
        React.createElement(MemoryView, {
          data: dataWithMem,
          initialSelectedId: "MEM-DEMO-1",
          initialSelectedNonce: 1,
          onClearSelected: onClear,
        }),
      ),
    );
    expect(document.body.textContent).toContain("Demo Gotcha");

    const dataDeleted = buildFixtureData({ memories: [] });
    await rerender(
      React.createElement(
        EntityLabelProvider,
        { data: dataDeleted },
        React.createElement(MemoryView, {
          data: dataDeleted,
          initialSelectedId: "MEM-DEMO-1",
          initialSelectedNonce: 1,
          onClearSelected: onClear,
        }),
      ),
    );
    expect(onClear).toHaveBeenCalled();
  });

  test("useResolvedSpecBody + SpecReader immediately reflect frontmatter-only SSE live reloads", async () => {
    const body = "# Billing Service\n\n## Overview\nHandles invoices.\n";
    const v1: SpecReaderItem = {
      id: "CAP-BILLING",
      title: "Billing Service",
      type: "product/capability",
      path: "eidos/domains/billing/capabilities/billing.md",
      status: "draft",
      body,
      frontmatter: {
        id: "CAP-BILLING",
        status: "draft",
        technical: {
          invariants: [
            {
              id: "RULE-BILLING-ROUNDING",
              rule: "Use decimal rounding.",
              test_binding: "tests/test_billing.py::test_rounding",
            },
          ],
        },
      },
    };
    registerSpecChunks([v1 as never]);

    const labelIndex = buildEntityLabelIndex({ specs: [v1 as never] });
    const { container, rerender } = await mountElement(
      React.createElement(EntityLabelProvider, { value: labelIndex }, React.createElement(SpecReader, { spec: v1 })),
    );
    await waitUi(60);
    expect(container.textContent).toMatch(/1 Rule Verified/i);

    const v2: SpecReaderItem = {
      ...v1,
      status: "active",
      frontmatter: {
        id: "CAP-BILLING",
        status: "active",
        technical: {
          invariants: [
            {
              id: "RULE-BILLING-ROUNDING",
              rule: "Use decimal rounding.",
              test_binding: "tests/test_billing.py::test_rounding",
            },
            {
              id: "RULE-BILLING-IDEMPOTENCY",
              rule: "Deduplicate invoice retries.",
              test_binding: "tests/test_billing.py::test_idempotency",
            },
          ],
        },
      },
    };
    registerSpecChunks([v2 as never]);

    await rerender(
      React.createElement(EntityLabelProvider, { value: labelIndex }, React.createElement(SpecReader, { spec: v2 })),
    );
    await waitUi(60);
    expect(container.textContent).toMatch(/2 Rules Verified/i);

    let hookFm: Record<string, unknown> | undefined;
    function Probe() {
      const res = useResolvedSpecBody("CAP-BILLING", body);
      hookFm = res.frontmatter;
      return React.createElement("div", null, String(res.frontmatter?.status || ""));
    }
    await rerender(React.createElement(Probe));
    expect(hookFm?.status).toBe("active");

    await React.act(async () => {
      registerSpecChunks([{ ...v2, frontmatter: { ...v2.frontmatter, status: "deprecated" } } as never]);
    });
    expect(hookFm?.status).toBe("deprecated");
  });

  test("C6: clearing initialSelectedId closes route-opened drawers across all 6 views", async () => {
    const data = buildFixtureData({
      components: [
        {
          id: "CNT-ALPHA",
          title: "Alpha Service",
          container_type: "service",
          runtime: "Python",
          source_path: "src/alpha",
          responsibility: "Alpha container",
          description: "# Alpha Service\n\nAlpha body.",
          internal_components: [],
          dependencies: {},
          contracts: {},
        },
      ],
      deltas: {
        proposed: [
          {
            id: "DLT-2026-001",
            title: "Demo Delta",
            kind: "feature",
            status: "proposed",
            motivation: "Harden system",
            body: "# Demo Delta\n\nDelta body.",
          },
        ],
      },
      explorations: [
        {
          id: "EXP-2026-001",
          title: "Demo Exploration",
          status: "adopted",
          hypothesis: "Explore faster sync",
          body: "# Demo Exploration\n\nExploration body.",
        },
      ],
      memories: [
        {
          id: "MEM-DEMO-1",
          title: "Demo Memory",
          category: "feedback",
          status: "active",
          summary: "Remember to lock files",
          body: "# Demo Memory\n\nAlways hold advisory locks.",
        },
      ],
      diagrams: {
        c4_context: "graph TD\nUser[User]-->SYS[System]",
        c4_containers: "graph TD\nCNT_ALPHA[Alpha]",
        c4_components: {},
      },
    });

    const wrap = (el: React.ReactElement) => React.createElement(EntityLabelProvider, { data }, el);

    // 1. MemoryView
    const { container, rerender } = await mountElement(
      wrap(React.createElement(MemoryView, { data, initialSelectedId: "MEM-DEMO-1", initialSelectedNonce: 1 })),
    );
    expect(container.querySelector('[aria-label="Close dialog"]')).not.toBeNull();
    expect(container.textContent).toContain("Full Operational Note");
    await rerender(
      wrap(React.createElement(MemoryView, { data, initialSelectedId: undefined, initialSelectedNonce: undefined })),
    );
    expect(container.querySelector('[aria-label="Close dialog"]')).toBeNull();

    // 2. DeltasView
    await rerender(
      wrap(React.createElement(DeltasView, { data, initialDeltaId: "DLT-2026-001", initialDeltaNonce: 1 })),
    );
    expect(container.querySelector('[aria-label="Close dialog"]')).not.toBeNull();
    await rerender(
      wrap(React.createElement(DeltasView, { data, initialDeltaId: undefined, initialDeltaNonce: undefined })),
    );
    expect(container.querySelector('[aria-label="Close dialog"]')).toBeNull();

    // 3. ExplorationsView
    await rerender(
      wrap(React.createElement(ExplorationsView, { data, initialSelectedId: "EXP-2026-001", initialSelectedNonce: 1 })),
    );
    expect(container.querySelector('[aria-label="Close dialog"]')).not.toBeNull();
    await rerender(
      wrap(React.createElement(ExplorationsView, { data, initialSelectedId: undefined, initialSelectedNonce: undefined })),
    );
    expect(container.querySelector('[aria-label="Close dialog"]')).toBeNull();

    // 4. BusinessView
    await rerender(
      wrap(React.createElement(BusinessView, { data, initialSelectedId: "POL-AUTH", initialSelectedNonce: 1 })),
    );
    expect(container.querySelector('[aria-label="Close dialog"]')).not.toBeNull();
    await rerender(
      wrap(React.createElement(BusinessView, { data, initialSelectedId: undefined, initialSelectedNonce: undefined })),
    );
    expect(container.querySelector('[aria-label="Close dialog"]')).toBeNull();

    // 5. DesignView
    await rerender(
      wrap(React.createElement(DesignView, { data, darkMode: true, initialSelectedId: "FLOW-CHECKOUT", initialSelectedNonce: 1 })),
    );
    expect(container.querySelector('[aria-label="Close dialog"]')).not.toBeNull();
    await rerender(
      wrap(React.createElement(DesignView, { data, darkMode: true, initialSelectedId: undefined, initialSelectedNonce: undefined })),
    );
    expect(container.querySelector('[aria-label="Close dialog"]')).toBeNull();

    // 6. ArchitectureView
    await rerender(
      wrap(React.createElement(ArchitectureView, { data, darkMode: true, initialComponentId: "CNT-ALPHA", initialComponentNonce: 1 })),
    );
    expect(container.querySelector("#c4InspectorDrawer")).not.toBeNull();
    await rerender(
      wrap(React.createElement(ArchitectureView, { data, darkMode: true, initialComponentId: undefined, initialComponentNonce: undefined })),
    );
    expect(container.querySelector("#c4InspectorDrawer")).toBeNull();
  });

  test("D-11, D-13, D-14 & RD-8: DeltasView and ExplorationsView match lowercase IDs, live-refresh open sheets, and never re-open closed or deleted sheets", async () => {
    const dataV1 = buildFixtureData({
      deltas: {
        proposed: [
          {
            id: "DLT-2026-001",
            title: "Initial Delta Title",
            kind: "feature",
            status: "proposed",
            path: "eidos/deltas/dlt-2026-001.md",
            body: "Initial delta body.",
          },
        ],
      },
      explorations: [
        {
          id: "EXP-2026-001",
          title: "Initial Exploration Title",
          status: "active",
          path: "eidos/explorations/exp-2026-001.md",
          body: "Initial exploration body.",
        },
      ],
      specs: [
        makeSpecItem({ id: "DLT-2026-001", title: "Initial Delta Title", type: "delta/mutation", path: "eidos/deltas/dlt-2026-001.md", body: "Initial delta body." }),
        makeSpecItem({ id: "EXP-2026-001", title: "Initial Exploration Title", type: "exploration/rfc", path: "eidos/explorations/exp-2026-001.md", body: "Initial exploration body." }),
      ],
    });

    // D-11 & D-13: lowercase initialDeltaId opens sheet and live-refreshes
    const { rerender } = await mountElement(
      React.createElement(DeltasView, { data: dataV1, initialDeltaId: "dlt-2026-001" }),
    );
    expect(document.body.textContent).toContain("Initial Delta Title");
    expect(document.body.textContent).toContain("Initial delta body.");

    const dataV2 = buildFixtureData({
      ...dataV1,
      deltas: {
        proposed: [
          { ...dataV1.deltas.proposed[0], title: "Updated Delta Title", body: "Updated live delta body." },
        ],
      },
      specs: dataV1.specs.map((s) =>
        s.id === "DLT-2026-001" ? { ...s, title: "Updated Delta Title", body: "Updated live delta body." } : s,
      ),
    });
    await rerender(React.createElement(DeltasView, { data: dataV2, initialDeltaId: "dlt-2026-001" }));
    expect(document.body.textContent).toContain("Updated Delta Title");
    expect(document.body.textContent).toContain("Updated live delta body.");

    // RD-8 (DeltasView): closing sheet must NOT re-open on subsequent live reload
    const closeBtn = Array.from(document.body.querySelectorAll("button")).find(
      (b) => b.getAttribute("aria-label")?.toLowerCase().includes("close") || b.textContent?.trim() === "Close",
    )!;
    expect(closeBtn).toBeDefined();
    await React.act(async () => {
      closeBtn.click();
    });
    expect(document.body.textContent).not.toContain("Updated live delta body.");
    await rerender(
      React.createElement(DeltasView, {
        data: buildFixtureData({ ...dataV2, deltas: { proposed: [{ ...dataV2.deltas.proposed[0] }] } }),
        initialDeltaId: "dlt-2026-001",
      }),
    );
    expect(document.body.textContent).not.toContain("Updated live delta body.");

    // D-14 & RD-8 (ExplorationsView): live-refresh open sheet and do not hijack after delete + restore
    const { container: expContainer, rerender: rerenderExp } = await mountElement(
      React.createElement(ExplorationsView, { data: dataV1 }),
    );
    const clickable = (Array.from(expContainer.querySelectorAll("button")).find((el) =>
      el.textContent?.includes("Initial Exploration Title"),
    ) ??
      Array.from(expContainer.querySelectorAll("*")).find(
        (el) => el.childElementCount === 0 && el.textContent?.trim() === "Initial Exploration Title",
      )) as HTMLElement;
    expect(clickable).toBeDefined();
    await React.act(async () => {
      clickable.click();
    });
    expect(document.body.textContent).toContain("Initial exploration body.");

    const expV2 = buildFixtureData({
      ...dataV1,
      explorations: [
        { ...dataV1.explorations[0], title: "Updated Exploration Title", body: "Live-reloaded exploration body." },
      ],
      specs: dataV1.specs.map((s) =>
        s.id === "EXP-2026-001"
          ? { ...s, title: "Updated Exploration Title", body: "Live-reloaded exploration body." }
          : s,
      ),
    });
    await rerenderExp(React.createElement(ExplorationsView, { data: expV2 }));
    expect(document.body.textContent).toContain("Updated Exploration Title");
    expect(document.body.textContent).toContain("Live-reloaded exploration body.");

    await unmountAllMounted();
    const { rerender: rerenderDel } = await mountElement(
      React.createElement(ExplorationsView, { data: dataV1, initialSelectedId: "exp-2026-001" }),
    );
    expect(document.body.textContent).toContain("Initial exploration body.");
    await rerenderDel(
      React.createElement(ExplorationsView, {
        data: buildFixtureData({ ...dataV1, explorations: [] }),
        initialSelectedId: "exp-2026-001",
      }),
    );
    expect(document.body.textContent).not.toContain("Initial exploration body.");
    await rerenderDel(
      React.createElement(ExplorationsView, { data: dataV1, initialSelectedId: "exp-2026-001" }),
    );
    expect(document.body.textContent).not.toContain("Initial exploration body.");
  });

  test("D-4 & RD-1: App recovers from initial /api/data HTTP 500 via version poll and when SSE emits initial status frame first", async () => {
    vi.useFakeTimers();
    const portalData = buildFixtureData({ overview: { system_title: "Acme Ledger Suite" } });

    // D-4: fallback polling recovery after initial /api/data 500
    let dataCallCount = 0;
    let allowVersionOk = false;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/api/data")) {
          dataCallCount += 1;
          if (dataCallCount === 1) {
            return new Response(JSON.stringify({ error: "temporary backend error" }), {
              status: 500,
              headers: { "Content-Type": "application/json" },
            });
          }
          return new Response(JSON.stringify(portalData), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        if (url.includes("/api/version")) {
          return allowVersionOk
            ? new Response(JSON.stringify({ version: 2 }), {
                status: 200,
                headers: { "Content-Type": "application/json" },
              })
            : new Response("service unavailable", { status: 503 });
        }
        return new Response("{}", { status: 404 });
      }),
    );
    vi.stubGlobal("EventSource", undefined);

    const { container } = await mountElement(React.createElement(App));
    await React.act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(dataCallCount).toBe(1);
    expect(container.textContent).not.toContain("Acme Ledger Suite");

    allowVersionOk = true;
    await React.act(async () => {
      await vi.advanceTimersByTimeAsync(3200);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(dataCallCount).toBeGreaterThanOrEqual(2);
    expect(container.textContent).toContain("Acme Ledger Suite");

    // RD-1: SSE emits initial status frame before delayed /api/data 500 settles
    await unmountAllMounted();
    let sseDataCalls = 0;
    class MockEventSource {
      private listeners: Record<string, Array<(ev: MessageEvent) => void>> = {};
      constructor(_url: string) {
        queueMicrotask(() => {
          const payload = JSON.stringify({
            version: { count: 4, max_mtime_ns: 1000, total_size: 400 },
          });
          (this.listeners["status"] || []).forEach((fn) => fn(new MessageEvent("status", { data: payload })));
        });
      }
      addEventListener(type: string, cb: (ev: MessageEvent) => void) {
        this.listeners[type] = this.listeners[type] || [];
        this.listeners[type].push(cb);
      }
      close() {}
    }
    vi.stubGlobal("EventSource", MockEventSource);
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        if (String(input).includes("/api/data")) {
          sseDataCalls += 1;
          if (sseDataCalls === 1) {
            await Promise.resolve();
            await Promise.resolve();
            return new Response(JSON.stringify({ error: "boot error" }), { status: 500 });
          }
          return new Response(JSON.stringify(portalData), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        return new Response("{}", { status: 200 });
      }),
    );

    const { container: sseContainer } = await mountElement(React.createElement(App));
    await React.act(async () => {
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(sseDataCalls).toBe(1);
    expect(sseContainer.textContent).not.toContain("Acme Ledger Suite");

    await React.act(async () => {
      await vi.advanceTimersByTimeAsync(2200);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(sseDataCalls).toBe(2);
    expect(sseContainer.textContent).toContain("Acme Ledger Suite");
  });

  test("Bug 69 & F6 (App.tsx): live sync retries failed /api/data, enforces sequence-safe ordering, reports offline state, preserves in-flight same-signature polls, and routes persona decisions", async () => {
    vi.useFakeTimers();
    const baseOverrides: PortalDataOverrides = {
      personas: [
        { id: "PER-BUYER", title: "Enterprise Buyer", role: "Procurement Lead", archetype: "buyer" },
      ],
      decisions: [
        {
          id: "DEC-PER-001",
          title: "Mandate Enterprise SSO",
          decision: "Require SAML 2.0.",
          rationale: "Compliance.",
          source_id: "PER-BUYER",
          source_entity: "PER-BUYER",
          source_type: "persona",
        },
      ],
    };
    const dataV1 = buildFixtureData({ ...baseOverrides, overview: { system_title: "Acme Title V1" } });
    const dataV2 = buildFixtureData({ ...baseOverrides, overview: { system_title: "Acme Title V2" } });
    const dataV3 = buildFixtureData({ ...baseOverrides, overview: { system_title: "Acme Title V3" } });

    vi.stubGlobal("EventSource", undefined);
    let versionCall = 0;
    let dataCall = 0;
    let slowV2Signal: AbortSignal | undefined;
    let resolveSlowV2!: (resp: Response) => void;

    vi.stubGlobal(
      "fetch",
      vi.fn((url: string, init?: RequestInit) => {
        if (url === "/api/drift") {
          return Promise.resolve({
            ok: true,
            status: 200,
            json: async () => ({ is_clean: true, drift_detected: false }),
          } as unknown as Response);
        }
        if (url === "/api/version") {
          versionCall += 1;
          if (versionCall === 1) {
            return Promise.resolve({
              ok: true,
              status: 200,
              json: async () => ({ count: 1, max_mtime_ns: 100, total_size: 10 }),
            } as unknown as Response);
          }
          if (versionCall === 2) {
            return Promise.resolve({ ok: false, status: 500, json: async () => ({}) } as unknown as Response);
          }
          if (versionCall === 3 || versionCall === 4) {
            return Promise.resolve({
              ok: true,
              status: 200,
              json: async () => ({ count: 2, max_mtime_ns: 200, total_size: 20 }),
            } as unknown as Response);
          }
          return Promise.resolve({
            ok: true,
            status: 200,
            json: async () => ({ count: 3, max_mtime_ns: 300, total_size: 30 }),
          } as unknown as Response);
        }
        if (url === "/api/data") {
          dataCall += 1;
          if (dataCall === 1) {
            return Promise.resolve({ ok: true, status: 200, json: async () => dataV1 } as unknown as Response);
          }
          if (dataCall === 2) {
            return Promise.resolve({ ok: false, status: 500, json: async () => ({}) } as unknown as Response);
          }
          if (dataCall === 3) {
            slowV2Signal = init?.signal ?? undefined;
            return new Promise<Response>((res) => {
              resolveSlowV2 = res;
            });
          }
          return Promise.resolve({ ok: true, status: 200, json: async () => dataV3 } as unknown as Response);
        }
        return Promise.resolve({ ok: false, status: 404, json: async () => ({}) } as unknown as Response);
      }),
    );

    const { container } = await mountElement(React.createElement(App));
    await React.act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(container.textContent).toContain("Acme Title V1");
    expect(container.textContent).toContain("Live");

    await React.act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(container.textContent).toContain("Offline");

    await React.act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(dataCall).toBe(2);
    expect(container.textContent).toContain("Acme Title V1");

    await React.act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(dataCall).toBe(3);

    await React.act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(dataCall).toBe(4);
    expect(slowV2Signal?.aborted).toBe(true);
    expect(container.textContent).toContain("Acme Title V3");

    await React.act(async () => {
      resolveSlowV2({ ok: true, status: 200, json: async () => dataV2 } as unknown as Response);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(container.textContent).toContain("Acme Title V3");
    expect(container.textContent).not.toContain("Acme Title V2");

    await React.act(async () => {
      window.dispatchEvent(new CustomEvent(SPEC_NAV_EVENT, { detail: { target: "DEC-PER-001" } }));
    });
    expect(window.location.hash).toBe("#/business/PER-BUYER");
    expect(document.body.textContent).toContain("Procurement Lead");

    // F6: fallback polling must NOT abort an in-flight /api/data reload for the same version signature
    await unmountAllMounted();
    window.history.replaceState(null, "", "#/");
    let f6VerCalls = 0;
    let f6DataCalls = 0;
    let f6Signal: AbortSignal | undefined;
    let resolveF6V2!: (resp: Response) => void;
    const f6V1 = buildFixtureData({ overview: { system_title: "Acme Slow V1" } });
    const f6V2 = buildFixtureData({ overview: { system_title: "Acme Slow V2" } });

    vi.stubGlobal(
      "fetch",
      vi.fn((url: string, init?: RequestInit) => {
        if (url === "/api/drift") {
          return Promise.resolve({
            ok: true,
            status: 200,
            json: async () => ({ is_clean: true, drift_detected: false }),
          } as unknown as Response);
        }
        if (url === "/api/version") {
          f6VerCalls += 1;
          return Promise.resolve({
            ok: true,
            status: 200,
            json: async () =>
              f6VerCalls === 1
                ? { count: 1, max_mtime_ns: 100, total_size: 10 }
                : { count: 2, max_mtime_ns: 200, total_size: 20 },
          } as unknown as Response);
        }
        if (url === "/api/data") {
          f6DataCalls += 1;
          if (f6DataCalls === 1) {
            return Promise.resolve({ ok: true, status: 200, json: async () => f6V1 } as unknown as Response);
          }
          f6Signal = init?.signal ?? undefined;
          return new Promise<Response>((res) => {
            resolveF6V2 = res;
          });
        }
        return Promise.resolve({ ok: false, status: 404, json: async () => ({}) } as unknown as Response);
      }),
    );

    const { container: f6Container } = await mountElement(React.createElement(App));
    await React.act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(f6Container.textContent).toContain("Acme Slow V1");
    expect(f6DataCalls).toBe(1);

    await React.act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(f6DataCalls).toBe(2);
    expect(f6Signal?.aborted).toBe(false);

    await React.act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(f6VerCalls).toBe(3);
    expect(f6DataCalls).toBe(2);
    expect(f6Signal?.aborted).toBe(false);

    await React.act(async () => {
      resolveF6V2({ ok: true, status: 200, json: async () => f6V2 } as unknown as Response);
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(f6Container.textContent).toContain("Acme Slow V2");
  });
});

