// @vitest-environment jsdom
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
import * as React from "react";
import { createRoot, type Root } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, test, vi } from "vitest";
import { App, resolveTabForEntityId } from "@/App";
import { FullscreenDialog } from "@/components/ui/FullscreenDialog";
import { MemoryFreshnessIcon } from "@/components/ui/EntityMemoriesStrip";
import { DrawerSpecDocumentSection, OpenInReaderButton } from "@/components/ui/SpecDrawerParts";
import {
  ArchitectureView,
  extractContainerDepIds,
  resolveC4DiagramNode,
} from "@/components/views/ArchitectureView";
import { CatalogView } from "@/components/views/CatalogView";
import { normalizeNamedItem } from "@/components/views/DesignView";
import { applySvgNaturalSizing, getSvgNaturalDimensions } from "@/lib/mermaidStage";
import {
  EntityLabelProvider,
  buildEntityLabelIndex,
  extractHeadingSearchText,
  isArchivedSpecItem,
  resolvePrecomputedTitle,
} from "@/lib/presentation";
import { SPEC_NAV_EVENT, requestSpecNavigation, type SpecNavDetail } from "@/lib/specNav";
import type { PortalData } from "@/types";

vi.mock("@/lib/mermaid", () => ({
  getConfiguredMermaid: async () => ({
    render: async () => ({ svg: '<svg><g class="node"></g></svg>' }),
  }),
  renderMermaidSvg: async () => ({
    // Intentionally omit viewBox so getSvgNaturalDimensions exercises getBBox() try/catch guard!
    svg: '<svg data-no-viewbox="true"><g id="flowchart-CNT_BILLING-0" class="node"><text>Billing Service</text></g></svg>',
  }),
  sanitizeMermaidCode: (src: string) => src,
}));

