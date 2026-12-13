import * as React from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, test, vi } from "vitest";

vi.mock("@/lib/mermaid", () => ({
  renderMermaidSvg: vi.fn(async () => ({
    svg: '<svg viewBox="0 0 200 100"><g class="node" id="flowchart-CNT_ALPHA-0"><text>Alpha</text></g></svg>',
  })),
  sanitizeMermaidCode: (src: string) => src,
}));

import { CommandDialog, type CommandItem } from "@/components/ui/command";
import { Sheet } from "@/components/ui/sheet";
import { ArchitectureView } from "@/components/views/ArchitectureView";
import { BusinessView } from "@/components/views/BusinessView";
import { DeltasView } from "@/components/views/DeltasView";
import { DesignView } from "@/components/views/DesignView";
import { ExplorationsView } from "@/components/views/ExplorationsView";
import { MemoryView } from "@/components/views/MemoryView";
import { _resetBodyScrollLockForTests, useBodyScrollLock } from "@/hooks/useBodyScrollLock";
import { EntityLabelProvider } from "@/lib/presentation";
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
  document.body.style.overflow = "";
  _resetBodyScrollLockForTests();
});

function buildFixtureData(overrides?: Partial<PortalData>): PortalData {
  return {
    overview: {
      system_id: "SYS-DEMO",
      system_title: "Demo System",
      total_specs: 12,
      valid_specs: 12,
      is_clean: true,
      domains_count: 1,
      capabilities_count: 0,
      policies_count: 1,
      personas_count: 0,
      components_count: 2,
      contracts_count: 1,
      deltas_count: 1,
      invariants_count: 0,
      decisions_count: 0,
    },
    specs: [
      { id: "CNT-ALPHA", path: "eidos/architecture/containers/alpha.adoc", title: "Alpha Service", type: "tech/container" },
      { id: "CNT-BETA", path: "eidos/architecture/containers/beta.adoc", title: "Beta Service", type: "tech/container" },
      { id: "CTR-API", path: "eidos/architecture/contracts/api.adoc", title: "Public API", type: "tech/contract" },
      { id: "POL-SEC", path: "eidos/policies/sec.adoc", title: "Security Policy", type: "business/policy" },
      { id: "DLT-2026-001", path: "eidos/deltas/dlt-2026-001.adoc", title: "Demo Delta", type: "delta/mutation" },
      { id: "EXP-2026-001", path: "eidos/explorations/exp-2026-001.adoc", title: "Demo Exploration", type: "product/exploration" },
      { id: "MEM-DEMO-1", path: "eidos/memory/mem-demo-1.adoc", title: "Demo Memory", type: "agent/memory" },
      { id: "FLOW-WEB", path: "eidos/design/clients/web/flows/web.adoc", title: "Web Checkout", type: "design/flow" },
      { id: "FLOW-MOBILE", path: "eidos/design/clients/mobile/flows/mobile.adoc", title: "Mobile Tap", type: "design/flow" },
    ],
    components: [
      {
        id: "CNT-ALPHA",
        title: "Alpha Service",
        container_type: "service",
        responsibility: "Alpha container",
        description: "= Alpha Service\n\nAlpha body.",
        internal_components: [],
      },
      {
        id: "CNT-BETA",
        title: "Beta Service",
        container_type: "service",
        responsibility: "Beta container",
        description: "= Beta Service\n\nBeta body.",
        internal_components: [],
      },
    ],
    contracts: [
      {
        id: "CTR-API",
        title: "Public API",
        protocol: "http",
        container: "CNT-BETA",
        description: "= Public API\n\nContract body.",
      },
    ],
    domains: [],
    capabilities: [],
    personas: [],
    policies: [
      {
        id: "POL-SEC",
        title: "Security Policy",
        category: "security",
        severity: "blocking",
        body: "= Security Policy\n\nAlways verify.",
      },
    ],
    invariants: [],
    decisions: [],
    deltas: {
      proposed: [
        {
          id: "DLT-2026-001",
          title: "Demo Delta",
          status: "proposed",
          motivation: "Harden system",
          body: "= Demo Delta\n\nDelta body.",
        },
      ],
      in_review: [],
      approved: [],
      applied: [],
    },
    explorations: [
      {
        id: "EXP-2026-001",
        title: "Demo Exploration",
        status: "adopted",
        hypothesis: "Explore faster sync",
        body: "= Demo Exploration\n\nExploration body.",
      },
    ],
    memories: [
      {
        id: "MEM-DEMO-1",
        title: "Demo Memory",
        category: "feedback",
        status: "active",
        summary: "Remember to lock files",
        body: "= Demo Memory\n\nAlways hold advisory locks.",
      },
    ],
    design_systems: [{ id: "DS-DEMO", title: "Demo DS", tokens: {} }],
    clients: [
      { id: "CLT-WEB", title: "Web Client", platform: "web" },
      { id: "CLT-MOBILE", title: "Mobile Client", platform: "ios" },
    ],
    ui_components: [],
    screens: [],
    flows: [
      {
        id: "FLOW-WEB",
        title: "Web Checkout",
        client: "CLT-WEB",
        flow_type: "user_journey",
        steps: [{ step: 1, action: "Click checkout" }],
        body: "= Web Checkout\n\nWeb checkout flow body.",
      },
      {
        id: "FLOW-MOBILE",
        title: "Mobile Tap",
        client: "CLT-MOBILE",
        flow_type: "user_journey",
        steps: [{ step: 1, action: "Tap pay" }],
        body: "= Mobile Tap\n\nMobile tap flow body.",
      },
    ],
    diagrams: {
      c4_context: "graph TD\nUser[User]-->SYS[System]",
      c4_containers: "graph TD\nCNT_ALPHA[Alpha]-->CNT_BETA[Beta]",
      c4_components: {},
    },
    edges: [],
    ...overrides,
  };
}

