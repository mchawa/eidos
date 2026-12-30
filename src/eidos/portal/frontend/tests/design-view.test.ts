import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, test, vi } from "vitest";
import { FullscreenDialog } from "@/components/ui/FullscreenDialog";
import { DesignView, normalizeNamedItem } from "@/components/views/DesignView";
import {
  FlowCard,
  FlowFullscreenDialog,
  FlowStepsList,
} from "@/components/views/design/DesignFlowsSection";
import { CatalogView } from "@/components/views/CatalogView";
import { BusinessView } from "@/components/views/BusinessView";
import { DeltasView } from "@/components/views/DeltasView";
import { EntityLabelProvider } from "@/lib/presentation";
import type { SpecFlow } from "@/types";
import {
  makePortalData,
  makeSpecItem,
  mountElement,
  setSelectValue,
  unmountAllMounted,
} from "./helpers";

vi.mock("@/lib/mermaid", async () => {
  const { createMermaidMockModule } = await import("./helpers");
  return createMermaidMockModule();
});

afterEach(async () => {
  await unmountAllMounted();
  vi.restoreAllMocks();
});

describe("INV-PORTAL-LIVE-DRIFT-SSE: DesignView schema resilience", () => {
  test("INV-PORTAL-LIVE-DRIFT-SSE: renders object/string UIC states, string/object variants, and polymorphic screen slots without throwing", () => {
    const invPfx = "INV";
    const data = makePortalData({
      overview: {
        system_id: "SYS-TEST",
        system_title: "Test System",
        total_specs: 6,
        valid_specs: 6,
        invariants_count: 1,
      },
      design_systems: [
        {
          id: "DS-UBA-LAYOUTS",
          title: "UBA Layouts",
          tokens: {
            color: {
              brand: {
                primary: { $value: "#0000ff", $type: "color" },
              },
            },
          },
        },
      ],
      clients: [
        {
          id: "CLT-MTS-WPF",
          title: "MTS WPF Desktop",
          platform: "desktop",
          design_system: "DS-UBA-LAYOUTS",
          screens: ["SCR-IMPORT-DECLARATION-BROWSER"],
        },
      ],
      ui_components: [
        {
          id: "UIC-BROWSER-LAYOUT",
          title: "Browser Layout",
          design_system: "DS-UBA-LAYOUTS",
          category: "data-display",
          variants: [
            { name: "standard-browser", description: "Generic entity list browser." },
          ],
          states: [
            {
              name: "loading",
              description: "Executing async WCF query handler via MessagesHandlerProxy.",
            },
            { name: "populated", description: "Grid populated." },
          ],
          invariants: [
            {
              id: `${invPfx}-UIC-TEST-001`,
              rule: "Must page results.",
              test_binding: "tests/BrowserTests.cs::PagedQuery",
            },
          ],
        },
        {
          id: "UIC-LEGACY-BADGE",
          title: "Legacy Badge",
          design_system: "DS-UBA-LAYOUTS",
          category: "atoms",
          variants: ["compact"],
          states: ["default", "disabled"],
        },
      ],
      screens: [
        {
          id: "SCR-IMPORT-DECLARATION-BROWSER",
          title: "Import Declaration Browser",
          route: "GBF.Layouts/ImportDeclarationBrowserLayout",
          slots: {
            header: "UIC-BROWSER-LAYOUT",
            actions: ["UIC-LEGACY-BADGE", "UIC-EXPORT"],
            modal: { component: "UIC-SCANNING-FORM", mode: "modal" },
          },
          states: [
            { name: "loading", description: "Fetching declarations" },
            "ready",
          ],
        },
      ],
    });

    const html = renderToStaticMarkup(
      React.createElement(
        EntityLabelProvider,
        { data },
        React.createElement(DesignView, { data })
      )
    );

    expect(html).toContain("Loading");
    expect(html).toContain("Executing async WCF query handler via MessagesHandlerProxy.");
    expect(html).toContain("Populated");
    expect(html).toContain("Default");
    expect(html).toContain("Compact");
    expect(html).toContain("Legacy Badge, Export");
    expect(html).toContain("Component: Scanning Form, Mode: Modal");
    expect(html).not.toContain(":loading");
    expect(html).not.toContain(":populated");
    expect(html).not.toContain(":default");
    expect(html).not.toContain("UIC-LEGACY-BADGE");
    expect(html).not.toContain("UIC-SCANNING-FORM");
    expect(html).toContain('for="designClientSelect"');
    expect(html).toContain('aria-pressed="true"');
  });

  test("INV-PORTAL-DOCS-READER-AND-FLOW-FULLSCREEN: renders Full Screen flow controls, default Catalog Docs Reader, Business rules table, and Timeline Deltas without raw IDs", () => {
    const invPfx = "INV";
    const syntheticRuleId = `${invPfx}-BILLING-LEDGER-BALANCE`;
    const data = makePortalData({
      overview: {
        system_id: "SYS-ACME",
        system_title: "Acme Platform",
        total_specs: 2,
        valid_specs: 2,
        domains_count: 1,
        capabilities_count: 1,
        deltas_count: 1,
        invariants_count: 1,
      },
      specs: [
        makeSpecItem({
          id: "SYS-ACME",
          title: "Acme Platform",
          type: "product/system",
          path: "eidos/system.md",
          body: "# Acme Platform\n\n## Overview\nPlatform overview prose.",
        }),
        makeSpecItem({
          id: "DOM-BILLING",
          title: "Billing Domain",
          type: "product/domain",
          path: "eidos/domains/billing/domain.md",
          body: "# Billing Domain\n\n## Vision\nManages invoices.",
        }),
        makeSpecItem({
          id: "CAP-INVOICING",
          title: "Automated Invoicing",
          type: "product/capability",
          path: "eidos/domains/billing/capabilities/invoicing.md",
          frontmatter: {
            domain: "DOM-BILLING",
            technical: {
              invariants: [
                {
                  id: syntheticRuleId,
                  rule: "Every ledger entry must balance debits and credits.",
                  test_binding: "tests/test_billing.py::test_balance",
                },
              ],
            },
          },
          body: "# Automated Invoicing\n\n## Intent\nGenerates monthly invoices.",
        }),
      ],
      domains: [
        {
          id: "DOM-BILLING",
          title: "Billing Domain",
          mission: "Manages invoices cleanly.",
          classification: "core",
        },
      ],
      capabilities: [
        {
          id: "CAP-INVOICING",
          title: "Automated Invoicing",
          domain: "DOM-BILLING",
          summary: "Generates monthly customer invoices.",
          status: "active",
        },
      ],
      invariants: [
        {
          id: syntheticRuleId,
          rule: "Every ledger entry must balance debits and credits.",
          category: "reliability",
          severity: "blocking",
          source_type: "capability",
          source_title: "Automated Invoicing",
          test_binding: "tests/test_billing.py::test_balance",
        },
      ],
      deltas: {
        proposed: [
          {
            id: "DLT-2026-010",
            title: "Add Invoice PDF Export",
            status: "proposed",
            kind: "feature",
            motivation: "Allow customers to download invoices.",
            mutations: [{ operation: "update", target: "CAP-INVOICING" }],
          },
        ],
      },
      design_systems: [{ id: "DS-ACME", title: "Acme Design System", tokens: {} }],
      clients: [
        {
          id: "CLT-WEB",
          title: "Customer Web App",
          platform: "web",
          design_system: "DS-ACME",
          screens: [],
        },
      ],
      flows: [
        {
          id: "FLOW-CHECKOUT",
          title: "Checkout Journey",
          client: "CLT-WEB",
          flow_type: "single_client",
          trigger: "user_action",
          steps: [{ step: 1, title: "Confirm Cart", action: "User reviews items" }],
          mermaid: "flowchart LR\n  Cart --> Pay",
        },
        {
          id: "FLOW-OMNI-SYNC",
          title: "Cross-Client Sync",
          flow_type: "cross_client",
          steps: [{ step: 1, title: "Sync State", action: "Broadcast change" }],
          mermaid: "sequenceDiagram\n  Web->>Mobile: Sync",
        },
      ],
    });

    const designHtml = renderToStaticMarkup(
      React.createElement(EntityLabelProvider, { data }, React.createElement(DesignView, { data }))
    );
    expect(designHtml).toContain('data-flow-fullscreen="FLOW-CHECKOUT"');
    expect(designHtml).toContain('data-flow-fullscreen="FLOW-OMNI-SYNC"');
    expect(designHtml).toContain('id="flowFullscreenDialog"');
    expect(designHtml).toContain("Full Screen");
    expect(designHtml).toContain('aria-label="Expand diagram to full screen"');

    const catalogHtml = renderToStaticMarkup(
      React.createElement(EntityLabelProvider, { data }, React.createElement(CatalogView, { data }))
    );
    expect(catalogHtml).toContain('id="catalogDocsReader"');
    expect(catalogHtml).toContain("Docs Reader");
    expect(catalogHtml).toContain("Next");
    expect(catalogHtml).toContain("Billing Domain");

    const capReaderHtml = renderToStaticMarkup(
      React.createElement(
        EntityLabelProvider,
        { data },
        React.createElement(CatalogView, { data, focusSpecId: "CAP-INVOICING" })
      )
    );
    expect(capReaderHtml).toContain('id="spec-verified-rules"');
    expect(capReaderHtml).toContain("Every ledger entry must balance debits and credits.");
    expect(capReaderHtml).toContain("Test Verified");
    expect(capReaderHtml).not.toContain(syntheticRuleId);

    const businessHtml = renderToStaticMarkup(
      React.createElement(EntityLabelProvider, { data }, React.createElement(BusinessView, { data }))
    );
    expect(businessHtml).toContain('id="businessRulesTable"');
    expect(businessHtml).toContain("Every ledger entry must balance debits and credits.");
    expect(businessHtml).not.toContain(syntheticRuleId);

    const deltasHtml = renderToStaticMarkup(
      React.createElement(EntityLabelProvider, { data }, React.createElement(DeltasView, { data }))
    );
    expect(deltasHtml).toContain("Add Invoice PDF Export");
    expect(deltasHtml).toContain("Allow customers to download invoices.");
  });

  test("INV-PORTAL-DOCS-READER-AND-FLOW-FULLSCREEN: clicking Full Screen on a flow opens #flowFullscreenDialog with toggleable Steps and closes cleanly", async () => {
    const data = makePortalData({
      overview: {
        system_id: "SYS-ACME",
        system_title: "Acme Platform",
        total_specs: 1,
        valid_specs: 1,
      },
      design_systems: [{ id: "DS-ACME", title: "Acme Design System", tokens: {} }],
      clients: [
        {
          id: "CLT-WEB",
          title: "Customer Web App",
          platform: "web",
          design_system: "DS-ACME",
          screens: [],
        },
      ],
      flows: [
        {
          id: "FLOW-CHECKOUT",
          title: "Checkout Journey",
          client: "CLT-WEB",
          flow_type: "single_client",
          trigger: "user_action",
          steps: [{ step: 1, title: "Confirm Cart", action: "Review order items" }],
          mermaid: "flowchart LR\n  Cart --> Pay",
        },
      ],
    });

    const { container } = await mountElement(
      React.createElement(EntityLabelProvider, { data }, React.createElement(DesignView, { data }))
    );

    const expandBtn = container.querySelector<HTMLButtonElement>(
      'button[data-flow-fullscreen="FLOW-CHECKOUT"]'
    );
    expect(expandBtn).not.toBeNull();

    await React.act(async () => {
      expandBtn!.click();
    });

    const dialog = container.querySelector<HTMLDialogElement>("#flowFullscreenDialog");
    expect(dialog).not.toBeNull();
    expect(dialog!.hasAttribute("open")).toBe(true);
    expect(dialog!.textContent).toContain("Checkout Journey");
    expect(dialog!.textContent).toContain("Confirm Cart");

    const closeBtn = dialog!.querySelector<HTMLButtonElement>('button[aria-label="Exit full screen flow"]');
    expect(closeBtn).not.toBeNull();
    await React.act(async () => {
      closeBtn!.click();
    });
    expect(dialog!.hasAttribute("open")).toBe(false);
  });

  test("handles W3C DTCG object/alpha $value tokens, dynamic spacing width, normalizeNamedItem, and activeClient/activeScreen sync", async () => {
    expect(normalizeNamedItem("compact")).toEqual({ name: "compact" });
    expect(normalizeNamedItem({ name: "loading", description: "Fetching rows" })).toEqual({
      name: "loading",
      description: "Fetching rows",
    });

    const data = makePortalData({
      design_systems: [
        {
          id: "DS-DTCG",
          title: "DTCG Design System",
          status: "active",
          brand_name: "DTCG",
          tokens: {
            color: {
              brand: {
                primary: { $value: { colorSpace: "srgb", components: [0.2, 0.4, 0.8] }, $description: "Brand blue" },
                translucent: {
                  $value: { colorSpace: "srgb", components: [1, 0, 0], hex: "#ff0000", alpha: 0.5 },
                  $type: "color",
                },
                accent: { $value: { hex: "#0f0", alpha: 0.25 }, $type: "color" },
                p3: { $value: { colorSpace: "display-p3", components: [1, 0.2, 0.1], alpha: 0.5 }, $type: "color" },
              },
            },
            spacing: {
              sm: { $value: { value: 12, unit: "px" } },
              md: { $value: { value: 16, unit: "px" }, $type: "dimension" },
            },
            border: {
              radius: { md: { $value: { value: 10, unit: "px" } } },
            },
            typography: {
              font_family: {
                sans: { $value: ["Inter", "sans-serif"] },
                mono: { $value: ["JetBrains Mono", "monospace"] },
              },
            },
          },
          body: "# DTCG",
        },
      ],
      clients: [
        { id: "CLT-WEB", title: "Web App", platform: "web", design_system: "DS-DTCG", screens: [] },
      ],
      screens: [
        { id: "SCR-HOME", title: "Home", client: "CLT-WEB", route: "/", states: ["idle"], body: "# Home" },
      ],
    });

    const html = renderToStaticMarkup(
      React.createElement(EntityLabelProvider, { data }, React.createElement(DesignView, { data })),
    );
    expect(html).toContain("#3366cc");
    expect(html).toContain("12px");
    expect(html).toContain("width:42px");
    expect(html).not.toContain(">8px<");
    expect(html).toContain("Inter, sans-serif");
    expect(html).toContain("rgba(255, 0, 0, 0.5)");
    expect(html).toContain("rgba(0, 255, 0, 0.25)");
    expect(html).toContain("color(display-p3 1 0.2 0.1 / 0.5)");
    expect(html).toContain("16px");
    expect(html).not.toContain('{"value":16,"unit":"px"}');
    expect(html).toContain("background-color:rgba(255, 0, 0, 0.5)");
    expect(html).toContain("background-color:color(display-p3 1 0.2 0.1 / 0.5)");

    // Mount with empty clients/screens first, then live-update with populated client & screen
    const emptyData = makePortalData({ design_systems: data.design_systems });
    const { container, rerender } = await mountElement(
      React.createElement(EntityLabelProvider, { data: emptyData }, React.createElement(DesignView, { data: emptyData })),
    );
    await rerender(
      React.createElement(EntityLabelProvider, { data }, React.createElement(DesignView, { data })),
    );
    expect(container.querySelector<HTMLSelectElement>("#designClientSelect")?.value).toBe("CLT-WEB");
    const pressedPills = Array.from(container.querySelectorAll('button[aria-pressed="true"]'));
    expect(pressedPills.some((btn) => btn.textContent?.includes("Home"))).toBe(true);
  });

  test("filters client screens to activeClient.id when activeClient.screens is empty and switches active client on FLOW-* deep links (C5)", async () => {
    const data = makePortalData({
      design_systems: [{ id: "DS-ACME", title: "Acme DS", tokens: {} }],
      clients: [
        { id: "CLT-WEB", title: "Web Portal Client", platform: "web", design_system: "DS-ACME", screens: [] },
        { id: "CLT-MOBILE", title: "Mobile Client", platform: "ios", design_system: "DS-ACME", screens: [] },
      ],
      screens: [
        { id: "SCR-DASHBOARD", title: "Billing Dashboard", client: "CLT-WEB", route: "/dashboard" },
      ],
      flows: [
        {
          id: "FLOW-WEB",
          title: "Web Checkout",
          client: "CLT-WEB",
          flow_type: "user_journey",
          steps: [{ step: 1, action: "Click checkout" }],
          body: "# Web Checkout\n\nWeb checkout flow body.",
        },
        {
          id: "FLOW-MOBILE",
          title: "Mobile Tap",
          client: "CLT-MOBILE",
          flow_type: "user_journey",
          steps: [{ step: 1, action: "Tap pay" }],
          body: "# Mobile Tap\n\nMobile tap flow body.",
        },
      ],
    });

    const { container, rerender } = await mountElement(
      React.createElement(EntityLabelProvider, { data }, React.createElement(DesignView, { data })),
    );
    const clientSelect = container.querySelector<HTMLSelectElement>("#designClientSelect")!;
    expect(clientSelect).not.toBeNull();
    const details = () => container.querySelector("#activeClientDetails")!.textContent || "";
    expect(details()).toContain("Supported Screens (1)");
    expect(details()).toContain("Billing Dashboard");

    await React.act(async () => {
      setSelectValue(clientSelect, "CLT-MOBILE");
    });
    expect(details()).toContain("Supported Screens (0)");
    expect(details()).not.toContain("Billing Dashboard");

    // Deep-link to FLOW-MOBILE switches active client to CLT-MOBILE and shows Mobile Tap in #clientFlowsPanel
    await rerender(
      React.createElement(
        EntityLabelProvider,
        { data },
        React.createElement(DesignView, {
          data,
          darkMode: true,
          initialSelectedId: "FLOW-MOBILE",
          initialSelectedNonce: 1,
        }),
      ),
    );
    const flowSelect = container.querySelector<HTMLSelectElement>("#designClientSelect")!;
    expect(flowSelect.value).toBe("CLT-MOBILE");
    expect(container.querySelector("#clientFlowsPanel")?.textContent).toContain("Mobile Tap");
    expect(container.querySelector("#clientFlowsPanel")?.textContent).not.toContain("Web Checkout");

    await React.act(async () => {
      setSelectValue(flowSelect, "CLT-WEB");
    });
    expect(container.querySelector("#clientFlowsPanel")?.textContent).toContain("Web Checkout");
    expect(container.querySelector("#clientFlowsPanel")?.textContent).not.toContain("Mobile Tap");

    // Omnichannel flow with lowercase clients[] entry selects CLT-MOBILE and renders it
    const omniData = makePortalData({
      ...data,
      flows: [
        ...data.flows,
        {
          id: "FLOW-OMNI-MOBILE",
          title: "Omni Mobile Sync",
          client: "omnichannel",
          clients: ["clt-mobile"],
          flow_type: "cross_client",
          steps: [{ step: 1, action: "Sync state" }],
          body: "# Omni Mobile Sync\n\nBody.",
        },
      ],
    });
    await rerender(
      React.createElement(
        EntityLabelProvider,
        { data: omniData },
        React.createElement(DesignView, {
          data: omniData,
          darkMode: true,
          initialSelectedId: "FLOW-OMNI-MOBILE",
          initialSelectedNonce: 2,
        }),
      ),
    );
    expect(container.querySelector<HTMLSelectElement>("#designClientSelect")?.value).toBe("CLT-MOBILE");
    expect(container.querySelector("#clientFlowsPanel")?.textContent).toContain("Omni Mobile Sync");
  });

  test("PORTAL-6 & F7: FlowStepsList/FlowCard/FlowFullscreenDialog survive malformed step objects and UI cards reject placeholder test_bindings", async () => {
    const malformedFlow = {
      id: "FLOW-BAD",
      title: "Malformed Checkout Flow",
      status: "draft",
      flow_type: "client_internal",
      client: null,
      clients: [],
      capabilities: [],
      description: { unexpected: "object" } as unknown as string,
      steps: [
        {
          step: { nested: 1 } as unknown as number,
          title: { bad: true } as unknown as string,
          action: "Click Pay",
          outcome: { obj: 2 } as unknown as string,
        },
      ],
      mermaid: "",
    } as SpecFlow;

    const { container } = await mountElement(
      React.createElement(
        "div",
        null,
        React.createElement(FlowStepsList, { steps: malformedFlow.steps!, variant: "card" }),
        React.createElement(FlowStepsList, { steps: malformedFlow.steps!, variant: "ordered" }),
        React.createElement(FlowCard, {
          flow: malformedFlow,
          badgeLabel: "Flow",
          stepsHeading: "Steps",
          diagramHeading: "Diagram",
          diagramIdPrefix: "flow",
          minHeight: "200px",
          expandedHeight: "400px",
          onOpenFullscreen: () => {},
        }),
        React.createElement(FlowFullscreenDialog, {
          fullscreenFlow: malformedFlow,
          showFullscreenSteps: true,
          onToggleSteps: () => {},
          onClose: () => {},
          onReadSpec: () => {},
        }),
      ),
    );
    expect(container.textContent).toContain("Click Pay");
    expect(container.textContent).toContain("Malformed Checkout Flow");

    // F7: DesignView UI component cards reject TBD / none / N/A and check all invariants
    const invPfx = "INV";
    const designData = makePortalData({
      design_systems: [{ id: "DS-ACME", title: "Acme Design System", tokens: {} }],
      ui_components: [
        {
          id: "UIC-BTN-REAL",
          title: "Verified Button",
          design_system: "DS-ACME",
          category: "action",
          invariants: [{ id: `${invPfx}-UIC-REAL`, rule: "Real UI binding.", test_binding: "tests/test_ui.py::test_btn" }],
        },
        {
          id: "UIC-BTN-SECOND-REAL",
          title: "Multi-Rule Button",
          design_system: "DS-ACME",
          category: "action",
          invariants: [
            { id: `${invPfx}-UIC-TBD-FIRST`, rule: "Placeholder first.", test_binding: "TBD" },
            { id: `${invPfx}-UIC-REAL-SECOND`, rule: "Real second binding.", test_binding: "tests/test_ui.py::test_focus" },
          ],
        },
        {
          id: "UIC-BTN-TBD",
          title: "Pending Button",
          design_system: "DS-ACME",
          category: "action",
          invariants: [{ id: `${invPfx}-UIC-TBD`, rule: "Placeholder TBD.", test_binding: "TBD" }],
        },
        {
          id: "UIC-BTN-NONE",
          title: "Unbound Button",
          design_system: "DS-ACME",
          category: "action",
          invariants: [
            { id: `${invPfx}-UIC-NONE`, rule: "Placeholder none.", test_binding: "none" },
            { id: `${invPfx}-UIC-NA`, rule: "Placeholder N/A.", test_binding: "N/A" },
          ],
        },
      ],
    });
    const { container: cDesign } = await mountElement(
      React.createElement(EntityLabelProvider, { data: designData }, React.createElement(DesignView, { data: designData })),
    );
    expect(cDesign.textContent).toContain("Verified Button");
    expect(cDesign.textContent).toContain("Multi-Rule Button");
    expect(cDesign.textContent).toContain("Pending Button");
    expect(cDesign.textContent).toContain("Unbound Button");
    expect((cDesign.textContent || "").match(/Test Verified/g)?.length).toBe(2);
  });

  test("INV-PORTAL-UNIFIED-STAGE-DRAWER-AND-SELECTION: FullscreenDialog sets closedby='any', toggles open state, light-dismisses only when press and release are outside, and handles Escape", async () => {
    let closedCount = 0;
    const { container } = await mountElement(
      React.createElement(
        FullscreenDialog,
        {
          id: "testFullscreenDlg",
          open: true,
          onClose: () => {
            closedCount += 1;
          },
          title: "Interactive Flow Stage",
        },
        React.createElement("div", null, "Dialog Body"),
      ),
    );
    const dlg = container.querySelector<HTMLDialogElement>("#testFullscreenDlg")!;
    expect(dlg).not.toBeNull();
    expect(dlg.getAttribute("closedby")).toBe("any");
    expect(dlg.hasAttribute("open")).toBe(true);
    expect(dlg.textContent).toContain("Interactive Flow Stage");
    const headingEl = dlg.querySelector("h2")!;
    expect(headingEl).not.toBeNull();
    expect(dlg.querySelector("h1")).toBeNull();
    expect(headingEl.textContent).toBe("Interactive Flow Stage");
    expect(dlg.getAttribute("aria-labelledby")).toBe(headingEl.id);

    dlg.getBoundingClientRect = () =>
      ({ left: 100, right: 500, top: 100, bottom: 400, width: 400, height: 300 }) as DOMRect;

    // Press inside, release outside -> must NOT dismiss
    await React.act(async () => {
      dlg.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true, clientX: 200, clientY: 200 }));
      dlg.dispatchEvent(new MouseEvent("pointerup", { bubbles: true, clientX: 20, clientY: 20 }));
    });
    expect(closedCount).toBe(0);

    // Press outside AND release outside -> light-dismisses
    await React.act(async () => {
      dlg.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true, clientX: 20, clientY: 20 }));
      dlg.dispatchEvent(new MouseEvent("pointerup", { bubbles: true, clientX: 25, clientY: 25 }));
    });
    expect(closedCount).toBe(1);

    // Escape keydown fallback invokes onClose and stops propagation
    let bubbledEscape = false;
    const onBodyKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") bubbledEscape = true;
    };
    document.body.addEventListener("keydown", onBodyKeyDown);
    try {
      await React.act(async () => {
        dlg.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
      });
      expect(closedCount).toBe(2);
      expect(bubbledEscape).toBe(false);
    } finally {
      document.body.removeEventListener("keydown", onBodyKeyDown);
    }
  });
});

