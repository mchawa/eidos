// @vitest-environment jsdom
import * as React from "react";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App, isEntityInTabCollection, projectPortalData } from "../src/App";
import { ArchitectureView } from "../src/components/views/ArchitectureView";
import { HomeView } from "../src/components/views/HomeView";
import { EntityLabelProvider } from "../src/lib/presentation";
import { hasSpecBodyOrChunk, loadSpecChunk, registerSpecChunks } from "../src/lib/specChunks";
import { SPEC_NAV_EVENT } from "../src/lib/specNav";
import type { PortalData } from "../src/types";

function makeMinimalPortalData(): PortalData {
  return {
    overview: {
      total_specs: 4,
      valid_specs: 3,
      is_clean: false,
      components_count: 1,
      deltas_count: 0,
      design_systems_count: 0,
      ui_components_count: 0,
      screens_count: 0,
      clients_count: 0,
      flows_count: 0,
      explorations_count: 0,
      system_id: "SYS-DEMO",
      system_title: "Demo System",
    },
    validation: {
      is_clean: false,
      error_count: 1,
      warning_count: 0,
      schema_errors: {
        "architecture/components/orphan-ledger.adoc": ["Missing required container"],
      },
      broken_references: [],
      warnings: [],
    },
    components: [
      {
        id: "CNT-BILLING",
        title: "Billing Service",
        container_type: "service",
        runtime: "Python",
        source_path: "src/billing/",
        internal_components: [],
        dependencies: { internal_containers: [], external_services: [] },
        contracts: { provides: ["CTR-LEDGER-API"], consumes: [] },
        invariants: [],
        decisions: [],
        description: "= Container: Billing Service\n",
      },
    ],
    contracts: [
      {
        id: "CTR-LEDGER-API",
        title: "Ledger API",
        protocol: "rest_http",
        container: "CNT-BILLING",
        specification_file: "openapi/ledger.yaml",
        description: "= Contract: Ledger API\n",
      },
    ],
    domains: [],
    capabilities: [],
    personas: [],
    policies: [],
    invariants: [],
    decisions: [],
    deltas: { proposed: [], in_review: [], approved: [], applied: [] },
    design_systems: [],
    ui_components: [],
    clients: [],
    flows: [],
    screens: [],
    explorations: [],
    diagrams: {
      c4_context: "graph TD\n  SYS[Demo]",
      c4_containers: "graph TD\n  CNT_BILLING[Billing]",
      c4_components: { "CNT-BILLING": "graph TD\n  CNT_BILLING[Billing]" },
    },
    specs: [
      {
        id: "CNT-BILLING",
        title: "Billing Service",
        type: "tech/container",
        path: "architecture/containers/billing.adoc",
        body: "",
        body_chunk: "specs/CNT-BILLING.json",
        frontmatter: {},
      },
      {
        id: "CTR-LEDGER-API",
        title: "Ledger API",
        type: "tech/contract",
        path: "architecture/contracts/ledger-api.adoc",
        body: "",
        body_chunk: "specs/CTR-LEDGER-API.json",
        frontmatter: {},
      },
      {
        id: "CMP-ORPHAN-LEDGER",
        title: "Orphan Ledger",
        type: "tech/component",
        path: "architecture/components/orphan-ledger.adoc",
        body: "= Component: Orphan Ledger\n",
        frontmatter: {},
      },
    ],
  };
}

