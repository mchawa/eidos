import * as React from "react";
import { afterEach, describe, expect, test, vi } from "vitest";
import { App, parseRouteHash } from "@/App";
import { MarkdownRenderer } from "@/components/ui/MarkdownRenderer";
import { BusinessView } from "@/components/views/BusinessView";
import { capabilityMatchesQuery, domainMatchesQuery } from "@/components/views/business/businessHelpers";
import { CatalogView } from "@/components/views/CatalogView";
import { DeltasView } from "@/components/views/DeltasView";
import { ExplorationsView } from "@/components/views/ExplorationsView";
import { MemoryView } from "@/components/views/MemoryView";
import { renderMarkdown } from "@/lib/markdown";
import { EntityLabelProvider } from "@/lib/presentation";
import { registerSpecChunks } from "@/lib/specChunks";
import { requestSpecNavigation } from "@/lib/specNav";
import { safeDecodeURIComponent } from "@/lib/utils";
import type { PortalData } from "@/types";
import {
  flushUi,
  makePortalData,
  makeSpecItem,
  mountElement,
  setInputValue,
  unmountAllMounted,
} from "./helpers";

vi.mock("@/lib/mermaid", async () => {
  const { createMermaidMockModule } = await import("./helpers");
  return createMermaidMockModule();
});

afterEach(async () => {
  await unmountAllMounted();
  delete (window as { __EIDOS_DATA__?: PortalData }).__EIDOS_DATA__;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "#/");
  registerSpecChunks([]);
});

function makePortalFixture(): PortalData {
  const invPfx = "INV";
  const sampleInvId = `${invPfx}-SAMPLE-RULE`;
  return makePortalData({
    overview: {
      system_id: "SYS-DEMO",
      system_title: "Demo Commerce Platform",
      total_specs: 4,
      valid_specs: 4,
      domains_count: 1,
      capabilities_count: 1,
      policies_count: 1,
      components_count: 1,
      deltas_count: 1,
      invariants_count: 1,
    },
    specs: [
      makeSpecItem({
        id: "CMP-BILLING",
        title: "Billing Engine",
        type: "tech/component",
        path: "specs/architecture/components/billing.md",
        frontmatter: { id: "CMP-BILLING", title: "Billing Engine", container: "CNT-API" },
        body: "# Billing Engine\n\nSee [DOM-BILLING](#DOM-BILLING) for domain context.\n",
      }),
      makeSpecItem({
        id: "DOM-BILLING",
        title: "Billing Domain",
        type: "product/domain",
        path: "specs/domains/billing/domain.md",
        frontmatter: { id: "DOM-BILLING", title: "Billing Domain" },
        body: "",
        body_chunk: "specs/DOM-BILLING.json",
      }),
      makeSpecItem({
        id: "DLT-2026-001",
        title: "Add Invoice Retry",
        type: "delta/mutation",
        path: "specs/deltas/dlt-2026-001.md",
        frontmatter: { id: "DLT-2026-001", status: "approved" },
        body: "# Add Invoice Retry\n\nRetry transient gateway failures.\n",
      }),
      makeSpecItem({
        id: "POL-SEC",
        title: "Security Baseline",
        type: "product/policy",
        path: "specs/policies/security.md",
        frontmatter: { id: "POL-SEC", title: "Security Baseline", category: "security" },
        body: "# Security Baseline\n\nEnforce TLS everywhere.\n",
      }),
    ],
    components: [
      {
        id: "CNT-API",
        title: "Commerce API",
        container_type: "service",
        runtime: "Python 3.12",
        source_path: "src/api",
        domain: "DOM-BILLING",
        responsibility: "Serves commerce HTTP traffic.",
        internal_components: [
          {
            id: "CMP-BILLING",
            title: "Billing Engine",
            responsibility: "Calculates totals.",
            source_path: "src/api/billing.py",
          },
        ],
        dependencies: {},
        contracts: {},
      },
    ],
    domains: [
      {
        id: "DOM-BILLING",
        title: "Billing Domain",
        mission: "Manage invoices and ledger entries.",
        capabilities: ["CAP-PAYMENTS"],
        body: "",
      },
    ],
    capabilities: [
      {
        id: "CAP-PAYMENTS",
        title: "Payment Processing",
        domain: "DOM-BILLING",
        status: "active",
        summary: "Process customer payments.",
        invariants: [],
      },
    ],
    policies: [
      {
        id: "POL-SEC",
        title: undefined as unknown as string,
        category: undefined as unknown as string,
        severity: undefined as unknown as string,
        invariants: [
          {
            id: sampleInvId,
            rule: undefined as unknown as string,
          },
        ],
      },
    ],
    invariants: [
      {
        id: sampleInvId,
        title: "Sample Rule",
        rule: undefined as unknown as string,
        category: "security",
        source_type: "policy",
        test_binding: "tests/test_sample.py::test_rule",
      },
    ],
    deltas: {
      approved: [
        {
          id: "DLT-2026-001",
          title: "Add Invoice Retry",
          status: "approved",
          kind: "feature",
          motivation: "Handle transient errors.",
          mutations: [],
          body: "# Add Invoice Retry\n",
        },
      ],
    },
    diagrams: {
      c4_context: "graph TD\n  USER --> SYS",
      c4_containers: "graph TD\n  CNT_API[Commerce API]",
      c4_components: {},
    },
  });
}

