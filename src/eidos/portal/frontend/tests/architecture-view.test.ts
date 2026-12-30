// @vitest-environment jsdom
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, test, vi } from "vitest";
import { MarkdownRenderer } from "@/components/ui/MarkdownRenderer";
import { DrawerSpecDocumentSection, OpenInReaderButton } from "@/components/ui/SpecDrawerParts";
import { ArchitectureView } from "@/components/views/ArchitectureView";
import {
  applyBlastRadiusSvgHighlight,
  buildHighlightOptions,
  computeBlastRadiusReport,
} from "@/components/views/architecture/c4NodeResolver";
import { applySvgNaturalSizing, getSvgNaturalDimensions } from "@/lib/mermaidStage";
import {
  EntityLabelProvider,
  buildEntityLabelIndex,
  resolvePrecomputedTitle,
} from "@/lib/presentation";
import { SPEC_NAV_EVENT, requestSpecNavigation, type SpecNavDetail } from "@/lib/specNav";
import type { PortalData } from "@/types";
import {
  RAW_ENTITY_ID_RE,
  flushUi,
  makePortalData,
  makeSpecItem,
  mountElement,
  setSelectValue,
  unmountAllMounted,
  waitUi,
} from "./helpers";

let customRenderMermaidSvg:
  | ((id: string, rawCode: string, dark: boolean) => Promise<{ svg: string }> | { svg: string })
  | null = null;

vi.mock("@/lib/mermaid", async () => {
  const { createMermaidMockModule, DEFAULT_MOCK_MERMAID_SVG } = await import("./helpers");
  return createMermaidMockModule({
    configuredSvg: '<svg viewBox="0 0 200 100"><g class="node"></g></svg>',
    renderSvg: (id, rawCode, dark) => {
      if (customRenderMermaidSvg) {
        return customRenderMermaidSvg(id, rawCode, dark);
      }
      if (rawCode.includes("INVALID_SYNTAX")) {
        throw new Error("Syntax error in CMP-PAYMENT-ROUTER diagram");
      }
      return { svg: DEFAULT_MOCK_MERMAID_SVG };
    },
  });
});

function buildPortalFixture(): PortalData {
  return makePortalData({
    overview: {
      system_id: "SYS-ACME-001",
      system_title: "Acme Commerce Platform",
      total_specs: 4,
      valid_specs: 4,
      domains_count: 1,
      capabilities_count: 1,
      components_count: 1,
    },
    specs: [
      makeSpecItem({
        id: "CNT-CHECKOUT-API",
        title: "Checkout Service",
        type: "tech/container",
        path: "eidos/architecture/containers/checkout.md",
        frontmatter: { id: "CNT-CHECKOUT-API", status: "active" },
        body: "## Container Boundary\nHandles resilient checkout orchestration across regions.",
      }),
      makeSpecItem({
        id: "CMP-PAYMENT-ROUTER",
        title: "Payment Router",
        type: "tech/component",
        path: "eidos/architecture/components/payment-router.md",
        frontmatter: { id: "CMP-PAYMENT-ROUTER", container: "CNT-CHECKOUT-API", status: "active" },
        body: "## Routing Rules\nRoutes payment intents to active acquiring gateways with failover.",
      }),
    ],
    components: [
      {
        id: "CNT-CHECKOUT-API",
        title: "Checkout Service",
        container_type: "service",
        runtime: "Python 3.12",
        tier: "tier_service",
        tier_name: "Service Layer",
        source_path: "src/checkout/",
        responsibility: "Orchestrates shopping cart finalization and payment capture.",
        description: "## Container Boundary\nHandles resilient checkout orchestration across regions.",
        internal_components: [
          {
            id: "CMP-PAYMENT-ROUTER",
            title: "Payment Router",
            responsibility: "Routes payment intents to active acquiring gateways.",
            description:
              "## Routing Rules\nRoutes payment intents to active acquiring gateways with failover.",
            source_path: "src/checkout/router.py",
          },
          {
            id: "CMP-LEDGER-SYNC",
            title: "Ledger Synchronizer",
            responsibility: "Writes immutable accounting journal entries.",
            description: "## Accounting Journal\nAppends double-entry ledger records atomically.",
            source_path: "src/checkout/ledger.py",
          },
        ],
        dependencies: { internal_containers: [], external_services: [] },
        contracts: { provides: ["CTR-CHECKOUT-HTTP"], consumes: [] },
        invariants: [],
        decisions: [],
      },
    ],
    contracts: [
      {
        id: "CTR-CHECKOUT-HTTP",
        title: "Checkout HTTP Interface",
        protocol: "rest_http",
        container: "CNT-CHECKOUT-API",
        specification_file: "",
        description: "## Endpoint Contract\nPOST /v1/checkouts creates an idempotent session.",
      },
    ],
    diagrams: {
      c4_context: "graph TD\nSYS[Acme Commerce Platform]",
      c4_containers: "graph TD\nCNT_CHECKOUT_API[Checkout Service]",
      c4_components: {
        "CNT-CHECKOUT-API": "graph TD\nmod_CMP_PAYMENT_ROUTER[Payment Router]",
      },
    },
  });
}