describe("Track 3D portal handoff, pure chunk hydration, and validation routing", () => {
  let container: HTMLDivElement;

  beforeEach(() => {
    (globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
    container = document.createElement("div");
    document.body.appendChild(container);
  });

  afterEach(() => {
    container.remove();
    vi.restoreAllMocks();
  });

  it("P1: clicking a Contract pill inside a deep-linked Container Inspector keeps the Contract drawer open", async () => {
    const data = makeMinimalPortalData();
    const root = createRoot(container);

    function Harness() {
      const [selectedId, setSelectedId] = React.useState<string | undefined>("CNT-BILLING");
      return React.createElement(
        EntityLabelProvider,
        { data },
        React.createElement(ArchitectureView, {
          data,
          initialComponentId: selectedId,
          initialComponentNonce: 1,
          onClearSelectedComponent: () => setSelectedId(undefined),
        })
      );
    }

    await act(async () => {
      root.render(React.createElement(Harness));
    });

    const contractBtn = Array.from(document.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Ledger API")
    );
    expect(contractBtn).toBeTruthy();

    await act(async () => {
      contractBtn!.click();
    });

    // Contract Inspector Sheet must remain open and show Contract Specification
    expect(document.body.textContent).toContain("Contract Specification");
    expect(document.body.textContent).toContain("Provided by Billing Service");

    await act(async () => {
      root.unmount();
    });
  });

  it("P3: projectPortalData does not bump registerGeneration or cancel concurrent in-flight loadSpecChunk fetches", async () => {
    const data = makeMinimalPortalData();
    registerSpecChunks(data.specs);

    const resolvers = new Map<string, (payload: any) => void>();
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string) => {
        return new Promise((resolve) => {
          resolvers.set(url, (payload: any) =>
            resolve({ ok: true, json: async () => payload })
          );
        });
      })
    );

    const p1 = loadSpecChunk("CNT-BILLING", "specs/CNT-BILLING.json");
    const p2 = loadSpecChunk("CTR-LEDGER-API", "specs/CTR-LEDGER-API.json");

    // Resolve chunk 1 and project PortalData (as App.tsx setData updater does) BEFORE chunk 2 settles
    resolvers.get("./specs/CNT-BILLING.json")!({
      id: "CNT-BILLING",
      body: "= Billing Loaded\n",
    });
    const loaded1 = await p1;
    expect(loaded1?.body).toBe("= Billing Loaded\n");

    const projected = projectPortalData({
      ...data,
      specs: data.specs.map((s) =>
        s.id === "CNT-BILLING" ? { ...s, body: loaded1!.body } : s
      ),
    });
    expect(projected.components[0].description).toBe("= Container: Billing Service\n");

    // Chunk 2 must NOT have been cancelled by projectPortalData!
    resolvers.get("./specs/CTR-LEDGER-API.json")!({
      id: "CTR-LEDGER-API",
      body: "= Ledger Loaded\n",
    });
    const loaded2 = await p2;
    expect(loaded2?.body).toBe("= Ledger Loaded\n");
  });

  it("P4: HomeView Validation Issues dispatches mode='reader' and isEntityInTabCollection detects orphan CMP-*", async () => {
    const data = makeMinimalPortalData();
    expect(isEntityInTabCollection(data, "architecture", "CNT-BILLING")).toBe(true);
    expect(isEntityInTabCollection(data, "architecture", "CTR-LEDGER-API")).toBe(true);
    expect(isEntityInTabCollection(data, "architecture", "CMP-ORPHAN-LEDGER")).toBe(false);
    expect(isEntityInTabCollection(data, "catalog", "CMP-ORPHAN-LEDGER")).toBe(true);

    const navEvents: any[] = [];
    const listener = (ev: Event) => {
      navEvents.push((ev as CustomEvent).detail);
    };
    window.addEventListener(SPEC_NAV_EVENT, listener);

    const root = createRoot(container);
    await act(async () => {
      root.render(
        React.createElement(
          EntityLabelProvider,
          { data },
          React.createElement(HomeView, {
            data,
            onNavigate: () => {},
          })
        )
      );
    });

    // Open Validation Diagnostics drawer by clicking the validation card / button
    const diagTrigger = Array.from(container.querySelectorAll("button")).find((b) =>
      /validation|issue|error/i.test(b.textContent || "")
    );
    expect(diagTrigger).toBeTruthy();
    await act(async () => {
      diagTrigger!.click();
    });

    const issueBtn = Array.from(document.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Orphan Ledger")
    );
    expect(issueBtn).toBeTruthy();
    await act(async () => {
      issueBtn!.click();
    });

    expect(navEvents.length).toBeGreaterThan(0);
    expect(navEvents[navEvents.length - 1]).toMatchObject({
      target: "architecture/components/orphan-ledger.adoc",
      mode: "reader",
    });

    window.removeEventListener(SPEC_NAV_EVENT, listener);
    await act(async () => {
      root.unmount();
    });
  });

  it("P3+P4 mounted App: StrictMode static mount registers chunks synchronously (single fetch) and reconciles orphan deep-links to Catalog", async () => {
    // Clear any cached chunk bodies left over from earlier unit tests
    registerSpecChunks([]);
    const staticData = makeMinimalPortalData();
    // Simulate static chunked export where bodies are stripped and body_chunk points to specs/<id>.json
    staticData.specs = staticData.specs.map((s) => ({ ...s, body: "" }));
    staticData.components = staticData.components.map((c) => ({ ...c, description: "" }));

    const fetchMock = vi.fn((url: string) =>
      Promise.resolve({
        ok: true,
        json: async () => ({
          id: url.includes("CMP-ORPHAN-LEDGER") ? "CMP-ORPHAN-LEDGER" : "CNT-BILLING",
          body: "= Loaded Chunk Body\n",
        }),
      })
    );
    vi.stubGlobal("fetch", fetchMock);
    (window as any).__EIDOS_DATA__ = staticData;
    window.history.replaceState(null, "", "#/catalog/CNT-BILLING");

    const root = createRoot(container);
    try {
      await act(async () => {
        root.render(React.createElement(React.StrictMode, null, React.createElement(App)));
      });

      // Chunks were registered synchronously on Render 1 (so DesignView / CatalogView see them immediately)
      expect(hasSpecBodyOrChunk("CNT-BILLING", "")).toBe(true);
      expect(hasSpecBodyOrChunk("CTR-LEDGER-API", "")).toBe(true);
      const billingFetches = fetchMock.mock.calls.filter(([u]) =>
        String(u).includes("CNT-BILLING.json")
      );
      expect(billingFetches.length).toBe(1);

      // Direct hash deep-link to an orphan CMP-* spec absent from architecture collection redirects to Catalog
      await act(async () => {
        window.history.replaceState(null, "", "#/architecture/CMP-ORPHAN-LEDGER");
        window.dispatchEvent(new HashChangeEvent("hashchange"));
      });
      expect(window.location.hash).toBe("#/catalog/CMP-ORPHAN-LEDGER");
    } finally {
      await act(async () => {
        root.unmount();
      });
      delete (window as any).__EIDOS_DATA__;
      window.history.replaceState(null, "", "#/");
    }
  });
});