describe("Portal SPA URI decoding, CatalogView filtering, and chunk selection resilience", () => {
  test("safeDecodeURIComponent and parseRouteHash tolerate malformed percent sequences without URIError", () => {
    expect(safeDecodeURIComponent("CMP-BILLING")).toBe("CMP-BILLING");
    expect(safeDecodeURIComponent("100%")).toBe("100%");
    expect(safeDecodeURIComponent("%E0%A4%A")).toBe("%E0%A4%A");
    expect(safeDecodeURIComponent("CAP%2FPAYMENTS")).toBe("CAP/PAYMENTS");

    expect(parseRouteHash("#/architecture/100%")).toEqual({
      tab: "architecture",
      entityId: "100%",
    });
    expect(parseRouteHash("#/catalog/%E0%A4%A")).toEqual({
      tab: "catalog",
      entityId: "%E0%A4%A",
    });
    expect(parseRouteHash("#/business/DOM-BILLING")).toEqual({
      tab: "business",
      entityId: "DOM-BILLING",
    });
  });

  test("Markdown fragment links containing raw '%' or malformed percent sequences render and click cleanly without URIError", async () => {
    const doc = [
      "# Coverage Report",
      "",
      "## Target Threshold",
      "",
      "See [100% coverage threshold](#100%) and [malformed anchor](#%E0%A4%A).",
      "",
    ].join("\n");
    const rendered = await renderMarkdown(doc);
    expect(rendered.html).toMatch(/href="#100%(?:25)?"/);

    const { container } = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data: makePortalFixture() },
        React.createElement(MarkdownRenderer, { content: doc }),
      ),
    );
    await flushUi();

    const pctAnchor = container.querySelector<HTMLAnchorElement>('a[href^="#100%"]');
    expect(pctAnchor).not.toBeNull();
    expect(() => {
      pctAnchor!.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    }).not.toThrow();
    const badAnchor = container.querySelector<HTMLAnchorElement>('a[href^="#%E0"]');
    expect(badAnchor).not.toBeNull();
    expect(() => {
      badAnchor!.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    }).not.toThrow();
  });

  test("CatalogView resets selectedType to lowercase 'all' on cross-type focus navigation without wiping specs", async () => {
    const fixture = makePortalFixture();
    const { container, rerender } = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data: fixture },
        React.createElement(CatalogView, {
          data: fixture,
          focusSpecId: undefined,
          focusNonce: 0,
        }),
      ),
    );

    const selectEl = container.querySelector<HTMLSelectElement>("#catalogTypeFilter")!;
    expect(selectEl).not.toBeNull();
    expect(selectEl.value).toBe("all");
    expect(container.querySelector("#catalogSearchMatchPill")?.textContent).toContain("4 documents");

    // Narrow filter to tech/component (1 document)
    await React.act(async () => {
      selectEl.value = "tech/component";
      selectEl.dispatchEvent(new Event("change", { bubbles: true }));
    });
    expect(selectEl.value).toBe("tech/component");
    expect(container.querySelector("#catalogSearchMatchPill")?.textContent).toContain("1 document");

    // Cross-type focus onto DOM-BILLING (product/domain) must reset filter to lowercase "all" (4 documents, never 0!)
    await rerender(
      React.createElement(
        EntityLabelProvider,
        { data: fixture },
        React.createElement(CatalogView, {
          data: fixture,
          focusSpecId: "DOM-BILLING",
          focusNonce: 1,
        }),
      ),
    );
    expect(selectEl.value).toBe("all");
    expect(container.querySelector("#catalogSearchMatchPill")?.textContent).toContain("4 documents");
  });

  test("App clears stale delta selection on hash navigation so static chunk hydration fetches the new entity", async () => {
    const fixture = makePortalFixture();
    registerSpecChunks(fixture.specs);
    (window as { __EIDOS_DATA__?: PortalData }).__EIDOS_DATA__ = fixture;
    window.history.replaceState(null, "", "#/deltas/DLT-2026-001");

    const fetchedUrls: string[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      fetchedUrls.push(url);
      if (url.includes("DOM-BILLING.json")) {
        return new Response(
          JSON.stringify({
            id: "DOM-BILLING",
            body: "# Billing Domain\n\nHydrated lazy chunk body.\n",
            frontmatter: { id: "DOM-BILLING", title: "Billing Domain" },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("Not Found", { status: 404 });
    });

    await mountElement(React.createElement(App));

    // Navigate from #/deltas/DLT-2026-001 -> #/business/DOM-BILLING via hashchange
    await React.act(async () => {
      window.history.replaceState(null, "", "#/business/DOM-BILLING");
      window.dispatchEvent(new HashChangeEvent("hashchange"));
    });
    await flushUi();

    expect(fetchedUrls.some((u) => u.includes("specs/DOM-BILLING.json"))).toBe(true);
  });

  test("BusinessView search tolerates draft policies/invariants with undefined fields and MemoryView shows --title flag", async () => {
    const fixture = makePortalFixture();
    const { container: bizContainer, rerender } = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data: fixture },
        React.createElement(BusinessView, { data: fixture }),
      ),
    );

    const searchInput = bizContainer.querySelector<HTMLInputElement>('input[type="text"]');
    expect(searchInput).not.toBeNull();
    await React.act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
      setter?.call(searchInput, "security");
      searchInput!.dispatchEvent(new Event("input", { bubbles: true }));
      searchInput!.dispatchEvent(new Event("change", { bubbles: true }));
    });
    expect(bizContainer.textContent).toContain("Sample Rule");

    // Unmount and verify MemoryView empty state quickstart command uses --title
    await rerender(
      React.createElement(
        EntityLabelProvider,
        { data: fixture },
        React.createElement(MemoryView, { data: fixture }),
      ),
    );
    const emptyState = bizContainer.querySelector("#memoryEmptyState");
    expect(emptyState).not.toBeNull();
    expect(emptyState?.textContent).toContain('eidos memory add --title "Use real temporary databases');
  });

  test("D-3: App mounts cleanly when localStorage throws SecurityError", async () => {
    vi.stubGlobal("localStorage", {
      getItem: vi.fn(() => {
        throw new DOMException("Storage disabled", "SecurityError");
      }),
      setItem: vi.fn(() => {
        throw new DOMException("Storage disabled", "SecurityError");
      }),
      removeItem: vi.fn(),
      clear: vi.fn(),
      key: vi.fn(),
      length: 0,
    });
    window.__EIDOS_DATA__ = makePortalFixture();

    const { container } = await mountElement(React.createElement(App));
    expect(container.textContent).toContain("Demo Commerce Platform");
  });

  test("D1: non-string YAML scalars do not white-screen <App /> or crash Business/Deltas/Explorations search", async () => {
    const invPfx = "INV";
    const hostileData = makePortalData({
      overview: {
        system_id: "SYS-DEMO",
        system_title: 12345 as unknown as string,
      },
      decisions: [
        {
          id: "DEC-1",
          title: 400 as unknown as string,
          decision: 500 as unknown as string,
          rationale: true as unknown as string,
          source_id: "CNT-CORE",
        },
      ],
      domains: [
        {
          id: "DOM-1",
          title: 101 as unknown as string,
          mission: 102 as unknown as string,
          classification: true as unknown as string,
          boundaries: { responsibilities: [123 as unknown as string, false as unknown as string] },
        },
      ],
      capabilities: [
        {
          id: "CAP-1",
          title: 202 as unknown as string,
          domain: "DOM-1",
          summary: 203 as unknown as string,
          status: false as unknown as string,
          business: { jtbd: 204 as unknown as string },
        },
      ],
      personas: [
        {
          id: "PER-1",
          title: 999 as unknown as string,
          role: 888 as unknown as string,
          archetype: false as unknown as string,
          goals: [123 as unknown as string, true as unknown as string],
        },
      ],
      policies: [
        {
          id: "POL-1",
          title: 777 as unknown as string,
          category: 666 as unknown as string,
          severity: false as unknown as string,
          invariants: [{ id: `${invPfx}-1`, rule: 555 as unknown as string }],
        },
      ],
      deltas: {
        proposed: [
          {
            id: "DLT-2026-001",
            title: 333 as unknown as string,
            status: false as unknown as string,
            kind: 444 as unknown as string,
            motivation: 555 as unknown as string,
            vcs: { branch: 666 as unknown as string },
            mutations: [{ operation: "modify", target: 777 as unknown as string }],
          },
        ],
      },
      explorations: [
        {
          id: "EXP-2026-001",
          title: 111 as unknown as string,
          status: false as unknown as string,
          hypothesis: 222 as unknown as string,
          findings: 333 as unknown as string,
          recommendation: 444 as unknown as string,
          resulting_deltas: [555 as unknown as string],
          decision: { outcome: 666 as unknown as string },
        },
      ],
    });

    expect(domainMatchesQuery(hostileData.domains[0], "true")).toBe(true);
    expect(domainMatchesQuery(hostileData.domains[0], "123")).toBe(true);
    expect(capabilityMatchesQuery(hostileData.capabilities[0], "false")).toBe(true);
    expect(capabilityMatchesQuery(hostileData.capabilities[0], "204")).toBe(true);

    window.__EIDOS_DATA__ = hostileData;
    const { container, rerender } = await mountElement(React.createElement(App));
    expect(container.textContent).toContain("12345");
    expect(container.querySelector('[role="alert"]')).toBeNull();

    await rerender(
      React.createElement(EntityLabelProvider, { data: hostileData }, React.createElement(BusinessView, { data: hostileData })),
    );
    const bizInput = container.querySelector<HTMLInputElement>("#businessSearchInput")!;
    await React.act(async () => {
      setInputValue(bizInput, "999");
    });
    expect(container.textContent).toContain("999");

    await rerender(
      React.createElement(EntityLabelProvider, { data: hostileData }, React.createElement(DeltasView, { data: hostileData })),
    );
    const deltaInput = container.querySelector<HTMLInputElement>("input[type='text']")!;
    await React.act(async () => {
      setInputValue(deltaInput, "666");
    });
    expect(container.textContent).toContain("333");

    await rerender(
      React.createElement(EntityLabelProvider, { data: hostileData }, React.createElement(ExplorationsView, { data: hostileData })),
    );
    const expInput = container.querySelector<HTMLInputElement>("input[type='text']")!;
    await React.act(async () => {
      setInputValue(expInput, "222");
    });
    expect(container.textContent).toContain("111");
  });

  test("PORTAL-5: BusinessView and BusinessInspectorDrawer render cleanly when policies/personas/boundaries/invariants are non-arrays", async () => {
    const malformedData = makePortalData({
      domains: [
        {
          id: "DOM-BAD",
          title: "Malformed Domain",
          mission: "Domain with non-array boundaries",
          boundaries: {
            responsibilities: "not-an-array" as unknown as string[],
            out_of_scope: 123 as unknown as string[],
          },
        },
      ],
      capabilities: [
        {
          id: "CAP-BAD",
          title: "Malformed Capability",
          domain: "DOM-BAD",
          summary: "Draft capability with scalar policies/personas",
          business: {
            jtbd: { nested: 1 } as unknown as string,
            policies: "POL-001" as unknown as string[],
            personas: "PER-001" as unknown as string[],
          },
          technical: "bad-tech" as unknown as NonNullable<PortalData["capabilities"][number]["technical"]>,
          invariants: "not-an-array" as unknown as PortalData["invariants"],
        },
      ],
      policies: [
        {
          id: "POL-001",
          title: "Strict Policy",
          category: "governance",
          severity: "blocking",
          invariants: null as unknown as PortalData["invariants"],
        },
      ],
      personas: [
        {
          id: "PER-001",
          title: "Draft Persona",
          role: "Reviewer",
          archetype: "human",
          goals: "not-an-array" as unknown as string[],
          pain_points: 42 as unknown as string[],
          interaction_modes: {} as unknown as string[],
        },
      ],
    });

    const { container } = await mountElement(
      React.createElement(EntityLabelProvider, { data: malformedData }, React.createElement(BusinessView, { data: malformedData })),
    );
    expect(container.textContent).toContain("Malformed Domain");
    expect(container.textContent).toContain("Strict Policy");

    for (const label of ["Strict Policy", "Malformed Domain", "Malformed Capability", "Draft Persona"]) {
      const btn = Array.from(container.querySelectorAll("button")).find((b) =>
        b.textContent?.includes(label),
      );
      expect(btn).toBeTruthy();
      await React.act(async () => {
        btn!.click();
      });
      expect(document.body.textContent).toContain(label);
    }
  });

  test("Opaque null-origin CSP sandbox: safeReplaceHash and App tab switching, entity selection, and clearing selection survive SecurityError", async () => {
    const uncaughtErrors: unknown[] = [];
    const onWindowError = (event: ErrorEvent) => {
      uncaughtErrors.push(event.error ?? event.message);
    };
    window.addEventListener("error", onWindowError);

    try {
      // Simulate sandbox="allow-scripts" (without allow-same-origin): both localStorage and
      // history.replaceState throw DOMException("...", "SecurityError").
      vi.stubGlobal("localStorage", {
        getItem: vi.fn(() => {
          throw new DOMException("Access is denied for this document.", "SecurityError");
        }),
        setItem: vi.fn(() => {
          throw new DOMException("Access is denied for this document.", "SecurityError");
        }),
        removeItem: vi.fn(),
        clear: vi.fn(),
        key: vi.fn(),
        length: 0,
      });

      const replaceStateSpy = vi.spyOn(window.history, "replaceState").mockImplementation(() => {
        throw new DOMException(
          "Failed to execute 'replaceState' on 'History': A history state object with URL '#/architecture' cannot be created in a document with origin 'null'.",
          "SecurityError",
        );
      });

      // 1. Mount <App /> and verify tab switching succeeds without uncaught errors or error boundaries
      window.__EIDOS_DATA__ = makePortalFixture();
      const { container } = await mountElement(React.createElement(App));
      expect(container.textContent).toContain("Demo Commerce Platform");
      expect(container.querySelector('[role="alert"]')).toBeNull();

      const archTab = container.querySelector<HTMLButtonElement>("#tab-architecture");
      expect(archTab).not.toBeNull();
      await React.act(async () => {
        archTab!.click();
      });
      expect(replaceStateSpy).toHaveBeenCalledWith(null, "", "#/architecture");
      expect(archTab!.getAttribute("aria-current")).toBe("page");
      expect(container.querySelector('[role="alert"]')).toBeNull();

      const deltasTab = container.querySelector<HTMLButtonElement>("#tab-deltas");
      expect(deltasTab).not.toBeNull();
      await React.act(async () => {
        deltasTab!.click();
      });
      expect(replaceStateSpy).toHaveBeenCalledWith(null, "", "#/deltas");
      expect(deltasTab!.getAttribute("aria-current")).toBe("page");
      expect(container.textContent).toContain("Add Invoice Retry");
      expect(container.querySelector('[role="alert"]')).toBeNull();

      // 2. Entity selection via cross-reference navigation opens drawers cleanly under SecurityError
      await React.act(async () => {
        requestSpecNavigation("DLT-2026-001");
      });
      await flushUi();
      expect(replaceStateSpy).toHaveBeenCalledWith(null, "", "#/deltas/DLT-2026-001");
      expect(document.body.querySelector('button[aria-label="Close dialog"]')).not.toBeNull();
      expect(document.body.textContent).toContain("Full Proposal Document");
      expect(document.body.textContent).toContain("Handle transient errors.");
      expect(container.querySelector('[role="alert"]')).toBeNull();

      // Switch entity selection into Catalog reader mode
      await React.act(async () => {
        requestSpecNavigation("POL-SEC", { mode: "reader" });
      });
      await flushUi();
      expect(replaceStateSpy).toHaveBeenCalledWith(null, "", "#/catalog/POL-SEC");
      expect(container.querySelector("#catalogDocsReader")).not.toBeNull();
      expect(container.textContent).toContain("Enforce TLS everywhere.");
      expect(container.querySelector('[role="alert"]')).toBeNull();

      expect(uncaughtErrors).toEqual([]);
    } finally {
      window.removeEventListener("error", onWindowError);
    }
  });

  test("Opaque null-origin CSP sandbox: clearing deep-linked selection survives replaceState SecurityError", async () => {
    const uncaughtErrors: unknown[] = [];
    const onWindowError = (event: ErrorEvent) => {
      uncaughtErrors.push(event.error ?? event.message);
    };
    window.addEventListener("error", onWindowError);

    try {
      // Establish an initial deep-link hash before installing the opaque-origin SecurityError spy,
      // mirroring an iframe loaded at `.../index.html#/deltas/DLT-2026-001`.
      window.history.replaceState(null, "", "#/deltas/DLT-2026-001");

      const replaceStateSpy = vi.spyOn(window.history, "replaceState").mockImplementation(() => {
        throw new DOMException(
          "Failed to execute 'replaceState' on 'History': cannot modify history in opaque origin 'null'.",
          "SecurityError",
        );
      });

      window.__EIDOS_DATA__ = makePortalFixture();
      const { container } = await mountElement(React.createElement(App));
      await flushUi();

      // Deep-linked delta drawer is open
      const closeBtn = document.body.querySelector<HTMLButtonElement>('button[aria-label="Close dialog"]');
      expect(closeBtn).not.toBeNull();
      expect(document.body.textContent).toContain("Full Proposal Document");
      expect(document.body.textContent).toContain("Handle transient errors.");

      // Closing the drawer invokes clearSelectionForTab("deltas"), which calls safeReplaceHash("#/deltas")
      // because window.location.hash starts with "#/deltas/". Must catch SecurityError and close cleanly.
      await React.act(async () => {
        closeBtn!.click();
      });
      await flushUi();

      expect(replaceStateSpy).toHaveBeenCalledWith(null, "", "#/deltas");
      expect(document.body.querySelector('button[aria-label="Close dialog"]')).toBeNull();
      expect(container.querySelector('[role="alert"]')).toBeNull();

      // Subsequent tab switch continues working normally
      const bizTab = container.querySelector<HTMLButtonElement>("#tab-business");
      expect(bizTab).not.toBeNull();
      await React.act(async () => {
        bizTab!.click();
      });
      expect(replaceStateSpy).toHaveBeenCalledWith(null, "", "#/business");
      expect(bizTab!.getAttribute("aria-current")).toBe("page");
      expect(uncaughtErrors).toEqual([]);
    } finally {
      window.removeEventListener("error", onWindowError);
    }
  });
});