function withLabels(data: PortalData, child: React.ReactElement): React.ReactElement {
  return React.createElement(EntityLabelProvider, { data, children: child });
}

describe("Track 2C Portal Hardening (C4-C8)", () => {
  test("C4: ref-counted useBodyScrollLock preserves active lock across closed Sheet mounts and stacked overlays", () => {
    document.body.style.overflow = "scroll";

    function Harness({
      fullPage,
      sheetA,
      sheetB,
    }: {
      fullPage: boolean;
      sheetA: boolean;
      sheetB: boolean;
    }) {
      useBodyScrollLock(fullPage);
      return React.createElement(
        React.Fragment,
        null,
        React.createElement(Sheet, {
          open: sheetA,
          onOpenChange: () => {},
          title: "Sheet A",
          children: React.createElement("div", null, "A"),
        }),
        React.createElement(Sheet, {
          open: sheetB,
          onOpenChange: () => {},
          title: "Sheet B",
          children: React.createElement("div", null, "B"),
        })
      );
    }

    // Mounting closed sheets must NOT clobber pre-existing body overflow
    mountElement(React.createElement(Harness, { fullPage: false, sheetA: false, sheetB: false }));
    expect(document.body.style.overflow).toBe("scroll");

    // Enabling fullPage locks body scroll; sibling closed sheets do not clobber it
    mountElement(React.createElement(Harness, { fullPage: true, sheetA: false, sheetB: false }));
    expect(document.body.style.overflow).toBe("hidden");

    // Stacking Sheet A atop Full-Page C4 and then closing Sheet A preserves lock
    mountElement(React.createElement(Harness, { fullPage: true, sheetA: true, sheetB: false }));
    expect(document.body.style.overflow).toBe("hidden");
    mountElement(React.createElement(Harness, { fullPage: true, sheetA: false, sheetB: false }));
    expect(document.body.style.overflow).toBe("hidden");

    // Direct transition Sheet A -> Sheet B (with fullPage=false) keeps body locked
    mountElement(React.createElement(Harness, { fullPage: false, sheetA: true, sheetB: false }));
    expect(document.body.style.overflow).toBe("hidden");
    mountElement(React.createElement(Harness, { fullPage: false, sheetA: false, sheetB: true }));
    expect(document.body.style.overflow).toBe("hidden");

    // Releasing the final lock restores original overflow ("scroll")
    mountElement(React.createElement(Harness, { fullPage: false, sheetA: false, sheetB: false }));
    expect(document.body.style.overflow).toBe("scroll");
  });

  test("C5: DesignView renders #designClientSelect on flows tab and switches active client on FLOW-* deep links", () => {
    const data = buildFixtureData();
    const container = mountElement(
      withLabels(
        data,
        React.createElement(DesignView, {
          data,
          darkMode: true,
          initialSelectedId: "FLOW-MOBILE",
          initialSelectedNonce: 1,
        })
      )
    );

    // Deep-link to FLOW-MOBILE must switch active client to CLT-MOBILE and show Mobile Tap in #clientFlowsPanel
    const clientSelect = container.querySelector<HTMLSelectElement>("#designClientSelect");
    expect(clientSelect).not.toBeNull();
    expect(clientSelect?.value).toBe("CLT-MOBILE");
    const panel = container.querySelector("#clientFlowsPanel");
    expect(panel?.textContent).toContain("Mobile Tap");
    expect(panel?.textContent).not.toContain("Web Checkout");

    // Switching client via #designClientSelect while on the Flows tab updates clientFlows
    React.act(() => {
      clientSelect!.value = "CLT-WEB";
      clientSelect!.dispatchEvent(new Event("change", { bubbles: true }));
    });
    expect(container.querySelector("#clientFlowsPanel")?.textContent).toContain("Web Checkout");
    expect(container.querySelector("#clientFlowsPanel")?.textContent).not.toContain("Mobile Tap");

    // Deep-link to an omnichannel flow with lowercase clients[] entry still selects CLT-MOBILE and renders it
    const omniData = buildFixtureData({
      flows: [
        ...data.flows,
        {
          id: "FLOW-OMNI-MOBILE",
          title: "Omni Mobile Sync",
          client: "omnichannel",
          clients: ["clt-mobile"],
          flow_type: "cross_client",
          steps: [{ step: 1, action: "Sync state" }],
          body: "= Omni Mobile Sync\n\nBody.",
        },
      ],
    });
    const omniContainer = mountElement(
      withLabels(
        omniData,
        React.createElement(DesignView, {
          data: omniData,
          darkMode: true,
          initialSelectedId: "FLOW-OMNI-MOBILE",
          initialSelectedNonce: 2,
        })
      )
    );
    expect(omniContainer.querySelector<HTMLSelectElement>("#designClientSelect")?.value).toBe("CLT-MOBILE");
    expect(omniContainer.querySelector("#clientFlowsPanel")?.textContent).toContain("Omni Mobile Sync");
  });

  test("C6: clearing initialSelectedId closes route-opened drawers across all 6 views", () => {
    const data = buildFixtureData();

    // 1. MemoryView
    let c = mountElement(
      withLabels(
        data,
        React.createElement(MemoryView, {
          data,
          initialSelectedId: "MEM-DEMO-1",
          initialSelectedNonce: 1,
        })
      )
    );
    expect(c.querySelector('[aria-label="Close dialog"]')).not.toBeNull();
    expect(c.textContent).toContain("Full Operational Note");
    c = mountElement(
      withLabels(
        data,
        React.createElement(MemoryView, {
          data,
          initialSelectedId: undefined,
          initialSelectedNonce: undefined,
        })
      )
    );
    expect(c.querySelector('[aria-label="Close dialog"]')).toBeNull();

    // 2. DeltasView
    c = mountElement(
      withLabels(
        data,
        React.createElement(DeltasView, {
          data,
          initialDeltaId: "DLT-2026-001",
          initialDeltaNonce: 1,
        })
      )
    );
    expect(c.querySelector('[aria-label="Close dialog"]')).not.toBeNull();
    c = mountElement(
      withLabels(
        data,
        React.createElement(DeltasView, {
          data,
          initialDeltaId: undefined,
          initialDeltaNonce: undefined,
        })
      )
    );
    expect(c.querySelector('[aria-label="Close dialog"]')).toBeNull();

    // 3. ExplorationsView
    c = mountElement(
      withLabels(
        data,
        React.createElement(ExplorationsView, {
          data,
          initialSelectedId: "EXP-2026-001",
          initialSelectedNonce: 1,
        })
      )
    );
    expect(c.querySelector('[aria-label="Close dialog"]')).not.toBeNull();
    c = mountElement(
      withLabels(
        data,
        React.createElement(ExplorationsView, {
          data,
          initialSelectedId: undefined,
          initialSelectedNonce: undefined,
        })
      )
    );
    expect(c.querySelector('[aria-label="Close dialog"]')).toBeNull();

    // 4. BusinessView
    c = mountElement(
      withLabels(
        data,
        React.createElement(BusinessView, {
          data,
          initialSelectedId: "POL-SEC",
          initialSelectedNonce: 1,
        })
      )
    );
    expect(c.querySelector('[aria-label="Close dialog"]')).not.toBeNull();
    c = mountElement(
      withLabels(
        data,
        React.createElement(BusinessView, {
          data,
          initialSelectedId: undefined,
          initialSelectedNonce: undefined,
        })
      )
    );
    expect(c.querySelector('[aria-label="Close dialog"]')).toBeNull();

    // 5. DesignView
    c = mountElement(
      withLabels(
        data,
        React.createElement(DesignView, {
          data,
          darkMode: true,
          initialSelectedId: "FLOW-WEB",
          initialSelectedNonce: 1,
        })
      )
    );
    expect(c.querySelector('[aria-label="Close dialog"]')).not.toBeNull();
    c = mountElement(
      withLabels(
        data,
        React.createElement(DesignView, {
          data,
          darkMode: true,
          initialSelectedId: undefined,
          initialSelectedNonce: undefined,
        })
      )
    );
    expect(c.querySelector('[aria-label="Close dialog"]')).toBeNull();

    // 6. ArchitectureView
    c = mountElement(
      withLabels(
        data,
        React.createElement(ArchitectureView, {
          data,
          darkMode: true,
          initialComponentId: "CNT-ALPHA",
          initialComponentNonce: 1,
        })
      )
    );
    expect(c.querySelector("#c4InspectorDrawer")).not.toBeNull();
    c = mountElement(
      withLabels(
        data,
        React.createElement(ArchitectureView, {
          data,
          darkMode: true,
          initialComponentId: undefined,
          initialComponentNonce: undefined,
        })
      )
    );
    expect(c.querySelector("#c4InspectorDrawer")).toBeNull();
  });

  test("C7: CommandDialog trims query, clamps selectedIndex on list shrink, toggles on Cmd+K, and scrolls active item", () => {
    const items: CommandItem[] = [
      { id: "CMP-ONE", title: "One", searchText: "cmp-one one", category: "components", raw: {} },
      { id: "CMP-TWO", title: "Two", searchText: "cmp-two two", category: "components", raw: {} },
      { id: "CMP-THREE", title: "Three", searchText: "cmp-three three", category: "components", raw: {} },
    ];
    const onOpenChange = vi.fn();
    const onSelect = vi.fn();
    const scrollSpy = vi.fn();
    const origScrollIntoView = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = scrollSpy;

    try {
      const c = mountElement(
        React.createElement(CommandDialog, {
          open: true,
          onOpenChange,
          items,
          onSelect,
        })
      );

      // Move selection to index 2 (Three)
      React.act(() => {
        window.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true }));
      });
      React.act(() => {
        window.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true }));
      });
      expect(scrollSpy).toHaveBeenCalled();

      // Shrink items to 1 via SSE refresh: selectedIndex must clamp to 0 so Enter selects items[0]
      mountElement(
        React.createElement(CommandDialog, {
          open: true,
          onOpenChange,
          items: [items[0]],
          onSelect,
        })
      );
      React.act(() => {
        window.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
      });
      expect(onSelect).toHaveBeenCalledWith(items[0]);

      // Query with trailing/leading spaces must match
      mountElement(
        React.createElement(CommandDialog, {
          open: true,
          onOpenChange,
          items,
          onSelect,
        })
      );
      const input = c.querySelector<HTMLInputElement>("input")!;
      React.act(() => {
        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
        setter.call(input, "  CMP-TWO  ");
        input.dispatchEvent(new Event("input", { bubbles: true }));
      });
      expect(c.textContent).toContain("Two");
      expect(c.textContent).not.toContain("No matching documents");

      // Cmd+K while open must preventDefault and toggle closed
      onOpenChange.mockClear();
      const cmdKEvent = new KeyboardEvent("keydown", {
        key: "k",
        metaKey: true,
        bubbles: true,
        cancelable: true,
      });
      React.act(() => {
        window.dispatchEvent(cmdKEvent);
      });
      expect(cmdKEvent.defaultPrevented).toBe(true);
      expect(onOpenChange).toHaveBeenCalledWith(false);
    } finally {
      Element.prototype.scrollIntoView = origScrollIntoView;
    }
  });

  test("C8: closing Container Inspector clears inspectedComponentId so later SSE deletion does not clear Contract Inspector", () => {
    const dataV1 = buildFixtureData();
    const onClear = vi.fn();

    // 1. Open CNT-ALPHA Container Inspector via deep link
    const c = mountElement(
      withLabels(
        dataV1,
        React.createElement(ArchitectureView, {
          data: dataV1,
          darkMode: true,
          initialComponentId: "CNT-ALPHA",
          initialComponentNonce: 1,
          onClearSelectedComponent: onClear,
        })
      )
    );
    expect(c.querySelector("#c4InspectorDrawer")).not.toBeNull();

    // 2. Close Container Inspector via Close button
    const closeBtn = c.querySelector<HTMLButtonElement>('[aria-label="Close dialog"]');
    expect(closeBtn).not.toBeNull();
    React.act(() => {
      closeBtn!.click();
    });
    expect(c.querySelector("#c4InspectorDrawer")).toBeNull();

    // 3. Open CTR-API Contract Inspector
    onClear.mockClear();
    mountElement(
      withLabels(
        dataV1,
        React.createElement(ArchitectureView, {
          data: dataV1,
          darkMode: true,
          initialComponentId: "CTR-API",
          initialComponentNonce: 2,
          onClearSelectedComponent: onClear,
        })
      )
    );
    expect(c.querySelector('[aria-label="Close dialog"]')).not.toBeNull();
    expect(c.textContent).toContain("Contract Specification");

    // 4. SSE removes CNT-ALPHA while CTR-API Contract Inspector is open
    const dataV2 = buildFixtureData({
      components: dataV1.components.filter((comp) => comp.id !== "CNT-ALPHA"),
    });
    mountElement(
      withLabels(
        dataV2,
        React.createElement(ArchitectureView, {
          data: dataV2,
          darkMode: true,
          initialComponentId: "CTR-API",
          initialComponentNonce: 2,
          onClearSelectedComponent: onClear,
        })
      )
    );

    // Contract Inspector must remain open and onClear must NOT have been fired for stale CNT-ALPHA
    expect(onClear).not.toHaveBeenCalled();
    expect(c.querySelector('[aria-label="Close dialog"]')).not.toBeNull();
    expect(c.textContent).toContain("Contract Specification");
  });
});
