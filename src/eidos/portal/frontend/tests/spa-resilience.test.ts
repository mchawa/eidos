(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
import * as React from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, test, vi } from "vitest";
import { App, parseRouteHash } from "@/App";
import { MarkdownRenderer } from "@/components/ui/MarkdownRenderer";
import { BusinessView } from "@/components/views/BusinessView";
import { CatalogView } from "@/components/views/CatalogView";
import { MemoryView } from "@/components/views/MemoryView";
import { renderMarkdown } from "@/lib/markdown";
import { sanitizeMermaidCode } from "@/lib/mermaid";
import { EntityLabelProvider } from "@/lib/presentation";
import { registerSpecChunks } from "@/lib/specChunks";
import { safeDecodeURIComponent } from "@/lib/utils";
import type { PortalData } from "@/types";

let mountedContainer: HTMLDivElement | null = null;
let mountedRoot: Root | null = null;

async function mountElement(node: React.ReactElement): Promise<HTMLDivElement> {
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
  vi.restoreAllMocks();
});

function makePortalFixture(): PortalData {
  const invPfx = "INV";
  const sampleInvId = `${invPfx}-SAMPLE-RULE`;
  return {
    overview: {
      system_id: "SYS-DEMO",
      system_title: "Demo Commerce Platform",
      total_specs: 4,
      valid_specs: 4,
      is_clean: true,
      domains_count: 1,
      capabilities_count: 1,
      policies_count: 1,
      personas_count: 0,
      components_count: 1,
      contracts_count: 0,
      deltas_count: 1,
      invariants_count: 1,
      decisions_count: 0,
    },
    specs: [
      {
        id: "CMP-BILLING",
        title: "Billing Engine",
        type: "tech/component",
        path: "specs/architecture/components/billing.md",
        is_valid: true,
        frontmatter: { id: "CMP-BILLING", title: "Billing Engine", container: "CNT-API" },
        body: "# Billing Engine\n\nSee [DOM-BILLING](#DOM-BILLING) for domain context.\n",
      },
      {
        id: "DOM-BILLING",
        title: "Billing Domain",
        type: "product/domain",
        path: "specs/domains/billing/domain.md",
        is_valid: true,
        frontmatter: { id: "DOM-BILLING", title: "Billing Domain" },
        body: "",
        body_chunk: "specs/DOM-BILLING.json",
      },
      {
        id: "DLT-2026-001",
        title: "Add Invoice Retry",
        type: "delta/mutation",
        path: "specs/deltas/dlt-2026-001.md",
        is_valid: true,
        frontmatter: { id: "DLT-2026-001", status: "approved" },
        body: "# Add Invoice Retry\n\nRetry transient gateway failures.\n",
      },
      {
        id: "POL-SEC",
        title: "Security Baseline",
        type: "product/policy",
        path: "specs/policies/security.md",
        is_valid: true,
        frontmatter: { id: "POL-SEC", title: "Security Baseline", category: "security" },
        body: "# Security Baseline\n\nEnforce TLS everywhere.\n",
      },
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
      },
    ],
    contracts: [],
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
    personas: [],
    policies: [
      {
        id: "POL-SEC",
        title: undefined as unknown as string,
        category: undefined as unknown as string,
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
        test_binding: "tests/test_sample.py::test_rule",
      },
    ],
    decisions: [],
    deltas: {
      proposed: [],
      in_review: [],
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
      applied: [],
    },
    memories: [],
    diagrams: {
      c4_context: "graph TD\n  USER --> SYS",
      c4_containers: "graph TD\n  CNT_API[Commerce API]",
      c4_components: {},
    },
  };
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

    const cleanedMermaid = sanitizeMermaidCode(
      'graph TD\n  A --> B; click A "javascript:foo();bar()"\n  click X "data:text/html;base64,PHNjcmlwdD4="; B --> C\n  click C "#spec/CNT-API" "Inspect"',
    );
    expect(cleanedMermaid).not.toContain("javascript:");
    expect(cleanedMermaid).not.toContain("base64");
    expect(cleanedMermaid).not.toContain("; B --> C");
    expect(cleanedMermaid).toContain("A --> B");
    expect(cleanedMermaid).toContain("B --> C");
    expect(cleanedMermaid).toContain('click C "#spec/CNT-API"');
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

    const container = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data: makePortalFixture() },
        React.createElement(MarkdownRenderer, { content: doc }),
      ),
    );
    await React.act(async () => {
      await new Promise((r) => setTimeout(r, 25));
    });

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
    const container = await mountElement(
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
    await React.act(async () => {
      mountedRoot!.render(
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
    });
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
      await new Promise((r) => setTimeout(r, 25));
    });

    expect(fetchedUrls.some((u) => u.includes("specs/DOM-BILLING.json"))).toBe(true);
  });

  test("BusinessView search tolerates draft policies/invariants with undefined fields and MemoryView shows --title flag", async () => {
    const fixture = makePortalFixture();
    const bizContainer = await mountElement(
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
    await React.act(async () => {
      mountedRoot!.render(
        React.createElement(
          EntityLabelProvider,
          { data: fixture },
          React.createElement(MemoryView, { data: fixture }),
        ),
      );
    });
    const emptyState = bizContainer.querySelector("#memoryEmptyState");
    expect(emptyState).not.toBeNull();
    expect(emptyState?.textContent).toContain('eidos memory add --title "Use real temporary databases');
  });
});
