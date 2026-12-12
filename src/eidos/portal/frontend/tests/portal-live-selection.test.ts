import * as React from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, test, vi } from "vitest";
import { BusinessView } from "@/components/views/BusinessView";
import { DesignView } from "@/components/views/DesignView";
import { EntityLabelProvider } from "@/lib/presentation";
import { findEntityById } from "@/lib/useSelectedEntity";
import type { PortalData } from "@/types";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let mountedContainer: HTMLDivElement | null = null;
let mountedRoot: Root | null = null;

function mountElement(el: React.ReactElement): HTMLDivElement {
  if (!mountedContainer) {
    mountedContainer = document.createElement("div");
    document.body.appendChild(mountedContainer);
    mountedRoot = createRoot(mountedContainer);
  }
  React.act(() => {
    mountedRoot!.render(el);
  });
  return mountedContainer;
}

afterEach(async () => {
  if (mountedRoot) {
    await React.act(async () => {
      mountedRoot!.unmount();
    });
    mountedRoot = null;
  }
  if (mountedContainer) {
    mountedContainer.remove();
    mountedContainer = null;
  }
});

function buildFixtureData(overrides?: Partial<PortalData>): PortalData {
  return {
    overview: {
      system_id: "SYS-DEMO",
      system_title: "Demo System",
      total_specs: 8,
      valid_specs: 8,
      is_clean: true,
      domains_count: 1,
      capabilities_count: 1,
      policies_count: 1,
      personas_count: 1,
      components_count: 0,
      contracts_count: 0,
      deltas_count: 0,
      invariants_count: 0,
      decisions_count: 0,
    },
    specs: [
      { id: "POL-AUTH", path: "eidos/policies/auth.adoc", title: "Auth Policy", type: "business/policy" },
      { id: "UIC-BTN", path: "eidos/design/systems/demo/components/btn.adoc", title: "Primary Button", type: "design/ui-component" },
      { id: "FLOW-CHECKOUT", path: "eidos/design/clients/web/flows/checkout.adoc", title: "Checkout Journey", type: "design/flow" },
    ],
    components: [],
    contracts: [],
    domains: [
      {
        id: "DOM-CORE",
        title: "Core Domain",
        classification: "core",
        mission: "Original domain mission",
        body: "= Core Domain\n\nOriginal domain prose.",
      },
    ],
    capabilities: [],
    personas: [],
    policies: [
      {
        id: "POL-AUTH",
        title: "Auth Policy v1",
        category: "security",
        severity: "blocking",
        body: "= Auth Policy v1\n\nOriginal policy guidance.",
      },
    ],
    invariants: [],
    decisions: [],
    deltas: { proposed: [], in_review: [], approved: [], applied: [] },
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
        body: "= Home Screen\n\nHome screen prose.",
      },
    ],
    ui_components: [
      {
        id: "UIC-BTN",
        title: "Primary Button v1",
        category: "action",
        design_system: "DS-DEMO",
        body: "= Primary Button v1\n\nOriginal button spec.",
      },
    ],
    flows: [
      {
        id: "FLOW-CHECKOUT",
        title: "Checkout Journey v1",
        flow_type: "user",
        description: "Original flow description",
        steps: [{ step: 1, screen: "SCR-HOME", action: "Start" }],
        body: "= Checkout Journey v1\n\nOriginal flow spec.",
      },
    ],
    ...overrides,
  };
}

describe("INV-PORTAL-LIVE-SELECTION-AND-MERMAID-CLICK-PARITY: live selection hook & view parity", () => {
  test("findEntityById matches exact ID first and falls back case-insensitively", () => {
    const list = [{ id: "UIC-BTN" }, { id: "FLOW-CHECKOUT" }];
    expect(findEntityById(list, "UIC-BTN")?.id).toBe("UIC-BTN");
    expect(findEntityById(list, "uic-btn")?.id).toBe("UIC-BTN");
    expect(findEntityById(list, "  flow-checkout  ")?.id).toBe("FLOW-CHECKOUT");
    expect(findEntityById(list, "missing")).toBeUndefined();
  });

  test("DesignView resolves lowercase deep links, refreshes open drawer live across SSE reloads, clears overlays on cross-navigation, and auto-closes on deletion", () => {
    const onClear = vi.fn();
    const dataV1 = buildFixtureData();

    // 1. Lowercase deep-link to UIC-BTN opens the inspector drawer
    const container = mountElement(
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
          body: "= Primary Button v2 Live\n\nUpdated button spec after reload.",
        },
      ],
    });
    mountElement(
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
    mountElement(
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
    mountElement(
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
    mountElement(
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

  test("BusinessView derives selected entity live across SSE reloads and auto-closes on deletion", () => {
    const onClear = vi.fn();
    const dataV1 = buildFixtureData();

    mountElement(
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
          body: "= Auth Policy v2 Refreshed\n\nRefreshed SSE guidance.",
        },
      ],
    });
    mountElement(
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
    mountElement(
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

  test("matches backend Mermaid click sanitizer across the shared JSON test-vector corpus", async () => {
    const fs = await import("node:fs");
    const path = await import("node:path");
    const { isUnsafeMermaidClickStatement } = await import("../src/lib/mermaid");
    const vectorsPath = path.resolve(
      process.cwd(),
      "../../../../tests/fixtures/mermaid_click_vectors.json",
    );
    const vectors = JSON.parse(fs.readFileSync(vectorsPath, "utf-8")) as {
      safe: string[];
      unsafe: string[];
    };
    expect(vectors.safe.length).toBeGreaterThan(5);
    expect(vectors.unsafe.length).toBeGreaterThan(10);
    for (const stmt of vectors.safe) {
      expect(isUnsafeMermaidClickStatement(stmt), `safe vector flagged unsafe: ${stmt}`).toBe(false);
    }
    for (const stmt of vectors.unsafe) {
      expect(isUnsafeMermaidClickStatement(stmt), `unsafe vector bypassed sanitizer: ${stmt}`).toBe(true);
    }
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
          file_path: "eidos/memory/mem-demo-1.adoc",
          body: "= Demo Gotcha",
        } as never,
      ],
    });
    mountElement(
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
    mountElement(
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
});