function makeGenericPortalFixture(): PortalData {
  return {
    overview: {
      system_id: "SYS-ACME",
      system_title: "Acme Commerce Platform",
      total_specs: 6,
      valid_specs: 6,
      is_clean: true,
      domains_count: 1,
      capabilities_count: 1,
      policies_count: 1,
      personas_count: 1,
      components_count: 2,
      contracts_count: 1,
      deltas_count: 1,
      invariants_count: 0,
      decisions_count: 1,
    },
    specs: [
      {
        id: "SYS-ACME",
        title: "Acme Commerce Platform",
        type: "product/system",
        path: "eidos/system.md",
        is_valid: true,
        body: "# Acme Commerce Platform\n\nSee [Invoicing](domains/commerce/capabilities/invoicing.md#rules).\n",
      },
      {
        id: "CAP-INVOICING",
        title: "Automated Invoicing",
        type: "product/capability",
        path: "eidos/domains/commerce/capabilities/invoicing.md",
        is_valid: true,
        frontmatter: { domain: "DOM-COMMERCE" },
        body: "# Automated Invoicing\n\nSee [Compliance Policy](../../../policies/compliance.md).\n",
      },
      {
        id: "POL-COMPLIANCE",
        title: "Tax Compliance Policy",
        type: "product/policy",
        path: "eidos/policies/compliance.md",
        is_valid: true,
        frontmatter: { category: "compliance" },
        body: "# Tax Compliance Policy\n\n## Mandate\nRetain tax records for 7 years.\n",
      },
      {
        id: "CNT-BILLING",
        title: "Billing Service",
        type: "tech/container",
        path: "eidos/architecture/containers/billing.md",
        is_valid: true,
        body: "# Container: Billing Service\n\n## Architectural Boundary\nProcesses invoices.\n",
      },
      {
        id: "CMP-LEDGER",
        title: "Ledger Engine",
        type: "tech/component",
        path: "eidos/architecture/components/ledger.md",
        is_valid: true,
        frontmatter: { container: "CNT-BILLING" },
        body: "# Component: Ledger Engine\n\n## Responsibility\nAppends immutable double-entry rows.\n",
      },
      {
        id: "MEM-CACHE-1234",
        title: "Avoid Stale Ledger Cache",
        type: "agent/memory",
        path: "eidos/memory/mem-cache-1234.md",
        is_valid: true,
        frontmatter: { status: "promoted", category: "feedback" },
        body: "# Avoid Stale Ledger Cache\n\nInvalidate cache keys on write.\n",
      },
    ],
    components: [
      {
        id: "CNT-BILLING",
        title: "Billing Service",
        container_type: "service",
        runtime: "Python 3.12",
        source_path: "src/billing",
        domain: "DOM-COMMERCE",
        responsibility: "Processes invoices.",
        description: "# Container: Billing Service\n\n## Architectural Boundary\nProcesses invoices.\n",
        internal_components: [
          {
            id: "CMP-LEDGER",
            title: "Ledger Engine",
            responsibility: "Appends immutable double-entry rows.",
            source_path: "src/billing/ledger.py",
            description:
              "# Component: Ledger Engine\n\n## Responsibility\nAppends immutable double-entry rows.\n",
          },
        ],
        dependencies: {
          internal_containers: [{ container: "CNT-AUTH", relationship: "verifies tokens" } as any],
          external_services: [],
        },
        contracts: { provides: ["CTR-BILLING-HTTP"], consumes: [] },
      },
      {
        id: "CNT-AUTH",
        title: "Identity Service",
        container_type: "service",
        runtime: "Go 1.24",
        source_path: "src/auth",
        domain: "DOM-COMMERCE",
        responsibility: "Validates session tokens.",
        internal_components: [],
        dependencies: { internal_containers: [], external_services: [] },
        contracts: { provides: [], consumes: ["CTR-BILLING-HTTP"] },
      },
    ],
    contracts: [
      {
        id: "CTR-BILLING-HTTP",
        title: "Billing HTTP API",
        protocol: "rest_http",
        container: "CNT-BILLING",
        description: "# Contract: Billing HTTP API\n\n## Endpoints\nPOST /v1/invoices.\n",
      },
    ],
    domains: [
      {
        id: "DOM-COMMERCE",
        title: "Commerce Domain",
        mission: "Handles billing and orders.",
        capabilities: ["CAP-INVOICING"],
      },
    ],
    capabilities: [
      {
        id: "CAP-INVOICING",
        title: "Automated Invoicing",
        domain: "DOM-COMMERCE",
        status: "active",
        summary: "Generates monthly invoices.",
      },
    ],
    personas: [
      {
        id: "PER-MERCHANT",
        title: "Merchant Operator",
        role: "External User",
        archetype: "customer",
      },
    ],
    policies: [
      {
        id: "POL-COMPLIANCE",
        title: "Tax Compliance Policy",
        category: "compliance",
        invariants: [],
      },
    ],
    invariants: [],
    decisions: [
      {
        id: "DEC-LEDGER-SERIAL",
        title: "Serializable Ledger Writes",
        decision: "Use strict serializable transactions.",
        source_id: "CMP-LEDGER",
      },
    ],
    deltas: { proposed: [], in_review: [], approved: [], applied: [] },
    design_systems: [{ id: "DS-ACME", title: "Acme Design System", tokens: {} }],
    clients: [],
    ui_components: [],
    screens: [],
    flows: [
      {
        id: "FLOW-CHECKOUT",
        title: "Checkout Flow",
        flow_type: "client_internal",
        steps: [{ step: 1, title: "Review Cart", action: "Submit order" }],
        mermaid: "flowchart LR\n  Cart --> Pay",
      },
    ],
    explorations: [],
    memories: [],
    diagrams: {
      c4_context: "graph TD\n  PER_MERCHANT --> SYS",
      c4_containers: "graph TD\n  CNT_BILLING --> CNT_AUTH",
      c4_components: {
        "CNT-BILLING": "graph TD\n  mod_CMP_LEDGER --> peer_CNT_AUTH\n  mod_CMP_LEDGER --> ctr_CTR_BILLING_HTTP",
      },
    },
    edges: [],
  };
}

let mountedContainer: HTMLDivElement | null = null;
let mountedRoot: Root | null = null;