afterEach(async () => {
  customRenderMermaidSvg = null;
  await unmountAllMounted();
  document.body.style.overflow = "";
  vi.restoreAllMocks();
});

describe("INV-PORTAL-INSPECTOR-FULL-SPEC-READING: uncramped inspector prose & reader escalation", () => {
  test("MarkdownRenderer honors measure='prose' (default) vs measure='full'", () => {
    const proseHtml = renderToStaticMarkup(
      React.createElement(MarkdownRenderer, { content: "## Heading\nProse body." })
    );
    expect(proseHtml).toContain("max-w-4xl");
    expect(proseHtml).toContain("xl:max-w-5xl");

    const fullHtml = renderToStaticMarkup(
      React.createElement(MarkdownRenderer, {
        measure: "full",
        content: "## Heading\nFull width prose body.",
      })
    );
    expect(fullHtml).not.toContain("max-w-4xl");
    expect(fullHtml).toContain('class="transition-all duration-200 w-full"');
  });

  test("requestSpecNavigation dispatches optional mode='reader' while preserving default callers", () => {
    const events: SpecNavDetail[] = [];
    const listener = (ev: Event) => events.push((ev as CustomEvent<SpecNavDetail>).detail);
    window.addEventListener(SPEC_NAV_EVENT, listener);
    try {
      requestSpecNavigation("CNT-CHECKOUT-API");
      requestSpecNavigation("CMP-PAYMENT-ROUTER", { mode: "reader" });
    } finally {
      window.removeEventListener(SPEC_NAV_EVENT, listener);
    }
    expect(events).toEqual([
      { target: "CNT-CHECKOUT-API" },
      { target: "CMP-PAYMENT-ROUTER", mode: "reader" },
    ]);
  });

  test("#c4InspectorDrawer renders uncramped container & focused component Full Specification and dispatches mode='reader'", async () => {
    const data = buildPortalFixture();
    const labelIndex = buildEntityLabelIndex(data);

    const navEvents: SpecNavDetail[] = [];
    const onNav = (ev: Event) => navEvents.push((ev as CustomEvent<SpecNavDetail>).detail);
    window.addEventListener(SPEC_NAV_EVENT, onNav);

    try {
      await mountElement(
        React.createElement(
          EntityLabelProvider,
          { value: labelIndex },
          React.createElement(ArchitectureView, {
            data,
            initialComponentId: "CMP-PAYMENT-ROUTER",
            initialComponentNonce: 1,
          })
        )
      );
      await flushUi();

      const drawer = document.getElementById("c4InspectorDrawer");
      expect(drawer).not.toBeNull();
      // Must never contain the cramped nested scroll trap
      expect(drawer!.innerHTML).not.toContain("max-h-[360px]");

      // Prominent focused component Full Specification section renders near the top
      const focusedSection = drawer!.querySelector('[data-focused-component-section="true"]');
      expect(focusedSection).not.toBeNull();
      expect(focusedSection!.textContent).toContain("Payment Router");
      expect(focusedSection!.textContent).toContain("Full Specification");
      expect(focusedSection!.textContent).toContain("Open in Full Reader");
      // Uses measure="full" (no max-w-4xl cap inside inspector)
      expect(focusedSection!.innerHTML).not.toContain("max-w-4xl");
      // Zero raw entity ID slugs in visible drawer text (INV-PORTAL-HUMAN-READABLE-UI)
      expect(RAW_ENTITY_ID_RE.test(drawer!.textContent || "")).toBe(false);

      // Clicking "Open in Full Reader" on the focused CMP-* dispatches mode: "reader"
      const focusedReaderBtn = Array.from(focusedSection!.querySelectorAll("button")).find((b) =>
        b.textContent?.includes("Open in Full Reader")
      );
      expect(focusedReaderBtn).toBeDefined();
      await React.act(async () => {
        focusedReaderBtn!.click();
      });

      expect(navEvents).toContainEqual({ target: "CMP-PAYMENT-ROUTER", mode: "reader" });
    } finally {
      window.removeEventListener(SPEC_NAV_EVENT, onNav);
    }
  });

  test("INV-PORTAL-DOCUMENT-MERMAID-RENDERING: #c4InspectorDrawer renders embedded [mermaid] blocks without leaking raw IDs and stays SSR-safe", async () => {
    const ssrHtml = renderToStaticMarkup(
      React.createElement(MarkdownRenderer, {
        specId: "CMP-PAYMENT-ROUTER",
        content: [
          "## Payment Flow",
          "",
          "### Gateway Failover",
          "",
          "```mermaid",
          "flowchart LR",
          "  Cart --> Gateway",
          "```",
          "",
        ].join("\n"),
      })
    );
    expect(ssrHtml).toContain("Loading document");

    const data = buildPortalFixture();
    data.components[0].internal_components![0].description = [
      "## Routing Rules",
      "Routes payment intents to active acquiring gateways with failover.",
      "",
      "### Gateway Failover",
      "",
      "```mermaid",
      "flowchart LR",
      "  Cart --> Gateway",
      "```",
      "",
      "### Broken Preview",
      "",
      "```mermaid",
      "INVALID_SYNTAX",
      "```",
      "",
    ].join("\n");
    const labelIndex = buildEntityLabelIndex(data);

    await mountElement(
      React.createElement(
        EntityLabelProvider,
        { value: labelIndex },
        React.createElement(ArchitectureView, {
          data,
          initialComponentId: "CMP-PAYMENT-ROUTER",
          initialComponentNonce: 2,
        })
      )
    );
    await flushUi();

    const drawer = document.getElementById("c4InspectorDrawer");
    expect(drawer).not.toBeNull();
    expect(drawer!.textContent).toContain("Gateway Failover");
    const figures = drawer!.querySelectorAll('[data-document-mermaid="true"]');
    expect(figures).toHaveLength(2);
    expect(figures[0].querySelector('svg[data-mock-mermaid="true"]')).not.toBeNull();
    // Invalid diagram renders single clean alert without leaking raw error text or Eidos IDs
    const alerts = drawer!.querySelectorAll('[data-document-mermaid="true"] [role="alert"]');
    expect(alerts).toHaveLength(1);
    expect(alerts[0].textContent).toContain("Unable to render diagram.");
    expect(RAW_ENTITY_ID_RE.test(drawer!.textContent || "")).toBe(false);
  });

  test("INV-PORTAL-ARCHITECTURE-VIEW-MODULARITY: pure c4NodeResolver helpers compute k-hop blast radius, build highlight options, and highlight SVG nodes", () => {
    const data = buildPortalFixture();
    const report = computeBlastRadiusReport("CNT-CHECKOUT-API", [
      { source: "CNT-WEB", target: "CNT-CHECKOUT-API", type: "depends_on" },
      { source: "CNT-EDGE", target: "CNT-WEB", type: "depends_on" },
      { source: "CNT-CHECKOUT-API", target: "CNT-PAYMENTS", type: "depends_on" },
      { source: "CNT-PAYMENTS", target: "CNT-LEDGER", type: "depends_on" },
    ]);
    expect(report).not.toBeNull();
    expect(report!.upstream1).toEqual(["CNT-WEB"]);
    expect(report!.upstream2).toEqual(["CNT-EDGE"]);
    expect(report!.downstream1).toEqual(["CNT-PAYMENTS"]);
    expect(report!.downstream2).toEqual(["CNT-LEDGER"]);
    expect(computeBlastRadiusReport("", [])).toBeNull();

    const options = buildHighlightOptions(
      ["CNT_CHECKOUT_API", "CUSTOM_NODE"],
      'graph TD\nCNT_CHECKOUT_API["Checkout Service"]\nCUSTOM_NODE["Custom Gateway"]',
      data
    );
    expect(options.map((o) => o.label)).toEqual(["Checkout Service", "Custom Gateway"]);

    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.innerHTML = [
      '<g class="node" id="flowchart-CNT_CHECKOUT_API-1"><rect /></g>',
      '<g class="node" id="flowchart-CNT_WEB-2"><rect /></g>',
      '<g class="node" id="flowchart-CNT_EDGE-3"><rect /></g>',
      '<g class="node" id="flowchart-CNT_UNRELATED-4"><rect /></g>',
    ].join("");
    applyBlastRadiusSvgHighlight(svg, report!, {
      edges: [],
      nodeIds: new Set(["CNT_CHECKOUT_API", "CNT_WEB", "CNT_EDGE", "CNT_UNRELATED"]),
    });
    expect(svg.querySelector("#flowchart-CNT_CHECKOUT_API-1")?.getAttribute("data-blast-hop")).toBe("target");
    expect(svg.querySelector("#flowchart-CNT_WEB-2")?.getAttribute("data-blast-hop")).toBe("1-hop");
    expect(svg.querySelector("#flowchart-CNT_EDGE-3")?.getAttribute("data-blast-hop")).toBe("2-hop");
    expect(svg.querySelector("#flowchart-CNT_UNRELATED-4")?.getAttribute("data-blast-hop")).toBe("dimmed");
  });

  test("INV-PORTAL-UNIFIED-STAGE-DRAWER-AND-SELECTION: getSvgNaturalDimensions and ArchitectureView guard throwing getBBox() without crashing", async () => {
    const svgViewBox = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svgViewBox.setAttribute("viewBox", "0 0 640 360");
    expect(applySvgNaturalSizing(svgViewBox, null, { setMinDimensions: true })).toEqual({
      width: 640,
      height: 360,
    });
    expect(svgViewBox.style.minWidth).toBe("640px");

    const svgThrowing = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    Object.defineProperty(svgThrowing, "getBBox", {
      value: () => {
        throw new Error("NS_ERROR_FAILURE: hidden SVG");
      },
    });
    expect(getSvgNaturalDimensions(svgThrowing)).toEqual({ width: 0, height: 0 });
    expect(getSvgNaturalDimensions(svgThrowing, { width: 800, height: 300 })).toEqual({
      width: 800,
      height: 300,
    });

    customRenderMermaidSvg = () => ({
      svg: '<svg data-no-viewbox="true"><g id="flowchart-CNT_CHECKOUT_API-0" class="node"><text>Checkout Service</text></g></svg>',
    });

    const origGetBBox = (SVGElement.prototype as unknown as { getBBox?: () => DOMRect }).getBBox;
    (SVGElement.prototype as unknown as { getBBox: () => DOMRect }).getBBox = () => {
      throw new Error("jsdom getBBox unsupported");
    };
    try {
      const fixture = buildPortalFixture();
      await mountElement(
        React.createElement(
          EntityLabelProvider,
          { data: fixture },
          React.createElement(ArchitectureView, { data: fixture }),
        ),
      );
      await waitUi(30);
      const fullPageBtn = document.getElementById("btnC4FullPage")!;
      expect(fullPageBtn).not.toBeNull();
      await React.act(async () => {
        fullPageBtn.click();
      });
      await waitUi(30);
      expect(document.getElementById("c4DiagramStage")?.getAttribute("role")).toBe("dialog");
    } finally {
      if (origGetBBox) {
        (SVGElement.prototype as unknown as { getBBox: () => DOMRect }).getBBox = origGetBBox;
      } else {
        delete (SVGElement.prototype as unknown as { getBBox?: () => DOMRect }).getBBox;
      }
    }
  });

  test("INV-PORTAL-UNIFIED-STAGE-DRAWER-AND-SELECTION: SpecDrawerParts and ArchitectureView suppress duplicate leading H1 titles across component, container, and contract drawers", async () => {
    const fixture = buildPortalFixture();
    fixture.components[0].description =
      "# Container: Checkout Service\n\n## Architectural Boundary\nProcesses checkouts.\n";
    fixture.components[0].internal_components[0].description =
      "# Component: Payment Router\n\n## Responsibility\nRoutes payment intents.\n";
    fixture.contracts[0].description =
      "# Contract: Checkout HTTP Interface\n\n## Endpoints\nPOST /v1/checkouts.\n";
    const labelIndex = buildEntityLabelIndex(fixture);
    const navEvents: SpecNavDetail[] = [];
    const onNav = (ev: Event) => navEvents.push((ev as CustomEvent<SpecNavDetail>).detail);
    window.addEventListener(SPEC_NAV_EVENT, onNav);

    try {
      const { rerender } = await mountElement(
        React.createElement(
          EntityLabelProvider,
          { data: fixture },
          React.createElement(ArchitectureView, {
            data: fixture,
            initialComponentId: "CMP-PAYMENT-ROUTER",
            initialComponentNonce: 1,
          }),
        ),
      );
      await waitUi(40);

      const drawer = document.getElementById("c4InspectorDrawer")!;
      expect(drawer).not.toBeNull();
      expect(drawer.querySelectorAll(".md-body").length).toBeGreaterThan(0);
      expect(drawer.querySelectorAll(".md-body:not(.md-hide-leading-h1) > h1")).toHaveLength(0);
      expect(drawer.querySelectorAll(".md-body.md-hide-leading-h1 > h1:first-child").length).toBeGreaterThan(0);
      expect(drawer.textContent).toContain("Routes payment intents.");
      expect(drawer.textContent).toContain("Processes checkouts.");

      await rerender(
        React.createElement(
          EntityLabelProvider,
          { data: fixture },
          React.createElement(ArchitectureView, {
            data: fixture,
            initialComponentId: "CTR-CHECKOUT-HTTP",
            initialComponentNonce: 2,
          }),
        ),
      );
      await waitUi(40);
      expect(document.body.textContent).toContain("POST /v1/checkouts.");
      expect(document.querySelectorAll(".md-body:not(.md-hide-leading-h1) > h1")).toHaveLength(0);
      expect(document.querySelectorAll(".md-body.md-hide-leading-h1 > h1:first-child").length).toBeGreaterThan(0);

      const { container: btnContainer } = await mountElement(
        React.createElement(
          React.Fragment,
          null,
          React.createElement(OpenInReaderButton, { specId: "POL-COMPLIANCE", compact: true }),
          React.createElement(DrawerSpecDocumentSection, {
            specId: "POL-COMPLIANCE",
            content: "# Tax Compliance Policy\n\n## Mandate\nRetain records.",
            heading: "Policy Specification",
          }),
        ),
      );
      await waitUi(25);
      await React.act(async () => {
        btnContainer.querySelector("button")!.click();
      });
      expect(navEvents).toContainEqual({ target: "POL-COMPLIANCE", mode: "reader" });
      expect(btnContainer.querySelectorAll(".md-body:not(.md-hide-leading-h1) > h1")).toHaveLength(0);
      expect(btnContainer.querySelectorAll(".md-body.md-hide-leading-h1 > h1:first-child")).toHaveLength(1);
      expect(resolvePrecomputedTitle("Checkout Service", "CNT-CHECKOUT-API", labelIndex, "Area")).toBe(
        "Checkout Service",
      );
      expect(resolvePrecomputedTitle("CNT-CHECKOUT-API", "CNT-CHECKOUT-API", labelIndex, "Area")).toBe(
        "Checkout Service",
      );
    } finally {
      window.removeEventListener(SPEC_NAV_EVENT, onNav);
    }
  });

  test("drilling into Level 3 via inspectArchitectureEntityById({ drillLevel3: true }) clears stale Level 2 highlights and Connection Pill Inspect navigates for SYS-*/PER-*", async () => {
    const l1Svg = `<svg viewBox="0 0 600 320">
      <g class="edgePaths"><path data-edge="true" data-id="L_PER_ARCHITECT_SYS_0" class="flowchart-link" d="M0,0 L10,10" /></g>
      <g class="edgeLabels"><g class="edgeLabel"><text>governs</text></g></g>
      <g class="nodes">
        <g class="node" id="flowchart-PER_ARCHITECT-0" data-id="PER_ARCHITECT"><rect /><text>Software Architect</text></g>
        <g class="node" id="flowchart-SYS-1" data-id="SYS"><rect /><text>Acme Commerce Platform</text></g>
      </g>
    </svg>`;
    const l2Svg = `<svg viewBox="0 0 700 360">
      <g class="edgePaths">
        <path data-edge="true" data-id="L_PER_ARCHITECT_CNT_CHECKOUT_API_0" class="flowchart-link" d="M0,0 L10,10" />
        <path data-edge="true" data-id="L_CNT_CHECKOUT_API_CNT_LEDGER_API_1" class="flowchart-link" d="M0,0 L10,10" />
      </g>
      <g class="edgeLabels"><g class="edgeLabel"><text>operates</text></g><g class="edgeLabel"><text>records entries</text></g></g>
      <g class="nodes">
        <g class="node" id="flowchart-PER_ARCHITECT-0" data-id="PER_ARCHITECT"><rect /><text>Software Architect</text></g>
        <g class="node" id="flowchart-CNT_CHECKOUT_API-1" data-id="CNT_CHECKOUT_API"><rect /><text>Checkout Service</text></g>
        <g class="node" id="flowchart-CNT_LEDGER_API-2" data-id="CNT_LEDGER_API"><rect /><text>Ledger Service</text></g>
      </g>
    </svg>`;
    const l3Svg = `<svg viewBox="0 0 700 360">
      <g class="edgePaths"><path data-edge="true" data-id="L_mod_CMP_PAYMENT_ROUTER_mod_CMP_LEDGER_SYNC_0" class="flowchart-link" d="M0,0 L10,10" /></g>
      <g class="edgeLabels"><g class="edgeLabel"><text>posts journal</text></g></g>
      <g class="nodes">
        <g class="node" id="flowchart-mod_CMP_PAYMENT_ROUTER-0" data-id="mod_CMP_PAYMENT_ROUTER"><rect /><text>Payment Router</text></g>
        <g class="node" id="flowchart-mod_CMP_LEDGER_SYNC-1" data-id="mod_CMP_LEDGER_SYNC"><rect /><text>Ledger Synchronizer</text></g>
      </g>
    </svg>`;
    customRenderMermaidSvg = (_id, rawCode) => {
      if (rawCode.includes("mod_CMP_PAYMENT_ROUTER")) return { svg: l3Svg };
      if (rawCode.includes("CNT_CHECKOUT_API")) return { svg: l2Svg };
      return { svg: l1Svg };
    };

    const base = buildPortalFixture();
    const data: PortalData = makePortalData({
      ...base,
      overview: { ...base.overview, system_id: "SYS-ACME", components_count: 2, personas_count: 1 },
      personas: [
        { id: "PER-ARCHITECT", title: "Software Architect", role: "Principal Architect", archetype: "architect" },
      ],
      components: [
        ...base.components,
        {
          id: "CNT-LEDGER-API",
          title: "Ledger Service",
          container_type: "service",
          runtime: "Python 3.12",
          source_path: "src/ledger/",
          internal_components: [],
          dependencies: {},
          contracts: {},
        },
      ],
      diagrams: {
        c4_context: `graph TD\n  PER_ARCHITECT["Software Architect"] -->|"governs"| SYS["Acme Commerce Platform"]`,
        c4_containers: `graph TD\n  PER_ARCHITECT["Software Architect"] -->|"operates"| CNT_CHECKOUT_API["Checkout Service"]\n  CNT_CHECKOUT_API -->|"records entries"| CNT_LEDGER_API["Ledger Service"]`,
        c4_components: {
          "CNT-CHECKOUT-API": `graph TD\n  mod_CMP_PAYMENT_ROUTER["Payment Router"] -->|"posts journal"| mod_CMP_LEDGER_SYNC["Ledger Synchronizer"]`,
        },
      },
      edges: [{ source: "CNT-CHECKOUT-API", target: "CNT-LEDGER-API", type: "dependency" }],
    });

    const navEvents: SpecNavDetail[] = [];
    const onNav = (ev: Event) => navEvents.push((ev as CustomEvent<SpecNavDetail>).detail);
    window.addEventListener(SPEC_NAV_EVENT, onNav);

    try {
      const { container, rerender } = await mountElement(
        React.createElement(EntityLabelProvider, { data }, React.createElement(ArchitectureView, { data })),
      );
      await waitUi(40);

      const selectHighlight = async (value: string) => {
        const sel = Array.from(container.querySelectorAll("select")).find((s) =>
          Array.from(s.options).some((opt) => opt.value === value),
        )!;
        expect(sel).toBeDefined();
        await React.act(async () => {
          setSelectValue(sel, value);
        });
        await waitUi(30);
      };

      const clickPillInspect = async () => {
        const pill = container.querySelector('[data-c4-connection-pill="true"]');
        expect(pill).not.toBeNull();
        const inspectBtn = Array.from(pill!.querySelectorAll("button")).find(
          (b) => b.textContent?.trim() === "Inspect",
        )!;
        expect(inspectBtn).toBeDefined();
        await React.act(async () => {
          inspectBtn.click();
        });
        await waitUi(30);
      };

      // Full-page Inspect on SYS & PER_ARCHITECT navigates and exits full-page mode
      await React.act(async () => {
        container.querySelector<HTMLButtonElement>('[data-c4-fullpage-trigger="true"]')!.click();
      });
      await waitUi(30);
      expect(container.querySelector("#c4DiagramStage")?.getAttribute("role")).toBe("dialog");
      expect(document.body.style.overflow).toBe("hidden");

      await selectHighlight("SYS");
      await clickPillInspect();
      expect(navEvents).toEqual([{ target: "SYS-ACME" }]);
      expect(container.querySelector("#c4DiagramStage")?.getAttribute("role")).toBeNull();
      expect(document.body.style.overflow).toBe("");

      await React.act(async () => {
        container.querySelector<HTMLButtonElement>('[data-c4-fullpage-trigger="true"]')!.click();
      });
      await waitUi(30);
      await selectHighlight("PER_ARCHITECT");
      await clickPillInspect();
      expect(navEvents).toEqual([{ target: "SYS-ACME" }, { target: "PER-ARCHITECT" }]);
      expect(container.querySelector("#c4DiagramStage")?.getAttribute("role")).toBeNull();

      // Switch to Level 2, highlight CNT_CHECKOUT_API, then click Pill Inspect -> opens local drawer
      await React.act(async () => {
        container.querySelector<HTMLButtonElement>("#btnC4Level2")!.click();
      });
      await waitUi(40);
      await selectHighlight("CNT_CHECKOUT_API");
      expect(container.querySelector('#c4ActiveDiagram [data-c4-highlight="selected"]')).not.toBeNull();
      await clickPillInspect();
      expect(navEvents).toHaveLength(2);
      expect(document.body.textContent).toContain("Checkout Service");
      expect(document.getElementById("c4InspectorDrawer")?.textContent).toContain(
        "Handles resilient checkout orchestration",
      );

      // Drilling into Level 3 via initialComponentId clears stale Level 2 highlights
      await rerender(
        React.createElement(
          EntityLabelProvider,
          { data },
          React.createElement(ArchitectureView, {
            data,
            initialComponentId: "CMP-PAYMENT-ROUTER",
            initialComponentNonce: 1,
          }),
        ),
      );
      await waitUi(60);
      expect(container.querySelector("#c4ActiveDiagram #flowchart-mod_CMP_PAYMENT_ROUTER-0")).not.toBeNull();
      expect(container.querySelectorAll("#c4ActiveDiagram [data-c4-highlight]")).toHaveLength(0);
      expect(container.querySelector('[data-c4-connection-pill="true"]')).toBeNull();
      expect(document.getElementById("c4InspectorDrawer")?.textContent).toContain("Payment Router");

      // Unknown initialComponentId must NEVER dispatch SPEC_NAV_EVENT (guards against routing loop)
      await rerender(
        React.createElement(
          EntityLabelProvider,
          { data },
          React.createElement(ArchitectureView, {
            data,
            initialComponentId: "CNT-NONEXISTENT-LOOP-GUARD",
            initialComponentNonce: 99,
          }),
        ),
      );
      await waitUi(30);
      expect(navEvents).toHaveLength(2);
    } finally {
      window.removeEventListener(SPEC_NAV_EVENT, onNav);
    }
  });

  test("ArchitectureView resizes SVGs in full-page zoom, resyncs selectedContainerId, live-refreshes drawers, and closes cleanly on deletion", async () => {
    customRenderMermaidSvg = (_id, source) => {
      const isLevel3 = source.includes("mod_CMP_PAYMENT_ROUTER");
      const vb = isLevel3 ? "0 0 920 410" : "0 0 640 320";
      return {
        svg: `<svg viewBox="${vb}" width="100%" style="max-width: ${isLevel3 ? 920 : 640}px"><g class="node" id="flowchart-CNT_CHECKOUT_API-0"><rect width="100" height="40"/></g></svg>`,
      };
    };

    const dataV1 = makePortalData({ components: [], contracts: [] });
    const dataV2 = buildPortalFixture();
    const { container, rerender } = await mountElement(
      React.createElement(EntityLabelProvider, { data: dataV1 }, React.createElement(ArchitectureView, { data: dataV1 })),
    );

    // Empty -> populated live reload selects first container automatically
    await rerender(
      React.createElement(EntityLabelProvider, { data: dataV2 }, React.createElement(ArchitectureView, { data: dataV2 })),
    );
    await React.act(async () => {
      container.querySelector<HTMLButtonElement>("#btnC4Level3")!.click();
    });
    expect(container.querySelector<HTMLSelectElement>("#c4ContainerSelect")!.value).toBe("CNT-CHECKOUT-API");

    // Full Page mode -> switch to Level 2 -> applySvgNaturalSizing sets exact natural dimensions
    await React.act(async () => {
      container.querySelector<HTMLButtonElement>("#btnC4FullPage")!.click();
    });
    await waitUi(40);
    await React.act(async () => {
      container.querySelector<HTMLButtonElement>("#btnC4Level2")!.click();
    });
    await waitUi(60);
    const renderedSvg = container.querySelector<SVGSVGElement>("svg[viewBox='0 0 640 320']");
    expect(renderedSvg).not.toBeNull();
    expect(renderedSvg!.style.width).toBe("640px");
    expect(renderedSvg!.style.height).toBe("320px");

    await React.act(async () => {
      container.querySelector<HTMLButtonElement>("#btnC4ExitFullPage")!.click();
    });

    // Open container drawer and verify live-reload updates title/description in-place
    const detailsBtn = Array.from(container.querySelectorAll("button")).find(
      (b) => b.textContent?.trim() === "Details" && b.getAttribute("title")?.includes("Checkout Service"),
    )!;
    await React.act(async () => {
      detailsBtn.click();
    });
    expect(document.body.textContent).toContain("Handles resilient checkout orchestration");

    const dataV3 = makePortalData({
      ...dataV2,
      components: [
        {
          ...dataV2.components[0],
          title: "Checkout Service Updated",
          description: "Live-reloaded container description.",
        },
      ],
      contracts: [
        {
          ...dataV2.contracts[0],
          title: "Checkout HTTP Interface v2",
          description: "Live-reloaded contract description.",
        },
      ],
      specs: dataV2.specs.map((s) =>
        s.id === "CNT-CHECKOUT-API"
          ? { ...s, title: "Checkout Service Updated", body: "Live-reloaded container description." }
          : s,
      ),
    });
    await rerender(
      React.createElement(EntityLabelProvider, { data: dataV3 }, React.createElement(ArchitectureView, { data: dataV3 })),
    );
    expect(document.body.textContent).toContain("Checkout Service Updated");
    expect(document.body.textContent).toContain("Live-reloaded container description.");

    // Switch to contract drawer and verify live-reload updates contract description
    const closeBtn = Array.from(document.body.querySelectorAll("button")).find(
      (b) => b.getAttribute("aria-label")?.toLowerCase().includes("close") || b.textContent?.trim() === "Close",
    );
    if (closeBtn) {
      await React.act(async () => {
        closeBtn.click();
      });
    }
    const contractCard = Array.from(container.querySelectorAll("#architectureContractsSection h4")).find((h) =>
      h.textContent?.includes("Checkout HTTP Interface v2"),
    )!;
    await React.act(async () => {
      (contractCard.closest("div[class*='cursor-pointer']") as HTMLElement).click();
    });
    expect(document.body.textContent).toContain("Live-reloaded contract description.");

    const dataV3b = makePortalData({
      ...dataV3,
      contracts: [
        {
          ...dataV3.contracts[0],
          title: "Checkout HTTP Interface v3",
          description: "Live-reloaded contract v3 description.",
        },
      ],
    });
    await rerender(
      React.createElement(EntityLabelProvider, { data: dataV3b }, React.createElement(ArchitectureView, { data: dataV3b })),
    );
    expect(document.body.textContent).toContain("Checkout HTTP Interface v3");
    expect(document.body.textContent).toContain("Live-reloaded contract v3 description.");

    // Removing selected container falls back to remaining container
    const dataV4 = makePortalData({
      components: [
        {
          id: "CNT-PAYOUTS",
          title: "Payouts Service",
          container_type: "service",
          runtime: "Go 1.24",
          source_path: "src/payouts/",
          internal_components: [],
          dependencies: {},
          contracts: {},
        },
      ],
    });
    await rerender(
      React.createElement(EntityLabelProvider, { data: dataV4 }, React.createElement(ArchitectureView, { data: dataV4 })),
    );
    await React.act(async () => {
      container.querySelector<HTMLButtonElement>("#btnC4Level3")!.click();
    });
    expect(container.querySelector<HTMLSelectElement>("#c4ContainerSelect")!.value).toBe("CNT-PAYOUTS");

    // Removing open container on live reload closes container inspector cleanly (no zombie modal)
    await rerender(
      React.createElement(EntityLabelProvider, { data: dataV2 }, React.createElement(ArchitectureView, { data: dataV2 })),
    );
    const detailsBtn2 = Array.from(container.querySelectorAll("button")).find(
      (b) => b.textContent?.trim() === "Details" && b.getAttribute("title")?.includes("Checkout Service"),
    )!;
    await React.act(async () => {
      detailsBtn2.click();
    });
    expect(document.querySelector("#c4InspectorDrawer")).not.toBeNull();
    await rerender(
      React.createElement(EntityLabelProvider, { data: dataV1 }, React.createElement(ArchitectureView, { data: dataV1 })),
    );
    expect(document.querySelector("#c4InspectorDrawer")).toBeNull();
  });

  test("closing Container Inspector clears inspectedComponentId so later SSE deletion does not clear Contract Inspector (C8) and invariants reject placeholder test_bindings (F7)", async () => {
    const invPfx = "INV";
    const dataV1 = buildPortalFixture();
    dataV1.components[0].invariants = [
      { id: `${invPfx}-CNT-REAL`, rule: "Container real rule.", test_binding: "tests/test_cnt.py::test_ok" },
      { id: `${invPfx}-CNT-TBD`, rule: "Container placeholder TBD.", test_binding: "TBD" },
      { id: `${invPfx}-CNT-NA`, rule: "Container placeholder N/A.", test_binding: "N/A" },
    ];
    dataV1.components[0].internal_components[0].invariants = [
      { id: `${invPfx}-CMP-REAL`, rule: "Component real rule.", test_binding: "tests/test_cmp.py::test_ok" },
      { id: `${invPfx}-CMP-NONE`, rule: "Component placeholder none.", test_binding: "none" },
    ];

    const onClear = vi.fn();
    const { container, rerender } = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data: dataV1 },
        React.createElement(ArchitectureView, {
          data: dataV1,
          darkMode: true,
          initialComponentId: "CNT-CHECKOUT-API",
          initialComponentNonce: 1,
          onClearSelectedComponent: onClear,
        }),
      ),
    );

    const drawer = document.getElementById("c4InspectorDrawer")!;
    expect(drawer).not.toBeNull();
    expect(drawer.textContent).toContain("Container real rule.");
    expect(drawer.textContent).toContain("Container placeholder TBD.");
    expect(drawer.textContent).toContain("Component real rule.");
    expect(drawer.textContent).toContain("Component placeholder none.");
    expect((drawer.textContent || "").match(/Test Verified/g)?.length).toBe(2);

    // Close Container Inspector via Close button
    const closeBtn = container.querySelector<HTMLButtonElement>('[aria-label="Close dialog"]')!;
    expect(closeBtn).not.toBeNull();
    await React.act(async () => {
      closeBtn.click();
    });
    expect(container.querySelector("#c4InspectorDrawer")).toBeNull();

    // Open Contract Inspector
    onClear.mockClear();
    await rerender(
      React.createElement(
        EntityLabelProvider,
        { data: dataV1 },
        React.createElement(ArchitectureView, {
          data: dataV1,
          darkMode: true,
          initialComponentId: "CTR-CHECKOUT-HTTP",
          initialComponentNonce: 2,
          onClearSelectedComponent: onClear,
        }),
      ),
    );
    expect(container.querySelector('[aria-label="Close dialog"]')).not.toBeNull();
    expect(container.textContent).toContain("Contract Specification");

    // SSE removes CNT-CHECKOUT-API while CTR-CHECKOUT-HTTP Contract Inspector is open
    const dataV2 = makePortalData({
      ...dataV1,
      components: [],
    });
    await rerender(
      React.createElement(
        EntityLabelProvider,
        { data: dataV2 },
        React.createElement(ArchitectureView, {
          data: dataV2,
          darkMode: true,
          initialComponentId: "CTR-CHECKOUT-HTTP",
          initialComponentNonce: 2,
          onClearSelectedComponent: onClear,
        }),
      ),
    );

    expect(onClear).not.toHaveBeenCalled();
    expect(container.querySelector('[aria-label="Close dialog"]')).not.toBeNull();
    expect(container.textContent).toContain("Contract Specification");
  });
});