async function mount(node: React.ReactElement): Promise<HTMLDivElement> {
  mountedContainer = document.createElement("div");
  document.body.appendChild(mountedContainer);
  mountedRoot = createRoot(mountedContainer);
  await React.act(async () => {
    mountedRoot!.render(node);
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
  delete (window as { __EIDOS_DATA__?: PortalData }).__EIDOS_DATA__;
  window.history.replaceState(null, "", "#/");
});

describe("INV-PORTAL-UNIFIED-STAGE-DRAWER-AND-SELECTION: Wave 4 Portal SPA Consolidation", () => {
  test("resolveTabForEntityId and App SPEC_NAV_EVENT route all entity prefixes through single selection state", async () => {
    expect(resolveTabForEntityId("CNT-BILLING")).toBe("architecture");
    expect(resolveTabForEntityId("CMP-LEDGER")).toBe("architecture");
    expect(resolveTabForEntityId("CTR-BILLING-HTTP")).toBe("architecture");
    expect(resolveTabForEntityId("DLT-2026-099")).toBe("deltas");
    expect(resolveTabForEntityId("EXP-2026-042")).toBe("explorations");
    expect(resolveTabForEntityId("MEM-CACHE-1234")).toBe("memory");
    expect(resolveTabForEntityId("DOM-COMMERCE")).toBe("business");
    expect(resolveTabForEntityId("CAP-INVOICING")).toBe("business");
    expect(resolveTabForEntityId("POL-COMPLIANCE")).toBe("business");
    expect(resolveTabForEntityId("PER-MERCHANT")).toBe("business");
    expect(resolveTabForEntityId("DS-ACME")).toBe("design");
    expect(resolveTabForEntityId("FLOW-CHECKOUT")).toBe("design");
    expect(resolveTabForEntityId("SYS-ACME")).toBe("catalog");
    expect(resolveTabForEntityId("ARCH-ACME")).toBe("catalog");

    const fixture = makeGenericPortalFixture();
    // Remove FLOW-CHECKOUT from specs[] so onNavigate exercises looksLikeRawEntityId fallback
    fixture.specs = fixture.specs.filter((s) => s.id !== "FLOW-CHECKOUT");
    (window as { __EIDOS_DATA__?: PortalData }).__EIDOS_DATA__ = fixture;

    await mount(React.createElement(App));

    await React.act(async () => {
      requestSpecNavigation("FLOW-CHECKOUT");
    });
    expect(window.location.hash).toBe("#/design/FLOW-CHECKOUT");

    await React.act(async () => {
      requestSpecNavigation("DEC-LEDGER-SERIAL");
    });
    expect(window.location.hash).toBe("#/architecture/CMP-LEDGER");
  });

  test("getSvgNaturalDimensions and ArchitectureView guard throwing getBBox() without crashing", async () => {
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

    // Mount ArchitectureView with SVG lacking viewBox and throwing getBBox() on SVGSVGElement.prototype
    const origGetBBox = (SVGElement.prototype as unknown as { getBBox?: () => DOMRect }).getBBox;
    (SVGElement.prototype as unknown as { getBBox: () => DOMRect }).getBBox = () => {
      throw new Error("jsdom getBBox unsupported");
    };
    try {
      const fixture = makeGenericPortalFixture();
      await mount(
        React.createElement(
          EntityLabelProvider,
          { data: fixture },
          React.createElement(ArchitectureView, { data: fixture })
        )
      );
      await React.act(async () => {
        await new Promise((r) => setTimeout(r, 30));
      });
      const fullPageBtn = document.getElementById("btnC4FullPage")!;
      expect(fullPageBtn).not.toBeNull();
      await React.act(async () => {
        fullPageBtn.click();
        await new Promise((r) => setTimeout(r, 30));
      });
      expect(document.getElementById("c4DiagramStage")?.getAttribute("role")).toBe("dialog");
    } finally {
      if (origGetBBox) {
        (SVGElement.prototype as unknown as { getBBox: () => DOMRect }).getBBox = origGetBBox;
      } else {
        delete (SVGElement.prototype as unknown as { getBBox?: () => DOMRect }).getBBox;
      }
    }
  });

  test("FullscreenDialog sets closedby='any', toggles open state, and light-dismisses only when press and release are outside", async () => {
    let closedCount = 0;
    const container = await mount(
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
        React.createElement("div", null, "Dialog Body")
      )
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

    // Press inside (200, 200), release outside (20, 20) -> must NOT dismiss
    await React.act(async () => {
      dlg.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true, clientX: 200, clientY: 200 }));
      dlg.dispatchEvent(new MouseEvent("pointerup", { bubbles: true, clientX: 20, clientY: 20 }));
    });
    expect(closedCount).toBe(0);

    // Press outside (20, 20) AND release outside (25, 25) -> light-dismisses
    await React.act(async () => {
      dlg.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true, clientX: 20, clientY: 20 }));
      dlg.dispatchEvent(new MouseEvent("pointerup", { bubbles: true, clientX: 25, clientY: 25 }));
    });
    expect(closedCount).toBe(1);

    // Escape keydown fallback in non-showModal environments (jsdom) invokes onClose and stops propagation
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

  test("SpecDrawerParts and ArchitectureView suppress duplicate leading H1 titles inside component, container, and contract drawers", async () => {
    const fixture = makeGenericPortalFixture();
    const labelIndex = buildEntityLabelIndex(fixture);
    const navEvents: SpecNavDetail[] = [];
    const onNav = (ev: Event) => navEvents.push((ev as CustomEvent<SpecNavDetail>).detail);
    window.addEventListener(SPEC_NAV_EVENT, onNav);

    try {
      await mount(
        React.createElement(
          EntityLabelProvider,
          { data: fixture },
          React.createElement(ArchitectureView, {
            data: fixture,
            initialComponentId: "CMP-LEDGER",
            initialComponentNonce: 1,
          })
        )
      );
      await React.act(async () => {
        await new Promise((r) => setTimeout(r, 40));
      });

      const drawer = document.getElementById("c4InspectorDrawer")!;
      expect(drawer).not.toBeNull();
      // Leading `# Component: Ledger Engine` and `# Container: Billing Service` H1s must be suppressed via .md-hide-leading-h1
      const drawerMdBodies = Array.from(drawer.querySelectorAll<HTMLElement>(".md-body"));
      expect(drawerMdBodies.length).toBeGreaterThan(0);
      expect(drawer.querySelectorAll(".md-body:not(.md-hide-leading-h1) > h1")).toHaveLength(0);
      expect(drawer.querySelectorAll(".md-body.md-hide-leading-h1 > h1:first-child").length).toBeGreaterThan(0);
      expect(drawer.textContent).toContain("Appends immutable double-entry rows.");
      expect(drawer.textContent).toContain("Processes invoices.");

      // Also verify contract drawer suppresses `# Contract: Billing HTTP API` leading H1
      await React.act(async () => {
        mountedRoot!.render(
          React.createElement(
            EntityLabelProvider,
            { data: fixture },
            React.createElement(ArchitectureView, {
              data: fixture,
              initialComponentId: "CTR-BILLING-HTTP",
              initialComponentNonce: 2,
            })
          )
        );
        await new Promise((r) => setTimeout(r, 40));
      });
      expect(document.body.textContent).toContain("POST /v1/invoices.");
      expect(document.querySelectorAll(".md-body:not(.md-hide-leading-h1) > h1")).toHaveLength(0);
      expect(document.querySelectorAll(".md-body.md-hide-leading-h1 > h1:first-child").length).toBeGreaterThan(0);

      // Direct unit check on OpenInReaderButton + DrawerSpecDocumentSection
      const btnContainer = document.createElement("div");
      document.body.appendChild(btnContainer);
      const btnRoot = createRoot(btnContainer);
      await React.act(async () => {
        btnRoot.render(
          React.createElement(
            React.Fragment,
            null,
            React.createElement(OpenInReaderButton, { specId: "POL-COMPLIANCE", compact: true }),
            React.createElement(DrawerSpecDocumentSection, {
              specId: "POL-COMPLIANCE",
              content: "# Tax Compliance Policy\n\n## Mandate\nRetain records.",
              heading: "Policy Specification",
            })
          )
        );
        await new Promise((r) => setTimeout(r, 25));
      });
      btnContainer.querySelector("button")!.click();
      expect(navEvents).toContainEqual({ target: "POL-COMPLIANCE", mode: "reader" });
      expect(btnContainer.querySelectorAll(".md-body:not(.md-hide-leading-h1) > h1")).toHaveLength(0);
      expect(btnContainer.querySelectorAll(".md-body.md-hide-leading-h1 > h1:first-child")).toHaveLength(1);
      expect(resolvePrecomputedTitle("Billing Service", "CNT-BILLING", labelIndex, "Area")).toBe(
        "Billing Service"
      );
      expect(resolvePrecomputedTitle("CNT-BILLING", "CNT-BILLING", labelIndex, "Area")).toBe(
        "Billing Service"
      );
      await React.act(async () => {
        btnRoot.unmount();
      });
      btnContainer.remove();
    } finally {
      window.removeEventListener(SPEC_NAV_EVENT, onNav);
    }
  });

  test("resolveC4DiagramNode, extractContainerDepIds, normalizeNamedItem, presentation helpers, and CatalogView ../ + .html xrefs work uniformly", async () => {
    const fixture = makeGenericPortalFixture();

    expect(
      extractContainerDepIds(["CNT-AUTH", { container: "CNT-BILLING" }, { id: "CNT-CACHE" }])
    ).toEqual(["CNT-AUTH", "CNT-BILLING", "CNT-CACHE"]);

    expect(resolveC4DiagramNode({ nodeId: "SYS" }, fixture)?.entityId).toBe("SYS-ACME");
    expect(
      resolveC4DiagramNode({ nodeId: "flowchart-CNT_BILLING-0" }, fixture, { level: 2 })?.entityId
    ).toBe("CNT-BILLING");
    expect(
      resolveC4DiagramNode({ nodeId: "peer_CNT_AUTH" }, fixture, {
        level: 3,
        selectedContainerId: "CNT-BILLING",
      })
    ).toMatchObject({ kind: "container", entityId: "CNT-AUTH", isPeer: true });
    expect(
      resolveC4DiagramNode({ nodeId: "ctr_CTR_BILLING_HTTP" }, fixture, {
        level: 3,
        selectedContainerId: "CNT-BILLING",
      })?.entityId
    ).toBe("CTR-BILLING-HTTP");
    expect(
      resolveC4DiagramNode({ nodeId: "mod_CMP_LEDGER" }, fixture, {
        level: 3,
        selectedContainerId: "CNT-BILLING",
      })?.entityId
    ).toBe("CMP-LEDGER");
    expect(resolveC4DiagramNode({ nodeId: "PER_MERCHANT" }, fixture)?.entityId).toBe(
      "PER-MERCHANT"
    );

    expect(normalizeNamedItem("compact")).toEqual({ name: "compact" });
    expect(normalizeNamedItem({ name: "loading", description: "Fetching rows" })).toEqual({
      name: "loading",
      description: "Fetching rows",
    });

    expect(
      isArchivedSpecItem({ path: "eidos/memory/mem-1.md", status: "promoted" }, "memory/archive/", [
        "promoted",
      ])
    ).toBe(true);
    expect(
      isArchivedSpecItem({ path: "eidos/deltas/archive/dlt-1.md", status: "applied" }, "deltas/archive/")
    ).toBe(true);
    expect(extractHeadingSearchText("# Title\nProse\n## Section One")).toBe(
      "# Title ## Section One"
    );
    expect(
      renderToStaticMarkup(React.createElement(MemoryFreshnessIcon, { freshness: "stale" }))
    ).toContain("svg");

    // Mount CatalogView: verify promoted memory stays in "Archived & Promoted Notes" and .md / ../ links resolve cleanly
    const catContainer = await mount(
      React.createElement(
        EntityLabelProvider,
        { data: fixture },
        React.createElement(CatalogView, { data: fixture })
      )
    );
    await React.act(async () => {
      await new Promise((r) => setTimeout(r, 40));
    });
    expect(catContainer.textContent).toContain("Archived & Promoted Notes");

    // Click .md#rules link inside SYS-ACME -> opens CAP-INVOICING inside CatalogView
    const mdXref = catContainer.querySelector<HTMLAnchorElement>(
      'a[data-spec-ref="domains/commerce/capabilities/invoicing.md#rules"]'
    );
    expect(mdXref).not.toBeNull();

    // Re-render CatalogView with relative ../../../ path focusSpecId to verify resolveSpecTarget delegation
    await React.act(async () => {
      mountedRoot!.render(
        React.createElement(
          EntityLabelProvider,
          { data: fixture },
          React.createElement(CatalogView, {
            data: fixture,
            focusSpecId: "../../../policies/compliance.md",
            focusNonce: 10,
          })
        )
      );
      await new Promise((r) => setTimeout(r, 40));
    });
    expect(catContainer.textContent).toContain("Retain tax records for 7 years.");
  });

  test("App selection.nonce is strictly monotonic under frozen Date.now() and CatalogView onFocusHandled does not cancel in-flight loadSpecChunk hydration", async () => {
    const fixture = makeGenericPortalFixture();
    // Add a chunked policy spec (empty inline body, lazy ./specs/pol-retention.json chunk)
    fixture.specs.push({
      id: "POL-RETENTION",
      title: "Data Retention Policy",
      type: "product/policy",
      path: "eidos/policies/retention.md",
      is_valid: true,
      frontmatter: { category: "compliance" },
      body: "",
      body_chunk: "specs/pol-retention.json",
    });
    fixture.policies.push({
      id: "POL-RETENTION",
      title: "Data Retention Policy",
      category: "compliance",
      invariants: [],
    });

    const dateNowSpy = vi.spyOn(Date, "now").mockReturnValue(1_700_000_000_000);
    const origFetch = globalThis.fetch;
    const origScrollIntoView = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = vi.fn();
    let fetchCalls = 0;
    let resolveChunkFetch!: (res: Response) => void;
    globalThis.fetch = vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("specs/pol-retention.json")) {
        fetchCalls += 1;
        return new Promise<Response>((resolve) => {
          resolveChunkFetch = resolve;
        });
      }
      return Promise.reject(new Error(`Unexpected fetch: ${url}`));
    }) as typeof fetch;

    try {
      (window as { __EIDOS_DATA__?: PortalData }).__EIDOS_DATA__ = fixture;
      window.history.replaceState(null, "", "#/catalog/POL-RETENTION");

      const container = await mount(React.createElement(App));

      // CatalogView's useEffect has ALREADY run and called onFocusHandled() -> setSelection(null),
      // while ./specs/pol-retention.json is still in-flight!
      expect(fetchCalls).toBe(1);

      // Switch to a different doc inside CatalogView, then navigate back to POL-RETENTION via { mode: "reader" }
      // within the exact same frozen Date.now() millisecond to verify strictly monotonic nonces!
      const capBtn = Array.from(container.querySelectorAll("button")).find((b) =>
        b.textContent?.includes("Automated Invoicing")
      );
      expect(capBtn).toBeDefined();
      await React.act(async () => {
        capBtn!.click();
      });
      expect(container.textContent).toContain("Automated Invoicing");

      await React.act(async () => {
        requestSpecNavigation("POL-RETENTION", { mode: "reader" });
      });
      expect(window.location.hash).toBe("#/catalog/POL-RETENTION");

      // Now resolve the delayed ./specs/pol-retention.json chunk AFTER onFocusHandled cleared selection!
      await React.act(async () => {
        resolveChunkFetch({
          ok: true,
          json: async () => ({
            id: "POL-RETENTION",
            body: "# Data Retention Policy\n\n## Ephemeral Purge Window\nPurge ephemeral audit buffers after 90 days.\n",
            frontmatter: { severity: "blocking" },
          }),
        } as Response);
        await new Promise((r) => setTimeout(r, 40));
      });

      expect(container.textContent).toContain("Purge ephemeral audit buffers after 90 days.");

      // Prove App's own setData(hydratePortalData(...)) was NOT cancelled by onFocusHandled:
      // Navigate to BusinessView for POL-RETENTION in the same frozen millisecond; BusinessView reads
      // data.policies[idx].body directly from App's hydrated PortalData without a second fetch!
      await React.act(async () => {
        requestSpecNavigation("POL-RETENTION");
        await new Promise((r) => setTimeout(r, 40));
      });
      expect(window.location.hash).toBe("#/business/POL-RETENTION");
      expect(fetchCalls).toBe(1);
      expect(document.body.textContent).toContain("Purge ephemeral audit buffers after 90 days.");
    } finally {
      Element.prototype.scrollIntoView = origScrollIntoView;
      globalThis.fetch = origFetch;
      dateNowSpy.mockRestore();
    }
  });
});
